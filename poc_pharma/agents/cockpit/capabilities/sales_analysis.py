"""能力 4: 销售订单分析（基于真实 orders 表）。

照 analyze_inventory 样式：连库统计 + 返回结构化 dict。
统计维度：总销售额/订单数/客单价、按状态分布、近6月趋势、TOP销售员、TOP客户。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.db.db_client import get_connection
from poc_pharma.shared import money as _money  # #21 多币种：金额符号只从这一处来


async def analyze_sales() -> dict[str, Any]:
    """销售订单分析（基于真实 orders 表）。

    Returns:
        {
          "summary": str,
          "overview": {订单数/总销售额/客单价/已成交额},
          "by_status": [...],
          "monthly_trend": [...],
          "top_sales": [...],
          "top_customers": [...],
        }
    """
    # F3 多租户隔离（补漏）：本能力原来全表无过滤——中央多租户栈上A 企业的 Atlas 能聚合到 B 企业订单（跨租户读穿）；单租户/
    # 未开多租户 tenant_and 恒空=零改动。
    from poc_pharma.shared import operator_context, tenant
    _eid = await tenant.current_eid(operator=operator_context.get_operator() or None)

    def _t(alias: str = "") -> tuple[str, list[Any]]:
        """企业过滤片段（多租户按 eid，单租户空；eid 解析不出→AND FALSE fail-closed）。"""
        p: list[Any] = []
        return tenant.tenant_and(_eid, p, alias=alias), p

    async with get_connection() as conn:
        # 1. 总览
        f, p = _t()
        ov = await conn.fetchrow(f"""
            SELECT
                COUNT(*) AS order_count,
                COALESCE(SUM(total_amount),0)::numeric(14,2) AS total_amount,
                COALESCE(AVG(total_amount),0)::numeric(12,2) AS avg_amount,
                COALESCE(SUM(total_amount) FILTER (WHERE status IN ('completed','paid','shipped')),0)::numeric(14,2) AS settled_amount
            FROM orders WHERE TRUE{f}
        """, *p)
        # 2. 按状态
        f, p = _t()
        status_rows = await conn.fetch(f"""
            SELECT status, COUNT(*) AS cnt, COALESCE(SUM(total_amount),0)::numeric(14,2) AS amt
            FROM orders WHERE TRUE{f} GROUP BY status ORDER BY cnt DESC
        """, *p)
        by_status = [
            {"status": r["status"], "count": r["cnt"], "amount": float(r["amt"])}
            for r in status_rows
        ]
        # 3. 近6月趋势
        f, p = _t()
        trend_rows = await conn.fetch(f"""
            SELECT to_char(date_trunc('month', order_date),'YYYY-MM') AS month,
                   COUNT(*) AS cnt, COALESCE(SUM(total_amount),0)::numeric(14,2) AS amt
            FROM orders
            WHERE order_date >= now() - interval '6 months'{f}
            GROUP BY 1 ORDER BY 1
        """, *p)
        monthly_trend = [
            {"month": r["month"], "count": r["cnt"], "amount": float(r["amt"])}
            for r in trend_rows
        ]
        # 4. TOP销售员
        f, p = _t()
        sales_rows = await conn.fetch(f"""
            SELECT sales_person, COUNT(*) AS cnt, COALESCE(SUM(total_amount),0)::numeric(14,2) AS amt
            FROM orders WHERE sales_person IS NOT NULL{f}
            GROUP BY sales_person ORDER BY amt DESC LIMIT 5
        """, *p)
        top_sales = [
            {"sales_person": r["sales_person"], "order_count": r["cnt"], "amount": float(r["amt"])}
            for r in sales_rows
        ]
        # 5. TOP客户(关联客户名/等级)
        f, p = _t(alias="o.")
        cust_rows = await conn.fetch(f"""
            SELECT o.customer_id, c.customer_name, c.tier,
                   COUNT(*) AS cnt, COALESCE(SUM(o.total_amount),0)::numeric(14,2) AS amt
            FROM orders o JOIN customers c ON o.customer_id = c.customer_id
            WHERE TRUE{f}
            GROUP BY o.customer_id, c.customer_name, c.tier
            ORDER BY amt DESC LIMIT 5
        """, *p)
        top_customers = [
            {"customer_id": r["customer_id"], "name": r["customer_name"],
             "tier": r["tier"], "order_count": r["cnt"], "amount": float(r["amt"])}
            for r in cust_rows
        ]

    order_count = ov["order_count"]
    total = float(ov["total_amount"])
    avg = float(ov["avg_amount"])
    settled = float(ov["settled_amount"])
    summary = (
        f"{order_count} 笔订单 | 总额 {_money.fmt(total, digits=0)} | 客单价 {_money.fmt(avg, digits=0)} "
        f"| 已成交(含已付/已发) {_money.fmt(settled, digits=0)}"
    )
    return {
        "summary": summary,
        "overview": {
            "order_count": order_count,
            "total_amount": total,
            "avg_amount": avg,
            "settled_amount": settled,
        },
        "by_status": by_status,
        "monthly_trend": monthly_trend,
        "top_sales": top_sales,
        "top_customers": top_customers,
    }
