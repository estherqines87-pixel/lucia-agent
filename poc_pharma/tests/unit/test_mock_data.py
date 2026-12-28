"""Mock 数据验证测试

Phase 3 Step 8b
验证生成的 JSON 数据完整性 + 业务规则
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest


@pytest.fixture
def mock_dir() -> Path:
    """Mock 数据目录"""
    return Path(__file__).parent.parent.parent / "mock_data"


def _load(mock_dir: Path, name: str) -> list[dict[str, Any]]:
    """读取 JSON"""
    with open(mock_dir / name, encoding="utf-8") as f:
        data: list[dict[str, Any]] = json.load(f)
    return data


def test_products_have_required_fields(mock_dir: Path) -> None:
    """产品必填字段齐全"""
    products = _load(mock_dir, "products.json")
    assert len(products) >= 200, "产品数量至少 200"

    required = ["product_id", "product_name", "category", "spec",
                "approval_no", "manufacturer"]
    for p in products[:10]:  # 抽查前 10 条
        for field in required:
            assert field in p, f"缺字段: {field}"
            assert p[field], f"字段空: {field}"


def test_products_categories(mock_dir: Path) -> None:
    """产品 5 大分类完整"""
    products = _load(mock_dir, "products.json")
    categories = set(p["category"] for p in products)
    expected = {"处方药", "OTC", "保健品", "医疗器械", "中药"}
    assert categories == expected, f"分类不完整: {categories}"


def test_customers_count_and_distribution(mock_dir: Path) -> None:
    """客户 200 条 + 类型分布"""
    customers = _load(mock_dir, "customers.json")
    assert len(customers) == 200, "客户必须 200 条"

    from collections import Counter
    by_type = Counter(c["customer_type"] for c in customers)
    assert by_type["hospital"] == 50
    assert by_type["pharmacy"] == 100
    assert by_type["clinic"] == 50


def test_customers_tier_distribution(mock_dir: Path) -> None:
    """客户分级分布合理"""
    customers = _load(mock_dir, "customers.json")
    from collections import Counter
    by_tier = Counter(c["tier"] for c in customers)
    # A 级允许 / B 40-70 / C 100-150（接近 10/30/60）
    assert 10 <= by_tier["A"] <= 30
    assert 40 <= by_tier["B"] <= 80
    assert 100 <= by_tier["C"] <= 150


def test_vip_only_a_tier(mock_dir: Path) -> None:
    """VIP 客户必须是 A 级"""
    customers = _load(mock_dir, "customers.json")
    vips = [c for c in customers if c["is_vip"]]
    for vip in vips:
        assert vip["tier"] == "A", f"非 A 级 VIP: {vip['customer_id']}"


def test_prices_match_products(mock_dir: Path) -> None:
    """价格表条数 = 产品表条数"""
    products = _load(mock_dir, "products.json")
    prices = _load(mock_dir, "prices.json")
    assert len(prices) == len(products), "价格表必须与产品表 1:1"


def test_prices_4_levels(mock_dir: Path) -> None:
    """4 级价格正确顺序"""
    prices = _load(mock_dir, "prices.json")
    for p in prices[:20]:  # 抽查前 20 条
        factory = p["factory_price"]
        wholesale = p["wholesale_price"]
        retail = p["retail_price"]
        vip = p["vip_price"]
        assert factory > 0
        assert wholesale > factory, "批发价应 > 出厂价"
        assert retail > wholesale, "零售价应 > 批发价"
        assert vip > factory, "VIP 价应 > 出厂价"
        assert vip < wholesale, "VIP 价应 < 批发价"


def test_agreements_only_for_vip(mock_dir: Path) -> None:
    """协议价仅对 VIP 客户"""
    customers = _load(mock_dir, "customers.json")
    agreements = _load(mock_dir, "agreements.json")

    vip_ids = set(c["customer_id"] for c in customers if c["is_vip"])
    agreement_customer_ids = set(a["customer_id"] for a in agreements)

    # 所有协议价必须是 VIP 客户
    assert agreement_customer_ids.issubset(vip_ids), "存在非 VIP 客户协议"


def test_agreements_valid_references(mock_dir: Path) -> None:
    """协议价引用的 product_id 必须存在"""
    products = _load(mock_dir, "products.json")
    agreements = _load(mock_dir, "agreements.json")

    product_ids = set(p["product_id"] for p in products)
    for a in agreements[:50]:  # 抽查前 50 条
        assert a["product_id"] in product_ids, f"协议引用不存在产品: {a['product_id']}"
