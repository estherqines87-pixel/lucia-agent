"""财务月结 + 总账对账（Atlas·立项、全清令落地）。

对标财务 Agent 十模板里的 Month-end closer / General ledger reconciler 两件确定性活：
- monthly_close：某自然月的开单/回款/应收 + 异常清单（负额单据/超期应收/异常状态），账面干净才建议关账。
- ledger_reconcile：内账自洽（重复单号/非正金额）+ DB 订单内账 vs 飞书「销售订单台账」镜像逐单对差
  （台账漏记/台账幽灵/金额不一致）。台账读不到 → 如实降级只查内账，绝不装成功。

价格红线正交：与 financial_report 同口径——只用 orders.total_amount 单据级总额，无行项目无单价，
反推不出任何受管制品价格。权限：boss/manager（RBAC 与 generate_financial_report 同组）。
"""
from __future__ import annotations

import re
from typing import Any

from poc_pharma.db.db_client import get_connection

# 状态白名单（与前端 ORDER_ST_CN 同族）：月结时不在此列=录入异常，点名给老板
_KNOWN_STATUS = ("pending", "shipped", "paid", "completed", "cancelled", "refunded",
                 "draft", "confirmed", "delivered", "processing")
_CLOSED_STATUS = "('paid','completed','cancelled','refunded')"


async def monthly_close(month: str = "") -> dict[str, Any]:
    """月结单（month="YYYY-MM"·缺省=上一个自然月）。"""
    m = (month or "").strip()
    if m and not re.fullmatch(r"\d{4}-\d{2}", m):
        return {"ok": False, "error": "月份格式应为 YYYY-MM（如 2026-07）"}
    from poc_pharma.shared import operator_context, tenant
    eid = await tenant.current_eid(operator=operator_context.get_operator() or None)
    async with get_connection() as conn:
        if not m:
            row = await conn.fetchrow(
                "SELECT to_char(date_trunc('month', now()) - interval '1 month','YYYY-MM') m")
            m = str(row["m"])
        p: list[Any] = [m]
        frag = tenant.tenant_and(eid, p)
        base = "FROM orders WHERE to_char(order_date,'YYYY-MM') = $1" + frag
        ov = await conn.fetchrow(
            "SELECT COUNT(*) cnt, COALESCE(SUM(total_amount),0) revenue, "
            "COALESCE(SUM(total_amount) FILTER (WHERE status IN ('paid','completed')),0) collected, "
            f"COALESCE(SUM(total_amount) FILTER (WHERE status NOT IN {_CLOSED_STATUS}),0) outstanding "
            + base, *p)
        bad_amount = await conn.fetch(
            "SELECT order_id, COALESCE(total_amount,0) amt " + base
            + " AND COALESCE(total_amount,0) <= 0 ORDER BY order_id LIMIT 20", *p)
        overdue = await conn.fetch(
            "SELECT order_id, COALESCE(total_amount,0) amt, COALESCE(status,'') st, "
            "to_char(order_date,'YYYY-MM-DD') d " + base
            + f" AND status NOT IN {_CLOSED_STATUS} AND order_date < now() - interval '30 days' "
            "ORDER BY order_date LIMIT 20", *p)
        odd_status = await conn.fetch(
            "SELECT order_id, COALESCE(status,'') st " + base
            + " AND COALESCE(status,'') NOT IN "
            + "(" + ",".join(f"'{s}'" for s in _KNOWN_STATUS) + ") ORDER BY order_id LIMIT 20", *p)
    cnt = int(ov["cnt"] or 0)
    revenue = float(ov["revenue"] or 0)
    collected = float(ov["collected"] or 0)
    anomalies = {
        "bad_amount": [{"order_id": str(r["order_id"]), "amount": float(r["amt"])} for r in bad_amount],
        "overdue_receivable": [{"order_id": str(r["order_id"]), "amount": float(r["amt"]),
                                "status": r["st"], "order_date": r["d"]} for r in overdue],
        "unknown_status": [{"order_id": str(r["order_id"]), "status": r["st"]} for r in odd_status],
    }
    clean = not any(anomalies.values())
    return {
        "ok": True, "month": m, "orders": cnt, "revenue": round(revenue, 2),
        "collected": round(collected, 2),
        "outstanding": round(float(ov["outstanding"] or 0), 2),
        "collection_rate": round(collected / revenue, 3) if revenue else 0.0,
        "anomalies": anomalies,
        "note": "本月账面干净，可以关账" if clean else "有异常项，建议逐条核对后再关账",
    }


