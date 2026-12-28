"""C6-3 一句话改规矩：老板对 Nova / Esther 说一句 → 结构化改动 → 确认卡（改前 / 改后）+ 再验身 → 生效。

锁：
- 讨论里的四句原话各自变成对的确认卡并真生效：「5 万以上的单子要我批」「张三让价上限改成 8%」「以后验收都以客户签字为准」
  「额度内的单子自动通过」；另有审批路线 / 每一级超时 / 大额线；
- 复用 lucia_action 确认卡：要再验身（spec.stepup）、只认发起人、只执行一次；没确认前一样都没改；
- 只老板；个人额度另认管理员 / 打开了下发的上级（按其范围·超范围当场拒）；员工一律拒；
- 企业规矩调 C1 的 bizview.add_company_rule（签名照共同规矩）；没有这个模块 = 「暂不可用」、不出卡；
- 大额线只能调低（8 万 > env 拒）；已经是这样 = 无需改动；读过外部内容的会话卡片顶上有醒目提示；应急总闸关 = 不办；
- 工具参数没有身份字段、动作清单与 SPECS 一致；改动留 org_rule_by_chat 痕（进变更记录）。
"""
from __future__ import annotations

import json
import sys
import types
from typing import Any

import pytest
from fastapi import HTTPException

from poc_pharma import sys_actions_api as sa
from poc_pharma.shared import approval_rules as arl
from poc_pharma.shared import governance as gov
from poc_pharma.shared import org, rbac
from poc_pharma.shared import quota_policy as qp
from poc_pharma.shared import rule_by_chat as rbc
from poc_pharma.tests.unit import _quota_fakedb as qfk

BOSS = {"user_id": 1, "account": "13900000001", "role": "boss", "enterprise_id": 1, "name": "老王"}
CHEN = {"user_id": 2, "account": "chen@corp.com", "role": "manager", "enterprise_id": 1, "name": "陈立"}
WANG = {"user_id": 4, "account": "13800000004", "role": "sales", "enterprise_id": 1, "name": "王芳"}
ROLE_OF = {"web:1": "boss", "web:2": "manager", "web:3": "sales", "web:4": "sales", "web:8": "manager"}


class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}

    async def set(self, k, v, ex=None, nx=False):
        if nx and k in self.kv:
            return None
        self.kv[k] = v
        return True

    async def get(self, k):
        return self.kv.get(k)

    async def delete(self, k):
        self.kv.pop(k, None)

    async def rpush(self, k, v):
        self.kv.setdefault(k, []).append(v)

    async def lrange(self, k, a, b):
        return list(self.kv.get(k, []))

    async def expire(self, k, t):
        return True


@pytest.fixture
def world(monkeypatch):
    db, sink, _r = qfk.install(monkeypatch)
    db.add_user(1, 1, "13900000001", "老王", role="boss")
    db.add_user(2, 1, "chen@corp.com", "陈立", role="manager")
    db.add_user(3, 1, "13800000003", "张三")
    db.add_user(4, 1, "13800000004", "王芳")
    db.add_user(8, 1, "13800000008", "孙磊", role="manager")
    monkeypatch.setattr(rbac, "role_of", lambda k: ROLE_OF.get(k, "default"))
    monkeypatch.setattr(rbac, "name_of", lambda k: "")
    monkeypatch.setenv("APPROVAL_GATE", "1")
    gov.use_memory()

    async def _no_redis():
        raise ConnectionError("no redis")
    monkeypatch.setattr(gov, "_redis", _no_redis)
    r = _FakeRedis()

    async def _r2():
        return r

    async def _yes(_c):
        return True

    async def _no(_c):
        return False
    monkeypatch.setattr(sa, "_redis", _r2)
    monkeypatch.setattr(sa, "_client_has_cards", _yes)
    from poc_pharma.shared import stepup, taint
    monkeypatch.setattr(taint, "is_tainted", _no)

    async def _ok(user):
        return None
    monkeypatch.setattr(stepup, "require_recent", _ok)

    async def _members(eid):
        return [{"user_id": u["user_id"], "name": u["name"], "account": u["account"], "role": u["role"],
                 "status": u.get("status") or "active"} for u in db.users.values() if u["enterprise_id"] == eid]
    from poc_pharma.shared import webauth
    monkeypatch.setattr(webauth, "list_enterprise_members", _members)
    monkeypatch.setenv("APPROVAL_AMOUNT_CNY", "50000")
    yield db, sink, r
    gov.use_pg()
    for v in gov._S.values():
        v.clear()
    for c in (qp._CACHE, qp._USERS, qp._IDS, org._CACHE):
        c.clear()
    qp._VER.update(ver=None, checked=0.0, loaded=0.0)
    org._VER.update(ver=None, checked=0.0, loaded=0.0)
    # 原来这里 sys.modules.pop("poc_pharma.shared.bizview")——真模块被摘掉后下一次 import 会造一个新对象，后面的测试拿到的不
    # 是同一个业务视图（状态全丢·数据中枢读到空的）。假模块现在都经 monkeypatch.setitem 装、自动还原，不用再摘。


