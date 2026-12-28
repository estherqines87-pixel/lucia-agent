"""逐客户跟进明细/查漏。

背景：例行巡检时 Iris 只有群体分布工具（analyze_customers），拿不到「哪个客户被漏了」的
逐客户依据，只能诚实说"查不出结论"。本工具补上明细层——每客户的最后成交距今/协议到期/
档案完整度，三类缺口直接给出名单，让"查漏"有真依据。

价格红线正交：**绝不带任何价格列**（协议只带"有/到期日"，价格字段一概不查）；纯本地库只读。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.db.db_client import get_connection


async def list_follow_up_gaps(stale_days: int = 30, limit: int = 15) -> dict[str, Any]:
    """逐客户查漏：①重点客户(VIP/A级)超期未成交 ②协议临期/已到期 ③档案缺关键字段。

    返回三类名单（各截前 limit 条）+ 总量，让判断"有没有被漏掉的事"有真依据。
    """
    stale_days = max(7, min(365, int(stale_days)))
    limit = max(1, min(50, int(limit)))
    # F3 多租户隔离（补漏）：原来全表无过滤——中央多租户栈上会把别家客户名单当"跟进缺口"报出来。单租户 tenant_and 恒空=零改
    # 动；解析不出→空（宁空不串）。
    from poc_pharma.shared import operator_context, tenant
    _eid = await tenant.current_eid(operator=operator_context.get_operator() or None)

    def _t(params: list, alias: str = "") -> str:
        return tenant.tenant_and(_eid, params, alias=alias)

    from poc_pharma.shared import customer_touch

    async with get_connection() as conn:
        # 时间戳：名单每行带「最近联系 X 天前/从未」。老库先幂等补列；补不上（无 DDL 权限）就选 NULL 顶位=全部显示「从未」，名
        # 单主功能不受影响。
        lc = "c.last_contact_at" if await customer_touch.ensure_cols(conn) else "NULL::timestamptz"
        # ① 重点客户超期未成交：VIP 或 A 级，最后订单距今超 stale_days 天（含从未成交）
        p1: list = [stale_days, limit]
        f1 = _t(p1, alias="c.")
        stale = await conn.fetch(
            f"""
            SELECT c.customer_name, c.tier, c.is_vip,
                   MAX(o.order_date)::date AS last_order,
                   COALESCE(EXTRACT(DAY FROM NOW() - MAX(o.order_date))::int, -1) AS days_ago,
                   MAX({lc}) AS last_contact
            FROM customers c
            LEFT JOIN orders o ON o.customer_id = c.customer_id
            WHERE (c.is_vip = TRUE OR c.tier = 'A'){f1}
            GROUP BY c.customer_id, c.customer_name, c.tier, c.is_vip
            HAVING MAX(o.order_date) IS NULL
                OR MAX(o.order_date) < NOW() - make_interval(days => $1)
            ORDER BY MAX(o.order_date) ASC NULLS FIRST
            LIMIT $2
            """, *p1)
        # ② 协议临期/已到期（30 天窗）——只带到期日，绝不带协议价
        p2: list = [limit]
        f2 = _t(p2, alias="a.")
        expiring = await conn.fetch(
            f"""
            SELECT DISTINCT c.customer_name, c.tier, a.valid_until, {lc} AS last_contact
            FROM customer_agreements a
            JOIN customers c ON c.customer_id = a.customer_id
            WHERE a.valid_until IS NOT NULL
              AND a.valid_until < CURRENT_DATE + 30{f2}
            ORDER BY a.valid_until ASC
            LIMIT $1
            """, *p2)
        # ③ 档案缺关键字段（没联系人/没电话 → 想跟进都找不到人）
        p3: list = [limit]
        f3 = _t(p3, alias="c.")
        incomplete = await conn.fetch(
            f"""
            SELECT c.customer_name, c.tier,
                   (c.contact_person IS NULL OR c.contact_person = '') AS no_contact,
                   (c.contact_phone IS NULL OR c.contact_phone = '')  AS no_phone,
                   {lc} AS last_contact
            FROM customers c
            WHERE ((c.contact_person IS NULL OR c.contact_person = '')
               OR (c.contact_phone IS NULL OR c.contact_phone = '')){f3}
            ORDER BY c.tier ASC
            LIMIT $1
            """, *p3)

    def _lc(r: Any) -> str:
        try:
            return customer_touch.ago_or_never(r["last_contact"])
        except (KeyError, TypeError):   # 测试桩/老行没这列 → 从未
            return "从未"

    def _stale_row(r: Any) -> dict[str, Any]:
        never = r["last_order"] is None
        return {"客户": r["customer_name"], "等级": r["tier"], "VIP": bool(r["is_vip"]),
                "最后成交": "从未成交" if never else str(r["last_order"]),
                "距今天数": None if never else int(r["days_ago"]),
                "最近联系": _lc(r)}

    return {
        "口径": f"重点客户超期={stale_days}天·协议临期窗=30天",
        "超期未跟进": [_stale_row(r) for r in stale],
        "协议临期或已到期": [{"客户": r["customer_name"], "等级": r["tier"],
                              "到期日": str(r["valid_until"]), "最近联系": _lc(r)} for r in expiring],
        "档案缺失": [{"客户": r["customer_name"], "等级": r["tier"],
                      "缺": "、".join(x for x, y in (("联系人", r["no_contact"]),
                                                     ("电话", r["no_phone"])) if y),
                      "最近联系": _lc(r)}
                     for r in incomplete],
        "合计": {"超期未跟进": len(stale), "协议临期": len(expiring), "档案缺失": len(incomplete)},
    }
