"""自动重试 + 永不空回复（4 Agent 共用）。

顾客偶尔"发消息不回复/石沉大海"：卡住/超时/模型偶发空回复。本模块把 Agent 的
ask 逻辑包一层——卡住/异常/空 → 自动再试；耗尽仍不行 → 返回固定友好兜底，保证
**每次都收到非空回复**。

合规红线（价格红线）：
- 本 helper 只决定"要不要再跑一次"与"全失败时回哪句兜底"，**不碰任何业务/合规逻辑**。
- 只在结果为空或抛异常时重试，**绝不在"非空但内容不对"时重试**——被 filter_rx_price
  过滤后的处方药安全话术是非空的，会被直接返回、永不重试、永不改写。
- _SAFE_FALLBACK 是固定常量、无数字无产品名，物理上不可能含处方药价格（有 CI 锁测试守护）。
"""
from __future__ import annotations

import asyncio
import contextvars
import os
from collections.abc import Awaitable, Callable
from typing import Any

# 固定友好兜底：无数字、无产品名 → 不可能泄露任何价格（合规中性）。
_SAFE_FALLBACK = "抱歉，刚才有点忙没接住您的消息，请再发一次，我马上为您处理～"

# 哨兵批：大脑账户级故障(断粮/key失效)=中央的问题，话术要体面——「请再发一次」在这种场景是装傻(再发多少次都失败)。同样无
# 数字无产品名(合规锁守护)。
_MAINTENANCE_FALLBACK = "系统正在维护升级，请稍后再试～给您带来不便，非常抱歉。"


def _is_brain_outage(exc: Exception) -> bool:
    """账户级故障(余额耗尽/鉴权失效)——重试无意义、该换维护话术。"""
    low = str(exc).lower()
    return ("credit balance" in low or "purchase credits" in low
            or "authentication_error" in low or getattr(exc, "status_code", None) == 401)


# （沙箱）：**中央网关侧**的结构化拒绝原来一条都不匹配上面的大脑侧特征（网关文案是中文、状态码是 402），于是「积分耗尽」
# 「实例被远程停用」全掉进「请再发一次」——顾客分不清临时抖动还是欠费停用，会一直重发。特征取自 gateway/service.py 的
# _E_NOPOINTS / _E_SUSPENDED / _E_TAMPER（改那边要同步改这里）。
_GW_NOPOINTS_PATS = ("积分已用尽", "积分不足")
_GW_SUSPEND_PATS = ("已停用或欠费", "服务已锁定", "完整性校验未通过", "instance_suspended")

# 积分耗尽是**老板能自助解决**的事（充值即可）：说"维护升级"是装傻，说"请再发一次"更糟。
# 合规：无数字、无产品名，且只用「积分」口径（客户可见面禁 tokens/模型名/美元）。
_NOPOINTS_FALLBACK = "抱歉，企业的 AI 积分已用尽，暂时无法继续处理～请联系管理员充值后再试。"


# 中央「用量异常刹车」限流——不是故障也不是欠费，诚实说明「放缓保护」并引导老板解除。合规：无数字、无产品名、只积分口径。
# 识别靠响应头/错误体标识（usage_brake_client.is_brake_error），不靠文案。
_BRAKE_FALLBACK = "本企业 AI 用量在短时间内异常激增，系统已临时放缓保护贵司积分～请稍后再试，或请管理员在后台一键解除。"


# 社区版：钥匙是用户自己填的，说「维护升级」他会一直等下去——直接告诉他去看哪里。
_OWN_KEY_FALLBACK = ("现在答不了：.env 里填的钥匙无效，或者账户额度用完了。请检查后重启服务再试。\n"
                     "(The API key in .env is invalid or out of credit. Check it and restart.)")


