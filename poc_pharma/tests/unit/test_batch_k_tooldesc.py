"""行为锁（工具描述四件套·首批 9 处）：描述=作用+边界默认值+参数依赖+负面清单；schema 结构（name/required/参数名）冻结不
动。"""
from __future__ import annotations

from typing import Any


def _tool(tools: list[dict[str, Any]], name: str) -> dict[str, Any]:
    return next(t for t in tools if t["name"] == name)


def test_k_route工具_负面清单与task自包含() -> None:
    from poc_pharma.agents.orchestrator.tool_runner import ROUTE_TOOLS

    for name in ("route_to_aria", "route_to_iris", "route_to_atlas"):
        d = _tool(ROUTE_TOOLS, name)["description"]
        assert "不要用于" in d, f"{name} 缺负面清单"
        assert "自包含" in d, f"{name} 缺 task 自包含要求"
    # 调研族归 Atlas（与 roster 口径一致·D 分诊修的工具侧补位）
    assert "市场调研" in _tool(ROUTE_TOOLS, "route_to_atlas")["description"]
    # schema 冻结：只打磨描述，绝不动参数结构
    for t in ROUTE_TOOLS:
        assert t["input_schema"]["required"] == ["task"]
        assert set(t["input_schema"]["properties"]) == {"task"}


def test_k_跟进邮件_场景枚举与消歧() -> None:
    from poc_pharma.agents.client.tool_runner import CLIENT_TOOLS

    t = _tool(CLIENT_TOOLS, "generate_follow_up_email")
    assert "草稿" in t["description"] and "record_follow_up_action" in t["description"]
    sc = t["input_schema"]["properties"]["scenario"]["description"]
    # 边界=真实实现的枚举（generators/email_drafter.py EMAIL_TEMPLATES 五键·传别的会报错）。四件套续批核对实现：第五键是
    # vip_anniversary，不是 reactivation（后者只存在于 follow_up.py 的旧 docstring，模型照它传会得到「不支持的场景」）。
    for v in ("follow_up", "quotation_sent", "thank_you", "monthly_report", "vip_anniversary"):
        assert v in sc, f"scenario 枚举缺 {v}"
    assert "reactivation" not in sc, "scenario 描述不得再写实现里不存在的 reactivation"
    assert t["input_schema"]["required"] == ["customer_id"]


def test_k_线索记录_负面清单() -> None:
    from poc_pharma.agents.client.tool_runner import CLIENT_TOOLS

    t = _tool(CLIENT_TOOLS, "record_lead")
    assert "不要用于" in t["description"] and "台账" in t["description"]
    assert t["input_schema"]["required"] == ["customer_id", "contact_type", "notes"]


def test_k_产品图_参数依赖与价格红线口径() -> None:
    from poc_pharma.agents.sales.tool_runner import SALES_TOOLS

    t = _tool(SALES_TOOLS, "generate_product_image")
    d = t["description"]
    assert "仅当" in d and "否则省略" in d, "customer_id 参数依赖须用措辞补 schema 表达不了的"
    assert "不带价格" in d, "受管制品类图不带价格（与 lookup_price null 口径一致）须写明"
    assert "generate_enterprise_visual" in d, "缺与企业物料工具的消歧"
    assert t["input_schema"]["required"] == ["product_id"]


def test_k_经营建议_枚举边界() -> None:
    from poc_pharma.agents.cockpit.tool_runner import COCKPIT_TOOLS

    t = _tool(COCKPIT_TOOLS, "generate_management_advice")
    fa = t["input_schema"]["properties"]["focus_area"]["description"]
    for v in ("overall", "sales", "customer", "inventory"):
        assert v in fa
    assert "不要用于" in t["description"]


def test_k_花名册_不构成派发许可() -> None:
    from poc_pharma.agents.secretary.tool_runner import SECRETARY_TOOLS

    t = _tool(SECRETARY_TOOLS, "list_team")
    assert "不构成派发任务的许可" in t["description"], "防「能力清单被读成使用许可」句必须在"
