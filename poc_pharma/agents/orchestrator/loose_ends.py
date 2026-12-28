"""遗漏巡检。

每天上、下午各巡一遍（与晨会「每天都开」同口径）"有没有事被漏了"，**有遗漏才行动**（全干净=完全静默）：
1. Iris 扫客户跟进盘面；
2. Nova 看项目台账：有「紧急/阻塞」字样的项目 → 群里点一句谁的活卡住了 + 推老板通知。

边界铁律（与晨会同口径）：只做内部整理与提醒，**绝不自动联系客户**；花钱/对外必须老板点头。
价格红线：Iris 走 _ask_once（末轮 filter_rx_price）；Nova 提醒文本再过一遍 filter。
FF_LOOSE_ENDS 默认关；每天每时段 SETNX 防重；fail-open 全程吞错。
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from poc_pharma.shared.content_pack import text as content_text

_TZ = ZoneInfo("Asia/Kuala_Lumpur")
_SKIP = "【无】"


def _enabled() -> bool:
    # 改走 runtime_flags——老板在成本面板上关掉才真的停（原来只读 env＝面板开关是摆设， 已踩过一次同款）。Redis 没设过仍回落
    # env / 默认开，行为不变。
    from poc_pharma.shared import runtime_flags

    return runtime_flags.is_on("FF_LOOSE_ENDS", default=True)   # 默认开


async def _dedupe(slot: str) -> bool:
    try:
        from poc_pharma.shared.team_feed import _get_redis

        r = await _get_redis()
        key = f"loose_ends:{datetime.now(_TZ).strftime('%Y-%m-%d')}:{slot}"
        return bool(await r.set(key, "1", nx=True, ex=20 * 3600))
    except Exception:  # noqa: BLE001
        return True


def _is_skip(txt: str) -> bool:
    """【无】判定：整条≈只有【无】才算干净；正文里顺带出现【无】不吞发现。"""
    flat = (txt or "").strip()
    return (not flat) or flat == _SKIP or (_SKIP in flat and len(flat) <= 16)


async def run_loose_ends(slot: str = "am") -> bool:
    """跑一遍巡检。FF 关/没群/没遗漏 → False（静默，不算错）。"""
    if not _enabled():
        return False
    from poc_pharma.shared import lockdown
    if await lockdown.background_paused("遗漏巡检"):   # Argus 紧急锁定：定时往群里发的暂停
        return False
    from poc_pharma.shared.bg_quota import background_allowed
    if not await background_allowed("loose_ends"):
        return False   # 积分低水位，巡检给真业务让配额
    from poc_pharma.agents.orchestrator.standup import _get_nova, _post_as
    from poc_pharma.feishu.colleague import agent_group_chat_id

    chat_id = await agent_group_chat_id()
    if not chat_id:
        return False
    if not await _dedupe(slot):
        return False
    said = False
    from poc_pharma.shared.team_feed import suppress_feed
    _tok = suppress_feed.set(True)   # 巡检里干的活不再触发"动态播报"（防同一件事双播）

    # ① Iris：客户跟进查漏（有漏才干活才说话）
    try:
        nova = _get_nova()
        r = await nova.workers["iris"]._ask_once(
            content_text("team_talk.loose_ends_prompt").format(skip=_SKIP)
        )
        txt = (r or "").strip()
        if not _is_skip(txt):
            await _post_as("client", chat_id, txt)
            said = True
            try:
                from poc_pharma.shared import tenant
                from poc_pharma.shared.secretary_outbox import notify_secretary

                # 口径铁律：汇总**绝不许比原话乐观**——Iris 可能说的是"查不到数据无法下结论"，写死"发现遗漏并已补上"就是替它加戏。只报中
                # 性事实，细节在群里。巡检发在本机自家的团队群 → 多租户带中央自家企业号（原来不带=整条丢掉）
                await notify_secretary("客户管家 Iris 完成客户跟进例行巡检，结论已发团队群。",
                                       from_agent="client", **tenant.home_eid_kw())
            except Exception:  # noqa: BLE001
                pass
    except Exception as exc:  # noqa: BLE001
        print(f"[查漏] Iris 巡检失败(忽略): {type(exc).__name__}")

    # ② Nova：项目台账卡点（确定性检测，有卡点才开口）
    try:
        from poc_pharma.feishu.project_board import board_digest

        digest = (await board_digest()) or ""
        if any(k in digest for k in ("紧急", "阻塞", "🚨")):
            from poc_pharma.shared.rx_filter import filter_rx_price

            msg = filter_rx_price(
                "巡了一眼项目台账，有活卡着了——\n" + digest.strip()[:600] +
                "\n\n相关同事看到认领一下，需要老板拍板的我单独汇报。—— 中控调度 Nova",
                digest)
            await _post_as("orchestrator", chat_id, msg)
            said = True
            try:
                from poc_pharma.shared import tenant
                from poc_pharma.shared.secretary_outbox import notify_secretary

                # 项目台账是本机自家飞书里的 → 同上带中央自家企业号
                await notify_secretary("项目台账有紧急/阻塞项，Nova 已在群里催办。",
                                       from_agent="orchestrator", **tenant.home_eid_kw())
            except Exception:  # noqa: BLE001
                pass
    except Exception as exc:  # noqa: BLE001
        print(f"[查漏] 项目卡点检查失败(忽略): {type(exc).__name__}")

    suppress_feed.reset(_tok)
    print(f"[查漏] {slot} 巡检完成 · {'有发现' if said else '盘面干净静默'}")
    return said
