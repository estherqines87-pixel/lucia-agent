"""动作风险分级/ 事后可撤销/ 风控大额线界面化/ 自动化熔断/AI 工作日志与价值报告。

锁：
- 分级：平台底线（动钱 / 改价 / 合同 / 对外承诺 / 受管制品）永远是高；企业只能调更严；不认识的动作 = 高；
  三档执行器读它——**没有企业覆盖时与改前逐字节一样**（SPECS 每一档对拍 + 直接办路径照旧）；调成中 = 照办 + 可撤销、调成高 = 确认卡；
- 大额线：只能调低（调高 / 0 / 负数 / 非数字拒）；风控读阈值那一处跟着变，判定本身一字没改（源码对拍）；没设 = env 值；
  风控模块不读额度 / 判断模型 / 对话；
- 工作日志：价格红线（受管制名同现时价格被抹）、员工只看与自己有关的、老板 / 经理看全部；撤销只撤一次、过期不能撤、只老板 / 负责人；
- 熔断：上限只能更小；到上限不再自动做；连续失败 / 异常激增 → 暂停 + 告诉老板（Argus·中级）；恢复；紧急锁定期间全停；
- 价值报告只有计数与估算、写明估算；
- 三保险 DDL（迁移 0062 / schema.sql / 代码自愈）。
"""
from __future__ import annotations

import ast
import inspect
import pathlib
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from poc_pharma import sys_actions_api as sa
from poc_pharma.shared import action_risk as ar
from poc_pharma.shared import ai_worklog as wl
from poc_pharma.shared import auto_breaker as ab
from poc_pharma.shared import governance as gov
from poc_pharma.shared import risk_control as rc
from poc_pharma.shared import risk_line as rl

ROOT = pathlib.Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"
BOSS = {"user_id": 7, "account": "boss@x.com", "name": "Alex", "role": "boss", "enterprise_id": 1}
MGR = {"user_id": 8, "account": "mgr@x.com", "name": "陈经理", "role": "manager", "enterprise_id": 1}
STAFF = {"user_id": 9, "account": "li@x.com", "name": "小李", "role": "sales", "enterprise_id": 1}


@pytest.fixture
def mem(monkeypatch):
    """两张内存后端 + 工作日志打开 + 价格红线名单替身（读得到·有一个受管制品名）+ 不碰真缓存库 / 锁定。"""
    g = gov.use_memory()
    w = wl.use_memory()
    monkeypatch.setenv("AI_WORKLOG", "1")

    async def _names():
        return {"安定片"}
    from poc_pharma.shared import compute_guard
    monkeypatch.setattr(compute_guard, "restricted_names", _names)

    async def _no_redis():
        raise ConnectionError("no redis in unit test")
    monkeypatch.setattr(gov, "_redis", _no_redis)

    async def _unlocked(eid):
        return False
    from poc_pharma.shared import lockdown
    monkeypatch.setattr(lockdown, "is_locked", _unlocked)
    signals: list[Any] = []

    async def _sig(eid, f=None, *, resolve_key="", r=None):
        signals.append((eid, f, resolve_key))
        return True
    from poc_pharma.shared import argus
    monkeypatch.setattr(argus, "signal", _sig)

    async def _members(eid):
        return [{"user_id": 7, "name": "Alex"}, {"user_id": 8, "name": "陈经理"}, {"user_id": 9, "name": "小李"}]
    from poc_pharma.shared import webauth
    monkeypatch.setattr(webauth, "list_enterprise_members", _members)
    yield g, w, signals
    gov.use_pg()
    wl.use_pg()
    for v in gov._S.values():
        v.clear()


# ── C6-1 分级 ────────────────────────────────────────────────────────────────────────────
def test_平台底线永远是高_表里默认也是高():
    for k in ("money_movement", "price_change", "contract", "external_commitment", "restricted_product"):
        assert k in ar.FLOOR_HIGH and ar.platform_level(k) == "high" and ar._R[k][1] == "high"
        assert not ar.adjustable(k)
    assert ar.platform_level("不认识的动作") == "high"           # 不认识 = 从严
    assert ar.decide(1, "不认识的动作")["mode"] == "approval"


