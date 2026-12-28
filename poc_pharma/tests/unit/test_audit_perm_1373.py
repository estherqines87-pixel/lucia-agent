"""权限与审批（两条）修复的回归锁。

真库读回的 measure 是 JSON 文字（asyncpg 不解码 jsonb）——内存库原来读出去的是字典，单测全绿、真库上「额度够的上级终审
   /代批」整段失效、红线单还能开临时破例。现在内存库读出口默认给 JSON 文字（_approval_fakedb.ChainDB.jsonb_text），列
   表查询按 SELECT 的列回——本文件与~4 的旧锁都跑在真库形状上。审批列表不取 measure → 列表按钮画错、老板代批人「待我审
   批」恒空。最后一级是额度够的上级时超时既不上送也不催。
改价单批准 / 续办时不复核出厂价；管理员把自己设成上级 / 认领未进组织账号；管理员下发在对象调出范围后仍生效；老板代批人
   收到所有只老板批新单全文；额度类临时破例在底子额度内也被占掉。空角色当老板 / 代批人待批数 / 代批终审与改派竞态 / 两
   次重算并发 / 一人替两位老板代批 / 撤销整批导入永不下放 /列表按飞书身份认发起人 / 建单持连接再取连接 / 催办巡检按企
   业轮流 / 这一级的人已离开 / 改派失败留痕 /建表 SQL 无开发史 / 总闸关时在途逐级单回到老板「待我审批」。
"""
from __future__ import annotations

import copy
import inspect
import json
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from poc_pharma import dashboard_api as d
from poc_pharma import org_api
from poc_pharma.shared import approval_chain as ac
from poc_pharma.shared import approval_gate as ag
from poc_pharma.shared import capability_policy as cp
from poc_pharma.shared import delegation as dg
from poc_pharma.shared import org, org_policy, org_route, rbac, runtime_flags
from poc_pharma.shared import org_grants as og
from poc_pharma.shared import quota_gate as qg
from poc_pharma.shared import quota_policy as qp
from poc_pharma.shared import temp_exceptions as te
from poc_pharma.shared.kb_tool import current_chat_id
from poc_pharma.tests.unit import _phase4_fakedb as p4
from poc_pharma.tests.unit import test_org_phase4_1112 as t4

BOSS, CHEN, LI, SUN, ZHOU = t4.BOSS, t4.CHEN, t4.LI, t4.SUN, t4.ZHOU
CHAT = t4.CHAT
_As, _build, _submit, _decide, _q, _deleg, _steps, _events = (t4._As, t4._build, t4._submit, t4._decide, t4._q,
                                                              t4._deleg, t4._steps, t4._events)
BOSS_ONLY = {"item": "boss_only", "value": None}


@pytest.fixture
def world(monkeypatch):
    """同 的世界（孙磊多绑一个飞书身份 ou_sun·另有第二位老板老李 12 不在组织里）：老王(1·老板) ← 陈立(2·销售部) ← 李伟(3·华东
    组) ← 王芳(4·华东组)；陈立 ← 刘洋(6·华东组)；老王 ← 孙磊(8·运营部) ← 周敏(7·运营部)；赵强(5) 停用；别家：别家老板
    (9) ← 别家经理(10) ← 别家员工(11)。"""
    db, sink, redis = p4.install(monkeypatch)
    for uid, eid, acct, name, role, kw in (
            (1, 1, "13900000001", "老王", "boss", {"open_id": "ou_boss"}),
            (2, 1, "chen@corp.com", "陈立", "manager", {"open_id": "ou_chen", "wecom": "chen"}),
            (3, 1, "13800000003", "李伟", "sales", {"open_id": "ou_li", "wecom": "li"}),
            (4, 1, "13800000004", "王芳", "sales", {"open_id": "ou_wang"}),
            (5, 1, "13800000005", "赵强", "sales", {"status": "disabled"}),
            (6, 1, "13800000006", "刘洋", "sales", {"open_id": "ou_liu"}),
            (7, 1, "13800000007", "周敏", "ops", {}),
            (8, 1, "13800000008", "孙磊", "manager", {"open_id": "ou_sun"}),
            (9, 2, "18600000099", "别家老板", "boss", {}),
            (10, 2, "18600000010", "别家经理", "manager", {}),
            (11, 2, "18600000011", "别家员工", "sales", {}),
            (12, 1, "13900000012", "老李", "boss", {}),
            (13, 1, "13800000013", "钱多", "sales", {})):
        db.add_user(uid, eid, acct, name, role=role, **kw)
    monkeypatch.setattr(rbac, "role_of", lambda k: {**t4.ROLE_OF, "web:12": "boss", "web:13": "sales"}.get(k, "default"))
    monkeypatch.setattr(rbac, "name_of", lambda k: "")
    monkeypatch.setattr(rbac, "_DISABLED", {"web:5"})
    monkeypatch.setattr(runtime_flags, "is_on", lambda name, default=None: name == "FF_RBAC" or bool(default))
    yield db, sink, redis
    p4.reset_caches()


