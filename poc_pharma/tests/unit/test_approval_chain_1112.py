"""组织架构：审批按上级逐级走 + 上级看团队（只看工作元数据）+ 经理只看自己的聊天原文。

锁（第 14 节 测试清单逐条 + 第 3、8 条的锁）：
- 链路：直属 → 逐级 → 老板；跳离开 / 停用 / 占位 / 发起人本人；去环；逐级与直达；认不出数的单终审在老板；
- 自己不能批自己；老板随时越级；中间人只能「同意并上送 / 驳回」；并发两人同时点只成功一次；
- **核销链零改动**：中间步同意时绝不放行；终审后核销 / 只执行一次照旧；notify_requester / 续办 / 核销函数逐字未改；
- 永不下放类（删除账户 / 内容发布 / 红线）一律 legacy、非老板拒；
- 调岗：在途单从头走、他审批的在途步改派、下发收回接口被调；整批撤销后重算；停用 / 离开当场改派；
- 团队页：只返回团队；平级 / 别的部门 / 上级 / 老板 404；字段扫不到会话正文；对话里问别的团队工具层挡住；
- 文字「批准 N」：上级只能批派给他的；老板照旧；
- 通知：换到谁通知谁（通知中心点名 + 绑定机器人私信）、老板层照旧、发起人进度；24 小时催当前这一级 + 满 48 小时上送；
- **零变化**：没有组织数据 / FF_ORG_POLICY=0 时与改前（主线 cab2aaf5）逐字段相同（固定剧本对拍）；
- 三保险 DDL；多租户隔离；不调通讯录；三语。
"""
from __future__ import annotations

import copy
import inspect
import json
import pathlib
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from fastapi import HTTPException

from poc_pharma import dashboard_api as d
from poc_pharma import org_api, team_api
from poc_pharma.shared import approval_chain as ac
from poc_pharma.shared import approval_gate as ag
from poc_pharma.shared import org, org_route
from poc_pharma.tests.unit import _approval_fakedb as afk

ROOT = pathlib.Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"
BOSS = {"user_id": 1, "account": "13900000001", "role": "boss", "enterprise_id": 1, "name": "老王"}
CHEN = {"user_id": 2, "account": "chen@corp.com", "role": "manager", "enterprise_id": 1, "name": "陈立"}
LI = {"user_id": 3, "account": "13800000003", "role": "sales", "enterprise_id": 1, "name": "李伟"}
WANG = {"user_id": 4, "account": "13800000004", "role": "sales", "enterprise_id": 1, "name": "王芳"}
LIU = {"user_id": 6, "account": "13800000006", "role": "sales", "enterprise_id": 1, "name": "刘洋"}
SUN = {"user_id": 8, "account": "13800000008", "role": "manager", "enterprise_id": 1, "name": "孙磊"}
OTHER = {"user_id": 10, "account": "18600000010", "role": "manager", "enterprise_id": 2, "name": "别家经理"}
CHAT = "dash:1:4:c1"
TASK = "给华康连锁返点 8 个点"


@pytest.fixture
def world(monkeypatch):
    """老王(1·老板) ← 陈立(2) ← 李伟(3) ← 王芳(4)；陈立 ← 刘洋(6)（李伟的平级）；老王 ← 孙磊(8·别的部门）；
    赵强(5) 账号停用；别家企业：别家老板(9) ← 别家经理(10) ← 别家员工(11)。"""
    db, sink = afk.install(monkeypatch)
    db.add_user(1, 1, "13900000001", "老王", role="boss", open_id="ou_boss")
    db.add_user(2, 1, "chen@corp.com", "陈立", role="manager", open_id="ou_chen")
    db.add_user(3, 1, "13800000003", "李伟", open_id="ou_li", wecom="li")
    db.add_user(4, 1, "13800000004", "王芳", open_id="ou_wang")
    db.add_user(5, 1, "13800000005", "赵强", status="disabled")
    db.add_user(6, 1, "13800000006", "刘洋", open_id="ou_liu")
    db.add_user(8, 1, "13800000008", "孙磊", role="manager")
    db.add_user(9, 2, "18600000099", "别家老板", role="boss")
    db.add_user(10, 2, "18600000010", "别家经理", role="manager")
    db.add_user(11, 2, "18600000011", "别家员工")
    return db, sink


async def _build(db) -> dict[str, int]:
    pid = {}
    for uid, eid in ((1, 1), (2, 1), (3, 1), (4, 1), (5, 1), (6, 1), (8, 1), (9, 2), (10, 2), (11, 2)):
        pid[uid] = (await org.save_person(eid, 1, {}, user_id=uid))["person_id"]
    for who, mgr in ((2, 1), (3, 2), (4, 3), (6, 2), (8, 1)):
        await org.save_person(1, 1, {"manager_person_id": pid[mgr]}, person_id=pid[who])
    for who, mgr in ((10, 9), (11, 10)):
        await org.save_person(2, 9, {"manager_person_id": pid[mgr]}, person_id=pid[who])
    return pid


async def _submit(task: str = TASK, chat: str = CHAT, uid: int = 4, agent: str = "sales", **kw) -> int:
    return await ag.submit(chat, agent, task, "返点须经老板审批", requester_uid=uid, **kw)


def _steps(db, t) -> list[tuple[Any, str, Any]]:
    return [(s["approver_uid"], s["decision"], s["acting_uid"]) for s in db.steps_of(t)]


async def _decide(user, t, action, step=None, comment=""):
    return await d.approvals_decide(d.ApprovalDecideBody(ticket=t, action=action, step=step, comment=comment),
                                    user=dict(user))


