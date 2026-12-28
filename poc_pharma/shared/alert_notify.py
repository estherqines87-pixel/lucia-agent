"""统一告警扇入。

一个入口 `alert()`：把「后台真出问题」的事件节流后 → **只发厂商渠道**（`notify_vendor` →`VENDOR_ONCALL_WEBHOOK` = 手机）
+ 存进服务方后台告警流。所有源（业务异常/客户端静默上报/健康探测/杂活失败）都走这里，好处：
  1. **只进厂商、绝不泄客户**：走 `notify_vendor`（不碰秘书出站队列/客户看板）——运维告警含机器指纹等内部信息，绝不能出
     现在客户应用端。（改前误用 notify_oncall 泄给了客户， 续修。）
  2. **节流**：同一类问题窗口内只推一次（Redis SETNX+TTL），避免一个故障刷屏几百条。
  3. **服务方后台可见**：告警存 Redis 流，服务方后台「运维告警」看板拉取（不进客户任何界面）。
  4. **带上下文**：trace_id + 机器指纹（复用防护层，知道是哪台客户机）+ 时间，直接能定位。
  5. **fail-open**：告警本身绝不反噬业务——发不出去只吞掉，业务链路照走。

客户侧永远只看到友好话术（在各 catch 点给），**真实异常只走这条暗线到 /服务方后台**——「前端感知不到问题，但你已经知道
了」。价格红线/权限正交：告警文本只含错误类型/上下文，绝不含价格/PII。
"""
from __future__ import annotations

import contextvars
import json
import os
import re
import time
from typing import Any

_ALERTS_KEY = "vendor:alerts"       # 服务方后台告警流（LPUSH + LTRIM 保留最近 N 条 + 只留最近 N 天）
_ALERTS_KEEP = int(os.getenv("VENDOR_ALERTS_KEEP", "100"))
# 告警流里有用户意见反馈的原文（用户自己写的文字，可能带个人信息），原来只按条数裁、没有过期——一家企业很久没告警，几个
# 月前的反馈原文一直躺在中央缓存库里。现在再按天数裁：超过 VENDOR_ALERTS_DAYS（默认 30）天的存的时候从尾部摘掉、读的时
# 候不给，整个键也带过期（这么多天没有新告警整条流自动消失）。
try:
    _ALERTS_DAYS = max(1, int(os.getenv("VENDOR_ALERTS_DAYS", "30")))
except ValueError:
    _ALERTS_DAYS = 30

_redis: Any = None
# 当前这条告警的标识（时间整秒|标题）：厂商侧播报（中央的运维值守）据此和服务方后台告警看板对上同一条——
# 浏览器通知只弹一次。只在 alert() 调 notify_vendor 期间有值；别处恒空串。
_ALERT_REF: contextvars.ContextVar[str] = contextvars.ContextVar("alert_ref", default="")


def current_alert_ref() -> str:
    return _ALERT_REF.get()


_QUOTE_URL = re.compile(r"(?i)\b(?:https?|wss?|ftp)://\S+|\bwww\.\S+")
_QUOTE_CTRL = re.compile(r"[\x00-\x1f\x7f  \u0085]+")
_QUOTE_DROP = re.compile(r"[^\w\s　-〿一-鿿＀-￯.,:;!?()\[\]{}/+\-=%*#@·…'\"]")


def customer_quote(raw: Any, limit: int = 300) -> str:
    """客户 / 用户自由填写的文字进厂商告警前的固定包法（与网关 client_event_detail 同一做法）：
    折掉换行与控制字符（防「\\n【系统】…」式伪指令行）、去网址、去 @ 标签等怪字符、限长，
    再包成「客户原文：「…」」——读告警的人一眼看出这段是客户写的，不是系统说的。"""
    s = str(raw if raw is not None else "")[: limit * 2]
    s = _QUOTE_CTRL.sub(" ", s)
    s = _QUOTE_URL.sub(" ", s)
    s = _QUOTE_DROP.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip()[:limit]
    return f"客户原文：「{s}」"


_DEFAULT_THROTTLE = int(os.getenv("ALERT_THROTTLE_SEC", "300"))   # 同类告警默认 5 分钟只推一次


