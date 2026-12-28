# ruff: noqa: N802
"""价格补充 组行为锁。

A1 批量导入（预览自动认列/逐行判定/受管制行价格 null/提交走 price_admin 带批次号/同 token 二次提交拒绝/
撤销只打标记不 DELETE）· A2 价格列表与历史（合并后当前价·rx 恒 null·manager 无出厂价·多租户 SQL）·
A3 变更记录 CSV（BOM·受管制行价格列空·manager 无出厂列）· A4 价目表（受管制不列·出厂不列·下架不列·
活动注·协议压·Aria 工具四处登记）。
必锁：敏感品类数字在 preview/list/history/csv/pricelist 五处都不出现。
"""
from __future__ import annotations

import csv
import io
import json
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from poc_pharma import dashboard_api, price_api
from poc_pharma.agents.sales.capabilities import price_list_gen as plg
from poc_pharma.db import db_client
from poc_pharma.db import price_admin as pa
from poc_pharma.shared.clock import now_local

_FROZEN_NOW = now_local()
TODAY = _FROZEN_NOW.date()


@pytest.fixture(autouse=True)
def _freeze_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """「今天」在导入时算好，被测代码在运行时经 clock.now_local 再算——全量跑跨过当地零点两边差一天就误报。冻在导入那一刻：所
    有经 clock.now_local 取的「现在」都等于 _FROZEN_NOW（不论各模块怎么 import 它）。"""
    from datetime import datetime as _dt

    from poc_pharma.shared import clock as _clock

    class _Frozen(_dt):
        @classmethod
        def now(cls, tz=None):  # type: ignore[override]
            return _FROZEN_NOW.astimezone(tz) if tz is not None else _FROZEN_NOW.replace(tzinfo=None)
    monkeypatch.setattr(_clock, "datetime", _Frozen)
RX = "受管制品类"                       # 代码默认价格红线名单里的品类
RX_F, RX_W, RX_R, RX_V = "7777", "8888", "9999", "6666"    # 受管制品的四个价（库里）
RX_DIGITS = (RX_F, RX_W, RX_R, RX_V)


def _dt(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, 10, 0, 0)