# ── 链路（纯算路）──────────────────────────────────────────────────────────────────────────
async def test_链路_直属逐级到老板_跳过离开停用占位与本人_去环(world):
    db, _ = world
    pid = await _build(db)
    snap = org._CACHE[1]
    p = org_route.plan(snap, requester_uid=4, agent="sales", measure=None)
    assert [s["approver_uid"] for s in p["steps"]] == [3, 2, None] and p["route"] == "stepwise"
    assert org_route.plan(snap, requester_uid=1, agent="sales", measure=None) is None       # 老板发起：同现在
    assert org_route.plan(snap, requester_uid=2, agent="sales", measure=None) is None       # 上级就是老板：同现在
    assert org_route.plan(snap, requester_uid=99, agent="sales", measure=None) is None      # 认不出发起人
    assert org_route.plan(snap, requester_uid=None, agent="sales", measure=None) is None
    for agent in ("account", "content_pub"):                                                # 永不下放
        assert org_route.plan(snap, requester_uid=4, agent=agent, measure=None) is None
    assert org_route.plan(snap, requester_uid=4, agent="sales", measure={"item": "margin_redline"}) is None
    # 占位 + 停用 + 离开：插进链里都跳过
    ph = (await org.save_person(1, 1, {"display_name": "占位甲"}))["person_id"]
    await org.save_person(1, 1, {"manager_person_id": pid[2]}, person_id=ph)
    await org.save_person(1, 1, {"manager_person_id": ph}, person_id=pid[5])
    await org.save_person(1, 1, {"manager_person_id": pid[5]}, person_id=pid[3])
    snap = org._CACHE[1]
    assert [s["approver_uid"] for s in org_route.plan(snap, requester_uid=4, agent="sales", measure=None)["steps"]] \
        == [3, 2, None]
    await org.save_person(1, 1, {"status": "left"}, person_id=pid[3])
    snap = org._CACHE[1]
    assert [s["approver_uid"] for s in org_route.plan(snap, requester_uid=4, agent="sales", measure=None)["steps"]] \
        == [2, None]
    # 脏数据里的环（陈立的上级被写成了王芳）：不死循环、发起人本人不进链
    dirty = copy.deepcopy(snap)
    dirty["people"][pid[2]]["manager_person_id"] = pid[4]
    dirty["boss_uids"] = set()
    steps = [s["approver_uid"] for s in org_route.plan(dirty, requester_uid=4, agent="sales", measure=None)["steps"]]
    assert 4 not in steps and steps[-1] is None and len(steps) <= org.MAX_DEPTH + 1
    # 总闸关 = 没有组织架构
    import os
    os.environ["FF_ORG_POLICY"] = "0"
    try:
        assert org_route.snap_for(1) is None and not org_route.has_org(1) and not org_route.any_org()
    finally:
        del os.environ["FF_ORG_POLICY"]


async def test_逐级与直达两种模式_认不出数的单终审在老板_power留给阶段3(world, monkeypatch):
    db, _ = world
    await _build(db)
    snap = org._CACHE[1]
    assert org_route.power(snap, 3, {"item": "deal_amount", "value": 1}) is None              # 恒不覆盖
    snap2 = copy.deepcopy(snap)
    snap2["settings"]["route_mode"] = "direct"
    p = org_route.plan(snap2, requester_uid=4, agent="sales", measure=None)
    assert [s["approver_uid"] for s in p["steps"]] == [None] and p["fyi"] == [3, 2] and p["route"] == "direct"
    # 填 power：陈立覆盖 → 逐级到陈立为止、直达直接到陈立（中间的李伟只收知会）
    monkeypatch.setattr(org_route, "power", lambda s, u, m: {"item": "x", "limit": 9} if u == 2 else None)
    assert [s["approver_uid"] for s in org_route.plan(snap, requester_uid=4, agent="sales", measure=None)["steps"]] \
        == [3, 2]
    p2 = org_route.plan(snap2, requester_uid=4, agent="sales", measure=None)
    assert [s["approver_uid"] for s in p2["steps"]] == [2] and p2["fyi"] == [3]


# ── 建单 + 通知 ───────────────────────────────────────────────────────────────────────────
async def test_建单写审批链_通知第一级_老板不先收_发起人收进度(world):
    db, sink = world
    await _build(db)
    sink.rev.clear()
    reply = await ag.attach_approval_ticket("返点须经老板审批", agent="sales", task=TASK, chat_id=CHAT)
    t = max(db.tickets)
    assert "先交给李伟审批" in reply and f"#{t}" in reply
    row = db.tickets[t]
    assert row["route_mode"] == "chain" and row["assignee_uid"] == 3 and row["status"] == "PENDING"
    assert _steps(db, t) == [(3, "pending", None), (2, "pending", None), (None, "pending", None)]
    st = db.steps_of(t)
    assert st[0]["started_at"] is not None and st[1]["started_at"] is None
    assert any(f"新审批单 #{t}" in x for x in sink.web_to(3)) and ("ou_li", ) == sink.dm[0][:1]
    assert sink.oncall == []                                                                 # 第一级不是老板 → 不喊老板
    assert any("已交给李伟审批" in x for x in sink.web_to(4))                                  # 发起人进度（只给本人）
    assert 1 in sink.rev                                                                     # 版本戳


async def test_同句复用与老板发起与上级就是老板_照旧只老板批(world):
    db, sink = world
    await _build(db)
    t1 = await _submit()
    assert await _submit() == t1 and len(db.steps_of(t1)) == 3                                # 同句复用不重写链
    t2 = await _submit("给优选连锁特批 3 天账期", chat="dash:1:2:c", uid=2)                       # 陈立：上级是老板
    t3 = await _submit("给康泰连锁返点 5 个点", chat="dash:1:1:c", uid=1)                         # 老板自己
    for t in (t2, t3):
        assert db.tickets[t]["route_mode"] == "legacy" and db.steps_of(t) == []
    assert len(sink.oncall) == 2 and all("📋 新审批单" in x for x in sink.oncall)


