"""市场调研三件套（全做）行为锁。

②SOP 模板七步齐全全 manual；③观察台账工具三处登记齐（tool_risk/rbac/白名单在各自测试锁）
且录入空对象拦截、类型白名单兜底；④措辞零腾讯系组件名；⑤Atlas 提示词接了观察台账与调研章法。
"""

from __future__ import annotations

from pathlib import Path

from poc_pharma.feishu import market_watch_board as mw
from poc_pharma.shared import deep_research, flow_engine

_ROOT = Path(flow_engine.__file__).resolve().parent.parent


def test_方法论块_市场类才注入():
    assert deep_research.method_block("帮我调研一下连锁药店市场趋势") != ""
    assert deep_research.method_block("对比一下我们和友商的会员体系") != ""
    assert "事实" in deep_research.method_block("竞品分析")
    # 普通研究零变化（防章法框架带偏普通问答）
    assert deep_research.method_block("阿莫西林的适应症资料整理") == ""
    assert deep_research.method_block("公司请假制度是什么") == ""
    assert deep_research.method_block("") == ""


def test_SOP模板七步_全manual():
    t = flow_engine.load_template("market_research")
    assert t and t["name"] == "市场调研"
    keys = [s["key"] for s in t["steps"]]
    assert keys == ["define", "collect", "teardown", "insight", "report", "review", "track"]
    assert all(s["check"] == "manual" for s in t["steps"])
    assert all(s.get("sla_days") for s in t["steps"])
    names = {x["name"] for x in flow_engine.list_templates()}
    assert {"市场调研", "项目交付协同", "新客户开发"} <= names


async def test_观察台账_空对象拦截():
    assert (await mw.record_market_watch(""))["error"]
    assert (await mw.record_market_watch("   "))["error"]


def test_观察台账_类型白名单与字段():
    assert "竞品动态" in mw.KINDS and "机会点" in mw.KINDS
    cols = {f["field_name"] for f in mw._FIELDS}
    assert {"观察对象", "类型", "摘要", "影响判断", "来源", "状态", "登记人", "登记时间"} <= cols
    # 价格红线正交：台账无任何价格字段
    assert not any("价" in c for c in cols)


def test_工具已接入cockpit():
    from poc_pharma.agents.cockpit.tool_runner import COCKPIT_TOOLS, TOOL_DISPATCH
    names = {t["name"] for t in COCKPIT_TOOLS}
    assert {"record_market_watch", "list_market_watch"} <= names
    assert TOOL_DISPATCH["record_market_watch"] is mw.record_market_watch
    assert TOOL_DISPATCH["list_market_watch"] is mw.list_market_watch
    from poc_pharma.shared.tool_risk import TIERS
    assert TIERS["record_market_watch"] == "op" and TIERS["list_market_watch"] == "read"
