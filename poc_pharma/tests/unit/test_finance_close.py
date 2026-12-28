"""财务月结/总账对账行为锁（全清令）。

铁律：①价格红线正交——产出 JSON 永不含单价类字段（单据级总额口径）；②对账台账读不到必须
如实降级（checked=False+人话原因），绝不装成功；③幽灵判定按全量内账（窗口外老单不冤枉）；
④月份格式校验诚实报错；⑤财务类课题注入财务章法、市场类不受影响。
"""
from __future__ import annotations

import json
from typing import Any

from poc_pharma.agents.cockpit.capabilities import finance_close as fin


class _Conn:
    def __init__(self, fetchrow_seq: list | None = None, fetch_seq: list | None = None):
        self._fr = list(fetchrow_seq or [])
        self._f = list(fetch_seq or [])

    async def fetchrow(self, q: str, *a: Any):
        return self._fr.pop(0)

    async def fetch(self, q: str, *a: Any):
        return self._f.pop(0)


class _CM:
    def __init__(self, c: Any):
        self.c = c

    async def __aenter__(self):
        return self.c

    async def __aexit__(self, *a: Any):
        return False


def _wire(monkeypatch, conn: _Conn) -> None:
    monkeypatch.setattr(fin, "get_connection", lambda: _CM(conn))
    from poc_pharma.shared import operator_context, tenant

    async def _eid(operator=None):
        return None

    monkeypatch.setattr(tenant, "current_eid", _eid)
    monkeypatch.setattr(tenant, "tenant_and", lambda eid, p, alias="": "")
    monkeypatch.setattr(operator_context, "get_operator", lambda: "")


async def test_月结_算式与异常清单(monkeypatch):
    ov = {"cnt": 10, "revenue": 100000.0, "collected": 80000.0, "outstanding": 15000.0}
    bad = [{"order_id": "O9", "amt": -50.0}]
    overdue = [{"order_id": "O3", "amt": 5000.0, "st": "shipped", "d": "2026-07-01"}]
    odd = [{"order_id": "O7", "st": "weird"}]
    _wire(monkeypatch, _Conn(fetchrow_seq=[ov], fetch_seq=[bad, overdue, odd]))
    r = await fin.monthly_close("2026-07")
    assert r["ok"] and r["month"] == "2026-07" and r["orders"] == 10
    assert r["collection_rate"] == 0.8
    assert r["anomalies"]["bad_amount"][0]["order_id"] == "O9"
    assert r["anomalies"]["overdue_receivable"][0]["status"] == "shipped"
    assert r["anomalies"]["unknown_status"][0]["status"] == "weird"
    assert "异常" in r["note"], "有异常不许说可以关账"


async def test_月结_干净月份建议关账_价格红线零单价字段(monkeypatch):
    ov = {"cnt": 3, "revenue": 900.0, "collected": 900.0, "outstanding": 0.0}
    _wire(monkeypatch, _Conn(fetchrow_seq=[ov], fetch_seq=[[], [], []]))
    r = await fin.monthly_close("2026-06")
    assert "可以关账" in r["note"]
    blob = json.dumps(r, ensure_ascii=False)
    for banned in ("单价", "unit_price", "applicable_price", "factory_price"):
        assert banned not in blob, f"月结单泄漏单价类字段: {banned}"


async def test_月结_月份格式校验():
    r = await fin.monthly_close("2026/07")
    assert r["ok"] is False and "YYYY-MM" in r["error"]


async def test_对账_台账读不到_如实降级只查内账(monkeypatch):
    rows = [{"order_id": "A1", "amt": 100.0}, {"order_id": "A1", "amt": 100.0},
            {"order_id": "A2", "amt": -3.0}]
    _wire(monkeypatch, _Conn(fetch_seq=[rows, [{"order_id": "A1"}, {"order_id": "A2"}]]))

    async def _no_ledger():
        return [], "未接飞书或台账未建"

    monkeypatch.setattr(fin, "_ledger_order_rows", _no_ledger)
    r = await fin.ledger_reconcile(30)
    assert r["internal"]["duplicate_ids"] == ["A1"], "重复单号必须抓出"
    assert r["internal"]["non_positive"][0]["order_id"] == "A2"
    assert r["ledger"]["checked"] is False and "未接飞书" in r["ledger"]["reason"], "读不到=如实说，绝不装成功"


async def test_对账_漏记幽灵金额不一致_幽灵按全量判定(monkeypatch):
    rows = [{"order_id": "B1", "amt": 100.0}, {"order_id": "B2", "amt": 200.0}]
    rows_all = [{"order_id": "B1"}, {"order_id": "B2"}, {"order_id": "OLD9"}]
    _wire(monkeypatch, _Conn(fetch_seq=[rows, rows_all]))

    async def _ledger():
        # B1 金额不一致；B2 台账没有=漏记；OLD9 是窗口外老单(台账有·全量内账也有→不算幽灵)；
        # GH1 内账从来没有→真幽灵
        return ([{"order_id": "B1", "amount": 99.0}, {"order_id": "OLD9", "amount": 1.0},
                 {"order_id": "GH1", "amount": 5.0}], "")

    monkeypatch.setattr(fin, "_ledger_order_rows", _ledger)
    r = await fin.ledger_reconcile(30)
    led = r["ledger"]
    assert led["checked"] is True
    assert led["missing_in_ledger"] == ["B2"]
    assert led["ghost_in_ledger"] == ["GH1"], "窗口外老单不许冤成幽灵"
    assert led["amount_mismatch"] == [{"order_id": "B1", "db": 100.0, "ledger": 99.0}]
