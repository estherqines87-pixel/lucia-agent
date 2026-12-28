"""能力：把「客户协议价」从 DB 同步进飞书「客户协议台账」多维表格（A）。

数据源 = Postgres `customer_agreements`（VIP 专属协议价）JOIN customers/products。

【价格红线·处方药绝不泄价 —— 本能力承重】
customer_agreements.agreed_price 在库里含处方药的协议价，但写进**可见的**飞书台账时，
处方药/管制/麻醉品类**必须留空**（货币字段省略·与飞书「处方药·合规视图」一致）。判定走
`shared/rx_categories.sensitive_categories()`（价格红线单一名单 + 企业自定义扩展）。此为代码兜底、
不交给提示词。非敏感品类（中药/OTC/保健品/医疗器械）照常写真实协议价。
"""
from __future__ import annotations

import os
from typing import Any

from poc_pharma.feishu.bitable_values import ms_timestamp, num
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.ledger_links import ledger_link
from poc_pharma.feishu.ledger_tables import skipped_receipt, upsert_ledger, write_allowed


async def sync_agreement_ledger() -> dict[str, Any]:
    """把全部客户协议同步进「客户协议台账」（幂等·按协议号去重）。返回同步统计。

    价格红线：处方药类协议价留空（rx_price_blanked 计数=本次守住的处方药条数）。中央多租户·托管企业：台账在中央自家飞
    书 → 一行都不读、不写，回执 recorded=False（只在最前面多一道「不写」，下面的价格红线留空逻辑一字不动）。
    """
    if not write_allowed():
        return skipped_receipt(synced=0, total=0, rx_price_blanked=0,
                               ledger_link=ledger_link("客户协议台账"))
    from poc_pharma.db import db_client
    from poc_pharma.shared import rx_categories

    # 价格红线纵深：先刷企业自定义敏感品类（定时进程里 union 可能未加载）。地板(处方药/管制/麻醉)恒在，
    # 刷不到也不影响价格红线底线；这里只为让企业叠加的敏感品类也能及时留空。失败静默。
    try:
        await rx_categories.refresh_extra()
    except Exception:  # noqa: BLE001
        pass
    sens = rx_categories.sensitive_categories()   # 价格红线名单（处方药/管制/麻醉 + 企业扩展）
    # F3 多租户隔离（补漏）：同 sales_order_to_bitable——只缩行数，价格红线留空逻辑一字不动（tenant_and 只会让行更少，绝不可
    # 能让被留空的 Rx 价重新出现）。
    from poc_pharma.shared import operator_context, tenant
    _eid = await tenant.current_eid(operator=operator_context.get_operator() or None)
    _p: list = []
    _f = tenant.tenant_and(_eid, _p, alias="a.")
    async with db_client.get_connection() as conn:
        rows = await conn.fetch(
            f"""
            SELECT a.agreement_id, a.customer_id, c.customer_name,
                   p.product_name, p.category, a.agreed_price, a.valid_from, a.valid_until
            FROM customer_agreements a
            JOIN customers c ON c.customer_id = a.customer_id
            JOIN products  p ON p.product_id  = a.product_id
            WHERE TRUE{_f}
            ORDER BY a.agreement_id
            """, *_p
        )

    records: list[dict[str, Any]] = []
    rx_blanked = 0
    for r in rows:
        rec: dict[str, Any] = {
            "协议号": f"A{int(r['agreement_id']):05d}",
            "客户编号": r["customer_id"],
            "客户名称": r["customer_name"] or "",
            "品名": r["product_name"] or "",
            "品类": r["category"] or "",
            "生效日": ms_timestamp(r["valid_from"]),
            "到期日": ms_timestamp(r["valid_until"]),
        }
        # ★价格红线★：敏感品类（处方药/管制/麻醉）→ 协议价字段直接不写（留空），绝不泄价。
        if r["category"] in sens:
            rx_blanked += 1
        else:
            price = num(r["agreed_price"])
            if price is not None:
                rec["协议价"] = price
        records.append(rec)

    fc = FeishuClient(
        app_id=os.getenv("FEISHU_APP_ID"),
        app_secret=os.getenv("FEISHU_APP_SECRET"),
        mock_mode=False,
    )
    synced = await upsert_ledger(fc, "customer_agreement", records, "协议号")
    return {
        "recorded": True,
        "synced": synced,
        "total": len(rows),
        "rx_price_blanked": rx_blanked,   # 价格红线守住的处方药条数（协议价留空）
        "ledger_link": ledger_link("客户协议台账"),
    }