async def _err(coro: Any) -> HTTPException:
    with pytest.raises(HTTPException) as e:
        await coro
    return e.value


# ── 真库形状：measure / payload 是 JSON 文字 ───────────────────────────────────────────
def test_共用解析_字典_文字_字节都认_坏值当没有():
    assert org_policy.jsonb_dict({"item": "deal_amount", "value": 1}) == {"item": "deal_amount", "value": 1}
    assert org_policy.jsonb_dict('{"item": "discount_pct", "value": 12.5}') == {"item": "discount_pct", "value": 12.5}
    assert org_policy.jsonb_dict(b'{"a": 1}') == {"a": 1}
    for bad in ("not json", "[1, 2]", "null", 3, None):
        assert org_policy.jsonb_dict(bad) is None
    assert org_policy.measure_of({"measure": '{"item": "x"}'}) == {"item": "x"}
    assert org_policy.measure_unreadable({"measure": "坏了"}) and not org_policy.measure_unreadable({"measure": None})
    row = ag.decode_row({"measure": '{"item": "deal_amount", "value": 5}', "payload": '{"kind": "status"}', "x": "1"})
    assert row == {"measure": {"item": "deal_amount", "value": 5}, "payload": {"kind": "status"}, "x": "1"}
    # 红线判定：JSON 文字也认；有值却认不出 → 当红线（宁严·只老板）
    assert org_route.never_delegate("sales", '{"item": "margin_redline"}') is True
    assert org_route.never_delegate("sales", "坏了") is True
    assert org_route.never_delegate("sales", '{"item": "discount_pct", "value": 3}') is False
    assert org_route.never_delegate("sales", None) is False


async def test_内存库是真库形状_jsonb读出去是文字_列表按选的列回(world):
    db, _, _ = world
    await _build(db)
    t = await _submit("给华康让价 10%", uid=4, chat="dash:1:4:a", measure={"item": "discount_pct", "value": 10})
    assert isinstance(db.tickets[t]["measure"], dict)                         # 存的是字典（断言不用改）
    assert isinstance(db.out(db.tickets[t])["measure"], str)                  # 读出去是 JSON 文字（与 asyncpg 一致）
    assert all(isinstance(s["power"], (str, type(None))) for s in [db.out(x) for x in db.steps_of(t)])
    row = await ag.get_request(t, eid=1)
    assert row["measure"] == {"item": "discount_pct", "value": 10.0} or row["measure"]["item"] == "discount_pct"
    lst = await ag.list_requests("PENDING", eid=None)
    assert isinstance(next(r for r in lst if r["ticket_id"] == t)["measure"], dict)   # 列表也取了 measure 并解析
    assert "measure" in ac.LIST_COLS.split(", ")[-1] and "requester_uid, measure" in inspect.getsource(ag.list_requests)


async def test_真库形状_额度够的上级能终审_网页与飞书口令都行(world):
    db, _, _ = world
    await _build(db)
    await _q("user:2", "discount_pct", 20)
    t = await _submit("给华康让价 10%", uid=4, chat="dash:1:4:a", measure={"item": "discount_pct", "value": 10})
    assert [s["approver_uid"] for s in db.steps_of(t)] == [3, 2]
    await _decide(LI, t, "forward")
    out = await _decide(CHEN, t, "approve")
    assert out["status"] == "APPROVED" and db.tickets[t]["status"] == "APPROVED"
    t2 = await _submit("给华康让价 12%", uid=4, chat="dash:1:4:b", measure={"item": "discount_pct", "value": 12})
    await _decide(LI, t2, "forward")
    reply, done = await ac.decide_by_text(uid=2, eid=1, approved=True, ticket=t2, comment="", by="陈立")
    assert done is not None and done["status"] == "APPROVED" and "已批准" in reply
    detail = await d.approval_detail(t2, user=dict(CHEN))
    assert detail["status"] == "APPROVED"


