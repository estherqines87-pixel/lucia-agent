# ruff: noqa: N802
"""价格红线（窗口边界）：业务全景的读出口。

原来只在「存的那一刻」、只按「这一条断言自己带的线索」判一次，之后谁读都信库里的 masked 标记：
  R2  红线名单 / 品类后来才变的，已存的受管制品价格不重抹——老板 / 经理的界面、时间线、较早记录一直看得到；
  R3  同一订单 / 产品上别的断言（对账回款、库存货值）线索里没有商品 → 金额照出；
  Y1  只在进销存里维护的受管制品，宽名单不认它的名字 → 销售单行项目的单价照出；
  Y2  员工可见性不认「文字类的钱字段」（行项目单价 / 应收余额 / 发票欠款 / 报价合计）。
修后：facts / current_state / timeline / entities 四个读函数（界面、同事工具、/v1、冲突识别、问数据、报表都经它们）
在交出断言前共用一道——按此刻名单、按整个实体再判；名单读不到从严；对老板 / 经理也一样。
三类样本都有：文字里不重复品名 / 名单在数据存入之后才变 / 订单含受管制品但金额线索里没有商品。
"""
from __future__ import annotations

import inspect
import json
from typing import Any

import pytest

from poc_pharma import bizview_api as api
from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_policy as pol
from poc_pharma.shared import bizview_sources as src
from poc_pharma.shared import bizview_store as bs
from poc_pharma.shared import compute_guard
from poc_pharma.tests.unit._stable import stable

EID = 9
BOSS = {"user_id": 1, "enterprise_id": EID, "role": "boss", "name": "王总"}
MGR = {"user_id": 2, "enterprise_id": EID, "role": "manager", "name": "李经理"}
SALES = {"user_id": 5, "enterprise_id": EID, "role": "sales", "name": "小李"}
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
    box: dict[str, Any] = {"names": {"管制品A", "管制品类", "RX001"}}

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


def _ents(mem: bs.MemStore, kind: str) -> list[int]:
    return [int(e["id"]) for e in mem.state.entities.values() if e["kind"] == kind and not e.get("merged_into")]


async def _rec(**kw: Any) -> int:
    a = await bv.record_assertion(EID, **kw)
    assert a is not None
    return int(bv._store.state.assertions[a]["entity_id"])


async def _all_outlets(eid_: int, q: str, kind: str) -> str:
    """同一个实体走一遍所有读出口，把回包拼成一段文字（查「某个数字没出现」用）。"""
    st = await bv.current_state(EID, eid_)
    tl = await bv.timeline(EID, eid_)
    fs = await bv.facts(EID, eid_)
    page = await bv.entities(EID, kind)
    page_boss = await bv.entities(EID, kind, viewer=BOSS)
    ui = await api.bizview_entity(eid_, "", user=MGR)
    ui_boss = await api.bizview_entity(eid_, "", user=BOSS)
    tool = await api.lookup_for(BOSS, q, kind, 3650)
    return stable({"state": st, "timeline": tl, "facts": fs, "page": page, "page_boss": page_boss, "ui": ui,
                   "ui_boss": ui_boss, "tool": tool})


# ── R3：订单含受管制品，但金额线索里没有商品 ─────────────────────────────────────────────
async def test_r3_同一订单_对账回款金额线索里没有商品_所有读出口都不出(mem: bs.MemStore) -> None:
    x = src.ecom_order({"platform": "shopify", "order_no": "1001", "status": "paid", "amount": 7131, "currency": "CNY",
                        "items": [{"name": "管制品A 10mg", "qty": 1}], "created": 1.7e9, "upd": 1.7e9})
    y = src.recon_txn({"id": 5, "amount": 7131, "t": 1.7e9, "order_ref": "ecom:shopify:1001"})     # 线索只有订单号
    assert x is not None and y is not None and "items" not in y[2][0]["hints"]
    await src._apply(EID, [x, y])
    oid = _ents(mem, "order")[0]
    raw = [a for a in mem.state.assertions.values() if a["field"] == "paid_amount"][0]
    assert raw["value_json"] == '"7131"' and not raw["masked"], "存的时候这条确实没抹（本测试锁的是读出口那一道）"
    blob = await _all_outlets(oid, "1001", "order")
    assert "7131" not in blob, "已付金额 = 这张单的金额（数量 1 = 单价）"
    st = await bv.current_state(EID, oid)
    assert st["fields"]["paid_amount"]["value"] == PH and st["fields"]["paid_amount"]["masked"] is True
    assert st["fields"]["items"]["value"] == [{"name": "管制品A 10mg", "qty": 1}], "商品名与数量照常给"