# ── 判定与动作 ─────────────────────────────────────────────────────────────────────────────
async def test_中间级只能同意并上送或驳回_最后老板终审_续办核销照旧(world, monkeypatch):
    db, sink = world
    await _build(db)
    t = await _submit()
    r = await _decide(LI, t, "approve")                                                      # 中间级点「批准」= 同意并上送
    assert r["forwarded"] and r["status"] == "PENDING" and r["next"] == "陈立"
    assert db.tickets[t]["status"] == "PENDING" and db.tickets[t]["assignee_uid"] == 2
    assert _steps(db, t)[0] == (3, "forwarded", 3)
    assert any("（李伟已同意）" in x for x in sink.web_to(2)) and any("李伟已同意，交给陈立" in x for x in sink.web_to(4))
    with pytest.raises(HTTPException) as e:                                                  # 这一步已过去
        await _decide(LI, t, "forward")
    assert e.value.status_code == 409
    with pytest.raises(HTTPException) as e:                                                  # 点到旧的那一步
        await _decide(CHEN, t, "forward", step=1)
    assert e.value.status_code == 409
    r2 = await _decide(CHEN, t, "forward", step=2)
    assert r2["boss_layer"] and db.tickets[t]["assignee_uid"] is None
    assert any("（陈立已同意，等您终审）" in x for x in sink.oncall)                              # 老板层照旧走 notify_oncall
    with pytest.raises(HTTPException) as e:
        await _decide(CHEN, t, "approve")
    assert e.value.status_code in (404, 409)
    r3 = await _decide(BOSS, t, "approve")
    assert r3["status"] == "APPROVED" and _steps(db, t)[2] == (None, "approved", 1)
    import asyncio
    await asyncio.sleep(0)
    assert sink.notified[-1]["approved"] is True and sink.notified[-1]["ticket"] == t        # 原来的回执 + 续办入口


async def test_老板随时越级_未到的步记skipped_自己不能批自己(world):
    db, _ = world
    await _build(db)
    t = await _submit()
    r = await _decide(BOSS, t, "approve")
    assert r["status"] == "APPROVED"
    assert _steps(db, t) == [(3, "approved", 1), (2, "skipped", None), (None, "skipped", None)]
    t2 = await _submit("给优选连锁返点 2 个点")
    await _decide(BOSS, t2, "reject", comment="不行")
    assert db.tickets[t2]["status"] == "REJECTED" and _steps(db, t2)[0] == (3, "rejected", 1)
    with pytest.raises(HTTPException) as e:                                                  # 老板不用「上送」
        await _decide(BOSS, t2, "forward")
    assert e.value.status_code == 400
    # 自己不能批自己（脏数据：审批步写成了发起人本人）
    t3 = db.new_ticket(chat_id="dash:1:3:x", task_text="x 30 万", requester_uid=3, route_mode="chain", assignee_uid=3)
    db.steps[(t3, 1)] = {"ticket_id": t3, "step_no": 1, "approver_uid": 3, "acting_uid": None, "delegation_id": None,
                         "power": None, "decision": "pending", "comment": "", "started_at": None, "reminded_at": None,
                         "decided_at": None}
    with pytest.raises(HTTPException) as e:
        await _decide(LI, t3, "forward")
    assert e.value.status_code == 403 and e.value.detail == ac.MSG["self"]
    can = org_route.can_decide(db.tickets[t3], db.steps_of(t3), 3, "sales", requester_uids={3})
    assert not (can["approve"] or can["forward"] or can["reject"])


async def test_不在链上的人_平级_下属_别家_一律404(world):
    db, _ = world
    await _build(db)
    t = await _submit()
    for who in (LIU, SUN, WANG):
        with pytest.raises(HTTPException) as e:
            await _decide(who, t, "forward")
        assert e.value.status_code == 404
    assert db.tickets[t]["assignee_uid"] == 3 and _steps(db, t)[0][1] == "pending"


async def test_并发两人同时点只成功一次(world):
    import asyncio
    db, _ = world
    await _build(db)
    t = await _submit()
    res = await asyncio.gather(ac.advance(t, eid=1, uid=3, step=1), ac.advance(t, eid=1, uid=3, step=1),
                               return_exceptions=True)
    assert sum(1 for x in res if isinstance(x, dict)) == 1
    assert sum(1 for x in res if isinstance(x, ac.ChainError)) == 1
    # 上级驳回与老板批准同时：只有一个落定
    a, b = await asyncio.gather(ag.decide(t, approved=False, by="陈立", eid=1, by_uid=2, expect_assignee=2),
                                ag.decide(t, approved=True, by="老王", eid=1, by_uid=1))
    assert (a is None) != (b is None)
    assert db.tickets[t]["status"] in ("APPROVED", "REJECTED")
    assert sum(1 for _, dec, _ in _steps(db, t) if dec in ("approved", "rejected")) == 1
    src = inspect.getsource(ac.advance)
    assert "SQL_LOCK_TICKET" in src and "FOR UPDATE" in ac.SQL_LOCK_TICKET
    assert "route_mode='chain' AND assignee_uid=$5" in inspect.getsource(ag.decide)


async def test_中间步同意时绝不放行_终审后核销只放一次(world):
    db, _ = world
    await _build(db)
    t = await _submit()
    await _decide(LI, t, "forward")
    await _decide(CHEN, t, "forward")
    assert await ag.consume_approved(CHAT, TASK) is None                                     # 两级都同意了也不放行
    assert await ag.has_approved(CHAT, TASK) is False
    assert db.tickets[t]["status"] == "PENDING"
    await _decide(BOSS, t, "approve")
    got = await ag.consume_approved(CHAT, TASK)
    assert got and got["ticket_id"] == t and db.tickets[t]["status"] == "CONSUMED"
    assert await ag.consume_approved(CHAT, TASK + "，再来一次") is None


