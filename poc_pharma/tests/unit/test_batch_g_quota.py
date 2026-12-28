"""行为锁（借鉴 F1/F3/F4）：审查员 1-token 预检 /后台任务让配额 / team_feed 通知不唤醒。"""
from __future__ import annotations

import pathlib

import pytest

_ROOT = pathlib.Path(__file__).resolve().parents[2]


# ---------- F3 后台任务让配额 ----------

async def test_f3_非实例恒放行(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import bg_quota

    monkeypatch.setenv("FF_BG_YIELD", "1")
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    bg_quota._CACHE.update(ts=float("-inf"), bal=None)
    assert await bg_quota.background_allowed("t") is True


async def test_f3_低水位让路_高水位放行(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import bg_quota, points_reminder

    monkeypatch.setenv("FF_BG_YIELD", "1")
    monkeypatch.setattr(points_reminder, "_is_instance", lambda: True)

    async def low() -> dict:
        return {"balance": 100}
    monkeypatch.setattr(points_reminder, "fetch_balance", low)
    bg_quota._CACHE.update(ts=float("-inf"), bal=None)
    assert await bg_quota.background_allowed("t") is False

    async def high() -> dict:
        return {"balance": 99999}
    monkeypatch.setattr(points_reminder, "fetch_balance", high)
    bg_quota._CACHE.update(ts=float("-inf"), bal=None)
    assert await bg_quota.background_allowed("t") is True


async def test_f3_查不到余额_failopen(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import bg_quota, points_reminder

    monkeypatch.setenv("FF_BG_YIELD", "1")
    monkeypatch.setattr(points_reminder, "_is_instance", lambda: True)

    async def none() -> None:
        return None
    monkeypatch.setattr(points_reminder, "fetch_balance", none)
    bg_quota._CACHE.update(ts=float("-inf"), bal=None)
    assert await bg_quota.background_allowed("t") is True


def test_f3_三个后台任务已接线() -> None:
    """晨会/巡检/冒泡入口都过让配额闸（源码锁·防将来重构悄悄掉线）。"""
    for rel in ("agents/orchestrator/standup.py",
                "agents/orchestrator/loose_ends.py",
                "agents/orchestrator/team_pulse.py"):
        src = (_ROOT / rel).read_text()
        assert "background_allowed(" in src, f"{rel} 未接后台让配额闸"


# ---------- F4 team_feed 通知不唤醒 ----------

async def test_f4_template模式_零LLM(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import llm_client, team_feed

    def boom(*a, **k):  # noqa: ANN002, ANN003
        raise AssertionError("template 模式不许碰 LLM")
    monkeypatch.setattr(llm_client, "AsyncAnthropic", boom)
    monkeypatch.setenv("TEAM_FEED_PHRASE", "template")
    text = await team_feed._phrase("销售助理 Aria", "一张报价单")
    assert "一张报价单" in text and "Aria" in text


async def test_f4_低水位自动降级模板(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import bg_quota, llm_client, team_feed

    def boom(*a, **k):  # noqa: ANN002, ANN003
        raise AssertionError("低水位不许烧 LLM")
    monkeypatch.setattr(llm_client, "AsyncAnthropic", boom)
    monkeypatch.delenv("TEAM_FEED_PHRASE", raising=False)

    async def deny(task: str = "") -> bool:
        return False
    monkeypatch.setattr(bg_quota, "background_allowed", deny)
    text = await team_feed._phrase("客户管家 Iris", "一条新销售线索")
    assert "一条新销售线索" in text   # 不闭嘴，降级为确定性模板



async def test_f1_low直接放行_不走完整审查(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import output_reviewer as rv
    from poc_pharma.shared import runtime_flags

    monkeypatch.setenv("REVIEWER_PRECHECK", "1")
    monkeypatch.setenv("FF_OUTPUT_REVIEWER", "1")
    runtime_flags._CACHE["FF_REVIEWER"] = True   # a：预检只给内部同事省钱·用 sales 测

    async def low(q: str, r: str) -> str:
        return "low"
    monkeypatch.setattr(rv, "_severity", low)

    async def boom(q: str, r: str) -> str:
        raise AssertionError("low 不该走完整审查")
    monkeypatch.setattr(rv, "_call", boom)
    reply = "好的收到，我马上安排，办完第一时间跟您同步进展，请您放心。"
    try:
        assert await rv.review("在吗", reply, agent="sales") == reply
    finally:
        runtime_flags._CACHE.pop("FF_REVIEWER", None)


async def test_f1_high走完整审查(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import output_reviewer as rv
    from poc_pharma.shared import runtime_flags

    monkeypatch.setenv("REVIEWER_PRECHECK", "1")
    monkeypatch.setenv("FF_OUTPUT_REVIEWER", "1")
    runtime_flags._CACHE["FF_REVIEWER"] = True

    async def high(q: str, r: str) -> str:
        return "high"
    monkeypatch.setattr(rv, "_severity", high)
    called: list[str] = []

    async def full(q: str, r: str) -> str:
        called.append("full")
        return r
    monkeypatch.setattr(rv, "_call", full)
    reply = "这批货交期预计两周左右，具体日期我再和仓库那边确认后给您一个准信，合同条款仍按上次双方约定的口径执行不变。"
    try:
        await rv.review("交期多久", reply, agent="sales")
    finally:
        runtime_flags._CACHE.pop("FF_REVIEWER", None)
    assert called == ["full"]


async def test_f1_concierge强制审不被预检短路(monkeypatch: pytest.MonkeyPatch) -> None:
    """a：Ann（对外客服）=唯一强制审语义——预检分类器无权一票放行。"""
    from poc_pharma.shared import output_reviewer as rv

    monkeypatch.setenv("REVIEWER_PRECHECK", "1")
    monkeypatch.setenv("FF_OUTPUT_REVIEWER", "1")

    async def low(q: str, r: str) -> str:
        raise AssertionError("concierge 不该进预检分类器")
    monkeypatch.setattr(rv, "_severity", low)
    called: list[str] = []

    async def full(q: str, r: str) -> str:
        called.append("full")
        return r
    monkeypatch.setattr(rv, "_call", full)
    reply = "这批货交期预计两周左右，具体日期我再和仓库那边确认后给您一个准信，合同条款仍按上次双方约定的口径执行不变。"
    await rv.review("交期多久", reply, agent="concierge")
    assert called == ["full"]


async def test_f1_预检故障_failclosed_按high(monkeypatch: pytest.MonkeyPatch) -> None:
    """绝不因预检漏审。"""
    from poc_pharma.shared import llm_client
    from poc_pharma.shared import output_reviewer as rv

    def boom(*a, **k):  # noqa: ANN002, ANN003
        raise RuntimeError("LLM 不可用")
    monkeypatch.setattr(llm_client, "AsyncAnthropic", boom)
    assert await rv._severity("q", "r") == "high"


async def test_f1_预检关闭_行为与今天一致(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import output_reviewer as rv

    monkeypatch.setenv("REVIEWER_PRECHECK", "0")
    monkeypatch.setenv("FF_OUTPUT_REVIEWER", "1")

    async def boom_sev(q: str, r: str) -> str:
        raise AssertionError("预检关着不该被调")
    monkeypatch.setattr(rv, "_severity", boom_sev)
    called: list[str] = []

    async def full(q: str, r: str) -> str:
        called.append("full")
        return r
    monkeypatch.setattr(rv, "_call", full)
    reply = "这批货交期预计两周左右，具体日期我再和仓库那边确认后给您一个准信，合同条款仍按上次双方约定的口径执行不变。"
    await rv.review("交期多久", reply, agent="concierge")
    assert called == ["full"]
