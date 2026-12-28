"""Mock 数据加载器 - JSON → PostgreSQL

Phase 3 Step 8
读取 mock_data/*.json 并插入到 PostgreSQL

使用:
    python -m poc_pharma.db.seed

环境变量:
    POC_POSTGRES_DSN (默认 postgresql://poc_user:changeme@localhost:5433/poc_pharma)
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import date
from pathlib import Path
from typing import Any

import asyncpg

DEFAULT_DSN = "postgresql://poc_user:changeme@localhost:5433/poc_pharma"


def _load_json(filename: str) -> list[dict[str, Any]]:
    """读取 mock_data/*.json"""
    mock_dir = Path(__file__).parent.parent / "mock_data"
    with open(mock_dir / filename, encoding="utf-8") as f:
        data: list[dict[str, Any]] = json.load(f)
    return data


async def seed_products(conn: asyncpg.Connection) -> int:
    """加载产品"""
    products = _load_json("products.json")
    for p in products:
        await conn.execute(
            """
            INSERT INTO products
            (product_id, product_name, generic_name, brand_name,
             category, spec, approval_no, manufacturer, stock, description)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10)
            ON CONFLICT (product_id) DO NOTHING
            """,
            p["product_id"], p["product_name"], p["generic_name"], p["brand_name"],
            p["category"], p["spec"], p["approval_no"], p["manufacturer"],
            p["stock"], p["description"],
        )
    return len(products)


async def seed_customers(conn: asyncpg.Connection) -> int:
    """加载客户"""
    customers = _load_json("customers.json")
    for c in customers:
        await conn.execute(
            """
            INSERT INTO customers
            (customer_id, customer_name, customer_type, tier,
             contact_person, contact_phone, address, province, is_vip)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
            ON CONFLICT (customer_id) DO NOTHING
            """,
            c["customer_id"], c["customer_name"], c["customer_type"], c["tier"],
            c["contact_person"], c["contact_phone"], c["address"],
            c["province"], c["is_vip"],
        )
    return len(customers)


async def seed_prices(conn: asyncpg.Connection) -> int:
    """加载价格"""
    prices = _load_json("prices.json")
    for p in prices:
        await conn.execute(
            """
            INSERT INTO prices
            (product_id, factory_price, wholesale_price, retail_price, vip_price, effective_from)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            p["product_id"], p["factory_price"], p["wholesale_price"],
            p["retail_price"], p["vip_price"], date.fromisoformat(p["effective_from"]),
        )
    return len(prices)


async def seed_agreements(conn: asyncpg.Connection) -> int:
    """加载 VIP 协议价"""
    agreements = _load_json("agreements.json")
    for a in agreements:
        await conn.execute(
            """
            INSERT INTO customer_agreements
            (customer_id, product_id, agreed_price, valid_from, valid_until)
            VALUES ($1, $2, $3, $4, $5)
            """,
            a["customer_id"], a["product_id"], a["agreed_price"],
            date.fromisoformat(a["valid_from"]),
            date.fromisoformat(a["valid_until"]),
        )
    return len(agreements)


async def _stamp_business_tables(conn: asyncpg.Connection) -> None:
    """F3：把无归属(enterprise_id NULL)的业务行归给本实例企业。

    优先 env INSTANCE_ENTERPRISE_ID；否则库里恰好一家 → 归它；多租户/空库 → 不动
    （多租户下 demo 数据的归属由部署方显式设 env，避免误把多家数据混归一家）。
    列不存在（迁移未跑）→ 静默跳过，绝不拖垮 seed。
    """
    import os as _os
    try:
        eid_env = (_os.getenv("INSTANCE_ENTERPRISE_ID") or "").strip()
        eid = int(eid_env) if eid_env.isdigit() else None
        # 中央多租户（FF_MULTI_TENANT=1 且没钉实例企业号）：库里眼下只有一家也不归它（同类兜底）
        multi = eid is None and _os.getenv("FF_MULTI_TENANT", "0") == "1"
        if eid is None and not multi:
            rows = await conn.fetch("SELECT enterprise_id FROM enterprises LIMIT 2")
            if len(rows) == 1:
                eid = int(rows[0]["enterprise_id"])
        if eid is None:
            return
        for tbl in ("products", "customers", "prices", "customer_agreements", "orders"):
            await conn.execute(
                f"UPDATE {tbl} SET enterprise_id = $1 WHERE enterprise_id IS NULL", eid)
    except Exception as exc:  # noqa: BLE001
        print(f"[seed] 业务表打戳跳过（列可能未迁移）: {type(exc).__name__}")


async def seed_all(dsn: str | None = None) -> dict[str, int]:
    """加载所有 Mock 数据到 PostgreSQL"""
    dsn = dsn or os.environ.get("POC_POSTGRES_DSN", DEFAULT_DSN)
    conn = await asyncpg.connect(dsn)

    try:
        # 先建表
        schema_path = Path(__file__).parent / "schema.sql"
        schema_sql = schema_path.read_text(encoding="utf-8")
        await conn.execute(schema_sql)

        # 加载数据
        n_products = await seed_products(conn)
        n_customers = await seed_customers(conn)
        n_prices = await seed_prices(conn)
        n_agreements = await seed_agreements(conn)
        await _stamp_business_tables(conn)   # F3：给业务表打 enterprise_id 戳（多租户隔离用）

        return {
            "products": n_products,
            "customers": n_customers,
            "prices": n_prices,
            "agreements": n_agreements,
        }
    finally:
        await conn.close()


if __name__ == "__main__":
    results = asyncio.run(seed_all())
    print("✅ 加载完成:")
    for k, v in results.items():
        print(f"  {k}: {v} 条")
