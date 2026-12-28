# ruff: noqa: N802
"""价格红线：查 CRM 的同事工具 lookup_crm。

原来只有「商机 + 不是老板 / 经理」才可能把 money_ok 变成 False；公司 / 联系人 / 跟进 / 任务恒为 True、自定义字段不过滤，
自己负责客户的商机也不过滤 → 自定义字段「成本价」「毛利率」「出厂价」对任何员工照给。业务全景同名字段是永远占位（staff_never）。
修后：成本 / 毛利 / 利润 / 出厂价 / 底价 / 进价字眼的自定义字段对员工恒不给（哪一类记录、是不是他负责的都一样）；
金额 / 价格字眼的按「是不是这位客户的负责人」判（与商机金额同口径）；老板 / 经理 / 没有发起人的系统调用照旧全给。
"""
from __future__ import annotations

from typing import Any

import pytest

from poc_pharma.shared import bizview_owners as bo
from poc_pharma.shared import compute_guard, crm_tool
from poc_pharma.tests.unit._stable import stable

EID = 9
NAMES = {"管制品A", "管制品类"}
CUSTOM = {"cost_price__c": "成本价 4011", "毛利率": "23.7%", "出厂价": "3517", "合同金额": "88123", "备注": "老客户", "Remark": "ok"}
ROWS: list[dict[str, Any]] = [
    {"provider": "hubspot", "kind": "company", "external_id": "C1", "name": "华康贸易", "refs": {},
     "data": {"industry": "贸易", "owner": "小李", "custom": dict(CUSTOM)}},
    {"provider": "hubspot", "kind": "company", "external_id": "C2", "name": "健安商贸", "refs": {},
     "data": {"industry": "贸易", "owner": "赵敏", "custom": dict(CUSTOM)}},
    {"provider": "hubspot", "kind": "contact", "external_id": "P1", "name": "张三", "refs": {"company": "C2"},
     "data": {"title": "采购", "custom": {"底价": "2999", "进货价": "2888", "爱好": "钓鱼"}}},
    {"provider": "hubspot", "kind": "activity", "external_id": "A1", "name": "电话", "refs": {"company": "C1"},
     "data": {"type": "call", "body": "聊了交期", "custom": {"利润": "1777", "跟进人": "小李"}}},
    {"provider": "hubspot", "kind": "deal", "external_id": "D1", "name": "华康续约", "refs": {"company": "C1"},
     "data": {"stage": "谈判", "stage_state": "open", "amount": "52000", "currency": "CNY", "owner": "小李",
              "custom": {"Cost__c": "31000", "Amount_Net__c": "48000", "Remark__c": "加急"}}},
]
NEVER_VALUES = ("4011", "23.7", "3517", "2999", "2888", "1777", "31000")


@pytest.fixture
def crm(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from poc_pharma.shared import crm_store, crm_sync, tenant
    who: dict[str, Any] = {"scope": "all", "viewer": None, "own_company": "C1"}

    async def _search(eid: int, q: str = "", *, kind: str = "", provider: str = "", limit: int = 10, refs: Any = None) -> list[dict[str, Any]]:
        return [dict(r) for r in ROWS if (not kind or r["kind"] == kind)][:limit]

    async def _get(eid: int, provider: str, kind: str, ext: str) -> dict[str, Any] | None:
        return next((dict(r) for r in ROWS if r["kind"] == kind and r["external_id"] == ext), None)

    async def _conns(eid: int) -> dict[str, Any]:
        return {"hubspot": {"data_as_of": 1794000000.0}}

    async def _own() -> int:
        return EID

    async def _names() -> set[str] | None:
        return set(NAMES)

    async def _scope(eid: int) -> tuple[str, dict[str, Any] | None]:
        return who["scope"], who["viewer"]

    async def _deal_ok(eid: int, user: dict[str, Any], provider: str, deal: dict[str, Any], company: dict[str, Any] | None) -> bool:
        return bool(company) and str((company or {}).get("external_id")) == who["own_company"]

    async def _inspect(*a: Any, **k: Any) -> Any:
        class _V:
            def blocked(self) -> bool:
                return False
        return _V()
    monkeypatch.setattr(crm_store, "search", _search)
    monkeypatch.setattr(crm_store, "get", _get)
    monkeypatch.setattr(crm_store, "load_all_public", _conns)
    monkeypatch.setattr(crm_sync, "enabled", lambda: True)
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: False)
    monkeypatch.setattr(tenant, "own_eid", _own)
    monkeypatch.setattr(compute_guard, "restricted_names", _names)
    monkeypatch.setattr(bo, "crm_amount_scope", _scope)
    monkeypatch.setattr(bo, "crm_deal_money_ok", _deal_ok)
    monkeypatch.setattr("poc_pharma.shared.injection_guard.inspect", _inspect)
    monkeypatch.setattr(crm_tool, "_chat_id", lambda: "")
    return who