async def _build() -> None:
    pid = {}
    for uid in (1, 2, 3, 4, 8):
        pid[uid] = (await org.save_person(1, 1, {}, user_id=uid))["person_id"]
    for who, mgr in ((2, 1), (3, 2), (4, 2), (8, 1)):
        await org.save_person(1, 1, {"manager_person_id": pid[mgr]}, person_id=pid[who])


def _card(r: _FakeRedis) -> dict[str, Any]:
    cards = [json.loads(v) for k, v in r.kv.items() if k.startswith("sysact:card:")]
    assert len(cards) == 1, cards
    return cards[0]


async def _say(user, chat="dash:1:1:c", **p):
    return await sa._propose(user, "change_rule", p, chat)


async def _confirm(r, user=BOSS):
    c = _card(r)
    out = await sa.confirm_card(c["id"], user=user)
    return c, out


# ── 讨论里的四句原话 ─────────────────────────────────────────────────────────────────────
async def test_五万以上的单子要我批_大额线不变_新增直接交老板的规则_确认才生效(world):
    _db, _s, r = world
    await _build()
    res = await _say(BOSS, rule_kind="approval_threshold", amount=50000)
    assert "已弹确认卡" in res
    c = _card(r)
    assert c["title"] == "¥50,000 以上的单子要老板批" and any("直接交老板批" in x for x in c["lines"])
    assert c["params"]["line"] is None and gov.rules(1) == []                 # 没确认：一样都没改
    _c, out = await _confirm(r)
    assert out["ok"]
    rules = gov.rules(1)
    assert len(rules) == 1 and rules[0]["action"] == "assign" and rules[0]["approver_uids"] == [1]
    assert rules[0]["cond"] == {"amount_min": 50000.0}
    again = await _say(BOSS, chat="dash:1:1:c2", rule_kind="approval_threshold", amount=50000)
    assert "无需改动" in again


async def test_三万以上要我批_大额线调低到三万(world):
    _db, _s, r = world
    await _build()
    await _say(BOSS, rule_kind="approval_threshold", amount=30000)
    c = _card(r)
    assert any("¥50,000 → ¥30,000" in x for x in c["lines"])
    await _confirm(r)
    from poc_pharma.shared import risk_line
    assert risk_line.view(1)["line"] == 30000.0 and gov.rules(1)[0]["cond"] == {"amount_min": 30000.0}


async def test_十万以上要我批_大额线不能调高_只加规则并说明(world):
    _db, _s, r = world
    await _build()
    await _say(BOSS, rule_kind="approval_threshold", amount=100000)
    c = _card(r)
    assert c["params"]["line"] is None and any("只能调低" in x for x in c["lines"])


async def test_张三让价上限改成8_确认卡写改前改后_要再验身(world, monkeypatch):
    _db, _s, r = world
    await _build()
    await qp.set_limit(1, "role:sales", "discount_pct", 10, by_uid=1)
    await _say(BOSS, rule_kind="quota", employee="张三", quota_item="discount_pct", limit=8)
    c = _card(r)
    assert c["title"] == "张三的「让价幅度」：8%"
    assert "现在：跟随角色：10%" in c["lines"] and "改成：8%" in c["lines"]
    assert sa._spec_of("change_rule").stepup is True
    from poc_pharma.shared import stepup

    async def _need(user):
        raise HTTPException(status_code=428, detail="再验身")
    monkeypatch.setattr(stepup, "require_recent", _need)
    with pytest.raises(HTTPException) as e:
        await sa.confirm_card(c["id"], user=BOSS)
    assert e.value.status_code == 428 and qp.effective(3, "discount_pct", eid=1) == 10   # 没验身：不生效

    async def _ok(user):
        return None
    monkeypatch.setattr(stepup, "require_recent", _ok)
    await sa.confirm_card(c["id"], user=BOSS)
    await qp.refresh()
    assert qp.effective(3, "discount_pct", eid=1) == 8
    with pytest.raises(HTTPException):
        await sa.confirm_card(c["id"], user=BOSS)                              # 只执行一次


