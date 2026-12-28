"""演示和练习企业：假数据企业，销售演示、新员工练手，和真实数据完全隔开。

隔开的办法（三层）：
  1. **单独企业号**：一家演示 / 练习企业就是企业表里独立的一行（名字前缀「【演示】」/「【练习】」·plan='demo'），业务数据全按企业号归属；
  2. **只在多企业隔离生效的部署上开**：中央托管栈（`hosting.is_hosted()`·多租户隔离引擎按企业号过滤每一条查询）。
     客户机是单企业部署——业务表不按企业号过滤、`tenant.own_eid()` 靠「库里恰好一家企业」认自己——在那里多建一家会和真实数据混在一起，
     所以客户机上一律不建，如实说「单企业部署不能建演示企业」（练习请用「隔离与演练」里的试验场 / 流程试跑，它们不写真实数据）；
  3. **标记**：登记表 `demo_enterprises`（迁移 0059）+ 缓存库集合 `demo:eids`。`synthetic.synthetic_eids()` 把演示企业一并当成
     「不进统计的企业」——服务方后台用量 / 活跃度 / 企业列表汇总、匿名统计、服务质量统计、积分预警都不算它（告警只在服务方后台标「测试」）。

谁建：只有厂商（服务方后台·`/api/vendor/demo-enterprises`）。客户老板在「隔离与演练 › 演示企业」只能看到挂在自己名下的
练习企业（邀请码给新员工注册）。积分：演示 / 练习企业用自己的积分余额（出厂 0）——厂商用服务方后台原有的「充值」给它加
（积分明细写「服务方充值」）。谁付＝待定。假数据：固定的一套（产品 / 价格 / 客户 / 订单 / 协议价·名字一看就是演示·电话
一律 000 开头），含一个受管制品类的产品——价格红线照常生效：任何路径查它的价格都是空（锁测试核对）。到期（默认 30 天）
后停用；可「重置」（清掉业务数据、重新灌假数据、账号保留）或「删除」（全清）。
"""
from __future__ import annotations

import os
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

PURPOSES: dict[str, str] = {"sales_demo": "演示", "practice": "练习"}
REDIS_KEY = "demo:eids"
SEED_VERSION = 1
MSG: dict[str, str] = {
    "single": "这台服务器是单企业部署，演示企业没法和真实数据完全隔开，所以不能在这里建。练习可以用「试验场」和「流程试跑」，它们不写真实数据。",
    "bad_purpose": "用途只能是演示或练习",
    "bad_label": "请填写演示企业的名字（2~30 个字）",
    "not_demo": "这不是演示或练习企业，不能这样操作",
    "not_found": "找不到这家演示企业",
    "failed": "没建成，请稍后再试",
}

DDL = (
    "CREATE TABLE IF NOT EXISTS demo_enterprises ("
    " enterprise_id INTEGER PRIMARY KEY,"
    " purpose VARCHAR(16) NOT NULL DEFAULT 'sales_demo',"
    " label VARCHAR(60) NOT NULL DEFAULT '',"
    " parent_eid INTEGER,"
    " created_by VARCHAR(80) NOT NULL DEFAULT '',"
    " seed_version INTEGER NOT NULL DEFAULT 0,"
    " expires_at TIMESTAMPTZ,"
    " status VARCHAR(16) NOT NULL DEFAULT 'active',"
    " reset_at TIMESTAMPTZ,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now()"
    ")",
    "CREATE INDEX IF NOT EXISTS demo_enterprises_parent_idx ON demo_enterprises (parent_eid)",
)


class DemoError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message, self.status = message, status


def available() -> bool:
    """只有多企业隔离生效的部署（中央托管栈）才能建。"""
    from poc_pharma.shared import hosting
    return hosting.is_hosted()


def default_days() -> int:
    try:
        return max(1, min(365, int(os.getenv("DEMO_ENTERPRISE_DAYS", "30"))))
    except ValueError:
        return 30


# ── 假数据（固定一套·一看就是演示）──────────────────────────────────────────────────────────────

def _rx_category() -> str:
    """受管制品类里取一个名字（只读名单·不改判定）——演示价格红线：这个产品任何路径都不出价。"""
    from poc_pharma.shared import rx_categories
    return sorted(rx_categories.RX_CATEGORIES)[0]


