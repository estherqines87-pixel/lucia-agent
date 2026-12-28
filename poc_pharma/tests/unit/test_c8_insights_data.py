# ruff: noqa: N802
"""C8 数据层：导出文件四种表认列 / 自动识别 / 样本里受管制品钱类不显示 / 余额类整份替换·流水按指纹去重 /
Lucia 表 + 导入数据 + 业务全景整理成统一记录（应收：导入的 > 业务全景 > 没标回款的订单）/ 接口权限与上传上限登记。"""
from __future__ import annotations

import inspect
import io
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest

from poc_pharma.shared import biz_store
from poc_pharma.shared import insights_data as idata
from poc_pharma.tests.unit._stable import stable


def _xlsx(rows: list[list[Any]]) -> bytes:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


SALES = ("单据日期,单据编号,客户名称,存货编码,存货名称,数量,价税合计,成本金额,退货数量\n"
         "2026-11-01,XS1,华东客户,P1,维C片,10,125,80,\n"
         "2026/11/02,XS2,华东客户,P2,管制品X,5,440,300,1\n"
         "合计,,,,,15,565,,\n").encode("gb18030")


def test_销售明细_认列_合计行跳过_日期两种写法() -> None:
    rows, info = idata.parse("sales", "销售.csv", SALES)
    assert len(rows) == 2 and info["skipped"] >= 1
    assert rows[0]["row_date"] == date(2026, 11, 1) and rows[1]["row_date"] == date(2026, 11, 2)
    assert rows[1]["cost"] == Decimal("300.00") and rows[1]["extra"]["returned_qty"] == "1"
    assert rows[0]["row_key"] != rows[1]["row_key"] and len(rows[0]["row_key"]) == 40


def test_四种表_自动识别() -> None:
    assert idata.detect("s.csv", SALES)[0] == "sales"
    ar = "客户名称,单据编号,应收余额,单据日期,到期日\n甲,F1,1000,2026-08-01,2026-09-01\n".encode()
    assert idata.detect("ar.csv", ar)[0] == "receivables"
    inv = _xlsx([["存货档案"], ["存货编码", "存货名称", "现存量", "在途数量", "安全库存", "计量单位"], ["P1", "维C片", 20, 50, 30, "盒"]])
    assert idata.detect("inv.xlsx", inv)[0] == "inventory"
    po = "订单日期,供应商,存货名称,数量,单价,到货日期\n2026-10-01,甲供应,维C片,100,3.5,2026-10-08\n".encode()
    assert idata.detect("po.csv", po)[0] == "purchases"
    rows, _ = idata.parse("purchases", "po.csv", po)
    assert rows[0]["extra"] == {"unit_price": "3.50", "lead_days": "7"}
    rows, _ = idata.parse("inventory", "inv.xlsx", inv)
    assert rows[0]["qty"] == Decimal("20") and rows[0]["extra"] == {"in_transit": "50", "safety": "30", "unit": "盒"}
    with pytest.raises(idata.InsightImportError):
        idata.parse("sales", "x.csv", "甲,乙\n1,2\n".encode())


class _Conn:
    def __init__(self) -> None:
        self.rows: list[tuple] = []
        self.deleted: list[tuple] = []

    async def execute(self, sql: str, *args: Any) -> str:
        if sql.startswith("DELETE"):
            self.deleted.append(args)
            return "DELETE 3"
        if sql.startswith("INSERT INTO insight_rows"):
            key = (args[0], args[1], args[3])
            if any((r[0], r[1], r[3]) == key for r in self.rows):
                return "INSERT 0 0"
            self.rows.append(args)
            return "INSERT 0 1"
        return "OK"

    def transaction(self) -> Any:
        @asynccontextmanager
        async def _t() -> Any:
            yield None
        return _t()


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Any:
    biz_store.use_memory()
    conn = _Conn()
    idata._ENSURED["ok"] = True

    @asynccontextmanager
    async def _gc() -> Any:
        yield conn
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _gc)

    async def _names() -> set[str]:
        return {"管制品X"}
    monkeypatch.setattr(idata, "restricted_names", _names)
    yield conn
    biz_store.use_postgres()
    idata._ENSURED["ok"] = False


