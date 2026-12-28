# ruff: noqa: N802
"""复查后的补修 R1· / ：读出口复核自己带来的两处「不从严 / 不稳」。

派生名单（「业务全景自己知道的受管制品」）取产品资料的三句 SQL 各 LIMIT 100000、截断了不知道——取不全时漏掉的受管制品认
     不出来（放松方向）。修后：只取判定用得上的字段（基本信息 + 自定义列）；每句多取 1 行，超了 = 没取全 → 按「名单读
     不到」从严。读入口先进库会话（占一条连接）再去读宽名单（它向同一个连接池再借一条）——并发到连接池大小会全部卡死、
     没有超时。修后：进会话之前先把宽名单读好再传进去；同类的几处（批量取里员工那一道、搜索里读设置、写断言后通知冲突
     识别）一并改成「不占着连接再借连接」。锁：连接池容量 N 时 N 个并发不卡死。
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import re
from typing import Any

import pytest

from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_sources as src
from poc_pharma.shared import bizview_store as bs
from poc_pharma.shared import compute_guard
from poc_pharma.tests.unit._stable import stable

EID = 9
BOSS = {"user_id": 1, "enterprise_id": EID, "role": "boss", "name": "王总"}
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
    box: dict[str, Any] = {"names": {"管制品类", "麻醉类"}}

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


async def _erp_product(code: str, name: str, cat: str) -> None:
    for f, v in (("name", name), ("category", cat), ("unit", "盒"), ("note", f"{name} 的进货备注，写了很多字")):
        await bv.record_assertion(EID, source="erp:kingdee", source_ref=f"p:{code}:{f}", entity_kind="product",
                                  entity_key={"product_code": code, "name": name}, field=f, value=v)


async def _order_with(product: str) -> int:
    a = await bv.record_assertion(EID, source="erp:kingdee", source_ref=f"o:{product}", entity_kind="order",
                                  entity_key={"order_no": f"SO-{product}"}, field="line_item",
                                  value={"product": product, "qty": "2", "price": "7128", "amount": "14256"})
    assert a is not None
    return int(bv._store.state.assertions[a]["entity_id"])


# ── 派生名单取不全 → 从严 ─────────────────────────────────────────────────────────
async def test_y2_派生名单取不全_按名单读不到处理_不用半份(mem: bs.MemStore, monkeypatch: pytest.MonkeyPatch) -> None:
    for i in range(8):
        await _erp_product(f"N{i:03d}", f"普通品{i:03d}", "普通")
    await _erp_product("K77", "某注射液", "麻醉类")             # 最后才导入的受管制品（只在进销存里·宽名单不认它的名字）
    rx, ok = await _order_with("某注射液"), await _order_with("普通品001")
    full = await bv.current_state(EID, rx)
    assert "7128" not in stable(full) and "某注射液" in (await bv.read_names(EID) or set()), "取全时认得出"
    assert "7128" in stable(await bv.current_state(EID, ok)), "对照：取全时普通订单照常给"
    monkeypatch.setattr(bv, "_MARKS_LIMIT", 5)                  # 产品 9 个 > 上限 5：三句里至少一句没取全
    bv._DERIVED.clear()
    assert await bv.read_names(EID) is None, "没取全 = 名单读不到（不是悄悄用半份）"
    for oid in (rx, ok):
        blob = stable([await bv.current_state(EID, oid), await bv.facts(EID, oid), await bv.timeline(EID, oid)])
        assert "7128" not in blob and "14256" not in blob and PH in blob
    assert "7128" not in stable(await bv.entities(EID, "order", viewer=BOSS))
    assert await bv.restricted_entities(EID, [rx, ok]) == {rx, ok}


async def test_y2_没取全的结论记一段时间_不每次读都重新去取(mem: bs.MemStore, monkeypatch: pytest.MonkeyPatch) -> None:
    for i in range(8):
        await _erp_product(f"N{i:03d}", f"普通品{i:03d}", "普通")
    calls = {"n": 0}
    orig = bs.MemSession.product_marks

    async def _count(self: Any, *a: Any, **k: Any) -> Any:
        calls["n"] += 1
        return await orig(self, *a, **k)
    monkeypatch.setattr(bs.MemSession, "product_marks", _count)
    monkeypatch.setattr(bv, "_MARKS_LIMIT", 5)
    bv._DERIVED.clear()
    for _ in range(4):
        assert await bv.read_names(EID) is None
    assert calls["n"] == 1
    monkeypatch.setattr(bv, "_MARKS_LIMIT", 100_000)
    bv._DERIVED.clear()                                         # 缓存过期 / 产品有新记录之后：重新取，取全了就恢复
    assert await bv.read_names(EID) == {"管制品类", "麻醉类"}


async def test_y2_只取判定用得上的字段_备注这类不取(mem: bs.MemStore) -> None:
    await _erp_product("K77", "某注射液", "麻醉类")
    await bv.record_assertion(EID, source="erp:kingdee", source_ref="p:K77:c", entity_kind="product",
                              entity_key={"product_code": "K77"}, field="custom:管理类别", value="二类")
    async with bv._store.session() as s:
        every = await s.product_marks(EID, 100)
        need = await s.product_marks(EID, 100, bv._MARK_FIELDS)
    fields = lambda rows: {r["field"] for r in rows if not str(r["field"]).startswith("__")}  # noqa: E731
    assert "note" in fields(every) and fields(need) == {"name", "category", "unit", "custom:管理类别"}
    assert {"name", "category", "spec", "unit"} <= set(bv._MARK_FIELDS) and "note" not in bv._MARK_FIELDS
    assert all(bv.pol.field_class(f) == "identity" for f in bv._MARK_FIELDS)
    async with bv._store.session() as s:
        with pytest.raises(bs.TooManyError):
            await s.product_marks(EID, 2, bv._MARK_FIELDS)       # 4 条带文字的基本信息 > 2
    assert "product_marks" in inspect.getsource(bv._derived_names) and "_MARK_FIELDS" in inspect.getsource(bv._derived_names)


class _FakeConn:
    def __init__(self, rows: int = 0) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self.rows = rows

    async def fetch(self, sql: str, *args: Any) -> list[Any]:
        self.calls.append((sql, args))
        if "bizview_entities WHERE" in sql and "JOIN" not in sql:
            return [{"id": i + 1, "display_name": f"品{i}", "merged_into": None} for i in range(self.rows)]
        return []


async def test_y2_真库三句_多取一行_超了就抛_参数个数对得上() -> None:
    conn = _FakeConn()
    await bs.PgSession(conn).product_marks(7, 100, ["name", "category"])
    assert len(conn.calls) == 3
    for sql, args in conn.calls:
        n = max(int(x) for x in re.findall(r"\$(\d+)", sql))
        assert n == len(args) and args[0] == 7 and args[-1] == 101, sql      # LIMIT = 上限 + 1
        assert sql.lstrip().upper().startswith("SELECT") and "enterprise_id=$1" in sql
        assert not re.search(r"\b(UPDATE|DELETE|INSERT)\b", sql, re.I), sql
    third = conn.calls[2]
    assert "a.field = ANY($3::text[])" in third[0] and "custom:%" in third[0] and third[1][2] == ["name", "category"]
    await bs.PgSession(_FakeConn(100)).product_marks(7, 100)                 # 正好等于上限：取全了
    with pytest.raises(bs.TooManyError):
        await bs.PgSession(_FakeConn(101)).product_marks(7, 100)


# ── 不占着连接再借连接 ────────────────────────────────────────────────────────────
N = 3          # 模拟连接池大小（真库默认 20）


@pytest.fixture
def pool(mem: bs.MemStore, monkeypatch: pytest.MonkeyPatch) -> asyncio.Semaphore:
    """一个容量 N 的信号量同时套在「库会话」「读宽名单」「通知冲突识别」上 = 它们向同一个连接池借连接。
    进会话后先歇一下（真库上头几句查询各是一次网络往返）：保证 N 个并发都先占到一条，再看有没有人去借第二条。"""
    sem = asyncio.Semaphore(N)
    orig_session = mem.session

    @contextlib.asynccontextmanager
    async def _session() -> Any:
        async with sem:
            async with orig_session() as s:
                await asyncio.sleep(0.01)
                yield s
    monkeypatch.setattr(mem, "session", _session)

    async def _names() -> set[str] | None:          # compute_guard.restricted_names → db_client.get_connection()
        async with sem:
            await asyncio.sleep(0)
            return {"管制品A", "管制品类"}
    monkeypatch.setattr(bv, "_rx_names", _names)
    monkeypatch.setattr(compute_guard, "restricted_names", _names)

    async def _note(eid: int, entity_id: int, field: str) -> None:      # bizview_conflicts.note_change → biz_store（另借一条）
        async with sem:
            await asyncio.sleep(0)
    monkeypatch.setattr(bv, "_note_change", _note)
    return sem


async def _seed_customer() -> tuple[int, int]:
    k1 = {"lucia_id": "C1", "name": "华康贸易"}
    a = await bv.record_assertion(EID, source="lucia", source_ref="c1", entity_kind="customer", entity_key=k1,
                                  field="tier", value="A")
    b = await bv.record_assertion(EID, source="erp:kingdee", source_ref="o1", entity_kind="order",
                                  entity_key={"order_no": "SO-1", "customer": k1}, field="total_amount", value="900")
    assert a is not None and b is not None
    st = bv._store.state
    return int(st.assertions[a]["entity_id"]), int(st.assertions[b]["entity_id"])


async def _all(coros: list[Any]) -> list[Any]:
    return list(await asyncio.wait_for(asyncio.gather(*coros), timeout=5))


async def test_y4_五个读入口_并发到连接池大小不卡死(mem: bs.MemStore, monkeypatch: pytest.MonkeyPatch) -> None:
    cid, oid = await _seed_customer()
    await bv.set_owner(EID, cid, 5, by_uid=1)
    # 夹具放在种数据之后装：种数据走原来的会话
    sem = asyncio.Semaphore(N)
    orig_session = mem.session

    @contextlib.asynccontextmanager
    async def _session() -> Any:
        async with sem:
            async with orig_session() as s:
                await asyncio.sleep(0.01)
                yield s
    monkeypatch.setattr(mem, "session", _session)

    async def _names() -> set[str] | None:
        async with sem:
            await asyncio.sleep(0)
            return {"管制品A", "管制品类"}
    monkeypatch.setattr(bv, "_rx_names", _names)
    monkeypatch.setattr(compute_guard, "restricted_names", _names)
    got = await _all([bv.current_state(EID, oid) for _ in range(N)])
    assert all(g["fields"]["total_amount"]["value"] == "900" for g in got)
    assert all(len(g) == 1 for g in await _all([bv.facts(EID, oid) for _ in range(N)]))
    assert all(len(g) == 2 for g in await _all([bv.timeline(EID, cid) for _ in range(N)]))
    assert all(len(g["items"]) == 1 for g in await _all([bv.entities(EID, "order", viewer=BOSS) for _ in range(N)]))
    # 员工批量取：库会话里逐个实体过员工那一道（原来每个实体现读一次名单 = 再借一条连接）
    got = await _all([bv.entities(EID, "order", viewer=SALES) for _ in range(N)])
    assert all(len(g["items"]) == 1 and g["items"][0]["current"]["total_amount"]["value"] == "900" for g in got)
    assert await _all([bv.restricted_entities(EID, [oid]) for _ in range(N)]) == [set()] * N
    # 混着来也一样
    await _all([bv.current_state(EID, oid), bv.timeline(EID, cid), bv.entities(EID, "order", viewer=SALES)])


async def test_y4_写断言后的通知_搜索里的设置_也不占着连接再借(mem: bs.MemStore, pool: asyncio.Semaphore,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    ids = await _all([bv.record_assertion(EID, source="erp:kingdee", source_ref=f"w{i}", entity_kind="order",
                                          entity_key={"order_no": f"SO-{i}"}, field="total_amount", value=str(100 + i))
                      for i in range(N)])
    assert all(i is not None for i in ids)
    # 后台同步：一个会话里写一批，通知攒到会话外发（同一个对象只发一次）
    noted: list[int] = []

    async def _note(eid: int, entity_id: int, field: str) -> None:
        async with pool:
            noted.append(entity_id)
    monkeypatch.setattr(bv, "_note_change", _note)
    row = {"platform": "shopify", "order_no": "1001", "status": "paid", "amount": 66, "currency": "CNY",
           "items": [{"name": "普通敷料", "qty": 1}], "created": 1.7e9, "upd": 1.7e9}
    batches = [[src.ecom_order({**row, "order_no": f"10{i}"})] for i in range(N)]
    wrote = await _all([src._apply(EID, b) for b in batches])
    assert wrote == [3] * N and len(noted) == N and len(set(noted)) == N, "每张订单 3 条断言 → 只通知一次"
    # 搜索（按主体筛）：读设置在进会话之前；设置缓存清掉 = 每次都要读库
    bv._SETTINGS.clear()
    monkeypatch.setattr(bv, "_TTL", 0.0)
    got = await _all([bv.search(EID, "SO", legal_entity="main") for _ in range(N)])
    assert all(isinstance(g, list) for g in got)


def test_y4_结构锁_读入口都先读名单再进会话() -> None:
    """五个读入口：`_read_names_wide()` 出现在 `_store.session()` 之前，会话里的 read_names 都带着先读好的那一份。"""
    for fn in (bv.facts, bv.current_state, bv.timeline, bv.entities, bv.restricted_entities):
        s = inspect.getsource(fn)
        assert "wide = await _read_names_wide()" in s, fn.__name__
        assert s.index("wide = await _read_names_wide()") < s.index("_store.session()"), fn.__name__
        assert "read_names(e, s, wide)" in s and "read_names(e, s)" not in s, fn.__name__
    assert "names=wide" in inspect.getsource(bv.entities), "批量取里员工那一道用同一份名单，不逐个实体现读"
    s = inspect.getsource(bv.search)
    assert s.index("get_settings(e)") < s.index("_store.session()") and s.count("get_settings(") == 1
    s = inspect.getsource(bv.record_assertion)
    assert "notes=notes" in s and s.index("_store.session()") < s.index("_flush_notes(notes)")
    body = s[s.index("async with _store.session()"):s.index("await _flush_notes(notes)")]
    assert "_note_change" not in body
    assert "notes=notes" in inspect.getsource(src._apply) and "finally:\n        await bv._flush_notes(notes)" in inspect.getsource(src._apply)


async def test_y4_通知照样发_不给清单时当场发(mem: bs.MemStore, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[int, int, str]] = []

    async def _note(eid: int, entity_id: int, field: str) -> None:
        seen.append((eid, entity_id, field))
    monkeypatch.setattr(bv, "_note_change", _note)
    a = await bv.record_assertion(EID, source="lucia", source_ref="c1", entity_kind="customer",
                                  entity_key={"lucia_id": "C1", "name": "华康贸易"}, field="tier", value="A")
    assert a is not None and seen == [(EID, int(bv._store.state.assertions[a]["entity_id"]), "tier")]
    st = await bv.get_settings(EID)
    async with bv._store.session() as s:                         # 别的调用方直接用 _record、不给清单：与原来一样当场通知
        await bv._record(s, EID, "lucia", "c1b", "customer", {"lucia_id": "C1"}, "province", "广东", None, None, None, False,
                         None, None, None, {"管制品类"}, st)
    assert [x[2] for x in seen] == ["tier", "province"]
