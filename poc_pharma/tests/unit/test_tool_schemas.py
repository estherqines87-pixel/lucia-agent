"""4 个 Agent 的工具 schema 结构校验（元测试）+ cockpit 未知工具兜底。

防止未来新增/改工具时写出畸形 schema（少 name/description/input_schema 等）导致
Anthropic tool use 调用在运行期才报错。纯结构检查，不调任何工具实现。
"""

from __future__ import annotations

import pytest

from poc_pharma.agents.client.tool_runner import CLIENT_TOOLS
from poc_pharma.agents.cockpit.tool_runner import COCKPIT_TOOLS
from poc_pharma.agents.cockpit.tool_runner import run_tool as cockpit_run_tool
from poc_pharma.agents.orchestrator.tool_runner import ROUTE_TOOLS
from poc_pharma.agents.sales.tool_runner import SALES_TOOLS

_ALL_TOOL_LISTS = {
    "SALES_TOOLS": SALES_TOOLS,
    "COCKPIT_TOOLS": COCKPIT_TOOLS,
    "CLIENT_TOOLS": CLIENT_TOOLS,
    "ROUTE_TOOLS": ROUTE_TOOLS,
}


@pytest.mark.parametrize("list_name", list(_ALL_TOOL_LISTS))
def test_every_tool_has_valid_schema(list_name: str) -> None:
    tools = _ALL_TOOL_LISTS[list_name]
    assert isinstance(tools, list) and tools, f"{list_name} 应为非空列表"
    for t in tools:
        assert isinstance(t.get("name"), str) and t["name"], f"{list_name}: name 非空字符串"
        assert isinstance(t.get("description"), str) and t["description"], f"{list_name}:{t.get('name')} description 非空"
        schema = t.get("input_schema")
        assert isinstance(schema, dict), f"{list_name}:{t['name']} input_schema 应为 dict"
        assert schema.get("type") == "object", f"{list_name}:{t['name']} input_schema.type 应为 object"
        assert isinstance(schema.get("properties"), dict), f"{list_name}:{t['name']} properties 应为 dict"


@pytest.mark.parametrize("list_name", list(_ALL_TOOL_LISTS))
def test_tool_names_unique_within_list(list_name: str) -> None:
    names = [t["name"] for t in _ALL_TOOL_LISTS[list_name]]
    assert len(names) == len(set(names)), f"{list_name} 工具名应唯一"


@pytest.mark.asyncio
async def test_cockpit_run_tool_unknown_returns_error() -> None:
    """cockpit 未知工具 → 返回 error，不抛异常、不调任何能力。"""
    result = await cockpit_run_tool("not_a_real_tool", {})
    assert "error" in result
