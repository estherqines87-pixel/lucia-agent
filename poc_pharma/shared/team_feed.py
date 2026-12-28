"""事件驱动团队动态。

不是定时播报——**当场办成一件值得说的事，当事同事当场在群里说一句**（LLM 现场措辞、不模板），
同时把完成情况推老板通知通道（secretary_outbox 一路吃三端：桌面通知/小秘私信/企微）。

防刷屏三闸（真同事也不会一天到晚在群里嚷嚷）：
1. **只报值得说的事**：工具白名单（报价/合同/PPT/产品图/线索/拜访/简历/项目进度），查询类不报；
2. **节流**：每位同事 30 分钟最多群发 1 条 + 全群 10 分钟冷却（Redis SETNX·fail-closed 宁静勿吵）；老板通道也节流（原
   来每办成一件就弹一条=刷屏）：每位同事每 TEAM_FEED_BOSS_MIN（默认 30）分钟最多一条，期间办成的件数攒着，下一条一起说
   「这之前还办成了 N 件」；
3. **安静时段**（22:00-08:00·按 clock.tz() 应用时区）：不进群，只走老板通知通道（他自己的通知开关管静音）。
多企业（中央）：老板通道按办事人所在企业投递；群播报只给中央自家企业（群是中央自己的飞书群）。

价格红线正交：发言由 LLM 就「能力名」措辞（不喂工具结果原文=价格进不了 prompt），出口再过
filter_rx_price；老板通道文本为确定性短句无价格。FF_TEAM_FEED 默认关；全程 fail-open，
任何一步失败绝不影响工具主流程（挂在 signals 采集咽喉的旁路上）。
"""
from __future__ import annotations

import asyncio
import contextvars
import os
import zlib
from datetime import datetime
from typing import Any

from poc_pharma.shared import clock
from poc_pharma.shared.content_pack import text as content_text

# 巡检抑制：loose_ends 巡检里同事调工具干活，别让"巡检总结"+"动态播报"同一件事双播
suppress_feed: contextvars.ContextVar[bool] = contextvars.ContextVar("suppress_feed", default=False)

_redis: Any = None


async def _get_redis() -> Any:
    """模块级缓存客户端（别每次新建连接池弃置）。"""
    global _redis
    if _redis is None:
        import redis.asyncio as aioredis

        _redis = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                                   socket_connect_timeout=2, socket_timeout=2)
    return _redis

# 值得在群里说一嘴的工具 → (能力人话名, 发言人 persona)
_ANNOUNCE: dict[str, tuple[str, str]] = {
    "generate_quotation": ("一张报价单", "sales"),
    "generate_contract": ("一份合同草稿", "sales"),
    "generate_marketing_ppt": ("一份营销演示", "sales"),
    "generate_product_image": ("一张产品图", "sales"),
    "generate_talk_track": ("一套销售话术", "sales"),
    "record_lead": ("一条新销售线索", "client"),
    "schedule_customer_visit": ("一次客户拜访安排", "client"),
    "generate_follow_up_email": ("一封客户跟进邮件", "client"),
    "screen_resumes": ("一批简历初筛", "orchestrator"),
    "update_project_progress": ("一次项目进度更新", "orchestrator"),
}
_PERSONA_NAME = {"sales": "销售助理 Aria", "client": "客户管家 Iris",
                 "cockpit": "经营顾问 Atlas", "orchestrator": "中控调度 Nova"}
_AGENT_TASKS: set[asyncio.Task] = set()   # 持引用防 GC(照 usage_tracker._TASKS 口径)


def _enabled() -> bool:
    # 改走 runtime_flags（老板成本面板可自助关·原来只读 env＝面板开关摆设）
    from poc_pharma.shared import runtime_flags

    return runtime_flags.is_on("FF_TEAM_FEED", default=True)   # 默认开（像真员工核心卖点）


