"""Mock 产品生成器 - 生成 500 条产品数据

Phase 3 - 业界标准生成器
输入: medicines_pool.json
输出: products.json
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any


def generate_products(target_count: int = 500) -> list[dict[str, Any]]:
    """生成产品列表

    Args:
        target_count: 目标产品数量

    Returns:
        产品列表（含 product_id / 各字段）
    """
    pool_path = Path(__file__).parent.parent / "mock_data" / "medicines_pool.json"
    with open(pool_path, encoding="utf-8") as f:
        pool = json.load(f)

    products: list[dict[str, Any]] = []
    product_id_counter = 1

    for category, info in pool["categories"].items():
        for generic_name in info["generic_names"]:
            # 每个通用名生成 3-5 个不同厂家/规格组合
            num_variants = random.randint(3, 5)
            for _ in range(num_variants):
                if len(products) >= target_count:
                    break

                manufacturer = random.choice(pool["manufacturers"])
                spec = random.choice(info["specs"])
                brand_suffix = random.choice(["", " (优品)", " (特惠)", " (经典)"])

                product = {
                    "product_id": f"P{product_id_counter:05d}",
                    "product_name": f"{generic_name}{brand_suffix}",
                    "generic_name": generic_name,
                    "brand_name": f"{manufacturer[:4]}{brand_suffix}".strip(),
                    "category": category,
                    "spec": spec,
                    "approval_no": f"国药准字H{random.randint(20100000, 20259999)}",
                    "manufacturer": manufacturer,
                    "stock": random.randint(0, 5000),
                    "description": f"{generic_name} - {manufacturer}生产，{spec}",
                }
                products.append(product)
                product_id_counter += 1

    return products[:target_count]


if __name__ == "__main__":
    random.seed(42)  # 固定 seed 可复现
    products = generate_products(500)

    out_path = Path(__file__).parent.parent / "mock_data" / "products.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(products, f, ensure_ascii=False, indent=2)

    print(f"✅ 生成 {len(products)} 条产品 → {out_path.name}")

    # 分类统计
    from collections import Counter
    by_category = Counter(p["category"] for p in products)
    for cat, count in by_category.most_common():
        print(f"  {cat}: {count} 条")