async def test_永不下放类一律只老板_上级碰不到(world):
    db, sink = world
    await _build(db)
    ta = await _submit("员工申请删除账户 13800000004", chat="dash:1:4:account", agent="account")
    tc = await _submit("对外发布短视频到抖音", chat="dash:1:4:pub", agent="content_pub")
    tm = await _submit("【报价单审批】给客户出报价单：A 产品（低于出厂价）", chat="dash:1:4:m",
                       measure={"item": "margin_redline"})
    for t in (ta, tc, tm):
        assert db.tickets[t]["route_mode"] == "legacy" and db.steps_of(t) == []
        with pytest.raises(HTTPException) as e:
            await _decide(LI, t, "forward")
        assert e.value.status_code == 404
    assert len(sink.oncall) == 3
    src = (PKG / "shared" / "margin_gate.py").read_text(encoding="utf-8")
    assert 'measure={"item": "margin_redline"}' in src


# ── 列表 / 详情 ───────────────────────────────────────────────────────────────────────────
async def test_审批中心四组_待我审批_我发起的_团队只读_全部老板(world):
    db, _ = world
    await _build(db)
    t = await _submit()
    mine = await d.approvals_list(box="mine", user=dict(LI))
    assert [x["ticket"] for x in mine["items"]] == [t] and mine["box"] == "mine"
    it = mine["items"][0]
    assert it["route_mode"] == "chain" and it["assignee"] == "李伟" and it["can"]["forward"] and not it["can"]["approve"]
    req = await d.approvals_list(box="requested", user=dict(WANG))
    assert [x["ticket"] for x in req["items"]] == [t] and not req["items"][0]["can"]["forward"]
    team = await d.approvals_list(box="team", user=dict(CHEN))
    assert [x["ticket"] for x in team["items"]] == [t] and team["items"][0]["readonly"] is True
    assert not any(team["items"][0]["can"][k] for k in ("approve", "forward", "reject"))
    assert (await d.approvals_list(box="team", user=dict(LIU)))["items"] == []                # 平级看不到
    assert (await d.approvals_list(box="mine", user=dict(CHEN)))["items"] == []               # 还没轮到陈立
    boss = await d.approvals_list(all=1, user=dict(BOSS))
    b = next(x for x in boss["items"] if x["ticket"] == t)
    assert b["assignee"] == "李伟" and b["can"]["approve"] and "box" not in boss              # 老板默认视图键不变
    assert (await d.approvals_list(box="mine", user=dict(BOSS)))["items"] == []                # 老板层还没到


async def test_详情_步骤时间线_非链上404_出厂价只给老板经理(world, monkeypatch):
    db, _ = world
    await _build(db)
    t = await _submit()
    await _decide(LI, t, "forward", comment="同意")
    dv = await d.approval_detail(t, user=dict(WANG))
    assert [s["approver"] for s in dv["steps"]] == ["李伟", "陈立", "老板"]
    assert dv["steps"][0]["decision"] == "forwarded" and dv["steps"][0]["acting"] == "李伟"
    assert dv["assignee"] == "陈立" and not dv["can"]["forward"]                               # 发起人只读
    assert (await d.approval_detail(t, user=dict(CHEN)))["can"]["forward"] is True
    for who in (LIU, SUN):
        with pytest.raises(HTTPException) as e:
            await d.approval_detail(t, user=dict(who))
        assert e.value.status_code == 404
    blob = json.dumps(dv, ensure_ascii=False, default=str)
    assert "13800000003" not in blob and "chen@corp.com" not in blob                         # 不带账号
    # 结构化改价单：出厂价只给老板 / 经理
    from poc_pharma.shared import rx_categories

    async def _noop():
        return None
    monkeypatch.setattr(rx_categories, "refresh_extra", _noop)
    monkeypatch.setattr(rx_categories, "sensitive_categories", lambda: set())
    tp = db.new_ticket(chat_id="dash:1:4:price:ab", agent="price_page", task_text="价格页·导入", requester_uid=4,
                       route_mode="chain", assignee_uid=3,
                       payload={"kind": "import_commit", "rows": [{"row": 1, "product_id": "P1", "factory": 30,
                                                                   "wholesale": 40, "category": "普通"}]})
    for n, u in ((1, 3), (2, 2), (3, None)):
        db.steps[(tp, n)] = {"ticket_id": tp, "step_no": n, "approver_uid": u, "acting_uid": None, "delegation_id": None,
                             "power": None, "decision": "pending", "comment": "", "started_at": None,
                             "reminded_at": None, "decided_at": None}
    assert (await d.approval_detail(tp, user=dict(LI)))["detail"]["rows"][0]["factory"] is None
    assert (await d.approval_detail(tp, user=dict(CHEN)))["detail"]["rows"][0]["factory"] == 30
    assert (await d.approval_detail(tp, user=dict(BOSS)))["detail"]["rows"][0]["factory"] == 30