async def test_以后验收都以客户签字为准_调bizview_没有就暂不可用(world, monkeypatch):
    _db, _s, r = world
    import poc_pharma.shared as _pkg
    # 合并 C1 后真 bizview 已在：模拟「没装」用 sys.modules=None（import_module 直接报找不到）；假模块一律 monkeypatch 装、测试结束自动还原
    # （原来直写 sys.modules 收尾只删包属性，假 bizview 留给后面所有测试）
    monkeypatch.setitem(sys.modules, "poc_pharma.shared.bizview", None)
    res = await _say(BOSS, rule_kind="company_rule", rule_text="以后验收都以客户签字为准", rule_field="验收状态",
                     rule_source="客户签字的验收单")
    assert res["error"] == rbc.MSG["no_bizview"] and not [k for k in r.kv if k.startswith("sysact:card:")]
    got: list[Any] = []
    fake = types.ModuleType("poc_pharma.shared.bizview")

    async def add_company_rule(eid, rule, *, by_uid):
        got.append((eid, rule, by_uid))
        return 77

    def authority_for(eid, field):
        return ["erp:用友", "doc"]
    fake.add_company_rule = add_company_rule          # type: ignore[attr-defined]
    fake.authority_for = authority_for                # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "poc_pharma.shared.bizview", fake)
    monkeypatch.setattr(_pkg, "bizview", fake, raising=False)
    if True:
        await _say(BOSS, rule_kind="company_rule", rule_text="以后验收都以客户签字为准", rule_field="验收状态",
                   rule_source="客户签字的验收单")
        c = _card(r)
        assert "规矩：以后验收都以客户签字为准" in c["lines"]
        # 卡片上来源显示人话（原来是 erp:用友 > doc 机器写法）+ 写明系统里认成什么
        assert any("进销存 / 财务（用友） > 单据" in x for x in c["lines"]), c["lines"]
        assert any("系统里记作「验收」" in x for x in c["lines"]) and any("系统里认作「单据」" in x for x in c["lines"])
        _c, out = await _confirm(r)
        assert out["result"]["rule_id"] == 77
        assert got == [(1, {"type": "authority", "field": "验收状态", "prefer": "客户签字的验收单",
                            "order": ["客户签字的验收单"], "text": "以后验收都以客户签字为准", "origin": "chat"}, 1)]
        r.kv.clear()
        res = await _say(BOSS, rule_kind="company_rule", rule_text="以后验收都以客户签字为准")   # 没说针对什么 / 以什么为准
        assert res["error"] == rbc.MSG["need_authority"]


async def test_额度内的单子自动通过_路线_超时(world):
    db, _s, r = world
    await _build()
    await _say(BOSS, rule_kind="autopass", on=True)
    assert "现在：关" in _card(r)["lines"]
    await _confirm(r)
    assert (await org.get_settings(1))["self_quota_autopass"] is True
    assert "无需改动" in await _say(BOSS, chat="dash:1:1:x", rule_kind="autopass", on=True)
    r.kv.clear()
    await _say(BOSS, rule_kind="route_mode", route_mode="direct")
    await _confirm(r)
    assert (await org.get_settings(1))["route_mode"] == "direct"
    r.kv.clear()
    assert "error" in await _say(BOSS, rule_kind="step_timeout", timeout_hours=9999)
    await _say(BOSS, rule_kind="step_timeout", timeout_hours=24)
    await _confirm(r)
    assert (await org.get_settings(1))["step_timeout_h"] == 24


async def test_大额线只能调低(world):
    _db, _s, r = world
    res = await _say(BOSS, rule_kind="risk_line", amount=80000)
    assert "只能调低" in res["error"]
    await _say(BOSS, rule_kind="risk_line", amount=30000)
    await _confirm(r)
    from poc_pharma.shared import risk_line
    assert risk_line.view(1)["line"] == 30000.0


# ── 权限 ─────────────────────────────────────────────────────────────────────────────────
async def test_只老板_员工一律拒_管理员只能按范围改个人额度(world, monkeypatch):
    _db, _s, r = world
    await _build()
    for p in ({"rule_kind": "autopass", "on": True}, {"rule_kind": "risk_line", "amount": 30000},
              {"rule_kind": "approval_threshold", "amount": 30000}, {"rule_kind": "route_mode", "route_mode": "direct"}):
        assert (await _say(WANG, chat="dash:1:4:c", **p))["error"] == rbc.MSG["boss_only"]
    res = await _say(WANG, chat="dash:1:4:c", rule_kind="quota", employee="张三", quota_item="discount_pct", limit=8)
    assert "error" in res
    res = await _say(CHEN, chat="dash:1:2:c", rule_kind="quota", role="sales", quota_item="discount_pct", limit=8)
    assert "只有老板" in res["error"]
    from poc_pharma.shared import org_grants
    monkeypatch.setattr(org_grants, "can_enter", lambda user: user.get("user_id") == 2)
    seen: list[Any] = []

    async def _chk(user, uid, item, v):
        if uid != 3:
            raise org_grants.GrantError("no_user", 404)
        return 2
    monkeypatch.setattr(org_grants, "check_quota_grant", _chk)

    async def _set(user, uid, item, limit):
        seen.append((user["user_id"], uid, item, limit))
        return {"ok": True}
    monkeypatch.setattr(org_grants, "set_quota", _set)
    assert "error" in await _say(CHEN, chat="dash:1:2:c", rule_kind="quota", employee="孙磊", quota_item="discount_pct",
                                 limit=8)
    await _say(CHEN, chat="dash:1:2:c", rule_kind="quota", employee="张三", quota_item="discount_pct", limit=8)
    await _confirm(r, user=CHEN)
    assert seen == [(2, 3, "discount_pct", 8.0)]                                # 走「下发」同一个接口


