"""能力：协议一键续签（价格补充）——Iris 工具 `renew_agreement`。

「张三药店的协议到月底到期，照原价续到年底」：找当前生效协议 → 插一条**同价**新协议（valid_from=旧 valid_until+1·已到
期的从今天起）·旧协议一字不动（到期后自然接上）。客户/产品「说名字或编号都认」：走 price_admin 的 `_resolve_customer /
_resolve_product`（编号精确 → 名字唯一命中 → 多候选反问「是哪一个」·怎么说都行，不认死句式）。审批口径沿用 price_admin
的 `_gate()`：老板直接办；经理/员工落审批单，老板批准后自动续办（老板给了让价额度且在额度内 → 直办）；
定时任务/系统调用拒绝。受管制/敏感品类拒绝（同 `_RX_REFUSE`·协议价不进审批通知）。
写库只走 db/price_admin.add_agreement（唯一写入口）；本文件只多读一次协议表。
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from poc_pharma.agents.client.capabilities.price_admin import (
    _RX_REFUSE,
    _actor,
    _agreement_measure,
    _gate,
    _log,
    _parse_date,
    _resolve_customer,
    _resolve_product,
    _rx_blocked,
)
from poc_pharma.db import price_admin as pa
from poc_pharma.db.db_client import _resolve_eid, get_connection
from poc_pharma.shared.tenant import tenant_and


def _money(v: Any) -> str:
    from poc_pharma.shared.money import fmt
    return fmt(v) or "—"


async def _find_agreement(customer_id: str, product_id: str, eid: int | None) -> tuple[dict[str, Any] | None, bool]:
    """(协议行, 是否已到期)。先找今天生效的；没有再找最近一条没作废的（已到期也能续）。"""
    today = pa._today()
    params: list[Any] = [customer_id, product_id, today]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        row = await conn.fetchrow(
            "SELECT * FROM customer_agreements WHERE customer_id = $1 AND product_id = $2 "
            "AND voided_at IS NULL AND valid_from <= $3 AND (valid_until IS NULL OR valid_until >= $3)"
            f"{tclause} ORDER BY valid_from DESC, agreement_id DESC LIMIT 1", *params)
        if row:
            return dict(row), False
        params2: list[Any] = [customer_id, product_id]
        t2 = tenant_and(eid, params2)
        row = await conn.fetchrow(
            "SELECT * FROM customer_agreements WHERE customer_id = $1 AND product_id = $2 "
            f"AND voided_at IS NULL{t2} ORDER BY COALESCE(valid_until, DATE '9999-12-31') DESC, "
            "agreement_id DESC LIMIT 1", *params2)
    return (dict(row), True) if row else (None, False)


async def renew_agreement(customer_id: str, product_id: str, valid_until: str,
                          note: str = "") -> dict[str, Any]:
    """按原价把某客户某产品的协议续到 valid_until：新协议从旧协议到期次日起（已到期则从今天起），旧协议不动。

    customer_id / product_id 都接受「编号或名字」；多候选时返回反问文案让 AI 追问。
    """
    product, why = await _resolve_product(product_id)
    if not product:
        return {"status": "error", "reply": why}
    customer, why = await _resolve_customer(customer_id)
    if not customer:
        return {"status": "error", "reply": why}
    pid = str(product.get("product_id") or product_id)
    cid = str(customer.get("customer_id") or customer_id)
    if await _rx_blocked(product):
        return {"status": "refused", "reply": _RX_REFUSE}
    end, err = _parse_date(valid_until, "续签到期日")
    if err:
        return {"status": "error", "reply": err}
    if end is None:
        return {"status": "error", "reply": "续签要给新的到期日（写成 2026-12-31 这种格式）"}
    eid = await _resolve_eid(None)
    cur, expired = await _find_agreement(cid, pid, eid)
    if cur is None:
        return {"status": "error",
                "reply": "这个客户这个产品没有协议记录，没法续签；要新定协议价请用 set_agreement_price。"}
    old_until = cur.get("valid_until")
    if old_until is None:
        return {"status": "ok", "reply": "这份协议是长期有效的，不需要续签；要改到期日或改价请用 set_agreement_price。"}
    today = pa._today()
    lapsed = expired or old_until < today
    start: date = today if lapsed else old_until + timedelta(days=1)
    if end < start:
        return {"status": "error", "reply": f"新到期日 {end} 不能早于续签起始日 {start}"}
    price = cur.get("agreed_price")
    task = (f"【续签协议价】把客户 {cid}（{customer['customer_name']}）的产品 {pid}"
            f"（{product['product_name']}）协议价 {_money(price)} 按原价续签：从 {start} 起到 {end} 止"
            f"（原协议到 {old_until} 止{'·已到期' if lapsed else ''}）"
            + (f"（备注：{note}）" if note else ""))
    # 组织架构：续签价比当前正常价的批发价便宜多少 = 让价幅度；老板给了额度且在额度内 → 直办
    gate = await _gate(task, _agreement_measure(pid, price))
    if gate is not None:
        return gate
    who = _actor()[2] or "老板批准·自动续办"   # 续办时记录人不再留空
    r = await pa.add_agreement(cid, pid, float(price), valid_from=start, valid_until=end, changed_by=who,
                               note=(f"续签自协议 #{cur.get('agreement_id')}" + (f"｜{note}" if note else ""))[:200],
                               eid=eid)
    if not r.get("ok"):
        return {"status": "error", "reply": r.get("error", "没录上")}
    _log("agreement_renewed", customer=cid, product=pid, from_agreement=cur.get("agreement_id"), by=who[:40])
    return {"status": "ok",
            "reply": f"已续签：{task[7:]}；记录人 {who}。原协议不动，到期后自动接上新协议。",
            "agreement_id": r["row"].get("agreement_id"),
            "renewed_from": cur.get("agreement_id")}
