# ruff: noqa: N802
"""C1-2 业务全景·内部来源接入：Lucia 订单 / 客户 / 现行价、电商订单、已配对流水、人确认过的单据、ERP 导入行。

锁：每类来源记成对的实体 / 字段 / 凭证种类；出厂价永不进；受管制品的价存成已抹；买家手机号只算指纹；
记录没变不重复写（摘要）；对账流水能对到电商订单（scope）；快递单运单号与电商订单连上；ERP 导入行撤销只打作废标记；
后台循环只在单租户跑、关着不跑；main 接了线。
"""
from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_sources as src
from poc_pharma.shared import bizview_store as bs

PKG = Path(__file__).resolve().parents[2]
EID = 3


@pytest.fixture
def mem(monkeypatch: pytest.MonkeyPatch) -> bs.MemStore:
    from cryptography.fernet import Fernet

    from poc_pharma.shared import field_crypto
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    monkeypatch.delenv("FF_BIZVIEW", raising=False)
    store = bv.use_memory()

    async def _names() -> set[str] | None:
        return {"管制品A", "管制品类"}
    monkeypatch.setattr(bv, "_rx_names", _names)
    yield store
    bv.use_postgres()
    field_crypto._reset_for_test()


def _root(store: bs.MemStore, eid_: int) -> int:
    while store.state.entities[eid_].get("merged_into"):
        eid_ = store.state.entities[eid_]["merged_into"]
    return eid_


def test_各来源记录映射成断言() -> None:
    s, ref, a = src.lucia_order({"order_id": "O1", "customer_id": "C1", "customer_name": "华康", "total_amount": 100,
                                 "status": "shipped", "sales_person": "小李", "ts": 1.7e9})
    assert s == "lucia" and ref == "lucia:order:O1"
    assert {x["field"] for x in a} == {"total_amount", "status", "order_date", "owner"}
    assert a[0]["hints"]["customer"] == {"lucia_id": "C1", "name": "华康"}
    _s, _r, p = src.lucia_price({"product_id": "P1", "product_name": "某品", "retail_price": 9, "wholesale_price": 7,
                                 "factory_price": 3, "category": "日化"})
    assert {x["field"] for x in p} == {"category", "retail_price", "wholesale_price"}   # 出厂价不进
    assert src.ecom_order({"platform": "Bad Plat!", "order_no": "1"}) is None
    e = src.ecom_order({"platform": "shopee", "order_no": "9", "status": "shipped", "amount": 30, "currency": "myr",
                        "items": '[{"name":"普通品","qty":2,"price":15}]', "tracking_no": "SPX1", "paid": 1.7e9}, "0123456789")
    assert e and e[0] == "ecom:shopee" and e[2][0]["hints"]["customer"] == {"phone": "0123456789"}
    assert "price" not in str(e[2][0]["hints"]["items"])                              # 商品单价不带
    r = src.recon_txn({"id": 5, "amount": 30, "t": 1.7e9, "order_ref": "ecom:shopee:9"})
    assert r and r[2][0]["hints"] == {"order_no": "9", "scope": "ecom:shopee"} and r[2][0]["evidence"]["doc_kind"] == "bank_slip"
    assert src.recon_txn({"id": 6, "amount": 1, "order_ref": "weird"}) is None
    inv = src.doc_record(1, "invoice", {"fields": [{"key": "invoice_no", "value": "123"}, {"key": "invoice_code", "value": "044"},
                                                   {"key": "issue_date", "value": "2026-11-03"}, {"key": "total", "value": "113.00"},
                                                   {"key": "buyer_name", "value": "华康贸易有限公司"}]})
    assert inv and inv[0] == "doc" and inv[2][0]["hints"]["invoice_no"] == "044123"
    assert inv[2][0]["evidence"]["doc_kind"] == "invoice" and inv[2][0]["as_of"]
    assert src.doc_record(2, "unknown", {}) is None


async def test_写入_摘要没变不重复_对账对到电商订单_快递单连上(mem: bs.MemStore) -> None:
    batch = [src.ecom_order({"platform": "shopee", "order_no": "9", "status": "shipped", "amount": 30, "currency": "MYR",
                             "items": [{"name": "普通品", "qty": 2}], "tracking_no": "SPX1", "upd": 1.7e9}, "0123456789"),
             src.recon_txn({"id": 5, "amount": 30, "t": 1.7e9, "order_ref": "ecom:shopee:9"}),
             src.doc_record(3, "express", {"fields": [{"key": "tracking_no", "value": "SPX1"}, {"key": "carrier", "value": "SPX"}]})]
    n1 = await src._apply(EID, [b for b in batch if b])
    n2 = await src._apply(EID, [b for b in batch if b])
    assert n1 > 0 and n2 == 0                                                       # 第二遍记录没变：一条不写
    orders = [e for e in mem.state.entities.values() if e["kind"] == "order" and not e.get("merged_into")]
    assert len(orders) == 1                                                         # 电商订单 + 对账 + 快递单 = 同一个订单
    st = await bv.current_state(EID, orders[0]["id"])
    steps = {s["key"]: s["state"] for s in st["flow"]["steps"]}
    assert st["flow"]["name"] == "ecom" and steps == {"paid": "done", "delivered": "done", "accepted": "todo"}
    assert st["fields"]["total_amount"]["currency"] == "MYR"
    assert "0123456789" not in repr(mem.state.links) + repr(mem.state.assertions)   # 买家手机号只存指纹
    customers = [e for e in mem.state.entities.values() if e["kind"] == "customer"]
    assert customers and customers[0]["display_name"].startswith("客户")


