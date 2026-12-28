"""组织架构·（代批 / 临时破例 / 上级与管理员下发 / 一键收回）。

锁：
- 三保险（迁移 0035 / schema.sql / 代码自愈同一份 DDL）；零变化（三张表空 + 总闸 FF_ORG_POLICY=0：判定与接口返回逐字段相同）；
- 代批：时间窗边界（开始前 / 开始那一刻 / 到期瞬间）、代批额度与委托人额度取小、超额往上送（委托人那一级本是终审 → 追加老板层）、
  没数字的单默认不能代批（勾了才行）、代批人是发起人时不让代、离开 / 调岗 / 停用当场收回、默认 30 天 / 最长 90 天 / 延长后仍 ≤ 90 天、
  步骤记 acting_uid / delegation_id、回执「李伟（代陈立批）」、飞书 / 企业微信文字批准认代批人、到期扫描通知双方、老板的代批人管老板层；
- 破例：只认来源对话 + 发起人本人、换对话 / 群聊 / 别人不认、过期后对话里写着也拦、只用 1 次、不超过授予人、老板「不允许」不能破、
  永不下放不能破、23:59 默认与 24 小时上限、自动记忆与语义缓存不写、页脚 / 回复末尾那一行、状态块；
- 下发：只能对团队里的人、不能超过自己、老板设定的锁、关闭开关后不能改、授予人被调低当场收紧、调岗当场收回；
- 管理员：范围外一律拒；不能改自己 / 老板 / 角色级 / 停用 / 指定管理员；导入改到范围外整批拒；
- 一键收回三种；永不下放逐项（端点依赖 + 结构化单 / 红线单）；四处修正（补续办回执 / 毛利单老板批过不再起额度单 /
  删账户连带 / 措辞）；全部动作有 audit_log 留痕且哈希链校验通过；多租户；不调通讯录；三语。
"""
from __future__ import annotations

import inspect
import pathlib
import re
from datetime import timedelta
from typing import Any

import pytest
from fastapi import HTTPException

from poc_pharma import dashboard_api as d
from poc_pharma import grant_api as ga
from poc_pharma import org_api, team_api
from poc_pharma.shared import approval_chain as ac
from poc_pharma.shared import approval_gate as ag
from poc_pharma.shared import capability_policy as cp
from poc_pharma.shared import delegation as dg
from poc_pharma.shared import operator_context as oc
from poc_pharma.shared import org, org_policy, org_route, rbac, runtime_flags
from poc_pharma.shared import org_grants as og
from poc_pharma.shared import quota_gate as qg
from poc_pharma.shared import quota_policy as qp
from poc_pharma.shared import temp_exceptions as te
from poc_pharma.shared.kb_tool import current_chat_id
from poc_pharma.tests.unit import _phase4_fakedb as p4

ROOT = pathlib.Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"
SRC = ROOT / "frontend" / "src"
BOSS = {"user_id": 1, "account": "13900000001", "role": "boss", "enterprise_id": 1, "name": "老王"}
CHEN = {"user_id": 2, "account": "chen@corp.com", "role": "manager", "enterprise_id": 1, "name": "陈立"}
LI = {"user_id": 3, "account": "13800000003", "role": "sales", "enterprise_id": 1, "name": "李伟"}
WANG = {"user_id": 4, "account": "13800000004", "role": "sales", "enterprise_id": 1, "name": "王芳"}
ZHOU = {"user_id": 7, "account": "13800000007", "role": "ops", "enterprise_id": 1, "name": "周敏"}
SUN = {"user_id": 8, "account": "13800000008", "role": "manager", "enterprise_id": 1, "name": "孙磊"}
OTHER = {"user_id": 10, "account": "18600000010", "role": "manager", "enterprise_id": 2, "name": "别家经理"}
ROLE_OF = {"web:1": "boss", "web:2": "manager", "web:3": "sales", "web:4": "sales", "web:5": "sales",
           "web:6": "sales", "web:7": "ops", "web:8": "manager", "web:9": "boss", "web:10": "manager",
           "web:11": "sales"}
CHAT = "dash:1:3:c1"


@pytest.fixture
def world(monkeypatch):
    """老王(1·老板) ← 陈立(2·经理·销售部) ← 李伟(3·华东组) ← 王芳(4·华东组)；陈立 ← 刘洋(6·华东组)；
    老王 ← 孙磊(8·经理·运营部) ← 周敏(7·运营)；赵强(5) 停用；别家企业：别家老板(9) ← 别家经理(10) ← 别家员工(11)。
    组织架构要 _build 才有。"""
    db, sink, redis = p4.install(monkeypatch)
    db.add_user(1, 1, "13900000001", "老王", role="boss", open_id="ou_boss")
    db.add_user(2, 1, "chen@corp.com", "陈立", role="manager", open_id="ou_chen", wecom="chen")
    db.add_user(3, 1, "13800000003", "李伟", open_id="ou_li", wecom="li")
    db.add_user(4, 1, "13800000004", "王芳", open_id="ou_wang")
    db.add_user(5, 1, "13800000005", "赵强", status="disabled")
    db.add_user(6, 1, "13800000006", "刘洋", open_id="ou_liu")
    db.add_user(7, 1, "13800000007", "周敏", role="ops")
    db.add_user(8, 1, "13800000008", "孙磊", role="manager")
    db.add_user(9, 2, "18600000099", "别家老板", role="boss")
    db.add_user(10, 2, "18600000010", "别家经理", role="manager")
    db.add_user(11, 2, "18600000011", "别家员工")
    monkeypatch.setattr(rbac, "role_of", lambda k: ROLE_OF.get(k, "default"))
    monkeypatch.setattr(rbac, "name_of", lambda k: "")
    monkeypatch.setattr(rbac, "_DISABLED", {"web:5"})
    monkeypatch.setattr(runtime_flags, "is_on", lambda name, default=None: name == "FF_RBAC" or bool(default))
    yield db, sink, redis
    p4.reset_caches()


async def _build(db) -> dict[str, Any]:
    d1 = (await org.dept_op(1, 1, "create", name="销售部"))["dept_id"]
    d2 = (await org.dept_op(1, 1, "create", name="华东组", parent_id=d1))["dept_id"]
    d3 = (await org.dept_op(1, 1, "create", name="运营部"))["dept_id"]
    pid = {}
    for uid, eid in ((1, 1), (2, 1), (3, 1), (4, 1), (5, 1), (6, 1), (7, 1), (8, 1), (9, 2), (10, 2), (11, 2)):
        pid[uid] = (await org.save_person(eid, 1, {}, user_id=uid))["person_id"]
    for who, mgr, dept in ((2, 1, d1), (3, 2, d2), (4, 3, d2), (6, 2, d2), (8, 1, d3), (7, 8, d3)):
        await org.save_person(1, 1, {"manager_person_id": pid[mgr], "dept_id": dept}, person_id=pid[who])
    for who, mgr in ((10, 9), (11, 10)):
        await org.save_person(2, 9, {"manager_person_id": pid[mgr]}, person_id=pid[who])
    await org_route.refresh()
    return {"pid": pid, "d1": d1, "d2": d2, "d3": d3}


class _As:
    """以某人身份、在某个会话里（异步用例里用·退出即还原·不漏到别的用例）。"""

    def __init__(self, uid: int | None, chat: str = "", eid: int | None = 1, op: str = "") -> None:
        self.uid, self.chat, self.eid, self.op = uid, chat, eid, op

    def __enter__(self) -> _As:
        self.t = (oc.current_operator.set(self.op), oc.current_web_uid.set("" if self.uid is None else str(self.uid)),
                  current_chat_id.set(self.chat), runtime_flags._current_eid.set(self.eid))
        return self

    def __exit__(self, *a: Any) -> None:
        oc.current_operator.reset(self.t[0])
        oc.current_web_uid.reset(self.t[1])
        current_chat_id.reset(self.t[2])
        runtime_flags._current_eid.reset(self.t[3])


async def _submit(task: str, *, uid: int = 3, chat: str = CHAT, agent: str = "sales",
                  measure: dict[str, Any] | None = None) -> int:
    with _As(uid, chat):
        return await ag.submit(chat, agent, task, "须经老板审批", measure=measure, requester_uid=uid)


async def _decide(user: dict[str, Any], t: int, action: str, *, step: int | None = None,
                  exception: dict[str, Any] | None = None, comment: str = "") -> dict[str, Any]:
    body = d.ApprovalDecideBody(ticket=t, action=action, step=step, comment=comment,
                                exception=d.ExceptionSpecBody(**exception) if exception else None)
    return await d.approvals_decide(body, user=dict(user))


async def _q(subject: str, item: str, v: Any, eid: int = 1) -> None:
    await qp.set_limit(eid, subject, item, v, by_uid=1)


def _steps(db, t: int) -> list[tuple[Any, ...]]:
    return [(s["approver_uid"], s["decision"], s["acting_uid"], s["delegation_id"]) for s in db.steps_of(t)]


def _events(db) -> list[str]:
    return [a["event"] for a in db.audit]


async def _deleg(delegator: int, delegate: int, *, by: dict[str, Any] = BOSS, caps: dict[str, Any] | None = None,
                 allow_unmeasured: bool = False, starts_at: Any = None, ends_at: Any = None) -> int:
    out = await dg.create(dict(by), delegator_uid=delegator, delegate_uid=delegate, caps=caps or {},
                          allow_unmeasured=allow_unmeasured, starts_at=starts_at, ends_at=ends_at)
    return int(out["delegation_id"])


async def _settle() -> None:
    import asyncio
    for _ in range(5):
        await asyncio.sleep(0)


def _norm(sql: str) -> str:
    s = re.sub(r"\s+", " ", sql).strip().rstrip(";").strip()
    return re.sub(r"\s*\)", ")", re.sub(r"\(\s*", "(", s))


