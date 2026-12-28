# ruff: noqa: N802, N806
"""「改商机」确认卡与回写按 D2 的负责人口径判。

原来：员工让同事起草「把某某商机的金额改成 1200」→ 确认卡第二行写着「金额：1000.00 → 1200.00」（查 CRM 时对他藏起来的数），
而且任何有「客户资料与跟进」能力的员工都能改别人客户的商机。现在：老板 / 经理不限；员工只能改自己负责客户的商机
（起草时判 + 确认执行时再核）；不是他的 → 不出卡、不透露这条商机现在的任何数；是他的但企业把「员工看金额」关了 → 卡上旧金额写「（不显示）」。
夹具复用 C3（内存库 / 替身适配器），负责人判定走真的 `bizview_owners` + 真的 `bizview`（内存库）。
"""
from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi import HTTPException

from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_owners as bo
from poc_pharma.shared import crm_model as cm
from poc_pharma.shared import crm_store as store
from poc_pharma.shared import crm_tool
from poc_pharma.tests.unit._stable import stable
from poc_pharma.tests.unit.test_c3_crm_sync import CHAT, USER
from poc_pharma.tests.unit.test_c3_crm_sync import w as w  # noqa: F401 (夹具)
from poc_pharma.tests.unit.test_c3_crm_writeback import wb as wb  # noqa: F401 (夹具)

_OWNER_OK, _MONEY_OK = bo.crm_deal_owner_ok, bo.crm_deal_money_ok      # 真的那两个（C3 的 wb 夹具会换成「恒真」）
EID = 7
MEMBERS = [
    {"user_id": 1, "account": "boss@x.test", "name": "王总", "display_name": "", "role": "boss"},
    {"user_id": 2, "account": "mgr@x.test", "name": "周经理", "display_name": "", "role": "manager"},
    {"user_id": 20, "account": "s@x", "name": "小李", "display_name": "", "role": "sales"},
    {"user_id": 21, "account": "z@x", "name": "赵敏", "display_name": "", "role": "sales"},
]
BOSS = {"user_id": 1, "account": "boss@x.test", "name": "王总", "role": "boss", "enterprise_id": EID}
MGR = {"user_id": 2, "account": "mgr@x.test", "name": "周经理", "role": "manager", "enterprise_id": EID}
ZHAO = {"user_id": 21, "account": "z@x", "name": "赵敏", "role": "sales", "enterprise_id": EID}


