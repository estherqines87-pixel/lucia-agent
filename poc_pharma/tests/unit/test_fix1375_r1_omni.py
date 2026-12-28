# ruff: noqa: N802
"""复查后的补修 R1：全渠道业务事件里的金额（收款对账的回款 / 电商订单状态 / 报价单 / 合同）。

复查查出：这四种事件写进业务全景时，值里只有金额和商品「件数」，商品名只在存的那一刻当判定上下文用、没存；回款事件还按银行流水
来源归户，落在**另一个**同号订单实体上。于是「名单后来才变」或「受管制品只在进销存里维护」时，读出口「按此刻名单再判」拿不到线索，
老板 / 经理的界面、批量取、问数据里金额照出。
修后：
  · omni_link.event 把商品名（只有品名·不带价格）留在凭证 `items` 里——读出口现有逻辑（每条断言自己的值 + 凭证文字）就判得到；
    放不下 → 标 `items_cut`、读出口按命中处理；凭证解不开 → 也按命中处理（读不到从严）；
  · 回款事件的订单线索按来源归对实体：电商订单 → 电商平台那个实体；Lucia 自己的订单 → 系统编号那个实体；人工改配同理。
每条都有对照：不沾受管制品的订单金额照常给（防修过头）。
"""
from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest

from poc_pharma import bizview_api as api
from poc_pharma.shared import bizdata, compute_guard, omni_events, omni_link, recon
from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_sources as src
from poc_pharma.shared import bizview_store as bs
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
    # 全渠道：开着、内存库、没有缓存库（进程内去重）
    monkeypatch.setattr(omni_link, "active", lambda eid: True)
    monkeypatch.setenv("OMNI_STORE", "memory")
    monkeypatch.setattr(omni_link, "_MEM", omni_link._Mem())

    async def _no_redis() -> Any:
        raise RuntimeError("no redis in unit tests")
    monkeypatch.setattr(omni_link, "_redis", _no_redis)
    omni_link._MEM_ONCE.clear()

    async def _txn_ids(eid: int, source: str, keys: list[str]) -> dict[str, int]:
        return {k: i + 100 for i, k in enumerate(keys)}
    monkeypatch.setattr(omni_events, "_txn_ids", _txn_ids)

    async def _ecom_ids(eid: int, platform: str, nos: list[str]) -> dict[str, int]:
        return {n: 500 + i for i, n in enumerate(nos)}
    monkeypatch.setattr(omni_events, "_ecom_ids", _ecom_ids)
    store.box = box          # type: ignore[attr-defined]
    yield store
    bv.use_postgres()
    biz_store.use_postgres()
    field_crypto._reset_for_test()


def _orders(mem: bs.MemStore) -> list[dict[str, Any]]:
    return [e for e in mem.state.entities.values() if e["kind"] == "order" and not e.get("merged_into")]


def _ecom(name: str, no: str = "1001", amount: float = 7128) -> Any:
    return src.ecom_order({"platform": "shopify", "order_no": no, "status": "paid", "amount": amount, "currency": "CNY",
                           "items": [{"name": name, "qty": 1}], "created": 1.7e9, "upd": 1.7e9})


async def _recon(name: str, no: str = "1001", amount: str = "7128.00") -> int:
    """照收款对账导入的真实调用（channels/recon_api → omni_events.recon_import）。"""
    txns = [recon.Txn(key="t1", time=1.7e9, amount=Decimal(amount), counterparty="张三", memo="")]
    results = [{"key": "t1", "status": "matched", "rule": "amount_date", "order_ref": f"ecom:shopify:{no}"}]
    orders = [{"ref": f"ecom:shopify:{no}", "no": no, "items": json.dumps([{"name": name, "qty": 1}], ensure_ascii=False)}]
    return await omni_events.recon_import(EID, "wechat", txns, results, orders, by_uid=2)


async def _every_outlet(mem: bs.MemStore) -> str:
    """所有订单 / 客户实体走一遍读出口（经理界面 + 老板批量取 + 问数据数据集的行 + 断言 + 时间线），拼成一段文字。"""
    out: list[Any] = []
    for e in list(mem.state.entities.values()):
        if e.get("merged_into"):
            continue
        r = await api.bizview_entity(e["id"], "", user=MGR)
        out += [r["state"], r["timeline"], await bv.facts(EID, e["id"]), await bv.timeline(EID, e["id"])]
    names = await bv.read_names(EID)
    for kind in ("order", "customer"):
        page = await bv.entities(EID, kind, viewer=BOSS)
        out += [page, [bizdata._row(it, {}, {}, set(names or ()))[0] for it in page["items"]]]
    return stable(out)