def _quiet_now() -> bool:
    h = datetime.now(clock.tz()).hour   # 跟应用时区走（APP_TIMEZONE），不再写死吉隆坡
    return h >= 22 or h < 8


def _boss_window_sec() -> int:
    """老板通道节流窗口（秒）：TEAM_FEED_BOSS_MIN 分钟（默认 30·0=不节流·每件都报）。"""
    try:
        return max(0, int(os.getenv("TEAM_FEED_BOSS_MIN", "30"))) * 60
    except ValueError:
        return 1800


async def _boss_gate(scope: str, persona: str) -> tuple[bool, int]:
    """老板通道节流：(这次说不说, 上次说完之后又攒了几件没说)。

    每位同事（按企业分开）一个窗口：窗口里第一件当场报，其余只计数，下一次报时一并带上「还办成了 N 件」。
    Redis 不可用 → (True, 0)：老板通道本身也依赖同一个 Redis，此时宁可照旧报（不吞掉老板该知道的事）。"""
    win = _boss_window_sec()
    if win <= 0:
        return True, 0
    gate, cnt = f"feed:boss:{scope}:{persona}", f"feed:boss:n:{scope}:{persona}"
    try:
        r = await _get_redis()
        if await r.set(gate, "1", nx=True, ex=win):
            raw = await r.getdel(cnt)
            return True, int(raw or 0)
        await r.incr(cnt)
        await r.expire(cnt, 2 * 86400)
        return False, 0
    except Exception:  # noqa: BLE001
        return True, 0


async def _owner_eid() -> tuple[bool, int | None]:
    """(是否多租户, 办这件事的人所在企业)。单租户不查（调用形状与原来一致）。"""
    from poc_pharma.shared import tenant
    if not await tenant.is_multi_tenant():
        return False, None
    try:
        from poc_pharma.shared.kb_tool import current_chat_id
        from poc_pharma.shared.operator_context import get_operator
        return True, await tenant.current_eid(chat_id=current_chat_id.get("") or None,
                                              operator=get_operator() or None)
    except Exception:  # noqa: BLE001
        return True, None


def on_tool_done(agent: str, tool: str, ok: bool) -> None:
    """工具执行完的旁路钩子（signals.record_tool_result 调）。同步入口，内部起后台任务。"""
    if suppress_feed.get() or not _enabled() or not ok or tool not in _ANNOUNCE:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    t = loop.create_task(_announce(agent, tool))
    _AGENT_TASKS.add(t)
    t.add_done_callback(_AGENT_TASKS.discard)


async def _throttled(agent: str) -> bool:
    """节流判定：True=这次可以说。Redis 不可用 → 保守不说（宁静勿吵）。

    顺序修正：先占 global（全群 10 分钟）再占 agent（每人 30 分钟）；agent 槽占失败时回滚 global——"没说出去的一次"不占
    额度，忙时段不再过度沉默。
    """
    try:
        r = await _get_redis()
        if not await r.set(f"feed:agent:{agent}", "1", nx=True, ex=1800):
            return False
        if not await r.set("feed:global", "1", nx=True, ex=600):
            await r.delete(f"feed:agent:{agent}")   # 这次没说成，把个人额度还回去
            return False
        return True
    except Exception:  # noqa: BLE001
        return False