def _account_level_fallback(exc: Exception) -> str | None:
    """账户级故障 → 该用哪句体面话术；不是账户级 → None（照旧走通用兜底）。

    两个来源，共同点=**重试无意义**：
    ①大脑侧：Anthropic 断粮/坏 key（_is_brain_outage）→ 维护话术；
    ②中央网关侧：402 积分耗尽 → 充值话术；402 停用欠费 / 403 完整性锁定 → 维护话术
      （对普通员工不暴露"公司欠费了"，老板从服务方后台/账单侧知悉）。
    """
    try:
        from poc_pharma.shared import usage_brake_client
        if usage_brake_client.is_brake_error(exc):
            usage_brake_client.notify_boss_nowait()   # 每小时最多一次·宁漏勿刷屏
            return _BRAKE_FALLBACK
    except Exception:  # noqa: BLE001
        pass
    msg = str(exc)
    if any(p in msg for p in _GW_NOPOINTS_PATS):
        return _NOPOINTS_FALLBACK
    if any(p in msg for p in _GW_SUSPEND_PATS):
        return _MAINTENANCE_FALLBACK
    # 网关文案改了也别退化成"请再发一次"：402=中央明确拒绝，一律按账户级兜底。
    if getattr(exc, "status_code", None) == 402:
        return _MAINTENANCE_FALLBACK
    if _is_brain_outage(exc):
        from poc_pharma.shared import edition
        return _OWN_KEY_FALLBACK if edition.is_community() else _MAINTENANCE_FALLBACK
    return None

# 纯网络不可达（客户机断网/中央网关不可达）是私有化部署的真实高频场景，原来掉进通用「请再发一次」——半对：网络恢复前再发
# 多少次都失败，但也不该说「维护升级」（不是我们在维护）。单列一类，诚实告知网络中断。识别按异常类型而非文案（
# ConnectionError 族 / Anthropic APIConnectionError /httpx ConnectError / aiohttp ClientConnectorError——类名都含
# Connect）；TimeoutError 刻意不算：超时可能是模型慢，语义不同，仍走通用兜底。错误分类总表（穷尽·改任一类要对照）：
#   ①网络不可达 → _NETWORK_FALLBACK（等网络，重发无用但恢复后有用）
#   ②账户断粮/坏 key(_is_brain_outage) → 维护话术（老板侧解决）
#   ③网关 402 积分耗尽 → 充值话术（老板自助）
#   ④网关停用/欠费/完整性锁 → 维护话术（不对员工暴露欠费）
#   ⑤已有副作用的失败 → 防重复话术（绝不诱导重发）
#   ⑥其余瞬时错误 → 通用「请再发一次」（重发真的可能成功）
_NETWORK_FALLBACK = "网络连接暂时中断了～系统会自动重连，请稍等片刻再试。"


def _is_network_outage(exc: Exception) -> bool:
    """纯网络不可达（连接建立失败类）。不含超时/HTTP 状态错误。"""
    if isinstance(exc, ConnectionError):   # 内置 ConnectionRefused/Reset/Aborted 都是其子类
        return True
    name = type(exc).__name__
    return "Connect" in name or name == "gaierror"


# 已有副作用（台账已写/文件已生成）时的兜底——绝不能说"请再发一次"（会诱导用户重复提交=重复台账行/重复 PDF）。同样无数字
# 无产品名（合规锁测试守护）。
_DUPLICATE_GUARD_REPLY = (
    "您的请求我已经在办理中，相关记录/文件可能已经生成。"
    "为避免重复，请先稍候确认结果；如过一会儿仍没动静再告诉我～"
)

# 副作用标记（按 asyncio 任务隔离）。写台账/生成文件等不可逆操作发生时置位；reply_with_retry 看到「失败但已有副作用」→
# 不再整体重跑（防重复台账行/重复 PDF），改回 _DUPLICATE_GUARD_REPLY。依赖同任务语义：下方已用 asyncio.timeout（3.11+
# 保证不另起 Task），produce() 内的置位对本函数可见。
_SIDE_EFFECTS: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "ask_side_effects", default=False
)


