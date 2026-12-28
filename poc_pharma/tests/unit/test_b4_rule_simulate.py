"""规则试算。

锁住：① 用现成纯判定（org_route.plan / quota_policy / capability_policy.decide_for）算「现在 vs 改完」；② 试算完缓存原样还回去
（别的请求看不到影子）；③ 额度改高 → 终审人从老板变成经理；审批改「直达」→ 经手人变；打开额度内免审批 → 列出会自动通过的；
④ 能力关掉 → 用过的人会被拦、打开 → 被拦过的会放开；没开活跃度记录如实说；⑤ 不输出单据正文；⑥ 改动校验；⑦ 只老板、不写库。"""
from __future__ import annotations

import inspect
from datetime import UTC, datetime
from typing import Any

import pytest

from poc_pharma.shared import capability_policy as cp
from poc_pharma.shared import org
from poc_pharma.shared import quota_policy as qp
from poc_pharma.shared import rule_simulate as rs

EID = 5


def _person(pid: int, uid: int, mgr: int | None) -> dict[str, Any]:
    return {"person_id": pid, "enterprise_id": EID, "user_id": uid, "display_name": "", "dept_id": None, "extra_dept_ids": [],
            "manager_person_id": mgr, "dotted_person_id": None, "title": "", "status": "active", "left_at": None,
            "ext_platform": "", "ext_key_hash": "", "match_hashes": [], "source": "manual", "updated_by": ""}


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    snap = org.empty_snap()
    snap["people"] = {101: _person(101, 1, None), 102: _person(102, 2, 101), 103: _person(103, 3, 102)}
    snap["boss_uids"] = {1}
    snap["user_names"] = {1: "王总", 2: "李经理", 3: "小张"}
    org._index(snap)
    monkeypatch.setitem(org._CACHE, EID, snap)
    monkeypatch.setitem(qp._CACHE, EID, {})
    monkeypatch.setitem(cp._CACHE, EID, {})
    users = [{"user_id": 1, "name": "王总", "role": "boss", "status": "active", "feishu_open_id": ""},
             {"user_id": 2, "name": "李经理", "role": "manager", "status": "active", "feishu_open_id": "ou_li"},
             {"user_id": 3, "name": "小张", "role": "sales", "status": "active", "feishu_open_id": ""}]
    now = datetime.now(UTC)
    approvals = [
        {"ticket_id": 11, "agent": "sales", "reason": "大额须经老板审批", "status": "APPROVED", "requester_uid": 3,
         "route_mode": "stepwise", "measure": '{"item": "deal_amount", "value": 8000}', "created_at": now,
         "task_text": "给华康报价 维C 单价 12 元"},
        {"ticket_id": 12, "agent": "sales", "reason": "返点须经老板审批", "status": "APPROVED", "requester_uid": 3,
         "route_mode": "stepwise", "measure": None, "created_at": now},
        {"ticket_id": 13, "agent": "content_pub", "reason": "对外发布须老板确认", "status": "PENDING", "requester_uid": 3,
         "route_mode": "legacy", "measure": None, "created_at": now},
    ]
    events = [{"event": "tool_used", "op": "web:3", "tool": "generate_quotation", "n": 6},
              {"event": "rbac_denied", "op": "ou_li", "tool": "coffee_call", "n": 2}]
    data = {"eid": EID, "users": users, "approvals": approvals, "events": events, "activity_on": True, "days": 30}
    return data


def _snapshot() -> tuple[Any, Any, Any, Any]:
    return (dict(qp._CACHE.get(EID) or {}), dict(cp._CACHE.get(EID) or {}), org._CACHE.get(EID), dict(qp._USERS))


def test_额度改高_终审人从老板变成经理_缓存原样还回(world: dict[str, Any]) -> None:
    before = _snapshot()
    out = rs.compare(world, rs.validate([{"kind": "quota", "subject": "role:manager", "item": "deal_amount", "limit": 10000}]))
    assert _snapshot() == before                                        # 影子已撤：缓存一字未动
    t11 = next(c for c in out["approvals_changed"] if c["ticket_id"] == 11)
    assert t11["before"] == ["李经理", "老板"] and t11["after"] == ["李经理"]
    assert t11["before_final"] == "老板" and t11["after_final"] == "李经理" and t11["requester"] == "小张"
    assert all(c["ticket_id"] != 12 for c in out["approvals_changed"])  # 没有数的单额度管不着
    assert all(c["ticket_id"] != 13 for c in out["approvals_changed"])  # 对外发布永远只老板
    assert out["final_changed_n"] == 1 and out["approvals_total"] == 3
    assert "task_text" not in str(out) and "维C" not in str(out)        # 不输出单据正文


