# ruff: noqa: N802
"""复查后的补修 R1：读出口价格红线复核的性能——只省重复的活，判定一条不少。

复查量到：批量读每个实体的存储调用翻倍（一页 300 张订单 1201 → 2403 次）、名单两万个名字时一页多花 1 秒多、抹一段文字 12 毫秒。
修后（都只在「一次读」之内有效·不跨请求、不跨名单版本）：
  · 调用方已经取到的家族 / 实体行不重复查；一页 / 一段时间线的编号与归属合成两句取；
  · 一段文字含不含名单上的名字：结论按文字记着；名单按首字分组，只比首字在文字里出现过的名字（结论与逐个比完全相同）；
  · 抹数字的函数一次读只建一次。
这里锁三件事：① 结论与 compute_guard 的原函数逐段对拍相同；② 批量读与逐个读结果一致；③ 存储调用次数不再随实体数翻倍。
"""
from __future__ import annotations

import collections
import inspect
import random
from typing import Any

import pytest

from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_store as bs
from poc_pharma.shared import compute_guard
from poc_pharma.tests.unit._stable import stable

EID = 9
BOSS = {"user_id": 1, "enterprise_id": EID, "role": "boss", "name": "王总"}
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


def _guard(names: set[str] | None) -> Any:
    return bv._ReadGuard(None, EID, names)


# ── ① 与原函数对拍 ────────────────────────────────────────────────────────────────
def test_含不含名单上的名字_与原函数逐段对拍_随机两千组() -> None:
    rnd = random.Random(1375)
    alphabet = "管制品类某胶囊注射液普通敷料ABab019-_ 麻醉科市一医院×"
    for _ in range(2000):
        names = {"".join(rnd.choice(alphabet) for _ in range(rnd.randint(1, 5))) for _ in range(rnd.randint(0, 12))}
        texts = ["".join(rnd.choice(alphabet) for _ in range(rnd.randint(0, 14))) for _ in range(rnd.randint(0, 6))]
        g = _guard(names)
        assert g.any_rx(texts) == compute_guard.any_rx(texts, names), (names, texts)
        assert g.any_rx(texts) == compute_guard.any_rx(texts, names), "第二次（走记着的结论）也一样"
        for t in texts:
            assert g._has(t) == compute_guard.has_rx(t, names) if t else True, (names, t)


def test_含不含名单上的名字_边界() -> None:
    assert _guard(None).any_rx(["管制品A"]) is False and compute_guard.any_rx(["管制品A"], None) is False
    assert _guard(set()).any_rx(["管制品A"]) is False
    assert _guard({"管制品A"}).any_rx(["", None, 7, "含 管制品A 的一段"]) is True          # type: ignore[list-item]
    assert _guard({"管制品A"}).any_rx(["", None, 7]) is False                             # type: ignore[list-item]
    long = "很长的备注" * 100 + "管制品A"
    assert _guard({"管制品A"}).any_rx([long]) is True, "长文字不记结论、照样判"
    weird = {"", "管制品A"}                                                               # 名单里有空串（不该有）：与原函数同口径
    assert _guard(weird).any_rx(["随便"]) == compute_guard.any_rx(["随便"], weird) is True


def test_抹数字_与原函数逐段对拍_函数只建一次(monkeypatch: pytest.MonkeyPatch) -> None:
    names = {"管制品A", "维生素B12", "RX001", "某药00007"}
    texts = ["批发价 7131 元", "管制品A 10mg×10 每盒7128元", "维生素B12 500 片 ¥35.5", "RX001 库存 12，A12 货架 3 层", "", "没有数字",
             "联系 13800000000，2026-11-01 送达", "price128 SKU12 H001", "某药00007 10mg×10 批发价 7,131.50 元"]
    assert PH == bv.PH
    for ns in (names, set(), None):
        g = _guard(ns)
        for t in texts:
            assert g.mask(t) == compute_guard.mask_price(t, ns), (ns, t)
    built = {"n": 0}
    orig = compute_guard._num_masker

    def _count(n: Any, ph: str) -> Any:
        built["n"] += 1
        return orig(n, ph)
    monkeypatch.setattr(compute_guard, "_num_masker", _count)
    g = _guard(names)
    for t in texts * 5:
        g.mask(t)
    assert built["n"] == 1
    tree = {"note": "批发价 7131 元", "items": [{"product": "管制品A 10mg", "remark": "每盒 88"}]}
    assert bv._mask_tree(tree, names, True, mask=g.mask) == bv._mask_tree(tree, names, True)