class _World:
    """内存里的产品/价格/协议/批次表——假连接按 SQL 关键词在这上面读写。"""

    def __init__(self) -> None:
        self.products: list[dict[str, Any]] = [
            {"product_id": "P1", "product_name": "普通品A", "category": "常规", "spec": "10片",
             "status": "on_sale", "off_shelf_until": None, "import_batch_id": None},
            {"product_id": "P2", "product_name": "管制品B", "category": RX, "spec": "5支",
             "status": "on_sale", "off_shelf_until": None, "import_batch_id": None},
            {"product_id": "P3", "product_name": "下架品C", "category": "常规", "spec": "",
             "status": "off_shelf", "off_shelf_until": TODAY + timedelta(days=10),
             "import_batch_id": None},
        ]
        self.prices: list[dict[str, Any]] = [
            self._p(1, "P1", 20, 32, 40, 28, TODAY - timedelta(days=30)),
            self._p(2, "P1", None, 30, None, None, TODAY - timedelta(days=1), TODAY + timedelta(days=5),
                    note="国庆促销"),
            self._p(3, "P2", RX_F, RX_W, RX_R, RX_V, TODAY - timedelta(days=20)),
            self._p(4, "P3", 10, 15, 20, None, TODAY - timedelta(days=20)),
        ]
        self.agreements: list[dict[str, Any]] = [
            {"agreement_id": 1, "customer_id": "C1", "product_id": "P1", "agreed_price": Decimal("29"),
             "valid_from": TODAY - timedelta(days=10), "valid_until": None, "voided_at": None,
             "changed_by": "老板", "note": "", "created_at": _dt(TODAY - timedelta(days=10))},
            {"agreement_id": 2, "customer_id": "C1", "product_id": "P2", "agreed_price": Decimal(RX_W),
             "valid_from": TODAY - timedelta(days=10), "valid_until": None, "voided_at": None,
             "changed_by": "老板", "note": "", "created_at": _dt(TODAY - timedelta(days=10))},
        ]
        self.customers = [{"customer_id": "C1", "customer_name": "张三药店", "tier": "A", "is_vip": True}]
        self.batches: list[dict[str, Any]] = []
        self.calls: list[tuple[str, tuple]] = []

    @staticmethod
    def _p(pid, prod, f, w, r, v, frm, to=None, *, note="") -> dict[str, Any]:
        dec = lambda x: Decimal(str(x)) if x is not None else None  # noqa: E731
        return {"price_id": pid, "product_id": prod, "factory_price": dec(f), "wholesale_price": dec(w),
                "retail_price": dec(r), "vip_price": dec(v), "effective_from": frm, "effective_to": to,
                "voided_at": None, "changed_by": "老板", "note": note, "created_at": _dt(frm),
                "import_batch_id": None}

    # ── 假连接 ──
    async def fetch(self, sql, *a):
        self.calls.append((sql, a))
        if "FROM products WHERE" in sql:
            rows = list(self.products)
            if "ILIKE" in sql:
                kw = str(a[0]).strip("%").lower()
                rows = [p for p in rows if kw in p["product_name"].lower() or kw in p["product_id"].lower()]
            if "COALESCE(status" in sql:
                st = [x for x in a if x in pa.PRODUCT_STATUSES][0]
                rows = [p for p in rows if (p["status"] or "on_sale") == st]
            if "OFFSET" in sql:
                lim, off = int(a[-2]), int(a[-1])
                rows = rows[off:off + lim]
            return [dict(p) for p in rows]
        if "FROM prices WHERE product_id = ANY" in sql:
            return [dict(p) for p in self.prices if p["product_id"] in a[0]]
        if "FROM prices WHERE product_id = $1" in sql:
            rows = [dict(p) for p in self.prices if p["product_id"] == a[0]]
            rows.sort(key=lambda r: (r["effective_from"], r["price_id"]), reverse=True)
            return rows
        if "FROM prices p" in sql:                         # 变更 CSV
            out = []
            for p in self.prices:
                prod = next(x for x in self.products if x["product_id"] == p["product_id"])
                out.append({**p, "product_name": prod["product_name"], "category": prod["category"]})
            return out
        if "FROM customer_agreements a" in sql:            # 历史 / CSV
            out = []
            for ag in self.agreements:
                if "a.product_id = $1" in sql and ag["product_id"] != a[0]:
                    continue
                prod = next(x for x in self.products if x["product_id"] == ag["product_id"])
                out.append({**ag, "customer_name": "张三药店", "product_name": prod["product_name"],
                            "category": prod["category"]})
            return out
        if "FROM customer_agreements WHERE customer_id = $1" in sql:   # 价目表协议
            return [dict(ag) for ag in self.agreements if ag["customer_id"] == a[0]]
        if "FROM price_import_batches" in sql:
            return sorted((dict(b) for b in self.batches), key=lambda b: -b["batch_id"])
        if "sensitive_terms" in sql or "FROM enterprises" in sql:
            return []
        raise AssertionError(f"意外 fetch: {sql}")

    async def fetchrow(self, sql, *a):
        self.calls.append((sql, a))
        if "FROM products WHERE product_id = $1" in sql:
            p = next((x for x in self.products if x["product_id"] == a[0]), None)
            return dict(p) if p else None
        if "FROM customers WHERE customer_id = $1" in sql:
            c = next((x for x in self.customers if x["customer_id"] == a[0]), None)
            return dict(c) if c else None
        if "INSERT INTO products" in sql:
            if any(x["product_id"] == a[0] for x in self.products):
                return None                               # ON CONFLICT DO NOTHING
            row = {"product_id": a[0], "product_name": a[1], "category": a[2], "spec": a[3],
                   "status": "on_sale", "off_shelf_until": None, "import_batch_id": a[6]}
            self.products.append(row)
            return {"product_id": a[0], "product_name": a[1], "category": a[2], "inserted": True}
        if "INSERT INTO prices" in sql:
            cols = sql.split("prices(")[1].split(")")[0].split(", ")
            row = dict(zip(cols, a, strict=True))
            row.setdefault("import_batch_id", None)
            row.update(price_id=len(self.prices) + 1, voided_at=None, created_at=_dt(TODAY))
            self.prices.append(row)
            return dict(row)
        if "UPDATE products SET status = $2" in sql:
            p = next((x for x in self.products if x["product_id"] == a[0]), None)
            if p is None:
                return None
            p["status"], p["off_shelf_until"] = a[1], a[2]
            return {"product_id": a[0], "product_name": p["product_name"], "status": a[1],
                    "off_shelf_until": a[2]}
        if "FROM price_import_batches WHERE batch_id = $1" in sql:
            b = next((x for x in self.batches if x["batch_id"] == a[0]), None)
            return dict(b) if b else None
        raise AssertionError(f"意外 fetchrow: {sql}")

    async def fetchval(self, sql, *a):
        self.calls.append((sql, a))
        if "SELECT COUNT(*) FROM products" in sql:
            return len(self.products)
        if "SELECT COUNT(*) FROM prices WHERE voided_at IS NULL" in sql:
            return sum(1 for p in self.prices if p["voided_at"] is None)
        if "SELECT COUNT(*) FROM prices WHERE product_id" in sql:
            return sum(1 for p in self.prices if p["product_id"] == a[0])
        if "INSERT INTO price_import_batches" in sql:
            bid = len(self.batches) + 1
            self.batches.append({"batch_id": bid, "enterprise_id": a[0], "filename": a[1], "rows": a[2],
                                 "prices_before": a[3], "created_by": a[4], "inserted_products": 0,
                                 "inserted_prices": 0, "created_at": _dt(TODAY), "undone_at": None})
            return bid
        if "SELECT name FROM enterprises" in sql:
            return "测试企业"
        raise AssertionError(f"意外 fetchval: {sql}")

    async def execute(self, sql, *a):
        self.calls.append((sql, a))
        if "UPDATE prices SET voided_at = NOW()" in sql and "import_batch_id = $1" in sql:
            n = 0
            for p in self.prices:
                if p["import_batch_id"] == a[0] and p["voided_at"] is None:
                    p["voided_at"], p["changed_by"] = _dt(TODAY), a[1]
                    n += 1
            return f"UPDATE {n}"
        if "UPDATE products SET status = 'discontinued'" in sql:
            n = 0
            for p in self.products:
                if p["import_batch_id"] == a[0] and p["status"] != "discontinued":
                    p["status"] = "discontinued"
                    n += 1
            return f"UPDATE {n}"
        if "UPDATE price_import_batches SET undone_at" in sql:
            next(b for b in self.batches if b["batch_id"] == a[0])["undone_at"] = _dt(TODAY)
            return "UPDATE 1"
        if "UPDATE price_import_batches SET inserted_products" in sql:
            b = next(b for b in self.batches if b["batch_id"] == a[0])
            b["inserted_products"], b["inserted_prices"] = a[1], a[2]
            return "UPDATE 1"
        if "UPDATE prices SET effective_to = $2" in sql:
            return "UPDATE 1"
        return "UPDATE 0"