# ── 三保险 / 零变化 ─────────────────────────────────────────────────────────────────────
def test_三保险_迁移0035_代码自愈_schema同一份DDL_客户机也跑():
    from poc_pharma.db import migrate
    mig = (PKG / "db/migrations/0035_delegation_exception_admin.sql").read_text(encoding="utf-8")
    assert "@central-only" not in mig and "0035_delegation_exception_admin.sql" not in migrate.CENTRAL_ONLY_FILES
    body = "\n".join(ln for ln in mig.splitlines() if not ln.startswith("--"))
    assert [_norm(x) for x in body.split(";") if x.strip()] == [_norm(x) for x in og.all_ddl()]
    schema = (PKG / "db/schema.sql").read_text(encoding="utf-8")
    sbody = _norm("\n".join(ln for ln in schema.splitlines() if not ln.lstrip().startswith("--")))
    for x in og.all_ddl():
        assert _norm(x) in sbody
    for word in ("Boss", "价格红线", "Lucia"):
        assert word not in mig
    # capability_policy 原来只由代码自愈建表：迁移先建表再补列；代码自愈走同一份
    assert cp._DDL[1] == "ALTER TABLE capability_policy ADD COLUMN IF NOT EXISTS granted_by_uid BIGINT"
    # 改经 ddl_guard 排队逐句执行——仍是同一份 _DDL（语句一字不动）
    assert "ddl_guard.run(conn, _DDL" in inspect.getsource(cp._ensure)
    for t in og.TABLES:
        assert f"CREATE TABLE IF NOT EXISTS {t} (" in " ".join(og._DDL)