async def test_真库形状_代批人按额度终审_老板代批人待我审批不再恒空_待批数按过滤后(world):
    db, _, _ = world
    await _build(db)
    await _deleg(1, 8, caps={"discount_pct": 20})
    t = await _submit("给华康让价 15%", uid=2, chat="dash:1:2:b", measure={"item": "discount_pct", "value": 15})
    t2 = await _submit("给华康让价 25%", uid=2, chat="dash:1:2:c", measure={"item": "discount_pct", "value": 25})
    lst = await d.approvals_list(box="mine", user=dict(SUN))
    ids = {x["ticket"] for x in lst["items"]}
    assert t in ids and t2 not in ids                                        # 原来 measure 没取 → 一张都不在
    assert lst["pending"] == sum(1 for x in lst["items"] if x["status"] == "PENDING") == 1
    out = await _decide(SUN, t, "approve")
    assert out["status"] == "APPROVED" and out["by"] == "孙磊（代老王批）"


async def test_真库形状_红线单不能开临时破例(world):
    db, _, _ = world
    await _build(db)
    tm = await _submit("【报价单审批】给客户 华康出报价单：A", chat="dash:1:3:m", measure={"item": "margin_redline"})
    row = await ag.get_request(tm, eid=1)
    assert row["measure"] == {"item": "margin_redline"}
    e = await _err(_decide(BOSS, tm, "approve_exception", exception={"kind": "quota", "key": "discount_pct", "value": 5}))
    assert e.status_code == 403 and e.detail == te.MSG["never"]
    raw = {**dict(db.tickets[tm]), "measure": json.dumps({"item": "margin_redline"})}   # 直接拿文字形状进来也一样
    with pytest.raises(te.ExceptionError) as e2:
        await te.validate(raw, dict(BOSS), {"kind": "quota", "key": "discount_pct", "value": 5})
    assert e2.value.key == "never"
    raw2 = {**dict(db.tickets[tm]), "measure": "坏了"}                                      # 认不出 → 当红线
    with pytest.raises(te.ExceptionError):
        await te.validate(raw2, dict(BOSS), {"kind": "quota", "key": "discount_pct", "value": 5})


def test_判定三处都认文字形状():
    row = {"ticket_id": 1, "status": "PENDING", "route_mode": "legacy", "agent": "sales", "assignee_uid": None,
           "enterprise_id": 1, "measure": '{"item": "margin_redline"}'}
    assert org_route.can_decide(row, [], 8, "manager", requester_uids=set()) == \
        {"approve": False, "forward": False, "reject": False, "step": None}
    d1 = {"delegation_id": 1, "delegator_uid": 1, "delegate_uid": 8, "caps": {"discount_pct": 20.0},
          "allow_unmeasured": False}
    assert dg.power(d1, '{"item": "discount_pct", "value": 10}', 1, boss_layer=True) == "approve"
    assert dg.power(d1, '{"item": "margin_redline"}', 1, boss_layer=True) is None
    assert dg.power(d1, "坏了", 1, boss_layer=True) is None


# ── 最后一级是额度够的上级：超时追加老板层上送；上送不成退回催办 ─────────────────────────────
async def test_超时_最后一级是额度够的上级_追加老板层上送(world):
    db, sink, _ = world
    await _build(db)
    await _q("user:2", "discount_pct", 20)
    t = await _submit("给华康让价 10%", uid=3, chat="dash:1:3:t", measure={"item": "discount_pct", "value": 10})
    assert [s["approver_uid"] for s in db.steps_of(t)] == [2]                # 链上只有陈立一级（后面没有老板层）
    db.steps[(t, 1)]["started_at"] = p4._now() - timedelta(hours=50)
    stat = await ac.sweep()
    assert stat["timed_out"] == 1
    assert _steps(db, t) == [(2, "timeout_up", None, None), (None, "pending", None, None)]
    assert db.tickets[t]["assignee_uid"] is None and any(f"#{t}" in x and "超时" in x for x in sink.oncall)


async def test_超时上送不成_退回催办这一级(world, monkeypatch):
    db, sink, _ = world
    await _build(db)
    await _q("user:2", "discount_pct", 20)
    t = await _submit("给华康让价 10%", uid=3, chat="dash:1:3:t", measure={"item": "discount_pct", "value": 10})
    db.steps[(t, 1)]["started_at"] = p4._now() - timedelta(hours=50)

    async def _boom(*a: Any, **k: Any) -> Any:
        raise ac.ChainError("stale_step", 409)
    monkeypatch.setattr(ac, "advance", _boom)
    stat = await ac.sweep()
    assert stat["timed_out"] == 0 and stat["reminded"] == 1
    assert any(f"#{t}" in x and "超过一天" in x for x in sink.web_to(2))
    assert db.steps[(t, 1)]["reminded_at"] is not None