# ── 调岗 / 离开 / 停用 / 撤销导入 ─────────────────────────────────────────────────────────────
async def test_调岗_在途单按新链路从头走_已同意保留_下发收回接口(world, monkeypatch):
    db, sink = world
    pid = await _build(db)
    t = await _submit()
    await _decide(LI, t, "forward")
    moved: list = []

    async def _on_moved(eid, uid):
        moved.append((eid, uid))
        return 0
    monkeypatch.setattr(ac, "on_moved", _on_moved)
    out = await org_api.org_person(org_api.PersonBody(person_id=pid[4], manager_person_id=pid[6]), dict(BOSS))
    assert out["effects"] == {"routing_changed": True, "approvals_rerouted": 1} and moved == [(1, 4)]
    st = _steps(db, t)
    assert st[0] == (3, "forwarded", 3) and st[1][:2] == (2, "reassigned")                     # 已同意的保留展示
    assert [x[0] for x in st[2:]] == [6, 2, None] and db.tickets[t]["assignee_uid"] == 6       # 新链路从头走
    assert any("已改交刘洋审批" in x for x in sink.web_to(4)) and any(f"#{t}" in x for x in sink.web_to(6))


async def test_审批人离开或停用_他名下在途步当场改派到再上一级(world):
    db, sink = world
    pid = await _build(db)
    t = await _submit()
    out = await org_api.org_person(org_api.PersonBody(person_id=pid[3], status="left"), dict(BOSS))
    assert out["effects"]["approvals_rerouted"] == 1
    assert _steps(db, t)[0][:2] == (3, "reassigned") and db.tickets[t]["assignee_uid"] == 2
    assert [x[0] for x in _steps(db, t) if x[1] == "pending"] == [2, None]
    # 停用陈立 → 在途步再上一级（老板层）
    import poc_pharma.dashboard_api as dd

    async def _noop(*a, **k):
        return 0
    from poc_pharma.shared import capability_policy
    dd_revoke = dd._revoke_sessions
    try:
        dd._revoke_sessions = _noop   # type: ignore[assignment]
        capability_policy_bump = capability_policy.bump_roles
        capability_policy.bump_roles = _noop   # type: ignore[assignment]
        db.users[2]["status"] = "disabled"
        await ac.after_org_change(1)
    finally:
        dd._revoke_sessions = dd_revoke   # type: ignore[assignment]
        capability_policy.bump_roles = capability_policy_bump   # type: ignore[assignment]
    assert db.tickets[t]["assignee_uid"] is None and any("改由老板审批" in x for x in sink.oncall)
    src = inspect.getsource(dd.disable_employee)
    assert "approval_chain.after_org_change(int(eid))" in src


async def test_整批撤销导入后_在途单按撤销后的组织重算(world):
    db, sink = world
    await _build(db)
    t = await _submit()
    for k in [k for k, p in db.people.items() if p["enterprise_id"] == 1]:                    # 模拟撤销：组织整个没了
        db.people[k]["manager_person_id"] = None
    db.people.clear()
    n = (await ac.after_org_change(1))["approvals_rerouted"]
    assert n == 1 and db.tickets[t]["assignee_uid"] is None
    assert [x[0] for x in _steps(db, t) if x[1] == "pending"] == [None]
    src = (PKG / "org_api.py").read_text(encoding="utf-8")
    for fn in ("org_import_apply", "org_import_undo", "org_person"):
        seg = src[src.index(f"async def {fn}("):][:2600]
        assert "approval_chain" in seg and "after_org_change" in seg, fn


# ── 催办 / 超时上送 ───────────────────────────────────────────────────────────────────────
async def test_24小时催当前这一级_满48小时自动上送_0只催办(world):
    db, sink = world
    await _build(db)
    t = await _submit()
    old = datetime.now(UTC) - timedelta(hours=25)
    db.steps[(t, 1)]["started_at"] = old
    st = await ac.sweep()
    assert st["reminded"] == 1 and st["timed_out"] == 0
    assert any(x.startswith("⏰ 审批单") for x in sink.web_to(3)) and db.steps[(t, 1)]["reminded_at"] is not None
    assert (await ac.sweep())["reminded"] == 0                                                  # 催过不重复
    db.steps[(t, 1)]["started_at"] = datetime.now(UTC) - timedelta(hours=49)
    st = await ac.sweep()
    assert st["timed_out"] == 1 and _steps(db, t)[0][:2] == (3, "timeout_up") and db.tickets[t]["assignee_uid"] == 2
    assert any("上一级超时没处理" in x for x in sink.web_to(2)) and any("超过时限没处理" in x for x in sink.web_to(4))
    await org.save_settings(1, 1, {"step_timeout_h": 0})                                        # 企业关掉自动上送
    db.steps[(t, 2)]["started_at"] = datetime.now(UTC) - timedelta(hours=100)
    st = await ac.sweep()
    assert st["timed_out"] == 0 and st["reminded"] == 1 and db.tickets[t]["assignee_uid"] == 2
    src = (PKG / "agents" / "orchestrator" / "scheduled_jobs.py").read_text(encoding="utf-8")
    assert "approval_chain.sweep()" in src


async def test_老板那边的超时提醒只管老板层_总闸关照旧全催(monkeypatch):
    from poc_pharma.shared import stall_watch as sw
    seen: list = []

    class _C:
        async def fetch(self, sql, *a):
            seen.append(sql)
            return []

        async def execute(self, *a):
            return "OK"

    import contextlib

    @contextlib.asynccontextmanager
    async def _cm(*a, **k):
        yield _C()
    monkeypatch.setattr(sw, "get_connection", _cm)
    monkeypatch.setattr(ag, "_schema_ready", True)
    await sw.remind_pending_approvals()
    assert " AND assignee_uid IS NULL" in seen[-1]
    monkeypatch.setenv("FF_ORG_POLICY", "0")
    await sw.remind_pending_approvals()
    assert "assignee_uid" not in seen[-1]


