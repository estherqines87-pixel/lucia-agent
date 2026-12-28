# ruff: noqa: N802
"""复查后的补修 R1·两条 ⚪（评估后修了）：

⚪8 实体碎片化：CRM 同步 / 回写用的线索键 `crm`、全渠道 / 审批 / 侧边栏用的 `customer_id`，业务全景认实体那一步原来不认——
    线索里没有名字时每记一条断言就新建一个没名字的客户（一条 CRM 商机的 4 个字段落在 4 个「客户（CRM（HubSpot））」上），
    读出口「按整个实体判」判不到一起，名单后来才变时商机金额照出。
    修后：这两个键认成客户的硬编号（Lucia 的客户编号 = 系统编号；CRM 的按「crm:<厂商>」归户）；挂在客户上的商机
    （deal:<编号>:<字段>）同一个商机的各字段一起判——客户整体不因为一个商机就算沾。
⚪9 单据识别来的发票 / 送货单：线索里没有商品明细，名单后来才变的补不上。修后：明细里的品名留一份在凭证里。
"""
from __future__ import annotations

from typing import Any

import pytest

from poc_pharma import bizview_api as api
from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_sources as src
from poc_pharma.shared import bizview_store as bs
from poc_pharma.shared import compute_guard, crm_sync, omni_link
from poc_pharma.tests.unit._stable import stable

EID = 9
BOSS = {"user_id": 1, "enterprise_id": EID, "role": "boss", "name": "王总"}
MGR = {"user_id": 2, "enterprise_id": EID, "role": "manager", "name": "李经理"}
PH = compute_guard.PLACEHOLDER


@pytest.fixture
def mem(monkeypatch: pytest.MonkeyPatch) -> bs.MemStore:
    from cryptography.fernet import Fernet

    from poc_pharma.shared import biz_store, field_crypto
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    for k in ("FF_BIZVIEW", "FF_BIZVIEW_STAFF_MONEY"):
        monkeypatch.delenv(k, raising=False)
    store = bv.use_memory()
    biz_store.use_memory()
    box: dict[str, Any] = {"names": {"管制品类"}}

    async def _names() -> set[str] | None:
        return None if box["names"] is None else set(box["names"])
    monkeypatch.setattr(bv, "_rx_names", _names)
    monkeypatch.setattr(compute_guard, "restricted_names", _names)

    async def _boss(eid: int, uid: int | None) -> bool:
        return uid == 1
    monkeypatch.setattr(bv, "_is_boss", _boss)

    async def _mark(chat_id: str, source: str) -> None:
        return None
    monkeypatch.setattr("poc_pharma.shared.taint.mark_tainted", _mark)
    store.box = box          # type: ignore[attr-defined]
    yield store
    bv.use_postgres()
    biz_store.use_postgres()
    field_crypto._reset_for_test()


def _customers(mem: bs.MemStore) -> list[dict[str, Any]]:
    return [e for e in mem.state.entities.values() if e["kind"] == "customer" and not e.get("merged_into")]


def _crm_rows() -> list[dict[str, Any]]:
    return [{"kind": "company", "external_id": "C1", "name": "华康贸易", "data": {"industry": "贸易"}, "refs": {}, "updated_at": 1.7e9},
            {"kind": "deal", "external_id": "77", "name": "某某胶囊 采购 100 盒",
             "data": {"amount": "712800.00", "stage": "谈判", "currency": "CNY"}, "refs": {"company": "C1"}, "updated_at": 1.7e9,
             "rx_hit": False},
            {"kind": "deal", "external_id": "78", "name": "普通敷料 采购",
             "data": {"amount": "3456.00", "stage": "赢单", "currency": "CNY"}, "refs": {"company": "C1"}, "updated_at": 1.7e9,
             "rx_hit": False},
            {"kind": "activity", "external_id": "A9", "name": "电话回访", "data": {"type": "call", "at": 1.7e9},
             "refs": {"company": "C1"}, "updated_at": 1.7e9}]