async def test_受管制品价存成已抹_客户订单连上(mem: bs.MemStore) -> None:
    batch = [src.lucia_price({"product_id": "P9", "product_name": "管制品A", "retail_price": 99, "category": "管制品类"}),
             src.lucia_customer({"customer_id": "C1", "customer_name": "华康贸易有限公司", "tier": "A", "contact_phone": "13800000000"}),
             src.lucia_order({"order_id": "O1", "customer_id": "C1", "customer_name": "华康贸易有限公司", "total_amount": 100,
                              "status": "已发货", "ts": 1.7e9})]
    await src._apply(EID, batch)
    price = [a for a in mem.state.assertions.values() if a["field"] == "retail_price"][0]
    assert price["masked"] is True and "99" not in price["value_json"]
    cust = [e for e in mem.state.entities.values() if e["kind"] == "customer"]
    assert len(cust) == 1
    tl = await bv.timeline(EID, cust[0]["id"])
    assert any(x["field"] == "total_amount" and x["about"] and x["about"]["kind"] == "order" for x in tl)


async def test_ERP导入行_撤销只打作废标记(mem: bs.MemStore) -> None:
    rows = [{"code": "C01", "name": "华康贸易有限公司", "phone": "13800000000", "contact": "王经理", "address": "某路 1 号"},
            {"code": "C02", "name": "健安商贸"}]
    n = await src.ingest_erp_rows(EID, "kingdee", "customers", rows, batch_ref="erp:batch:7")
    assert n == 2                                                                   # 第二行只有编号和名字（没有可记的字段）→ 不记
    s, recs = src.erp_rows("kingdee", "sales", [{"order_no": "S1", "customer": "华康贸易有限公司", "product": "普通品", "qty": 2,
                                                  "amount": "200", "date": "2026-11-01"}], "erp:batch:8")
    assert s == "erp:kingdee" and recs[0][1][0]["hints"]["customer"] == {"name": "华康贸易有限公司"}
    assert await src.ingest_erp_rows(EID, "kingdee", "sales", [{"order_no": "S1", "customer": "华康贸易有限公司", "amount": "200"}],
                                     batch_ref="erp:batch:8") == 1
    assert await bv.void_assertions(EID, source="erp:kingdee", source_ref_prefix="erp:batch:7") == 2
    assert all(a["voided_at"] for a in mem.state.assertions.values() if a["source_ref"].startswith("erp:batch:7"))
    assert src.erp_rows("kingdee", "unknown", [{}], "x") == ("erp:kingdee", [])
    assert await src.ingest_erp_rows(EID, "kingdee", "customers", rows, batch_ref="x") == 0   # 批次号太短不写


async def test_扫本机来源表_表不存在就跳过(mem: bs.MemStore, monkeypatch: pytest.MonkeyPatch) -> None:
    rows_by: dict[str, list[dict[str, Any]]] = {
        "FROM customers": [{"customer_id": "C1", "customer_name": "华康贸易有限公司", "tier": "A"}],
        "FROM orders": [{"order_id": "O1", "customer_id": "C1", "customer_name": "华康贸易有限公司", "total_amount": 5,
                         "status": "pending", "ts": 1.7e9}],
    }

    async def _fetch(conn: Any, sql: str, *args: Any) -> list[dict[str, Any]]:
        for k, v in rows_by.items():
            if k in sql and "JOIN customers" not in sql or (k == "FROM orders" and "FROM orders o" in sql):
                return v
        return []

    class _Ctx:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *a: Any) -> bool:
            return False
    monkeypatch.setattr(src, "_fetch", _fetch)
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", lambda: _Ctx())
    got = await src.collect(EID)
    assert {r[1] for r in got} == {"lucia:customer:C1", "lucia:order:O1"}
    assert await src.sync_once(EID) > 0
    monkeypatch.setattr(bv, "enabled", lambda eid: False)
    assert await src.sync_once(EID) == 0


def test_后台循环只在单租户跑_接进main() -> None:
    loop_src = inspect.getsource(src.loop)
    assert "is_multi_tenant_sync" in loop_src and "BIZVIEW_SYNC_DELAY_SEC" in loop_src and "interval()" in loop_src
    main_src = (PKG / "main.py").read_text(encoding="utf-8")
    assert "bizview_sources as _bvs" in main_src and "_bvs.loop()" in main_src
    assert "factory_price" not in inspect.getsource(src.collect)                     # 出厂价从不读进来
