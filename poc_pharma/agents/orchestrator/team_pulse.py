"""日间团队冒泡。

晨会(08:30)之外，每天下午由一位"值班同事"在团队群里像真人一样冒个泡：
用自己的真实工具看一眼盘面，挑一件**当下值得同步/提醒的小事**说 1-3 句口语——
不是模板播报，是"下午了,同事顺口说一句今天的事"。

防演示感的三条纪律：
1. **有话才说**：值班同事觉得没什么可说 → 回【无】→ 本次静默跳过，绝不硬聊刷屏；
2. **一天一位轮换**（Aria/Iris/Atlas 按日轮），一次只发一条，零风暴（直发群，不走 webhook，防环正交）；
3. **真数据**：发言前先调各自工具（客户盘面/库存/销售台账），说的都是台账里的事。

边界与价格红线：与晨会同口径——只说内部事，任何联系客户的动作等老板点头；
worker `_ask_once` 末轮 filter_rx_price 照走，处方药价进不了群。
杀开关 FF_TEAM_PULSE（默认关=零变化）；Redis SETNX 防重（重启/双实例同一时段只冒一次）。
"""
from __future__ import annotations

import os
from datetime import datetime
from zoneinfo import ZoneInfo

from poc_pharma.shared.content_pack import text as content_text

_TZ = ZoneInfo("Asia/Kuala_Lumpur")

# 值班轮换表：(worker键, 人设persona, 冒泡视角提示)
_ROSTER = (
    ("aria", "sales",
     content_text("team_talk.pulse_angle_sales")),
    ("iris", "client",
     content_text("team_talk.pulse_angle_client")),
    ("atlas", "cockpit",
     content_text("team_talk.pulse_angle_cockpit")),
)

_SKIP_MARK = "【无】"


def _enabled() -> bool:
    # 改走 runtime_flags（老板成本面板可自助关·原来只读 env＝面板开关摆设）
    from poc_pharma.shared import runtime_flags

    return runtime_flags.is_on("FF_TEAM_PULSE", default=True)   # 默认开（无飞书群自动静默）


async def _dedupe_today(slot: str) -> bool:
    """同一天同一时段只冒一次泡（SETNX·fail-open 放行）。"""
    try:
        import redis.asyncio as aioredis

        r = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                              socket_connect_timeout=2, socket_timeout=2)
        key = f"team_pulse:{datetime.now(_TZ).strftime('%Y-%m-%d')}:{slot}"
        return bool(await r.set(key, "1", nx=True, ex=20 * 3600))
    except Exception:  # noqa: BLE001
        return True


async def run_team_pulse(slot: str = "pm") -> bool:
    """跑一次日间冒泡。FF 关/没群/值班同事没话说 → False（静默，不算错）。"""
    if not _enabled():
        return False
    from poc_pharma.shared import lockdown
    if await lockdown.background_paused("日间冒泡"):   # Argus 紧急锁定：定时往群里发的暂停
        return False
    from poc_pharma.shared.bg_quota import background_allowed
    if not await background_allowed("team_pulse"):
        return False   # 积分低水位，冒泡给真业务让配额
    from poc_pharma.agents.orchestrator.standup import _get_nova, _post_as, _session_words
    from poc_pharma.feishu.colleague import agent_group_chat_id

    chat_id = await agent_group_chat_id()
    if not chat_id:
        print("[冒泡] 未知互聊群地址，跳过")
        return False
    if not await _dedupe_today(slot):
        return False
    now = datetime.now(_TZ)
    greet, _ = _session_words(now)
    key, persona, angle = _ROSTER[now.timetuple().tm_yday % len(_ROSTER)]
    prompt = content_text("team_talk.pulse_prompt").format(now=now.strftime('%Y-%m-%d %H:%M'), greet=greet, angle=angle, skip=_SKIP_MARK)
    try:
        nova = _get_nova()
        kw = {"clarify": False} if key == "aria" else {}   # 仅 Aria 的 _ask_once 有 clarify 参数
        say = await nova.workers[key]._ask_once(prompt, **kw)
    except Exception as exc:  # noqa: BLE001
        print(f"[冒泡] 值班同事({key})发言失败: {exc!r}")
        return False
    text = (say or "").strip()
    if not text or _SKIP_MARK in text[:20]:
        print(f"[冒泡] {key} 今天没话说，静默跳过")
        return False
    try:
        await _post_as(persona, chat_id, text)
    except Exception as exc:  # noqa: BLE001
        print(f"[冒泡] 发群失败: {exc!r}")
        return False
    print(f"[冒泡] {now.strftime('%Y-%m-%d %H:%M')} {key} 冒泡完成")
    return True
