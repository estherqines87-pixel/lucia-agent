"""Mock 价格生成器 - 4 级定价 + VIP 协议价

Phase 3
输入: products.json + customers.json
输出: prices.json + agreements.json

定价规则:
  - 出厂价 = base (按分类随机)
  - 批发价 = 出厂价 * 1.3 (医院级)
  - 零售价 = 出厂价 * 1.8 (终端)
  - VIP 价 = 出厂价 * 1.15 (VIP 协议)
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any


def _category_base_price(category: str) -> float:
    """按分类生成基础价格"""
    ranges = {
        "受管制品类": (15.0, 200.0),
        "OTC": (5.0, 60.0),
        "保健品": (50.0, 500.0),
        "医疗器械": (20.0, 800.0),
        "中药": (15.0, 300.0),
    }
    low, high = ranges.get(category, (10.0, 100.0))
    return round(random.uniform(low, high), 2)


def generate_prices(products: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """生成 4 级价格表"""
    prices: list[dict[str, Any]] = []
    for prod in products:
        factory = _category_base_price(prod["category"])
        prices.append({
            "product_id": prod["product_id"],
            "factory_price": factory,
            "wholesale_price": round(factory * 1.3, 2),
            "retail_price": round(factory * 1.8, 2),
            "vip_price": round(factory * 1.15, 2),
            "effective_from": "2026-01-01",
        })
    return prices


def generate_agreements(
    products: list[dict[str, Any]],
    customers: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """生成 VIP 客户协议价

    规则: 仅 VIP 客户（is_vip=True）有协议价
    每个 VIP 客户随机协议 5-15 个产品
    协议价 = 出厂价 * (1.05 ~ 1.20)
    """
    agreements: list[dict[str, Any]] = []
    vip_customers = [c for c in customers if c["is_vip"]]

    for vc in vip_customers:
        num_agreements = random.randint(5, 15)
        sampled_products = random.sample(products, min(num_agreements, len(products)))
        for prod in sampled_products:
            base = _category_base_price(prod["category"])
            multiplier = random.uniform(1.05, 1.20)
            agreements.append({
                "customer_id": vc["customer_id"],
                "product_id": prod["product_id"],
                "agreed_price": round(base * multiplier, 2),
                "valid_from": "2026-01-01",
                "valid_until": "2026-12-31",
            })
    return agreements


if __name__ == "__main__":
    random.seed(42)

    mock_dir = Path(__file__).parent.parent / "mock_data"

    with open(mock_dir / "products.json", encoding="utf-8") as f:
        products = json.load(f)
    with open(mock_dir / "customers.json", encoding="utf-8") as f:
        customers = json.load(f)

    prices = generate_prices(products)
    with open(mock_dir / "prices.json", "w", encoding="utf-8") as f:
        json.dump(prices, f, ensure_ascii=False, indent=2)
    print(f"✅ 生成 {len(prices)} 条价格 → prices.json")

    agreements = generate_agreements(products, customers)
    with open(mock_dir / "agreements.json", "w", encoding="utf-8") as f:
        json.dump(agreements, f, ensure_ascii=False, indent=2)
    print(f"✅ 生成 {len(agreements)} 条协议价 → agreements.json")

    if prices:
        s = prices[0]
        print(f"  示例: 出厂 ¥{s['factory_price']} / 批发 ¥{s['wholesale_price']} / 零售 ¥{s['retail_price']} / VIP ¥{s['vip_price']}")