async def _ledger_order_rows() -> tuple[list[dict[str, Any]], str]:
    """飞书「销售订单台账」镜像行 → [{order_id, amount}]。读不到 → ([], 人话原因)。"""
    try:
        from poc_pharma.feishu import ledger_tables
        from poc_pharma.feishu.client import FeishuClient
        from poc_pharma.shared import feishu_provision as fp
        cred = await fp.primary_credentials()
        tok = await fp.apply_ledger_token_env()
        if not cred or not tok:
            return [], "未接飞书或台账未建"
        fc = FeishuClient(app_id=cred[0], app_secret=cred[1], mock_mode=False)
        tid = await ledger_tables.ensure_table(fc, "sales_order")
        if not tid:
            return [], "销售订单台账表不存在"
        recs = await ledger_tables._list_records(fc, tok, tid)
        out: list[dict[str, Any]] = []
        for r in recs or []:
            f = r.get("fields") or {}
            oid = str(f.get("订单号") or "").strip()
            if not oid:
                continue
            try:
                amt = float(f.get("金额") or 0)
            except (TypeError, ValueError):
                amt = 0.0
            out.append({"order_id": oid, "amount": amt})
        return out, ""
    except Exception as exc:  # noqa: BLE001 - 读镜像失败绝不装成功
        return [], f"台账读取失败:{type(exc).__name__}"


async def ledger_reconcile(days: int = 90) -> dict[str, Any]:
    """总账对账（近 days 天窗口）：内账自洽 + 内账 vs 飞书台账镜像对差。"""
    d = max(1, int(days or 90))
    from poc_pharma.shared import operator_context, tenant
    eid = await tenant.current_eid(operator=operator_context.get_operator() or None)
    async with get_connection() as conn:
        p: list[Any] = [d]
        frag = tenant.tenant_and(eid, p)
        rows = await conn.fetch(
            "SELECT order_id, COALESCE(total_amount,0) amt FROM orders "
            "WHERE order_date >= now() - ($1 * interval '1 day')" + frag, *p)
        p2: list[Any] = []
        frag2 = tenant.tenant_and(eid, p2)
        rows_all = await conn.fetch("SELECT order_id FROM orders WHERE TRUE" + frag2, *p2)
    db_rows = [{"order_id": str(r["order_id"]), "amount": float(r["amt"])} for r in rows]
    all_ids = {str(r["order_id"]) for r in rows_all}
    seen: dict[str, int] = {}
    for r in db_rows:
        seen[r["order_id"]] = seen.get(r["order_id"], 0) + 1
    out: dict[str, Any] = {
        "ok": True, "days": d, "db_orders": len(db_rows),
        "internal": {
            "duplicate_ids": sorted(k for k, v in seen.items() if v > 1)[:20],
            "non_positive": [r for r in db_rows if r["amount"] <= 0][:20],
        },
    }
    led, led_err = await _ledger_order_rows()
    if led_err:
        out["ledger"] = {"checked": False, "reason": led_err,
                         "note": "本次只查内账自洽；接好飞书后重跑可对台账镜像"}
        return out
    led_map = {r["order_id"]: r["amount"] for r in led}
    db_map = {r["order_id"]: r["amount"] for r in db_rows}
    out["ledger"] = {
        "checked": True, "rows": len(led),
        # 漏记=窗口内的内账单在台账里找不到；幽灵=台账有、内账从来没有过这单（全量比对防误报老单）
        "missing_in_ledger": sorted(k for k in db_map if k not in led_map)[:50],
        "ghost_in_ledger": sorted(k for k in led_map if k not in all_ids)[:50],
        "amount_mismatch": [{"order_id": k, "db": db_map[k], "ledger": led_map[k]}
                            for k in sorted(db_map) if k in led_map
                            and round(db_map[k], 2) != round(led_map[k], 2)][:50],
        "note": f"对差窗口=近 {d} 天内账；幽灵按全量内账判定（不会把窗口外老单冤成幽灵）",
    }
    return out
