"""C6-4 审批规则积木 + C6-6 会签。

锁：
- **对拍**：没设规则 / 规则关着 / 没有事实时，`org_route.plan` 与改前（基线 e21aca1a 的算法·下面冻结一份）逐字段相同；
- 指定审批人：交给他（额度够能终审，不够同意后交老板）；指定老板 = 只老板批（legacy）；指定的人停用 → 交老板；
- 追加一级 / 会签：规则加的人只能「同意并上送 / 驳回」（额度再够也不能在这一步终审·代批人同样）；会签依次都同意才往下走、
  任一驳回即整单驳回、回执写清谁批了谁没批；终审仍是额度覆盖的人或老板；
- 永不下放类（对外发布 / 删除账户 / 红线）与涉及受管制品类的单不受规则影响；FF_APPROVAL_RULES=0 不生效；
- 条件：金额区间 / 客户类别 / 产品类别 / 部门（含下级）/ 单子类型；校验（审批人得在组织里、至少一个条件、会签 2~10 人）；
- 组织变动重算：在途单按建单时记下的事实重算，规则加的步照旧是「只过目」；
- 规则试算接得上（rule_simulate·只读）；接口只老板 + 再验身。
"""
from __future__ import annotations

import copy
import inspect
from typing import Any

import pytest

from poc_pharma import dashboard_api as d
from poc_pharma import governance_api as ga
from poc_pharma.shared import approval_chain as ac
from poc_pharma.shared import approval_gate as ag
from poc_pharma.shared import approval_rules as ar
from poc_pharma.shared import governance as gov
from poc_pharma.shared import org, org_route, rbac
from poc_pharma.shared import quota_policy as qp
from poc_pharma.shared import rule_simulate as rs
from poc_pharma.tests.unit import _quota_fakedb as qfk

BOSS = {"user_id": 1, "account": "13900000001", "role": "boss", "enterprise_id": 1, "name": "老王"}
CHEN = {"user_id": 2, "account": "chen@corp.com", "role": "manager", "enterprise_id": 1, "name": "陈立"}
LI = {"user_id": 3, "account": "13800000003", "role": "sales", "enterprise_id": 1, "name": "李伟"}
LIU = {"user_id": 6, "account": "13800000006", "role": "sales", "enterprise_id": 1, "name": "刘洋"}
SUN = {"user_id": 8, "account": "13800000008", "role": "manager", "enterprise_id": 1, "name": "孙磊"}
ROLE_OF = {"web:1": "boss", "web:2": "manager", "web:3": "sales", "web:4": "sales", "web:6": "sales", "web:8": "manager"}
CHAT = "dash:1:4:c1"


@pytest.fixture
def world(monkeypatch):
    db, sink, _r = qfk.install(monkeypatch)
    db.add_user(1, 1, "13900000001", "老王", role="boss", open_id="ou_boss")
    db.add_user(2, 1, "chen@corp.com", "陈立", role="manager", open_id="ou_chen")
    db.add_user(3, 1, "13800000003", "李伟", open_id="ou_li")
    db.add_user(4, 1, "13800000004", "王芳", open_id="ou_wang")
    db.add_user(5, 1, "13800000005", "赵强", status="disabled")
    db.add_user(6, 1, "13800000006", "刘洋", open_id="ou_liu")
    db.add_user(8, 1, "13800000008", "孙磊", role="manager")
    monkeypatch.setattr(rbac, "role_of", lambda k: ROLE_OF.get(k, "default"))
    monkeypatch.setattr(rbac, "name_of", lambda k: "")
    monkeypatch.setenv("APPROVAL_GATE", "1")
    gov.use_memory()

    async def _no_redis():
        raise ConnectionError("no redis")
    monkeypatch.setattr(gov, "_redis", _no_redis)
    names: dict[str, Any] = {"v": {"安定片"}}

    async def _rn():
        return names["v"]
    from poc_pharma.shared import compute_guard
    monkeypatch.setattr(compute_guard, "restricted_names", _rn)

    async def _classes(eid, task):
        return (["VIP"] if "华康" in task else []), (["保健品"] if "维C" in task else [])
    monkeypatch.setattr(ar, "_classes", _classes)
    yield db, sink, names
    gov.use_pg()
    for v in gov._S.values():
        v.clear()
    for c in (qp._CACHE, qp._USERS, qp._IDS, org._CACHE):
        c.clear()
    qp._VER.update(ver=None, checked=0.0, loaded=0.0)
    org._VER.update(ver=None, checked=0.0, loaded=0.0)


