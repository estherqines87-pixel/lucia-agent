# ruff: noqa: N802
"""员工在渠道里接待过的客户，业务全景里也看得到。

原来 C1 业务全景只认自己的负责人（老板指定 / Lucia 订单上的销售是他），C11 全渠道在员工接待 WhatsApp 等客户时记下的负责人
（omni_link 的 omni_customer_owners）没人读 → 员工一直在跟的客户，业务全景里看不到。现在 visible_roots 把两边并起来；
老板 / 经理照旧全部；没接待过的员工照旧看不到。C1 跑内存库而渠道没切内存时不跨库读（单测不碰真库）。
"""
from __future__ import annotations

import pytest

from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_store as bs
from poc_pharma.tests.unit.test_c1_bizview_api import EID, _seed
from poc_pharma.tests.unit.test_c1_bizview_api import mem as mem  # noqa: PLC0414 - 夹具按名字注入

OTHER = {"user_id": 6, "enterprise_id": EID, "role": "sales", "name": "小王"}


@pytest.fixture
def omni_mem(monkeypatch: pytest.MonkeyPatch):
    from poc_pharma.shared import omni_link
    monkeypatch.setenv("OMNI_STORE", "memory")
    monkeypatch.setattr(omni_link, "_MEM", omni_link._Mem())
    return omni_link


async def test_渠道里接待过_业务全景看得到_没接待过的看不到(mem: bs.MemStore, omni_mem) -> None:
    ids = await _seed()
    before = await bv.visible_roots(EID, OTHER)
    assert ids["c2"] not in (before or set())
    await omni_mem.store().add_owner(EID, ids["c2"], int(OTHER["user_id"]), "whatsapp")
    after = await bv.visible_roots(EID, OTHER)
    assert after is not None and ids["c2"] in after
    assert await bv.can_see(EID, OTHER, ids["c2"])
    other_sales = {"user_id": 7, "enterprise_id": EID, "role": "sales", "name": "小赵"}
    assert ids["c2"] not in (await bv.visible_roots(EID, other_sales) or set())


async def test_老板经理照旧全部(mem: bs.MemStore, omni_mem) -> None:
    await _seed()
    assert await bv.visible_roots(EID, {"user_id": 1, "enterprise_id": EID, "role": "boss"}) is None
    assert await bv.visible_roots(EID, {"user_id": 2, "enterprise_id": EID, "role": "manager"}) is None


async def test_内存库而渠道没切内存_不跨库读(mem: bs.MemStore, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import omni_link
    monkeypatch.delenv("OMNI_STORE", raising=False)
    called: list[int] = []

    async def _boom(eid, user):
        called.append(1)
        raise AssertionError("不该去读真库")
    monkeypatch.setattr(omni_link, "visible_entities", _boom)
    await _seed()
    await bv.visible_roots(EID, OTHER)
    assert called == []


async def test_渠道那边读不到_只是少看到不出错(mem: bs.MemStore, omni_mem, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _err(eid, user):
        raise RuntimeError("db down")
    monkeypatch.setattr(omni_mem, "visible_entities", _err)
    ids = await _seed()
    got = await bv.visible_roots(EID, OTHER)
    assert got is not None and ids["c2"] not in got
