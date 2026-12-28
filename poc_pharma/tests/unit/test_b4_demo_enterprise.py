"""演示和练习企业。

锁住：① 客户机（单企业部署）一律不建、如实说为什么；② 托管栈上建出来是独立企业行 + 登记 + 不进统计的标记；③ 假数据编号带企业号不撞车、
电话一看就是假的、含一个受管制品类产品且**价格红线照常 0 价**；④ 清数据只认登记表里的演示企业，真实企业一行不删；⑤ 重置保留账号；
⑥ 删除连积分流水 / 审计链等保留表都不碰；⑦ 迁移 / schema / 代码自愈同一份。"""
from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest

from poc_pharma.shared import demo_enterprise as de
from poc_pharma.shared import enterprise_wipe as ew
from poc_pharma.shared import synthetic, webauth

PKG = Path(__file__).resolve().parents[2]


class _Tx:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *a: Any) -> bool:
        return False


class FakeConn:
    """够用的假连接：记录每一句 SQL；information_schema 按 cols 回；count/delete 按 rows 回。"""

    def __init__(self, cols: dict[str, list[str]] | None = None, demo: set[int] | None = None,
                 rows: dict[str, int] | None = None) -> None:
        self.cols = cols or {}
        self.demo = demo or set()
        self.rows = rows or {}
        self.sql: list[tuple[str, tuple[Any, ...]]] = []
        self.next_eid = 900

    def transaction(self) -> _Tx:
        return _Tx()

    async def execute(self, sql: str, *args: Any) -> str:
        self.sql.append((sql, args))
        if sql.startswith("DELETE FROM"):
            t = sql.split('"')[1]
            return f"DELETE {self.rows.get(t, 0)}"
        return "OK"

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        self.sql.append((sql, args))
        if "information_schema.columns" in sql:
            return [{"table_name": t, "column_name": c} for t, cs in self.cols.items() for c in cs]
        return []

    async def fetchval(self, sql: str, *args: Any) -> Any:
        self.sql.append((sql, args))
        if "FROM demo_enterprises" in sql:
            return 1 if int(args[0]) in self.demo else None
        if sql.startswith("SELECT count(*)"):
            return self.rows.get(sql.split('"')[1], 0)
        return None

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        self.sql.append((sql, args))
        if "INSERT INTO enterprises" in sql:
            self.next_eid += 1
            return {"enterprise_id": self.next_eid, "name": args[0], "invite_code": args[1]}
        if "INSERT INTO app_users" in sql:
            return {"user_id": 77}
        return None


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> FakeConn:
    conn = FakeConn(cols={"products": ["enterprise_id"], "prices": ["enterprise_id"], "orders": ["enterprise_id"],
                          "customers": ["enterprise_id"], "app_users": ["enterprise_id"], "points_ledger": ["enterprise_id"],
                          "audit_log": ["chat_id"], "kb_chunks": ["chat_id"], "content_drafts": ["eid"],
                          "approval_requests": ["chat_id"], "chat_messages": ["chat_id"], "enterprises": ["enterprise_id"]},
                    demo={901}, rows={"products": 8, "prices": 8, "orders": 30, "customers": 6, "app_users": 1,
                                      "kb_chunks": 4, "content_drafts": 2, "approval_requests": 1})

    class _Ctx:
        async def __aenter__(self) -> FakeConn:
            return conn

        async def __aexit__(self, *a: Any) -> bool:
            return False
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", lambda: _Ctx())
    marks: list[tuple[int, bool]] = []

    async def _mark(eid: int, on: bool) -> None:
        marks.append((eid, on))
    monkeypatch.setattr(de, "_mark", _mark)
    conn.marks = marks  # type: ignore[attr-defined]
    return conn


async def test_客户机单企业部署_不建_如实说(db: FakeConn) -> None:
    assert de.available() is False
    with pytest.raises(de.DemoError) as ei:
        await de.create("sales_demo", "华东演示")
    assert ei.value.status == 409 and "单企业部署" in ei.value.message
    assert not any("INSERT" in s for s, _ in db.sql)
    from poc_pharma import demo_api
    r = await demo_api.boss_demo_view(user={"enterprise_id": 1, "role": "boss"})
    assert r["available"] is False and r["items"] == [] and "单企业部署" in r["note"]