# ── 改价单批准 / 续办时复核出厂价 ─────────────────────────────────────────────────────
async def test_放行复核_只认带额度数字且非老板批的单(world):
    db, _, _ = world
    await _build(db)
    await _q("user:2", "discount_pct", 20)
    await _deleg(1, 8, caps={"discount_pct": 20})
    t = await _submit("给华康让价 10%", uid=3, chat="dash:1:3:r1", measure={"item": "discount_pct", "value": 10})
    await _decide(CHEN, t, "approve")
    assert await ag.needs_price_recheck(t) is True                            # 上级按额度批的
    t2 = await _submit("给华康让价 11%", uid=3, chat="dash:1:3:r2", measure={"item": "discount_pct", "value": 11})
    await _decide(BOSS, t2, "approve")
    assert await ag.needs_price_recheck(t2) is False                          # 老板越级批的
    t3 = await _submit("给华康让价 12%", uid=2, chat="dash:1:2:r3", measure={"item": "discount_pct", "value": 12})
    await _decide(SUN, t3, "approve")
    assert await ag.needs_price_recheck(t3) is True                           # 老板的代批人批的
    t4_ = await _submit("这单特批，客户华康 3 个点", uid=2, chat="dash:1:2:r4")
    await _decide(BOSS, t4_, "approve")
    assert await ag.needs_price_recheck(t4_) is False                         # 没数字的单
    db.fail = True
    assert await ag.needs_price_recheck(t) is True                            # 查不了 → 宁严（调用方重算）
    db.fail = False


async def test_改价续办_价格条件变了_作废放行改建只老板能批的单(monkeypatch):
    from poc_pharma.agents.client.capabilities import price_admin as cap
    from poc_pharma.feishu import colleague
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setattr(cap, "_grace_open", AsyncMock(return_value=True))
    monkeypatch.setattr(cap, "_grace_tid", AsyncMock(return_value=55))
    recheck = AsyncMock(return_value=True)
    monkeypatch.setattr(ag, "needs_price_recheck", recheck)
    closed = AsyncMock()
    monkeypatch.setattr(ag, "close_grace", closed)
    monkeypatch.setattr(ag, "consume_approved", AsyncMock(return_value=None))
    sub = AsyncMock(return_value=77)
    monkeypatch.setattr(ag, "submit", sub)
    monkeypatch.setattr(cap, "_actor", lambda: ("web:3", "sales", "李伟"))
    monkeypatch.setattr(colleague, "chat_kind", AsyncMock(return_value="p2p"))

    async def _gone() -> dict[str, Any] | None:      # 此刻再算：改完已低于出厂价 → 算不出
        return None

    async def _fine() -> dict[str, Any] | None:
        return {"item": "discount_pct", "value": 8.0}
    tok = current_chat_id.set("dash:1:3:p")
    try:
        r = await cap._gate("【改价】把产品 P1 的活动价设为 批发价 9", _gone)
        assert r["status"] == "pending_approval" and r["ticket"] == 77 and r.get("recheck") is True
        assert sub.await_args.kwargs["measure"] == BOSS_ONLY and sub.await_args.args[3] == cap._RECHECK_REASON
        closed.assert_awaited_with("dash:1:3:p", 55)
        assert "老板本人" in r["reply"] and "¥" not in r["reply"]                # 不出现任何价格数字
        assert await cap._gate("【改价】同一句", _fine) is None                   # 此刻还算得出 → 照办
        assert await cap._gate("【改价】同一句", {"item": "discount_pct", "value": 3}) is None
        recheck.return_value = False                                             # 老板批的单：不重算、直接办
        assert await cap._gate("【改价】同一句", _gone) is None
        assert await cap._gate("【改价】同一句", None) is None
    finally:
        current_chat_id.reset(tok)