async def test_导入_样本里受管制品钱类不显示_流水去重(db: _Conn) -> None:
    user = {"user_id": 1, "name": "老板", "role": "boss"}
    r = await idata.import_file(7, user, "auto", "销售.csv", SALES)
    assert r["dataset"] == "sales" and r["added"] == 2 and r["duplicates"] == 0
    x = next(s for s in r["sample"] if s["item"] == "管制品X")
    assert x["amount"] == "【依规不显示】" and x["cost"] == "【依规不显示】" and "440" not in stable(x)
    assert next(s for s in r["sample"] if s["item"] == "维C片")["amount"] == "125.00"
    r2 = await idata.import_file(7, user, "sales", "销售.csv", SALES)
    assert r2["added"] == 0 and r2["duplicates"] == 2 and db.deleted == []
    assert len(await idata.list_batches(7)) == 2


async def test_余额类_新导入整份替换旧的_旧批次标替换(db: _Conn) -> None:
    user = {"user_id": 1}
    ar = "客户名称,应收余额,单据日期\n甲,1000,2026-08-01\n".encode()
    b1 = await idata.import_file(7, user, "receivables", "ar.csv", ar)
    b2 = await idata.import_file(7, user, "receivables", "ar2.csv", "客户名称,应收余额,单据日期\n乙,500,2026-09-01\n".encode())
    assert len(db.deleted) == 2 and db.deleted[-1] == (7, "receivables")
    ids = [b["id"] for b in await idata.list_batches(7)]
    assert ids == [b2["batch_id"]] and b1["batch_id"] not in ids


async def test_名单读不到_样本钱类全隐藏(db: _Conn, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _none() -> None:
        return None
    monkeypatch.setattr(idata, "restricted_names", _none)
    r = await idata.import_file(7, {"user_id": 1}, "sales", "销售.csv", SALES)
    assert all(s["amount"] == "【依规不显示】" for s in r["sample"])


# ══════════ 读：统一记录 ══════════
class _ReadConn:
    def __init__(self, tables: dict[str, list[dict[str, Any]]]) -> None:
        self.t = tables

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        if "FROM orders o" in sql:
            return self.t.get("orders", [])
        if "FROM ecom_orders" in sql:
            return self.t.get("ecom", [])
        if "FROM recon_txns" in sql:
            return self.t.get("recon", [])
        if "FROM insight_rows" in sql:
            return self.t.get(f"imp:{args[1]}", [])
        if "FROM products" in sql:
            return self.t.get("products", [])
        return []

    async def execute(self, *a: Any) -> str:
        return "OK"


def _dt(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=UTC)


async def test_统一记录_应收先用导入的_没有才用没标回款也没配上的订单(monkeypatch: pytest.MonkeyPatch) -> None:
    tables: dict[str, list[dict[str, Any]]] = {
        "orders": [{"order_id": "SO1", "total_amount": Decimal("100"), "status": "shipped", "order_date": _dt("2026-10-01"),
                    "customer_name": "甲"},
                   {"order_id": "SO2", "total_amount": Decimal("50"), "status": "paid", "order_date": _dt("2026-10-02"),
                    "customer_name": "甲"},
                   {"order_id": "SO3", "total_amount": Decimal("70"), "status": "pending", "order_date": _dt("2026-10-03"),
                    "customer_name": "乙"}],
        "recon": [{"order_ref": "orders:SO3", "txn_time": _dt("2026-10-20"), "amount": Decimal("70")}],
        "ecom": [{"platform": "taobao", "order_no": "T1", "status": "refunded", "amount": Decimal("9"),
                  "t": _dt("2026-10-05"), "items": '[{"name": "维C片", "sku": "S1", "qty": 2}]'}],
        "products": [{"product_id": "P1", "product_name": "维C片", "stock": 5, "unit": "盒"}],
    }

    @asynccontextmanager
    async def _gc() -> Any:
        yield _ReadConn(tables)
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _gc)
    idata._ENSURED["ok"] = True

    async def _nodocs(eid: Any) -> list[Any]:
        return []
    monkeypatch.setattr(idata, "doc_purchases", _nodocs)
    d = await idata.load(7, date(2026, 11, 16))
    assert [a["ref"] for a in d["ars"]] == ["SO1"]                 # 已付的、对账配上的都不算应收
    assert d["payments"][0]["order_date"] == date(2026, 10, 3) and d["payments"][0]["paid_date"] == date(2026, 10, 20)
    assert any(o["ref"] == "ecom:taobao:T1" and o["returned"] for o in d["orders"])
    assert d["lines"][0]["returned_qty"] == Decimal("2") and d["stock"][0]["source"] == "lucia"
    tables["imp:receivables"] = [{"row_date": date(2026, 9, 1), "party": "丙", "item": "", "item_code": "", "ref_no": "F9",
                                  "qty": None, "amount": Decimal("300"), "cost": None, "extra": '{"due": "2026-10-01"}'}]
    tables["imp:inventory"] = [{"row_date": None, "party": "", "item": "维C片", "item_code": "P1", "ref_no": "", "qty": Decimal("8"),
                                "amount": None, "cost": None, "extra": {"in_transit": "10"}}]
    d = await idata.load(7, date(2026, 11, 16))
    assert [a["customer"] for a in d["ars"]] == ["丙"] and d["ars"][0]["due"] == date(2026, 10, 1)
    assert [s["source"] for s in d["stock"]] == ["erp"] and d["stock"][0]["in_transit"] == Decimal("10")
    idata._ENSURED["ok"] = False