async def _get_redis() -> Any:
    global _redis
    if _redis is None:
        import redis.asyncio as aioredis
        _redis = aioredis.from_url(
            os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
            decode_responses=True, socket_connect_timeout=2, socket_timeout=2)
    return _redis


async def _should_send(key: str, throttle_sec: int, fail_open: bool = True) -> bool:
    """节流闸：同一 key 在窗口内首次 True、之后 False。

    Redis 挂了 → 默认 True（紧急告警宁可多报不漏报）；低价值定期消息（如用量日报）传 fail_open=False → Redis 挂就不发—
    —实弹：某台残栈锁连不上,同一日报 2 分钟刷 4 条进厂商群。日报漏发一天无伤。"""
    if throttle_sec <= 0:
        return True
    try:
        r = await _get_redis()
        # SET NX EX：只有键不存在时才置，返回 True=本次是窗口内第一条
        return bool(await r.set(f"alert:throttle:{key}", "1", nx=True, ex=throttle_sec))
    except Exception:  # noqa: BLE001
        return fail_open


async def _machine_tag() -> str:
    """机器标识（复用防护层指纹，best-effort）：告警里带上，一眼知道是哪台客户机。"""
    try:
        from poc_pharma.shared import constant_agent
        idn = await constant_agent.identity()
        fp = idn.get("hw_fp")
        return f"·机器 {str(fp)[:8]}" if fp else ""
    except Exception:  # noqa: BLE001
        return ""


async def alert(title: str, detail: str = "", *, key: str | None = None,
                throttle_sec: int | None = None, enterprise_id: Any = None,
                machine: str | None = None, fail_open: bool = True,
                severity: str | None = None, test: bool = False) -> bool:
    """推一条运维告警到 （节流+带上下文）。绝不抛。

    title: 一句话标题（如「对话转发失败」）。
    detail: 补充（异常类型/端点/次数）——不写价格/PII。
    key: 节流键（同一类问题用同一 key）；缺省用 title。
    throttle_sec: 节流窗口秒；缺省 ALERT_THROTTLE_SEC(300)。severity: 显式定级（"urgent"/"attention"/"info"）——安全类
    告警一律传 "urgent"，不交给判断模型；缺省走 Jev 分级。"attention" = 普通（⚠️），用于「文字来自客户机、不许它影响定
    级」的告警（审计 B 路 /client/event）。test: 调用方认定这条来自巡检测试企业（`synthetic` 统一判据）→ **只在服务方
    后台告警流记一笔并标「测试」**，不推厂商渠道（运维告警群 / 手机 / 私信）、不交判断模型定级、巡检不据此立事件；节流
    键单独一套（`test:` 前缀·至少 1 小时），测试企业刷屏既不挤占真企业同类告警的节流窗口，也不把服务方后台告警流（只留
    最近 N 条）冲掉。
    """
    # 巡检修复 Agent 第 2 层：在 except 块里调用告警时，顺手把当前异常归一成签名计数（只有类型+仓库帧+版本，
    # 绝不含消息原文）。节流前做——被节流压掉的同类故障也要计数，巡检器才知道它在持续发生。
    try:
        import sys as _sys
        if _sys.exc_info()[1] is not None:
            from poc_pharma.shared import error_signatures
            await error_signatures.record(_sys.exc_info()[1], "alert")
    except Exception:  # noqa: BLE001
        pass
    try:
        tsec = _DEFAULT_THROTTLE if throttle_sec is None else throttle_sec
        if test:
            return await _store_test_alert(title, detail, key=key, throttle_sec=tsec,
                                           enterprise_id=enterprise_id, fail_open=fail_open)
        if not await _should_send(key or title, tsec, fail_open):
            return False   # 窗口内已推过，静默压掉（不刷屏）
        # machine 显式传入=涉事机器(如客户实例的 hw)——修「告警页机器号显示的是中央自身指纹」误导
        tag = f"·机器 {machine[:16]}" if machine else await _machine_tag()
        eid = f"·企业#{enterprise_id}" if enterprise_id is not None else ""
        trace = ""
        try:
            from poc_pharma.shared.observability import current_trace_id
            tid = current_trace_id()
            trace = f"·trace {tid[:8]}" if tid else ""
        except Exception:  # noqa: BLE001
            pass
        # Jev 分级：紧急=标红置顶、信息=标灰；**永不压掉**任何告警，节流判定在它之前、与它无关。没接/出错 → 不加标记，文案逐字
        # 不变。
        sev: str | None = severity if severity in ("urgent", "attention", "info") else None
        if sev is None:
            try:
                from poc_pharma.shared.judge_slots import alert_severity
                sev = await alert_severity(title, detail)
            except Exception:  # noqa: BLE001 判断层非承重
                sev = None
        head = {"urgent": "🔴 紧急｜", "info": "ℹ️ "}.get(sev or "", "⚠️ ")
        text = f"{head}{title}{eid}{tag}{trace}"
        if detail:
            text += f"\n{detail[:600]}"
        # 存服务方后台告警流（客户看不到）
        now = time.time()
        await _store_alert({"title": title, "detail": detail[:600], "eid": enterprise_id,
                            "machine": tag.lstrip("·").replace("机器 ", "") or None, "ts": now,
                            "severity": sev, "key": str(key or "")[:120]})   # 带上来源键，巡检据此认出自家告警
        # 只发【厂商】渠道——notify_vendor 绝不碰秘书/客户看板（防泄客户）
        from poc_pharma.shared import ops_notify
        _tok = _ALERT_REF.set(f"{int(now)}|{title}")
        try:
            return await ops_notify.notify_vendor(text)
        finally:
            _ALERT_REF.reset(_tok)
    except Exception as exc:  # noqa: BLE001 - 告警绝不反噬业务
        print(f"[alert] 告警发送失败(忽略): {type(exc).__name__}")
        return False