async def test_企业只能调更严_不能更松_底线调不动(mem):
    g, _w, _ = mem
    with pytest.raises(gov.GovError):
        ar.validate_override("crm_update_stage", "low")            # 中 → 低 = 放松
    with pytest.raises(gov.GovError):
        ar.validate_override("money_movement", "medium")
    with pytest.raises(gov.GovError):
        ar.validate_override("set_language", "high")               # 平台定死的
    with pytest.raises(gov.GovError):
        ar.validate_override("没有这个", "high")
    assert ar.validate_override("crm_update_stage", "medium") is None   # 等于默认 = 删覆盖
    await ar.set_level(1, "follow_up_note", "medium", by_uid=7)
    assert ar.level_for(1, "follow_up_note") == "medium" and ar.level_for(2, "follow_up_note") == "low"
    g.risk[(1, "chase_evidence")] = "low"                           # 数据被改坏成比默认还松（这里同级）
    g.risk[(1, "crm_update_stage")] = "low"                         # 比默认（中）松 → 不认
    await gov.refresh()
    assert ar.level_for(1, "crm_update_stage") == "medium"
    await ar.set_level(1, "follow_up_note", None, by_uid=7)
    assert ar.level_for(1, "follow_up_note") == "low"


def test_三档执行器_没有企业覆盖时每一档逐字节同原来():
    for gov_s in gov._S.values():
        gov_s.clear()
    for action, spec in sa.SPECS.items():
        assert sa._risk_kind(BOSS, action, spec.kind) == spec.kind, action
        assert sa._risk_kind(STAFF, action, spec.kind) == spec.kind, action
    for action, spec in {**sa.ARGUS_SPECS, **sa.COMPUTE_SPECS}.items():
        assert ar.sys_kind(1, action, spec.kind) == spec.kind


async def test_三档执行器_企业把改资料调成中_照办加可撤销_调成高_出确认卡(mem, monkeypatch):
    from poc_pharma import profile_api as pa
    from poc_pharma.shared import taint, user_profile
    store = {"preferred_name": "小李"}

    async def _upd(body, user):
        store.update(body.model_dump(exclude_none=True))
        return dict(store)
    monkeypatch.setattr(pa, "me_profile_update", _upd)

    async def _row(uid):
        return {"user_id": uid}
    monkeypatch.setattr(user_profile, "get_row", _row)
    monkeypatch.setattr(user_profile, "view", lambda row: dict(store))

    async def _upd2(uid, fields):
        store.update(fields)
        return dict(store)
    monkeypatch.setattr(user_profile, "update_profile", _upd2)

    async def _active(uid):   # 撤销写回前先看账号是不是还在用（已停用 / 已删除不写回）——这里的账号在职
        return "active"
    monkeypatch.setattr(wl, "_account_state", _active)

    async def _no(_c):
        return False
    monkeypatch.setattr(taint, "is_tainted", _no)
    cards: list[Any] = []

    async def _save(card, chat):
        cards.append(card)

    async def _yes(_c):
        return True
    monkeypatch.setattr(sa, "_save_card", _save)
    monkeypatch.setattr(sa, "_client_has_cards", _yes)
    # 默认（低）：直接办 + 进工作日志（不可撤销）
    r = await sa._propose(STAFF, "update_my_profile", {"preferred_name": "李哥"}, "dash:1:9:c")
    assert r["ok"] and "已办" in r and not cards
    rows = await wl.list_for(STAFF)
    assert rows[0]["action"] == "update_my_profile" and rows[0]["undo"] == "none" and "李哥" not in rows[0]["summary"]
    # 中：照办 + 可撤销（原值记下），本人一键撤销回原值
    await ar.set_level(1, "update_my_profile", "medium", by_uid=7)
    r = await sa._propose(STAFF, "update_my_profile", {"preferred_name": "李总"}, "dash:1:9:c")
    assert r["ok"] and store["preferred_name"] == "李总"
    open_rows = await wl.list_for(STAFF, undoable=True)
    assert len(open_rows) == 1 and open_rows[0]["undo"] == "open"
    await wl.undo(STAFF, open_rows[0]["id"])
    assert store["preferred_name"] == "李哥"
    with pytest.raises(wl.WorklogError):
        await wl.undo(STAFF, open_rows[0]["id"])                 # 只撤一次
    # 高：改成确认卡（不执行）
    await ar.set_level(1, "update_my_profile", "high", by_uid=7)
    r = await sa._propose(STAFF, "update_my_profile", {"preferred_name": "老李"}, "dash:1:9:c")
    assert "已弹确认卡" in r and store["preferred_name"] == "李哥" and cards and cards[-1]["kind"] == "confirm"