# 正在计时的作答上限（同一任务里可能嵌套两层：Nova 一层、进程内转派的专员一层）。写程序算图纸要「想 → 写程序 → 转换图纸
# → 算 → 汇总」三四分钟，按普通问答定的上限（Nova 140 秒）把已经算出的结果掐掉、还整轮重来。计算沙箱开跑时调
# extend_deadline 往后推（跑长任务也不中途掐）。
_DEADLINES: contextvars.ContextVar[tuple[tuple[Any, float], ...]] = contextvars.ContextVar(
    "qk_reply_deadlines", default=())


def _extend_cap() -> float:
    try:
        return max(60.0, float(os.getenv("REPLY_DEADLINE_EXTEND_CAP", "900")))
    except ValueError:
        return 900.0


def extend_deadline(seconds: float) -> int:
    """把当前任务里所有正在计时的作答上限推到「现在 + seconds」——只推后不提前；每层从这次尝试开始算最长
    REPLY_DEADLINE_EXTEND_CAP 秒（默认 900＝15 分钟·对话中枢转发上限 1000 之内）。返回推了几层。永不抛。"""
    n = 0
    try:
        loop = asyncio.get_running_loop()
        now, cap = loop.time(), _extend_cap()
        for cm, t0 in _DEADLINES.get():
            cur = cm.when()
            want = min(now + float(seconds), t0 + cap)
            if cur is not None and want > cur:
                cm.reschedule(want)
                n += 1
    except Exception:  # noqa: BLE001
        return n
    return n


def mark_side_effect() -> None:
    """业务侧在不可逆副作用发生时调用（写台账成功/生成文件）。绝不抛。"""
    try:
        _SIDE_EFFECTS.set(True)
    except Exception:  # noqa: BLE001
        pass

# 空/纯空格输入的友好提示（入口前拦，不进 LLM，省掉必败的 400 调用）。
_BLANK_REPLY = "您好~ 请问有什么可以帮您？您可以直接说要查的产品、客户或经营数据。"


# E2（英文客户实测）：上面这几句兜底按本轮用户原话的语种给（shared/turn_lang 登记的语种）。键 = 中文原句（中文那一句一
# 个字不改）；同样无数字、无产品名、只积分口径（合规锁照旧守护三种语言）。没登记 / 判不出 = 中文原句（与改前逐字节相同）。
# 空输入（_BLANK_REPLY）没有原话可判——各入口照旧给中文。
_FALLBACK_I18N: dict[str, dict[str, str]] = {
    _SAFE_FALLBACK: {
        "en": "Sorry, I missed your message just now. Please send it again and I'll take care of it right away.",
        "ms": "Maaf, saya terlepas mesej anda tadi. Sila hantar sekali lagi, saya akan uruskan segera.",
    },
    _MAINTENANCE_FALLBACK: {
        "en": "The system is under maintenance — please try again shortly. Sorry for the inconvenience.",
        "ms": "Sistem sedang diselenggara — sila cuba lagi sebentar nanti. Maaf atas kesulitan.",
    },
    _NOPOINTS_FALLBACK: {
        "en": "Sorry, your company's AI points have run out, so I can't continue for now. "
              "Please ask an administrator to top up, then try again.",
        "ms": "Maaf, mata AI syarikat anda telah habis, jadi saya tidak dapat meneruskan buat masa ini. "
              "Sila minta pentadbir menambah nilai, kemudian cuba lagi.",
    },
    _BRAKE_FALLBACK: {
        "en": "Your company's AI usage spiked unusually in a short time, so the system has temporarily slowed down "
              "to protect your points. Please try again later, or ask an administrator to lift it with one click "
              "in the admin console.",
        "ms": "Penggunaan AI syarikat anda meningkat luar biasa dalam masa singkat, jadi sistem telah diperlahankan "
              "buat sementara untuk melindungi mata anda. Sila cuba lagi nanti, atau minta pentadbir menariknya "
              "balik dengan satu klik di konsol pentadbir.",
    },
    _NETWORK_FALLBACK: {
        "en": "The network connection dropped for a moment. The system will reconnect automatically — "
              "please wait a little and try again.",
        "ms": "Sambungan rangkaian terputus seketika. Sistem akan menyambung semula secara automatik — "
              "sila tunggu sebentar, kemudian cuba lagi.",
    },
    _DUPLICATE_GUARD_REPLY: {
        "en": "I'm already working on your request, and the related records or files may already have been "
              "created. To avoid duplicates, please wait a moment and check the result; if nothing happens "
              "after a while, let me know.",
        "ms": "Permintaan anda sedang saya uruskan; rekod atau fail berkaitan mungkin sudah dijana. "
              "Untuk mengelakkan pendua, sila tunggu sebentar, kemudian semak hasilnya; jika masih tiada apa-apa "
              "selepas beberapa ketika, beritahu saya.",
    },
}