async def test_业务全景_有就并进来_没有导入的应收时用它_出错不影响(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys
    import types
    fake = types.ModuleType("poc_pharma.shared.bizview")

    async def _entities(eid: int, kind: str, **kw: Any) -> dict[str, Any]:
        if kind == "order":
            return {"items": [{"entity_id": 5, "current": {"date": "2026-11-01", "customer": {"value": "甲"}}}], "next": None}
        return {"items": [{"entity_id": 9, "names": ["INV-9"], "current": {"customer": "丁", "balance": "88",
                                                                           "due_date": "2026-10-01"}},
                          {"entity_id": 10, "current": {"customer": "戊", "balance": "0"}}], "next": None}
    fake.enabled = lambda eid: True  # type: ignore[attr-defined]
    fake.entities = _entities  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "poc_pharma.shared.bizview", fake)
    import poc_pharma.shared as pkg
    monkeypatch.setattr(pkg, "bizview", fake, raising=False)
    out = await idata.bizview_records(7, date(2026, 1, 1))
    assert out["orders"][0]["customer"] == "甲" and out["orders"][0]["count_only"]
    assert [(a["customer"], a["ref"], a["amount"]) for a in out["ars"]] == [("丁", "INV-9", Decimal("88"))]

    async def _boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("x")
    fake.entities = _boom  # type: ignore[attr-defined]
    assert await idata.bizview_records(7, date(2026, 1, 1)) == {"orders": [], "ars": []}


def test_说已付的判定() -> None:
    assert idata._says_paid({"fields": {"payment_status": {"value": "已结清"}}})
    assert idata._says_paid({"balance": "0.00"}) and idata._says_paid({"paid": True})
    assert not idata._says_paid({"status": "部分付款"}) and not idata._says_paid({"balance": "12"})
    assert not idata._says_paid(None)


# ══════════ 接口：权限 / 上传上限 ══════════
def _deps(route_path: str, method: str) -> set[str]:
    from poc_pharma import insights_api
    for r in insights_api.router.routes:
        if getattr(r, "path", "") == route_path and method in getattr(r, "methods", set()):
            return {getattr(d.call, "__name__", "") or repr(d.call) for d in r.dependant.dependencies}
    raise AssertionError(route_path)


def test_接口_经营数据只给老板经理_改阈值老板经理_导入路径登记了上限() -> None:
    from poc_pharma import dashboard_api, insights_api, main
    biz, boss = dashboard_api._biz_viewer, dashboard_api._boss_only
    for r in insights_api.router.routes:
        calls = [d.call for d in r.dependant.dependencies]
        if r.path == "/api/dashboard/insights/config" and "POST" in r.methods:
            assert biz in calls and boss not in calls                 # 经理也能改（留痕并告诉老板）
        elif r.path.startswith("/api/dashboard/vouchers"):
            assert insights_api._voucher_user in calls, r.path        # 能力「凭证起草」（出厂老板 + 经理）
        else:
            assert biz in calls or boss in calls, r.path
    assert main._SIZED_UPLOAD_PATHS["/api/dashboard/insights/import"] >= insights_api.MAX_IMPORT
    src = inspect.getsource(insights_api.insights_import)
    assert "_scan_or_422" in src and src.index("_scan_or_422") < src.index("import_file")