# ── 飞书 / 企业微信文字批准 ───────────────────────────────────────────────────────────────
async def test_文字批准_上级只能批派给他的_老板照旧(world, monkeypatch):
    from poc_pharma import main as m
    from poc_pharma.shared import rbac
    from poc_pharma.wecom import service as ws
    db, sink = world
    await _build(db)
    t = await _submit()
    roles = {"ou_boss": "boss", "ou_chen": "manager", "ou_li": "sales", "ou_liu": "sales"}
    names = {"ou_boss": "老王", "ou_chen": "陈立", "ou_li": "李伟", "ou_liu": "刘洋"}
    monkeypatch.setattr(rbac, "role_of", lambda oid: roles.get(oid, ""))
    monkeypatch.setattr(rbac, "name_of", lambda oid: names.get(oid, ""))
    sent: list = []

    async def _send(_c, chat, text):
        sent.append(text)
        return True
    monkeypatch.setattr(m, "_send_reply", _send)
    await m._do_feishu_approval({"client": None}, "oc_p2p", "ou_liu", True, t, "")           # 平级：不是派给他的
    assert "不归你审批" in sent[-1] and db.tickets[t]["assignee_uid"] == 3
    await m._do_feishu_approval({"client": None}, "oc_p2p", "ou_li", True, t, "")
    assert "已交给陈立审批" in sent[-1] and db.tickets[t]["assignee_uid"] == 2
    await m._do_feishu_approval({"client": None}, "oc_p2p", "ou_li", True, t, "")            # 再点：已不是他
    assert "不归你审批" in sent[-1]

    async def _acct(userid):
        u = {"chen": 2, "li": 3}.get(userid)
        return {**{k: db.users[u][k] for k in ("user_id", "name", "role", "status", "enterprise_id")}} if u else None
    monkeypatch.setattr(ws, "_account_of", _acct)
    reply = await ws.do_approval("chen", False, t, "价格太低")
    assert "已驳回" in reply and db.tickets[t]["status"] == "REJECTED"
    import asyncio
    await asyncio.sleep(0)
    assert sink.notified and sink.notified[-1]["approved"] is False and sink.notified[-1]["by_uid"] == 2


# ── 上级看团队（只看工作元数据）──────────────────────────────────────────────────────────────
def _keys_and_strings(x: Any, keys: set, strs: list) -> None:
    if isinstance(x, dict):
        for k, v in x.items():
            keys.add(str(k))
            _keys_and_strings(v, keys, strs)
    elif isinstance(x, list):
        for v in x:
            _keys_and_strings(v, keys, strs)
    elif isinstance(x, str):
        strs.append(x)


async def test_团队页只返回团队_越界404_字段扫不到会话正文(world, monkeypatch):
    db, _ = world
    await _build(db)
    now = datetime.now(UTC)
    for op, ev in (("ou_li", "risk_block"), ("13800000004", "rbac_denied"), ("web:6", "approval_submitted"),
                   ("ou_boss", "risk_block"), ("13800000008", "rbac_denied"), ("ou_li", "tool_used")):
        db.audit_rows.append({"operator": op, "event": ev, "ts": now})
    monkeypatch.setenv("FF_ACTIVITY_LOG", "0")
    chen = await team_api.team_overview(7, None, dict(CHEN))
    assert {m["user_id"] for m in chen["members"]} == {3, 4, 6} and chen["has_team"]
    by = {m["user_id"]: m for m in chen["members"]}
    assert by[3]["risk_total"] == 1 and by[4]["risk_total"] == 1 and by[6]["approvals_submitted"] == 1
    assert "activity_note" in chen and chen["activity_enabled"] is False
    li = await team_api.team_overview(7, None, dict(LI))
    assert {m["user_id"] for m in li["members"]} == {4}
    for target in (6, 2, 1, 8, 10):                                                           # 平级 / 上级 / 老板 / 别的部门 / 别家
        with pytest.raises(HTTPException) as e:
            await team_api.team_overview(7, target, dict(LI))
        assert e.value.status_code == 404
    assert (await team_api.team_overview(7, 4, dict(LI)))["members"][0]["name"] == "王芳"
    none = await team_api.team_overview(7, None, dict(WANG))
    assert none["has_team"] is False and none["members"] == []
    boss = await team_api.team_overview(7, None, dict(BOSS))
    assert {m["user_id"] for m in boss["members"]} == {2, 3, 4, 6, 8}                          # 老板不算任何人的下属
    keys: set = set()
    strs: list = []
    _keys_and_strings([chen, li, boss], keys, strs)
    assert not keys & {"content", "messages", "message", "task", "task_text", "text", "reply", "account", "open_id",
                       "phone", "email", "title_enc", "content_enc"}
    blob = " ".join(strs)
    for u in db.users.values():
        assert u["account"] not in blob and (not u.get("feishu_open_id") or u["feishu_open_id"] not in blob)
    me = await team_api.team_me(dict(LI))
    assert me == {"enabled": True, "org": True, "is_boss": False, "in_org": True, "has_team": True, "team_size": 1}
    src = (PKG / "team_api.py").read_text(encoding="utf-8")
    code = "\n".join(ln for ln in src.splitlines() if not ln.strip().startswith("#"))
    code = re.sub(r'"""[\s\S]*?"""', "", code)
    for bad in ("chat_messages", "hub_transcript", "conversations", "content_enc", "task_text", "conversation_store",
                "past_chats", "chat_memory"):
        assert bad not in code, bad


async def test_对话里问别的团队_工具层按同一团队集合挡住(world):
    from poc_pharma import sys_actions_api as sa
    db, _ = world
    await _build(db)
    r = await sa._query(dict(LI), "team", {"employee": "刘洋"})
    assert "只能查看你团队里的人" in r["error"]
    r = await sa._query(dict(LI), "team", {"employee": "老王"})
    assert "只能查看你团队里的人" in r["error"]
    ok = await sa._query(dict(LI), "team", {"employee": "王芳"})
    assert [x["姓名"] for x in ok["团队近 7 天工作记录"]] == ["王芳"]
    assert "聊天" in ok["说明"]
    assert "没有团队成员" in (await sa._query(dict(WANG), "team", {}))["error"]
    from poc_pharma.shared import sys_action_tool
    props = sys_action_tool.LUCIA_QUERY_SCHEMA["input_schema"]["properties"]
    assert "team" in props["what"]["enum"] and "employee" in props