async def test_r3_对账流水带上电商订单的商品_存的时候就抹(mem: bs.MemStore) -> None:
    items = [{"name": "管制品A 10mg", "qty": 1}]
    y = src.recon_txn({"id": 6, "amount": 7131, "t": 1.7e9, "order_ref": "ecom:shopify:1002"}, items)
    assert y is not None and y[2][1]["hints"]["items"] == items
    await src._apply(EID, [y])
    raw = [a for a in mem.state.assertions.values() if a["field"] == "paid_amount"][0]
    assert raw["masked"] and raw["value_json"] == "null"
    assert "ecom_items.get(" in inspect.getsource(src.collect), "后台同步把电商订单的商品带给对账流水"


async def test_r3_商品只出现在另一条断言的线索里_没存成值_同一订单上别的金额也不出(mem: bs.MemStore) -> None:
    """订单金额那条的线索带着商品清单（线索本身不存）→ 这条存成已抹；之后一条只带订单号的已付金额。"""
    k = {"lucia_id": "O9"}
    oid = await _rec(source="lucia", source_ref="o9", entity_kind="order",
                     entity_key={**k, "items": [{"name": "管制品A", "qty": 2}]}, field="total_amount", value="7766")
    await _rec(source="lucia", source_ref="lucia:recon:9", entity_kind="order", entity_key=k, field="paid_amount", value="7766")
    await _rec(source="erp:kingdee", source_ref="b:9", entity_kind="order", entity_key=k, field="custom:实收", value=7766)
    assert "7766" not in await _all_outlets(oid, "O9", "order")


async def test_r3_发票挂在含受管制品的订单下_发票金额也不出(mem: bs.MemStore) -> None:
    ok = {"lucia_id": "O7"}
    await _rec(source="ecom:shopify", source_ref="o7", entity_kind="order", entity_key={"order_no": "O7"}, field="items",
               value=[{"name": "管制品A", "qty": 3}])
    await _rec(source="lucia", source_ref="o7b", entity_kind="order", entity_key={**ok, "order_no": "O7", "scope": "ecom:shopify"},
               field="status", value="paid")
    inv = await _rec(source="doc", source_ref="doc:invoice:1", entity_kind="invoice",
                     entity_key={"invoice_no": "INV7", "order": {"order_no": "O7", "scope": "ecom:shopify"}},
                     field="invoice_amount", value="5193")
    blob = await _all_outlets(inv, "INV7", "invoice")
    assert "5193" not in blob
    plain = await _rec(source="doc", source_ref="doc:invoice:2", entity_kind="invoice", entity_key={"invoice_no": "INV8"},
                       field="invoice_amount", value="6204")
    assert (await bv.current_state(EID, plain))["fields"]["invoice_amount"]["value"] == "6204", "不沾的发票照常"


async def test_r3_只在进销存里有的受管制品_库存货值不出(mem: bs.MemStore) -> None:
    """商品档案那一行有分类「管制品类」→ 价格没记；库存表那一行只有编号 + 品名 + 成本（品名不在宽名单）→ 原来成本照记照出。"""
    pk = {"product_code": "K77", "name": "某注射液"}
    pid = await _rec(source="erp:kingdee", source_ref="b1:0", entity_kind="product", entity_key=pk, field="category", value="管制品类")
    await _rec(source="erp:kingdee", source_ref="b2:0", entity_kind="product", entity_key=pk, field="stock_value", value="4391")
    await _rec(source="erp:kingdee", source_ref="b2:1", entity_kind="product", entity_key=pk, field="stock_qty", value="10")
    await _rec(source="erp:kingdee", source_ref="b2:2", entity_kind="product", entity_key=pk, field="cost", value="4391")
    blob = await _all_outlets(pid, "某注射液", "product")
    assert "4391" not in blob
    st = await bv.current_state(EID, pid)
    assert st["fields"]["stock_qty"]["value"] == "10", "数量照常给"
    assert st["fields"]["category"]["value"] == "管制品类"