def _snapshot(tools: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for uid, _role in ((2, "manager"), (3, "sales"), (7, "ops"), (4, "sales")):
        oc.current_web_uid.set(str(uid))
        out[f"cap:{uid}"] = [rbac.can_use(t) for t in tools]
        out[f"quota:{uid}"] = [qp.check(i, 5, uid=uid, eid=1, chat_id=CHAT)["status"]
                               for i in ("deal_amount", "discount_pct", "price_change_pct", "gift_spend")]
    return out


async def test_零变化_三张表空与总闸关_判定与接口逐字段相同(world, monkeypatch):
    db, _, _ = world
    tools = sorted(cp.TOOL_GROUP)
    with _As(None, CHAT):
        base = _snapshot(tools)
        # 出厂公式：没有任何设置时 = ROLE_TOOLS
        for uid, role in ((2, "manager"), (3, "sales"), (7, "ops")):
            allowed = rbac.ROLE_TOOLS[role]
            assert base[f"cap:{uid}"] == [allowed == rbac._ALL or t in allowed for t in tools]
        me = await team_api.team_me(dict(LI))
        assert me == {"enabled": True, "org": False, "is_boss": False, "in_org": False, "has_team": False,
                      "team_size": 0}
        v = await cp.view(1)
        assert set(v) == {"groups", "roles", "people"}
        # 有 数据，但总闸关 → 判定一个都不进（下发行当不存在·破例不算·代批不认）
        await _build(db)
        await _q("user:2", "discount_pct", 20)
        await cp.set_rule(1, "user:3", "biz_data", True, granted_by=2)
        await _q("user:4", "discount_pct", 3)
        db.quota[(1, "user:4", "discount_pct")]["granted_by_uid"] = 2
        t = await _submit("给华康让价 9%", measure={"item": "discount_pct", "value": 9})
        db.excs[99] = {"exception_id": 99, "enterprise_id": 1, "grantee_uid": 3, "granter_uid": 1, "chat_id": CHAT,
                       "kind": "capability", "key": "biz_data", "value": None, "from_ticket": t, "reason": "",
                       "max_uses": None, "used_count": 0, "created_at": og.now(), "expires_at": og.now() + timedelta(hours=3),
                       "revoked_at": None, "revoked_by": ""}
        db.delegs[99] = {"delegation_id": 99, "enterprise_id": 1, "delegator_uid": 2, "delegate_uid": 4,
                         "starts_at": og.now() - timedelta(hours=1), "ends_at": og.now() + timedelta(days=3),
                         "caps": {"discount_pct": 50}, "allow_unmeasured": True, "created_by_uid": 1,
                         "created_at": og.now(), "revoked_at": None, "revoked_by": "", "revoke_reason": ""}
        await og.refresh()
        await cp.refresh()
        await qp.refresh()
        monkeypatch.setenv("FF_ORG_POLICY", "0")
        off = _snapshot(tools)
        assert off["cap:3"] == base["cap:3"] and off["cap:7"] == base["cap:7"]
        assert all(s == qp.NA for k, v in off.items() if k.startswith("quota:") for s in v)
        row = await ag.get_request(t, eid=1)
        can = org_route.can_decide(row, db.steps_of(t), 4, "sales", requester_uids={3})
        assert can == {"approve": False, "forward": False, "reject": False, "step": 1}   # 同：只报当前步号
        assert te.capability_row(1, "web:3", "biz_data", "analyze_sales") is None
        assert dg.live(1) == [] and og.admin_row(1, 2) is None
        me2 = await team_api.team_me(dict(WANG))
        assert "is_delegate" not in me2 and "is_admin" not in me2


# ── 代批 ─────────────────────────────────────────────────────────────────────────────────
async def test_代批_时间窗边界_开始前_开始那一刻_到期瞬间(world, monkeypatch):
    db, _, _ = world
    await _build(db)
    t0 = og.now()
    did = await _deleg(2, 4, starts_at=(t0 + timedelta(hours=1)).isoformat(),
                       ends_at=(t0 + timedelta(hours=5)).isoformat(), caps={"discount_pct": 30})
    row = next(r for r in og._S["deleg"][1] if r["delegation_id"] == did)
    st, en = row["starts_at"], row["ends_at"]
    monkeypatch.setattr(og, "now", lambda: st - timedelta(seconds=1))
    assert dg.acting(1, 2, 4) is None                                   # 开始前：不算
    monkeypatch.setattr(og, "now", lambda: st)
    assert dg.acting(1, 2, 4) is not None                               # 开始那一刻：算（开始 ≤ 现在）
    monkeypatch.setattr(og, "now", lambda: en - timedelta(microseconds=1))
    assert dg.acting(1, 2, 4) is not None
    monkeypatch.setattr(og, "now", lambda: en)
    assert dg.acting(1, 2, 4) is None                                   # 到期瞬间：失效（现在 < 结束·不靠定时任务）
    lst = await dg.list_for(dict(BOSS))
    assert lst[0]["status"] == "expired" and lst[0]["code"] == f"D-{did}"


async def test_代批_期限默认30天_最长90天_延长后仍不超90天_缩短_提前收回(world):
    db, sink, _ = world
    await _build(db)
    did = await _deleg(2, 4, caps={"discount_pct": 10})
    r = db.delegs[did]
    assert abs((r["ends_at"] - r["starts_at"]) - timedelta(days=30)) < timedelta(seconds=5)   # 默认 30 天
    with pytest.raises(dg.DelegationError) as e:
        await _deleg(8, 7, ends_at=(og.now() + timedelta(days=91)).isoformat())
    assert e.value.message == dg.MSG["too_long"]
    with pytest.raises(dg.DelegationError):                             # 一人同时只交给一个人
        await _deleg(2, 6)
    longer = r["starts_at"] + timedelta(days=90)
    out = await dg.extend(dict(BOSS), did, longer.isoformat())
    assert out["ok"] and db.delegs[did]["ends_at"] == longer            # 延长到正好 90 天
    with pytest.raises(dg.DelegationError) as e2:
        await dg.extend(dict(BOSS), did, (r["starts_at"] + timedelta(days=90, hours=1)).isoformat())
    assert e2.value.message == dg.MSG["too_long"]                       # 延长后仍 ≤ 开始 + 90 天
    shorter = og.now() + timedelta(days=2)
    await dg.extend(dict(CHEN), did, shorter.isoformat())                # 委托人自己也能改（缩短）
    assert db.delegs[did]["ends_at"] == shorter
    with pytest.raises(dg.DelegationError):
        await dg.extend(dict(CHEN), did, (og.now() - timedelta(hours=1)).isoformat())   # 改到现在之前请用「收回」
    with pytest.raises(dg.DelegationError) as e3:
        await dg.extend(dict(WANG), did, shorter.isoformat())            # 代批人 / 别人不能改
    assert e3.value.status == 403
    await dg.revoke(dict(CHEN), did)                                      # 提前收回
    assert db.delegs[did]["revoke_reason"] == "manual" and dg.acting(1, 2, 4) is None
    assert {"delegation_created", "delegation_extended", "delegation_revoked"} <= set(_events(db))
    assert any("已收回" in txt for u, txt in sink.web if u == 4)          # 通知双方


async def test_代批_谁能建_老板给任何人含自己_上级要开关且只能给自己(world):
    db, _, _ = world
    await _build(db)
    did = await _deleg(1, 8, caps={"deal_amount": 100000})               # 老板给自己建
    assert db.delegs[did]["delegator_uid"] == 1
    with pytest.raises(dg.DelegationError) as e:
        await _deleg(2, 4, by=CHEN)                                       # 开关没开
    assert e.value.message == dg.MSG["switch_off"]
    await org.save_settings(1, 1, {"superiors_can_delegate": True})
    with pytest.raises(dg.DelegationError) as e2:
        await _deleg(8, 7, by=CHEN)                                       # 上级只能给自己
    assert e2.value.message == dg.MSG["self_only"]
    assert await _deleg(2, 4, by=CHEN)
    with pytest.raises(dg.DelegationError) as e3:
        await _deleg(4, 6, by=BOSS)                                       # 王芳没有下属 = 没有审批职责
    assert e3.value.message == dg.MSG["no_duty"]
    with pytest.raises(dg.DelegationError):
        await _deleg(3, 5, by=BOSS)                                       # 停用的账号不能当代批人


async def test_代批_额度与委托人额度取小_超额往上送_终审一级追加老板层_步骤与回执(world):
    db, sink, _ = world
    await _build(db)
    await _q("user:2", "discount_pct", 10)                                # 陈立自己能%
    did = await _deleg(2, 6, caps={"discount_pct": 15})                  # 代批额度写 15，但委托人只有 10 → 取 10
    t = await _submit("给华康让价 9%", uid=4, chat="dash:1:4:c1", measure={"item": "discount_pct", "value": 9})
    assert [s[0] for s in _steps(db, t)] == [3, 2]                        # 王芳 → 李伟 → 陈立（10% 覆盖）
    await _decide(LI, t, "forward")
    row = await ag.get_request(t, eid=1)
    can = org_route.can_decide(row, db.steps_of(t), 6, "sales", requester_uids={4})
    assert can["approve"] and can["as_delegate"]["delegation_id"] == did
    out = await _decide({"user_id": 6, "role": "sales", "enterprise_id": 1, "name": "刘洋"}, t, "approve")
    assert out["status"] == "APPROVED" and out["by"] == "刘洋（代陈立批）"
    assert _steps(db, t)[-1] == (2, "approved", 6, did)                   # 步骤记 acting / delegation_id
    await _settle()
    assert sink.notified[-1]["by"] == "刘洋（代陈立批）"
    # 12% 超过 min(15, 10)=10 → 代批人只能同意并上送；陈立那一级本是终审 → 追加老板层
    t2 = await _submit("给华康让价 12%", uid=4, chat="dash:1:4:c2", measure={"item": "discount_pct", "value": 12})
    assert [s[0] for s in _steps(db, t2)] == [3, 2, None]                 # 陈立 10% 不覆盖 12% → 一路到老板
    await _q("user:2", "discount_pct", 15)
    t3 = await _submit("给华康让价 12%", uid=4, chat="dash:1:4:c3", measure={"item": "discount_pct", "value": 12})
    await _decide(LI, t3, "forward")
    await _q("user:2", "discount_pct", 11)                                # 委托人此刻只有 11 → 代批 min(15, 11) 不覆盖 12
    row3 = await ag.get_request(t3, eid=1)
    can3 = org_route.can_decide(row3, db.steps_of(t3), 6, "sales", requester_uids={4})
    assert can3["forward"] and not can3["approve"]
    r = await _decide({"user_id": 6, "role": "sales", "enterprise_id": 1, "name": "刘洋"}, t3, "approve")
    assert r["forwarded"] and r["boss_layer"]
    st3 = _steps(db, t3)
    assert st3[-2] == (2, "forwarded", 6, did) and st3[-1][0] is None and st3[-1][1] == "pending"
    assert db.tickets[t3]["assignee_uid"] is None and db.tickets[t3]["status"] == "PENDING"
    assert any("（代陈立）已同意" in txt for u, txt in sink.web if u == 4)


async def test_代批_没数字的单默认不能代_勾了才能_代批人是发起人时不让代(world):
    db, _, _ = world
    await _build(db)
    did = await _deleg(2, 6, caps={"discount_pct": 50})
    t = await _submit("这单走特批，客户华康", uid=4, chat="dash:1:4:x")       # 没有数字：一路到老板层
    await _decide(LI, t, "forward")
    row = await ag.get_request(t, eid=1)
    assert org_route.can_decide(row, db.steps_of(t), 6, "sales", requester_uids={4}) == \
        {"approve": False, "forward": False, "reject": False, "step": 2}  # 默认不能代批没数字的单
    await dg.revoke(dict(BOSS), did)
    did2 = await _deleg(2, 6, caps={"discount_pct": 50}, allow_unmeasured=True)
    can = org_route.can_decide(row, db.steps_of(t), 6, "sales", requester_uids={4})
    assert can["forward"] and not can["approve"] and can["as_delegate"]["delegation_id"] == did2
    # caps 里没写这一项 = 不能代批这一项
    t2 = await _submit("改正常价 3%", uid=4, chat="dash:1:4:y", measure={"item": "price_change_pct", "value": 3})
    await _decide(LI, t2, "forward")
    row2 = await ag.get_request(t2, eid=1)
    assert not any(org_route.can_decide(row2, db.steps_of(t2), 6, "sales", requester_uids={4})[k]
                   for k in ("approve", "forward", "reject"))
    # 代批人恰好是发起人：自己不能批自己
    await dg.revoke(dict(BOSS), did2)
    await _deleg(2, 3, caps={"discount_pct": 50}, allow_unmeasured=True)
    t3 = await _submit("给华康让价 5%", uid=3, chat="dash:1:3:z", measure={"item": "discount_pct", "value": 5})
    row3 = await ag.get_request(t3, eid=1)
    assert org_route.can_decide(row3, db.steps_of(t3), 3, "sales", requester_uids={3})["approve"] is False
    with pytest.raises(HTTPException) as e:
        await _decide(LI, t3, "approve")
    assert e.value.status_code in (403, 404)


async def test_代批_离开_调岗_停用当场收回(world):
    db, sink, _ = world
    b = await _build(db)
    did = await _deleg(2, 6, caps={"discount_pct": 50})
    await org_api.org_person(org_api.PersonBody(person_id=b["pid"][6], status="left"), user=dict(BOSS))
    assert db.delegs[did]["revoke_reason"] == "left"
    did2 = await _deleg(2, 4, caps={"discount_pct": 50})
    await org_api.org_person(org_api.PersonBody(person_id=b["pid"][4], manager_person_id=b["pid"][2]), user=dict(BOSS))
    assert db.delegs[did2]["revoke_reason"] == "moved"                    # 代批人调岗
    did3 = await _deleg(8, 7, caps={"deal_amount": 1})
    db.users[7]["status"] = "disabled"
    rbac._DISABLED.add("web:7")
    await ac.after_org_change(1)
    assert db.delegs[did3]["revoke_reason"] == "disabled"
    assert any("调岗" in txt for _u, txt in sink.web)


async def test_代批_到期扫描标收回并通知双方(world, monkeypatch):
    db, sink, _ = world
    await _build(db)
    did = await _deleg(2, 6, caps={"discount_pct": 5})
    db.delegs[did]["ends_at"] = og.now() - timedelta(minutes=1)
    assert await dg.sweep() == 1
    assert db.delegs[did]["revoke_reason"] == "expired"
    assert sum(1 for u, txt in sink.web if u in (2, 6) and "已到期" in txt) == 2


async def test_代批_文字批准_飞书企业微信认代批人_只限他代批的单(world):
    db, _, _ = world
    await _build(db)
    await _q("user:2", "discount_pct", 10)
    await _deleg(2, 6, caps={"discount_pct": 10})
    t = await _submit("给华康让价 6%", uid=4, chat="dash:1:4:im", measure={"item": "discount_pct", "value": 6})
    await _decide(LI, t, "forward")
    reply, row = await ac.decide_by_text(uid=6, eid=1, approved=True, ticket=t, comment="", by="刘洋")
    assert row is not None and row["status"] == "APPROVED" and "刘洋（代陈立批）" in reply
    t2 = await _submit("给华康让价 7%", uid=4, chat="dash:1:4:im2", measure={"item": "discount_pct", "value": 7})
    reply2, row2 = await ac.decide_by_text(uid=6, eid=1, approved=True, ticket=t2, comment="", by="刘洋")
    assert row2 is None and ac.MSG["not_yours"] in reply2              # 还在李伟那一级：不是他代批的
    src = (PKG / "main.py").read_text(encoding="utf-8")
    assert "delegation.boss_acting(eid, int(uid0))" in src
    assert "delegation.boss_acting(eid, int(acct[\"user_id\"]))" in (PKG / "wecom/service.py").read_text(encoding="utf-8")


async def test_代批_老板的代批人管老板层与只老板批的单_额度以内_待我审批(world):
    db, _, _ = world
    await _build(db)
    did = await _deleg(1, 8, caps={"discount_pct": 20})                   # 老板交给孙磊
    t = await _submit("给华康让价 15%", uid=2, chat="dash:1:2:b", measure={"item": "discount_pct", "value": 15})
    assert db.tickets[t]["route_mode"] == "legacy"                        # 陈立的上级就是老板 → 只老板批
    lst = await d.approvals_list(box="mine", user=dict(SUN))
    item = next(x for x in lst["items"] if x["ticket"] == t)
    assert item["can"]["approve"] and item["can"]["as_delegate"]["boss_layer"]
    out = await _decide(SUN, t, "approve")
    assert out["status"] == "APPROVED" and out["by"] == "孙磊（代老王批）"
    assert _steps(db, t) == [(None, "approved", 8, did)]                 # legacy 单补记一条审批步
    assert await ac.decided_by_approver(t) is True
    t2 = await _submit("给华康让价 25%", uid=2, chat="dash:1:2:c", measure={"item": "discount_pct", "value": 25})
    row2 = await ag.get_request(t2, eid=1)
    assert not org_route.can_decide(row2, [], 8, "manager", requester_uids={2})["approve"]   # 超过代批额度：留给老板
    t3 = await _submit("这单走特批，客户华康", uid=2, chat="dash:1:2:d")
    row3 = await ag.get_request(t3, eid=1)
    assert not org_route.can_decide(row3, [], 8, "manager", requester_uids={2})["approve"]   # 没数字：没勾不能代
    ids = {x["ticket"] for x in (await d.approvals_list(box="mine", user=dict(SUN)))["items"]}
    assert t2 not in ids and t3 not in ids                              # 不在代批额度里的不进「待我审批」
    me = await team_api.team_me(dict(SUN))
    assert me.get("is_delegate") is True


# ── 临时破例 ─────────────────────────────────────────────────────────────────────────────
async def _exc_ticket(db, *, value: float = 9.0, chat: str = CHAT, uid: int = 3) -> int:
    """李伟（3）在 chat 发起一张让价单，返回单号。"""
    return await _submit(f"给华康让价 {value:g}%", uid=uid, chat=chat, measure={"item": "discount_pct", "value": value})


async def test_破例_只在来源对话加发起人本人有效_换对话别人不认_页脚与回复末尾(world):
    db, sink, _ = world
    await _build(db)
    await _q("user:2", "discount_pct", 15)                                # 陈立能%
    await _q("role:sales", "discount_pct", 5)                             # 销售自己 5%
    t = await _exc_ticket(db, value=9)
    out = await _decide(CHEN, t, "approve_exception", exception={"kind": "quota", "key": "discount_pct", "value": 12})
    assert out["status"] == "APPROVED" and out["exception"]["label"] == "让价幅度 ≤ 12%"
    eid_ = out["exception"]["id"]
    assert db.excs[eid_]["chat_id"] == CHAT and db.excs[eid_]["grantee_uid"] == 3 and db.excs[eid_]["granter_uid"] == 2
    assert {"exception_opened", "approval_decided"} <= set(_events(db)) or "exception_opened" in _events(db)
    with _As(3, CHAT):
        await te.prime(CHAT, "", "3")
        blk = te.context_block()[0]["text"]
        assert "本对话临时口径" in blk and "让价幅度 ≤ 12%" in blk and "今天 23:59" in blk and f"E-{eid_}" in blk
        assert te.in_turn()
        r = await qg.tool_check("discount_pct", 11)
        assert r["status"] == qp.PASS and r["source"] == "exception" and r["exception_code"] == f"E-{eid_}"
        assert db.excs[eid_]["used_count"] == 1 and "exception_used" in _events(db)
        note = te.turn_note()
        assert note.startswith("本单按临时口径（批准人 陈立 · 破例单 E-") and "有效至" in note
        assert te.internal_note() == te.INTERNAL_PREFIX + note   # P11＝B：只进内部说明，回复末尾不再加
        assert not hasattr(te, "reply_tail")
        assert (await qg.tool_check("discount_pct", 13))["status"] == qp.OVER      # 超过破例值照常走审批
    with _As(3, "dash:1:3:other"):                                        # 换对话：不认
        await te.prime("dash:1:3:other", "", "3")
        assert te.context_block() == [] and not te.in_turn()
        assert (await qg.tool_check("discount_pct", 11))["status"] == qp.OVER
    with _As(4, CHAT):                                                    # 换人：不认
        await te.prime(CHAT, "", "4")
        assert te.context_block() == []
        assert (await qg.tool_check("discount_pct", 11))["status"] == qp.OVER
    assert any("临时放宽" in txt for u, txt in sink.web if u == 3)        # 告诉发起人本人


async def test_破例_过期后对话里写着也拦_状态块改为已失效_只用1次(world, monkeypatch):
    db, _, _ = world
    await _build(db)
    await _q("user:2", "discount_pct", 15)
    await _q("role:sales", "discount_pct", 5)
    t = await _exc_ticket(db, value=9)
    out = await _decide(CHEN, t, "approve_exception",
                        exception={"kind": "quota", "key": "discount_pct", "value": 12, "max_uses": 1})
    eid_ = out["exception"]["id"]
    with _As(3, CHAT):
        assert (await qg.tool_check("discount_pct", 11))["status"] == qp.PASS
        assert (await qg.tool_check("discount_pct", 11))["status"] == qp.OVER   # 只用 1 次：第二次照常拦
        await te.prime(CHAT, "", "3")
        assert "已失效" in te.context_block()[0]["text"]
    t2 = await _exc_ticket(db, value=8, chat="dash:1:3:c2")
    out2 = await _decide(CHEN, t2, "approve_exception", exception={"kind": "quota", "key": "discount_pct", "value": 12})
    exp = db.excs[out2["exception"]["id"]]["expires_at"]
    monkeypatch.setattr(og, "now", lambda: exp + timedelta(seconds=1))   # 到点即失效（判定时实时算）
    with _As(3, "dash:1:3:c2"):
        assert (await qg.tool_check("discount_pct", 11))["status"] == qp.OVER
        await te.prime("dash:1:3:c2", "", "3")
        assert "已失效" in te.context_block()[0]["text"]
    db.excs[out2["exception"]["id"]]["expires_at"] = p4._now() - timedelta(minutes=1)   # 库里的 now() 也过了期
    assert await te.sweep() >= 1 and "exception_expired" in _events(db)
    assert db.excs[eid_]["used_count"] == 1


async def test_破例_23点59默认_24小时上限_次数范围(world):
    db, _, _ = world
    await _build(db)
    await _q("user:2", "discount_pct", 15)
    t = await _exc_ticket(db)
    row = await ag.get_request(t, eid=1)
    norm = await te.validate(row, dict(CHEN), {"kind": "quota", "key": "discount_pct", "value": 10})
    loc = norm["expires_at"].astimezone(te._tz())
    assert (loc.hour, loc.minute) == (23, 59) and loc.date() == og.now().astimezone(te._tz()).date()
    soon = (og.now() + timedelta(hours=23, minutes=59)).isoformat()
    assert (await te.validate(row, dict(CHEN), {"kind": "quota", "key": "discount_pct", "value": 10, "until": soon}))
    for bad, key in ((og.now() + timedelta(hours=24, minutes=5)).isoformat(), "too_long"), \
                    ((og.now() - timedelta(minutes=1)).isoformat(), "bad_until"):
        with pytest.raises(te.ExceptionError) as e:
            await te.validate(row, dict(CHEN), {"kind": "quota", "key": "discount_pct", "value": 10, "until": bad})
        assert e.value.message == te.MSG[key]
    for mu in (0, 1, 20):
        assert await te.validate(row, dict(CHEN), {"kind": "quota", "key": "discount_pct", "value": 10, "max_uses": mu})
    with pytest.raises(te.ExceptionError):
        await te.validate(row, dict(CHEN), {"kind": "quota", "key": "discount_pct", "value": 10, "max_uses": 21})


async def test_破例_不超过授予人_老板不允许不能破_永不下放不能破_群聊不能开(world, monkeypatch):
    db, _, _ = world
    await _build(db)
    await _q("user:2", "discount_pct", 10)
    t = await _exc_ticket(db, value=9)
    await _decide(LI, t, "forward") if db.tickets[t]["assignee_uid"] == 3 else None
    with pytest.raises(HTTPException) as e:
        await _decide(CHEN, t, "approve_exception", exception={"kind": "quota", "key": "discount_pct", "value": 12})
    assert e.value.status_code == 403 and "10%" in e.value.detail             # 不能超过你自己的额度（10%）
    assert db.tickets[t]["status"] == "PENDING"                               # 核不过：整单不批
    await cp.set_rule(1, "user:3", "biz_data", False)                          # 老板对李伟设「不允许」
    with pytest.raises(HTTPException) as e2:
        await _decide(BOSS, t, "approve_exception", exception={"kind": "capability", "key": "biz_data"})
    assert e2.value.detail == te.MSG["boss_denied"]
    with pytest.raises(HTTPException) as e3:
        await _decide(BOSS, t, "approve_exception", exception={"kind": "quota", "key": "margin_redline", "value": 1})
    assert e3.value.detail == te.MSG["never"]
    tm = await _submit("【报价单审批】给客户 华康出报价单：A（低于出厂价）", chat="dash:1:3:m",
                       measure={"item": "margin_redline"})
    with pytest.raises(HTTPException) as e4:
        await _decide(BOSS, tm, "approve_exception", exception={"kind": "quota", "key": "discount_pct", "value": 5})
    assert e4.value.detail == te.MSG["never"]
    from poc_pharma.feishu import colleague

    async def _group(chat_id: str) -> str:
        return "group"
    monkeypatch.setattr(colleague, "chat_kind", _group)
    with pytest.raises(HTTPException) as e5:
        await _decide(BOSS, t, "approve_exception", exception={"kind": "quota", "key": "discount_pct", "value": 5})
    assert e5.value.detail == te.MSG["group_chat"]
    assert db.excs == {}


async def test_破例_能力类_6a优先于6b_授予人失去能力即不算_工具用一次留痕(world, monkeypatch):
    db, _, _ = world
    await _build(db)
    t = await _exc_ticket(db, value=9)
    out = await _decide(BOSS, t, "approve_exception", exception={"kind": "capability", "key": "biz_data"})
    eid_ = out["exception"]["id"]
    with _As(3, CHAT):
        assert rbac.can_use("analyze_sales") is True                         # 6b：本对话放行
        assert rbac.guard("analyze_sales") is None
        await _settle()
        assert db.excs[eid_]["used_count"] == 1 and te.turn_note()
    with _As(3, "dash:1:3:zz"):
        assert rbac.can_use("analyze_sales") is False                        # 换对话：照出厂（销售看不了经营数据）
    # 授予人此刻不能用 → 破例不算（老板开的永远算；换成上级开的再看）
    db.excs[eid_]["granter_uid"] = 2
    await og.refresh()
    await cp.set_rule(1, "user:2", "biz_data", False)
    with _As(3, CHAT):
        assert rbac.can_use("analyze_sales") is False
    await cp.set_rule(1, "user:2", "biz_data", None)
    await cp.set_rule(1, "user:3", "biz_data", False)                         # 老板「不允许」→ 6a 硬顶
    with _As(3, CHAT):
        assert rbac.can_use("analyze_sales") is False


async def test_破例_自动记忆与语义缓存不读不写(world):
    db, _, _ = world
    await _build(db)
    t = await _exc_ticket(db, value=9)
    await _decide(BOSS, t, "approve_exception", exception={"kind": "quota", "key": "discount_pct", "value": 12})
    from poc_pharma.shared import auto_memory, semantic_cache
    with _As(3, CHAT):
        await te.prime(CHAT, "", "3")
        assert semantic_cache._personalized() is True
        assert auto_memory._temp_policy_turn() is True
        assert await auto_memory.maybe_capture("sales", "记住：以后华康的让价都按 12% 办", "", chat_id=CHAT) == 0
    with _As(3, "dash:1:3:none"):
        await te.prime("dash:1:3:none", "", "3")
        assert auto_memory._temp_policy_turn() is False
    src = (PKG / "shared/llm_cache.py").read_text(encoding="utf-8")
    assert "from poc_pharma.shared.temp_exceptions import context_block as temp_policy_block" in src
    assert src.index("temp_policy_block") < src.index("hub_files_block") < src.index("clock_block")
    sb = (PKG / "shared/service_base.py").read_text(encoding="utf-8")
    assert sb.count("await _prime_temp_policy(agent_name, request)") == 2 and "reply_tail" not in sb   # P11＝B


async def test_破例_单据上不印_报价单PDF与合同与价目表(world, tmp_path):
    """（P11＝B）：临时破例不印在给客户的单据上——就算有人把 temp_note 塞进单据数据也不印。"""
    from poc_pharma.generators.contract_drafter import generate_contract_docx
    from poc_pharma.generators.pdf_pricelist import generate_price_list_pdf
    from poc_pharma.generators.pdf_quotation import generate_quotation_pdf
    from poc_pharma.shared import pdf_engine
    note = "本单按临时口径（批准人 陈立 · 破例单 E-12 · 有效至 11-07 23:59）"
    q = {"company_name": "演示公司", "customer_name": "华康", "customer_tier": "A", "valid_until": "2026-12-01",
         "sales_person": "李伟", "items": [{"product_name": "A", "spec": "", "qty": 1, "unit_price": 10, "total": 10}],
         "total_amount": 10, "temp_note": note}
    pq = generate_quotation_pdf(q, tmp_path / "q.pdf")
    pl = generate_price_list_pdf({"company_name": "演示公司", "tier_label": "批发价", "generated_on": "2026-11-12",
                                  "items": [], "temp_note": note}, tmp_path / "p.pdf")
    if pdf_engine.available():
        for f in (pq, pl):
            text = pdf_engine.text_layer(f.read_bytes())
            assert "演示公司" in text and "临时口径" not in text and "破例" not in text
    from docx import Document
    c = generate_contract_docx({"contract_no": "C-1", "party_a": "华康", "party_b": "演示公司", "products": [],
                                "total_amount": 0, "validity_months": 12, "sales_person": "李伟", "temp_note": note},
                               tmp_path / "c.docx")
    body = "\n".join(p.text for p in Document(str(c)).paragraphs)
    assert "华康" in body and "临时口径" not in body and "破例" not in body
    for rel in ("agents/sales/capabilities/quotation_gen.py", "agents/sales/capabilities/contract_gen.py",
                "agents/sales/capabilities/price_list_gen.py"):
        src = (PKG / rel).read_text(encoding="utf-8")
        assert "_tex.turn_note()" in src and '["temp_note"]' not in src, rel          # 用没用到照样判，但不进单据数据
        assert 'result["internal_note"] = _tex.internal_note()' in src and "_tex.log_output(" in src, rel


async def test_破例_没有底子额度时只放宽不收紧_收回_清单(world):
    db, _, _ = world
    await _build(db)
    await _q("role:manager", "deal_amount", 1)                             # 企业设过额度，但销售没有 deal_amount
    t = await _exc_ticket(db, value=9)
    out = await _decide(BOSS, t, "approve_exception", exception={"kind": "quota", "key": "deal_amount", "value": 50000})
    with _As(3, CHAT):
        assert (await qg.tool_check("deal_amount", 30000))["status"] == qp.PASS     # 破例内：放
        assert (await qg.tool_check("deal_amount", 90000))["status"] == qp.NA       # 超了破例值：照原来（不适用·不收紧）
    lst = await te.list_for(1, dict(CHEN))
    assert lst == [] or all(x["granter_uid"] == 2 or x["grantee_uid"] == 2 for x in lst)
    with pytest.raises(te.ExceptionError) as e:
        await te.revoke(1, dict(CHEN), out["exception"]["id"])                 # 不是开的人
    assert e.value.status == 403
    mine = await te.list_for(1, dict(LI))
    assert mine[0]["status"] == "active" and mine[0]["can_revoke"] is False
    await ga.exceptions_revoke(out["exception"]["id"], None, user=dict(BOSS))
    assert db.excs[out["exception"]["id"]]["revoked_at"] is not None and "exception_revoked" in _events(db)
    with _As(3, CHAT):
        assert (await qg.tool_check("deal_amount", 30000))["status"] == qp.NA


# ── 上级下发 ─────────────────────────────────────────────────────────────────────────────
async def _grant_q(user: dict[str, Any], uid: int, item: str, limit: Any) -> dict[str, Any]:
    return await ga.grants_set_quota(ga.GrantQuotaBody(user_id=uid, item=item, limit=limit), user=dict(user))


async def _grant_c(user: dict[str, Any], uid: int, group: str, allowed: Any) -> dict[str, Any]:
    return await ga.grants_set_capability(ga.GrantCapBody(user_id=uid, group=group, allowed=allowed), user=dict(user))


async def _err(coro: Any) -> HTTPException:
    with pytest.raises(HTTPException) as e:
        await coro
    return e.value


async def test_下发_只能对团队里的人_不能超过自己_老板设定的锁_关闭开关后不能改(world):
    db, _, _ = world
    b = await _build(db)
    e = await _err(_grant_q(CHEN, 3, "discount_pct", 5))
    assert e.status_code == 403 and e.detail == og.MSG["switch_off"]                 # 出厂关
    await org.save_settings(1, 1, {"superiors_can_grant": True})
    e = await _err(_grant_q(CHEN, 3, "discount_pct", 5))
    assert e.detail == og.MSG["no_own_quota"]                                         # 自己没有这项额度
    await _q("user:2", "discount_pct", 10)
    out = await _grant_q(CHEN, 3, "discount_pct", 8)
    assert out["granted_by"] == 2 and db.quota[(1, "user:3", "discount_pct")]["granted_by_uid"] == 2
    e = await _err(_grant_q(CHEN, 3, "discount_pct", 12))
    assert e.status_code == 400 and e.detail == "不能超过你自己的额度（10%）"
    e = await _err(_grant_q(CHEN, 8, "discount_pct", 5))
    assert e.detail == og.MSG["not_team"]                                             # 孙磊不在陈立团队
    e = await _err(_grant_q(CHEN, 1, "discount_pct", 5))
    assert e.status_code == 400                                                       # 老板不受限
    await _q("user:4", "discount_pct", 6)                                             # 老板直接给王芳设过
    e = await _err(_grant_q(CHEN, 4, "discount_pct", 5))
    assert e.detail == og.MSG["boss_lock"]                                            # 「老板设定」锁
    out2 = await _grant_c(CHEN, 3, "biz_data", True)                                  # 经理整组都能用经营数据
    assert out2["granted_by"] == 2
    e = await _err(_grant_c(CHEN, 3, "content", True))                               # 陈立自己没有「内容与发布」整组
    assert e.detail == og.MSG["not_own_cap"]
    assert await _grant_c(CHEN, 3, "web", False)                                      # 关可以随便关
    # 关掉开关：不能再改；已经下发的照旧算（要清就一键收回）
    await org.save_settings(1, 1, {"superiors_can_grant": False})
    e = await _err(_grant_q(CHEN, 3, "discount_pct", 7))
    assert e.detail == og.MSG["switch_off"]
    assert qp.effective(3, "discount_pct", eid=1) == 8
    view = await ga.grants_view(user=dict(BOSS))
    li = next(p for p in view["people"] if p["user_id"] == 3)
    assert li["quotas"]["discount_pct"]["source"] == "granted" and li["quotas"]["discount_pct"]["by_name"] == "陈立"
    assert li["capabilities"]["biz_data"]["source"] == "granted"
    wang = next(p for p in view["people"] if p["user_id"] == 4)
    assert wang["quotas"]["discount_pct"]["by_name"] == "老板"
    assert "grant_quota_set" in _events(db) and "grant_capability_set" in _events(db)
    _ = b


async def test_下发_授予人被调低当场收紧_失去能力当场关_调岗当场收回(world):
    db, _, _ = world
    b = await _build(db)
    await org.save_settings(1, 1, {"superiors_can_grant": True})
    await _q("user:2", "discount_pct", 10)
    await _grant_q(CHEN, 3, "discount_pct", 8)
    await _grant_c(CHEN, 3, "biz_data", True)
    with _As(3, "dash:1:3:g"):
        assert qp.effective(3, "discount_pct", eid=1) == 8 and rbac.can_use("analyze_sales") is True
        await _q("user:2", "discount_pct", 6)                                          # 授予人被调低
        assert qp.effective(3, "discount_pct", eid=1) == 6
        await cp.set_rule(1, "user:2", "biz_data", False)                              # 授予人失去这项能力
        assert rbac.can_use("analyze_sales") is False
        await cp.set_rule(1, "user:2", "biz_data", None)
        assert rbac.can_use("analyze_sales") is True
    # 调岗：李伟改挂孙磊名下 → 陈立下发给他的当场收回（老板直接设给他本人的保留）
    await _q("user:3", "price_change_pct", 4)
    await org_api.org_person(org_api.PersonBody(person_id=b["pid"][3], manager_person_id=b["pid"][8]), user=dict(BOSS))
    assert (1, "user:3", "discount_pct") not in db.quota and (1, "user:3", "biz_data") not in db.caps
    assert db.quota[(1, "user:3", "price_change_pct")]["granted_by_uid"] is None
    assert "grant_revoked" in _events(db)


# ── 管理员 ─────────────────────────────────────────────────────────────────────────────
async def _admin(db, b: dict[str, Any], **scope: Any) -> None:
    base = {"dept_ids": [b["d2"]], "can_edit_org": True, "can_import": False, "cap_groups": ["quote", "biz_data"],
            "quota_caps": {"deal_amount": 100000}}
    base.update(scope)
    await ga.admins_set(ga.AdminBody(user_id=7, scope=ga.AdminScopeBody(**base)), user=dict(BOSS))


async def test_管理员_范围内能设个人级_范围外一律拒_不能改自己与老板(world):
    db, _, _ = world
    b = await _build(db)
    await _admin(db, b)
    assert (await ga.admins_list(user=dict(BOSS)))["items"][0]["active"] is True
    out = await _grant_q(ZHOU, 4, "deal_amount", 80000)                               # 王芳在华东组
    assert out["granted_by"] == 7 and qp.effective(4, "deal_amount", eid=1) == 80000   # 上限是老板划的，不是周敏自己有没有
    e = await _err(_grant_q(ZHOU, 4, "deal_amount", 120000))
    assert e.detail == "不能超过老板给你划的上限（¥100,000）"
    e = await _err(_grant_q(ZHOU, 4, "discount_pct", 3))
    assert e.detail == og.MSG["quota_not_in_scope"]
    assert await _grant_c(ZHOU, 4, "biz_data", True)
    e = await _err(_grant_c(ZHOU, 4, "content", True))
    assert e.detail == og.MSG["cap_not_in_scope"]
    e = await _err(_grant_q(ZHOU, 8, "deal_amount", 1))                               # 孙磊在运营部：范围外
    assert e.detail == og.MSG["not_in_scope"]
    assert (await _err(_grant_q(ZHOU, 7, "deal_amount", 1))).detail == og.MSG["self_target"]
    assert (await _err(_grant_q(ZHOU, 1, "deal_amount", 1))).status_code == 400
    # 组织架构：范围内能改、范围外 / 自己 / 老板 / 挪出范围一律拒
    await org_api.org_person(org_api.PersonBody(person_id=b["pid"][4], title="资深销售"), user=dict(ZHOU))
    for body, key in ((org_api.PersonBody(person_id=b["pid"][4], dept_id=b["d1"]), "org_scope_out"),
                      (org_api.PersonBody(person_id=b["pid"][8], title="x"), "org_scope_person"),
                      (org_api.PersonBody(person_id=b["pid"][7], title="x"), "org_scope_self"),
                      (org_api.PersonBody(person_id=b["pid"][1], title="x"), "org_scope_boss"),
                      (org_api.PersonBody(person_id=b["pid"][4], manager_person_id=b["pid"][8]), "org_scope_manager")):
        e = await _err(org_api.org_person(body, user=dict(ZHOU)))
        assert e.status_code == 403 and e.detail == og.MSG[key], key
    assert (await org_api.org_departments(org_api.DeptOpBody(op="create", name="华东二组", parent_id=b["d2"]),
                                          user=dict(ZHOU)))["ok"]
    e = await _err(org_api.org_departments(org_api.DeptOpBody(op="create", name="新部门"), user=dict(ZHOU)))
    assert e.detail == og.MSG["org_scope_top"]
    e = await _err(org_api.org_departments(org_api.DeptOpBody(op="rename", dept_id=b["d3"], name="x"), user=dict(ZHOU)))
    assert e.detail == og.MSG["org_scope_dept"]
    tree = await org_api.org_tree(dict(ZHOU))
    assert tree["is_admin"] and {p["name"] for p in tree["people"]} >= {"李伟", "王芳"}
    assert not {p["name"] for p in tree["people"]} & {"孙磊", "老王", "陈立"}


async def test_管理员_不能做永不下放的事_端点依赖逐项只老板(world):
    from poc_pharma import capability_api, governance_api, quota_api
    routers = [d.router, capability_api.router, quota_api.router, org_api.router, ga.router, governance_api.router]
    deps_ok = {d._boss_only, d._boss_only_stepup}
    seen = set()
    for r in routers:
        for route in r.routes:
            for m in getattr(route, "methods", set()) or set():
                key = (m, getattr(route, "path", ""))
                if key in org_policy.NEVER_ENDPOINTS:
                    calls = {dep.call for dep in route.dependant.dependencies}
                    assert calls & deps_ok, key
                    seen.add(key)
    assert seen == set(org_policy.NEVER_ENDPOINTS), set(org_policy.NEVER_ENDPOINTS) - seen
    assert org_policy.NEVER_AGENTS == org_route.NEVER_AGENTS and org_policy.NEVER_KEYS == org_route.REDLINE_ITEMS


async def test_永不下放_代批人_管理员_有破例的人_上级都批不了结构化单与红线单(world):
    db, _, _ = world
    b = await _build(db)
    await _admin(db, b)
    await _deleg(1, 8, caps={"deal_amount": 10**9, "discount_pct": 100}, allow_unmeasured=True)   # 老板的代批人
    await _deleg(2, 6, caps={"deal_amount": 10**9}, allow_unmeasured=True)                         # 陈立的代批人
    tickets = [await _submit("员工申请删除账户 13800000004", uid=4, chat="dash:1:4:account", agent="account"),
               await _submit("对外发布短视频到抖音", uid=4, chat="dash:1:4:pub", agent="content_pub"),
               await _submit("【报价单审批】给客户 华康出报价单：A（低于出厂价）", uid=4, chat="dash:1:4:m",
                             measure={"item": "margin_redline"})]
    for t in tickets:
        assert db.tickets[t]["route_mode"] == "legacy"
        row = await ag.get_request(t, eid=1)
        for uid, role in ((8, "manager"), (6, "sales"), (7, "ops"), (2, "manager"), (3, "sales")):
            can = org_route.can_decide(row, [], uid, role, requester_uids={4})
            assert not (can["approve"] or can["forward"] or can["reject"]) and "as_delegate" not in can, (t, uid)
        for u in (SUN, ZHOU, CHEN):
            e = await _err(_decide(u, t, "approve"))
            assert e.status_code in (403, 404, 409)
        e = await _err(_decide(BOSS, t, "approve_exception", exception={"kind": "quota", "key": "deal_amount",
                                                                         "value": 1}))
        assert e.status_code in (400, 403)
    assert all(db.tickets[t]["status"] == "PENDING" for t in tickets)



async def test_合并补_老板层没数字的单_老板的代批人勾了也不能终审_低于出厂价这类改价单不带数(world):
    """合并时补：改到低于出厂价 / 改出厂价本身的改价单建单时不带数（price_admin 算不出幅度 → measure 为空），从单子上认不出是
    不是价格红线 → 老板那一层没数字的单一律留给老板本人；有数字、在代批额度内的照样能代批。"""
    db, _, _ = world
    await _build(db)
    await _deleg(1, 8, caps={"discount_pct": 100, "deal_amount": 10**9}, allow_unmeasured=True)   # 老板交给孙磊·勾了没数字的单
    t = await _submit("把 A 的批发价改成 8 元（低于出厂价）", uid=2, chat="dash:1:2:fac")         # 陈立的上级就是老板 → 只老板批
    assert db.tickets[t]["route_mode"] == "legacy"
    row = await ag.get_request(t, eid=1)
    can = org_route.can_decide(row, [], 8, "manager", requester_uids={2})
    assert not (can["approve"] or can["forward"]) and "as_delegate" not in can
    e = await _err(_decide(SUN, t, "approve"))
    assert e.status_code in (403, 404, 409)
    assert db.tickets[t]["status"] == "PENDING"
    t2 = await _submit("给华康让价 15%", uid=2, chat="dash:1:2:ok", measure={"item": "discount_pct", "value": 15})
    row2 = await ag.get_request(t2, eid=1)
    assert org_route.can_decide(row2, [], 8, "manager", requester_uids={2})["approve"]
    # 判定函数本身：老板层没数字 → 碰不了；其它层 → 只能同意并上送
    r = {"allow_unmeasured": True, "caps": {}, "delegator_uid": 2}
    assert dg.power(r, None, 1, boss_layer=True) is None
    assert dg.power(r, None, 1, boss_layer=False) == "forward"

# ── 一键收回三种 ─────────────────────────────────────────────────────────────────────────
async def test_一键收回_给出去的一切_身上的一切_管理员(world):
    db, _, _ = world
    b = await _build(db)
    await org.save_settings(1, 1, {"superiors_can_grant": True})
    await _q("user:2", "discount_pct", 10)
    await _grant_q(CHEN, 3, "discount_pct", 8)
    await _grant_c(CHEN, 3, "biz_data", True)
    await _q("user:3", "price_change_pct", 4)                                         # 老板设给李伟的：保留
    await _deleg(2, 6, caps={"discount_pct": 5})
    t = await _exc_ticket(db, value=9)                                               # 李伟 → 陈立（10% 覆盖 9%）
    await _decide(CHEN, t, "approve_exception", exception={"kind": "quota", "key": "discount_pct", "value": 9})
    out = await ga.org_revoke(ga.RevokeBody(kind="granted_by", user_id=2), user=dict(BOSS))
    assert out["revoked"] == {"capabilities": 1, "quotas": 1, "exceptions": 1, "delegations": 1, "admin": 0}
    assert db.quota[(1, "user:3", "price_change_pct")]["granted_by_uid"] is None
    # 身上的一切：别人给李伟的下发 + 给他开的破例 + 他当代批人
    await _admin(db, b)
    await _grant_q(ZHOU, 3, "deal_amount", 5000)
    await _deleg(8, 3, caps={"deal_amount": 1})
    t2 = await _exc_ticket(db, value=3, chat="dash:1:3:c9")
    await _decide(BOSS, t2, "approve_exception", exception={"kind": "quota", "key": "discount_pct", "value": 4})
    out2 = await ga.org_revoke(ga.RevokeBody(kind="granted_to", user_id=3), user=dict(BOSS))
    assert out2["revoked"]["quotas"] == 1 and out2["revoked"]["exceptions"] == 1 and out2["revoked"]["delegations"] == 1
    assert db.quota[(1, "user:3", "price_change_pct")]["granted_by_uid"] is None   # 老板设定 + 角色口径保留
    # 收回管理员：授权没了，他做过的设置保留（可另行一键清掉）
    await _grant_q(ZHOU, 4, "deal_amount", 6000)
    out3 = await ga.org_revoke(ga.RevokeBody(kind="admin", user_id=7), user=dict(BOSS))
    assert out3["revoked"]["admin"] == 1 and og.admin_row(1, 7) is None
    assert (1, "user:4", "deal_amount") in db.quota
    assert qp.effective(4, "deal_amount", eid=1) == 0                               # 授予人不再是管理员：动态收紧到 0
    ev = _events(db)
    assert {"org_revoke_granted_by", "org_revoke_granted_to", "org_revoke_admin"} <= set(ev)
    e = await _err(ga.org_revoke(ga.RevokeBody(kind="nope", user_id=3), user=dict(BOSS)))
    assert e.status_code == 400


# ── 四处修正 ─────────────────────────────────────────────────────────────────────────────
async def test_修正1_补续办回执按实际审批人写(world, monkeypatch):
    db, _, _ = world
    await _build(db)
    await _q("user:2", "discount_pct", 10)
    t = await _submit("给华康让价 6%", uid=4, chat="dash:1:4:s", measure={"item": "discount_pct", "value": 6})
    await _decide(LI, t, "forward")
    await _decide(CHEN, t, "approve")
    t2 = await _submit("给华康返点 3 个点", uid=4, chat="dash:1:4:s2")
    await _decide(BOSS, t2, "approve")
    got: list[dict[str, Any]] = []

    async def _nr(row: dict[str, Any], **kw: Any) -> bool:
        got.append(dict(row))
        return True
    monkeypatch.setattr(ag, "notify_requester", _nr)
    monkeypatch.setenv("FF_APPROVAL_AUTORESUME", "1")
    assert await ag.sweep_unresumed(min_age_s=0, max_age_s=7200) == 2
    by_t = {int(r["ticket_id"]): r for r in got}
    assert by_t[t].get("decided_by_approver") is True                                  # 陈立终审 → 「陈立已批准」
    assert not by_t[t2].get("decided_by_approver")                                    # 老板批的照旧
    assert ag.receipt_text(by_t[t], approved=True, by="陈立", res=None, limit=600).startswith("✅ 审批单")
    assert "陈立已批准" in ag.receipt_text(by_t[t], approved=True, by="陈立", res=None, limit=600)


async def test_修正2_毛利单老板本人批过_续办时不再因额度另起审批单(world):
    db, _, _ = world
    await _build(db)
    await _q("role:sales", "deal_amount", 1000)
    chat = "dash:1:3:mg"
    who = "C001（华康）"
    mtask = f"【报价单审批】给客户 {who}出报价单：A（低于出厂价）"
    t = await _submit(mtask, uid=3, chat=chat, measure={"item": "margin_redline"})
    assert db.tickets[t]["route_mode"] == "legacy"
    await _decide(BOSS, t, "approve")
    with _As(3, chat):
        assert await ag.consume_approved(chat, mtask)                                    # 毛利闸续办时核销放行
        before = len(db.tickets)
        r = await qg.doc_gate("deal_amount", 50000, doc_label="报价单", customer_id="C001", customer_name="华康",
                              names=["A"], margin_hit=True)
        assert r is None and len(db.tickets) == before and "quota_covered_by_boss" in _events(db)
        # 反证：不是毛利单的续办（margin_hit=False）→ 照常起额度单
        r2 = await qg.doc_gate("deal_amount", 50000, doc_label="报价单", customer_id="C001", customer_name="华康",
                               names=["A"], margin_hit=False)
        assert r2 is not None and r2["status"] == "needs_approval" and len(db.tickets) == before + 1
        # 反证：别的客户的单子不认那张毛利单
        r3 = await qg.doc_gate("deal_amount", 50000, doc_label="报价单", customer_id="C002", customer_name="别家",
                               names=["A"], margin_hit=True)
        assert r3 is not None and r3["status"] == "needs_approval"
    src = (PKG / "shared/quota_gate.py").read_text(encoding="utf-8")
    assert "_grace_ticket(chat_id)" in src and '"margin_redline"' in src
    for rel in qi_never_files():
        assert "temp_exceptions" not in (PKG / rel).read_text(encoding="utf-8")


def qi_never_files() -> tuple[str, ...]:
    from poc_pharma.shared import quota_items
    return quota_items.NEVER_FILES


async def test_修正3_删除账户连带_个人额度_代批_破例_管理员授权(world):
    db, _, _ = world
    b = await _build(db)
    await _q("user:4", "deal_amount", 3000)
    await _admin(db, b, dept_ids=[b["d2"]])
    await _grant_q(ZHOU, 3, "deal_amount", 2000)                                       # 周敏下发给李伟的
    await _deleg(3, 4, caps={"deal_amount": 1})
    t = await _exc_ticket(db, value=3, chat="dash:1:4:del", uid=4)
    await _decide(BOSS, t, "approve_exception", exception={"kind": "quota", "key": "discount_pct", "value": 4})
    await og.forget_user(4)                                                            # 删王芳
    assert (1, "user:4", "deal_amount") not in db.quota
    assert all(d_["revoked_at"] is not None for d_ in db.delegs.values() if 4 in (d_["delegator_uid"], d_["delegate_uid"]))
    assert all(e["revoked_at"] is not None for e in db.excs.values() if e["grantee_uid"] == 4)
    await og.forget_user(7)                                                            # 删周敏：管理员授权收回、他下发的删掉
    assert og.admin_row(1, 7) is None and (1, "user:3", "deal_amount") not in db.quota
    assert "org_phase4_forget_user" in _events(db)
    src = (PKG / "shared/account_lifecycle.py").read_text(encoding="utf-8")
    # 多传一个去标识之前记下的姓名（收回通知里写「某某的账户已删除」）
    assert 'await org_grants.forget_user(uid, name=str(ident.get("name") or ""))' in src \
        and src.index("org.forget_user(uid)") < src.index("org_grants.forget_user(uid")


async def test_修正4_措辞_价格页与文件转存按实际审批人写(world):
    from poc_pharma.shared import price_page_approval as ppa
    sent: list[str] = []

    async def _n(text: str, eid: Any) -> None:
        sent.append(text)

    async def _mark(*a: Any, **k: Any) -> bool:
        return True

    async def _apply(*a: Any, **k: Any) -> dict[str, Any]:
        return {"summary": "改了 1 个正常价"}
    import pytest as _pt
    mp = _pt.MonkeyPatch()
    try:
        mp.setattr(ppa, "_notify", _n)
        mp.setattr(ppa, "_mark", _mark)
        mp.setattr(ppa, "apply", _apply)
        row = {"ticket_id": 7, "enterprise_id": 1, "requester": "李伟", "task_text": "价格页导入", "comment": "注意",
               "payload": {"kind": "import_commit"}, "decided_by_approver": True}
        await ppa._run(row, approved=True, by="陈立")
        await ppa._run({**row, "decided_by_approver": False}, approved=True, by="老王")
        await ppa._run(row, approved=False, by="陈立")
    finally:
        mp.undo()
    assert sent[0].startswith("✅ 价格审批单 #7 陈立已批准") and "审批人备注" in sent[0]
    assert sent[1].startswith("✅ 价格审批单 #7 老板已批准（签名：老王）") and "老板备注" in sent[1]
    assert sent[2].startswith("⛔ 价格审批单 #7 陈立已驳回")
    src = inspect.getsource(ag._channel_files_note)
    assert 'row.get("decided_by_approver")' in src
    assert 'expect_assignee is not None or delegation_id is not None' in inspect.getsource(ag.decide)


# ── 留痕 + 哈希链 / 多租户 / 不调通讯录 / 三语 ──────────────────────────────────────────────────
async def test_全部动作都有留痕且哈希链校验通过(world):
    from poc_pharma.shared.observability import chain_link, check_links
    db, _, _ = world
    b = await _build(db)
    await org.save_settings(1, 1, {"superiors_can_grant": True})
    await _q("user:2", "discount_pct", 10)
    await _grant_q(CHEN, 3, "discount_pct", 8)
    await _admin(db, b)
    did = await _deleg(2, 6, caps={"discount_pct": 10})
    await dg.extend(dict(BOSS), did, (og.now() + timedelta(days=3)).isoformat())
    t = await _exc_ticket(db, value=9)
    out = await _decide(CHEN, t, "approve_exception", exception={"kind": "quota", "key": "discount_pct", "value": 9})
    with _As(3, CHAT):
        await qg.tool_check("discount_pct", 9)
    t2 = await _submit("给华康让价 12%", uid=4, chat="dash:1:4:hc", measure={"item": "discount_pct", "value": 12})
    await _decide(LI, t2, "forward")
    await te.revoke(1, dict(BOSS), out["exception"]["id"])
    await dg.revoke(dict(BOSS), did)
    await ga.org_revoke(ga.RevokeBody(kind="admin", user_id=7), user=dict(BOSS))
    ev = set(_events(db))
    for want in ("grant_quota_set", "org_admin_set", "delegation_created", "delegation_extended", "exception_opened",
                 "exception_used", "exception_revoked", "delegation_revoked", "org_admin_revoked", "org_revoke_admin",
                 "approval_step_forwarded"):
        assert want in ev, want
    rows, prev = [], ""
    import json as _json
    for i, a in enumerate(db.audit, start=1):
        fj = _json.dumps(a["fields"], ensure_ascii=False, sort_keys=True, default=str)
        link = chain_link(prev, i, a["ts"], "", a["event"], fj)
        rows.append({"audit_id": i, "ts": a["ts"], "trace_id": "", "event": a["event"], "fjson": fj, "chain_hash": link})
        prev = link
    res = check_links(rows, prev)
    assert res["ok"] and res["checked"] == len(db.audit) and res["broken"] == []
    blob = " ".join(_json.dumps(a["fields"], ensure_ascii=False, default=str) for a in db.audit
                    if a["event"].startswith(("grant_", "delegation_", "exception_", "org_admin", "org_revoke")))
    for u in db.users.values():
        assert u["account"] not in blob                                                  # 留痕不记手机 / 邮箱


async def test_多租户_别家企业的代批_破例_管理员一概不作用(world):
    db, _, _ = world
    await _build(db)
    did = await dg.create({"user_id": 9, "role": "boss", "enterprise_id": 2}, delegator_uid=10, delegate_uid=11,
                          caps={"discount_pct": 50}, allow_unmeasured=True)
    assert did["ok"] and dg.acting(1, 10, 11) is None and dg.acting(2, 10, 11) is not None
    e = await _err(ga.delegations_create(ga.DelegationBody(delegator_uid=10, delegate_uid=11), user=dict(BOSS)))
    assert e.status_code == 404                                                       # 别家的人
    e = await _err(ga.admins_set(ga.AdminBody(user_id=10, scope=ga.AdminScopeBody()), user=dict(BOSS)))
    assert e.status_code == 404
    lst = await dg.list_for(dict(BOSS))
    assert all(x["delegator_uid"] != 10 for x in lst)
    e = await _err(ga.org_revoke(ga.RevokeBody(kind="granted_by", user_id=10), user=dict(BOSS)))
    assert e.status_code == 404


def test_不调通讯录_新模块没有任何通讯录路径与HTTP客户端():
    files = [PKG / "shared" / f for f in ("org_grants.py", "delegation.py", "temp_exceptions.py", "org_policy.py")]
    files.append(PKG / "grant_api.py")
    for f in files:
        s = f.read_text(encoding="utf-8")
        for bad in ("contact/v3", "user/get", "department/list", "topapi/v2/user", "httpx", "aiohttp", "requests.",
                    "urllib.request"):
            assert bad not in s, (f.name, bad)


def test_三语_阶段4给人看的话都进了英马词典_前端常量与后端一致():
    from poc_pharma.shared import capability_policy as cpx
    from poc_pharma.shared import quota_items as qi
    from poc_pharma.tests.unit.test_i18n_coverage_1013 import _keys
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    for msgs in (og.MSG, dg.MSG, te.MSG):
        for k, v in msgs.items():
            assert v in en and v in ms, (k, v)               # 带 {x} 的按句型整句登记（数字原样代入）
    assert "临时破例已开" in en and "临时破例已开" in ms           # Argus 动态的标题
    const = (SRC / "orgPhase4.ts").read_text(encoding="utf-8")
    caps = dict(re.findall(r'\["(\w+)", "([^"]+)"\]', const.split("EXC_CAPS")[1]))
    assert caps == {g: n for g, (n, _d, _t) in cpx.GROUPS.items()}
    quotas = {k: n for k, n in re.findall(r'\["(\w+)", "([^"]+)", "[^"]+"\]', const.split("EXC_CAPS")[0])}
    assert quotas == {k: qi.ITEMS[k]["name"] for k in qi.WIRED}


def test_前端_独立组件只被2点0外壳引用_两壳拷贝不碰_写操作再验身():
    app = (SRC / "LiquidApp.tsx").read_text(encoding="utf-8")
    for comp in ("DelegationPanel", "AdminPanel"):
        assert f"import {comp} from \"./{comp}\"" in app
        for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
            assert comp not in (SRC / f).read_text(encoding="utf-8")
    assert "{delegSec}{adminSec}" in app and 'case "组织管理":' in app and 'mode="grant"' in app
    api = (SRC / "api.ts").read_text(encoding="utf-8")
    for path in ("/api/dashboard/grants/capability", "/api/dashboard/grants/quota", "/api/dashboard/org/admins",
                 "/api/dashboard/org/revoke", "/api/dashboard/delegations", "/extend", "/revoke"):
        assert path in api
    assert 'withReauth(() => req("/api/dashboard/org/revoke"' in api
    boxes = (SRC / "ApprovalBoxes.tsx").read_text(encoding="utf-8")
    assert '"approve_exception"' in boxes and "批准并在本对话破例" in boxes and "<DelegationPanel" in boxes
    orgp = (SRC / "OrgPanel.tsx").read_text(encoding="utf-8")
    assert '"superiors_can_grant"' in orgp and '"superiors_can_delegate"' in orgp and "关（出厂）" in orgp
    for f in ("CapabilityPanel.tsx", "QuotaPanel.tsx"):
        s2 = (SRC / f).read_text(encoding="utf-8")
        assert 'mode === "grant"' in s2 and "老板设定" in s2 and "来自 {x}" in s2


async def test_管理员导入_改到范围外的人或部门整批拒_范围内放行(world):
    db, _, _ = world
    b = await _build(db)
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        snap = await org.load_snap(conn, 1)
    scope = og.norm_scope({"dept_ids": [b["d2"]], "can_import": True})
    check = og.import_scope_check(scope, 7)
    fin = {"depts": {k: dict(v) for k, v in snap["depts"].items()},
           "people": {k: dict(v) for k, v in snap["people"].items()}}
    check(snap, fin)                                                                  # 什么都没改：放行
    fin["people"][b["pid"][4]]["title"] = "资深销售"                                   # 范围内改职务：放行
    check(snap, fin)
    fin["people"][-1] = {**org.new_person(1, display_name="新人"), "person_id": -1, "dept_id": b["d2"]}
    check(snap, fin)                                                                  # 范围里加新人：放行
    for mutate in (lambda f: f["people"][b["pid"][8]].update(title="x"),               # 动了运营部的人
                   lambda f: f["people"][b["pid"][4]].update(dept_id=b["d1"]),         # 把人挪出范围
                   lambda f: f["people"][b["pid"][1]].update(title="x"),               # 动老板
                   lambda f: f["depts"][b["d3"]].update(name="改名")):                 # 动范围外部门
        bad = {"depts": {k: dict(v) for k, v in fin["depts"].items()},
               "people": {k: dict(v) for k, v in fin["people"].items()}}
        mutate(bad)
        with pytest.raises(og.GrantError) as e:
            check(snap, bad)
        assert e.value.message == og.MSG["org_scope_import"]
    src = (PKG / "shared/org_import.py").read_text(encoding="utf-8")
    assert "scope_check(snap, fin)" in src and src.index("scope_check(snap, fin)") < src.index("await write_final(")


async def test_破例_只有能终审的那一级能开_中间级同意并上送开不了_代批人的待我审批(world):
    db, _, _ = world
    await _build(db)
    await _q("user:2", "discount_pct", 10)
    t = await _submit("给华康让价 9%", uid=4, chat="dash:1:4:mid", measure={"item": "discount_pct", "value": 9})
    e = await _err(_decide(LI, t, "approve_exception", exception={"kind": "quota", "key": "discount_pct", "value": 9}))
    assert e.status_code == 403 and e.detail == te.MSG["cannot_approve"]             # 李伟只能同意并上送
    assert db.tickets[t]["status"] == "PENDING" and db.excs == {}
    await _decide(LI, t, "forward")
    await _deleg(2, 6, caps={"discount_pct": 10})
    lst = await d.approvals_list(box="mine", user={"user_id": 6, "role": "sales", "enterprise_id": 1, "name": "刘洋"})
    item = next(x for x in lst["items"] if x["ticket"] == t)
    assert item["can"]["approve"] and item["can"]["as_delegate"]["delegator_uid"] == 2
    det = await d.approval_detail(t, user={"user_id": 6, "role": "sales", "enterprise_id": 1, "name": "刘洋"})
    assert det["can"]["approve"] and det["route_mode"] == "chain"


async def test_调岗认定只看调用方给的前后快照_不拿进程缓存比(world):
    db, _, _ = world
    b = await _build(db)
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        before = await org.load_snap(conn, 1)
    did = await _deleg(2, 4, caps={"discount_pct": 5})
    # 别的进程改了组织、本进程缓存还是旧的：调用方没说谁调岗 → 刚建的代批不会被误收回
    org._CACHE[1] = {**org._CACHE[1], "people": {k: {**v, "manager_person_id": None} for k, v in org._CACHE[1]["people"].items()}}
    await ac.after_org_change(1)
    assert db.delegs[did]["revoked_at"] is None
    # 导入 / 撤销导入：org_api 在改之前、改之后各读一次库，比出来的调岗才算
    await org.save_person(1, 1, {"manager_person_id": b["pid"][2]}, person_id=b["pid"][4])
    async with db_client.get_connection() as conn:
        after = await org.load_snap(conn, 1)
    assert ac.moved_between(before, after) == [4]
    await ac.after_org_change(1, ac.moved_between(before, after))
    assert db.delegs[did]["revoke_reason"] == "moved"
    src = (PKG / "org_api.py").read_text(encoding="utf-8")
    assert src.count("approval_chain.moved_between(before, await _snap(_eid(user)))") == 2
    assert "_moved(old, new)" not in inspect.getsource(ac.after_org_change)