# ── ⚪8 线索键 ────────────────────────────────────────────────────────────────────
async def test_w8_CRM商机与跟进_都落在那位客户上_不再新建没名字的客户(mem: bs.MemStore) -> None:
    assert await crm_sync.record_bizview(EID, "hubspot", _crm_rows()) > 0
    (c,) = _customers(mem)
    assert c["display_name"] == "华康贸易"
    st = await bv.current_state(EID, c["id"])
    assert {"deal:77:amount", "deal:77:name", "deal:78:amount", "last_activity", "industry"} <= set(st["fields"])
    keys = {(k["key_type"], k["key_value"]) for k in mem.state.links if k["entity_id"] == c["id"]}
    assert ("customer_code", "crm:hubspot|C1") in keys


async def test_w8_商机名单后来才变_那个商机的金额不出_别的商机与客户自己的不受牵连(mem: bs.MemStore) -> None:
    await crm_sync.record_bizview(EID, "hubspot", _crm_rows())
    (c,) = _customers(mem)
    await bv.record_assertion(EID, source="erp:kingdee", source_ref="r1", entity_kind="customer",
                              entity_key={"entity_id": c["id"]}, field="receivable", value="8803")
    before = stable(await api.bizview_entity(c["id"], "", user=MGR))
    assert "712800" in before and "3456" in before, "对照：名单变之前照常给"
    mem.box["names"] = {"管制品类", "某某胶囊"}                 # type: ignore[attr-defined]
    outs = [await api.bizview_entity(c["id"], "", user=MGR), await bv.facts(EID, c["id"]), await bv.timeline(EID, c["id"]),
            await bv.entities(EID, "customer", viewer=BOSS)]
    blob = stable(outs)
    assert "712800" not in blob and PH in blob
    st = (await bv.current_state(EID, c["id"]))["fields"]
    assert st["deal:77:amount"]["value"] == PH and st["deal:77:stage"]["value"] == "谈判"
    assert st["deal:78:amount"]["value"] == "3456.00", "同一位客户的另一个商机（普通品）照常"
    assert st["receivable"]["value"] == "8803", "客户整体不因为一个商机就算沾"
    assert await bv.restricted_entities(EID, [c["id"]]) == set()
    mem.box["names"] = None                                     # type: ignore[attr-defined]
    assert "3456" not in stable(await bv.current_state(EID, c["id"])), "名单读不到：照旧全占位"


async def test_w8_只带客户编号的往来_落在同一位客户上_与后台同步的是同一个(mem: bs.MemStore) -> None:
    for i in range(3):
        await bv.record_assertion(EID, source="lucia", source_ref=f"r{i}", entity_kind="customer",
                                  entity_key={"customer_id": "C1"}, field="interaction", value={"n": i})
    (c,) = _customers(mem)
    assert c["display_name"] == "客户 C1"
    await src._apply(EID, [src.lucia_customer({"customer_id": "C1", "customer_name": "华康贸易", "tier": "A"})])
    (c,) = _customers(mem)
    assert c["display_name"] == "华康贸易", "后台同步来了名字 → 同一个实体补上名字"
    # 全渠道的写法（omni_link.event 的线索）也一样
    got = await bv.resolve_entity(EID, "customer", {"customer_id": "C1"})
    assert got["entity_id"] == c["id"] and got["confidence"] == 1.0
    assert omni_link is not None


