"""能力: 经营驾驶舱晨报 (D任务)
========================================
老板每天早上 8:00 一眼看到全公司经营状态:
- 库存预警 (复用 analyze_inventory)
- 客户分级 (200客户/VIP/A/B/C级分布)
- 业务趋势 (本月新签协议)
- 飞书台账概览 (10台账数据量)

输出 markdown,自动推送飞书群
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from poc_pharma.db.db_client import ensure_price_schema, get_connection, sql_today
from poc_pharma.feishu import workspace as _ws
from poc_pharma.shared import money as _money  # #21 多币种：金额符号只从这一处来
from poc_pharma.shared.company_identity import company_display_name
from poc_pharma.shared.rx_categories import refresh_extra, sensitive_categories


def _type_dist_rows(type_rows: list, total: int) -> str:
    """客户类型分布表行（行业中性·按实际 customer_type 动态渲染）。空→占位一行不崩。"""
    if not total or not type_rows:
        return "| — | 0 | 0% |\n"
    out = ""
    for r in type_rows:
        pct = r["n"] / total * 100 if total else 0
        out += f"| {r['t']} | {r['n']} | {pct:.0f}% |\n"
    return out

# 飞书台账蓝链——每次调用现读（env→Redis 回退），绝不 import 时固化（功能审计）。
def _lurl(slug: str) -> str:
    return f"{_ws.ledger_base_url()}?table={_ws.table_id(slug)}"


async def generate_morning_briefing() -> dict[str, Any]:
    """生成经营驾驶舱晨报

    Returns:
        {
            "briefing_text": str,  # Markdown 完整内容
            "kpis": {...},         # 关键数字
            "alerts": [...],       # 红色预警
        }
    """
    # F3 多租户隔离（补漏）：原来全表无过滤——中央多租户栈上晨报会把所有企业的库存/客户/协议聚成一份（跨租户读穿）。面板路径
    # 带 operator → 解析出企业；纯定时任务解析不出 → tenant_and 给 AND FALSE（宁空不串）；单租户恒空片段=零改动。
    from poc_pharma.shared import operator_context, tenant
    _eid = await tenant.current_eid(operator=operator_context.get_operator() or None)

    def _t(alias: str = "") -> tuple[str, list[Any]]:
        p: list[Any] = []
        return tenant.tenant_and(_eid, p, alias=alias), p

    await ensure_price_schema()   # 老库补列（LATERAL 用到 voided_at/effective_to）
    _sql_today = sql_today()      # #12 应用时区的今天
    async with get_connection() as conn:
        # 1. 库存预警 (复用 analyze_inventory 的核心 SQL)
        f, p = _t()
        inv_row = await conn.fetchrow(f"""
            SELECT
                COUNT(*) FILTER (WHERE stock = 0) AS out_count,
                COUNT(*) FILTER (WHERE stock > 0 AND stock < 10) AS critical_count,
                COUNT(*) FILTER (WHERE stock >= 10 AND stock < 50) AS low_count,
                COUNT(*) FILTER (WHERE stock > 3000) AS overstock_count,
                COALESCE(SUM(stock), 0) AS total_units   -- 终审F6:零行时SUM=NULL·渲染层千分位格式化直接崩=整份晨报难产
            FROM products WHERE TRUE{f}
        """, *p)

        # 2. 客户结构（行业中性：类型分布按库里实际 customer_type 动态聚合，不写死行业分类）
        f, p = _t()
        cust_row = await conn.fetchrow(f"""
            SELECT
                COUNT(*) total,
                COUNT(*) FILTER (WHERE is_vip = TRUE) vip
            FROM customers WHERE TRUE{f}
        """, *p)
        f, p = _t()
        type_rows = await conn.fetch(f"""
            SELECT COALESCE(NULLIF(customer_type, ''), '其他') AS t, COUNT(*) AS n
            FROM customers WHERE TRUE{f} GROUP BY 1 ORDER BY n DESC LIMIT 5
        """, *p)

        # 3. 协议趋势 (本月新签 vs 总数)
        f, p = _t()
        agr_row = await conn.fetchrow(f"""
            SELECT
                COUNT(*) total,
                COUNT(*) FILTER (WHERE valid_until >= NOW()) active,
                AVG(agreed_price)::numeric(10,2) avg_price
            FROM customer_agreements WHERE TRUE{f}
        """, *p)

        # 4. 紧急补货 Top 3（带品类：处方药/管制/麻醉行渲染时不出进价——晨报直发群，
        #    绕过 filter_rx_price，必须源头不出 Rx 价；排序仍按价值选品，不泄具体数字）
        f, p = _t(alias="p.")
        urgent = await conn.fetch(f"""
            SELECT p.product_name, p.stock, p.category, pr.factory_price
            FROM products p
            JOIN LATERAL (SELECT * FROM prices x WHERE x.product_id = p.product_id AND x.voided_at IS NULL AND x.effective_from <= {_sql_today}  AND x.effective_to IS NULL ORDER BY x.effective_from DESC, x.price_id DESC LIMIT 1) pr ON TRUE  -- 2026-10-08 价格模型：一品多行只取当前正常价
            WHERE p.stock < 10{f}
            ORDER BY pr.factory_price DESC
            LIMIT 3
        """, *p)

    # 晨报直发群、绕过 filter_rx_price 出口过滤，进价隐藏全靠下面的品类判定——
    # 必须用 sensitive_categories()(默认∪企业叠加)而非冻结的 RX_CATEGORIES，否则企业自配的
    # 敏感品类进价会直漏内部群。查前先刷企业叠加名单(读 Redis·≤1ms·同 price_lookup 口径)。
    await refresh_extra()
    _sensitive = sensitive_categories()

    # 装配晨报
    today = datetime.now().strftime("%Y-%m-%d %A")

    alerts = []
    if inv_row["out_count"] > 0:
        alerts.append(f"🔴 {inv_row['out_count']}个产品断货")
    if inv_row["critical_count"] > 0:
        alerts.append(f"🟠 {inv_row['critical_count']}个产品库存危急")
    if inv_row["overstock_count"] > 0:
        alerts.append(f"🟡 {inv_row['overstock_count']}个产品积压风险")

    alert_text = " | ".join(alerts) if alerts else "✅ 无紧急预警"

    # E8：抬头与上面的数据同一家（_eid）；晨报正文只有中文 → 兜底名也用中文（认不出企业 = 原来的「我的企业」）
    company_name = await company_display_name(_eid, lang="zh")

    briefing = f"""# 🌅 经营驾驶舱晨报