async def _build(db) -> dict[int, int]:
    """老王(1) ← 陈立(2) ← 李伟(3) ← 王芳(4)；陈立 ← 刘洋(6)；老王 ← 孙磊(8)；赵强(5) 停用。部门：销售部 > 一组（王芳在一组）。"""
    pid = {}
    for uid in (1, 2, 3, 4, 5, 6, 8):
        pid[uid] = (await org.save_person(1, 1, {}, user_id=uid))["person_id"]
    for who, mgr in ((2, 1), (3, 2), (4, 3), (6, 2), (8, 1), (5, 1)):
        await org.save_person(1, 1, {"manager_person_id": pid[mgr]}, person_id=pid[who])
    sales = (await org.dept_op(1, 1, "create", name="销售部"))["dept_id"]
    g1 = (await org.dept_op(1, 1, "create", name="一组", parent_id=sales))["dept_id"]
    await org.save_person(1, 1, {"dept_id": g1}, person_id=pid[4])
    pid["sales"], pid["g1"] = sales, g1
    return pid


async def _rule(action: str, approvers: list[int], **cond: Any) -> int:
    snap = org_route.snap_for(1)
    r = ar.validate({"action": action, "approver_uids": approvers, "cond": cond, "name": f"{action}规则"}, snap)
    return await gov.insert_rule(1, r, by_uid=1)


async def _submit(task: str, uid: int = 4, agent: str = "sales", **kw: Any) -> int:
    return await ag.submit(f"dash:1:{uid}:c", agent, task, kw.pop("reason", "大额须经老板审批"), requester_uid=uid, **kw)


async def _clear_rules() -> None:
    gov._backend.rules.clear()
    await gov.refresh()


def _steps(db, t) -> list[tuple[Any, str]]:
    return [(s["approver_uid"], s["decision"]) for s in db.steps_of(t)]


async def _decide(user, t, action, step=None):
    return await d.approvals_decide(d.ApprovalDecideBody(ticket=t, action=action, step=step), user=dict(user))


# ── 对拍：改前的算法冻结一份 ───────────────────────────────────────────────────────────────
def _plan_baseline(snap, *, requester_uid, agent, measure):
    """e21aca1a 的 org_route.plan（逐字照抄·只把 helper 换成模块引用）。"""
    if org_route.never_delegate(agent, measure):
        return None
    if not snap or not (snap.get("people") or snap.get("depts")) or requester_uid is None:
        return None
    chain = org_route.approver_chain(snap, int(requester_uid))
    if not chain:
        return None
    mode = str((snap.get("settings") or {}).get("route_mode") or "stepwise")
    fyi: list[int] = []
    if mode == "direct":
        final = next((u for u in chain if org_route.covers(snap, u, measure)), None)
        approvers = [final]
        fyi = list(chain if final is None else chain[:chain.index(final)])
    else:
        mode = "stepwise"
        approvers = []
        for u in chain:
            approvers.append(u)
            if org_route.covers(snap, u, measure):
                break
        else:
            approvers.append(None)
    return {"route": mode, "fyi": fyi,
            "steps": [{"approver_uid": u, "power": org_route.power(snap, u, measure) if u is not None else None}
                      for u in approvers]}


async def test_对拍_没设规则_规则关着_没有事实_与改前逐字段相同(world, monkeypatch):
    db, _, _ = world
    await _build(db)
    await qp.set_limit(1, "user:2", "deal_amount", 50000, by_uid=1)
    snap = org._CACHE[1]
    measures = [None, {"item": "deal_amount", "value": 20000}, {"item": "deal_amount", "value": 90000},
                {"item": "margin_redline"}, {"item": "discount_pct", "value": 5}]
    facts = ar.sync_facts("sales", "给华康签 2万 的合同", "大额须经老板审批", None)

    def run() -> None:
        for mode in ("stepwise", "direct"):
            s2 = copy.deepcopy(snap)
            s2["settings"]["route_mode"] = mode
            monkeypatch.setitem(org._CACHE, 1, s2)
            for uid in (1, 2, 3, 4, 5, 6, 8, 99, None):
                for agent in ("sales", "client", "content_pub", "account", "orchestrator"):
                    for m in measures:
                        want = _plan_baseline(s2, requester_uid=uid, agent=agent, measure=m)
                        assert org_route.plan(s2, requester_uid=uid, agent=agent, measure=m) == want
                        assert org_route.plan(s2, requester_uid=uid, agent=agent, measure=m, facts=facts) == want
        monkeypatch.setitem(org._CACHE, 1, snap)
    run()                                                                # 没设规则
    await _rule("countersign", [8, 6], amount_min=1)
    monkeypatch.setenv("FF_APPROVAL_RULES", "0")
    run()                                                                # 规则关着
    monkeypatch.delenv("FF_APPROVAL_RULES")
    for uid in (3, 4, 6):                                                # 有规则但不给事实 = 原样
        assert org_route.plan(snap, requester_uid=uid, agent="sales", measure=None) == \
            _plan_baseline(snap, requester_uid=uid, agent="sales", measure=None)