async def test_价格页导入_上级批过_执行前重算不成立_不执行改建只老板单(monkeypatch):
    from poc_pharma import price_api
    from poc_pharma.shared import price_page_approval as ppa
    monkeypatch.setattr(ag, "needs_price_recheck", AsyncMock(return_value=True))
    monkeypatch.setattr(price_api, "_import_measure", AsyncMock(return_value=None))
    sub = AsyncMock(return_value={"ok": True, "ticket_id": 88})
    monkeypatch.setattr(ppa, "submit", sub)
    marks: list[tuple[int, dict[str, Any]]] = []

    async def _mark(t: int, **f: Any) -> bool:
        marks.append((t, f))
        return True
    notes: list[str] = []

    async def _notify(text: str, eid: Any) -> None:
        notes.append(text)
    applied = AsyncMock(return_value={"summary": "x"})
    monkeypatch.setattr(ppa, "_mark", _mark)
    monkeypatch.setattr(ppa, "_notify", _notify)
    monkeypatch.setattr(ppa, "apply", applied)
    payload = {"kind": "import_commit", "rows": [{"action": "price", "product_id": "P1", "wholesale": 9}],
               "filename": "a.xlsx", "effective_from": "", "resume_state": "x"}
    row = {"ticket_id": 31, "enterprise_id": 1, "requester": "chen@corp.com", "requester_uid": 2,
           "task_text": "价格页·导入「a.xlsx」1 条价格", "payload": json.dumps(payload), "decided_by_approver": True,
           "comment": ""}
    await ppa._run(dict(row), approved=True, by="陈立")
    applied.assert_not_awaited()
    a = sub.await_args
    assert a.args[1] == "import_commit" and a.kwargs["measure"] == BOSS_ONLY
    assert "kind" not in a.args[2] and "resume_state" not in a.args[2] and a.args[2]["rows"] == payload["rows"]
    assert a.args[0]["user_id"] == 2 and a.args[0]["account"] == "chen@corp.com"
    assert marks == [(31, {"exec_error": "价格条件有变，已转老板审批 #88"})] and "#88" in notes[0]
    marks.clear()
    monkeypatch.setattr(price_api, "_import_measure", AsyncMock(return_value={"item": "price_change_pct", "value": 3}))
    await ppa._run(dict(row), approved=True, by="陈立")
    applied.assert_awaited()                                                   # 还算得出 → 照常执行


async def test_撤销整批价格导入永不下放_代批人与上级都碰不到(world):
    db, _, _ = world
    await _build(db)
    from poc_pharma.shared import price_page_approval as ppa
    await _deleg(1, 8, caps={"discount_pct": 20, "price_change_pct": 50, "deal_amount": 1e6}, allow_unmeasured=True)
    res = await ppa.submit(dict(LI), "import_undo", {"batch_id": 9}, "价格页·撤销导入批次 #9",
                           measure=dict(org_policy.BOSS_ONLY_MEASURE))
    t = int(res["ticket_id"])
    assert db.tickets[t]["route_mode"] == "legacy" and db.tickets[t]["measure"] == BOSS_ONLY   # 李伟有上级也不逐级走
    row = await ag.get_request(t, eid=1)
    assert not any(org_route.can_decide(row, [], 8, "manager", requester_uids={3})[k]
                   for k in ("approve", "forward", "reject"))
    assert "boss_only" in org_policy.NEVER_KEYS and org_policy.NEVER_KEYS == org_route.REDLINE_ITEMS


# ── 管理员：不能把自己设成上级 / 第二上级；认领未进组织账号只给老板；导入同口径 ──────────────────
async def test_管理员不能把自己设成上级_不能认领未进组织账号_导入同口径(world):
    db, _, _ = world
    b = await _build(db)
    await t4._admin(db, b, dept_ids=[b["d2"], b["d3"]])                      # 周敏自己（运营部）也在范围里
    pid = b["pid"]
    for k in ("manager_person_id", "dotted_person_id"):
        e = await _err(org_api.org_person(org_api.PersonBody(person_id=pid[4], **{k: pid[7]}), user=dict(ZHOU)))
        assert e.status_code == 403 and e.detail == og.MSG["org_scope_self_manager"], k
    ok = await org_api.org_person(org_api.PersonBody(person_id=pid[4], manager_person_id=pid[6]), user=dict(ZHOU))
    assert ok["ok"]                                                           # 选范围里的别人当上级：照常
    e = await _err(org_api.org_person(org_api.PersonBody(user_id=13, dept_id=b["d2"]), user=dict(ZHOU)))
    assert e.status_code == 403 and e.detail == og.MSG["org_scope_claim"]   # 钱多还没进组织架构：只老板能加
    ph = (await org.save_person(1, 1, {"display_name": "待招销售", "dept_id": b["d2"]}))["person_id"]
    e = await _err(org_api.org_person(org_api.PersonBody(person_id=ph, user_id=13), user=dict(ZHOU)))
    assert e.detail == og.MSG["org_scope_claim"]                             # 把占位对上账号也算认领
    assert (await org_api.org_person(org_api.PersonBody(user_id=13, dept_id=b["d2"]), user=dict(BOSS)))["ok"]
    # 导入：同一套规矩（生效前在内存里比）
    snap = await og._fresh_snap(1)
    check = og.import_scope_check({"dept_ids": [b["d2"], b["d3"]]}, 7)
    fin = copy.deepcopy(snap)
    fin["people"][pid[3]]["manager_person_id"] = pid[7]
    with pytest.raises(og.GrantError):
        check(snap, fin)
    ph2 = (await org.save_person(1, 1, {"display_name": "待招二", "dept_id": b["d2"]}))["person_id"]
    db.add_user(14, 1, "13800000014", "孙二", role="sales")
    snap = await og._fresh_snap(1)
    fin2 = copy.deepcopy(snap)
    fin2["people"][ph2]["user_id"] = 14
    with pytest.raises(og.GrantError):
        check(snap, fin2)
    fin3 = copy.deepcopy(snap)
    fin3["people"][pid[4]]["title"] = "资深销售"                               # 范围内正常改：照常
    check(snap, fin3)


