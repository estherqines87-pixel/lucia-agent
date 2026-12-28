"""能力 3: 销售分析（PostgreSQL 聚合）

Phase 2
- 客户分级统计
- VIP 客户协议数
- 行业分布
"""

from __future__ import annotations

from typing import Any

from poc_pharma.db.db_client import get_connection


async def analyze_customers() -> dict[str, Any]:
    """客户群体分析

    Returns:
        {
            "total_customers": int,
            "by_type": {类型: N, ...},
            "by_tier": {A: N, B: N, C: N},
            "vip_count": int,
            "vip_with_agreements": int,
            "top_vips": [{"name": str, "agreements": int}],
        }
    """
    # F3 多租户隔离：解析调用者企业（单租户/未开多租户→tenant_and 恒空=零改动）
    from poc_pharma.shared import operator_context, tenant
    eid = await tenant.current_eid(operator=operator_context.get_operator() or None)

    async with get_connection() as conn:
        def _w(alias: str = "") -> tuple[str, list]:
            """返回 (WHERE/AND 片段, 参数)——多租户按企业过滤，单租户空。"""
            p: list = []
            frag = tenant.tenant_and(eid, p, alias=alias)
            return frag, p

        # 总客户数
        f, p = _w()
        total = await conn.fetchval(
            f"SELECT COUNT(*) FROM customers WHERE TRUE{f}", *p)

        # 按类型
        f, p = _w()
        type_rows = await conn.fetch(
            f"SELECT customer_type, COUNT(*) cnt FROM customers WHERE TRUE{f} "
            "GROUP BY customer_type", *p)
        by_type = {r["customer_type"]: r["cnt"] for r in type_rows}

        # 按等级
        f, p = _w()
        tier_rows = await conn.fetch(
            f"SELECT tier, COUNT(*) cnt FROM customers WHERE TRUE{f} "
            "GROUP BY tier ORDER BY tier", *p)
        by_tier = {r["tier"]: r["cnt"] for r in tier_rows}

        # VIP 数
        f, p = _w()
        vip_count = await conn.fetchval(
            f"SELECT COUNT(*) FROM customers WHERE is_vip = TRUE{f}", *p)

        # VIP 有协议的数
        f, p = _w()
        vip_with_agreements = await conn.fetchval(
            f"SELECT COUNT(DISTINCT customer_id) FROM customer_agreements WHERE TRUE{f}", *p)

        # Top 5 VIP（按协议数）
        f, p = _w("c.")
        top_rows = await conn.fetch(
            "SELECT c.customer_name, c.tier, COUNT(a.agreement_id) cnt "
            "FROM customers c LEFT JOIN customer_agreements a ON c.customer_id = a.customer_id "
            f"WHERE c.is_vip = TRUE{f} "
            "GROUP BY c.customer_id, c.customer_name, c.tier ORDER BY cnt DESC LIMIT 5", *p)
        top_vips = [
            {"name": r["customer_name"], "tier": r["tier"], "agreements": r["cnt"]}
            for r in top_rows
        ]

    return {
        "total_customers": total,
        "by_type": by_type,
        "by_tier": by_tier,
        "vip_count": vip_count,
        "vip_with_agreements": vip_with_agreements,
        "top_vips": top_vips,
    }