async def _announce(agent: str, tool: str) -> None:
    """群里说一句 + 推老板通知。全程吞错。"""
    label, persona = _ANNOUNCE[tool]
    name = _PERSONA_NAME.get(persona, "AI 同事")
    multi, eid = await _owner_eid()
    # 老板通道：确定性短句（无价格无客户名），secretary_outbox 自带去重；也节流（见模块注释）
    try:
        say, more = await _boss_gate(f"e{eid}" if multi else "local", persona)
        if say:
            from poc_pharma.shared.secretary_outbox import notify_secretary

            text = f"{name}刚完成{label}，已按流程记录。"
            if more:
                text += f"（这之前还办成了 {more} 件，都已记录。）"
            if multi:
                if eid is not None:   # 多租户归属不明 → 不报（不进任何一家的通知）
                    await notify_secretary(text, from_agent=persona, eid=eid)
            else:
                await notify_secretary(text, from_agent=persona)
    except Exception:  # noqa: BLE001
        pass
    if multi:
        from poc_pharma.shared import tenant
        if not tenant.is_home(eid):
            return   # 团队群是中央自家的飞书群：托管企业办的事不播进去
    if _quiet_now():
        return
    if not await _throttled(persona):
        return
    try:
        from poc_pharma.feishu.colleague import agent_group_chat_id

        chat_id = await agent_group_chat_id()
        if not chat_id:
            return
        text = await _phrase(name, label)
        if not text:
            return
        from poc_pharma.shared.rx_filter import filter_rx_price

        text = filter_rx_price(text, text)
        from poc_pharma.agents.orchestrator.standup import _post_as

        await _post_as(persona, chat_id, text)
    except Exception as exc:  # noqa: BLE001
        print(f"[团队动态] 群同步失败(忽略): {type(exc).__name__}: {exc}")


def _template_phrase(name: str, label: str) -> str:
    """确定性措辞池（「通知不唤醒」·借鉴：纯通知类消息不多烧一次采样）。

    按 (persona, 日期) 轮换句式——不调 LLM 零成本；语气比 LLM 稍板正是明码标注的取舍。
    走到这里的两种情况：env TEAM_FEED_PHRASE=template（老板/运维选省钱档）、
    或积分低水位 bg_quota 自动让路（此时群里播报降级为模板而不是直接闭嘴）。
    """
    pool = (
        f"跟大家说一声，{label}我这边刚办好了，相关记录都已归档。——{name}",
        f"刚完成{label}，需要的同事随时找我拿。——{name}",
        f"汇报一下：{label}已经搞定，后续有进展我再同步。——{name}",
        f"{label}办好啦，材料我都整理好了，有需要吱一声。——{name}",
    )
    # 内置 hash 逐进程随机（PYTHONHASHSEED），crc32 才是真「按日轮换」
    key = f"{name}|{label}|{datetime.now(clock.tz()).strftime('%Y-%m-%d')}".encode()
    idx = (zlib.crc32(key) & 0x7FFFFFFF) % len(pool)
    return pool[idx]


async def _phrase(name: str, label: str) -> str:
    """群播报措辞。默认 LLM 现场措辞（像真同事）；两种情况降级确定性模板（零 LLM 成本）：
    env TEAM_FEED_PHRASE=template、或积分低水位（bg_quota 自动让路）。失败 → 空(不发)。"""
    if os.getenv("TEAM_FEED_PHRASE", "llm").strip().lower() == "template":
        return _template_phrase(name, label)
    try:
        from poc_pharma.shared.bg_quota import background_allowed

        if not await background_allowed("team_feed_phrase"):
            return _template_phrase(name, label)   # 低水位不闭嘴，降级为模板
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared.llm_cache import log_cache_usage
        from poc_pharma.shared.llm_client import AsyncAnthropic
        from poc_pharma.shared.llm_fallback import wrap_with_fallback
        from poc_pharma.shared.model_registry import default_model, effective_model

        client = wrap_with_fallback(AsyncAnthropic(internal=True, timeout=30.0, max_retries=1))
        resp = await client.messages.create(
            model=effective_model(default_model()), max_tokens=120,
            system=content_text("team_talk.feed_sys").format(name=name),
            messages=[{"role": "user", "content":
                       content_text("team_talk.feed_prompt").format(label=label)}],
        )
        log_cache_usage(resp, "team_feed")
        return "".join(getattr(b, "text", "") for b in resp.content
                       if getattr(b, "type", "") == "text").strip()
    except Exception:  # noqa: BLE001
        return ""