# ── 管理员下发：对象调出范围后当场不算数 ────────────────────────────────────────────────
async def test_管理员下发_对象调出范围后当场不算数(world):
    db, _, _ = world
    b = await _build(db)
    await t4._admin(db, b)
    await t4._grant_q(ZHOU, 4, "deal_amount", 80000)
    await t4._grant_c(ZHOU, 4, "biz_data", True)
    tool = sorted(cp.GROUPS["biz_data"][2])[0]
    assert qp.effective(4, "deal_amount", eid=1) == 80000 and cp.decide("web:4", "sales", tool) is True
    await org.save_person(1, 1, {"dept_id": b["d3"]}, person_id=b["pid"][4])   # 王芳调到运营部（周敏范围外）
    await og.refresh()
    assert qp.effective(4, "deal_amount", eid=1) == 0                      # 原来照样 80000
    assert cp.decide("web:4", "sales", tool) is False
    assert (1, "user:4", "deal_amount") in db.quota                          # 数据保留（老板可一键清）
    await org.save_person(1, 1, {"dept_id": b["d2"]}, person_id=b["pid"][4])   # 调回来：当场恢复
    assert qp.effective(4, "deal_amount", eid=1) == 80000 and cp.decide("web:4", "sales", tool) is True
    assert og.target_under(1, 7, 4, "quota", "discount_pct") == (False, False)   # 范围不含这一项 = 不在范围
    assert og.target_under(1, 7, 99, "quota", "deal_amount") == (False, False)


async def test_上级下发_对象不在团队里当场不算数(world):
    db, _, _ = world
    b = await _build(db)
    await org.save_settings(1, 1, {"superiors_can_grant": True})
    await _q("user:2", "discount_pct", 10)
    await t4._grant_q(CHEN, 3, "discount_pct", 8)
    assert qp.effective(3, "discount_pct", eid=1) == 8
    await org.save_person(1, 1, {"manager_person_id": b["pid"][8]}, person_id=b["pid"][3])   # 绕过当场收回：只改组织
    assert qp.effective(3, "discount_pct", eid=1) == 0


# ── 老板代批人只收到他真能处理的新单 ─────────────────────────────────────────────────────
async def test_老板代批人只收他能处理的新单通知(world):
    db, sink, _ = world
    await _build(db)
    await _deleg(1, 8, caps={"discount_pct": 20})

    def got(t: int) -> bool:
        return any(f"新审批单 #{t}" in x for x in sink.web_to(8))
    t1 = await _submit("给华康让价 15%", uid=2, chat="dash:1:2:n1", measure={"item": "discount_pct", "value": 15})
    t2 = await _submit("给华康让价 25%", uid=2, chat="dash:1:2:n2", measure={"item": "discount_pct", "value": 25})
    t3 = await _submit("这单走特批，客户华康 3 个点", uid=2, chat="dash:1:2:n3")
    t4_ = await _submit("申请删除账户 13800000004", uid=4, chat="dash:1:4:n4", agent="account")
    t5 = await _submit("【报价单审批】给客户 华康出报价单：A", uid=2, chat="dash:1:2:n5", measure={"item": "margin_redline"})
    t6 = await _submit("给华康让价 10%", uid=8, chat="dash:1:8:n6", measure={"item": "discount_pct", "value": 10})
    assert got(t1)
    for t in (t2, t3, t4_, t5, t6):                                        # 超额 / 没数字 / 删账户 / 红线 / 他自己发起的
        assert not got(t), t
    assert all(any(f"#{t}" in x for x in sink.oncall) for t in (t1, t2, t3, t4_, t5))   # 老板照旧全收


