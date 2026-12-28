"""「先出方案」模式：本轮只出方案、不动手——工具闸代码强制。"""
from __future__ import annotations

import asyncio
import pathlib

import pytest

from poc_pharma.shared import plan_mode, tool_risk

ROOT = pathlib.Path(__file__).resolve().parents[3]


@pytest.fixture(autouse=True)
def _reset():
    tok = plan_mode.PLAN_ONLY.set(False)
    yield
    plan_mode.PLAN_ONLY.reset(tok)


@pytest.mark.parametrize("tool", ["generate_quotation", "record_follow_up_action", "generate_follow_up_email",
                                  "update_customer_profile", "set_product_price", "run_vip_outreach",
                                  "relay_to_team", "relay_in_group", "deep_research", "some_new_unlisted_tool"])
def test_active_blocks_non_read_tools(tool: str) -> None:
    plan_mode.PLAN_ONLY.set(True)
    d = plan_mode.guard(tool)
    assert d and d["plan_only"] is True and "按方案执行" in d["error"]
    assert tool_risk.guard(tool) == d          # 接在动作风险闸最前面（各 worker 已统一接入）


@pytest.mark.parametrize("tool", ["query_product", "lookup_customer_by_id", "search_knowledge_base",
                                  "analyze_sales", "price_history", "route_to_aria", "route_to_iris",
                                  "delegate_subtasks"])
def test_active_allows_read_and_coordination(tool: str) -> None:
    plan_mode.PLAN_ONLY.set(True)
    assert plan_mode.guard(tool) is None


def test_inactive_changes_nothing() -> None:
    for tool in ("generate_quotation", "relay_to_team", "query_product"):
        assert plan_mode.guard(tool) is None
    assert tool_risk.guard("generate_contract") is None     # money=放行留痕（原行为）


def test_begin_sets_and_resets_per_request() -> None:
    m = plan_mode.begin(True, "给三个客户写跟进邮件")
    assert plan_mode.active() and m.startswith(plan_mode.PLAN_PREFIX) and m.endswith("给三个客户写跟进邮件")
    assert plan_mode.begin(False, "hi") == "hi" and not plan_mode.active()


def test_flag_propagates_into_child_tasks() -> None:
    async def main() -> bool:
        plan_mode.begin(True, "x")
        return await asyncio.create_task(asyncio.sleep(0, result=plan_mode.active()))
    assert asyncio.run(main()) is True


def test_prefix_does_not_trip_risk_injection_or_memory() -> None:
    from poc_pharma.shared import auto_memory, injection_guard
    from poc_pharma.shared.risk_control import risk_check
    assert risk_check(plan_mode.PLAN_PREFIX) == (False, "")
    assert injection_guard.scan(plan_mode.PLAN_PREFIX, aggressive=True).risk == "none"
    assert not auto_memory._has_hint(plan_mode.PLAN_PREFIX)


async def test_secretary_relay_not_executed_in_plan_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.secretary import tool_runner as st
    called: list[str] = []

    async def _fake(**kw):  # type: ignore[no-untyped-def]
        called.append("x")
        return {"ok": True}
    monkeypatch.setitem(st._TOOL_FUNCS, "relay_to_team", _fake)
    plan_mode.PLAN_ONLY.set(True)
    r = await st.run_tool("relay_to_team", {"message": "hi"})
    assert r.get("plan_only") is True and called == []


def test_ask_request_and_entries_wired() -> None:
    from poc_pharma.shared.service_base import AskRequest
    assert AskRequest(message="hi").plan_only is False
    assert AskRequest(message="hi", plan_only=True).plan_only is True
    src = (ROOT / "poc_pharma" / "shared" / "service_base.py").read_text(encoding="utf-8")
    assert src.count("request.message = plan_mode.begin(request.plan_only, request.message)") == 2


def test_dashboard_forwards_flag_only_when_on() -> None:
    from poc_pharma import dashboard_api as d
    url = d._agent_url("orchestrator")
    assert d._plan_kw(url, True) == {"plan_only": True}
    assert d._plan_kw(url, False) == {}
    assert d._plan_kw(d._SECRETARY_AGENT_URLS["concierge"], True) == {}
    src = (ROOT / "poc_pharma" / "dashboard_api.py").read_text(encoding="utf-8")
    assert src.count("**_plan_kw(") == 3 and src.count("plan_only=bool(body.plan_only)") == 2