# ── 回款 ────────────────────────────────────────────────────────────────────────
async def test_回款_名单后来才变_落在电商订单那个实体上_金额不出(mem: bs.MemStore) -> None:
    x = _ecom("某某胶囊 10mg")
    await src._apply(EID, [x])
    assert await _recon("某某胶囊 10mg") == 1
    before = await _every_outlet(mem)
    assert "7128" in before, "对照：名单变之前它是普通品，回款金额照常给"
    mem.box["names"] = {"管制品类", "某某胶囊", "P9"}          # type: ignore[attr-defined]  # 老板把它列进红线
    await src._apply(EID, [x])                                  # 下一轮后台同步
    assert len(_orders(mem)) == 1, "回款落在电商订单那个实体上，不再另起一个同号订单"
    after = await _every_outlet(mem)
    assert "7128" not in after and PH in after
    assert "某某胶囊" in after, "品名照常给"


async def test_回款_后台同步没跑到的地方_只有事件_名单后来才变也不出(mem: bs.MemStore) -> None:
    """中央多租户栈上后台同步不扫：订单实体上没有 items 字段，只有这条事件自己凭证里的商品名。"""
    assert await _recon("某某胶囊 10mg") == 1
    assert "7128" in await _every_outlet(mem)
    mem.box["names"] = {"管制品类", "某某胶囊"}                 # type: ignore[attr-defined]
    after = await _every_outlet(mem)
    assert "7128" not in after and PH in after


async def test_回款_受管制品只在进销存里维护_不需要名单变化(mem: bs.MemStore) -> None:
    mem.box["names"] = {"管制品类", "麻醉类"}                   # type: ignore[attr-defined]
    for f, v in (("name", "某注射液"), ("category", "麻醉类")):
        await bv.record_assertion(EID, source="erp:kingdee", source_ref=f"erp_batch:1:products:{f}", entity_kind="product",
                                  entity_key={"product_code": "K77", "name": "某注射液"}, field=f, value=v)
    assert "某注射液" in (await bv.read_names(EID) or set())
    await src._apply(EID, [_ecom("某注射液 2ml")])
    assert await _recon("某注射液 2ml") == 1
    assert len(_orders(mem)) == 1
    assert "7128" not in await _every_outlet(mem)


async def test_回款_Lucia自己的订单_落在系统编号那个实体上_普通订单金额照常(mem: bs.MemStore) -> None:
    """不是电商来的回款（对账里的 `orders:<订单号>`）：归到后台同步建的那个 Lucia 订单实体，不另起一个按银行来源归户的同号订单。"""
    await src._apply(EID, [src.lucia_order({"order_id": "SO-1", "customer_id": "C1", "customer_name": "华康贸易",
                                            "total_amount": 900, "status": "paid", "ts": 1.7e9})])
    txns = [recon.Txn(key="t1", time=1.7e9, amount=Decimal("900.00"), counterparty="华康", memo="SO-1")]
    results = [{"key": "t1", "status": "matched", "rule": "ref", "order_ref": "orders:SO-1"}]
    assert await omni_events.recon_import(EID, "bank", txns, results, [{"ref": "orders:SO-1", "no": "SO-1"}]) == 1
    (o,) = _orders(mem)
    st = await bv.current_state(EID, o["id"])
    assert st["fields"]["payment"]["value"] == {"status": "matched", "rule": "ref", "amount": "900.00"}
    assert st["fields"]["total_amount"]["value"] == "900"
    keys = {(k["key_type"], k["key_value"]) for k in mem.state.links if k["entity_id"] == o["id"]}
    assert keys == {("lucia_id", "SO-1")}, "没有往这个订单上多挂一个按银行来源归户的订单号"


async def test_回款_人工改配_也落在同一个订单上_不新建没名字的订单(mem: bs.MemStore) -> None:
    await src._apply(EID, [_ecom("普通敷料", no="2002", amount=66)])
    await omni_events.recon_manual(EID, 7, "ecom:shopify:2002", by_uid=2)
    await omni_events.recon_manual(EID, 8, "ecom:shopify:2002", by_uid=2)
    (o,) = _orders(mem)
    assert (await bv.current_state(EID, o["id"]))["fields"]["payment"]["value"] == {"status": "matched", "rule": "manual"}
    await omni_events.recon_manual(EID, 9, "看不懂的引用", by_uid=2)          # 认不出的形状：不记（原来会新建一个没名字的订单）
    assert len(_orders(mem)) == 1


def test_订单引用换线索_两种形状与认不出的() -> None:
    assert omni_events._order_key("orders:SO-1") == {"lucia_id": "SO-1"}
    assert omni_events._order_key("ecom:shopify:A:1") == {"order_no": "A:1", "scope": "ecom:shopify"}
    for bad in ("", "orders:", "ecom:shopify", "ecom:坏 平台:1", "erp:1", None):
        assert omni_events._order_key(bad) == {}                             # type: ignore[arg-type]