async def test_确认时角色变了也不执行(world):
    _db, _s, r = world
    await _build()
    await _say(BOSS, rule_kind="autopass", on=True)
    c = _card(r)
    with pytest.raises(HTTPException) as e:
        await sa.confirm_card(c["id"], user=BOSS | {"role": "manager"})
    assert e.value.status_code == 403
    assert (await org.get_settings(1))["self_quota_autopass"] is False


# ── 其它 ─────────────────────────────────────────────────────────────────────────────────
async def test_读过外部内容_卡片顶上醒目提示(world, monkeypatch):
    _db, _s, r = world
    from poc_pharma.shared import taint

    async def _t(_c):
        return True
    monkeypatch.setattr(taint, "is_tainted", _t)
    await _say(BOSS, rule_kind="risk_line", amount=30000)
    assert "读过外部资料" in _card(r)["lines"][0]


async def test_应急总闸关_不办_不认识的种类给清单(world, monkeypatch):
    monkeypatch.setenv("FF_RULE_BY_CHAT", "0")
    assert (await _say(BOSS, rule_kind="autopass", on=True))["error"] == rbc.MSG["off"]
    monkeypatch.delenv("FF_RULE_BY_CHAT")
    assert (await _say(BOSS, rule_kind="price"))["error"] == rbc.MSG["bad_kind"]


async def test_留痕进变更记录(world, monkeypatch):
    db, _s, r = world
    await _say(BOSS, rule_kind="risk_line", amount=30000)
    await _confirm(r)
    events = [a["event"] for a in db.audit]
    assert "org_rule_by_chat" in events and "org_risk_line_set" in events


def test_工具_动作清单与SPECS一致_参数没有身份字段_描述有四句例子():
    from poc_pharma.shared import sys_action_tool as t
    props = t.LUCIA_ACTION_SCHEMA["input_schema"]["properties"]
    assert set(props["action"]["enum"]) == set(sa.SPECS) and "change_rule" in sa.SPECS
    assert not {"user_id", "uid", "enterprise_id", "eid", "account"} & set(props)
    d = t.LUCIA_ACTION_SCHEMA["description"]
    for w in ("5 万以上的单子要我批", "张三让价上限改成 8%", "以后验收都以客户签字为准", "额度内的单子自动通过"):
        assert w in d
    assert set(props["rule_kind"]["enum"]) == set(rbc.KINDS)
    assert "\\\"" not in json.dumps(t.LUCIA_ACTION_SCHEMA, ensure_ascii=False).replace('\\"', "")
    assert arl.ACTIONS["assign"] == "指定审批人"


async def test_立不起来的规矩_出卡前就说清_确认时被拒回400不是500(world, monkeypatch):
    """出卡前按业务视图口径试一遍；万一确认时才被拒（老卡 / 并发改了规矩）→ 400 人话。"""
    _db, _s, r = world
    from fastapi import HTTPException

    import poc_pharma.shared as _pkg
    from poc_pharma.shared import bizview_policy as bpol
    fake = types.ModuleType("poc_pharma.shared.bizview")

    async def add_company_rule(eid, rule, *, by_uid):
        raise bpol.RuleError("客户聊天（只当信号）不能作为「金额」的依据")

    fake.add_company_rule = add_company_rule          # type: ignore[attr-defined]
    fake.authority_for = lambda eid, field: []        # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "poc_pharma.shared.bizview", fake)
    monkeypatch.setattr(_pkg, "bizview", fake, raising=False)
    res = await _say(BOSS, rule_kind="company_rule", rule_text="以后金额以客户微信里说的为准", rule_field="金额",
                     rule_source="客户在微信里说的")
    assert "立不起来" in res["error"] and "客户聊天" in res["error"]
    assert not [k for k in r.kv if k.startswith("sysact:card:")]
    # 能立的照常出卡；确认时业务视图才拒（模拟）→ 400 人话
    await _say(BOSS, rule_kind="company_rule", rule_text="以后验收都以客户签字为准", rule_field="验收状态",
               rule_source="客户签字的验收单")
    with pytest.raises(HTTPException) as ei:
        await _confirm(r)
    assert ei.value.status_code == 400 and "立不起来" in str(ei.value.detail)
