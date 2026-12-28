# ruff: noqa: N802, N806
"""CRM 负责人怎么对到本系统账号——不认本人可改的「显示名」。

口径（选的是「不可自改的标识」那一种，保留 D2-2「负责人自动认」）：只比账号上的姓名（name·开户 / 加入时定、
老板加的或老板批准的、之后没有任何接口能改）与登录账号（邮箱）；老板 / 经理在「CRM 负责人对应」里绑定的照旧优先。
"""
from __future__ import annotations

import inspect
from typing import Any

import pytest

from poc_pharma import bizview_api as api
from poc_pharma.shared import bizview as bv
from poc_pharma.shared import bizview_owners as bo
from poc_pharma.shared import user_profile

EID = 9
MEMBERS = [
    {"user_id": 1, "account": "boss@x.test", "name": "王总", "display_name": "", "role": "boss"},
    {"user_id": 5, "account": "li@x.test", "name": "小李", "display_name": "", "role": "sales"},
    {"user_id": 6, "account": "13800000006", "name": "赵敏", "display_name": "", "role": "sales"},
]
BOSS = {"user_id": 1, "enterprise_id": EID, "role": "boss", "name": "王总"}
LI = {"user_id": 5, "enterprise_id": EID, "role": "sales", "name": "小李"}
ZHAO = {"user_id": 6, "enterprise_id": EID, "role": "sales", "name": "赵敏"}


@pytest.fixture
def mem(monkeypatch: pytest.MonkeyPatch):
    from cryptography.fernet import Fernet

    from poc_pharma.shared import biz_store, compute_guard, field_crypto, omni_link
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    for k in ("FF_BIZVIEW", "FF_BIZVIEW_STAFF_MONEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OMNI_STORE", "memory")
    omni_link._MEM.__init__()
    bv.use_memory()
    biz_store.use_memory()

    async def _names() -> set[str] | None:
        return {"管制品A"}
    monkeypatch.setattr(bv, "_rx_names", _names)
    monkeypatch.setattr(compute_guard, "restricted_names", _names)
    members = [dict(x) for x in MEMBERS]

    async def _members(eid: int) -> list[dict[str, Any]]:
        return [dict(x) for x in members]
    monkeypatch.setattr(bo, "load_members", _members)
    bo.reset_cache()
    yield members
    bv.use_postgres()
    biz_store.use_postgres()
    omni_link._MEM.__init__()
    bo.reset_cache()
    field_crypto._reset_for_test()


async def _customer(code: str, name: str, owner: str, amount: str) -> int:
    key = {"lucia_id": code, "name": name}
    a = await bv.record_assertion(EID, source="erp:kingdee", source_ref=f"k:{code}", entity_kind="customer", entity_key=key,
                                  field="receivable", value=amount)
    await bv.record_assertion(EID, source="crm:zoho", source_ref=f"zoho:company:{code}", entity_kind="customer",
                              entity_key=key, field="owner", value=owner, tainted=True)
    bo.reset_cache()
    return int(bv._store.state.assertions[a]["entity_id"])


def _set_display(mem: list[dict[str, Any]], uid: int, value: str) -> None:
    cols = user_profile.validate_update({"display_name": value})      # 个人资料接口：本人随便改·不查重不审核
    assert cols == {"display_name": value}
    next(x for x in mem if x["user_id"] == uid)["display_name"] = cols["display_name"]
    bo.reset_cache()


async def test_改显示名冒充不了CRM负责人(mem: list[dict[str, Any]]) -> None:
    c2 = await _customer("C2", "健安商贸有限公司", "Zhao Min", "4321")     # CRM 用英文名·本系统没有恰好对上的账号
    assert await bv.can_see(EID, LI, c2) is False
    _set_display(mem, 5, "Zhao Min")
    assert await bv.can_see(EID, LI, c2) is False
    assert await bv.money_can_see(EID, LI, c2) is False
    assert await bo.crm_owned(EID, 5) == set()
    assert await bo.owner_uid_of(EID, "zoho", "Zhao Min") is None
    with pytest.raises(Exception) as ei:
        await api.bizview_entity(c2, legal_entity="", user=LI)
    assert getattr(ei.value, "status_code", None) == 404
    # 界面「CRM 负责人对应」里它仍是「还没对上」，等老板 / 经理来绑
    ov = await bo.overview(EID)
    assert ov["unmatched"] == 1 and ov["items"][0]["uid"] is None
    # 老板绑定之后才算（绑给谁就是谁·与显示名无关）
    await bo.bind(EID, "crm:zoho", "Zhao Min", 6, by_uid=1)
    assert await bv.money_can_see(EID, ZHAO, c2) is True
    assert await bv.money_can_see(EID, LI, c2) is False


async def test_改显示名和真负责人重名_挤不掉真负责人(mem: list[dict[str, Any]]) -> None:
    c3 = await _customer("C3", "同仁商行", "赵敏", "99")
    assert await bv.money_can_see(EID, ZHAO, c3) is True
    _set_display(mem, 5, "赵敏")
    assert await bv.money_can_see(EID, ZHAO, c3) is True, "真负责人照旧看得到"
    assert await bv.money_can_see(EID, LI, c3) is False
    r = await api.bizview_entity(c3, legal_entity="", user=ZHAO)
    assert r["money_scope"] == "own" and r["state"]["fields"]["receivable"]["value"] == "99"


def test_对应只比姓名与登录账号_这两样本人改不了() -> None:
    ms = [{"user_id": 5, "account": "li@x.test", "name": "小李", "display_name": "Zhao Min"},
          {"user_id": 6, "account": "zhao@x.test", "name": "赵敏", "display_name": "li@x.test"}]
    assert bo.match_member(ms, "Zhao Min") is None and bo.match_member(ms, "zhao min") is None
    assert bo.match_member(ms, "赵敏") == 6 and bo.match_member(ms, "LI@x.test") == 5
    assert "display_name" not in inspect.getsource(bo.match_member).split('"""')[2], "对应那几行代码里不许再读显示名"
    # 个人资料白名单里没有 name / account（本人改不了）；显示名在（所以不能拿来认人）
    cols = user_profile.validate_update({"name": "赵敏", "account": "zhao@x.test", "display_name": "x"})
    assert set(cols) == {"display_name"}
    src = inspect.getsource(user_profile.update_profile) + inspect.getsource(user_profile.validate_update)
    assert '"name"' not in src and '"account"' not in src
