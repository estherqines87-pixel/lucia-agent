# ruff: noqa: N802
"""价格红线（redline 记录项）：凭证草稿的「隐藏」标记是起草那一刻定的——名单后来才变的不重判。

修后：列表 / 详情 / 改 / 导出之前都按**此刻**的受管制品名单再判一遍（名单读不到 = 全部按隐藏）；只会更严，不改库里的草稿。
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from poc_pharma.shared import biz_store
from poc_pharma.shared import voucher_draft as vd
from poc_pharma.shared import voucher_export as vx
from poc_pharma.tests.unit._stable import stable

ME = "某某贸易有限公司"


def _doc(i: int, fields: dict[str, str], items: list[dict[str, str]]) -> dict[str, Any]:
    return {"id": i, "doc_type": "invoice", "source": "inv.jpg", "decided_at": None,
            "result": {"fields": [{"key": k, "value": v} for k, v in fields.items()],
                       "items": [{"cells": [{"key": k, "value": v} for k, v in it.items()]} for it in items]}}


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Any:
    biz_store.use_memory()
    from poc_pharma.shared import insights_data as idata
    st: dict[str, Any] = {"docs": [], "payments": [], "orders": [], "names": {"管制品X"}}

    async def _docs(eid: Any, types: Any, limit: int = 500) -> list[Any]:
        return st["docs"]

    async def _name(eid: Any) -> str:
        return ME

    async def _names() -> set[str] | None:
        return None if st["names"] is None else set(st["names"])

    async def _load(eid: Any, today: Any = None) -> dict[str, Any]:
        return {"orders": st["orders"], "payments": st["payments"]}

    async def _prods(eid: Any) -> set[str]:
        return {"某注射液"}
    monkeypatch.setattr(idata, "confirmed_docs", _docs)
    monkeypatch.setattr(idata, "enterprise_name", _name)
    monkeypatch.setattr(idata, "restricted_names", _names)
    monkeypatch.setattr(idata, "load", _load)
    monkeypatch.setattr(vd, "_product_names", _prods)
    yield st
    biz_store.use_postgres()


async def _seed(env: Any) -> dict[str, dict[str, Any]]:
    env["docs"] += [
        _doc(1, {"buyer_name": ME, "seller_name": "甲供应", "issue_date": "2026-11-05", "amount": "7100", "tax": "923",
                 "total": "8023"}, [{"name": "某注射液"}]),                      # 起草时「某注射液」不在名单
        _doc(2, {"buyer_name": "华东客户", "seller_name": ME, "issue_date": "2026-11-06", "total": "5566"}, [])]
    env["orders"] = [{"ref": "ecom:shopify:1001", "no": "1001", "customer": "网店买家", "item_text": "某注射液 ×1"}]
    env["payments"] = [{"order_ref": "ecom:shopify:1001", "paid_date": date(2026, 11, 10), "amount": Decimal("6128")}]
    r = await vd.draft_from_sources(7, {"name": "王总", "user_id": 1}, since=date(2026, 11, 1), until=date(2026, 11, 16))
    assert r["created"] == 3 and r["hidden"] == 0
    return {v["ref"]: v for v in await vd.list_vouchers(7)}


async def test_凭证草稿_名单在起草之后才变_列表详情改导出都按此刻名单(env: Any) -> None:
    vs = await _seed(env)
    assert "8023" in stable(vs["doc:1"]) and "6128" in stable(vs["recon:ecom:shopify:1001"]), "不在名单时照常"
    assert "rx_ctx" not in vs["recon:ecom:shopify:1001"], "给重判留的商品文字不出界面"
    env["names"] = {"管制品X", "某注射液"}                                     # 老板之后才把它列进红线
    now = {v["ref"]: v for v in await vd.list_vouchers(7)}
    for ref, bad in (("doc:1", ("8023", "7100", "923")), ("recon:ecom:shopify:1001", ("6128",))):
        v = now[ref]
        assert v["hidden"] is True and all(ln["amount"] is None for ln in v["lines"]) and vd.NOTE_RX in v["notes"], ref
        for b in bad:
            assert b not in stable(v), (ref, b)
    assert now["doc:2"]["hidden"] is False and "5566" in stable(now["doc:2"]), "不沾的那张照常"
    one = vd.view(await vd.get(7, now["doc:1"]["id"]))
    assert one["hidden"] and "8023" not in stable(one)
    with pytest.raises(ValueError):                                            # 受管制那张不许填金额
        await vd.edit(7, {}, now["doc:1"]["id"], [{"side": "debit", "key": "inventory", "amount": "8023"},
                                                  {"side": "credit", "key": "ap", "amount": "8023"}])
    res = await vx.export(7, [v["id"] for v in now.values()], "kingdee")
    assert res["ids"] == [now["doc:2"]["id"]], "名单变了之后：那两张不进导出"
    assert len(res["skipped"]) == 2
    raw = await biz_store.store().get(vd.KIND, 7, now["doc:1"]["id"])
    assert raw["data"]["hidden"] is False and raw["status"] == "draft", "只在读出口从严·不改库里的草稿"


async def test_凭证草稿_名单读不到_全部按隐藏(env: Any) -> None:
    await _seed(env)
    env["names"] = None
    vs = await vd.list_vouchers(7)
    assert vs and all(v["hidden"] and all(ln["amount"] is None for ln in v["lines"]) for v in vs)
    blob = stable(vs)
    for bad in ("8023", "5566", "6128"):
        assert bad not in blob, bad
    assert (await vx.export(7, [v["id"] for v in vs], "kingdee"))["ids"] == []


def test_凭证草稿_重判_没命中原样返回同一个对象() -> None:
    doc = {"id": 1, "status": "draft", "data": {"hidden": False, "party": "华东客户", "summary": "销售", "lines": [
        {"side": "debit", "key": "ar", "aux": "华东客户", "amount": "10.00"}], "notes": []}}
    assert vd.rejudge(doc, {"管制品X"}) is doc
    hid = {"id": 2, "status": "draft", "data": {"hidden": True, "lines": []}}
    assert vd.rejudge(hid, None) is hid