def seed_rows(eid: int) -> dict[str, list[dict[str, Any]]]:
    """一家演示企业的假数据（纯函数·按企业号生成不撞车的编号）。"""
    p = f"D{int(eid)}"
    cats = ["日用品", "食品饮料", "办公用品", "电子配件"]
    products: list[dict[str, Any]] = []
    prices: list[dict[str, Any]] = []
    names = ["演示纸巾", "演示矿泉水", "演示签字笔", "演示数据线", "演示洗手液", "演示咖啡", "演示笔记本"]
    for i, n in enumerate(names, 1):
        pid = f"{p}-P{i:02d}"
        products.append({"product_id": pid, "product_name": n, "category": cats[(i - 1) % len(cats)],
                         "spec": "演示规格", "unit": "件", "stock": 100 + i * 10})
        base = 10 + i * 3
        prices.append({"product_id": pid, "factory_price": base * 0.6, "wholesale_price": base * 0.8,
                       "retail_price": float(base), "vip_price": base * 0.9})
    rx_pid = f"{p}-P99"
    products.append({"product_id": rx_pid, "product_name": "演示受管制品", "category": _rx_category(),
                     "spec": "演示规格", "unit": "件", "stock": 50})
    prices.append({"product_id": rx_pid, "factory_price": 30.0, "wholesale_price": 40.0, "retail_price": 50.0,
                   "vip_price": 45.0})
    customers = [{"customer_id": f"{p}-C{i:02d}", "customer_name": f"演示客户{i:02d}", "customer_type": t,
                  "tier": tier, "contact_person": f"演示联系人{i:02d}", "contact_phone": f"000-0000-{i:04d}",
                  "province": prov, "is_vip": i <= 2}
                 for i, (t, tier, prov) in enumerate([("连锁", "A", "华东"), ("单店", "B", "华南"), ("连锁", "A", "华北"),
                                                       ("单店", "C", "西南"), ("批发", "B", "华中"), ("单店", "C", "东北")], 1)]
    now = datetime.now(UTC)
    orders = [{"order_id": f"{p}-O{i:04d}", "customer_id": customers[i % len(customers)]["customer_id"],
               "total_amount": float(200 + (i * 137) % 1800), "status": "completed" if i % 5 else "pending",
               "sales_person": "演示销售", "order_date": now - timedelta(days=(i * 2) % 60)} for i in range(1, 31)]
    agreements = [{"customer_id": customers[0]["customer_id"], "product_id": products[0]["product_id"], "agreed_price": 11.5},
                  {"customer_id": customers[1]["customer_id"], "product_id": products[1]["product_id"], "agreed_price": 14.0}]
    return {"products": products, "prices": prices, "customers": customers, "orders": orders,
            "customer_agreements": agreements, "rx_product_id": [{"product_id": rx_pid}]}


async def _seed(conn: Any, eid: int) -> dict[str, int]:
    d = seed_rows(eid)
    for r in d["products"]:
        await conn.execute(
            "INSERT INTO products (product_id, product_name, category, spec, unit, stock, enterprise_id)"
            " VALUES ($1,$2,$3,$4,$5,$6,$7) ON CONFLICT (product_id) DO NOTHING",
            r["product_id"], r["product_name"], r["category"], r["spec"], r["unit"], r["stock"], eid)
    for r in d["prices"]:
        await conn.execute(
            "INSERT INTO prices (product_id, factory_price, wholesale_price, retail_price, vip_price, changed_by, note, enterprise_id)"
            " VALUES ($1,$2,$3,$4,$5,'演示数据','演示数据',$6)",
            r["product_id"], r["factory_price"], r["wholesale_price"], r["retail_price"], r["vip_price"], eid)
    for r in d["customers"]:
        await conn.execute(
            "INSERT INTO customers (customer_id, customer_name, customer_type, tier, contact_person, contact_phone, province,"
            " is_vip, enterprise_id) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT (customer_id) DO NOTHING",
            r["customer_id"], r["customer_name"], r["customer_type"], r["tier"], r["contact_person"], r["contact_phone"],
            r["province"], r["is_vip"], eid)
    for r in d["orders"]:
        await conn.execute(
            "INSERT INTO orders (order_id, customer_id, total_amount, status, sales_person, order_date, enterprise_id)"
            " VALUES ($1,$2,$3,$4,$5,$6,$7) ON CONFLICT (order_id) DO NOTHING",
            r["order_id"], r["customer_id"], r["total_amount"], r["status"], r["sales_person"], r["order_date"], eid)
    for r in d["customer_agreements"]:
        await conn.execute(
            "INSERT INTO customer_agreements (customer_id, product_id, agreed_price, changed_by, note, enterprise_id)"
            " VALUES ($1,$2,$3,'演示数据','演示数据',$4)", r["customer_id"], r["product_id"], r["agreed_price"], eid)
    return {k: len(v) for k, v in d.items() if k != "rx_product_id"}