def localized(text: str, lang: str | None = None) -> str:
    """固定兜底句 → 本轮语种的那一句（lang 不给 = shared/turn_lang 登记的本轮语种）。
    中文 / 没登记 / 认不出这句 → 原样返回（中文原句逐字不变）。永不抛。"""
    try:
        if lang is None:
            from poc_pharma.shared.turn_lang import current
            lang = current()
        if not lang or lang == "zh":
            return text
        table = _FALLBACK_I18N.get(text)
        if table is None:
            from poc_pharma.shared import (
                forced_tool_guard as _ftg,  # 强制选工具落空的固定话术（异常自带 qk_fallback）
            )
            if text == _ftg.NO_DATA_REPLY:
                return _ftg.no_data_reply_for(lang)
            return text
        return table.get(lang) or text
    except Exception:  # noqa: BLE001
        return text


def is_nopoints_fallback(text: str) -> bool:
    """这句回复是不是「积分用尽」兜底（任一语种）。对外客服据此换成对外话术——不把店家内部状态说给访客。"""
    t = (text or "").strip()
    return bool(t) and (t == _NOPOINTS_FALLBACK or t in _FALLBACK_I18N[_NOPOINTS_FALLBACK].values())

# 单次尝试硬上限（秒）：即使 DB 调用层层累积/外部卡住，也封顶超时→当失败→兜底，绝不无限等。
# 默认 90s（≥实测正常操作；只兜底病态卡住，不误伤正常长查询/长报告）。env 可覆盖。
_REPLY_DEADLINE = float(os.environ.get("POC_REPLY_DEADLINE", "90"))

# LLM 并发闸：限制单进程内同时在跑的 ask（每个 ask 含 1-2 次 Claude 调用）。多人同时发消息时超出的排队、不一拥而上把
# Anthropic 限流/把内存打爆。计数信号量，Nova 转派 in-process worker 的嵌套 ask 各占一格（语义正确：确实是两份 LLM 工作）。
# env LLM_MAX_CONCURRENCY 可调。默认 8→16（按 100 人公司调高·每 Agent 同时 16 路在跑、其余排队）。真正天花板=Anthropic
# 账号速率限制：若常吃 429，要么降这个值、要么升 Anthropic 套餐档（llm_fallback 已会 429 自动降级重试）。
_LLM_SEM = asyncio.Semaphore(int(os.environ.get("LLM_MAX_CONCURRENCY", "16")))


async def _noop(_: str) -> None:
    return None