# ── 经理收窄：只看自己的聊天原文────────────────────────────────────────────────────
def test_经理收窄_读全文的入口逐个收窄_页面明说口径():
    cs = (PKG / "db" / "conversation_store.py").read_text(encoding="utf-8")
    assert 'role == "manager"' not in cs and "_NOT_BOSS_SUB" not in cs
    # 仓库里能读别人聊天原文的入口：历史会话列表 / 全文（conversation_store）——经理已收窄；
    # 其余（导出全部数据 / 整理记忆 / 摘要清单 / 删除会话 / 经验提炼）本来就只老板；搜索以前的对话只查本人
    dash = (PKG / "dashboard_api.py").read_text(encoding="utf-8")
    for fn in ("export_all_data", "compact_memory", "list_memory_digests", "delete_history_one", "experience_analyze"):
        seg = dash[dash.index(f"async def {fn}("):][:400]
        assert "_boss_only" in seg, fn
    pc = (PKG / "shared" / "past_chats.py").read_text(encoding="utf-8")
    assert "user_id=$2" in pc
    src = ROOT / "frontend" / "src"
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        assert 't("经理和员工只能看自己的对话原文；上级看不到下属和 AI 的聊天原文（团队只看工作记录）")' in \
            (src / f).read_text(encoding="utf-8"), f


# ── 零变化：没有组织数据 / 总闸关 → 与改前逐字段相同 ─────────────────────────────────────────────
def _populate_chain_org() -> None:
    """剧本里的发起人（账号 3）有一位非老板的上级（账号 9）——总闸开着就会按上级走。"""
    snap = org.empty_snap()
    snap["people"] = {1: org.new_person(1, person_id=1, user_id=7),
                      2: org.new_person(1, person_id=2, user_id=9, manager_person_id=1),
                      3: org.new_person(1, person_id=3, user_id=3, manager_person_id=2)}
    snap["boss_uids"] = {7}
    org._index(snap)
    org._CACHE.clear()
    org._CACHE[1] = snap


async def test_零变化_空表与总闸关两种_与改前逐字段相同(monkeypatch):
    from poc_pharma.tests.unit import _approval_legacy_harness as h
    gold = json.loads((pathlib.Path(__file__).with_name("_approval_legacy_golden.json")).read_text(encoding="utf-8"))
    org._CACHE.clear()
    org._VER.update(ver=None, checked=0.0, loaded=0.0)
    assert await h.run(monkeypatch) == gold                                                     # 组织表全空
    _populate_chain_org()
    monkeypatch.setenv("FF_ORG_POLICY", "0")
    assert await h.run(monkeypatch) == gold                                                     # 有数据·总闸关
    monkeypatch.delenv("FF_ORG_POLICY")
    on = await h.run(monkeypatch)                                                               # 反证：总闸开着就真的变了
    assert on["submit"] != gold["submit"] and on["submit"]["oncall"] == []
    org._CACHE.clear()


# ── 三保险 / 多租户 / 不调通讯录 / 三语 / 接线 ─────────────────────────────────────────────────
def _norm(sql: str) -> str:
    s = re.sub(r"\s+", " ", sql).strip().rstrip(";").strip()
    return re.sub(r"\s*\)", ")", re.sub(r"\(\s*", "(", s))


def test_三保险_迁移0032_代码自愈_schema逐句相同():
    from poc_pharma.db import migrate
    mig = (PKG / "db" / "migrations" / "0032_approval_chain.sql").read_text(encoding="utf-8")
    assert "@central-only" not in mig and "0032_approval_chain.sql" not in migrate.CENTRAL_ONLY_FILES
    body = "\n".join(ln for ln in mig.splitlines() if not ln.startswith("--"))
    stmts = [_norm(x) for x in body.split(";") if x.strip()]
    code = "\n".join(ln for ln in ag._SCHEMA_SQL.splitlines() if not ln.strip().startswith("--"))
    assert stmts == [_norm(x) for x in code.split(";") if x.strip()]
    assert stmts[0].startswith("CREATE TABLE IF NOT EXISTS approval_requests")                # 先建表再补列（全新装机）
    schema = (PKG / "db" / "schema.sql").read_text(encoding="utf-8")
    sbody = _norm("\n".join(ln for ln in schema.splitlines() if not ln.lstrip().startswith("--")))
    for x in stmts:
        assert x in sbody, x[:60]
    for word in ("Boss", "价格红线", "Lucia"):
        assert word not in mig
    assert "route_mode VARCHAR(10) DEFAULT 'legacy'" in mig and "approval_steps" in mig


async def test_多租户_别家企业进不了审批链_团队页_详情(world, monkeypatch):
    db, _ = world
    await _build(db)
    t = await _submit()
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    from poc_pharma.shared import tenant
    tenant.reset_cache()
    for call in (d.approval_detail(t, user=dict(OTHER)), _decide(OTHER, t, "forward")):
        with pytest.raises(HTTPException) as e:
            await call
        assert e.value.status_code == 404
    for box in ("mine", "requested", "team"):
        assert all(x["ticket"] != t for x in (await d.approvals_list(box=box, user=dict(OTHER)))["items"])
    ov = await team_api.team_overview(7, None, dict(OTHER))
    assert {m["user_id"] for m in ov["members"]} == {11}
    with pytest.raises(HTTPException):
        await team_api.team_overview(7, 4, dict(OTHER))
    with pytest.raises(ac.ChainError):
        await ac.advance(t, eid=2, uid=3, step=1)