async def test_begin_高风险不能自动办_熔断暂停时不自动办(mem):
    d = await ar.begin(1, "price_change")
    assert d["allowed"] is False and d["mode"] == "approval"
    d = await ar.begin(1, "follow_up_note")
    assert d["allowed"] is True and d["mode"] == "auto"
    await ab.pause(1, "external_write", "测试", by_uid=None)
    d = await ar.begin(1, "crm_update_stage")
    assert d["allowed"] is False and "暂停" in d["reason"] and d["mode"] == "auto_undo"


# ── C6-5 大额线 ─────────────────────────────────────────────────────────────────────────
async def test_大额线只能调低_风控跟着变_没设等于env(mem, monkeypatch):
    monkeypatch.setattr(rc, "APPROVAL_AMOUNT_CNY", 50000.0)
    monkeypatch.setenv("APPROVAL_AMOUNT_CNY", "50000")
    task = "给华康签 3万 的合同"
    assert rc.risk_check(task) == (False, "")                         # 没设：与原来一样
    for bad in (60000, 0, -1, "abc", True):
        with pytest.raises(gov.GovError):
            rl.validate(bad)
    assert rl.validate(50000) is None                                 # 等于 env = 回默认
    await rl.set_line(1, 20000, by_uid=7)
    from poc_pharma.shared import runtime_flags
    tok = runtime_flags._current_eid.set(1)
    try:
        blocked, reason = rc.risk_check(task)
        assert blocked and "¥20,000" in reason and "¥30,000" in reason
        assert rc._detect_large_amount(task) == 30000.0
    finally:
        runtime_flags._current_eid.reset(tok)
    tok = runtime_flags._current_eid.set(2)                           # 别家企业不受影响
    try:
        assert rc.risk_check(task) == (False, "")
    finally:
        runtime_flags._current_eid.reset(tok)
    assert rl.view(1) == {"line": 20000.0, "default": 50000.0, "custom": True, "max": 50000.0}
    gov._S["line"][1] = 90000.0                                       # 数据被改坏成比 env 还高 → 不认
    assert rl.effective(50000.0, 1) == 50000.0


# ── C6-9 工作日志 / C6-2 撤销 ─────────────────────────────────────────────────────────────
async def test_工作日志_价格红线_受管制名同现时数字抹掉_员工只看自己的(mem):
    await wl.record(1, "follow_up_note", actor="sales", actor_uid=9, owner_uid=9,
                    summary="给华康报了安定片 单价 38 元", why="客户问价", basis="AI 的判断")
    await wl.record(1, "create_todo", actor="client", actor_uid=8, owner_uid=8, summary="提醒跟进 3 家客户")
    rows = await wl.list_for(BOSS)
    assert len(rows) == 2
    hit = next(r for r in rows if r["action"] == "follow_up_note")
    assert "38" not in hit["summary"] and "安定片" in hit["summary"]
    assert "3 家" in next(r for r in rows if r["action"] == "create_todo")["summary"]   # 没有受管制名：原样
    assert [r["action"] for r in await wl.list_for(STAFF)] == ["follow_up_note"]
    assert len(await wl.list_for(MGR)) == 2 and len(await wl.list_for(BOSS, uid=8)) == 1
    assert len(await wl.list_for(BOSS, category="notify")) == 1
    assert hit["actor"] == "Aria" and hit["for"] == "小李"