class _FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def get(self, k):
        return self.store.get(k)

    async def set(self, k, v, ex=None):
        self.store[k] = v
        return True

    async def delete(self, k):
        return 1 if self.store.pop(k, None) is not None else 0


@pytest.fixture
def world(monkeypatch, tmp_path: Path) -> _World:
    w = _World()
    rd = _FakeRedis()

    @asynccontextmanager
    async def _fake(dsn=None):
        yield w

    async def _eid(e):
        return e

    async def _rd():
        return rd

    for mod in (db_client, pa, plg):
        monkeypatch.setattr(mod, "get_connection", _fake)
        monkeypatch.setattr(mod, "_resolve_eid", _eid)
    monkeypatch.setattr(db_client, "_PRICE_SCHEMA_DONE", True)
    monkeypatch.setattr(pa, "_IMPORT_SCHEMA_DONE", True)
    monkeypatch.setattr(price_api, "_redis", _rd)
    monkeypatch.setattr("poc_pharma.shared.rx_categories.refresh_extra", AsyncMock())
    monkeypatch.setattr(plg, "company_display_name", AsyncMock(return_value="测试企业"))
    monkeypatch.setattr(plg, "_writable_output_dir", lambda: tmp_path)
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    w.redis = rd  # type: ignore[attr-defined]
    return w


def _client(role: str = "boss", eid: int | None = 7, reauth: bool = True) -> TestClient:
    async def fake_user() -> dict:
        import time as _time
        # 高危操作再验身：老板直办的改价/导入提交要「最近 10 分钟内验过身」（没验过 428·锁在 test_v1102_totp_stepup）；本文件测
        # 的是价格逻辑本身——按「刚验过身」给会话 reauth_at
        return {"user_id": 1, "role": role, "account": "boss@x.com", "name": "老板", "enterprise_id": eid,
                **({"reauth_at": _time.time()} if reauth else {})}

    app = FastAPI()
    app.include_router(price_api.router)
    app.dependency_overrides[dashboard_api.current_user] = fake_user
    return TestClient(app)


def _csv_bytes(rows: list[list[Any]]) -> bytes:
    buf = io.StringIO()
    csv.writer(buf).writerows(rows)
    return buf.getvalue().encode("utf-8")


_HEAD = ["产品ID", "品名", "品类", "规格", "出厂价(元)", "批发价", "零售价", "会员价", "生效日", "结束日"]