CONTACT_PATHS = ("contact/v3", "contact/v2", "/contact/", "user/get", "user/list", "user/simplelist",
                 "department/list", "department/get", "topapi/v2/user", "topapi/user", "topapi/v2/department",
                 "topapi/department", "listsub", "FeishuContact", "feishu.contact")


def test_新模块绝不调通讯录接口():
    files = [PKG / "shared" / "org_route.py", PKG / "shared" / "approval_chain.py", PKG / "team_api.py",
             ROOT / "frontend" / "src" / "ApprovalBoxes.tsx", ROOT / "frontend" / "src" / "TeamPage.tsx"]
    for f in files:
        s = f.read_text(encoding="utf-8")
        for bad in CONTACT_PATHS:
            assert bad not in s, (f.name, bad)
        assert "lark_oapi" not in s and "httpx" not in s and "aiohttp" not in s, f.name
        assert "open.feishu.cn" not in s and "qyapi.weixin.qq.com" not in s and "oapi.dingtalk.com" not in s


def _dict_keys(name: str) -> set[str]:
    out = set()
    for mm in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*"', (ROOT / "frontend" / "src" / name).read_text(encoding="utf-8")):
        out.add(json.loads(mm.group(1)))
    return out


def test_后端给界面的话都有英文和马来语():
    en, ms = _dict_keys("i18n_en.ts"), _dict_keys("i18n_ms.ts")
    labels = list(ac.MSG.values()) + list(team_api.MSG.values()) + ["老板"]
    miss = [s for s in labels if s not in en or s not in ms]
    assert not miss, "缺译：\n" + "\n".join(miss)


def test_接线_端点门_路由挂载_判定只认库里状态():
    dsrc = (PKG / "dashboard_api.py").read_text(encoding="utf-8")
    for fn, dep in (("approvals_list", "_approver_view"), ("approval_detail", "_approver_view"),
                    ("approvals_version", "_approver_view"), ("approvals_decide", "_approver_stepup")):
        seg = dsrc[dsrc.index(f"async def {fn}("):][:300]
        assert f"Depends({dep})" in seg, fn
    main = (PKG / "main.py").read_text(encoding="utf-8")
    assert "app.router.routes.extend(team_router.routes)" in main
    # 授权源唯一化：放行只认库里硬状态——审批链模块里没有任何从对话文本推断「同意了」的东西
    for f in ("org_route.py", "approval_chain.py"):
        s = (PKG / "shared" / f).read_text(encoding="utf-8")
        assert "chat_memory" not in s and "hub_transcript" not in s and "get_history" not in s
    # 价格红线 / 风控 / 审查员 / 注入防护 / 工具白名单文件一行没碰（审批链模块也不 import 它们来改判定）
    for f in ("org_route.py", "approval_chain.py", "../team_api.py"):
        s = (PKG / "shared" / f).read_text(encoding="utf-8")
        for bad in ("filter_rx_price", "risk_check", "output_reviewer", "injection_guard", "lookup_price"):
            assert bad not in s, (f, bad)


def test_前端_审批中心与我的团队_按后端can显示按钮_带step_旧后端提示升级():
    src = ROOT / "frontend" / "src"
    users = sorted(p.name for p in src.glob("*.tsx")
                   if re.search(r'from "\./(ApprovalBoxes|TeamPage)"', p.read_text(encoding="utf-8")))
    assert users == ["LiquidApp.tsx"]                                                         # 新组件独立文件·两壳拷贝不碰
    app = (src / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert 'it === "审批中心" ? !!orgMe?.org : it === "我的团队" ? !!orgMe?.has_team : true' in app
    assert '"forward"' in app and 't("已同意并上送")' in app                                     # 经营概览卡：中间级批 = 上送
    box = (src / "ApprovalBoxes.tsx").read_text(encoding="utf-8")
    assert "api.approvalsDecide(Number(it.ticket), action, note, (it.can || {}).step ?? null)" in box
    assert "can.forward &&" in box and "can.approve && !pub" in box and "it?.readonly" in box
    assert 'e?.status === 404) setOutdated(true)' in box and "api.approvalsVersion()" in box
    team = (src / "TeamPage.tsx").read_text(encoding="utf-8")
    assert "api.teamOverview(" in team and 'e?.status === 404) setOutdated(true)' in team
    api = (src / "api.ts").read_text(encoding="utf-8")
    i = api.index("approvalsDecide:")
    assert "withReauth(" in api[i:i + 300]
    i = api.index("orgSetSettings:")
    assert "withReauth(" in api[i:i + 200]
    sheets = (src / "ApprovalSheets.tsx").read_text(encoding="utf-8")
    assert "export function StepsTimeline" in sheets and "<StepsTimeline steps={it.steps} />" in sheets
    org_panel = (src / "OrgPanel.tsx").read_text(encoding="utf-8")
    assert "api.orgSetSettings(b)" in org_panel and 'opt("stepwise", "逐级")' in org_panel
    for f in ("ApprovalBoxes.tsx", "TeamPage.tsx"):                                           # 新文件里的 t("中文") 都有英 / 马
        en, ms = _dict_keys("i18n_en.ts"), _dict_keys("i18n_ms.ts")
        for mm in re.finditer(r'(?<![\w.])t\("((?:[^"\\]|\\.)*[一-鿿](?:[^"\\]|\\.)*)"\)', (src / f).read_text(encoding="utf-8")):
            k = json.loads(f'"{mm.group(1)}"')
            assert k in en and k in ms, (f, k)