async def test_撤销_只老板或负责人_过期不能撤_没登记处理的不可撤(mem):
    _g, w, _ = mem
    done: list[Any] = []

    async def _h(args, by):
        done.append((args, by["user_id"]))
        return {"ok": True}
    wl.register_undo("t_revert", _h)
    lid = await wl.record(1, "crm_update_stage", actor="client", actor_uid=9, owner_uid=9, summary="商机改成谈判中",
                          undo=("t_revert", {"opp": "O1", "stage": "初步接触"}))
    with pytest.raises(wl.WorklogError) as e:
        await wl.undo(MGR, lid)                                        # 经理不是负责人
    assert e.value.status == 404
    await wl.undo(BOSS, lid)
    assert done == [({"opp": "O1", "stage": "初步接触"}, 7)]
    lid2 = await wl.record(1, "crm_update_stage", owner_uid=9, summary="x", undo=("t_revert", {}))
    w.rows[lid2]["undo_until"] = datetime.now(UTC) - timedelta(seconds=1)
    with pytest.raises(wl.WorklogError) as e:
        await wl.undo(STAFF, lid2)
    assert e.value.key == "expired"
    lid3 = await wl.record(1, "crm_update_stage", owner_uid=9, summary="x", undo=("没登记", {}))
    assert w.rows[lid3]["undo_status"] == "none"
    lid4 = await wl.record(1, "crm_update_stage", owner_uid=9, summary="x", ok=False, undo=("t_revert", {}))
    assert w.rows[lid4]["undo_status"] == "none"                     # 没办成的不可撤
    with pytest.raises(wl.WorklogError):
        await wl.undo(STAFF, lid3)
    lid5 = await wl.record(2, "crm_update_stage", owner_uid=9, summary="x", undo=("t_revert", {}))
    with pytest.raises(wl.WorklogError) as e:
        await wl.undo(BOSS, lid5)                                      # 别家企业的
    assert e.value.status == 404


async def test_撤销失败如实写回(mem):
    async def _bad(args, by):
        return {"ok": False, "error": "对方系统拒绝"}
    wl.register_undo("t_bad", _bad)
    lid = await wl.record(1, "crm_write_back", owner_uid=9, summary="x", undo=("t_bad", {}))
    with pytest.raises(wl.WorklogError) as e:
        await wl.undo(BOSS, lid)
    assert "对方系统拒绝" in e.value.message
    assert (await wl.list_for(BOSS))[0]["undo"] == "failed"


async def test_价值报告_只有计数与估算_写明估算(mem, monkeypatch):
    async def _asked(eid, s, u):
        return 4
    monkeypatch.setattr(wl, "_approvals_asked", _asked)
    for _ in range(3):
        await wl.record(1, "chase_evidence", summary="追验收单")
    await wl.record(1, "conflict_resolved", summary="以验收单为准")
    await wl.record(1, "follow_up_note", summary="x", ok=False)
    now = datetime.now(UTC)
    rep = await wl.value_report(1, since=now - timedelta(days=7), until=now + timedelta(seconds=5))
    assert rep["done"] == 4 and rep["failed"] == 1 and rep["conflicts_resolved"] == 1 and rep["approvals_asked"] == 4
    assert rep["manual_steps_est"] == 3 * 2 + 2 and rep["estimate"] is True and "估算" in rep["note"]
    txt = wl.value_text(rep)
    assert "估算" in txt and "4 件" in txt
    for w in ("¥", "元", "积分", "token", "Claude", "Anthropic"):
        assert w not in txt and w not in rep["note"]


# ── C6-8 熔断 ───────────────────────────────────────────────────────────────────────────
async def test_熔断_上限只能更小_到上限不再自动做(mem):
    with pytest.raises(gov.GovError):
        await ab.set_caps(1, "external_msg", 1000, None, by_uid=7)
    with pytest.raises(gov.GovError):
        await ab.set_caps(1, "external_msg", True, None, by_uid=7)
    with pytest.raises(gov.GovError):
        await ab.set_caps(1, "没有", 1, None, by_uid=7)
    st = await ab.set_caps(1, "external_msg", 2, None, by_uid=7)
    assert next(i for i in st["items"] if i["category"] == "external_msg")["per_hour"] == 2
    assert ab.caps(2, "external_msg") == ab.platform_caps("external_msg")   # 别家不受影响
    for _ in range(2):
        await wl.record(1, "ask_customer", summary="请客户确认")
    ok, why = await ab.check(1, "external_msg")
    assert not ok and "上限" in why
    assert (await ab.check(1, "notify"))[0]


async def test_熔断_连续失败暂停_告诉老板_一键恢复(mem, monkeypatch):
    _g, _w, signals = mem
    monkeypatch.setenv("BREAKER_FAIL_RUN", "3")
    for _ in range(3):
        await wl.record(1, "crm_write_back", summary="回写", ok=False)
    st = gov.breaker(1)["external_write"]
    assert st["paused"] and "连续 3 件" in st["paused_reason"]
    assert signals and signals[-1][1].severity == "medium" and signals[-1][1].code == "sys.auto_breaker"
    ok, why = await ab.check(1, "external_write")
    assert not ok and "恢复" in why
    await ab.resume(1, "external_write", by_uid=7)
    assert (await ab.check(1, "external_write"))[0]
    assert signals[-1][2] == "sys.auto_breaker:external_write"


