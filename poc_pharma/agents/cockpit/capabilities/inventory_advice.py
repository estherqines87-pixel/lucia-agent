"""能力 2: 库存建议（A任务 - 基于真实 stock 字段升级版）

升级前：按 category 数 SKU + 平均价格（不查 stock）
升级后：用真实 stock 字段做完整库存预警
- 缺货警报 (stock=0)
- 危急库存 (stock<10)
- 偏低库存 (stock<50)
- (stock>3000 + 高价值)
- Top 5 急需补货
"""
from __future__ import annotations

from typing import Any

from poc_pharma.db.db_client import current_price_join, ensure_price_schema, get_connection
from poc_pharma.shared.rx_categories import sensitive_categories

# 价格模型：一品多行(活动/历史)只取当前正常价一行，库存价值不算重
_CUR_PRICE = current_price_join("p")

# 价格红线：本工具结果直达 Atlas 聊天与库存台账，且不带 is_prescription结构化标记（带了会让 filter_rx_price 把含 OTC 价
# 的正常库存报告整条误杀）——所以处方药/管制/麻醉品类的进价必须在「源头」置 None，让数字根本不存在。
_RX_PRICE_NOTE = "受管制/敏感品类，依规不展示进价"


async def analyze_inventory() -> dict[str, Any]:
    """库存分析与建议（基于真实 stock 字段）

    Returns:
        {
            "summary": str,
            "categories": [...],
            "stock_alerts": {
                "out_of_stock": [...],     # 缺货
                "critical": [...],          # 危急
                "low": [...],               # 偏低
                "overstock"
            },
            "stats": {
                "out_count", "critical_count", "low_count", "overstock_count",
                "total_stock_value",
            },
            "top_urgent_restock": [...],
            "top_overstock_risk": [...],
        }
    """
    # F3 多租户隔离：解析调用者企业（单租户/未开多租户→tenant_and 恒空=零改动）
    from poc_pharma.shared import operator_context, tenant
    _eid = await tenant.current_eid(operator=operator_context.get_operator() or None)

    def _pw(alias: str = "") -> tuple[str, list]:
        """products 企业过滤片段（多租户按 eid，单租户空）。"""
        p: list = []
        return tenant.tenant_and(_eid, p, alias=alias), p

    await ensure_price_schema()   # 老库补列（LATERAL 用到 voided_at/effective_to）
    async with get_connection() as conn:
        # 1. 按类别统计 + 库存维度
        f, pa = _pw("p.")
        category_rows = await conn.fetch(
            "SELECT p.category, COUNT(*) cnt, AVG(pr.factory_price)::numeric(10,2) avg_price, "
            "MIN(pr.factory_price) min_price, MAX(pr.factory_price) max_price, "
            "SUM(p.stock) total_stock, AVG(p.stock)::int avg_stock, "
            "COUNT(*) FILTER (WHERE p.stock = 0) out_of_stock_count, "
            "COUNT(*) FILTER (WHERE p.stock < 10 AND p.stock > 0) critical_count, "
            "COUNT(*) FILTER (WHERE p.stock >= 10 AND p.stock < 50) low_count "
            "FROM products p " + _CUR_PRICE + " "
            f"WHERE TRUE{f} GROUP BY p.category ORDER BY cnt DESC", *pa)
        categories = []
        for r in category_rows:
            cnt = r["cnt"]
            out_cnt = r["out_of_stock_count"]
            crit_cnt = r["critical_count"]
            low_cnt = r["low_count"]

            # 升级版建议规则（基于真实 stock）
            if out_cnt > 0:
                rec = f"⚠️ {out_cnt}个缺货,需立即补货"
            elif crit_cnt > 2:
                rec = f"⚠️ {crit_cnt}个危急库存,本周必补"
            elif low_cnt > 5:
                rec = f"📦 {low_cnt}个库存偏低,本月补充"
            elif r["avg_stock"] > 3000:
                rec = "📉 平均库存偏高,警惕积压"
            elif cnt < 50:
                rec = "📊 产品线偏少,考虑扩充"
            else:
                rec = "✅ 库存健康"

            is_rx_cat = str(r["category"]) in sensitive_categories()
            categories.append({
                "name": r["category"],
                "count": cnt,
                "total_stock": int(r["total_stock"] or 0),
                "avg_stock": int(r["avg_stock"] or 0),
                "out_of_stock_count": out_cnt,
                "critical_count": crit_cnt,
                "low_count": low_cnt,
                # Rx 品类不出价格统计（min/max 即单品真实价，avg 也属管控信息）
                "avg_factory_price": None if is_rx_cat else float(r["avg_price"]),
                "min_price": None if is_rx_cat else float(r["min_price"]),
                "max_price": None if is_rx_cat else float(r["max_price"]),
                **({"price_note": _RX_PRICE_NOTE} if is_rx_cat else {}),
                "recommendation": rec,
            })

        # 2. 缺货产品清单（stock=0）
        f, pa = _pw()
        out_rows = await conn.fetch(
            "SELECT product_id, product_name, category, stock FROM products "
            f"WHERE stock = 0{f} ORDER BY product_name LIMIT 20", *pa)
        out_of_stock = [
            {"id": r["product_id"], "name": r["product_name"], "category": r["category"]}
            for r in out_rows
        ]

        # 3. 危急库存（1-9）
        f, pa = _pw()
        critical_rows = await conn.fetch(
            "SELECT product_id, product_name, category, stock FROM products "
            f"WHERE stock > 0 AND stock < 10{f} ORDER BY stock ASC LIMIT 20", *pa)
        critical = [
            {"id": r["product_id"], "name": r["product_name"], "category": r["category"], "stock": r["stock"]}
            for r in critical_rows
        ]

        # 4. 偏低库存（10-49）
        f, pa = _pw()
        low_rows = await conn.fetch(
            "SELECT product_id, product_name, category, stock FROM products "
            f"WHERE stock >= 10 AND stock < 50{f} ORDER BY stock ASC LIMIT 20", *pa)
        low = [
            {"id": r["product_id"], "name": r["product_name"], "category": r["category"], "stock": r["stock"]}
            for r in low_rows
        ]

        # 5. 高价值）
        f, pa = _pw("p.")
        overstock_rows = await conn.fetch(
            "SELECT p.product_id, p.product_name, p.category, p.stock, pr.factory_price "
            "FROM products p " + _CUR_PRICE + " "
            f"WHERE p.stock > 3000{f} ORDER BY p.stock * pr.factory_price DESC LIMIT 10", *pa)
        overstock = []
        for r in overstock_rows:
            is_rx = str(r["category"]) in sensitive_categories()
            overstock.append({
                "id": r["product_id"],
                "name": r["product_name"],
                "category": r["category"],
                "stock": r["stock"],
                "price": None if is_rx else float(r["factory_price"]),
                "tied_value": None if is_rx else float(r["stock"]) * float(r["factory_price"]),
                **({"price_note": _RX_PRICE_NOTE} if is_rx else {}),
            })

        # 6. Top 5 急需补货（缺货+危急中价格最高的）
        f, pa = _pw("p.")
        urgent_rows = await conn.fetch(
            "SELECT p.product_id, p.product_name, p.category, p.stock, pr.factory_price "
            "FROM products p " + _CUR_PRICE + " "
            f"WHERE p.stock < 10{f} ORDER BY pr.factory_price DESC LIMIT 5", *pa)
        top_urgent = []
        for r in urgent_rows:
            is_rx = str(r["category"]) in sensitive_categories()
            top_urgent.append({
                "id": r["product_id"],
                "name": r["product_name"],
                "stock": r["stock"],
                "price": None if is_rx else float(r["factory_price"]),
                **({"price_note": _RX_PRICE_NOTE} if is_rx else {}),
                "reason": "缺货" if r["stock"] == 0 else f"仅剩{r['stock']}件",
            })

        # 7. 整体统计
        f, pa = _pw()
        stats_row = await conn.fetchrow(
            "SELECT COUNT(*) FILTER (WHERE stock = 0) AS out_count, "
            "COUNT(*) FILTER (WHERE stock > 0 AND stock < 10) AS critical_count, "
            "COUNT(*) FILTER (WHERE stock >= 10 AND stock < 50) AS low_count, "
            "COUNT(*) FILTER (WHERE stock > 3000) AS overstock_count, "
            "COUNT(*) AS total_products, SUM(stock) AS total_stock_units "
            f"FROM products WHERE TRUE{f}", *pa)

    # 8. 摘要
    out_count = stats_row["out_count"]
    crit_count = stats_row["critical_count"]
    low_count_total = stats_row["low_count"]
    overstock_count = stats_row["overstock_count"]
    summary_parts = [f"{len(categories)} 类产品 / {sum(c['count'] for c in categories)} 个 SKU"]
    if out_count > 0:
        summary_parts.append(f"⚠️ {out_count}个缺货")
    if crit_count > 0:
        summary_parts.append(f"🔴 {crit_count}个危急")
    if low_count_total > 0:
        summary_parts.append(f"🟡 {low_count_total}个偏低")
    if overstock_count > 0:
        summary_parts.append(f"📉 {overstock_count}个积压风险")
    summary = " | ".join(summary_parts)

    result: dict[str, Any] = {
        "summary": summary,
        "categories": categories,
        "stock_alerts": {
            "out_of_stock": out_of_stock,
            "critical": critical,
            "low": low,
            "overstock": overstock,
        },
        "stats": {
            "out_count": out_count,
            "critical_count": crit_count,
            "low_count": low_count_total,
            "overstock_count": overstock_count,
            "total_products": stats_row["total_products"],
            "total_stock_units": int(stats_row["total_stock_units"] or 0),
        },
        "top_urgent_restock": top_urgent,
        "top_overstock_risk": overstock[:5],
    }

    # 方案B：库存建议成功后自动记台账（失败不影响主体）
    try:
        from poc_pharma.agents.cockpit.capabilities.inventory_advice_to_bitable import (
            record_inventory_advice_to_bitable,
        )
        await record_inventory_advice_to_bitable(
            summary=summary,
            categories=categories,
            high_value_products=top_urgent,  # 用 top_urgent 替代旧的 high_value
            out_count=result["stats"]["out_count"],
            critical_count=result["stats"]["critical_count"],
            low_count=result["stats"]["low_count"],
            overstock_count=result["stats"]["overstock_count"],
        )
    except Exception as e:  # noqa: BLE001
        print(f"[库存建议台账] 记录失败（不影响主体）: {e}")

    from poc_pharma.feishu.ledger_links import ledger_link
    result["ledger_link"] = ledger_link("库存建议台账")
    return result