async def test_w8_不同来源的同号对象不会并到一起(mem: bs.MemStore) -> None:
    async def rec(source: str, key: dict[str, Any], kind: str = "customer") -> int:
        a = await bv.record_assertion(EID, source=source, source_ref=f"{source}:{sorted(key.items())}", entity_kind=kind,
                                      entity_key=key, field="status", value="x")
        assert a is not None
        return int(mem.state.assertions[a]["entity_id"])
    hub = await rec("crm:hubspot", {"crm": "hubspot:77"})
    assert await rec("lucia", {"crm": "hubspot:77"}) == hub, "回写（来源是 Lucia）引用同一家 CRM 的同一个编号 = 同一位"
    zoho = await rec("crm:zoho", {"crm": "zoho:77"})
    erp = await rec("erp:kingdee", {"customer_code": "77"})
    luc = await rec("lucia", {"customer_id": "77"})
    assert len({hub, zoho, erp, luc}) == 4, "HubSpot 的 77、Zoho 的 77、进销存的 77、Lucia 的 77 是四位"
    assert await rec("lucia", {"lucia_id": "77"}) == luc
    # 只认客户类：订单线索里的 customer_id / crm 不当订单的编号用
    o1 = await rec("lucia", {"customer_id": "77", "order_no": "A"}, "order")
    o2 = await rec("lucia", {"customer_id": "77", "order_no": "B"}, "order")
    assert o1 != o2 and o1 != luc
    keys = {k["key_type"] for k in mem.state.links if k["entity_id"] in (o1, o2)}
    assert keys == {"order_no"}


def test_w8_线索换编号_形状不对的不认() -> None:
    def keys(kind: str, source: str, hints: dict[str, Any]) -> set[tuple[str, str]]:
        return bv._probe(EID, kind, source, hints)[0].keys
    assert keys("customer", "lucia", {"customer_id": " c1 "}) == {("lucia_id", "C1")}
    assert keys("customer", "lucia", {"customer_id": "C1", "lucia_id": "C2"}) == {("lucia_id", "C2")}, "已经给了系统编号的以它为准"
    assert keys("customer", "crm:hubspot", {"crm": "hubspot:c1"}) == {("customer_code", "crm:hubspot|C1")}
    for bad in ("", "hubspot", "hubspot:", ":77", "坏 厂商:1", "HubSpot:1"):
        assert keys("customer", "crm:hubspot", {"crm": bad}) == set(), bad
    assert keys("order", "lucia", {"customer_id": "C1", "crm": "hubspot:1"}) == set()
    assert keys("customer", "crm:hubspot", {"crm": "hubspot:1", "customer_code": "9"}) == {("customer_code", "crm:hubspot|9")}, \
        "同一家 CRM 已经给了客户编码的不再加第二个"


async def test_w8_聊天里提到商机编号的话_不拿来判那个商机(mem: bs.MemStore) -> None:
    """聊天 / 外部 AI / AI 摘要只是信号：它们写的 deal:… 文字不把那个商机判成受管制（与整个实体的口径一致）。"""
    await crm_sync.record_bizview(EID, "hubspot", _crm_rows()[:1] + _crm_rows()[2:3])
    (c,) = _customers(mem)
    await bv.record_assertion(EID, source="chat:whatsapp", source_ref="m1", entity_kind="customer",
                              entity_key={"entity_id": c["id"]}, field="deal:78:note", value="客户顺口问了句某某胶囊")
    mem.box["names"] = {"管制品类", "某某胶囊"}                 # type: ignore[attr-defined]
    st = (await bv.current_state(EID, c["id"]))["fields"]
    assert st["deal:78:amount"]["value"] == "3456.00"


# ── ⚪9 单据识别 ─────────────────────────────────────────────────────────────────
def _invoice(item: str) -> dict[str, Any]:
    return {"fields": [{"key": "invoice_no", "value": "88001"}, {"key": "buyer_name", "value": "华康贸易"},
                       {"key": "issue_date", "value": "2026-11-01"}, {"key": "total", "value": "7128.00"}],
            "items": [{"cells": [{"key": "name", "value": item}, {"key": "spec", "value": "10mg×10"},
                                 {"key": "qty", "value": "1"}, {"key": "price", "value": "7128.00"},
                                 {"key": "amount", "value": "7128.00"}]}]}


