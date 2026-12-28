"""Atlas tool_runner 测试（A-5.2）。"""
from __future__ import annotations

import pytest

from poc_pharma.agents.cockpit import tool_runner
from poc_pharma.agents.cockpit.tool_runner import COCKPIT_TOOLS, TOOLS_NEED_CLIENT, run_tool


def test_cockpit_tools_has_five() -> None:
    """Atlas 工具全部登记（含 Tier-2 新增 search_knowledge_base 知识库检索）。"""
    names = {t["name"] for t in COCKPIT_TOOLS}
    assert names == {"analyze_sales", "analyze_inventory", "generate_management_advice",
                     "generate_periodic_report", "generate_financial_report",  # 财务报表
                     "sync_order_ledger",  # 销售订单台账同步
                     "web_lookup",  # 联网查公开信息
                     "lookup_crm",  # 查 CRM（只读本机同步副本）
                     "compute_sandbox",  # 写程序算数（只给 Atlas）
                     "compute_materials",  # 计算材料清单（与计算工具同进同出）
                     "record_market_watch", "list_market_watch",  # 市场观察台账
                     "finance_monthly_close", "finance_ledger_reconcile",  # 财务月结/对账
                     "sync_price_ledger",  # 价格台账同步(价格补充·无出厂价)
                     # 价格补充/C9()：改价预演(只读)
                     "record_competitor_price", "price_competitiveness", "simulate_price_change",
                     "search_knowledge_base", "delegate_subtasks", "deep_research",
                     "get_my_goal", "update_my_goal",  # 长期目标
                     # 公司文件只读(MCP 首批)
                     "browse_company_files", "search_company_files", "view_company_file",
                     "search_past_chats", "recent_chats",  # 查以前的对话
                     # 单据 / 表格识别（表格还原 Excel / 票据拆字段 / 盖章签字 / 手写 / 图表还原）
                     "restore_table_excel", "extract_document_fields", "check_seal_signature", "read_handwriting",
                     "chart_to_table",
                     "bizview_lookup",   # 查业务全景
                     # 查经营提醒（只读）/ 起草记账凭证（只起草·不写任何会计软件）
                     "business_alerts", "voucher_draft"}


def test_management_advice_needs_client() -> None:
    """经营建议需注入 client。"""
    assert "generate_management_advice" in TOOLS_NEED_CLIENT


@pytest.mark.asyncio
async def test_run_tool_dispatches(monkeypatch) -> None:
    """run_tool 分发到对应函数（mock 不连库）。"""
    async def fake(**kwargs: object) -> dict[str, object]:
        return {"ok": True}
    monkeypatch.setitem(tool_runner.TOOL_DISPATCH, "analyze_inventory", fake)
    result = await run_tool("analyze_inventory", {})
    assert result["ok"] is True


@pytest.mark.asyncio
async def test_run_tool_unknown_returns_error() -> None:
    """未知工具返回 error。"""
    result = await run_tool("nope", {})
    assert "error" in result