# ── R2：名单在数据存入之后才变 ───────────────────────────────────────────────────────
async def test_r2_名单后来才加_已同步的价格_所有读出口都不出_下一轮同步追加已抹(mem: bs.MemStore) -> None:
    mem.box["names"] = {"管制品类"}                                   # 起初名单里没有「处方类」
    row = {"product_id": "P9", "product_name": "某某胶囊", "category": "处方类", "spec": "10mg", "retail_price": "8831.00",
           "wholesale_price": "6029.00", "ts": 1.7e9}
    assert await src._apply(EID, [src.lucia_price(row)]) == 3
    pid = _ents(mem, "product")[0]
    assert (await bv.current_state(EID, pid))["fields"]["retail_price"]["value"] == "8831", "不在名单时照常给"
    mem.box["names"] = {"管制品类", "处方类", "某某胶囊", "P9"}         # 老板之后才把品类列进红线
    blob = await _all_outlets(pid, "某某胶囊", "product")
    assert "8831" not in blob and "6029" not in blob, "不靠重跑同步：读的时候按此刻名单判"
    before = len(mem.state.assertions)
    n2 = await src._apply(EID, [src.lucia_price(row)])               # 下一轮后台同步：摘要带名单指纹 → 重判
    assert n2 == 3 and len(mem.state.assertions) == before + 2, "两条价格各追加一条已抹的；分类没变不重复写"
    latest = {a["field"]: a for a in sorted(mem.state.assertions.values(), key=lambda a: a["id"])}
    assert latest["retail_price"]["masked"] and latest["retail_price"]["value_json"] == "null"
    old = [a for a in mem.state.assertions.values() if a["field"] == "retail_price" and not a["masked"]]
    assert len(old) == 1 and old[0]["value_json"] == '"8831"', "账本只追加：旧断言不改写（靠读出口兜住）"
    assert await src._apply(EID, [src.lucia_price(row)]) == 0, "名单没再变 → 摘要没变 → 跳过"
    assert "8831" not in await _all_outlets(pid, "某某胶囊", "product")


async def test_r2_品类后来改成受管制_较早记录与时间线里的旧价不出(mem: bs.MemStore) -> None:
    row = {"product_id": "P8", "product_name": "某品乙", "category": "普通", "spec": "", "retail_price": "6677.00", "ts": 1.7e9}
    await src._apply(EID, [src.lucia_price(row)])
    await src._apply(EID, [src.lucia_price(dict(row, category="管制品类"))])
    pid = _ents(mem, "product")[0]
    r = await api.bizview_entity(pid, "", user=MGR)
    f = r["state"]["fields"]["retail_price"]
    assert f["value"] == PH and all(o["value"] == PH for o in f["others"]) and f["others"], "「同一来源较早的记录」也抹"
    assert all(e["value"] == PH for e in r["timeline"] if e["class"] == "price")
    assert "6677" not in await _all_outlets(pid, "某品乙", "product")


async def test_r2_进销存导入时不在名单_之后进了名单_售价成本不出(mem: bs.MemStore) -> None:
    mem.box["names"] = {"管制品类"}
    pk = {"product_code": "E55", "name": "后来才管制的品"}
    pid = await _rec(source="erp:kingdee", source_ref="b:0", entity_kind="product", entity_key=pk, field="list_price", value="3317")
    await _rec(source="erp:kingdee", source_ref="b:1", entity_kind="product", entity_key=pk, field="cost", value="2209")
    await _rec(source="erp:kingdee", source_ref="b:2", entity_kind="product", entity_key=pk, field="note",
               value="建议零售 3555，量大可谈")                        # 文字里不重复品名
    mem.box["names"] = {"管制品类", "后来才管制的品"}
    blob = await _all_outlets(pid, "后来才管制的品", "product")
    for bad in ("3317", "2209", "3555"):
        assert bad not in blob, bad
    assert "量大可谈" in blob, "不是价格的文字照常给"


async def test_r2_名单读不到_钱类全占位_自由文字里的数字全抹_恢复后照常(mem: bs.MemStore) -> None:
    k = {"lucia_id": "C1", "name": "华康贸易有限公司"}
    cid = await _rec(source="erp:kingdee", source_ref="k1", entity_kind="customer", entity_key=k, field="balance", value="1203")
    await _rec(source="erp:kingdee", source_ref="k2", entity_kind="customer", entity_key=k, field="note", value="上月回款 4417")
    await _rec(source="erp:kingdee", source_ref="k3", entity_kind="customer", entity_key=k, field="tier", value="A")
    assert (await bv.current_state(EID, cid))["fields"]["balance"]["value"] == "1203"
    mem.box["names"] = None
    blob = await _all_outlets(cid, "华康", "customer")
    assert "1203" not in blob and "4417" not in blob
    st = await bv.current_state(EID, cid)
    assert st["fields"]["balance"]["value"] == PH and st["fields"]["tier"]["value"] == "A"
    mem.box["names"] = {"管制品A"}
    st = await bv.current_state(EID, cid)
    assert st["fields"]["balance"]["value"] == "1203" and st["fields"]["note"]["value"] == "上月回款 4417", "名单恢复 = 原样"