# ── ② 批量读与逐个读一致 ───────────────────────────────────────────────────────────
async def _seed(n: int = 12) -> None:
    rx = {"lucia_id": "RX001", "name": "管制品A", "category": "管制品类"}
    await bv.record_assertion(EID, source="lucia", source_ref="p", entity_kind="product", entity_key=rx,
                              field="category", value="管制品类")
    cust = {"lucia_id": "C1", "name": "华康贸易"}
    for i in range(n):
        k: dict[str, Any] = {"order_no": f"SO-{i:03d}", "customer": cust}
        product = "管制品A" if i % 4 == 0 else f"普通品{i % 3}"
        if i % 4 == 1:
            k["product"] = rx                                  # 线索里不带品名、只挂着归属到受管制产品
        rows = (("line_item", {"product": product, "qty": "2", "price": str(7100 + i), "amount": str(14200 + i)}),
                ("total_amount", str(14200 + i)), ("status", "已发货"), ("note", f"第 {i} 单，尾款 {9100 + i}"))
        for f, v in rows:
            await bv.record_assertion(EID, source="erp:kingdee", source_ref=f"o:{i}:{f}", entity_kind="order",
                                      entity_key=k, field=f, value=v)


async def test_批量读_逐个读_时间线_结果一致(mem: bs.MemStore) -> None:
    await _seed()
    page = await bv.entities(EID, "order", viewer=BOSS, limit=500)
    assert len(page["items"]) == 12
    cid = next(e["id"] for e in mem.state.entities.values() if e["kind"] == "customer")
    tl = await bv.timeline(EID, cid, limit=1000)
    by_ent: dict[int, dict[str, Any]] = collections.defaultdict(dict)
    for ev in tl:
        by_ent[ev["entity_id"]].setdefault(ev["field"], ev["value"])
    for it in page["items"]:
        i = int(it["names"][0].split("-")[1])
        one = await bv.current_state(EID, it["entity_id"])
        cur = {k: v["value"] for k, v in it["current"].items()}
        assert cur == {k: v["value"] for k, v in one["fields"].items()}, "批量取 = 逐个取"
        assert by_ent[it["entity_id"]] == cur, "时间线里这张订单的各条 = 当前值"
        facts = {f["field"]: f["value"] for f in await bv.facts(EID, it["entity_id"])}
        assert facts == cur
        hit = i % 4 in (0, 1)                                  # 品名命中 / 归属到受管制产品
        assert (cur["total_amount"] == PH) is hit and (str(7100 + i) not in stable(cur)) is hit, (i, cur)
        assert (str(9100 + i) not in stable(cur)) is hit
    assert await bv.restricted_entities(EID, [it["entity_id"] for it in page["items"]]) == {
        it["entity_id"] for it in page["items"] if int(it["names"][0].split("-")[1]) % 4 in (0, 1)}


