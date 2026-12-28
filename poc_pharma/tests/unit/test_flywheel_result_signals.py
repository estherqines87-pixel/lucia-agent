"""钉死：①record_tool_result 质量判定（ok/工具内 error/异常→error+错误码）②route_to 转发不记
③FF 关=零采集 ④pack_insights 四路建议从真数据派生、路挂了其余照出、无数据=诚实空。
"""
from __future__ import annotations

import pytest

from poc_pharma.shared import evolution, signals


@pytest.fixture
def 开匿名统计(monkeypatch):
    monkeypatch.setenv("FF_DATA_FLYWHEEL", "1")
    signals._BUFFER.clear()
    yield
    signals._BUFFER.clear()


def test_结果信号_成功记ok(开匿名统计) -> None:
    signals.record_tool_result("sales", "generate_quotation", {"ok": True}, latency_ms=1200)
    assert len(signals._BUFFER) == 1
    s = signals._BUFFER[0]
    assert s["quality"] == "ok" and s["agent"] == "sales" and s["latency_bucket"] == "fast"


def test_结果信号_工具内error记error(开匿名统计) -> None:
    signals.record_tool_result("client", "record_lead", {"error": "台账不可用"})
    assert signals._BUFFER[0]["quality"] == "error"
    assert signals._BUFFER[0]["error_code"] == "tool_error"


def test_结果信号_异常记error带错误码(开匿名统计) -> None:
    signals.record_tool_result("cockpit", "analyze_inventory",
                               exc=TimeoutError("慢"), latency_ms=9000)
    s = signals._BUFFER[0]
    assert s["quality"] == "error" and s["latency_bucket"] == "slow"
    assert "timeout" in s["error_code"]


def test_结果信号_route_to转发不记(开匿名统计) -> None:
    signals.record_tool_result("orchestrator", "route_to_aria", {"ok": True})
    assert len(signals._BUFFER) == 0     # 避免与被转发 worker 重复计数


def test_FF关_零采集(monkeypatch) -> None:
    monkeypatch.setenv("FF_DATA_FLYWHEEL", "0")   # 默认已开·显式关测旧行为
    signals._BUFFER.clear()
    signals.record_tool_result("sales", "generate_quotation", {"ok": True})
    assert len(signals._BUFFER) == 0


# ── pack_insights：四路建议 ──

async def test_需求信号_四路建议(monkeypatch) -> None:
    async def _intents(days):
        return [{"enterprise_id": 7, "kind": "pack", "pack": "VIP 定制", "count": 2,
                 "last_at": "2026-07-03T10:00:00"}]

    async def _usage(days):
        return [{"enterprise_id": 7, "calls": 900, "points": 35000, "est_cost_usd": 8.0}]

    async def _top(days):
        return [{"intent": "quote", "count": 320}, {"intent": "small_talk", "count": 100}]

    async def _fail(days):
        return [{"agent": "sales", "tool": "generate_ppt", "quality": "error", "count": 9}]

    monkeypatch.setattr(evolution, "pack_intent_signals", _intents)
    from poc_pharma.shared import usage_tracker
    monkeypatch.setattr(usage_tracker, "usage_by_enterprise", _usage)
    monkeypatch.setattr(signals, "intent_distribution", _top)
    monkeypatch.setattr(signals, "failure_hotspots", _fail)

    r = await evolution.pack_insights(90)
    types = [x["type"] for x in r["recommendations"]]
    assert types == ["explicit", "vip", "fix", "generic"]        # 优先级排序
    assert "VIP 定制" in r["recommendations"][0]["title"]        # 点名要的最优先
    assert "generate_ppt" in r["recommendations"][2]["title"]
    assert "quote" in r["recommendations"][3]["title"]           # small_talk 不当方向


async def test_需求信号_一路挂了其余照出(monkeypatch) -> None:
    async def _boom(days):
        raise RuntimeError("db down")

    async def _usage(days):
        return [{"enterprise_id": 3, "calls": 10, "points": 500, "est_cost_usd": 0.1}]

    monkeypatch.setattr(evolution, "pack_intent_signals", _boom)
    from poc_pharma.shared import usage_tracker
    monkeypatch.setattr(usage_tracker, "usage_by_enterprise", _usage)
    monkeypatch.setattr(signals, "intent_distribution", _boom)
    monkeypatch.setattr(signals, "failure_hotspots", _boom)

    r = await evolution.pack_insights(30)
    assert r["intents"] == [] and r["failures"] == []
    assert any(x["type"] == "vip" for x in r["recommendations"])   # 用量路存活→VIP 候选照出


async def test_需求信号_无数据诚实空(monkeypatch) -> None:
    async def _empty(days):
        return []

    monkeypatch.setattr(evolution, "pack_intent_signals", _empty)
    from poc_pharma.shared import usage_tracker
    monkeypatch.setattr(usage_tracker, "usage_by_enterprise", _empty)
    monkeypatch.setattr(signals, "intent_distribution", _empty)
    monkeypatch.setattr(signals, "failure_hotspots", _empty)
    r = await evolution.pack_insights(30)
    assert r["recommendations"] == []      # 没数据不编建议