async def test_熔断_异常激增暂停(mem, monkeypatch):
    monkeypatch.setenv("BREAKER_SURGE_MIN", "5")
    for _ in range(5):
        await wl.record(1, "create_todo", summary="待办")
    assert gov.breaker(1)["notify"]["paused"]


async def test_熔断_紧急锁定期间全部暂停(mem, monkeypatch):
    from poc_pharma.shared import lockdown

    async def _locked(eid):
        return True
    monkeypatch.setattr(lockdown, "is_locked", _locked)
    assert (await ab.check(1, None)) == (False, ab.MSG["locked"])
    assert not (await ar.begin(1, "follow_up_note"))["allowed"]


async def test_熔断_判不了就不自动做(mem):
    _g, w, _ = mem
    w.fail = True
    ok, why = await ab.check(1, "external_msg")
    assert not ok and why == ab.MSG["unknown"]


# ── 三保险 / 出厂 ─────────────────────────────────────────────────────────────────────────
def _norm(s: str) -> str:
    return "".join(s.split()).lower()


def test_三保险_迁移_schema_代码自愈同一份():
    from poc_pharma.shared import ddl_guard
    mig = (PKG / "db" / "migrations" / "0062_governance.sql").read_text(encoding="utf-8")
    schema = _norm(" ".join(ddl_guard.split_statements((PKG / "db" / "schema.sql").read_text(encoding="utf-8"))))
    code = [_norm(x) for x in (*gov.DDL, *wl.DDL)]
    stmts = [_norm(x) for x in ddl_guard.split_statements(mig)]
    assert sorted(stmts) == sorted(code)
    for st in stmts:
        assert st in schema, st


def test_出厂_分级与日志开_conftest密闭():
    import os

    from poc_pharma.shared.feature_flags import ff
    assert ff("ACTION_RISK", True) is True
    assert os.environ.get("AI_WORKLOG") in ("0", "1")
    src = (PKG / "shared" / "ai_worklog.py").read_text(encoding="utf-8")
    assert 'os.getenv("AI_WORKLOG", "1")' in src          # 出厂开
    tree = ast.parse((PKG / "shared" / "governance.py").read_text(encoding="utf-8"))
    assert tree is not None
    assert "quota" not in inspect.getsource(gov)


# ── 接口 ──────────────────────────────────────────────────────────────────────────────────
async def test_接口_写操作只老板再验身_业务错误人话(mem):
    from fastapi import HTTPException

    from poc_pharma import dashboard_api as d
    from poc_pharma import governance_api as ga
    from poc_pharma.shared import org_policy
    for route in ga.router.routes:
        if "POST" in getattr(route, "methods", set()) and "/governance/" in route.path:
            assert d._boss_only_stepup in {dep.call for dep in route.dependant.dependencies}, route.path
            assert ("POST", route.path) in org_policy.NEVER_ENDPOINTS
    r = await ga.gov_risk_line(ga.GovRiskLineBody(line=30000), user=BOSS)
    assert r["risk_line"]["line"] == 30000.0
    with pytest.raises(HTTPException) as e:
        await ga.gov_risk_line(ga.GovRiskLineBody(line=80000), user=BOSS)
    assert e.value.status_code == 400 and "只能调低" in e.value.detail
    with pytest.raises(HTTPException):
        await ga.gov_action_risk(ga.GovActionRiskBody(key="price_change", level="low"), user=BOSS)
    ov = await ga.gov_overview(user=BOSS)
    assert ov["risk_line"]["custom"] and {i["key"] for i in ov["actions"]["items"]} >= set(ar.FLOOR_HIGH)
    await ga.gov_breaker(ga.GovBreakerBody(category="ticket", per_hour=5), user=BOSS)
    await ab.pause(1, "ticket", "测试", by_uid=None)
    r = await ga.gov_breaker_resume(ga.GovBreakerResumeBody(category="ticket"), user=BOSS)
    assert not next(i for i in r["breaker"]["items"] if i["category"] == "ticket")["paused"]