def _upload(c: TestClient, rows: list[list[Any]], name: str = "价格.csv") -> Any:
    return c.post("/api/dashboard/prices/import/preview",
                  files={"file": (name, _csv_bytes([_HEAD, *rows]), "text/csv")})


def _no_rx_digits(blob: str) -> None:
    for d in RX_DIGITS:
        assert d not in blob, f"受管制品类价格 {d} 泄漏: {blob[:300]}"


# ═════════════ A1 导入 ═════════════
def test_A1_预览_自动认列_逐行判定_警告(world) -> None:
    r = _upload(_client(), [
        ["P1", "", "", "", "", "48", "", "", "", ""],                       # 改价：比今天有效价(活动 30)差 60%
        ["P9", "新品D", "常规", "20片", "20", "30", "40", "", "", ""],          # 新品
        ["P1", "", "", "", "", "abc", "", "", "", ""],                      # 错：非数
        ["P1", "", "", "", "", "30", "25", "", "", ""],                     # 错：零售<批发
        ["", "新品E", "新奇类", "", "1", "2", "3", "", "2026-12-01", ""],     # 自动编号+新品类
        ["", "普通品A", "", "", "", "33", "", "", "", ""],                   # 按名字命中已有产品
    ])
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["batch_token"] and d["expires_in_minutes"] == 30
    acts = [x["action"] for x in d["rows"]]
    assert acts == ["price", "new_product", "error", "error", "new_product", "price"]
    assert any("比当前价差 60%" in w for w in d["rows"][0]["warnings"])
    assert d["rows"][2]["error"] and "不是数字" in d["rows"][2]["error"]
    assert "零售价低于批发价" in d["rows"][3]["error"]
    assert d["rows"][4]["product_id"].startswith("IMP") and d["rows"][4]["effective_from"] == "2026-12-01"
    assert any("新品类" in w for w in d["rows"][4]["warnings"])
    assert d["rows"][5]["product_id"] == "P1"
    assert d["summary"] == {"new_products": 2, "price_rows": 2, "errors": 2, "sensitive": 0}
    assert set(d["rows"][0]) >= {"row", "product_id", "product_name", "category", "action", "factory",
                                 "wholesale", "retail", "vip", "effective_from", "effective_to",
                                 "warnings", "sensitive"}


def test_A1_预览_受管制行价格全null只留提示_manager无出厂价(world) -> None:
    r = _upload(_client(), [["P2", "", "", "", "1111", "3333", "5555", "2222", "", ""],
                           ["P1", "", "", "", "21", "33", "41", "", "", ""]])
    d = r.json()
    rx = d["rows"][0]
    assert rx["sensitive"] is True and rx["action"] == "price"
    assert all(rx[k] is None for k in ("factory", "wholesale", "retail", "vip"))
    assert any("受管制品类" in w and "不显示" in w for w in rx["warnings"])
    assert not any("差" in w for w in rx["warnings"])          # 连百分比都不给
    blob = json.dumps(d, ensure_ascii=False)
    for digits in ("1111", "3333", "5555", "2222", *RX_DIGITS):
        assert digits not in blob
    assert d["rows"][1]["factory"] == 21.0                      # 老板看得到出厂价
    m = _upload(_client("manager"), [["P1", "", "", "", "21", "33", "41", "", "", ""]]).json()
    assert m["rows"][0]["factory"] is None and m["rows"][0]["wholesale"] == 33.0


def test_A1_提交_走price_admin带批次号_错误行跳过_同token二次提交409(world) -> None:
    c = _client()
    tok = _upload(c, [["P1", "", "", "", "", "48", "", "", "", ""],
                      ["P9", "新品D", "常规", "20片", "20", "30", "40", "", "", ""],
                      ["P2", "", "", "", "1111", "3333", "5555", "2222", "", ""],
                      ["P1", "", "", "", "", "abc", "", "", "", ""]]).json()["batch_token"]
    r = c.post("/api/dashboard/prices/import/commit", json={"batch_token": tok})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["batch_id"] == 1 and d["inserted_products"] == 1 and d["inserted_prices"] == 3
    assert d["skipped"] == [{"row": 5, "reason": "批发价不是数字"}]
    assert d["prices_before"] == 4
    ins_prod = [c for c in world.calls if "INSERT INTO products" in c[0]]
    assert len(ins_prod) == 1 and ins_prod[0][1][6] == 1 and "ON CONFLICT (product_id) DO NOTHING" in ins_prod[0][0]
    ins_price = [c for c in world.calls if "INSERT INTO prices" in c[0]]
    assert len(ins_price) == 3 and all("import_batch_id" in c[0] and c[1][-1] == 1 for c in ins_price)
    # 受管制行照常入库（库里有价≠会报价），且 P1 只说了批发价其余抄当前价
    p1 = ins_price[0][1]
    assert p1[0] == "P1" and p1[2] == 48 and p1[1] == 20.0 and p1[3] == 40.0
    assert ins_price[2][1][0] == "P2" and ins_price[2][1][2] == 3333.0
    assert all(c[1][7] == "boss@x.com" for c in ins_price)     # changed_by 留痕
    assert world.batches[0]["inserted_prices"] == 3
    r2 = c.post("/api/dashboard/prices/import/commit", json={"batch_token": tok})
    assert r2.status_code == 409 and "提交过" in r2.json()["detail"]
    r3 = c.post("/api/dashboard/prices/import/commit", json={"batch_token": "nope"})
    assert r3.status_code == 404