async def _by_name() -> dict[str, Any]:
    res = await crm_tool.lookup_crm(query="华康", limit=20)
    assert "results" in res, res
    return {"_res": res, **{r["名称"]: r for r in res["results"]}}


async def test_y3_老板经理与系统调用_自定义字段照旧全给(crm: dict[str, Any]) -> None:
    d = await _by_name()
    assert d["华康贸易"]["自定义字段"] == CUSTOM and d["张三"]["自定义字段"]["底价"] == "2999"
    assert d["华康续约"]["自定义字段"] == {"Cost__c": "31000", "Amount_Net__c": "48000", "Remark__c": "加急"}


async def test_y3_员工_成本毛利出厂价字眼的自定义字段恒不给_自己负责的客户也一样(crm: dict[str, Any]) -> None:
    crm.update(scope="own", viewer={"user_id": 5, "role": "sales", "name": "小李", "enterprise_id": EID})
    d = await _by_name()
    blob = stable(d["_res"])
    for bad in NEVER_VALUES:
        assert bad not in blob, bad
    # 自己负责的客户（C1）：金额字眼的照给；成本 / 毛利 / 出厂价不给
    assert d["华康贸易"]["自定义字段"] == {"合同金额": "88123", "备注": "老客户", "Remark": "ok"}
    assert d["华康续约"]["金额"] == "52000 CNY" and d["华康续约"]["自定义字段"] == {"Amount_Net__c": "48000", "Remark__c": "加急"}
    assert d["电话"]["自定义字段"] == {"跟进人": "小李"}
    # 别人的客户（C2）：金额字眼的也不给
    assert d["健安商贸"]["自定义字段"] == {"备注": "老客户", "Remark": "ok"} and "88123" not in stable(d["健安商贸"])
    assert d["张三"]["自定义字段"] == {"爱好": "钓鱼"}


async def test_y3_开关关着或认不出是谁_金额字眼的也不给(crm: dict[str, Any]) -> None:
    crm.update(scope="none", viewer=None)
    d = await _by_name()
    blob = stable(d["_res"])
    for bad in (*NEVER_VALUES, "88123", "48000", "52000"):
        assert bad not in blob, bad
    assert d["华康贸易"]["自定义字段"] == {"备注": "老客户", "Remark": "ok"} and d["华康贸易"]["行业"] == "贸易"


def test_y3_row_口径() -> None:
    company = dict(ROWS[0])
    full = crm_tool._row(company, hide_amount=False, names=NAMES, rx=False)
    assert full["自定义字段"] == CUSTOM, "默认参数（老调用方）= 原来的行为"
    staff_own = crm_tool._row(company, hide_amount=False, names=NAMES, rx=False, money_ok=True, biz=False)
    assert set(staff_own["自定义字段"]) == {"合同金额", "备注", "Remark"}
    staff_other = crm_tool._row(company, hide_amount=False, names=NAMES, rx=False, money_ok=False, biz=False)
    assert set(staff_other["自定义字段"]) == {"备注", "Remark"}