# ── 登记 / 缓存库标记 ──────────────────────────────────────────────────────────────────────

async def _ensure(conn: Any) -> None:
    from poc_pharma.shared import ddl_guard
    await ddl_guard.run(conn, DDL, label="演示企业")


async def _mark(eid: int, on: bool) -> None:
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        if on:
            await r.sadd(REDIS_KEY, str(int(eid)))
        else:
            await r.srem(REDIS_KEY, str(int(eid)))
        from poc_pharma.shared import synthetic
        await synthetic.refresh(r)
    except Exception:  # noqa: BLE001 缓存库不通：登记表照样是权威（下一次 refresh_marks 补上）
        pass


async def refresh_marks() -> int:
    """按登记表把缓存库集合补齐（启动 / 定时调用都安全）。"""
    from poc_pharma.db import db_client
    try:
        async with db_client.get_connection() as conn:
            await _ensure(conn)
            rows = await conn.fetch("SELECT enterprise_id FROM demo_enterprises WHERE status <> 'deleted'")
        for r in rows:
            await _mark(int(r["enterprise_id"]), True)
        return len(rows)
    except Exception:  # noqa: BLE001
        return 0


def _account(eid: int) -> str:
    return f"demo{int(eid)}.{secrets.token_hex(3)}@demo.invalid"


def _password() -> str:
    return "Dm-" + secrets.token_urlsafe(9) + "7a"


async def create(purpose: str, label: str, *, by: str = "", parent_eid: int | None = None,
                 days: int | None = None) -> dict[str, Any]:
    """建一家演示 / 练习企业 + 一个老板账号（密码只在这里给一次）+ 灌假数据。"""
    if not available():
        raise DemoError(MSG["single"], 409)
    if purpose not in PURPOSES:
        raise DemoError(MSG["bad_purpose"])
    label = (label or "").strip()
    if not (2 <= len(label) <= 30):
        raise DemoError(MSG["bad_label"])
    from poc_pharma.db import db_client
    from poc_pharma.shared import webauth
    name = f"【{PURPOSES[purpose]}】{label}"
    pw = _password()
    exp = datetime.now(UTC) + timedelta(days=int(days or default_days()))
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        async with conn.transaction():
            ent = None
            for _ in range(8):
                code = webauth.gen_invite_code()
                if not await conn.fetchrow("SELECT 1 FROM enterprises WHERE invite_code=$1", code):
                    ent = await conn.fetchrow(
                        "INSERT INTO enterprises(name, invite_code, status, plan) VALUES($1,$2,'active','demo')"
                        " RETURNING enterprise_id, name, invite_code", name, code)
                    break
            if ent is None:
                raise DemoError(MSG["failed"], 500)
            eid = int(ent["enterprise_id"])
            acc = _account(eid)
            user = await conn.fetchrow(
                "INSERT INTO app_users(account, account_type, password_hash, role, name, enterprise_id, status, verified)"
                " VALUES($1,'email',$2,'boss',$3,$4,'active',FALSE) RETURNING user_id",
                acc, webauth.hash_password(pw), "演示老板", eid)
            await conn.execute("UPDATE enterprises SET boss_user_id=$1 WHERE enterprise_id=$2", user["user_id"], eid)
            await conn.execute(
                "INSERT INTO demo_enterprises (enterprise_id, purpose, label, parent_eid, created_by, seed_version, expires_at)"
                " VALUES ($1,$2,$3,$4,$5,$6,$7)", eid, purpose, label, parent_eid, str(by)[:80], SEED_VERSION, exp)
            counts = await _seed(conn, eid)
    await _mark(eid, True)
    _audit("demo_enterprise_create", eid=eid, purpose=purpose, by=by, parent_eid=parent_eid)
    return {"ok": True, "enterprise_id": eid, "name": name, "invite_code": ent["invite_code"], "boss_account": acc,
            "boss_password": pw, "expires_at": int(exp.timestamp()), "seeded": counts}