def test_A1_撤销_只打标记不DELETE_二次撤销409(world) -> None:
    c = _client()
    tok = _upload(c, [["P9", "新品D", "常规", "", "20", "30", "40", "", "", ""],
                      ["P1", "", "", "", "", "48", "", "", "", ""]]).json()["batch_token"]
    bid = c.post("/api/dashboard/prices/import/commit", json={"batch_token": tok}).json()["batch_id"]
    world.calls.clear()
    r = c.post("/api/dashboard/prices/import/undo", json={"batch_id": bid})
    assert r.status_code == 200, r.text
    assert r.json() == {"batch_id": bid, "voided_prices": 2, "retired_products": 1}
    sqls = " ".join(s for s, _ in world.calls)
    assert "DELETE" not in sqls.upper()
    assert "voided_at = NOW()" in sqls and "status = 'discontinued'" in sqls
    assert next(p for p in world.products if p["product_id"] == "P9")["status"] == "discontinued"
    assert all(p["voided_at"] is not None for p in world.prices if p["import_batch_id"] == bid)
    assert world.prices[0]["voided_at"] is None                 # 原有行一根毛没动
    assert c.post("/api/dashboard/prices/import/undo", json={"batch_id": bid}).status_code == 409
    assert c.post("/api/dashboard/prices/import/undo", json={"batch_id": 99}).status_code == 404
    b = c.get("/api/dashboard/prices/import/batches").json()["items"]
    assert b[0]["batch_id"] == bid and b[0]["undone_at"] and b[0]["inserted_prices"] == 2