**{company_name} · {today}**

> **今日红线：** {alert_text}

---

## 📦 库存健康度

| 维度 | 数量 | 状态 |
|------|------|------|
| 断货 (=0) | {inv_row['out_count']} 个 | {"🔴 立即补货" if inv_row['out_count'] > 0 else "✅"} |
| 危急 (<10) | {inv_row['critical_count']} 个 | {"🟠 本周必补" if inv_row['critical_count'] > 0 else "✅"} |
| 偏低 (<50) | {inv_row['low_count']} 个 | {"🟡 本月补充" if inv_row['low_count'] > 5 else "✅"} |
| 积压 (>3000) | {inv_row['overstock_count']} 个 | {"📉 启动去化" if inv_row['overstock_count'] > 0 else "✅"} |

**总库存：** {inv_row['total_units']:,} 件

🚨 **Top 3 紧急补货：**
"""
    for i, u in enumerate(urgent, 1):
        stock_str = "断货" if u["stock"] == 0 else f"仅剩{u['stock']}件"
        if str(u["category"]) in _sensitive:
            price_str = "（受管制/敏感品类·进价依规不展示）"
        else:
            price_str = f"（进价{_money.fmt(u['factory_price'], digits=0)}）"
        briefing += f"{i}. {u['product_name']} - {stock_str}{price_str}\n"

    briefing += f"""

## 👥 客户结构

| 类型 | 数量 | 占比 |
|------|------|------|
{_type_dist_rows(type_rows, cust_row['total'])}| **VIP客户** | **{cust_row['vip']}** | {(cust_row['vip'] / cust_row['total'] * 100) if cust_row['total'] else 0:.1f}% |
| **总客户** | **{cust_row['total']}** | 100% |

## 📊 业务协议

- **总协议数：** {agr_row['total']} 份
- **当前有效：** {agr_row['active']} 份
- **平均单价：** {_money.fmt(float(agr_row['avg_price'] or 0))}

---

## 🔗 快速导航（10 大业务台账）

**销售前端：**
- 📋 [报价台账]({_lurl('quotation')}) | 📄 [销售合同]({_lurl('contract')})
- 📦 [组合方案]({_lurl('combo')}) | 🎬 [营销PPT]({_lurl('marketing_ppt')}) | 🖼️ [产品图]({_lurl('product_image')})

**客户运营：**
- 👥 [客户跟进]({_lurl('follow_up')}) | 📊 [客户分析]({_lurl('analytics')})

**经营决策：**
- 📈 [经营报告]({_lurl('periodic_report')}) | 📦 [库存建议]({_lurl('inventory')}) | 💡 [经营建议]({_lurl('management_advice')})

---

—— 经营顾问 Atlas （每日 08:00 自动推送）
"""

    return {
        "briefing_text": briefing,
        "kpis": {
            "out_of_stock": inv_row["out_count"],
            "critical": inv_row["critical_count"],
            "total_customers": cust_row["total"],
            "vip_count": cust_row["vip"],
            "total_agreements": agr_row["total"],
            "active_agreements": agr_row["active"],
            "total_stock_units": int(inv_row["total_units"] or 0),
        },
        "alerts": alerts,
    }