# ── 额度类临时破例：底子额度够时普通放行，不占「只用 1 次」───────────────────────────────────
async def test_额度类破例_底子额度够时普通放行不占一次(world):
    db, _, _ = world
    await _build(db)
    await _q("user:2", "discount_pct", 20)
    await _q("user:3", "discount_pct", 10)
    t = await _submit("给华康让价 15%", uid=3, chat=CHAT, measure={"item": "discount_pct", "value": 15})
    out = await _decide(CHEN, t, "approve_exception",
                        exception={"kind": "quota", "key": "discount_pct", "value": 18, "max_uses": 1})
    eid_ = out["exception"]["id"]
    r0 = qp.check("discount_pct", 8, uid=3, eid=1, chat_id=CHAT)
    assert r0["status"] == qp.PASS and r0["source"] == "user" and "exception" not in r0
    with _As(3, CHAT):
        r1 = await qg.tool_check("discount_pct", 8)
        assert r1["status"] == qp.PASS and "exception_code" not in r1 and db.excs[eid_]["used_count"] == 0
        r2 = await qg.tool_check("discount_pct", 16)
        assert r2["status"] == qp.PASS and r2.get("exception_code") and db.excs[eid_]["used_count"] == 1
        assert (await qg.tool_check("discount_pct", 16))["status"] == qp.OVER    # 用完了：照常拦
        assert (await qg.tool_check("discount_pct", 9))["status"] == qp.PASS     # 底子额度内照常放行


async def test_空角色不当老板(world):
    db, _, _ = world
    await _build(db)
    for u in ({}, {"role": None}, {"role": ""}, {"role": "manager"}):
        assert d._boss_path(u) is False
    assert d._boss_path({"role": "boss"}) is True
    t = await _submit("这单走特批，客户华康 3 个点", uid=2, chat="dash:1:2:x")
    e = await _err(_decide({"user_id": 2, "enterprise_id": 1, "name": "陈立"}, t, "approve"))
    assert e.status_code == 404 and db.tickets[t]["status"] == "PENDING"     # 原来空角色走老板原路直接批掉


async def test_老板层代批终审_与改派互斥(world):
    db, _, _ = world
    await _build(db)
    await _deleg(1, 8, caps={"discount_pct": 20})
    t = await _submit("给华康让价 15%", uid=2, chat="dash:1:2:y", measure={"item": "discount_pct", "value": 15})
    row = await ag.get_request(t, eid=1)
    can = org_route.can_decide(row, [], 8, "manager", requester_uids={2})
    assert can["approve"] and can["as_delegate"]["legacy"]
    db.tickets[t]["assignee_uid"] = 3                                        # 这一刻组织重算把单子派给了某位上级
    done = await ac.finalize(row, approved=True, by="孙磊（代老王批）", comment="", eid=1, uid=8, act=ac.act_as(can, 8))
    assert done is None and db.tickets[t]["status"] == "PENDING"
    assert await ag.decide(t, approved=True, by="老王", eid=1) is not None   # 老板本人不受这一条影响


async def test_两次组织重算并发_锁内按最新步骤_不重复插步骤(world):
    db, _, _ = world
    b = await _build(db)
    t = await _submit("这单走特批，客户华康 3 个点", uid=4, chat="dash:1:4:z")
    assert [s["approver_uid"] for s in db.steps_of(t)] == [3, 2, None]
    row = await ag.get_request(t, eid=1)
    stale = await ac.load_steps(t)
    await org.save_person(1, 1, {"status": "left"}, person_id=b["pid"][2])   # 陈立离开：链变成 李伟 → 老板
    assert await ac._reroute_one(dict(row), copy.deepcopy(stale)) is True
    assert await ac._reroute_one(dict(row), copy.deepcopy(stale)) is False   # 第二次（锁前读的旧步骤）：不再插一遍
    pend = [s["approver_uid"] for s in db.steps_of(t) if s["decision"] == "pending"]
    assert pend == [3, None]


async def test_一人替两位老板代批_按这张单的项挑额度表(world):
    db, _, _ = world
    await _build(db)
    await _deleg(1, 8, caps={"deal_amount": 100000, "gift_spend": 50})     # 老王：两项（不含让价）
    await _deleg(12, 8, caps={"discount_pct": 20})                          # 老李：一项（让价）
    await og.refresh()
    t = await _submit("给华康让价 15%", uid=2, chat="dash:1:2:w", measure={"item": "discount_pct", "value": 15})
    row = await ag.get_request(t, eid=1)
    can = org_route.can_decide(row, [], 8, "manager", requester_uids={2})
    assert can["approve"] and can["as_delegate"]["for_uid"] == 12            # 原来挑额度项多的老王那条 → 批不了
    assert dg.boss_acting(1, 8)["delegator_uid"] == 1                       # 只问「是不是」：与原来一样