async def test_接口_工作日志按角色_撤销_价值报告只给老板经理(mem, monkeypatch):
    from fastapi import HTTPException

    from poc_pharma import governance_api as ga

    async def _ok(args, by):
        return {"ok": True}
    wl.register_undo("t_ok", _ok)
    lid = await wl.record(1, "customer_confirm_message", actor="client", owner_uid=9, summary="发了验收确认",
                          undo=("t_ok", {}))
    await wl.record(1, "follow_up_note", actor="sales", actor_uid=8, summary="跟进")
    assert len((await ga.ai_worklog_list(days=7, uid=None, category=None, undoable=False, user=BOSS))["items"]) == 2
    mine = await ga.ai_worklog_list(days=7, uid=None, category=None, undoable=True, user=STAFF)
    assert [i["id"] for i in mine["items"]] == [lid] and mine["can_filter"] is False
    assert (await ga.ai_worklog_undo(lid, user=STAFF))["ok"]
    with pytest.raises(HTTPException) as e:
        await ga.ai_worklog_undo(lid, user=STAFF)
    assert e.value.status_code == 409

    async def _asked(eid, s, u):
        return None
    monkeypatch.setattr(wl, "_approvals_asked", _asked)
    rep = await ga.ai_worklog_value(days=7, user=MGR)
    assert rep["estimate"] and rep["approvals_asked"] is None
    with pytest.raises(HTTPException) as e:
        await ga.ai_worklog_value(days=7, user=STAFF)
    assert e.value.status_code == 403


async def test_月报多一段自动办成的计数_没有就不多(mem, monkeypatch):
    from datetime import date

    from poc_pharma.shared import ai_report

    async def _asked(eid, s, u):
        return 2
    monkeypatch.setattr(wl, "_approvals_asked", _asked)
    m = ai_report.month_of(date.today())
    start, end = ai_report.month_range(m)
    assert await ai_report._automation(1, start, end) is None
    await wl.record(1, "chase_evidence", summary="追回单")
    auto = await ai_report._automation(1, start, end)
    assert auto and auto["done"] == 1 and auto["estimate"] is True


async def test_每周价值报告_上周有事才推_每周只推一次_main里起了循环(mem, monkeypatch):
    _g, w, _ = mem
    from poc_pharma.shared import secretary_outbox, tenant
    sent: list[Any] = []

    async def _notify(text, from_agent="team", eid=None, **kw):
        sent.append((eid, text, kw))
        return True
    monkeypatch.setattr(secretary_outbox, "notify_secretary", _notify)

    class _R:
        def __init__(self) -> None:
            self.kv: dict[str, Any] = {}

        async def set(self, k, v, nx=False, ex=None):
            if nx and k in self.kv:
                return None
            self.kv[k] = v
            return True
    r = _R()

    async def _gr():
        return r
    monkeypatch.setattr(secretary_outbox, "_get_redis", _gr)
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: False)

    async def _own():
        return 1
    monkeypatch.setattr(tenant, "own_eid", _own)

    async def _asked(eid, s, u):
        return 2
    monkeypatch.setattr(wl, "_approvals_asked", _asked)
    now = datetime.now(UTC)
    monday = (now - timedelta(days=now.weekday())).replace(hour=9)
    assert await wl.push_weekly(monday) == 0                       # 上周什么都没自动办 → 不推
    lid = await wl.record(1, "chase_evidence", summary="追验收单")
    w.rows[lid]["created_at"] = monday - timedelta(days=2)
    assert await wl.push_weekly(monday) == 1
    assert await wl.push_weekly(monday) == 0                       # 同一周只推一次
    assert sent[0][0] == 1 and "估算" in sent[0][1] and sent[0][2]["audience"] == "all"
    assert "_awl.loop()" in (PKG / "main.py").read_text(encoding="utf-8")


async def test_熔断_工作日志被运维关掉时只看暂停与锁定(mem, monkeypatch):
    _g, w, _ = mem
    monkeypatch.setenv("AI_WORKLOG", "0")
    w.fail = True                                                   # 关着时根本不去数
    assert (await ab.check(1, "external_msg")) == (True, "")
    await ab.pause(1, "external_msg", "测试", by_uid=None)
    assert not (await ab.check(1, "external_msg"))[0]