async def test_不沾受管制品的实体_读出来与原来逐字节一样(mem: bs.MemStore) -> None:
    k = {"lucia_id": "C2", "name": "健安商贸有限公司"}
    cid = await _rec(source="erp:kingdee", source_ref="k1", entity_kind="customer", entity_key=k, field="balance", value="4321")
    await _rec(source="lucia", source_ref="o1", entity_kind="order", entity_key={"lucia_id": "O1", "customer": k},
               field="total_amount", value="300")
    await _rec(source="erp:kingdee", source_ref="o1e", entity_kind="order", entity_key={"lucia_id": "O1", "customer": k},
               field="line_item", value={"product": "普通品", "qty": "2", "price": "150", "amount": "300"})
    async with bv._store.session() as s:
        ent = await s.get_entity(EID, cid)
        rows = await s.assertions(EID, [cid], None, limit=2000)
        brief = await bv._brief(s, EID, ent)
    raw = bv._compute_state(EID, ent, rows, brief, await bv.get_settings(EID), None)
    assert json.dumps(await bv.current_state(EID, cid), sort_keys=True, default=str) == json.dumps(raw, sort_keys=True, default=str)
    oid = _ents(mem, "order")[0]
    assert (await bv.current_state(EID, oid))["fields"]["line_item"]["value"]["price"] == "150"
    assert [f["value"] for f in await bv.facts(EID, oid, "total_amount")] == ["300"]


async def test_客户上挂的聊天提到受管制品_不把整个客户判成受管制_那一条自己的文字照样抹(mem: bs.MemStore) -> None:
    k = {"lucia_id": "C3", "name": "某医院"}
    cid = await _rec(source="erp:kingdee", source_ref="k1", entity_kind="customer", entity_key=k, field="receivable", value="9988")
    await _rec(source="chat:whatsapp", source_ref="w1", entity_kind="customer", entity_key=k, field="interaction",
               value="客户问管制品A 能不能 128 一盒")
    await _rec(source="lucia", source_ref="q1", entity_kind="customer", entity_key=k, field="summary", value="沟通了管制品A，报 128")
    st = await bv.current_state(EID, cid)
    assert st["fields"]["receivable"]["value"] == "9988", "客户级的应收不因一句聊天被整体隐藏"
    blob = stable({"s": st, "t": await bv.timeline(EID, cid)})
    assert "128" not in blob, "提到受管制品的那几条文字里的价格照样抹"


# ── Y1：只在进销存里维护的受管制品 ────────────────────────────────────────────────────
async def test_y1_进销存里的受管制品_销售单行项目单价与订单金额不出(mem: bs.MemStore) -> None:
    """Lucia 产品表里没有「某注射液」（宽名单不认）；业务全景里它的分类是「管制品类」→ 读出口把它的名称 / 编号也当受管制名。"""
    pk = {"product_code": "K77", "name": "某注射液"}
    await _rec(source="erp:kingdee", source_ref="b1:0", entity_kind="product", entity_key=pk, field="category", value="管制品类")
    ok = {"order_no": "SO-9"}
    oid = await _rec(source="erp:kingdee", source_ref="b3:0", entity_kind="order", entity_key=ok, field="line_item",
                     value={"product": "某注射液", "product_code": "K77", "qty": "2", "price": "5128", "amount": "10256"})
    await _rec(source="erp:kingdee", source_ref="b3:1", entity_kind="order", entity_key=ok, field="total_amount", value="10256")
    o2 = await _rec(source="erp:kingdee", source_ref="b4:0", entity_kind="order", entity_key={"order_no": "SO-10"},
                    field="line_item", value={"product_code": "K77", "qty": "1", "price": "5128", "amount": "5128"})   # 只有编号
    assert "某注射液" in (await bv.read_names(EID) or set()) and "K77" in (await bv.read_names(EID) or set())
    assert "某注射液" not in (await compute_guard.restricted_names() or set()), "宽名单本身没变（价格红线名单文件不动）"
    for e, q in ((oid, "SO-9"), (o2, "SO-10")):
        blob = await _all_outlets(e, q, "order")
        assert "5128" not in blob and "10256" not in blob, q
    li = (await bv.current_state(EID, oid))["fields"]["line_item"]["value"]
    assert li["product"] == "某注射液" and li["qty"] == "2" and li["price"] == PH and li["amount"] == PH
    # 这个品后来在业务全景里才被标成受管制分类（名单在数据存入之后才变的另一种）：新写入当场生效
    p2 = {"product_code": "M88", "name": "另一个品"}
    o3 = await _rec(source="erp:kingdee", source_ref="b5:0", entity_kind="order", entity_key={"order_no": "SO-11"},
                    field="line_item", value={"product": "另一个品", "qty": "1", "price": "4417", "amount": "4417"})
    assert (await bv.current_state(EID, o3))["fields"]["line_item"]["value"]["price"] == "4417"
    await _rec(source="erp:kingdee", source_ref="b6:0", entity_kind="product", entity_key=p2, field="category", value="管制品类")
    assert "4417" not in await _all_outlets(o3, "SO-11", "order")