def test_额度不够_终审人不变(world: dict[str, Any]) -> None:
    out = rs.compare(world, rs.validate([{"kind": "quota", "subject": "role:manager", "item": "deal_amount", "limit": 5000}]))
    assert out["approvals_changed_n"] == 0


def test_改直达_经手人变(world: dict[str, Any]) -> None:
    out = rs.compare(world, rs.validate([{"kind": "org_setting", "key": "route_mode", "value": "direct"}]))
    t12 = next(c for c in out["approvals_changed"] if c["ticket_id"] == 12)
    assert t12["before"] == ["李经理", "老板"] and t12["after"] == ["老板"]


def test_打开额度内免审批_列出会自动通过的(world: dict[str, Any]) -> None:
    out = rs.compare(world, rs.validate([{"kind": "quota", "subject": "user:3", "item": "deal_amount", "limit": 9000},
                                         {"kind": "org_setting", "key": "self_quota_autopass", "value": True}]))
    t11 = next(c for c in out["approvals_changed"] if c["ticket_id"] == 11)
    assert t11["autopass_after"] is True and t11["autopass_before"] is False and out["autopass_n"] == 1
    assert any("金额线" in n for n in out["notes"])


def test_能力关掉会被拦_打开被拦过的会放开(world: dict[str, Any]) -> None:
    out = rs.compare(world, rs.validate([{"kind": "capability", "subject": "role:sales", "group": "quote", "allowed": False},
                                         {"kind": "capability", "subject": "user:2", "group": "outreach", "allowed": True}]))
    assert out["newly_blocked"] == [{"user": "小张", "group": cp.GROUPS["quote"][0], "times": 6}]
    assert out["newly_allowed"][0]["user"] == "李经理" and out["newly_allowed"][0]["times"] == 2


def test_没开活跃度记录_如实说(world: dict[str, Any]) -> None:
    world["activity_on"] = False
    out = rs.compare(world, rs.validate([{"kind": "capability", "subject": "role:sales", "group": "quote", "allowed": False}]))
    assert any("员工活跃度记录" in n for n in out["notes"])


def test_没有组织架构_如实说(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(org._CACHE, EID, org.empty_snap())
    out = rs.compare(world, rs.validate([{"kind": "quota", "subject": "role:manager", "item": "deal_amount", "limit": 10000}]))
    assert out["approvals_changed_n"] == 0 and any("组织架构" in n for n in out["notes"])


def test_改动校验() -> None:
    for bad in ([], [{"kind": "x"}], [{"kind": "quota", "subject": "boss", "item": "deal_amount", "limit": 1}],
                [{"kind": "quota", "subject": "role:sales", "item": "nope", "limit": 1}],
                [{"kind": "quota", "subject": "role:sales", "item": "deal_amount", "limit": -1}],
                [{"kind": "capability", "subject": "user:abc", "group": "quote", "allowed": True}],
                [{"kind": "org_setting", "key": "route_mode", "value": "fast"}],
                [{"kind": "org_setting", "key": "step_timeout_h", "value": 1}],
                [{"kind": "quota", "subject": "role:sales", "item": "deal_amount", "limit": 1}] * 21):
        with pytest.raises(rs.SimError):
            rs.validate(bad)


def test_判定函数一行不改_只调现成的() -> None:
    src = inspect.getsource(rs)
    for fn in ("org_route.plan(", "qp.detail(", "capability_policy.decide_for(", "rbac.ROLE_TOOLS"):
        assert fn in src
    body = inspect.getsource(rs._Shadow.__enter__)
    assert "await" not in body                                           # 影子块里绝不 await


def test_接口只老板_不写库() -> None:
    from poc_pharma import rule_sim_api
    assert "_boss_only" in inspect.getsource(rule_sim_api.rules_simulate)
    src = inspect.getsource(rs.load)
    assert "INSERT" not in src and "UPDATE" not in src and "DELETE" not in src