@pytest.fixture
def real(wb: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    import sys

    import poc_pharma.shared as _sh
    from poc_pharma.shared import biz_store, omni_link
    monkeypatch.setitem(sys.modules, "poc_pharma.shared.bizview", bv)      # C3 的 w 夹具装的是替身：这里换回真的业务全景
    monkeypatch.setattr(_sh, "bizview", bv, raising=False)
    monkeypatch.setattr(bo, "crm_deal_owner_ok", _OWNER_OK)
    monkeypatch.setattr(bo, "crm_deal_money_ok", _MONEY_OK)
    for k in ("FF_BIZVIEW", "FF_BIZVIEW_STAFF_MONEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OMNI_STORE", "memory")
    omni_link._MEM.__init__()
    bv.use_memory()
    biz_store.use_memory()

    async def _members(eid: int) -> list[dict[str, Any]]:
        return [dict(x) for x in MEMBERS]
    monkeypatch.setattr(bo, "load_members", _members)
    bo.reset_cache()
    yield wb
    bv.use_postgres()
    biz_store.use_postgres()
    omni_link._MEM.__init__()
    bo.reset_cache()


async def _seed(wb: Any, *, owner: str = "赵敏") -> None:
    """CRM 里：客户「华康」与它的商机「华康续约」（1000），负责人是 owner（CRM 给的姓名）。"""
    from poc_pharma.tests.unit.test_c3_crm_sync import _connect
    await _connect()
    for r in (cm.company("1", "华康", owner=owner),
              cm.deal("D1", "华康续约", stage="Proposal", amount="1000", close_date="2026-12-01", company_id="1", owner=owner)):
        assert r
        row = await store.prepare(r, EID)
        await wb.mem.upsert_records(EID, "hubspot", [{**row, "rx_hit": False, "tainted": False}])
    await wb.r.set("crm:stages:7:hubspot", json.dumps({"appointmentscheduled": "已约见", "closedwon": "赢单"}))


async def test_不是负责人_起草改别人的商机不出卡_也不透露旧金额(real: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import crm_writeback as cw
    await _seed(real)                                       # 负责人是赵敏；小李（USER）不是
    assert USER["role"] == "sales"

    async def _scope(eid: int) -> tuple[str, dict[str, Any] | None]:
        return "own", dict(USER)
    monkeypatch.setattr(bo, "crm_amount_scope", _scope)
    monkeypatch.setattr(crm_tool, "_chat_id", lambda: "")
    got = await crm_tool.lookup_crm(query="华康续约", kind="deal")
    assert "1000" not in stable(got["results"][0]) and got["results"][0]["金额"] == bo.MONEY_OWNER_ONLY     # 查的时候本来就看不到
    for req in ({"deal_amount": "1200"}, {"deal_stage": "赢单"}, {"close_date": "2026-12-31"},
                {"deal_amount": "1200", "deal_stage": "赢单", "close_date": "2026-12-31"}):
        res = await cw.draft(USER, CHAT, {"action": "update_deal", "target": "华康续约", **req})
        assert res == {"error": cw.MSG["not_owner"]}
        assert "1000" not in stable(res) and "Proposal" not in stable(res)
    assert real.cards == [] and real.mem.writes == {}, "不出卡、不留待写记录"
    # 写跟进 / 建任务不受这条影响（没改）
    res = await cw.draft(USER, CHAT, {"action": "log_activity", "target_kind": "company", "target": "华康", "body": "回访"})
    assert res.get("ok")


async def test_负责人能改自己客户的商机_卡上照常显示旧金额(real: Any) -> None:
    from poc_pharma.shared import crm_writeback as cw
    await _seed(real)
    res = await cw.draft(ZHAO, "dash:7:21:abc", {"action": "update_deal", "target": "华康续约", "deal_amount": "1200",
                                                 "deal_stage": "赢单"})
    assert res.get("ok")
    lines = real.cards[-1]["lines"]
    assert "金额：1000.00 → 1200.00" in lines and "阶段：Proposal → 赢单" in lines


async def test_负责人但企业关了员工看金额_卡上旧金额不显示(real: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import crm_writeback as cw
    await _seed(real)
    monkeypatch.setattr(bv, "staff_money_on", lambda eid: False)
    # 这位客户在业务全景里认得出（CRM 同步记过）→ 金额按业务全景的口径判（开关关着 = 不给）
    await bv.record_assertion(EID, source="crm:hubspot", source_ref="hubspot:company:1", entity_kind="customer",
                              entity_key={"name": "华康", "code": "1"}, field="owner", value="赵敏", tainted=True)
    bo.reset_cache()
    res = await cw.draft(ZHAO, "dash:7:21:abc", {"action": "update_deal", "target": "华康续约", "deal_amount": "1200"})
    assert res.get("ok")
    lines = real.cards[-1]["lines"]
    assert f"金额：{cw.AMOUNT_HIDDEN} → 1200.00" in lines and "1000" not in stable(lines)


async def test_老板经理不受限(real: Any) -> None:
    from poc_pharma.shared import crm_writeback as cw
    await _seed(real)
    for who, chat in ((BOSS, "dash:7:1:abc"), (MGR, "dash:7:2:abc")):
        res = await cw.draft(who, chat, {"action": "update_deal", "target": "华康续约", "deal_amount": "1200"})
        assert res.get("ok") and "金额：1000.00 → 1200.00" in real.cards[-1]["lines"]


async def test_老板在业务全景指定了别人_CRM里写着是他也不算(real: Any) -> None:
    from poc_pharma.shared import crm_writeback as cw
    await _seed(real)
    a = await bv.record_assertion(EID, source="crm:hubspot", source_ref="hubspot:company:1", entity_kind="customer",
                                  entity_key={"name": "华康", "code": "1"}, field="owner", value="赵敏", tainted=True)
    root = int(bv._store.state.assertions[a]["entity_id"])
    await bv.set_owner(EID, root, 20, by_uid=1)             # 老板把这位客户指定给小李
    bo.reset_cache()
    res = await cw.draft(ZHAO, "dash:7:21:abc", {"action": "update_deal", "target": "华康续约", "deal_amount": "1200"})
    assert res == {"error": cw.MSG["not_owner"]}
    res = await cw.draft(USER, CHAT, {"action": "update_deal", "target": "华康续约", "deal_amount": "1200"})
    assert res.get("ok") and "金额：1000.00 → 1200.00" in real.cards[-1]["lines"]


async def test_确认执行时再核一遍负责人_起草后不再是他的就不写(real: Any) -> None:
    from poc_pharma.shared import crm_writeback as cw
    await _seed(real)
    res = await cw.draft(ZHAO, "dash:7:21:abc", {"action": "update_deal", "target": "华康续约", "deal_amount": "1200"})
    assert res.get("ok")
    wid = real.cards[-1]["params"]["write_id"]
    await bo.bind(EID, "crm:hubspot", "赵敏", 20, by_uid=1)      # 起草之后：老板把 CRM 里的「赵敏」对到了别的账号
    with pytest.raises(HTTPException) as e:
        await cw.execute(ZHAO, {"write_id": wid})
    assert e.value.status_code == 403 and e.value.detail == cw.MSG["not_owner"]
    assert real.ad.wrote == [] and real.mem.writes[wid]["status"] == "rejected"


async def test_判不出就不让改(real: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import crm_writeback as cw
    await _seed(real)

    async def _boom(*a: Any, **k: Any) -> bool:
        raise RuntimeError("x")
    monkeypatch.setattr(bo, "crm_deal_owner_ok", _boom)
    res = await cw.draft(ZHAO, "dash:7:21:abc", {"action": "update_deal", "target": "华康续约", "deal_amount": "1200"})
    assert res == {"error": cw.MSG["not_owner"]} and real.cards == []