async def test_托管栈_建独立企业_登记_标记_假数据带企业号(db: FakeConn, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    r = await de.create("practice", "新人练习", by="vendor-a", parent_eid=5, days=7)
    eid = r["enterprise_id"]
    assert r["name"] == "【练习】新人练习" and r["boss_account"].endswith("@demo.invalid")
    assert webauth.password_problem(r["boss_password"]) is None
    ent = next(a for s, a in db.sql if "INSERT INTO enterprises" in s)
    assert "'demo'" in next(s for s, _ in db.sql if "INSERT INTO enterprises" in s)
    assert ent[0] == "【练习】新人练习"
    reg = next(a for s, a in db.sql if "INSERT INTO demo_enterprises" in s)
    assert reg[0] == eid and reg[1] == "practice" and reg[3] == 5
    seeds = [a for s, a in db.sql if s.startswith("INSERT INTO products")]
    assert seeds and all(a[-1] == eid for a in seeds)            # 业务行全部归这家演示企业
    assert db.marks == [(eid, True)]                               # type: ignore[attr-defined]
    assert r["seeded"]["orders"] == 30


async def test_用途与名字校验(db: FakeConn, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    with pytest.raises(de.DemoError):
        await de.create("hack", "名字")
    with pytest.raises(de.DemoError):
        await de.create("sales_demo", "x")


def test_假数据_编号不撞车_电话是假的_有受管制品() -> None:
    d = de.seed_rows(12345)
    ids = [p["product_id"] for p in d["products"]] + [c["customer_id"] for c in d["customers"]] + [o["order_id"] for o in d["orders"]]
    assert all(i.startswith("D12345-") and len(i) <= 20 for i in ids) and len(ids) == len(set(ids))
    assert all(c["contact_phone"].startswith("000-") for c in d["customers"])
    assert all("演示" in p["product_name"] for p in d["products"])
    from poc_pharma.shared import rx_categories
    rx = [p for p in d["products"] if p["category"] in rx_categories.sensitive_categories()]
    assert len(rx) == 1


async def test_价格红线_演示受管制品任何价格都不出(monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.agents.sales.capabilities.price_lookup as price_lookup
    d = de.seed_rows(7)
    rx = next(p for p in d["products"] if p["product_id"].endswith("P99"))
    monkeypatch.setattr(price_lookup, "fetch_product_by_id", AsyncMock(return_value=rx))
    out = await price_lookup.lookup_price(rx["product_id"])
    assert out["applicable_price"] is None and out["is_prescription"] is True
    for k in ("factory_price", "wholesale_price", "retail_price", "vip_price"):
        assert k not in out


async def test_清数据_只认登记表_真实企业一行不删(db: FakeConn) -> None:
    with pytest.raises(ew.NotDemoError):
        await ew.execute(db, 1)                                  # 真实企业
    with pytest.raises(ew.NotDemoError):
        await ew.execute(db, 901, demo_only=False)
    assert not any(s.startswith("DELETE") for s, _ in db.sql)


async def test_清单_保留表不列_顺序先子表后父表(db: FakeConn) -> None:
    plan = await ew.plan(db, 901)
    tables = [p["table"] for p in plan]
    assert "points_ledger" not in tables and "audit_log" not in tables and "enterprises" not in tables
    assert tables.index("prices") < tables.index("products") and tables.index("orders") < tables.index("customers")
    assert "kb_chunks" in tables and "content_drafts" in tables and "approval_requests" in tables
    assert "chat_messages" not in tables                           # chat_id 但不是知识库 / 审批：不靠前缀删
    kb = next(a for s, a in db.sql if s.startswith('SELECT count(*) FROM "kb_chunks"'))
    assert kb == ("internal:901", "dash:901:%")


async def test_重置保留账号_删除连账号(db: FakeConn, monkeypatch: pytest.MonkeyPatch) -> None:
    await de.reset(901)
    deleted = [s.split('"')[1] for s, _ in db.sql if s.startswith("DELETE")]
    assert "app_users" not in deleted and "products" in deleted
    assert any(s.startswith("INSERT INTO products") for s, _ in db.sql)
    db.sql.clear()
    r = await de.delete(901)
    deleted = [s.split('"')[1] for s, _ in db.sql if s.startswith("DELETE")]
    assert "app_users" in deleted and "points_ledger" not in deleted
    assert any("status='suspended'" in s for s, _ in db.sql) and r["ok"]
    with pytest.raises(de.DemoError):
        await de.reset(1)


async def test_演示企业不进统计(monkeypatch: pytest.MonkeyPatch) -> None:
    class _R:
        async def smembers(self, k: str) -> set[str]:
            return {"3"} if k == "synthetic:eids" else {"901"}
    monkeypatch.setitem(synthetic._cache, "demo", frozenset())
    await synthetic.refresh(_R())
    assert synthetic.is_synthetic(901) and synthetic.is_synthetic(3) and not synthetic.is_synthetic(1)
    monkeypatch.setitem(synthetic._cache, "demo", frozenset())


def test_迁移_schema_代码自愈同一份() -> None:
    mig = (PKG / "db/migrations/0059_demo_enterprises.sql").read_text(encoding="utf-8")
    sch = (PKG / "db/schema.sql").read_text(encoding="utf-8")
    for col in ("parent_eid", "seed_version", "expires_at", "reset_at"):
        assert col in mig and col in sch and col in de.DDL[0]
    assert "ddl_guard.run(conn, DDL" in inspect.getsource(de._ensure)
