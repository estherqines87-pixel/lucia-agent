"""能力：把「销售订单」从 DB 同步进飞书「销售订单台账」多维表格（A）。

数据源 = Postgres `orders`（成交记录）JOIN customers。字段与飞书台账一致：
订单号 / 客户编号 / 客户名称 / 金额 / 状态 / 销售员 / 下单日期。

价格红线正交：订单金额是**单据级成交额**（不是药品单价），与处方药单价无关——财务概览同口径
（dashboard「订单单据级金额，不含药品单价」）。故订单金额照常展示，不触价格红线。
"""
from __future__ import annotations

import os
from typing import Any

from poc_pharma.feishu.bitable_values import ms_timestamp, num
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.ledger_links import ledger_link
from poc_pharma.feishu.ledger_tables import skipped_receipt, upsert_ledger, write_allowed


async def sync_order_ledger() -> dict[str, Any]:
    """把全部销售订单同步进「销售订单台账」（幂等·按订单号去重）。返回同步统计。

    中央多租户·托管企业：台账在中央自家飞书 → 不读库不写表，回执 recorded=False。"""
    if not write_allowed():
        return skipped_receipt(synced=0, total=0, ledger_link=ledger_link("销售订单台账"))
    from poc_pharma.db import db_client

    # F3 多租户隔离（补漏）：原来无过滤——中央多租户栈上会把所有企业订单同步进一家的飞书台账。单租户 tenant_and 恒空=零改动；
    # 解析不出→空（宁空不串）。
    from poc_pharma.shared import operator_context, tenant
    _eid = await tenant.current_eid(operator=operator_context.get_operator() or None)
    _p: list = []
    _f = tenant.tenant_and(_eid, _p, alias="o.")

    async with db_client.get_connection() as conn:
        rows = await conn.fetch(
            f"""
            SELECT o.order_id, o.customer_id, c.customer_name,
                   o.total_amount, o.status, o.sales_person, o.order_date
            FROM orders o
            JOIN customers c ON c.customer_id = o.customer_id
            WHERE TRUE{_f}
            ORDER BY o.order_id
            """, *_p
        )

    records: list[dict[str, Any]] = []
    for r in rows:
        rec: dict[str, Any] = {
            "订单号": r["order_id"],
            "客户编号": r["customer_id"],
            "客户名称": r["customer_name"] or "",
            "状态": r["status"] or "pending",
            "销售员": r["sales_person"] or "",
            "下单日期": ms_timestamp(r["order_date"]),
        }
        amount = num(r["total_amount"])
        if amount is not None:
            rec["金额"] = amount
        records.append(rec)

    fc = FeishuClient(
        app_id=os.getenv("FEISHU_APP_ID"),
        app_secret=os.getenv("FEISHU_APP_SECRET"),
        mock_mode=False,
    )
    synced = await upsert_ledger(fc, "sales_order", records, "订单号")
    return {"recorded": True, "synced": synced, "total": len(rows),
            "ledger_link": ledger_link("销售订单台账")}