async def test_列表_自己不能批自己_按飞书身份认回(world):
    db, _, _ = world
    await _build(db)
    await _deleg(1, 8, caps={"discount_pct": 20})
    with _As(None, "oc_sun_p2p", op="ou_sun"):
        t = await ag.submit("oc_sun_p2p", "sales", "给华康让价 15%", "须经老板审批",
                            measure={"item": "discount_pct", "value": 15})
    assert db.tickets[t]["requester"] == "ou_sun" and db.tickets[t]["requester_uid"] is None
    ids = {x["ticket"] for x in (await d.approvals_list(box="mine", user=dict(SUN)))["items"]}
    assert t not in ids                                                      # 孙磊自己（飞书身份）发起的：不给他批


async def test_总闸关时_在途逐级单回到老板待我审批(world, monkeypatch):
    db, _, _ = world
    await _build(db)
    t = await _submit("这单走特批，客户华康 3 个点", uid=4, chat="dash:1:4:k")
    assert db.tickets[t]["assignee_uid"] == 3
    ids = {x["ticket"] for x in (await d.approvals_list(box="mine", user=dict(BOSS)))["items"]}
    assert t not in ids                                                      # 总闸开：在李伟手里，不在老板「待我审批」
    monkeypatch.setenv("FF_ORG_POLICY", "0")
    ids = {x["ticket"] for x in (await d.approvals_list(box="mine", user=dict(BOSS)))["items"]}
    assert t in ids                                                          # 总闸关：只剩老板能批 → 要看得到


async def test_这一级的人已离开但账号在用_不能批(world):
    db, _, _ = world
    b = await _build(db)
    t = await _submit("这单走特批，客户华康 3 个点", uid=4, chat="dash:1:4:q")
    row = await ag.get_request(t, eid=1)
    steps = await ac.load_steps(t)
    assert org_route.can_decide(row, steps, 3, "sales", requester_uids={4}, snap=org_route.snap_for(1))["forward"]
    await org.save_person(1, 1, {"status": "left"}, person_id=b["pid"][3])   # 只改组织、还没改派
    can = org_route.can_decide(row, steps, 3, "sales", requester_uids={4}, snap=org_route.snap_for(1))
    assert not any(can[k] for k in ("approve", "forward", "reject"))


async def test_改派失败留痕_不再静默(world, monkeypatch):
    db, _, _ = world
    await _build(db)
    await _submit("这单走特批，客户华康 3 个点", uid=4, chat="dash:1:4:f")

    async def _boom(*a: Any, **k: Any) -> bool:
        raise RuntimeError("x")
    monkeypatch.setattr(ac, "_reroute_one", _boom)
    assert await ac.reconcile(1) == 0
    assert "approval_reroute_failed" in _events(db)


async def test_组织变动收回下发_删前核授予人_没删到的不通知(world, monkeypatch):
    db, _, _ = world
    await _build(db)
    sent: list[Any] = []

    async def _send(*a: Any, **k: Any) -> None:
        sent.append(a)
    from poc_pharma.shared import grant_notice
    monkeypatch.setattr(grant_notice, "send", _send)
    stale = [{"enterprise_id": 1, "subject": "user:3", "group_key": "biz_data", "allowed": True, "granted_by_uid": 8}]
    orig = p4.P4Conn.fetch

    async def _fetch(self: Any, sql: str, *a: Any) -> Any:
        if sql == og.SQL_CAP_GRANTED_OF:                 # 另一次重算已经删掉了这一行（这里读到的是旧的）
            return [dict(x) for x in stale]
        return await orig(self, sql, *a)
    monkeypatch.setattr(p4.P4Conn, "fetch", _fetch)
    r = await og.reconcile(1)
    assert r["grants"] == 0 and sent == []
    db.caps[(1, "user:3", "biz_data")] = {"allowed": True, "updated_by": "", "granted_by_uid": 1}   # 老板改设过
    r = await og.reconcile(1)
    assert r["grants"] == 0 and (1, "user:3", "biz_data") in db.caps     # 授予人对不上：不删


def test_建表SQL无开发史_说明挪到注释():
    s = ag._SCHEMA_SQL
    for bad in ("2026-", "批 B1", "审查 B8", "10-17", "11-04"):
        assert bad not in s, bad
    assert not any(ln.strip().startswith("--") for ln in s.splitlines())


def test_建单先算链路再取连接():
    src = inspect.getsource(ag.submit)
    assert src.index("plan_for(") < src.index("async with get_connection() as conn")
    assert src.count("plan_for(") == 1


def test_催办巡检按企业轮流取():
    s = ac.SQL_DUE_STEPS
    assert "PARTITION BY r.enterprise_id" in s and "ORDER BY q.rn, q.ticket_id LIMIT 500" in s
