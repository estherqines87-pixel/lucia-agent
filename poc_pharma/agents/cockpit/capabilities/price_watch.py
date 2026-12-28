"""Atlas：价格补充 组。

- record_competitor_price。
- price_competitiveness：高/低 X%。
- simulate_price_change：只读预演——改批发价后单位毛利/库存货值怎么变；系统订单只有单据级
  金额、没有按产品的成交明细，所以「近 90 天销量」算不出来，要老板给月销量（monthly_qty）
  才能算销售额/毛利变化，否则按每 100 件给敏感度——**诚实说明，不编数**。
价格红线：受管制/敏感品类一律拒绝（不记、不比、不预演）；本文件出现的价格只会是非管制品。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.agents.client.capabilities.price_admin import _resolve_product
from poc_pharma.db import price_admin as pa
from poc_pharma.db.db_client import fetch_product_by_id
from poc_pharma.shared import money

_RX_REFUSE = "受管制/敏感品类不做价格对比与改价预演（价格依规不展示），请由技术人员在后台处理。"
_NO_LINE_ITEMS = ("系统订单只记单据级金额、没有按产品的成交明细，算不出这个品近 90 天的销量；"
                  "给我一个月销量（monthly_qty）我再算销售额/毛利变化。")
_NO_QUOTE_LINES = "报价台账只记客户/金额/款数、不记具体产品，列不出 30 天内含该品的报价单。"


async def _rx(product: dict[str, Any]) -> bool:
    from poc_pharma.shared.rx_categories import refresh_extra, sensitive_categories
    await refresh_extra()
    s = sensitive_categories()
    return str(product.get("category", "")) in s or str(product.get("product_name", "")) in s


def _pct(new: float, old: float) -> float | None:
    return None if not old else round((new - old) / old * 100, 1)


def _verdict(diff_pct: float | None) -> str:
    if diff_pct is None:
        return "无法比较"
    if abs(diff_pct) < 0.5:
        return "持平"
    return f"高 {diff_pct:.1f}%" if diff_pct > 0 else f"低 {abs(diff_pct):.1f}%"


async def record_competitor_price(product_id: str, competitor: str, price: float,
                                  source: str = "") -> dict[str, Any]:
    """product_id 认 ID 或名字；受管制品类拒绝。"""
    product, _why = await _resolve_product(product_id)
    if not product:
        return {"status": "error", "reply": _why}
    product_id = str(product.get("product_id") or product_id)
    if await _rx(product):
        return {"status": "refused", "reply": _RX_REFUSE}
    try:
        p = float(price)
    except (TypeError, ValueError):
        return {"status": "error", "reply": "price 要是数字"}
    if p < 0:
        return {"status": "error", "reply": "竞品价不能是负数"}
    r = await pa.record_competitor_price(product_id, competitor, p, source=source or "")
    if not r.get("ok"):
        return {"status": "error", "reply": r.get("error", "没记上")}
    return {"status": "ok", "id": r["row"].get("id"),
            "reply": (f"已记：{product['product_name']} 竞品「{(competitor or '').strip()}」价 "
                      f"{money.fmt(p)}（来源：{(source or '').strip() or '未填'}）。")}


async def price_competitiveness(product_id: str | None = None) -> dict[str, Any]:
    """说明见下方代码。"""
    pid = (product_id or "").strip() or None
    if pid:
        product, _why = await _resolve_product(pid)
        if not product:
            return {"status": "error", "reply": _why}
        pid = str(product.get("product_id") or pid)
        if await _rx(product):
            return {"status": "refused", "reply": _RX_REFUSE}
    rows = await pa.list_competitor_prices(pid)
    if not rows:
        return {"status": "ok", "items": [],
                "reply": "还没记过竞品价" + (f"（{pid}）" if pid else "") + "，先用 record_competitor_price 记几条再比。"}
    by_product: dict[str, dict[str, dict[str, Any]]] = {}
    for r in rows:                                   # rows 新→旧
        pp = str(r["product_id"])
        comp = str(r["competitor"])
        by_product.setdefault(pp, {})
        if comp not in by_product[pp]:
            by_product[pp][comp] = r
    items: list[dict[str, Any]] = []
    skipped_rx: list[str] = []
    lines: list[str] = []
    for pp, comps in by_product.items():
        product = await fetch_product_by_id(pp)
        if not product:
            continue
        if await _rx(product):
            skipped_rx.append(str(product.get("product_name", pp)))
            continue
        cur = await pa.current_price(pp)
        our = float(cur["wholesale_price"]) if cur and cur.get("wholesale_price") is not None else None
        prices = [float(c["price"]) for c in comps.values()]
        avg = round(sum(prices) / len(prices), 2)
        diff = _pct(our, avg) if our is not None else None
        verdict = _verdict(diff) if our is not None else "我方暂无批发价"
        item = {
            "product_id": pp, "product_name": product.get("product_name", ""),
            "our_wholesale": our, "competitor_avg": avg, "competitor_count": len(prices),
            "diff_pct": diff, "verdict": verdict,
            "competitors": [{"competitor": k, "price": float(v["price"]), "source": v.get("source") or "",
                             "noted_at": str(v.get("noted_at") or "")[:10]} for k, v in comps.items()],
        }
        items.append(item)
        comp_txt = "、".join(f"{k} {money.fmt(v['price'])}" for k, v in comps.items())
        lines.append(f"{product.get('product_name', pp)}：我方批发价 "
                     f"{money.fmt(our) if our is not None else '暂无'} vs 竞品均价 {money.fmt(avg)}"
                     f"（{len(prices)} 家：{comp_txt}）→ {verdict}")
    reply = "\n".join(lines) if lines else "有记录的产品都查不到或属受管制品类。"
    if skipped_rx:
        reply += f"\n受管制品类不做对比：{'、'.join(skipped_rx)}。"
    return {"status": "ok", "items": items, "skipped_rx": skipped_rx, "reply": reply}


async def simulate_price_change(product_id: str, new_wholesale_price: float,
                                monthly_qty: int | None = None) -> dict[str, Any]:
    """只读预演：批发价改成 X 之后，单位毛利、库存货值、（给了月销量时）月销售额/毛利怎么变。不写库。"""
    product, _why = await _resolve_product(product_id)
    if not product:
        return {"status": "error", "reply": _why}
    product_id = str(product.get("product_id") or product_id)
    if await _rx(product):
        return {"status": "refused", "reply": _RX_REFUSE}
    try:
        new_w = float(new_wholesale_price)
    except (TypeError, ValueError):
        return {"status": "error", "reply": "new_wholesale_price 要是数字"}
    if new_w < 0:
        return {"status": "error", "reply": "批发价不能是负数"}
    cur = await pa.current_normal_price(product_id)
    if not cur or cur.get("wholesale_price") is None:
        return {"status": "error", "reply": "这个产品没有生效中的正常价，没法预演"}
    old_w = float(cur["wholesale_price"])
    factory = float(cur["factory_price"]) if cur.get("factory_price") is not None else None
    # 出厂价（底价）与毛利只给老板/经理（#3 口径·与 Aria 查价同）；系统调用不裁
    try:
        from poc_pharma.shared import rbac as _rbac
        _subj = _rbac.subject_key()
        if _subj and _rbac.role_of(_subj) not in ("boss", "manager"):
            factory = None
    except Exception:  # noqa: BLE001
        factory = None
    name = str(product.get("product_name", product_id))
    try:
        stock = int(product.get("stock") or 0)
    except (TypeError, ValueError):
        stock = 0
    out: dict[str, Any] = {
        "status": "ok", "product_id": product_id, "product_name": name, "read_only": True,
        "old_wholesale": old_w, "new_wholesale": new_w, "price_change_pct": _pct(new_w, old_w),
        "factory_price": factory,
        "unit_margin_old": (round(old_w - factory, 2) if factory is not None else None),
        "unit_margin_new": (round(new_w - factory, 2) if factory is not None else None),
        "stock": stock, "stock_value_old": round(stock * old_w, 2), "stock_value_new": round(stock * new_w, 2),
        "quotes_last_30d": None, "quotes_note": _NO_QUOTE_LINES,
    }
    lines = [f"【预演·不改库】{name} 批发价 {money.fmt(old_w)} → {money.fmt(new_w)}"
             f"（{_verdict(out['price_change_pct'])}）"]
    if factory is not None:
        lines.append(f"单位毛利：{money.fmt(out['unit_margin_old'])} → {money.fmt(out['unit_margin_new'])}"
                     f"（出厂价 {money.fmt(factory)}）")
        if new_w < factory:
            lines.append("⚠️ 新批发价低于出厂价，每卖一件都亏。")
    else:
        lines.append("（毛利与出厂价只对老板/经理显示）" if cur.get("factory_price") is not None
                     else "出厂价缺失，算不出毛利，只给价差。")
    lines.append(f"库存 {stock} 件按批发价计货值：{money.fmt(out['stock_value_old'])} → "
                 f"{money.fmt(out['stock_value_new'])}")
    qty: int | None
    try:
        qty = int(monthly_qty) if monthly_qty not in (None, "", 0, "0") else None
    except (TypeError, ValueError):
        qty = None
    basis = qty if qty else 100
    rev_old, rev_new = round(basis * old_w, 2), round(basis * new_w, 2)
    out.update({"qty_basis": basis, "qty_basis_is_estimate": not bool(qty),
                "monthly_revenue_old": rev_old, "monthly_revenue_new": rev_new,
                "monthly_revenue_delta": round(rev_new - rev_old, 2)})
    head = f"按老板给的月销 {qty} 件" if qty else "没有按产品的成交明细，先按每 100 件看"
    seg = f"{head}：销售额 {money.fmt(rev_old)} → {money.fmt(rev_new)}（{money.fmt(rev_new - rev_old)}）"
    if factory is not None:
        m_old, m_new = round(basis * (old_w - factory), 2), round(basis * (new_w - factory), 2)
        out.update({"monthly_margin_old": m_old, "monthly_margin_new": m_new,
                    "monthly_margin_delta": round(m_new - m_old, 2)})
        seg += f"；毛利 {money.fmt(m_old)} → {money.fmt(m_new)}（{money.fmt(m_new - m_old)}）"
    lines.append(seg)
    if not qty:
        lines.append(_NO_LINE_ITEMS)
    lines.append(_NO_QUOTE_LINES)
    lines.append("以上是预演，没有改任何价；要真改请让 Iris 用改价工具。")
    out["reply"] = "\n".join(lines)
    return out
