"""工具风险四级（借鉴③）契约锁：全量工具显式分档/高危只许管理者/默认关零变化。"""
from __future__ import annotations

import importlib
from pathlib import Path

from poc_pharma.shared import tool_risk
from poc_pharma.shared.operator_context import current_operator


def _all_agent_tools() -> set[str]:
    tools: set[str] = set()
    for mod, attr in [("poc_pharma.agents.orchestrator.tool_runner", "NOVA_TOOLS"),
                      ("poc_pharma.agents.sales.tool_runner", "SALES_TOOLS"),
                      ("poc_pharma.agents.client.tool_runner", "CLIENT_TOOLS"),
                      ("poc_pharma.agents.cockpit.tool_runner", "COCKPIT_TOOLS"),
                      ("poc_pharma.agents.concierge.agent", "CONCIERGE_TOOLS"),
                      ("poc_pharma.agents.secretary.tool_runner", "SECRETARY_TOOLS")]:
        tools |= {t["name"] for t in getattr(importlib.import_module(mod), attr)}
    return tools


def test_完整性锁_每个声明工具都显式分档() -> None:
    """新增工具必须在 TIERS 里有意识分档（对齐 _APPROVED 白名单哲学）——漏标=测试红。"""
    missing = _all_agent_tools() - set(tool_risk.TIERS)
    assert not missing, f"未分档工具: {missing}"


def test_分档值合法且高危名单如预期() -> None:
    assert set(tool_risk.TIERS.values()) <= {"read", "op", "money", "danger"}
    assert tool_risk.tier_of("run_vip_outreach") == "danger"
    assert tool_risk.tier_of("generate_quotation") == "money"
    assert tool_risk.tier_of("lookup_price") == "read"
    assert tool_risk.tier_of("没登记的新工具") == "op"   # 运行时兜底（CI 完整性锁保证不发生）


def test_read_op_直接放行() -> None:
    assert tool_risk.guard("query_product") is None
    assert tool_risk.guard("record_lead") is None


def test_money_放行且留痕(monkeypatch) -> None:
    logged: list[str] = []
    monkeypatch.setattr("poc_pharma.shared.observability.log_decision",
                        lambda e, **f: logged.append(e))
    assert tool_risk.guard("generate_contract") is None
    assert logged == ["money_tool_used"]


def test_danger_开关关_零变化(monkeypatch) -> None:
    from poc_pharma.shared import runtime_flags
    monkeypatch.delenv("FF_TOOL_RISK", raising=False)
    runtime_flags._CACHE.pop("FF_TOOL_RISK", None)
    assert tool_risk.guard("run_vip_outreach") is None


def test_danger_开关开_销售被拦_老板放行_无归因放行(monkeypatch) -> None:
    import json

    from poc_pharma.shared import rbac, runtime_flags
    runtime_flags._CACHE["FF_TOOL_RISK"] = True
    monkeypatch.setenv("FF_RBAC", "1")
    monkeypatch.setenv("RBAC_MEMBERS", json.dumps({"ou_s": "sales", "ou_b": "boss"}))
    rbac._ROLE_CACHE.clear()
    try:
        current_operator.set("ou_s")
        r = tool_risk.guard("run_vip_outreach")
        assert r is not None and r.get("risk_denied") is True
        assert "高风险" in str(r.get("error"))
        current_operator.set("ou_b")
        assert tool_risk.guard("run_vip_outreach") is None       # 老板放行
        current_operator.set("")
        assert tool_risk.guard("run_vip_outreach") is None       # 定时任务/无归因→放行只留痕
    finally:
        runtime_flags._CACHE.pop("FF_TOOL_RISK", None)
        rbac._ROLE_CACHE.clear()
        current_operator.set("")


def test_风险层故障_fail_open(monkeypatch) -> None:
    from poc_pharma.shared import runtime_flags
    runtime_flags._CACHE["FF_TOOL_RISK"] = True
    monkeypatch.setattr("poc_pharma.shared.rbac.role_of",
                        lambda _o: (_ for _ in ()).throw(RuntimeError("角色表挂了")))
    try:
        current_operator.set("ou_x")
        assert tool_risk.guard("run_vip_outreach") is None   # 本层故障绝不拦业务
    finally:
        runtime_flags._CACHE.pop("FF_TOOL_RISK", None)
        current_operator.set("")


def test_接线锁_四分发点都挂了风险闸() -> None:
    root = Path(tool_risk.__file__).resolve().parents[1]
    for f in ["agents/sales/tool_runner.py", "agents/client/tool_runner.py",
              "agents/cockpit/tool_runner.py", "agents/orchestrator/tool_runner.py"]:
        src = (root / f).read_text(encoding="utf-8")
        assert "tool_risk.guard" in src, f"{f} 未接风险闸"
        assert src.index("rbac.guard") < src.index("tool_risk.guard"), f"{f} 顺序错(先角色后风险)"


def test_开关在老板白名单() -> None:
    from poc_pharma.shared import runtime_flags
    assert "FF_TOOL_RISK" in runtime_flags.TOGGLEABLE