async def test_记着的结论只在一次读之内_名单一变下一次读就按新名单(mem: bs.MemStore) -> None:
    await _seed(4)
    oid = next(e["id"] for e in mem.state.entities.values() if e["kind"] == "order" and e["display_name"] == "订单 SO-002")
    assert (await bv.current_state(EID, oid))["fields"]["total_amount"]["value"] == "14202"
    mem.box["names"] = {"管制品A", "管制品类", "RX001", "普通品2"}                # type: ignore[attr-defined]
    assert (await bv.current_state(EID, oid))["fields"]["total_amount"]["value"] == PH
    page = await bv.entities(EID, "order", viewer=BOSS)
    assert next(it for it in page["items"] if it["entity_id"] == oid)["current"]["total_amount"]["value"] == PH
    mem.box["names"] = None                                                       # type: ignore[attr-defined]
    assert "142" not in stable(await bv.entities(EID, "order", viewer=BOSS)), "名单读不到：全部从严"
    src = inspect.getsource(bv)
    assert src.count("_ReadGuard(s, e, ") == 5, "五个读入口各自新建一个（不放在模块级、不跨请求共用）"
    for name in ("_txt", "_masker", "_by_first", "_keys", "_rels", "_ent"):
        assert f"self.{name}" in inspect.getsource(bv._ReadGuard.__init__), name


# ── ③ 存储调用次数 ────────────────────────────────────────────────────────────────
def _count(monkeypatch: pytest.MonkeyPatch) -> collections.Counter[str]:
    calls: collections.Counter[str] = collections.Counter()
    for name in ("family", "assertions", "get_entity", "keys_of", "parents", "root", "ctx_rows", "masked_live",
                 "product_marks", "page", "children"):
        orig = getattr(bs.MemSession, name)

        def mk(name: str, orig: Any) -> Any:
            async def w(self: Any, *a: Any, **k: Any) -> Any:
                calls[name] += 1
                return await orig(self, *a, **k)
            return w
        monkeypatch.setattr(bs.MemSession, name, mk(name, orig))
    return calls


async def test_一页订单_每张两次存储调用_编号与归属整页各一句(mem: bs.MemStore, monkeypatch: pytest.MonkeyPatch) -> None:
    n = 40
    for i in range(n):
        k = {"order_no": f"SO-{i:03d}", "customer": {"lucia_id": f"C{i % 5}", "name": f"客户{i % 5}"}}
        for f, v in (("total_amount", "70"), ("status", "已发货")):
            await bv.record_assertion(EID, source="erp:kingdee", source_ref=f"o:{i}:{f}", entity_kind="order",
                                      entity_key=k, field=f, value=v)
    calls = _count(monkeypatch)
    page = await bv.entities(EID, "order", limit=500)
    assert len(page["items"]) == n
    assert calls["family"] == n and calls["assertions"] == n, dict(calls)
    assert calls["keys_of"] == 1 and calls["parents"] == 1 and calls["get_entity"] == 0, dict(calls)
    assert sum(calls.values()) <= 2 * n + 6, dict(calls)          # 修前是每张 8 次
    assert all(it["current"]["total_amount"]["value"] == "70" for it in page["items"])


async def test_客户时间线_下级订单的家族与实体行不重复查(mem: bs.MemStore, monkeypatch: pytest.MonkeyPatch) -> None:
    n = 30
    k1 = {"lucia_id": "C1", "name": "华康贸易"}
    a = await bv.record_assertion(EID, source="lucia", source_ref="c1", entity_kind="customer", entity_key=k1,
                                  field="tier", value="A")
    assert a is not None
    cid = mem.state.assertions[a]["entity_id"]
    for i in range(n):
        for f, v in (("total_amount", "70"), ("status", "已发货")):
            await bv.record_assertion(EID, source="erp:kingdee", source_ref=f"o:{i}:{f}", entity_kind="order",
                                      entity_key={"order_no": f"SO-{i:03d}", "customer": k1}, field=f, value=v)
    calls = _count(monkeypatch)
    tl = await bv.timeline(EID, cid, limit=1000)
    assert len(tl) == 2 * n + 1
    assert calls["family"] == n + 1 and calls["get_entity"] == n + 1 and calls["keys_of"] == 1 and calls["parents"] == 1, dict(calls)
    assert calls["masked_live"] == n, "客户自己不查「已抹记录」（那一条不用在客户 / 项目上）"
    assert sum(calls.values()) <= 5 * n + 12, dict(calls)         # 修前约每个下级实体 9 次
