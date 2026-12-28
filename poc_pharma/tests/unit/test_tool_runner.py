"""Aria tool_runner 测试（A-3）

只测接线逻辑：工具 schema 结构 + run_tool 分发。
不测真调 Claude / 真连库（那是集成测试，CI 不跑）。
"""
from __future__ import annotations

import pytest

from poc_pharma.agents.sales import tool_runner
from poc_pharma.agents.sales.tool_runner import SALES_TOOLS, run_tool


def test_sales_tools_has_quotation() -> None:
    """工具列表里有报价工具，且 schema 完整。"""
    names = [t["name"] for t in SALES_TOOLS]
    assert "generate_quotation" in names
    quote = next(t for t in SALES_TOOLS if t["name"] == "generate_quotation")
    required = quote["input_schema"]["required"]
    assert set(required) == {"customer_id", "product_ids", "quantities"}


@pytest.mark.asyncio
async def test_run_tool_dispatches_to_function(monkeypatch) -> None:
    """run_tool 把已知工具分发到对应函数（mock 掉真函数，不连库）。"""
    async def fake_quotation(**kwargs: object) -> dict[str, object]:
        return {"pdf_path": "/tmp/fake.pdf", "customer_id": kwargs["customer_id"]}

    monkeypatch.setitem(tool_runner.TOOL_DISPATCH, "generate_quotation", fake_quotation)

    result = await run_tool("generate_quotation", {
        "customer_id": "C00143", "product_ids": ["P00001"], "quantities": [100],
    })
    assert result["pdf_path"] == "/tmp/fake.pdf"
    assert result["customer_id"] == "C00143"


@pytest.mark.asyncio
async def test_run_tool_unknown_returns_error() -> None:
    """未知工具返回 error，不抛异常。"""
    result = await run_tool("not_a_tool", {})
    assert "error" in result


@pytest.mark.asyncio
async def test_run_tool_injects_chat_id(monkeypatch) -> None:
    """generate_enterprise_visual 需要 feishu_chat_id 注入（异步出图后推回会话）。"""
    captured: dict = {}

    async def fake_ev(**kwargs: object) -> dict[str, object]:
        captured.update(kwargs)
        return {"status": "generating_async"}

    monkeypatch.setitem(tool_runner.TOOL_DISPATCH, "generate_enterprise_visual", fake_ev)
    await run_tool(
        "generate_enterprise_visual",
        {"output_type": "poster", "company_name": "健康药业"},
        feishu_chat_id="oc_abc",
    )
    assert captured["feishu_chat_id"] == "oc_abc"
    assert captured["company_name"] == "健康药业"


def test_sales_tools_has_eleven() -> None:
    """Aria 工具全部登记（含 KB 检索 + 新增 get_customer_profile 客户画像读取）。"""
    names = [t["name"] for t in SALES_TOOLS]
    expected = {
        "generate_quotation", "query_product", "lookup_price",
        "generate_talk_track", "generate_combo_proposal", "generate_contract",
        "generate_marketing_ppt", "generate_product_image",
        "produce_content_batch",  # 内容工厂批量出稿
        "generate_enterprise_visual", "search_knowledge_base",
        "web_lookup",  # 联网查公开信息
        "lookup_crm", "log_to_crm",  # 查 CRM / 起草写回（只出确认卡）
        "generate_price_list",  # 价目表(价格补充批 #31·受管制/出厂不列)
        "get_customer_profile", "delegate_subtasks", "deep_research",
        "get_my_goal", "update_my_goal",  # 长期目标
        "create_short_video", "submit_for_publish",  # 内容中心
        "get_video_edit", "edit_video", "render_video_edit", "undo_video_edit",  # 对话剪辑
        "search_past_chats", "recent_chats",  # 查以前的对话
        "team_insight",  # 读 Atlas 算的交叉销售建议
        "bizview_lookup",  # 查业务全景
    }
    assert expected == set(names)
    assert len(names) == 30   # 2（lookup_crm / log_to_crm）；1 bizview_lookup；2（get_my_goal/update_my_goal）；1 generate_price_list；2 内容中心；4 对话剪辑；1 web_lookup；2 查以前的对话；1 team_insight


def test_enterprise_visual_schema() -> None:
    """企业视觉物料工具 schema 完整：必填 output_type + company_name，且枚举齐全。"""
    tool = next(t for t in SALES_TOOLS if t["name"] == "generate_enterprise_visual")
    assert set(tool["input_schema"]["required"]) == {"output_type", "company_name"}
    enum = tool["input_schema"]["properties"]["output_type"]["enum"]
    assert set(enum) == {"poster", "long_poster", "company_ppt", "zhaoshang_deck", "investor_bp"}
