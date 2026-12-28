"""Iris tool_runner 测试（A-5）。"""
from __future__ import annotations

import pytest

from poc_pharma.agents.client import tool_runner
from poc_pharma.agents.client.tool_runner import CLIENT_TOOLS, run_tool


def test_client_tools_has_ten() -> None:
    """Iris 工具全部登记（含 KB 检索 + 拜访 + 客户画像录读 + VIP 建档/简报 + 给客户点咖啡）。"""
    names = {t["name"] for t in CLIENT_TOOLS}
    assert names == {
        "generate_follow_up_email",
        "record_lead",
        "analyze_customers",
        "export_analytics_to_bitable",
        "record_follow_up_action",
        "lookup_customer_by_id",
        "search_knowledge_base",
        "web_lookup",  # 联网查公开信息
        "track_shipment",  # 查快递物流
        "lookup_crm", "log_to_crm",  # 查 CRM / 起草写回（只出确认卡）
        "schedule_customer_visit",
        "update_customer_profile",
        "icp_review",          # ICP 客群分级
        "icp_profile_page",    # 理想客户画像页
        "get_customer_profile",
        "set_customer_loyalty",
        "vip_customer_brief",
        "list_follow_up_gaps",
        "run_vip_outreach",
        "coffee_tools",
        "coffee_call",
        "sync_agreement_ledger",  # 客户协议台账同步(价格红线:处方药协议价留空)
        # 改价通道(老板直办/其他人落审批·受管制品类拒绝)
        "set_product_price", "set_agreement_price", "cancel_price", "set_product_status",
        "price_history",
        "renew_agreement",  # 协议一键续签(价格补充·同价插新协议·审批沿用改价通道)
        # 价格补充 组(阶梯价/按折扣录活动/品类活动/计价单位/协议起订量)
        "set_price_tiers", "set_promo_by_discount", "set_category_promo", "cancel_category_promo",
        "set_product_unit", "set_agreement_min_qty",
        "delegate_subtasks",
        "get_my_goal", "update_my_goal",  # 长期目标
        "deep_research",
        "search_past_chats", "recent_chats",  # 查以前的对话
        "team_insight",  # 读 Atlas 算的流失风险与价值分层
        "extract_document_fields",  # 名片 / 营业执照拆字段（本人确认后入台账）
        "bizview_lookup",  # 查业务全景
    }


@pytest.mark.asyncio
async def test_run_tool_dispatches(monkeypatch) -> None:
    """run_tool 分发到对应函数（mock 不连库）。"""
    async def fake(**kwargs: object) -> dict[str, object]:
        return {"ok": True, "got": kwargs}
    monkeypatch.setitem(tool_runner.TOOL_DISPATCH, "analyze_customers", fake)
    result = await run_tool("analyze_customers", {})
    assert result["ok"] is True


@pytest.mark.asyncio
async def test_run_tool_unknown_returns_error() -> None:
    """未知工具返回 error。"""
    result = await run_tool("nope", {})
    assert "error" in result