async def test_没设规则_建单零额外读库_事实为空(world):
    db, _, _ = world
    await _build(db)
    assert await ac._rule_facts(1, "sales", "给华康签 30万 的合同", "大额须经老板审批", None) is None
    t = await _submit("给华康签 30万 的合同")
    assert all(s["power"] is None for s in db.steps_of(t)) and _steps(db, t) == [(3, "pending"), (2, "pending"),
                                                                                (None, "pending")]


# ── 指定审批人 ───────────────────────────────────────────────────────────────────────────
async def test_指定审批人_额度不够同意后交老板_指定老板等于只老板批_停用交老板(world):
    db, sink, _ = world
    await _build(db)
    await _rule("assign", [8], amount_min=10000, kinds=["deal"])
    t = await _submit("给华康签 2万 的合同")
    assert _steps(db, t) == [(8, "pending"), (None, "pending")] and db.tickets[t]["assignee_uid"] == 8
    can = org_route.can_decide(db.tickets[t], db.steps_of(t), 8, "manager", requester_uids={4},
                               snap=org_route.snap_for(1))
    assert can["forward"] and not can["approve"]
    t2 = await _submit("给华康签 5000 元的合同")                         # 金额不够 → 原来的链
    assert _steps(db, t2) == [(3, "pending"), (2, "pending"), (None, "pending")]
    await qp.set_limit(1, "user:8", "deal_amount", 100000, by_uid=1)
    t3 = await ag.submit("dash:1:4:c3", "sales", "x", "大额须经老板审批", requester_uid=4,
                         measure={"item": "deal_amount", "value": 30000})
    assert _steps(db, t3) == [(8, "pending")]
    await _clear_rules()
    await _rule("assign", [1], amount_min=10000)
    t4 = await _submit("给优选签 6万 的合同")
    assert db.tickets[t4]["route_mode"] == "legacy" and db.steps_of(t4) == []   # 指定老板 = 只老板批
    assert any(f"#{t4}" in x for x in sink.oncall)
    await _clear_rules()
    rid = await _rule("assign", [6], amount_min=10000)
    db.users[6]["status"] = "disabled"
    await org.refresh()
    t5 = await _submit("给优选签 7万 的合同")
    assert db.tickets[t5]["route_mode"] == "legacy"                        # 指定的人停用 → 交老板
    assert rid


# ── 追加一级 / 会签 ───────────────────────────────────────────────────────────────────────
async def test_会签_依次都同意才往下_额度够也不能在会签步终审_最后老板终审(world):
    db, sink, _ = world
    await _build(db)
    await qp.set_limit(1, "user:8", "deal_amount", 1_000_000, by_uid=1)   # 孙磊额度很大，也只能过目
    await _rule("countersign", [8, 6], amount_min=10000)
    t = await _submit("给华康签 2万 的合同")
    assert _steps(db, t) == [(3, "pending"), (2, "pending"), (8, "pending"), (6, "pending"), (None, "pending")]
    for who in (LI, CHEN):
        assert (await _decide(who, t, "approve"))["forwarded"]
    r = await _decide(SUN, t, "approve")
    assert r["forwarded"] and r["next"] == "刘洋"                          # 点「批准」也只是同意并上送
    st = ac.step_view(org_route.snap_for(1), db.steps_of(t)[2], {})
    assert st["rule_kind"] == "countersign" and st["rule_name"] == "countersign规则"
    assert (await _decide(LIU, t, "approve"))["boss_layer"]
    assert (await _decide(BOSS, t, "approve"))["status"] == "APPROVED"
    assert any("会签：孙磊 已同意；刘洋 已同意" in x for x in sink.web_to(4))