def _audit(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass


def _view(r: Any) -> dict[str, Any]:
    d = dict(r)
    for k in ("expires_at", "created_at", "reset_at"):
        v = d.get(k)
        d[k] = int(v.timestamp()) if v is not None and hasattr(v, "timestamp") else None
    d["purpose_label"] = PURPOSES.get(str(d.get("purpose") or ""), "演示")
    return d


async def list_all(*, parent_eid: int | None = None) -> list[dict[str, Any]]:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        sql = ("SELECT d.enterprise_id, d.purpose, d.label, d.parent_eid, d.created_by, d.seed_version, d.expires_at,"
               " d.status, d.reset_at, d.created_at, e.name, e.invite_code FROM demo_enterprises d"
               " LEFT JOIN enterprises e ON e.enterprise_id = d.enterprise_id WHERE d.status <> 'deleted'")
        if parent_eid is not None:
            rows = await conn.fetch(sql + " AND d.parent_eid=$1 ORDER BY d.created_at DESC", int(parent_eid))
        else:
            rows = await conn.fetch(sql + " ORDER BY d.created_at DESC")
    return [_view(r) for r in rows]


async def reset(eid: int, *, by: str = "") -> dict[str, Any]:
    """清掉业务数据（账号保留）→ 重新灌假数据。只许演示 / 练习企业。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import enterprise_wipe
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        if not await enterprise_wipe.is_demo(conn, int(eid)):
            raise DemoError(MSG["not_demo"], 403)
        removed = await enterprise_wipe.execute(conn, int(eid), keep=enterprise_wipe.ACCOUNT_TABLES)
        async with conn.transaction():
            counts = await _seed(conn, int(eid))
            await conn.execute("UPDATE demo_enterprises SET reset_at=now(), seed_version=$2 WHERE enterprise_id=$1",
                               int(eid), SEED_VERSION)
    _audit("demo_enterprise_reset", eid=int(eid), by=by)
    return {"ok": True, "removed": removed, "seeded": counts}


async def restore_after_drill(eid: int, *, by: str = "") -> dict[str, Any]:
    """退订演练把这家演示企业连账号一起删光之后：重建一个老板账号（新密码只给一次）+ 重新灌假数据。只许演示 / 练习企业。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import enterprise_wipe, webauth
    pw = _password()
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        if not await enterprise_wipe.is_demo(conn, int(eid)):
            raise DemoError(MSG["not_demo"], 403)
        async with conn.transaction():
            acc = _account(int(eid))
            user = await conn.fetchrow(
                "INSERT INTO app_users(account, account_type, password_hash, role, name, enterprise_id, status, verified)"
                " VALUES($1,'email',$2,'boss',$3,$4,'active',FALSE) RETURNING user_id",
                acc, webauth.hash_password(pw), "演示老板", int(eid))
            await conn.execute("UPDATE enterprises SET boss_user_id=$1 WHERE enterprise_id=$2", user["user_id"], int(eid))
            counts = await _seed(conn, int(eid))
            await conn.execute("UPDATE demo_enterprises SET reset_at=now(), seed_version=$2 WHERE enterprise_id=$1",
                               int(eid), SEED_VERSION)
    _audit("demo_enterprise_restore", eid=int(eid), by=by)
    return {"ok": True, "boss_account": acc, "boss_password": pw, "seeded": counts}


async def delete(eid: int, *, by: str = "") -> dict[str, Any]:
    """全清（含账号）+ 企业行改「已停用」+ 登记标删除 + 缓存库去标记。只许演示 / 练习企业。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import enterprise_wipe
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        if not await enterprise_wipe.is_demo(conn, int(eid)):
            raise DemoError(MSG["not_demo"], 403)
        removed = await enterprise_wipe.execute(conn, int(eid))
        await conn.execute("UPDATE enterprises SET status='suspended', boss_user_id=NULL WHERE enterprise_id=$1", int(eid))
        await conn.execute("UPDATE demo_enterprises SET status='deleted' WHERE enterprise_id=$1", int(eid))
    await _mark(int(eid), False)
    _audit("demo_enterprise_delete", eid=int(eid), by=by)
    return {"ok": True, "removed": removed}


async def expire_due() -> int:
    """到期的停用（企业行 status='suspended'·数据留着，厂商可续期或删除）。返回停用了几家。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        rows = await conn.fetch("UPDATE demo_enterprises SET status='expired' WHERE status='active' AND expires_at < now()"
                                " RETURNING enterprise_id")
        for r in rows:
            await conn.execute("UPDATE enterprises SET status='suspended' WHERE enterprise_id=$1", int(r["enterprise_id"]))
    return len(rows)


__all__ = ["DDL", "DemoError", "MSG", "PURPOSES", "REDIS_KEY", "available", "create", "delete", "expire_due", "list_all",
           "refresh_marks", "reset", "restore_after_drill", "seed_rows"]