# ── Y2：员工可见性——哪些字段算钱 ──────────────────────────────────────────────────────
def test_y2_文字类的钱字段归进钱类_口径表() -> None:
    for f in ("stock_value", "amount_due", "receivable_balance", "unit_cost", "subtotal", "discount", "gross_margin",
              "list_price", "custom:单价", "custom:合计金额", "custom:Total", "deal:7:amount"):
        assert pol.is_money_field(f), f
    for f in ("note", "summary", "interaction", "stock_qty", "custom:数量", "custom:备注", "receivable_due", "due_date",
              "price_change", "custom:价格日期", "custom:tax_id", "name", "status", "items", "deal:7:stage"):
        assert not pol.is_money_field(f), f
    for f in ("amount_due", "receivable_balance"):
        assert pol.staff_money_ok(f), f
    for f in ("stock_value", "unit_cost", "subtotal", "discount", "gross_margin", "list_price", "custom:单价", "custom:进价"):
        assert not pol.staff_money_ok(f), f
    assert pol.field_class("amount_due") == "text" and pol.field_class("line_item") == "text", "权威顺序 / 冲突比对的分类不动"
    assert pol.staff_parts("line_item", {"product": "a", "qty": "2", "price": "9", "amount": "18"}, True, "X") == \
        {"product": "a", "qty": "2", "price": "X", "amount": "X"}
    assert pol.staff_parts("quotation", {"total": "56", "items": 3}, False, "X") == {"total": "X", "items": 3}
    q = {"total": "56", "items": 3}
    assert pol.staff_parts("quotation", q, True, "X") is q, "自己负责的客户：报价合计照给"
    assert pol.staff_parts("quotation", {"total": "56", "cost": "40"}, True, "X") == {"total": "56", "cost": "X"}


async def _staff_seed(mem: bs.MemStore) -> tuple[int, dict[str, Any]]:
    k1 = {"lucia_id": "C1", "name": "华康贸易有限公司"}
    cid = await _rec(source="lucia", source_ref="c1", entity_kind="customer", entity_key=k1, field="tier", value="A")
    for f, v in (("receivable_balance", "8803"), ("quotation", {"total": "5607.00", "items": 3}), ("stock_value", "7719"),
                 ("custom:单价", "6613")):
        await _rec(source="erp:kingdee", source_ref=f"x:{f}", entity_kind="customer", entity_key=k1, field=f, value=v)
    for f, v in (("line_item", {"product": "普通品", "qty": "2", "price": "9128", "amount": "18256"}), ("total_amount", "18256")):
        await _rec(source="erp:kingdee", source_ref=f"o:{f}", entity_kind="order",
                   entity_key={"order_no": "SO-1", "customer": k1}, field=f, value=v)
    await _rec(source="erp:kingdee", source_ref="i1", entity_kind="invoice", entity_key={"invoice_no": "INV-1", "customer": k1},
               field="amount_due", value="9907")
    await bv.set_owner(EID, cid, 5, by_uid=1)             # 小李是这位客户的负责人（老板指定）
    return cid, k1


