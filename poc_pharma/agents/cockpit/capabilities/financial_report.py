"""财务报表（落地方案 ⑥·Atlas 能力）：营收/回款/客单价/月趋势/Top 销售·客户。

价格红线正交：**只用 `orders.total_amount` 单据级总额**(无行项目·无产品/数量·反推不出任何单价，
见 dashboard_api 价格红线说明)，绝不碰药品单价/进价；所以报表天然不含任何 Rx 价格。
权限：经营财务=boss/manager（与经营数据同口径），RBAC 已归类。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.db.db_client import get_connection


async def generate_financial_report(period_days: int = 180,
                                    eid: int | None = None) -> dict[str, Any]:
    """生成财务概览（近 period_days 天）。全部基于订单单据级金额，价格红线正交。

    eid：Dashboard 会话路径显式传企业号（原来只靠 operator_context 解析，网页端点不设 operator → 多租户下 fail-closed
    恒全零=摆设）；Agent 工具路径不传，照旧走 operator 解析。"""
    days = max(1, int(period_days or 180))
    since = "now() - ($1 * interval '1 day')"
    # F3 多租户隔离：解析调用者企业（单租户/未开多租户→tenant_and 恒空=零改动）
    from poc_pharma.shared import operator_context, tenant
    if eid is None:
        eid = await tenant.current_eid(operator=operator_context.get_operator() or None)

    async with get_connection() as conn:
        def _q(base: str, alias: str = "") -> tuple[str, list]:
            """把租户过滤缀到查询尾部的 WHERE 之后（占位符续 $1=days 之后）。"""
            p: list = [days]
            frag = tenant.tenant_and(eid, p, alias=alias)
            return base + frag, p

        q, p = _q(
            "SELECT COUNT(*) cnt, COALESCE(SUM(total_amount),0) revenue, "
            "COALESCE(SUM(total_amount) FILTER (WHERE status IN ('paid','completed')),0) collected, "
            "COALESCE(SUM(total_amount) FILTER (WHERE status IN ('shipped','pending')),0) outstanding "
            f"FROM orders WHERE order_date >= {since}")
        ov = await conn.fetchrow(q, *p)
        q, p = _q(
            "SELECT to_char(order_date,'YYYY-MM') m, COUNT(*) cnt, COALESCE(SUM(total_amount),0) rev "
            f"FROM orders WHERE order_date >= {since}")
        months = await conn.fetch(q + " GROUP BY m ORDER BY m", *p)
        q, p = _q(
            "SELECT COALESCE(sales_person,'(未填)') sp, COUNT(*) cnt, COALESCE(SUM(total_amount),0) rev "
            f"FROM orders WHERE order_date >= {since}")
        sales = await conn.fetch(q + " GROUP BY sp ORDER BY rev DESC LIMIT 5", *p)
        q, p = _q(
            "SELECT c.customer_name nm, COUNT(*) cnt, COALESCE(SUM(o.total_amount),0) rev "
            "FROM orders o JOIN customers c ON c.customer_id=o.customer_id "
            f"WHERE o.order_date >= {since}", alias="o.")
        custs = await conn.fetch(q + " GROUP BY c.customer_name ORDER BY rev DESC LIMIT 5", *p)
    cnt = int(ov["cnt"] or 0)
    revenue = float(ov["revenue"] or 0)
    collected = float(ov["collected"] or 0)
    return {
        "period_days": days,
        "orders": cnt,
        "revenue": round(revenue, 2),
        "collected": round(collected, 2),
        "outstanding": round(float(ov["outstanding"] or 0), 2),
        "avg_order": round(revenue / cnt, 2) if cnt else 0.0,
        "collection_rate": round(collected / revenue, 3) if revenue else 0.0,
        "monthly": [{"month": m["m"], "orders": int(m["cnt"]), "revenue": round(float(m["rev"]), 2)}
                    for m in months],
        "top_sales": [{"name": s["sp"], "orders": int(s["cnt"]), "revenue": round(float(s["rev"]), 2)}
                      for s in sales],
        "top_customers": [{"name": c["nm"], "orders": int(c["cnt"]), "revenue": round(float(c["rev"]), 2)}
                          for c in custs],
        "note": "数据基于订单单据级金额，不含任何受管制品类单价（价格合规正交）。",
    }