# ── 电商订单状态 / 报价单 / 合同 ─────────────────────────────────────────────────────
async def test_订单状态_报价单_合同_名单后来才变_金额不出(mem: bs.MemStore) -> None:
    orders = [{"order_no": "1001", "status": "paid", "amount": 7128.0, "currency": "CNY", "items": [{"name": "某某胶囊 10mg"}]}]
    assert await omni_events.ecom_status(EID, "shopify", orders) == 1
    for kind, total in (("quotation", 7129.0), ("contract", 7130.0)):
        await omni_events.document(kind, customer_id="C1", customer_name="华康贸易", total=total, items=["某某胶囊 10mg"],
                                   valid_until="2026-12-01", uid=2, eid=EID)
    before = await _every_outlet(mem)
    assert all(n in before for n in ("7128", "7129", "7130")), "对照：名单变之前照常给"
    mem.box["names"] = {"管制品类", "某某胶囊"}                 # type: ignore[attr-defined]
    after = await _every_outlet(mem)
    assert not any(n in after for n in ("7128", "7129", "7130")) and PH in after


async def test_对照_不沾受管制品的事件_名单怎么变都照常给(mem: bs.MemStore) -> None:
    await src._apply(EID, [_ecom("普通敷料", no="2002", amount=66)])
    assert await _recon("普通敷料", no="2002", amount="66.00") == 1
    await omni_events.ecom_status(EID, "shopify", [{"order_no": "2002", "status": "paid", "amount": 66.0,
                                                    "items": [{"name": "普通敷料"}]}])
    await omni_events.document("quotation", customer_id="C1", customer_name="华康贸易", total=345.0, items=["普通敷料"],
                               uid=2, eid=EID)
    mem.box["names"] = {"管制品类", "某某胶囊"}                 # type: ignore[attr-defined]
    (o,) = _orders(mem)
    st = await bv.current_state(EID, o["id"])
    assert st["fields"]["payment"]["value"] == {"status": "matched", "rule": "amount_date", "amount": "66.00"}
    assert st["fields"]["order_status"]["value"]["amount"] == "66.00" and st["fields"]["total_amount"]["value"] == "66"
    assert not st["fields"]["payment"]["masked"]
    assert "345.00" in await _every_outlet(mem)


# ── 凭证里留的是什么 ───────────────────────────────────────────────────────────────
async def test_凭证里只留品名_不多存一份价格_没有商品名时凭证原样(mem: bs.MemStore) -> None:
    await _recon("某某胶囊 10mg")
    (o,) = _orders(mem)
    (f,) = await bv.facts(EID, o["id"], "payment")
    assert f["evidence"] == {"items": ["某某胶囊 10mg"]}
    assert "7128" not in stable(f["evidence"])
    assert omni_link._with_items(None, []) is None and omni_link._with_items({"a": 1}, ["", " "]) == {"a": 1}
    assert omni_link._with_items({"items": ["调用方自己放的"]}, ["别的"]) == {"items": ["调用方自己放的"]}
    # 界面只给白名单里的凭证键：商品名这一栏不外显（判定用）
    r = await api.bizview_entity(o["id"], "", user=MGR)
    assert all("items" not in (t.get("evidence") or {}) for t in r["timeline"])


async def test_商品太多放不全_按命中处理(mem: bs.MemStore) -> None:
    """第 51 个才是后来变成受管制的那一个：凭证里放不下它 → 标 items_cut → 读出口不知道这单有没有它 = 从严。"""
    names = [f"普通品{i:02d}" for i in range(50)] + ["某某胶囊 10mg"]
    ev = omni_link._with_items(None, names)
    assert ev is not None and len(ev["items"]) == 50 and ev["items_cut"] is True
    long = omni_link._with_items(None, ["长" * 300])
    assert long is not None and long["items_cut"] is True and len(long["items"][0]) == 200
    await omni_link.event(EID, entity_kind="order", entity_key={"order_no": "3003"}, field="order_status",
                          value={"status": "paid", "items": 51, "amount": "7128.00"}, source="ecom:shopify",
                          source_ref="ecom:9:paid", money_context=names, currency="CNY")
    assert "7128" not in await _every_outlet(mem), "线索没放全：名单没变也不出（从严）"


async def test_凭证解不开_按命中处理(mem: bs.MemStore, monkeypatch: pytest.MonkeyPatch) -> None:
    from cryptography.fernet import Fernet

    from poc_pharma.shared import field_crypto
    await _recon("某某胶囊 10mg")
    assert "7128" in await _every_outlet(mem)
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())       # 换了钥匙：凭证解不开，商品名线索读不到
    field_crypto._reset_for_test()
    (o,) = _orders(mem)
    (f,) = await bv.facts(EID, o["id"], "payment")
    assert f["evidence"] == {"unreadable": True}
    assert "7128" not in await _every_outlet(mem)


async def test_没有凭证的断言不受影响_逐字节原样(mem: bs.MemStore) -> None:
    a = await bv.record_assertion(EID, source="erp:kingdee", source_ref="o:1", entity_kind="order",
                                  entity_key={"order_no": "SO-9"}, field="total_amount", value="900")
    assert a is not None
    oid = mem.state.assertions[a]["entity_id"]
    (f,) = await bv.facts(EID, oid)
    assert f["evidence"] == {} and f["value"] == "900" and f["masked"] is False