async def test_w9_发票_名单后来才变_开票金额不出_凭证里只有品名规格(mem: bs.MemStore) -> None:
    x = src.doc_record(3, "invoice", _invoice("某某胶囊"))
    assert x is not None
    assert all(a["evidence"]["items"] == ["某某胶囊", "10mg×10"] for a in x[2]), "明细里的数量 / 单价 / 金额不进凭证"
    await src._apply(EID, [x])
    inv = next(e["id"] for e in mem.state.entities.values() if e["kind"] == "invoice")
    assert (await bv.current_state(EID, inv))["fields"]["invoice_amount"]["value"] == "7128"
    mem.box["names"] = {"管制品类", "某某胶囊"}                 # type: ignore[attr-defined]
    blob = stable([await bv.current_state(EID, inv), await bv.facts(EID, inv), await bv.timeline(EID, inv),
                   await bv.entities(EID, "invoice", viewer=BOSS)])
    assert "7128" not in blob and PH in blob


async def test_w9_送货单同理_普通品的照常_别的单据类型凭证不变(mem: bs.MemStore) -> None:
    dn = {"fields": [{"key": "note_no", "value": "DN7"}, {"key": "receiver", "value": "华康贸易"}, {"key": "date", "value": "2026-11-02"},
                     {"key": "total", "value": "5566.00"}],
          "items": [{"cells": [{"key": "name", "value": "某某胶囊"}, {"key": "qty", "value": "3"}]}]}
    x = src.doc_record(4, "delivery_note", dn)
    y = src.doc_record(5, "invoice", {**_invoice("普通敷料"), "fields": [{"key": "invoice_no", "value": "88002"},
                                                                   {"key": "total", "value": "345.00"}]})
    z = src.doc_record(6, "express", {"fields": [{"key": "tracking_no", "value": "SPX1"}, {"key": "carrier", "value": "SPX"}],
                                      "items": [{"cells": [{"key": "name", "value": "某某胶囊"}]}]})
    assert x is not None and y is not None and z is not None
    assert all(a["evidence"] == {"doc_kind": "express", "ref": "doc_record:6"} for a in z[2])
    assert src.doc_record(7, "invoice", {"fields": [{"key": "invoice_no", "value": "9"}, {"key": "total", "value": "1"}]})[2][0][   # type: ignore[index]
        "evidence"] == {"doc_kind": "invoice", "ref": "doc_record:7"}, "没有明细的发票：凭证与原来一样"
    await src._apply(EID, [x, y, z])
    mem.box["names"] = {"管制品类", "某某胶囊"}                 # type: ignore[attr-defined]
    page = stable([await bv.entities(EID, "order", viewer=BOSS), await bv.entities(EID, "invoice", viewer=BOSS)])
    assert "5566" not in page and "345" in page


def test_凭证留商品名_两处写法对拍() -> None:
    """全渠道那一侧（地基不在时也要能跑）与地基这一侧是同一个写法：同样的输入、同样的输出。"""
    cases: list[tuple[Any, list[Any]]] = [
        (None, []), (None, ["甲", " ", "乙 10mg"]), ({"doc_kind": "x"}, ["甲"]), ({"items": ["自己放的"]}, ["甲"]),
        (None, [f"品{i:03d}" for i in range(60)]), (None, ["长" * 300]), (None, ["字" * 190] * 20), ({}, [None, 7, "丙"])]
    for ev, names in cases:
        assert omni_link._with_items(ev, [str(n or "") for n in names]) == bv.evidence_items(ev, names), (ev, names[:2])
    assert (omni_link._ITEMS_MAX, omni_link._ITEM_LEN, omni_link._ITEMS_CHARS) == (bv._ITEMS_MAX, bv._ITEM_LEN, bv._ITEMS_CHARS)
    assert set(bv._EV_UNSURE) == {"unreadable", "items_cut", "truncated"}