_TEST_THROTTLE_MIN = int(os.getenv("ALERT_TEST_THROTTLE_MIN_SEC", "3600"))


async def _store_test_alert(title: str, detail: str, *, key: str | None, throttle_sec: int,
                            enterprise_id: Any, fail_open: bool) -> bool:
    """测试企业的告警：只进服务方后台告警流（带 test 标记）。不推任何渠道、不调判断模型。返回 False=没推送。绝不抛。"""
    try:
        if not await _should_send(f"test:{key or title}", max(int(throttle_sec or 0), _TEST_THROTTLE_MIN), fail_open):
            return False
        await _store_alert({"title": title, "detail": detail[:600], "eid": enterprise_id, "machine": None,
                            "ts": time.time(), "severity": "info", "key": str(key or "")[:120], "test": True})
    except Exception:  # noqa: BLE001
        pass
    return False


def _alert_ts(raw: Any) -> float:
    try:
        return float((json.loads(raw) or {}).get("ts") or 0)
    except Exception:  # noqa: BLE001 - 坏行当最旧的（裁掉）
        return 0.0


async def _store_alert(record: dict[str, Any]) -> None:
    """存进服务方后台告警流（LPUSH+LTRIM 保留最近 N 条，再从尾部摘掉超过 N 天的·整个键带过期）。绝不抛。"""
    try:
        r = await _get_redis()
        await r.lpush(_ALERTS_KEY, json.dumps(record, ensure_ascii=False))
        await r.ltrim(_ALERTS_KEY, 0, _ALERTS_KEEP - 1)
    except Exception:  # noqa: BLE001
        return
    try:
        cut = time.time() - _ALERTS_DAYS * 86400
        for _ in range(_ALERTS_KEEP):
            tail = await r.lindex(_ALERTS_KEY, -1)
            if tail is None or _alert_ts(tail) >= cut:
                break
            await r.rpop(_ALERTS_KEY)
        await r.expire(_ALERTS_KEY, _ALERTS_DAYS * 86400)
    except Exception:  # noqa: BLE001 - 裁不动就下次再裁（读的时候还会再按天数滤一遍）
        pass


async def recent_alerts(limit: int = 50) -> list[dict[str, Any]]:
    """服务方后台拉最近告警（新→旧·只给最近 VENDOR_ALERTS_DAYS 天的）。Redis 不可用 → 空。"""
    try:
        r = await _get_redis()
        rows = await r.lrange(_ALERTS_KEY, 0, max(1, min(limit, _ALERTS_KEEP)) - 1)
        cut = time.time() - _ALERTS_DAYS * 86400
        out = [json.loads(x) for x in (rows or [])]
        return [a for a in out if float((a or {}).get("ts") or 0) >= cut]
    except Exception:  # noqa: BLE001
        return []