def test_A1_xlsx预览_日期格子与中英文列名(world) -> None:
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["product_id", "Product Name", "Category", "Wholesale Price", "Retail", "Start Date", "End"])
    ws.append(["P1", "", "", 28, None, datetime(2026, 10, 15), datetime(2026, 10, 31)])
    buf = io.BytesIO()
    wb.save(buf)
    r = _client().post("/api/dashboard/prices/import/preview",
                       files={"file": ("p.xlsx", buf.getvalue(),
                                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")})
    assert r.status_code == 200, r.text
    row = r.json()["rows"][0]
    assert row["action"] == "price" and row["wholesale"] == 28.0
    assert row["effective_from"] == "2026-10-15" and row["effective_to"] == "2026-10-31"


def test_A1_认不出列或格式_400_预览过期404(world) -> None:
    c = _client()
    r = c.post("/api/dashboard/prices/import/preview",
               files={"file": ("x.csv", _csv_bytes([["a", "b"], ["1", "2"]]), "text/csv")})
    assert r.status_code == 400 and "产品" in r.json()["detail"]
    r = c.post("/api/dashboard/prices/import/preview",
               files={"file": ("x.csv", _csv_bytes([["产品ID", "品名"], ["P1", "x"]]), "text/csv")})
    assert r.status_code == 400 and "价格列" in r.json()["detail"]
    r = c.post("/api/dashboard/prices/import/preview", files={"file": ("x.docx", b"zz", "application/x")})
    assert r.status_code == 400 and "xlsx" in r.json()["detail"]
    assert c.post("/api/dashboard/prices/import/commit", json={"batch_token": "gone"}).status_code == 404
    assert _client("sales").post("/api/dashboard/prices/import/commit", json={"batch_token": "x"}).status_code == 403


# ═════════════ A2 列表 / 历史 / 状态 ═════════════
def test_A2_列表_合并当前价_rx恒null_manager无出厂价(world) -> None:
    d = _client().get("/api/dashboard/prices?limit=50").json()
    assert d["total"] == 3 and [x["product_id"] for x in d["items"]] == ["P1", "P2", "P3"]
    p1, p2, p3 = d["items"]
    assert p1["current"] == {"factory": 20.0, "wholesale": 30.0, "retail": 40.0, "vip": 28.0,
                             "source": "promo", "promo_until": (TODAY + timedelta(days=5)).isoformat(),
                             "effective_from": (TODAY - timedelta(days=30)).isoformat()}
    assert p2["rx"] is True and p2["current"] is None and p2["price_rows"] == 1
    assert p3["status"] == "off_shelf" and p3["on_sale"] is False and p3["off_shelf_until"]
    _no_rx_digits(json.dumps(d, ensure_ascii=False))
    m = _client("manager").get("/api/dashboard/prices").json()
    assert m["items"][0]["current"]["factory"] is None and m["items"][0]["current"]["wholesale"] == 30.0
    q = _client().get("/api/dashboard/prices?q=普通&status=on_sale").json()
    assert [x["product_id"] for x in q["items"]] == ["P1"]


def test_A2_历史_live标记_协议带客户名_rx只给计数(world) -> None:
    d = _client().get("/api/dashboard/prices/P1/history").json()
    assert d["rx"] is False and d["count"] == 2 and d["product"]["product_name"] == "普通品A"
    assert [x["price_id"] for x in d["items"]] == [2, 1]
    assert all(x["live"] for x in d["items"]) and d["items"][0]["note"] == "国庆促销"
    assert d["items"][1]["factory"] == 20.0 and d["items"][0]["factory"] is None   # 活动行留空
    assert d["agreements"] == [{"customer_id": "C1", "customer_name": "张三药店", "agreed_price": 29.0,
                                "valid_from": (TODAY - timedelta(days=10)).isoformat(),
                                "valid_until": None, "voided_at": None, "changed_by": "老板"}]
    rx = _client().get("/api/dashboard/prices/P2/history").json()
    assert rx == {"rx": True, "count": 1, "items": [], "agreements": [],
                  "product": {"product_id": "P2", "product_name": "管制品B", "category": RX,
                              "status": "on_sale"}}
    _no_rx_digits(json.dumps(rx, ensure_ascii=False))
    m = _client("manager").get("/api/dashboard/prices/P1/history").json()
    assert all(x["factory"] is None for x in m["items"]) and m["items"][1]["wholesale"] == 32.0
    assert _client().get("/api/dashboard/prices/NOPE/history").status_code == 404


def test_A2_状态与取消活动_走price_admin_changed_by留痕(world) -> None:
    c = _client()
    r = c.post("/api/dashboard/prices/status",
               json={"product_id": "P1", "status": "off_shelf", "until": "2026/11/01"})
    assert r.status_code == 200, r.text
    assert r.json()["row"] == {"product_id": "P1", "product_name": "普通品A", "status": "off_shelf",
                               "off_shelf_until": "2026-11-01"}
    assert any("UPDATE products SET status = $2" in s for s, _ in world.calls)
    assert c.post("/api/dashboard/prices/status", json={"product_id": "P1", "status": "sold_out"}).status_code == 400
    assert c.post("/api/dashboard/prices/status", json={"product_id": "P1", "status": "on_sale", "until": "x"}).status_code == 400
    r = c.post("/api/dashboard/prices/cancel-promo", json={"product_id": "P1"})
    assert r.status_code == 200 and r.json()["ended"] == 1
    ep = [c for c in world.calls if "UPDATE prices SET effective_to = $2" in c[0]][0]
    assert ep[1][2] == "boss@x.com"                             # changed_by=user["account"]
    assert _client("sales").post("/api/dashboard/prices/cancel-promo", json={"product_id": "P1"}).status_code == 403


def test_A2_多租户_SQL带企业过滤_无归属fail_closed(world, monkeypatch) -> None:
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    _client(eid=7).get("/api/dashboard/prices")
    sqls = [s for s, _ in world.calls if "FROM products WHERE" in s]
    assert sqls and all("enterprise_id = $" in s for s in sqls)
    pr = [c for c in world.calls if "FROM prices WHERE product_id = ANY" in c[0]][0]
    assert "enterprise_id = $2" in pr[0] and pr[1][1] == 7
    world.calls.clear()
    _client(eid=None).get("/api/dashboard/prices/P1/history")
    assert any("AND FALSE" in s for s, _ in world.calls)


# ═════════════ A3 变更记录 CSV ═════════════
def _rows(resp) -> list[list[str]]:
    text = resp.content.decode("utf-8")
    assert text.startswith("﻿")
    return list(csv.reader(io.StringIO(text.lstrip("﻿"))))


def test_A3_CSV_表头_受管制行价格列空备注标注_协议价行(world) -> None:
    c = _client()
    frm, to = (TODAY - timedelta(days=40)).isoformat(), TODAY.isoformat()
    r = c.get(f"/api/dashboard/prices/changes.csv?from={frm}&to={to}")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "price_changes.csv" in r.headers["content-disposition"]
    rows = _rows(r)
    assert rows[0] == ["日期", "产品ID", "品名", "类型", "出厂", "批发", "零售", "会员", "生效", "结束", "操作人", "备注"]
    by_pid = {}
    for row in rows[1:]:
        by_pid.setdefault(row[1], []).append(row)
    p1_normal = next(x for x in by_pid["P1"] if x[3] == "正常价")
    assert p1_normal[4:8] == ["20.00", "32.00", "40.00", "28.00"]
    assert next(x for x in by_pid["P1"] if x[3] == "活动价")[11] == "国庆促销"
    rx_rows = [x for x in by_pid["P2"]]
    assert rx_rows and all(x[4:8] == ["", "", "", ""] and x[11] == "受管制·不显示" for x in rx_rows)
    ag = next(x for x in by_pid["P1"] if x[3] == "协议价")
    assert ag[4:8] == ["", "", "", ""] and "张三药店" in ag[11] and "¥29.00" in ag[11]
    _no_rx_digits(r.content.decode("utf-8"))


def test_A3_CSV_manager无出厂列_默认近30天(world) -> None:
    r = _client("manager").get("/api/dashboard/prices/changes.csv")
    rows = _rows(r)
    assert rows[0] == ["日期", "产品ID", "品名", "类型", "批发", "零售", "会员", "生效", "结束", "操作人", "备注"]
    p1 = next(x for x in rows[1:] if x[1] == "P1" and x[3] == "正常价")
    assert p1[4:7] == ["32.00", "40.00", "28.00"] and "20.00" not in p1
    rx = [x for x in rows[1:] if x[1] == "P2"]
    assert rx and all(x[4:7] == ["", "", ""] and x[10] == "受管制·不显示" for x in rx)
    _no_rx_digits(r.content.decode("utf-8"))


def test_A3_CSV_参数错误400_权限403(world) -> None:
    c = _client()
    assert c.get("/api/dashboard/prices/changes.csv?from=abc").status_code == 400
    assert c.get("/api/dashboard/prices/changes.csv?from=2026-10-10&to=2026-10-01").status_code == 400
    assert _client("sales").get("/api/dashboard/prices/changes.csv").status_code == 403


# ═════════════ A4 价目表 ═════════════
def test_A4_collect_items_受管制不列_出厂不列_下架不列_活动注_协议压() -> None:
    w = _World()
    prices = {}
    for p in w.prices:
        prices.setdefault(p["product_id"], []).append(p)
    got = plg.collect_items(w.products, prices, {}, "wholesale", TODAY, frozenset({RX}))
    assert got["excluded_rx"] == 1 and got["off_shelf_excluded"] == 1 and len(got["items"]) == 1
    it = got["items"][0]
    assert it["product_name"] == "普通品A" and it["price"] == 30.0 and it["note"].startswith("活动至 ")
    assert "factory" not in json.dumps(it) and "管制品B" not in json.dumps(got, ensure_ascii=False)
    # 协议价压过档位价并注明；会员档没会员价时回落批发
    ag = {"P1": {"agreed_price": Decimal("29"), "valid_from": TODAY, "valid_until": TODAY + timedelta(days=3)}}
    it2 = plg.collect_items(w.products, prices, ag, "retail", TODAY, frozenset({RX}))["items"][0]
    assert it2["price"] == 29.0 and it2["note"].startswith("协议价·至 ")
    assert plg.collect_items(w.products, prices, {}, "vip", TODAY, frozenset({RX}))["items"][0]["price"] == 28.0
    _no_rx_digits(json.dumps(got, ensure_ascii=False))


def test_A4_价目表端点_真出PDF_返回计数_PDF数据不含受管制与出厂(world, monkeypatch) -> None:
    seen: list[dict] = []
    real = plg.generate_price_list_pdf

    def spy(data, path):
        seen.append(data)
        return real(data, path)
    monkeypatch.setattr(plg, "generate_price_list_pdf", spy)
    r = _client().post("/api/dashboard/prices/pricelist", json={"tier": "wholesale"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["items_count"] == 1 and d["excluded_rx"] == 1 and d["off_shelf_excluded"] == 1
    assert Path(d["pdf_path"]).exists() and Path(d["pdf_path"]).stat().st_size > 500
    assert d["pdf_b64"] and d["pdf_name"].startswith("价目表_批发价_全部客户_")
    blob = json.dumps(seen[0], ensure_ascii=False)
    assert "factory" not in blob and "管制品B" not in blob and seen[0]["tier_label"] == "批发价"
    _no_rx_digits(blob)
    # 给某客户：协议价压过档位价
    r2 = _client().post("/api/dashboard/prices/pricelist", json={"tier": "wholesale", "customer_id": "C1"})
    assert r2.json()["customer_name"] == "张三药店"
    assert seen[1]["items"][0]["price"] == 29.0 and seen[1]["items"][0]["note"] == "协议价"
    assert "管制品B" not in json.dumps(seen[1], ensure_ascii=False)


def test_A4_出厂档拒绝_无效档位_查无客户_权限(world) -> None:
    c = _client()
    r = c.post("/api/dashboard/prices/pricelist", json={"tier": "factory"})
    assert r.status_code == 400 and "出厂价" in r.json()["detail"]
    assert c.post("/api/dashboard/prices/pricelist", json={"tier": "xx"}).status_code == 400
    assert c.post("/api/dashboard/prices/pricelist", json={"tier": "retail", "customer_id": "C404"}).status_code == 400
    assert _client("sales").post("/api/dashboard/prices/pricelist", json={"tier": "retail"}).status_code == 403


def test_A4_Aria工具四处登记_描述四件套_schema() -> None:
    from poc_pharma.agents.sales.tool_runner import SALES_TOOLS, TOOL_DISPATCH
    from poc_pharma.shared import rbac, tool_risk
    t = next(x for x in SALES_TOOLS if x["name"] == "generate_price_list")
    d = t["description"]
    for must in ("仅当", "不要用于", "generate_quotation", "lookup_price", "受管制", "本描述不构成执行许可",
                 "出厂价"):
        assert must in d, f"描述缺 {must}"
    assert t["input_schema"]["required"] == ["tier"]
    assert t["input_schema"]["properties"]["tier"]["enum"] == ["wholesale", "retail", "vip"]
    assert set(t["input_schema"]["properties"]) == {"tier", "customer_id"}
    assert TOOL_DISPATCH["generate_price_list"] is plg.generate_price_list
    assert "generate_price_list" in rbac._SALES and "generate_price_list" not in rbac.ROLE_TOOLS["manager"]
    assert tool_risk.tier_of("generate_price_list") == "op"
    assert dashboard_api._TOOL_LABELS["generate_price_list"] == "生成价目表"


async def test_A4_Aria工具直调_受管制只回条数(world) -> None:
    r = await plg.generate_price_list("retail")
    assert r["items_count"] == 1 and r["excluded_rx"] == 1 and "受管制" in r["compliance_note"]
    assert r["pdf_path"].endswith(".pdf")
    _no_rx_digits(json.dumps(r, ensure_ascii=False))
    assert (await plg.generate_price_list("factory"))["error"]


# ═════════════ 结构锁 ═════════════
def test_结构锁_价格端点不进dashboard_api_main挂载_写库只经price_admin() -> None:
    root = Path(__file__).resolve().parents[2]
    dash = (root / "dashboard_api.py").read_text(encoding="utf-8")
    assert "FROM prices" not in dash and "/api/dashboard/prices" not in dash
    main = (root / "main.py").read_text(encoding="utf-8")
    assert "from poc_pharma.price_api import router as price_router" in main
    assert "app.router.routes.extend(price_router.routes)" in main
    src = (root / "price_api.py").read_text(encoding="utf-8")
    for banned in ("INSERT INTO", "UPDATE prices", "UPDATE products", "DELETE"):
        assert banned not in src, f"price_api 自己写库了: {banned}"
    adm = (root / "db" / "price_admin.py").read_text(encoding="utf-8")
    assert "DELETE" not in adm.upper().replace("不删", "")
    assert "voided_at = NOW()" in adm and "status = 'discontinued'" in adm
    dbc = (root / "db" / "db_client.py").read_text(encoding="utf-8")
    assert "ALTER TABLE prices ADD COLUMN IF NOT EXISTS import_batch_id INT" in dbc
    assert "ALTER TABLE products ADD COLUMN IF NOT EXISTS import_batch_id INT" in dbc
    schema = (root / "db" / "schema.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS price_import_batches" in schema
