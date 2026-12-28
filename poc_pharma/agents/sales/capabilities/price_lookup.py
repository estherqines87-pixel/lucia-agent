"""能力 2: 价格体系调用（4 级 + VIP 协议价）"""

from __future__ import annotations

from typing import Any

from poc_pharma.db.db_client import (
    fetch_customer_by_id,
    fetch_price_by_product,
    fetch_product_by_id,
    fetch_vip_price,
)
from poc_pharma.shared.rx_categories import sensitive_categories

# 价格红线：lookup_price 是 Aria 的查价工具，原对敏感品类也出 4 级价、且不带标记，
# filter_rx_price 抓不到 → 直连/文件双漏价。这里从源头堵：受管制/敏感品类一律 null+标记（镜像 _attach_prices）。
_RX_COMPLIANCE_NOTE = (
    "受管制/敏感品类，依规不可向无资质渠道报价或销售；"
    "如客户为持证机构，需先核验相应经营/采购资质，"
    "核验通过后由人工走合规流程报价。请勿提供价格。"
)


async def lookup_price(
    product_id: str,
    customer_id: str | None = None,
) -> dict[str, Any]:
    """查询产品价格

    业务逻辑:
    1. 先查 4 级基础价（factory/wholesale/retail/vip）
    2. 如果有 customer_id 且为 VIP，查协议价（覆盖 vip_price）
    3. 返回完整 4 级价格 + 协议价标记

    Args:
        product_id: 产品 ID
        customer_id: 客户 ID（可选 - 用于查协议价）

    Returns:
        {
            "product_id": str,
            "factory_price": float,
            "wholesale_price": float,
            "retail_price": float,
            "vip_price": float | None,
            "agreement_price": float | None,
            "applicable_price": float,
            "applicable_tier": str,
        }
    """
    # 0. 【处方药价格红线·源头堵】处方药/管制/麻醉品类：一律不返回价格数字，给标记+合规提示，
    #    让下游 filter_rx_price 也能凭 is_prescription/compliance_note 兜底；杜绝聊天+文件漏价。
    from poc_pharma.shared.rx_categories import refresh_extra
    await refresh_extra()   # Fix1：查价前刷企业叠加名单(读Redis·≤1ms)→价格红线可配零传播窗口
    product = await fetch_product_by_id(product_id)
    if product and str(product.get("category", "")) in sensitive_categories():
        return {
            "product_id": product_id,
            "is_prescription": True,
            "applicable_price": None,
            "applicable_tier": "rx_blocked",
            "compliance_note": _RX_COMPLIANCE_NOTE,
        }

    # 0.5 【下架·价格模型】临时下架(未到恢复日)/停售：不报价（在价格红线判定之后——受管制品类不论上下架都先走上面的
    #     rx_blocked，这里只管普通品）。
    from poc_pharma.db.db_client import is_off_shelf
    if is_off_shelf(product):
        return {
            "product_id": product_id,
            "off_shelf": True,
            "applicable_price": None,
            "applicable_tier": "off_shelf",
            "error": "产品已下架，暂不报价",
        }

    # 1. 查 4 级基础价
    price = await fetch_price_by_product(product_id)
    if not price:
        return {
            "product_id": product_id,
            "error": "产品价格不存在",
        }

    result: dict[str, Any] = {
        "product_id": product_id,
        "factory_price": float(price["factory_price"]),
        "wholesale_price": float(price["wholesale_price"]),
        "retail_price": float(price["retail_price"]),
        "vip_price": float(price["vip_price"]) if price["vip_price"] else None,
        "agreement_price": None,
        "applicable_tier": "wholesale",  # 默认批发
        "applicable_price": float(price["wholesale_price"]),
        # 价格模型：报价要说清「哪种价·到什么时候」；活动期内「原价」只能用这里的真实正常价
        "price_source": str(price.get("price_source") or "normal"),
        "promo_until": str(price["promo_until"]) if price.get("promo_until") else None,
        "original_wholesale": (float(price["original_wholesale"])
                               if price.get("original_wholesale") is not None else None),
        "original_retail": (float(price["original_retail"])
                            if price.get("original_retail") is not None else None),
    }

    # 2. 如果有客户，判断 VIP + 协议价
    if customer_id:
        customer = await fetch_customer_by_id(customer_id)
        if customer:
            if customer["is_vip"]:
                # 查协议价
                agreement = await fetch_vip_price(customer_id, product_id)
                if agreement:
                    result["agreement_price"] = agreement
                    result["applicable_tier"] = "agreement"
                    result["applicable_price"] = agreement
                elif result["vip_price"]:
                    result["applicable_tier"] = "vip"
                    result["applicable_price"] = result["vip_price"]
            else:
                # 渠道映射（#16·env PRICE_TYPE_TIER_MAP·默认 hospital→批发/pharmacy→零售/其余批发=原行为）
                if _type_tier(str(customer.get("customer_type") or "")) == "retail":
                    result["applicable_tier"] = "retail"
                    result["applicable_price"] = result["retail_price"]
                else:
                    result["applicable_tier"] = "wholesale"
                # 客户等级折扣（#16·env PRICE_TIER_DISCOUNT="A:5,B:2"·默认全 0=不打折）
                _pct = _tier_discount_pct(str(customer.get("tier") or ""))
                if _pct > 0 and result["applicable_price"] is not None:
                    result["applicable_price"] = round(result["applicable_price"] * (1 - _pct / 100), 2)
                    result["tier_discount_pct"] = _pct

    return result


# ── 渠道/等级：纯读 env，没配=与原来逐字节一致 ───────────────
_DEFAULT_TYPE_TIER = {"hospital": "wholesale", "pharmacy": "retail"}


def _parse_map(raw: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in (raw or "").split(","):
        if ":" in part:
            k, v = part.split(":", 1)
            if k.strip() and v.strip():
                out[k.strip().lower()] = v.strip().lower()
    return out


def _type_tier(customer_type: str) -> str:
    """客户类型 → 档位（wholesale/retail）。未知类型=批发（原默认）。"""
    import os
    m = {**_DEFAULT_TYPE_TIER, **_parse_map(os.getenv("PRICE_TYPE_TIER_MAP", ""))}
    t = m.get((customer_type or "").lower(), "wholesale")
    return "retail" if t == "retail" else "wholesale"


def _tier_discount_pct(tier: str) -> float:
    """客户等级(A/B/C) → 折扣百分比。没配=0；封顶 90。只对批发/零售档生效（协议价/会员价不叠）。"""
    import os
    raw = _parse_map(os.getenv("PRICE_TIER_DISCOUNT", "")).get((tier or "").lower(), "0")
    try:
        return max(0.0, min(90.0, float(raw)))
    except ValueError:
        return 0.0