async def test_会签_任一驳回即整单驳回_回执写清谁批了谁没批(world):
    db, sink, _ = world
    await _build(db)
    await _rule("countersign", [8, 6], kinds=["deal"])
    t = await _submit("给华康签 2万 的合同")
    for who in (LI, CHEN, SUN):
        await _decide(who, t, "approve")
    r = await _decide(LIU, t, "reject")
    assert r["status"] == "REJECTED" and db.tickets[t]["status"] == "REJECTED"
    assert any("会签：孙磊 已同意；刘洋 驳回" in x for x in sink.web_to(4))


async def test_会签人里有终审人_终审交老板_有发起人本人跳过(world):
    db, _, _ = world
    await _build(db)
    await qp.set_limit(1, "user:3", "deal_amount", 50000, by_uid=1)      # 李伟额度够 → 原链 [李伟]
    t0 = await ag.submit("dash:1:4:c0", "sales", "a", "r", requester_uid=4, measure={"item": "deal_amount", "value": 20000})
    assert _steps(db, t0) == [(3, "pending")]
    await _rule("countersign", [3, 4, 8], kinds=["deal"])               # 王芳本人在会签里 → 跳过她
    t = await ag.submit("dash:1:4:c1", "sales", "b", "r", requester_uid=4, measure={"item": "deal_amount", "value": 20000})
    assert _steps(db, t) == [(3, "pending"), (8, "pending"), (None, "pending")]
    assert ar.review_only(db.steps_of(t)[0])


async def test_追加一级_按部门含下级_只能同意并上送(world):
    db, _, _ = world
    pid = await _build(db)
    await _rule("add_level", [8], dept_ids=[pid["sales"]])
    t = await _submit("给优选返点 3 个点", reason="返点须经老板审批")
    assert _steps(db, t) == [(3, "pending"), (2, "pending"), (8, "pending"), (None, "pending")]
    t2 = await _submit("给优选返点 2 个点", uid=6, reason="返点须经老板审批")   # 刘洋不在销售部
    assert _steps(db, t2) == [(2, "pending"), (None, "pending")]


async def test_类别条件_客户类别与产品类别(world):
    db, _, _ = world
    await _build(db)
    await _rule("add_level", [8], customer_class=["VIP"])
    await _rule("add_level", [6], product_class=["保健品"])
    t = await _submit("给华康报 维C 的价 2万")
    assert [s for s, _ in _steps(db, t)] == [3, 2, 8, 6, None]
    t2 = await _submit("给优选报 钙片 的价 2万")
    assert [s for s, _ in _steps(db, t2)] == [3, 2, None]


async def test_代批人替会签人批_也只能同意并上送(world, monkeypatch):
    db, _, _ = world
    await _build(db)
    await _rule("countersign", [8, 6], kinds=["deal"])
    t = await _submit("给华康签 2万 的合同")
    from poc_pharma.shared import delegation
    monkeypatch.setattr(delegation, "acting", lambda eid, delegator, uid: {"delegator_uid": delegator, "delegation_id": 5}
                        if (delegator, uid) == (3, 2) else None)
    monkeypatch.setattr(delegation, "power", lambda dd, m, eid, boss_layer=False: "approve")
    row, steps = db.tickets[t], db.steps_of(t)
    snap = org_route.snap_for(1)
    assert org_route.can_decide(row, steps, 2, "manager", requester_uids={4}, snap=snap)["approve"]   # 普通一级：照旧
    db.steps[(t, 1)]["decision"] = "forwarded"
    db.steps[(t, 2)]["decision"] = "forwarded"
    db.steps[(t, 3)]["decision"] = "pending"
    monkeypatch.setattr(delegation, "acting", lambda eid, delegator, uid: {"delegator_uid": delegator, "delegation_id": 5}
                        if (delegator, uid) == (8, 2) else None)
    db.tickets[t]["assignee_uid"] = 8
    can = org_route.can_decide(db.tickets[t], db.steps_of(t), 2, "manager", requester_uids={4}, snap=snap)
    assert can["forward"] and not can["approve"] and can.get("as_delegate")


