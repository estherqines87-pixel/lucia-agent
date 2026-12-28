"""报价单/合同的「行价」解析（价格补充 阶梯价 / C4 起订量 / C6 计价单位）。

两个生成器（quotation_gen / contract_gen）共用这一份实现，顺序：
  lookup_price 给的 applicable_price / applicable_tier（价格红线 rx=null 与下架已在上游决定）
  → C4 协议价不足起订量：该行不用协议价，退回会员价/正常价，notes 里写一句人话
  → C1 阶梯价：有协议价的行不看阶梯；否则 qty ≥ 某档 min_qty 取满足的最大档；
     VIP 行取低（活动/阶梯都不能让老顾客比散客贵·与 pick_effective_price 同口径）
  → C6 计价单位：products.unit 带出去给文档写「单价/盒」。
价格红线正交：rx 品 applicable_price=None 在调用方已跳过、本函数遇 None 原样返回；本函数不查价表、
不改 price_lookup、不出任何受管制品价格。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.db import price_admin as pa
from poc_pharma.shared import money


async def resolve_line(
    product: dict[str, Any],
    price_info: dict[str, Any],
    qty: int,
    customer_id: str | None,
) -> dict[str, Any]:
    """返回 {"unit_price", "tier", "unit", "tier_note", "notes"}；unit_price None = 这行不能报价。"""
    unit_price = price_info.get("applicable_price")
    tier = str(price_info.get("applicable_tier") or "")
    name = str(product.get("product_name", ""))
    notes: list[str] = []
    out: dict[str, Any] = {
        "unit_price": None, "tier": tier,
        "unit": str(product.get("unit") or "").strip(),
        "tier_note": "", "notes": notes,
    }
    if unit_price is None or price_info.get("is_prescription") or price_info.get("off_shelf"):
        return out
    price = float(unit_price)
    pid = str(product.get("product_id") or price_info.get("product_id") or "")
    try:
        q = int(qty)
    except (TypeError, ValueError):
        q = 0

    # C4 协议价起订量：不足 → 退回会员价（有）/ 正常批发价
    if tier == "agreement" and customer_id and pid:
        try:
            mq = await pa.agreement_min_qty(customer_id, pid)
        except Exception:  # noqa: BLE001 - 起订量查不到=不限（不拦报价）
            mq = None
        if mq and q < mq:
            vip = price_info.get("vip_price")
            fallback = vip if vip else price_info.get("wholesale_price")
            if fallback is not None:
                notes.append(f"{name} 协议价要求起订 {mq}，本单 {q} 不足，按常规价")
                price = float(fallback)
                tier = "vip" if vip else "wholesale"

    # C1 阶梯价：协议价优先不看阶梯
    if tier != "agreement" and pid:
        kind = "retail" if tier == "retail" else "wholesale"
        try:
            t = await pa.tier_price_for(pid, kind, q)
        except Exception:  # noqa: BLE001 - 阶梯表读不到=没阶梯
            t = None
        if t and (tier != "vip" or float(t["price"]) < price):
            price = float(t["price"])
            tier = f"tier_{kind}"
            out["tier_note"] = f"满 {t['min_qty']} 享 {money.fmt(t['price'])}"

    out["unit_price"] = price
    out["tier"] = tier
    return out