async def test_y2_开关关着_员工看自己客户_行项目单价应收余额报价合计都不出(mem: bs.MemStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FF_BIZVIEW_STAFF_MONEY", "0")
    cid, _k = await _staff_seed(mem)
    r = await api.bizview_entity(cid, "", user=SALES)
    tool = await api.lookup_for(SALES, "华康", "customer", 3650)
    page = await bv.entities(EID, "customer", viewer=SALES)
    orders = await bv.entities(EID, "order", viewer=SALES)
    blob = stable({"ui": r, "tool": tool, "page": page, "orders": orders})
    for bad in ("9128", "18256", "9907", "8803", "5607", "7719", "6613"):
        assert bad not in blob, bad
    tl = {e["field"]: e["value"] for e in r["timeline"]}
    assert tl["line_item"]["product"] == "普通品" and tl["line_item"]["qty"] == "2", "品名 / 数量不是钱·照给"
    assert tl["line_item"]["price"] == bv.BIZ_ONLY and tl["amount_due"] == bv.BIZ_ONLY


async def test_y2_开关开着_负责人看得到应收与报价合计_单价货值照旧不出_老板全看得到(mem: bs.MemStore) -> None:
    cid, _k = await _staff_seed(mem)
    r = await api.bizview_entity(cid, "", user=SALES)
    assert r["can_see_money"] is True
    f = r["state"]["fields"]
    assert f["receivable_balance"]["value"] == "8803" and f["quotation"]["value"]["total"] == "5607.00"
    assert f["stock_value"]["value"] == bv.BIZ_ONLY and f["custom:单价"]["value"] == bv.BIZ_ONLY
    tl = {e["field"]: e["value"] for e in r["timeline"]}
    assert tl["amount_due"] == "9907" and tl["total_amount"] == "18256"
    assert tl["line_item"]["price"] == bv.BIZ_ONLY and tl["line_item"]["amount"] == bv.BIZ_ONLY, "单价不给（行金额 ÷ 数量 = 单价）"
    blob = stable(r)
    for bad in ("9128", "7719", "6613"):
        assert bad not in blob, bad
    boss = stable(await api.bizview_entity(cid, "", user=BOSS))
    for ok in ("9128", "7719", "6613", "8803", "9907"):
        assert ok in boss, f"老板 / 经理不受这条影响：{ok}"


# ── 冲突单展示 ───────────────────────────────────────────────────────────────────────
async def _conflict(ent: int, label: str, values: tuple[str, str]) -> int:
    from poc_pharma.shared import biz_store
    from poc_pharma.shared import bizview_conflicts as bvc
    data = {"entity_id": ent, "entity_kind": "order", "entity_label": label, "field": "paid_amount", "field_label": "已付金额",
            "kind": "money", "verdict": "conflict", "level": "important", "risk": "high", "tags": ["money"],
            "reason": f"两边差 {int(values[1]) - int(values[0])}",
            "claims": biz_store.seal([{"source": "lucia", "value": values[0], "as_of": 1.0},
                                      {"source": "erp:kingdee", "value": values[1], "as_of": 2.0}]),
            "resolution": {"by_uid": 1, "at": "x", "choice": "source", "source": "lucia", "value_shown": values[0], "note": ""}}
    return int(await biz_store.store().insert(bvc.KIND, EID, data, status="open", owner_uid=None, ref=f"e{ent}:paid_amount"))


async def test_r3_冲突单_订单的商品是受管制品_单子里没存商品_各方金额不出(mem: bs.MemStore) -> None:
    from poc_pharma.shared import bizview_conflicts as bvc
    oid = await _rec(source="ecom:shopify", source_ref="o1", entity_kind="order", entity_key={"order_no": "1001"}, field="items",
                     value=[{"name": "管制品A 10mg", "qty": 1}])
    plain = await _rec(source="ecom:shopify", source_ref="o2", entity_kind="order", entity_key={"order_no": "1002"}, field="items",
                       value=[{"name": "普通品", "qty": 1}])
    rx = await _conflict(oid, "订单 1001", ("7128", "7130"))
    ok = await _conflict(plain, "订单 1002", ("8128", "8130"))
    got = {x["id"]: x for x in await bvc.list_for(BOSS)}
    assert "7128" not in stable(got[rx]) and "7130" not in stable(got[rx])
    assert got[rx]["entity_label"] == "订单 1001", "对象名不是价格·照给"
    one = await bvc.get_for(BOSS, rx)
    assert "7128" not in stable(one) and one["resolution"]["value"] != "7128"
    assert [c["value"] for c in got[ok]["claims"]] == ["8128", "8130"], "不沾的单子照常"
    # 名单在单子存下之后才变
    mem.box["names"] = {"管制品A", "普通品"}
    assert "8128" not in stable(await bvc.get_for(BOSS, ok)) and "8130" not in stable(await bvc.get_for(BOSS, ok))
    # 新扫描：读到的断言已经是抹过的 → 不会再把数字封进新单子
    await _rec(source="lucia", source_ref="p1", entity_kind="order", entity_key={"order_no": "1001", "scope": "ecom:shopify"},
               field="paid_amount", value="7128")
    assert all(f["value"] == PH for f in await bv.facts(EID, oid, "paid_amount"))


# ── W3 / W4 / 窗口边界 ───────────────────────────────────────────────────────────────
async def test_w3_后台同步读不到名单_这一轮不写_恢复后照常同步(mem: bs.MemStore) -> None:
    row = {"product_id": "P5", "product_name": "普通品", "category": "日用", "spec": "", "retail_price": "55.00", "ts": 1.7e9}
    mem.box["names"] = None
    assert await src._apply(EID, [src.lucia_price(row)]) == 0 and not mem.state.assertions and not mem.state.digests
    mem.box["names"] = {"管制品A"}
    assert await src._apply(EID, [src.lucia_price(row)]) == 2
    pid = _ents(mem, "product")[0]
    assert (await bv.current_state(EID, pid))["fields"]["retail_price"]["value"] == "55", "不会被永久存成已抹"


async def test_w4_同事工具_名单读不到_文字里的裸数字也抹(mem: bs.MemStore) -> None:
    k = {"lucia_id": "C6", "name": "某客户"}
    await _rec(source="lucia", source_ref="n1", entity_kind="customer", entity_key=k, field="note", value="上次成交 3399 一箱")
    mem.box["names"] = None
    res = await api.lookup_for(BOSS, "某客户", "customer", 3650)
    assert res.get("found") == 1 and "3399" not in stable(res)


async def test_窗口边界_商品断言在时间线窗口之外_金额照样不出(mem: bs.MemStore) -> None:
    """时间线只取最近 N 条：判定依据另取整个实体的非钱字段，不受窗口限制（原来 guard_staff 只看窗口里的）。"""
    k = {"lucia_id": "C7", "name": "华康贸易有限公司"}
    cid = await _rec(source="lucia", source_ref="c", entity_kind="customer", entity_key=k, field="tier", value="A")
    ok = {"order_no": "W1", "customer": k}
    await _rec(source="ecom:shopify", source_ref="w1", entity_kind="order", entity_key=ok, field="items",
               value=[{"name": "管制品A", "qty": 1}])
    for i in range(6):
        await _rec(source="ecom:shopify", source_ref="w1", entity_kind="order", entity_key=ok, field="status", value=f"s{i}")
    await _rec(source="lucia", source_ref="lucia:recon:1", entity_kind="order", entity_key={"order_no": "W1", "scope": "ecom:shopify"},
               field="paid_amount", value="6128")
    tl = await bv.timeline(EID, cid, limit=3)
    assert len(tl) == 3 and all(e["field"] != "items" for e in tl), "商品那条确实在窗口外"
    assert "6128" not in stable(tl)
    await bv.set_owner(EID, cid, 5, by_uid=1)
    assert "6128" not in stable(await api.bizview_entity(cid, "", user=SALES))


def test_读出口都接了同一道_结构锁() -> None:
    for fn in (bv.facts, bv.current_state, bv.timeline, bv.entities):
        s = inspect.getsource(fn)
        assert "_ReadGuard(" in s and "read_names(" in s, fn.__name__
    assert "guard.view(f, hit)" in inspect.getsource(bv._compute_state)
    store = inspect.getsource(bs.PgSession)
    assert "UPDATE bizview_assertions SET value" not in store, "账本只追加：补抹不改写旧值（读出口兜住）"
    from poc_pharma.shared import bizview_conflicts as bvc
    assert "rx_entities(" in inspect.getsource(bvc.list_for) and "rx_entities(" in inspect.getsource(bvc.get_for)


async def test_红线词后来撤掉_同步重判后价格恢复_不被旧的已抹记录卡住(mem: bs.MemStore) -> None:
    """反方向：误加的红线词撤掉 → 下一轮同步（摘要带名单指纹）追加一条没抹的；被取代的那条「已抹」不再让整个产品算受管制。"""
    mem.box["names"] = {"管制品类", "处方类", "某某胶囊", "P9"}
    row = {"product_id": "P9", "product_name": "某某胶囊", "category": "处方类", "spec": "", "retail_price": "8831.00", "ts": 1.7e9}
    await src._apply(EID, [src.lucia_price(row)])
    pid = _ents(mem, "product")[0]
    assert (await bv.current_state(EID, pid))["fields"]["retail_price"]["value"] == PH
    mem.box["names"] = {"管制品类"}
    assert (await bv.current_state(EID, pid))["fields"]["retail_price"]["value"] == PH, "还没重新同步：旧的已抹记录仍在（从严）"
    assert await src._apply(EID, [src.lucia_price(row)]) == 2
    assert (await bv.current_state(EID, pid))["fields"]["retail_price"]["value"] == "8831"


class _FakeConn:
    """只核对新加的三句 SQL：占位符个数与参数个数对得上、都带企业条件、都是只读。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []

    async def fetch(self, sql: str, *args: Any) -> list[Any]:
        self.calls.append((sql, args))
        return []


async def test_存储层新加的查询_只读_带企业条件_参数个数对得上() -> None:
    import re as _re
    conn = _FakeConn()
    s = bs.PgSession(conn)
    await s.ctx_rows(7, [1, 2], 100)
    await s.masked_live(7, [1, 2])
    await s.product_marks(7, 100)
    assert len(conn.calls) == 5
    for sql, args in conn.calls:
        n = max(int(x) for x in _re.findall(r"\$(\d+)", sql))
        assert n == len(args), sql
        assert sql.lstrip().upper().startswith("SELECT") and "enterprise_id=$1" in sql and args[0] == 7, sql
        assert not _re.search(r"\b(UPDATE|DELETE|INSERT)\b", sql, _re.I), sql


async def test_w1_w2_自定义数字字段与只给编号的线索_存的时候没抹_读出口兜住(mem: bs.MemStore) -> None:
    """审计记录项：文字类字段的数字值（custom:单价 = 128）存的时候不抹；线索只给编号不给名字时判定上下文为空。读出口都兜住。"""
    pk = {"lucia_id": "RX001", "name": "管制品A", "category": "管制品类"}
    pid = await _rec(source="lucia", source_ref="p", entity_kind="product", entity_key=pk, field="category", value="管制品类")
    await _rec(source="erp:kingdee", source_ref="b1:0", entity_kind="product", entity_key={"lucia_id": "RX001"},
               field="cost", value="4040")                                  # 只给编号：存的时候上下文为空 → 没抹
    await _rec(source="erp:kingdee", source_ref="b1:1", entity_kind="product", entity_key={"lucia_id": "RX001"},
               field="custom:单价", value=5128)                             # 文字类 + 数字值：存的时候不抹
    raw = {a["field"]: a for a in mem.state.assertions.values()}
    assert raw["cost"]["value_json"] == '"4040"' and raw["custom:单价"]["value_json"] == "5128"
    blob = await _all_outlets(pid, "管制品A", "product")
    assert "4040" not in blob and "5128" not in blob
    # 只按进销存自己的编号记的另一个实体（没有名字）：编号就在宽名单里
    other = await _rec(source="erp:kingdee", source_ref="b2:0", entity_kind="product", entity_key={"product_code": "RX001"},
                       field="retail_price", value="6128")
    assert "6128" not in await _all_outlets(other, "RX001", "product")


async def test_y1_备注里顺口提到受管制品_不把这个品的名字也变成受管制名_它自己照样从严(mem: bs.MemStore) -> None:
    pk = {"product_code": "N10", "name": "普通敷料"}
    pid = await _rec(source="erp:kingdee", source_ref="n:0", entity_kind="product", entity_key=pk, field="category", value="耗材")
    await _rec(source="erp:kingdee", source_ref="n:1", entity_kind="product", entity_key=pk, field="note", value="常与管制品A 搭配出库")
    await _rec(source="erp:kingdee", source_ref="n:2", entity_kind="product", entity_key=pk, field="list_price", value="3391")
    oid = await _rec(source="erp:kingdee", source_ref="n:3", entity_kind="order", entity_key={"order_no": "SO-20"}, field="line_item",
                     value={"product": "普通敷料", "qty": "1", "price": "3391", "amount": "3391"})
    assert "普通敷料" not in (await bv.read_names(EID) or set())
    assert (await bv.current_state(EID, oid))["fields"]["line_item"]["value"]["price"] == "3391", "别的订单不受牵连"
    assert (await bv.current_state(EID, pid))["fields"]["list_price"]["value"] == PH, "这个品自己的页上提到了受管制品：从严"