async def reply_with_retry(
    produce: Callable[[], Awaitable[str]],
    send_fallback: Callable[[str], Awaitable[None]] | None = None,
    *,
    attempts: int = 2,
    backoff: float = 0.0,
    deadline: float | None = None,
    label: str = "",
) -> str:
    """跑 produce()，卡住/异常/空/超时则重试，耗尽返回固定兜底。

    Args:
        produce: 真正干活的协程工厂（一次完整的 _ask_once）。
        send_fallback: 全失败时把兜底文案投递出去（如发飞书）。None 时不投递（无 chat_id）。
        attempts: 总尝试次数（含首次）。总入口=2，专员=1。
        backoff: 两次尝试间隔秒数（默认 0，测试零睡眠；生产传 0.8）。
        deadline: 单次尝试硬上限秒数（asyncio.wait_for），None 时用 _REPLY_DEADLINE。
            超时→当失败→重试/兜底。价格红线安全：超时丢弃半成品，绝不外发未过滤结果。
        label: 日志标识（哪个 Agent）。

    Returns:
        非空回复字符串（真答案，或 _SAFE_FALLBACK）。永不返回空串。
    """
    dl = _REPLY_DEADLINE if deadline is None else deadline
    fb = _SAFE_FALLBACK
    last_exc: Exception | None = None
    for i in range(max(1, attempts)):
        _SIDE_EFFECTS.set(False)  # 每次尝试前复位（只看本次尝试有没有落下副作用）
        try:
            async with _LLM_SEM:  # 并发闸：超出上限的 ask 在此排队，不一拥而上
                # asyncio.timeout 而非 wait_for：保证 produce() 在**本任务**内跑（不另起
                # Task），produce 里设置的 contextvar（副作用标记/PDF 路径）对调用方可见。
                async with asyncio.timeout(dl) as _cm:
                    _tok = _DEADLINES.set(_DEADLINES.get() + ((_cm, asyncio.get_running_loop().time()),))
                    try:
                        r = await produce()
                    finally:
                        _DEADLINES.reset(_tok)
        except asyncio.CancelledError:
            raise  # 取消必须透传，不当作可重试错误
        except Exception as exc:  # 卡住/超时(TimeoutError)/其它瞬时错误：丢弃半成品,当作空,重试
            print(f"[reply-retry] {label} 第{i + 1}次失败: {type(exc).__name__}: {exc}")
            last_exc = exc
            _acct = _account_level_fallback(exc)
            _own_fb = getattr(type(exc), "qk_fallback", None)
            if isinstance(_own_fb, str) and _own_fb:
                # 强制派工落空（forced_tool_guard.ForcedToolMissedError）——用尽给它自带的固定话术（无数字无品名）
                fb = _own_fb
            elif _acct:
                fb = _acct   # 账户级(断粮/积分耗尽/停用):体面话术,不诱导用户白白重发
            elif _is_network_outage(exc):
                fb = _NETWORK_FALLBACK   # 断网≠断供，诚实说网络中断（账户级优先）
            r = ""
        if r and r.strip():
            return r
        # 失败但本次尝试已有不可逆副作用（台账已写/文件已生成）→ 绝不整体重跑（重跑=重复台账行/重复 PDF），改发"已在办理、防重
        # 复"兜底。
        if _SIDE_EFFECTS.get():
            print(f"[reply-retry] {label} 第{i + 1}次失败但已有副作用→不重跑防重复")
            fb = _DUPLICATE_GUARD_REPLY
            break
        if backoff and i + 1 < attempts:
            await asyncio.sleep(backoff)
    # 全部尝试都空/失败 → 友好兜底，保证顾客收到非空回复
    # 巡检修复 Agent 第 2 层：最终失败才记签名（中途重试成功的不算问题）；只有类型+仓库帧，绝不含消息原文
    if last_exc is not None:
        try:
            from poc_pharma.shared import error_signatures
            await error_signatures.record(last_exc, "llm_retry")
        except Exception:  # noqa: BLE001
            pass
    fb = localized(fb)   # E2：英文 / 马来语提问给对方语言的那一句（没登记 = 中文原句）
    if send_fallback is not None:
        try:
            await send_fallback(fb)
        except Exception as exc:
            print(f"[reply-retry] {label} 兜底投递失败: {type(exc).__name__}: {exc}")
    return fb