# ── 永不下放 / 受管制品 / 总闸 ──────────────────────────────────────────────────────────────
async def test_永不下放类与受管制品不受规则影响(world):
    db, _, names = world
    await _build(db)
    await _rule("countersign", [8, 6], amount_min=1)
    await _rule("assign", [8], amount_min=1)
    t = await _submit("给华康签 安定片 2万 的合同")
    assert _steps(db, t) == [(3, "pending"), (2, "pending"), (None, "pending")]    # 受管制品：原来的链
    assert all("rule" not in (s["power"] or {}) for s in db.steps_of(t))
    t2 = await _submit("合规单 2万", reason="这个得先走合规核验哈～")
    assert _steps(db, t2) == [(3, "pending"), (2, "pending"), (None, "pending")]
    names["v"] = None                                                                 # 名单读不到 = 当涉及（从严）
    t3 = await _submit("给优选签 3万 的合同")
    assert _steps(db, t3) == [(3, "pending"), (2, "pending"), (None, "pending")]
    names["v"] = {"安定片"}
    for agent in ("content_pub", "account"):
        t4 = await _submit("发布 5万", agent=agent)
        assert db.tickets[t4]["route_mode"] == "legacy"
    t5 = await _submit("低于出厂价 5万", measure={"item": "margin_redline"})
    assert db.tickets[t5]["route_mode"] == "legacy"


async def test_总闸关_规则不生效(world, monkeypatch):
    db, _, _ = world
    await _build(db)
    await _rule("countersign", [8, 6], amount_min=1)
    monkeypatch.setenv("FF_APPROVAL_RULES", "0")
    t = await _submit("给华康签 2万 的合同")
    assert _steps(db, t) == [(3, "pending"), (2, "pending"), (None, "pending")]


# ── 校验 ─────────────────────────────────────────────────────────────────────────────────
async def test_校验_审批人在组织里_至少一个条件_会签人数_没组织不能设(world):
    db, _, _ = world
    with pytest.raises(gov.GovError):
        ar.validate({"action": "assign", "approver_uids": [8], "cond": {"amount_min": 1}}, None)
    pid = await _build(db)
    snap = org_route.snap_for(1)
    bad = [
        {"action": "assign", "approver_uids": [8], "cond": {}},                          # 没条件
        {"action": "assign", "approver_uids": [8, 6], "cond": {"amount_min": 1}},       # 指定只能一位
        {"action": "countersign", "approver_uids": [8], "cond": {"amount_min": 1}},     # 会签至少两位
        {"action": "countersign", "approver_uids": [8, 8], "cond": {"amount_min": 1}},
        {"action": "countersign", "approver_uids": [1, 8], "cond": {"amount_min": 1}},  # 老板不进会签
        {"action": "add_level", "approver_uids": [5], "cond": {"amount_min": 1}},       # 停用
        {"action": "add_level", "approver_uids": [99], "cond": {"amount_min": 1}},      # 不在组织里
        {"action": "add_level", "approver_uids": [8], "cond": {"amount_min": 5, "amount_max": 1}},
        {"action": "add_level", "approver_uids": [8], "cond": {"amount_min": -1}},
        {"action": "add_level", "approver_uids": [8], "cond": {"dept_ids": [99999]}},
        {"action": "add_level", "approver_uids": [8], "cond": {"kinds": ["nope"]}},
        {"action": "delete_all", "approver_uids": [8], "cond": {"amount_min": 1}},
    ]
    for b in bad:
        with pytest.raises(gov.GovError):
            ar.validate(b, snap)
    ok = ar.validate({"action": "countersign", "approver_uids": [8, 6], "cond": {"amount_min": "50000",
                                                                               "dept_ids": [pid["sales"]]}}, snap)
    assert ok["cond"] == {"amount_min": 50000.0, "dept_ids": [pid["sales"]]} and ok["name"] == "需要会签"
    assert "金额 ≥ ¥50,000" in ar.describe(ok, snap) and "孙磊、刘洋" in ar.describe(ok, snap)


# ── 组织变动重算 / 规则改动 ─────────────────────────────────────────────────────────────────
async def test_组织变动重算_规则加的步照旧只过目_停用规则后在途单跟着改(world):
    db, _, _ = world
    pid = await _build(db)
    rid = await _rule("countersign", [8, 6], amount_min=10000)
    t = await _submit("给华康签 2万 的合同")
    assert [s for s, _ in _steps(db, t)] == [3, 2, 8, 6, None]
    await org.save_person(1, 1, {"status": "left"}, person_id=pid[3])     # 李伟离开 → 当场改派
    await ac.after_org_change(1)
    pend = [s for s in db.steps_of(t) if s["decision"] == "pending"]
    assert [s["approver_uid"] for s in pend] == [2, 8, 6, None]
    assert ar.review_only(next(s for s in pend if s["approver_uid"] == 8))
    r = dict(gov.rules(1)[0])
    r["enabled"] = False
    await gov.update_rule(1, rid, r, by_uid=1)
    await ac.reconcile(1)
    assert [s["approver_uid"] for s in db.steps_of(t) if s["decision"] == "pending"] == [2, None]


