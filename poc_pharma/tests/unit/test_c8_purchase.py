# ruff: noqa: N802
"""C8-4 采购比价：同一商品不同供应商的单价与交期（导入的采购记录 + 确认过的发票 / 送货单）·给建议不下单 ·
受管制品的进价同样按价格红线隐藏（宽名单读不到 = 一律隐藏）· 不同币种不混比。"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from poc_pharma.shared import insights_core as core
from poc_pharma.shared import insights_data as idata
from poc_pharma.tests.unit._stable import stable

TODAY = date(2026, 11, 16)


def _po(days_ago: int, supplier: str, item: str, price: str | None, qty: int = 10, lead: int | None = None,
        code: str = "", currency: str = "") -> dict[str, Any]:
    return {"date": TODAY - timedelta(days=days_ago), "supplier": supplier, "item": item, "code": code, "qty": Decimal(qty),
            "unit_price": None if price is None else Decimal(price), "lead_days": lead, "currency": currency, "source": "erp"}


def test_比价_便宜那家与常用那家_算出近90天能省多少_交期更长照实写() -> None:
    pos = [_po(10, "常用供应", "维C片", "3.50", qty=100, lead=5), _po(40, "常用供应", "维C片", "3.40", qty=100, lead=5),
           _po(20, "便宜供应", "维C片", "3.00", qty=10, lead=12), _po(300, "老供应", "维C片", "1.00")]   # 300 天前的不算
    res = core.purchase_compare(pos, TODAY)
    assert len(res["items"]) == 1
    it = res["items"][0]
    assert [s["supplier"] for s in it["suppliers"]] == ["便宜供应", "常用供应"]
    main = next(s for s in it["suppliers"] if s["supplier"] == "常用供应")
    assert main["last_price"] == "3.50" and main["min_price"] == "3.40" and main["avg_price"] == "3.45" and main["qty_90d"] == "200"
    assert it["saving"] == "100.00" and "约省 100.00" in it["advice"] and "交期平均多 7 天" in it["advice"]


def test_只有一家_不同币种_不比() -> None:
    assert core.purchase_compare([_po(5, "甲", "A", "1"), _po(6, "甲", "A", "2")], TODAY)["items"] == []
    res = core.purchase_compare([_po(5, "甲", "A", "1", currency="CNY"), _po(6, "乙", "A", "2", currency="MYR")], TODAY)
    assert res["items"] == []


def test_常用那家已经最便宜() -> None:
    res = core.purchase_compare([_po(5, "甲", "A", "1", qty=50), _po(6, "乙", "A", "2", qty=5)], TODAY)
    assert res["items"][0]["advice"] == "常用的「甲」已经是最便宜的一家" and res["items"][0]["saving"] is None


def test_受管制品_进价与省多少都不显示_只列供应商与交期() -> None:
    pos = [_po(5, "甲", "管制品X", "88.00", qty=50, lead=3), _po(6, "乙", "管制品X", "60.00", qty=5, lead=4)]
    it = core.purchase_compare(pos, TODAY, restricted=lambda s: "管制品" in s)["items"][0]
    assert it["hidden"] and it["saving"] is None
    assert all(s[k] is None for s in it["suppliers"] for k in ("last_price", "min_price", "avg_price"))
    assert "88" not in stable(it) and "60.00" not in str(it) and "依规不显示" in it["advice"]
    assert {s["avg_lead_days"] for s in it["suppliers"]} == {3.0, 4.0}


def test_名单读不到_一律当受管制() -> None:
    fn = idata.restricted_fn(None)
    assert fn("维C片") is True
    it = core.purchase_compare([_po(5, "甲", "维C片", "3"), _po(6, "乙", "维C片", "2")], TODAY, restricted=fn)["items"][0]
    assert it["hidden"]


def test_同一家公司判定() -> None:
    assert idata.same_party("上海某某贸易有限公司", "某某贸易")
    assert not idata.same_party("甲", "乙") and not idata.same_party("", "某某")


@pytest.fixture
def docs(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    async def _confirmed(eid: Any, types: tuple[str, ...], limit: int = 500) -> list[dict[str, Any]]:
        return out

    async def _name(eid: Any) -> str:
        return "某某贸易有限公司"
    monkeypatch.setattr(idata, "confirmed_docs", _confirmed)
    monkeypatch.setattr(idata, "enterprise_name", _name)
    return out


def _doc(i: int, doc_type: str, fields: dict[str, str], items: list[dict[str, str]]) -> dict[str, Any]:
    return {"id": i, "doc_type": doc_type, "source": "x.jpg", "decided_at": None,
            "result": {"fields": [{"key": k, "value": v} for k, v in fields.items()],
                       "items": [{"cells": [{"key": k, "value": v} for k, v in it.items()]} for it in items]}}


async def test_确认过的单据_我方是买方收货方才算采购_受管制占位不当单价(docs: list[dict[str, Any]]) -> None:
    docs.append(_doc(1, "invoice", {"buyer_name": "某某贸易有限公司", "seller_name": "甲供应", "issue_date": "2026-11-01"},
                     [{"name": "维C片", "qty": "10", "price": "3.20"}, {"name": "管制品X", "qty": "1", "price": "【依规不显示】"}]))
    docs.append(_doc(2, "invoice", {"buyer_name": "某客户", "seller_name": "某某贸易", "issue_date": "2026-11-02"},
                     [{"name": "维C片", "qty": "5", "price": "9.90"}]))                 # 我方是卖方：不是采购
    docs.append(_doc(3, "delivery_note", {"receiver": "某某贸易", "sender": "乙供应", "date": "2026/11/03"},
                     [{"name": "维C片", "qty": "20", "price": "2.90"}]))
    rows = await idata.doc_purchases(7)
    assert [(r["supplier"], r["item"], r["unit_price"]) for r in rows] == [
        ("甲供应", "维C片", Decimal("3.20")), ("甲供应", "管制品X", None), ("乙供应", "维C片", Decimal("2.90"))]
    assert rows[0]["date"] == date(2026, 11, 1) and rows[2]["date"] == date(2026, 11, 3) and rows[2]["source"] == "doc:3"
    res = core.purchase_compare(rows, TODAY)
    assert res["items"][0]["item"] == "维C片" and len(res["items"][0]["suppliers"]) == 2


async def test_没有企业名_不从单据推采购(docs: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    async def _none(eid: Any) -> str:
        return ""
    monkeypatch.setattr(idata, "enterprise_name", _none)
    docs.append(_doc(1, "invoice", {"buyer_name": "X", "seller_name": "Y", "issue_date": "2026-11-01"}, [{"name": "A", "price": "1"}]))
    assert await idata.doc_purchases(7) == []
