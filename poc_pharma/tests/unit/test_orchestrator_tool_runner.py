"""Nova 编排 tool_runner 测试（A-6）。"""
from __future__ import annotations

import pytest

from poc_pharma.agents.orchestrator.tool_runner import ROUTE_MAP, ROUTE_TOOLS, run_route


def test_route_tools_has_four() -> None:
    """四个转接工具齐全（Ann 纳入调度）。"""
    names = {t["name"] for t in ROUTE_TOOLS}
    assert names == {"route_to_aria", "route_to_iris", "route_to_atlas", "route_to_concierge"}


def test_route_map_complete() -> None:
    """路由映射四条齐全（含 concierge）。"""
    assert ROUTE_MAP == {
        "route_to_aria": "aria",
        "route_to_iris": "iris",
        "route_to_atlas": "atlas",
        "route_to_concierge": "concierge",
    }


@pytest.mark.asyncio
async def test_run_route_concierge_uses_ask_internal() -> None:
    """Ann 走对内同事面 ask_internal（不是对外 ask）。"""
    class FakeConcierge:
        def __init__(self) -> None:
            self.called_internal = False

        async def ask_internal(self, task: str, session_id=None) -> str:  # noqa: ANN001
            self.called_internal = True
            return f"Ann：{task}"
    c = FakeConcierge()
    result = await run_route("route_to_concierge", {"task": "外部客户啥情况"}, {"concierge": c})
    assert c.called_internal is True
    assert result["worker"] == "concierge" and "Ann" in result["reply"]


@pytest.mark.asyncio
async def test_run_route_dispatches_to_worker() -> None:
    """run_route 把任务转接给对应 worker 的 ask（mock worker）。"""
    class FakeWorker:
        def __init__(self) -> None:
            self.got_clarify: bool | None = None

        async def ask(self, task: str, clarify: bool = True, content_blocks=None) -> str:  # noqa: ANN001
            self.got_clarify = clarify
            return f"done: {task}"
    workers = {"aria": FakeWorker(), "iris": FakeWorker(), "atlas": FakeWorker()}
    result = await run_route("route_to_aria", {"task": "报价"}, workers)
    assert result["worker"] == "aria"
    assert "报价" in result["reply"]
    # 走 Nova 全链路时 Aria 的自带澄清必须被关掉（澄清在 Nova 入口按原话判定）
    assert workers["aria"].got_clarify is False


@pytest.mark.asyncio
async def test_run_route_iris_atlas_no_clarify_kwarg() -> None:
    """Iris/Atlas 的 ask 无 clarify 参数,run_route 不能给它们传(否则 TypeError)。"""
    class StrictWorker:
        async def ask(self, task: str, content_blocks=None) -> str:  # noqa: ANN001  # 故意不接 clarify
            return f"ok: {task}"
    workers = {"iris": StrictWorker(), "atlas": StrictWorker()}
    r_iris = await run_route("route_to_iris", {"task": "客户分析"}, workers)
    r_atlas = await run_route("route_to_atlas", {"task": "库存"}, workers)
    assert r_iris["worker"] == "iris" and "客户分析" in r_iris["reply"]
    assert r_atlas["worker"] == "atlas" and "库存" in r_atlas["reply"]


@pytest.mark.asyncio
async def test_run_route_unknown_returns_error() -> None:
    """未知转接工具返回 error。"""
    result = await run_route("route_to_nobody", {"task": "x"}, {})
    assert "error" in result


def test_risk_check_blocks_prescription() -> None:
    """处方药相关任务被风控拦截。"""
    from poc_pharma.agents.orchestrator.tool_runner import risk_check
    blocked, reason = risk_check("给客户报个处方药的价")
    assert blocked is True
    assert "资质" in reason


def test_risk_check_blocks_large_deal() -> None:
    """大额/特殊条款被拦截。"""
    from poc_pharma.agents.orchestrator.tool_runner import risk_check
    blocked, _ = risk_check("签个大额返点合同")
    assert blocked is True


def test_risk_check_passes_normal() -> None:
    """正常任务放行。"""
    from poc_pharma.agents.orchestrator.tool_runner import risk_check
    blocked, reason = risk_check("分析下客户分布")
    assert blocked is False
    assert reason == ""
