"""能力 3: 经营决策建议（Claude API + 数据）

Phase 3
"""

from __future__ import annotations

from typing import Any

from poc_pharma.db.db_client import current_price_join, ensure_price_schema, get_connection
from poc_pharma.shared import brain_tiers as _bt
from poc_pharma.shared import money as _money  # #21 多币种：金额符号只从这一处来
from poc_pharma.shared.llm_client import AsyncAnthropic

_CUR_PRICE = current_price_join("p")


async def generate_management_advice(
    focus_area: str = "overall",
    anthropic_client: AsyncAnthropic | None = None,
    model: str = _bt.STD,
) -> dict[str, Any]:
    """生成经营决策建议

    Args:
        focus_area: 关注领域（overall/sales/customer/inventory）
        anthropic_client: Claude client（可选）
        model: 模型

    Returns:
        {"advice": str, "data_basis": dict, "focus_area": str}
    """
    # F3 多租户隔离（补漏）：原来全表无过滤——中央多租户栈上跨企业聚合。单租户 tenant_and 恒空=零改动；解析不出→空（宁空不串）。
    from poc_pharma.shared import operator_context, tenant
    _eid = await tenant.current_eid(operator=operator_context.get_operator() or None)

    def _t(alias: str = "") -> tuple[str, list]:
        p: list = []
        return tenant.tenant_and(_eid, p, alias), p

    # 1. 收集数据
    await ensure_price_schema()   # 老库补列（LATERAL 用到 voided_at/effective_to）
    async with get_connection() as conn:
        f, p = _t()
        total_customers = await conn.fetchval(f"SELECT COUNT(*) FROM customers WHERE TRUE{f}", *p)
        f, p = _t()
        vip_count = await conn.fetchval(
            f"SELECT COUNT(*) FROM customers WHERE is_vip = TRUE{f}", *p)
        f, p = _t()
        total_products = await conn.fetchval(f"SELECT COUNT(*) FROM products WHERE TRUE{f}", *p)
        f, p = _t("p.")   # 价格模型：一品只算当前正常价一行（活动/历史/作废不算进均价）
        avg_price = await conn.fetchval(
            f"SELECT AVG(pr.factory_price)::numeric(10,2) FROM products p {_CUR_PRICE} WHERE TRUE{f}", *p)
        f, p = _t()
        agreements = await conn.fetchval(
            f"SELECT COUNT(*) FROM customer_agreements WHERE TRUE{f}", *p)

    data_basis = {
        "total_customers": total_customers,
        "vip_count": vip_count,
        # 鲁棒性：空 DB(total=0) 除零保护，不崩
        "vip_ratio": f"{vip_count / total_customers * 100:.1f}%" if total_customers else "暂无客户数据",
        "total_products": total_products,
        "avg_factory_price": float(avg_price) if avg_price else 0,
        "agreements": agreements,
    }

    # 2. 生成建议（Claude 调用 or stub）
    if anthropic_client is None:
        # Stub 模式（结论 + 建议）
        advice = (
            f"【结论】整体经营稳健。{total_customers} 客户 / {vip_count} VIP ({data_basis['vip_ratio']})。\n\n"
            f"【关键数据】\n"
            f"- 客户基数: {total_customers}\n"
            f"- VIP 客户: {vip_count} 个\n"
            f"- 产品线: {total_products} SKU\n"
            f"- 平均出厂价: {_money.fmt(data_basis['avg_factory_price'])}\n\n"
            f"【建议】\n"
            f"1. VIP 关系维护 - {agreements} 个协议价覆盖完整，定期复审\n"
            f"2. 客户升级 - B 级客户提升到 A 级 VIP 是核心增长点\n"
            f"3. 产品组合 - 5 大类目齐全，可加强组合销售\n"
            f"4. 风险控制 - 监控价格波动，确保盈利率\n"
        )
    else:
        prompt = (
            f"作为 20 年经验的企业经营顾问，基于以下数据给老板 3 条建议:\n"
            f"客户数: {total_customers} / VIP: {vip_count} / 产品 SKU: {total_products}\n"
            f"关注: {focus_area}\n"
            f"要求: 结论先行 / 数据支撑 / actionable / 不超 200 字"
        )
        response = await anthropic_client.messages.create(
            model=model,
            max_tokens=2048,
            messages=[{"role": "user", "content": prompt}],
        )
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(response, "cockpit")   # 补计费
        from poc_pharma.shared.model_compat import first_block
        text_content = first_block(response)   # 按块类型取（5.5 回复开头可能是思考块）
        advice = str(text_content.text) if hasattr(text_content, "text") else str(text_content)

    # 方案B：经营建议成功后自动记台账+创建飞书云文档（失败不影响主体）
    try:
        from poc_pharma.agents.cockpit.capabilities.management_advice_to_bitable import (
            record_management_advice_to_bitable,
        )
        await record_management_advice_to_bitable(
            advice=advice,
            focus_area=focus_area,
            data_basis=data_basis,
        )
    except Exception as e:  # noqa: BLE001
        print(f"[经营建议台账] 记录失败（不影响主体）: {e}")
    from poc_pharma.feishu.ledger_links import ledger_footer
    return {
        "advice": advice + ledger_footer("经营建议台账"),
        "data_basis": data_basis,
        "focus_area": focus_area,
    }
