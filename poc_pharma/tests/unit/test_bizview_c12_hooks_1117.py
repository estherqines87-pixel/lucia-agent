# ruff: noqa: N802
"""补上 C12 数据中枢要的三个口子（按这个形状探测·原来一律降级）。

- fx_rates：老板设了本位币与汇率，跨系统报表才按它换算（原来 C1 没这个函数 = 永远只分币种并列）；
- pending_candidates：数据体检的「可能重复的客户」直接用业务全景「待确认」里的那几对（原来只能自己按名字猜）；
- decide_pair：体检里点「合并 / 不是同一个」——C12 只知道两边编号，C1 的 decide_pending 要的是待确认记录编号；
  原来直接调 decide_pending 参数位置全错 → 永远回「请到业务全景的待确认里处理」。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_store as bs
from poc_pharma.tests.unit.test_c1_bizview_core import BOSS_UID, EID, _rec, _root
from poc_pharma.tests.unit.test_c1_bizview_core import mem as mem  # noqa: PLC0414 - 夹具按名字注入


async def _pair(mem: bs.MemStore) -> tuple[int, int]:
    """同 test_c1_bizview_core 的场景：金蝶与 Lucia 完全同名自动连；CRM 里「华康贸易」只差后缀 → 进待确认（0.85）。"""
    a = await _rec(source="erp:kingdee", source_ref="k1", entity_key={"name": "华康贸易有限公司", "customer_code": "C0123"},
                   field="balance", value="1200")
    await _rec(source="lucia", source_ref="lucia:customer:C001", entity_key={"name": "华康贸易有限公司", "lucia_id": "C001"},
               field="tier", value="A")
    c = await _rec(source="crm:hubspot", source_ref="h1", entity_key={"name": "华康贸易", "code": "H-9"}, field="name",
                   value="华康贸易")
    assert a and c
    return _root(mem, a), _root(mem, c)


async def test_汇率表_没设是None_设了按企业设的给(mem: bs.MemStore) -> None:
    bv._SETTINGS.clear()          # 设置缓存是模块级的（按企业号·带 TTL）——前面的测试设过汇率会留在缓存里
    assert await bv.fx_rates(EID) is None
    await bv.save_settings(EID, {**(await bv.get_settings(EID)), "base_currency": "CNY",
                                 "fx": {"rates": {"MYR": 1.5}, "as_of": "2026-11-17"}}, by_uid=BOSS_UID)
    bv._SETTINGS.clear()
    got = await bv.fx_rates(EID)
    assert got == {"base": "CNY", "rates": {"MYR": 1.5}, "as_of": "2026-11-17"}
    from poc_pharma.shared import datahub_common as dc
    seen = await dc.fx_rates(EID)       # C12 那边经它取（形状核对·绝不猜）
    assert seen and seen["base"] == "CNY" and seen["rates"].get("MYR") == 1.5


async def test_待确认候选_给C12的形状(mem: bs.MemStore) -> None:
    a, c = await _pair(mem)
    got = await bv.pending_candidates(EID, kind="customer")
    assert len(got) == 1 and {got[0]["a"], got[0]["b"]} == {a, c} and got[0]["confidence"] == 0.85
    assert got[0]["pending_id"] and got[0]["a_name"] and got[0]["b_name"]
    assert await bv.pending_candidates(EID, kind="order") == []


async def test_按两边编号合并_数据体检那条路真能合了(mem: bs.MemStore, monkeypatch: Any) -> None:
    a, c = await _pair(mem)
    assert await bv.decide_pair(EID, a, c, "merge", by_uid=BOSS_UID) is True
    assert await bv.list_pending(EID) == [] and await bv.list_pending(EID, status="merged")
    assert await bv.decide_pair(EID, a, c, "merge", by_uid=BOSS_UID) is False      # 已处理过 = 没这一对待确认了
    # 数据体检的「合并」入口经 decide_pair（原来调 decide_pending 参数错位）
    import inspect

    from poc_pharma.shared import data_health
    src = inspect.getsource(data_health)
    assert 'getattr(bv, "decide_pair", None)' in src and 'getattr(bv, "decide_pending", None)' not in src


async def test_不是同一个_拆开以后不再提(mem: bs.MemStore) -> None:
    a, c = await _pair(mem)
    assert await bv.decide_pair(EID, c, a, "split", by_uid=BOSS_UID) is True        # 两边顺序无所谓
    assert await bv.list_pending(EID) == [] and await bv.list_pending(EID, status="split")
    assert await bv.decide_pair(EID, 99998, 99999, "merge", by_uid=BOSS_UID) is False