# ── 试算 / 接口 ──────────────────────────────────────────────────────────────────────────
async def test_规则试算_接批4_只读_受管制品单不变(world, monkeypatch):
    db, _, _ = world
    await _build(db)
    snap = org._CACHE[1]
    data = {"eid": 1, "users": [{"user_id": u, "name": n, "role": "sales", "status": "active", "feishu_open_id": ""}
                                 for u, n in ((1, "老王"), (2, "陈立"), (3, "李伟"), (4, "王芳"), (6, "刘洋"), (8, "孙磊"))],
            "approvals": [{"ticket_id": 1, "agent": "sales", "reason": "大额", "status": "APPROVED", "requester_uid": 4,
                           "route_mode": "chain", "measure": None, "created_at": None,
                           "_facts": ar.sync_facts("sales", "给华康签 2万 的合同", "大额", None)},
                          {"ticket_id": 2, "agent": "sales", "reason": "大额", "status": "APPROVED", "requester_uid": 4,
                           "route_mode": "chain", "measure": None, "created_at": None,
                           "_facts": {**ar.sync_facts("sales", "安定片 2万", "大额", None), "restricted": True}}],
            "events": [], "activity_on": True, "days": 30}
    ch = rs.validate([{"kind": "approval_rule", "op": "add",
                       "rule": {"action": "countersign", "approver_uids": [8, 6], "cond": {"amount_min": 10000}}}])
    ch = [{**c, "rule": ar.validate(c["rule"], snap)} for c in ch]
    before = copy.deepcopy(gov._S["rules"])
    out = rs.compare(data, ch)
    assert gov._S["rules"] == before                                         # 影子换回
    assert out["approvals_changed_n"] == 1 and out["approvals_changed"][0]["ticket_id"] == 1
    assert out["approvals_changed"][0]["after"] == ["李伟", "陈立", "孙磊", "刘洋", "老板"]
    assert any("受管制品类" in n for n in out["notes"])
    with pytest.raises(rs.SimError):
        rs.validate([{"kind": "approval_rule", "op": "boom"}])


async def test_接口_只老板再验身_保存后在途单重算_停用(world):
    db, _, _ = world
    await _build(db)
    for route in ga.router.routes:
        if route.path == "/api/dashboard/governance/rules" and "POST" in route.methods:
            assert d._boss_only_stepup in {dep.call for dep in route.dependant.dependencies}
    r = await ga.gov_rule_save(ga.GovRuleBody(action="add_level", approver_uids=[8], cond={"amount_min": 10000}), user=BOSS)
    assert r["ok"] and "孙磊" in r["text"]
    listed = await ga.gov_rules(user=BOSS)
    assert listed["has_org"] and listed["items"][0]["text"] and {p["user_id"] for p in listed["options"]["people"]} >= {8}
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as e:
        await ga.gov_rule_save(ga.GovRuleBody(action="add_level", approver_uids=[5], cond={"amount_min": 1}), user=BOSS)
    assert e.value.status_code == 400
    with pytest.raises(HTTPException) as e:
        await ga.gov_rule_save(ga.GovRuleBody(rule_id=999, action="add_level", approver_uids=[8], cond={"amount_min": 1}),
                               user=BOSS)
    assert e.value.status_code == 404
    await ga.gov_rule_save(ga.GovRuleBody(rule_id=r["rule_id"], action="add_level", approver_uids=[8],
                                          cond={"amount_min": 10000}, enabled=False), user=BOSS)
    assert not ar.active(1)


def test_接线_会签判定只认库里的审批步_源码锁():
    src = inspect.getsource(org_route.can_decide)
    assert "_review_only(cur)" in src
    assert "approval_rules" not in inspect.getsource(ag.consume_approved)
    for mod in ("margin_gate", "risk_control", "rx_filter", "rx_scrub", "rx_categories"):
        from importlib import import_module
        assert "approval_rules" not in inspect.getsource(import_module(f"poc_pharma.shared.{mod}"))
