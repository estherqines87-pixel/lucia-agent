# ruff: noqa: N802
"""流程预期（shared/bizview_flow）——每一步预期天数 + 所需凭证；到期没出现就自动追（内部问负责人 + 待办）。

节流同条件触发口径：同一对象同一步骤冷却期内只追一次、每家每天封顶、紧急锁定不追；出厂带通用流程地图，行业包可覆盖。"""
from __future__ import annotations

import time

import pytest

from poc_pharma.shared import biz_store
from poc_pharma.shared import bizview_actions as bva
from poc_pharma.shared import bizview_compare as bc
from poc_pharma.shared import bizview_conflicts as bvc
from poc_pharma.shared import bizview_flow as bf
from poc_pharma.tests.unit._c2_fakes import FakeBizview
from poc_pharma.tests.unit._c2_fakes import fake_bv as fake_bv  # noqa: PLC0414 - 夹具按名字注入

E = 7
DAY = 86400.0


@pytest.fixture
def env(fake_bv, monkeypatch):
    pushed: list[tuple[int, str]] = []

    async def _push(eid, uid, text):
        pushed.append((uid, text))
        return True

    async def _active(eid, uids):
        return {u for u in uids if u in (1, 21)}

    async def _bosses(eid):
        return [1]

    async def _no(eid):
        return False
    monkeypatch.setattr(bva, "_push", _push)
    monkeypatch.setattr(bva, "_active", _active)
    monkeypatch.setattr(bva, "_bosses", _bosses)
    monkeypatch.setattr(bva, "_locked", _no)
    bva._LOCAL.clear()

    async def _gov_ok(eid, key):          # C6 动作风险登记表（接上）：本组测试默认放行，专测见 test_c2_gov_1117
        return True, ""

    async def _gov_log(*a, **k):
        return None
    monkeypatch.setattr(bva, "gov_begin", _gov_ok)
    monkeypatch.setattr(bva, "gov_log", _gov_log)

    async def _long_ago(eid):             # 流程预期很早以前就启用了（基线本身在 test_fix1375_f3_auto_actions 里锁）
        return 0.0
    monkeypatch.setattr(bf, "baseline", _long_ago)
    bf._BASE.clear()

    async def _nore():
        raise RuntimeError("no redis")
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _nore)
    return {"fb": fake_bv, "pushed": pushed}


def _proj(fb: FakeBizview, ent: int, status: str, days_ago: float, *, owner: int | None = 21, src: str = "erp:kingdee",
          name: str = "滨江改造项目", kind: str = "project") -> None:
    st: dict = {"kind": kind, "fields": {"name": {"value": name}}}
    if owner:
        st["owner_uid"] = owner
    fb.states[(E, ent)] = st
    fb.add(E, ent, "status", src, status, time.time() - days_ago * DAY, entity_kind=kind)


# ── 流程地图 ──────────────────────────────────────────────────────────────────
def test_出厂通用流程地图合格():
    assert bf._valid(bf.GENERIC_FLOW)
    keys = [s["key"] for s in bf.GENERIC_FLOW["steps"]]
    assert keys == ["signed", "delivered", "accepted", "invoiced", "paid"]
    exp = {s["key"]: (s["expect_days"], s["voucher"]) for s in bf.GENERIC_FLOW["steps"]}
    assert exp["accepted"] == (7, "验收单或客户书面确认") and exp["paid"] == (30, "银行流水或回款记录")


def test_行业包可以带流程地图_不合格就用通用(monkeypatch):
    custom = {"key": "edu", "kinds": ["project"], "steps": [
        {"key": "enrolled", "name": "报名", "voucher": "报名表", "expect_days": None, "done": ["已报名"], "not": ["未报名"]},
        {"key": "paid", "name": "缴费", "voucher": "缴费凭证", "expect_days": 3, "done": ["已缴费"], "not": ["未缴费"]}]}
    monkeypatch.setattr(bf, "_industry_flow", lambda: custom if bf._valid(custom) else None)
    assert bf.flow_map(refresh=True)["key"] == "edu"
    assert bf.parse_status("已缴费") == {(1, True)}
    bad = {"steps": [{"key": "a"}, {"key": "a"}]}
    monkeypatch.setattr(bf, "_industry_flow", lambda: bad if bf._valid(bad) else None)
    assert bf.flow_map(refresh=True) is bf.GENERIC_FLOW
    assert not bf._valid({"steps": [{"key": "a", "expect_days": 999}, {"key": "b"}]})


def test_系统会话口径():
    assert bf.chat_id_for(7, 21, 3) == "dash:7:21:sys:bvf3"


# ── 到期追 ─────────────────────────────────────────────────────────────────────
async def test_交付后9天没验收凭证_自动追负责人_生成待办(env):
    _proj(env["fb"], 1, "已交付", 9)
    assert await bf.check_and_chase(E, 1) is True
    [(uid, text)] = env["pushed"]
    assert uid == 21 and "滨江改造项目" in text and "交付已经 9 天" in text and "验收单或客户书面确认" in text
    [todo] = await biz_store.store().list(bva.TODO, E, limit=5)
    assert todo["owner_uid"] == 21 and todo["data"]["text"].startswith("追验收") and todo["data"]["source"] == "bizview_flow"
    assert await bf.chases_since(E, bvc._now().replace(year=2020)) == 1
    env["pushed"].clear()
    assert await bf.check_and_chase(E, 1) is True and env["pushed"] == []      # 冷却期内只追一次


async def test_还没到期不追_下一步已出现不追(env):
    _proj(env["fb"], 1, "已交付", 3)
    assert await bf.check_and_chase(E, 1) is True and env["pushed"] == []
    _proj(env["fb"], 2, "已交付", 9)
    env["fb"].add(E, 2, "status", "chat:wecom", "已验收", time.time() - DAY)
    assert await bf.check_and_chase(E, 2) is True and env["pushed"] == []


async def test_开票30天没回款就追(env):
    _proj(env["fb"], 3, "已开票", 31)
    await bf.check_and_chase(E, 3)
    assert env["pushed"] and "银行流水或回款记录" in env["pushed"][0][1]


async def test_走完了_没状态_不是流程对象_不再看(env):
    _proj(env["fb"], 4, "已回款", 40)
    assert await bf.check_and_chase(E, 4) is False
    env["fb"].add(E, 5, "amount", "erp:x", 1, time.time())
    assert await bf.check_and_chase(E, 5) is False
    _proj(env["fb"], 6, "已交付", 20, kind="customer")
    assert await bf.check_and_chase(E, 6) is False
    assert env["pushed"] == []


async def test_外来说法只当信号_内部来源定走到哪(env):
    _proj(env["fb"], 7, "已签约", 30)
    env["fb"].add(E, 7, "status", "chat:wa", "已交付", time.time() - 20 * DAY)
    claims = [bc.claim_from_fact(f) for f in await env["fb"].facts(E, 7)]
    idx, _at = bf.reached([c for c in claims if c is not None])
    assert idx == bf.step_index("signed")


async def test_没负责人追老板_每日上限_紧急锁定(env, monkeypatch):
    _proj(env["fb"], 1, "已交付", 9, owner=None)
    _proj(env["fb"], 2, "已交付", 9)
    monkeypatch.setenv("BIZVIEW_FLOW_DAILY_CAP", "1")
    await bf.check_and_chase(E, 1)
    await bf.check_and_chase(E, 2)
    assert [u for u, _t in env["pushed"]] == [1]                               # 第二个到上限没追

    async def _yes(eid):
        return True
    monkeypatch.setattr(bva, "_locked", _yes)
    bva._LOCAL.clear()
    env["pushed"].clear()
    _proj(env["fb"], 3, "已交付", 9)
    await bf.check_and_chase(E, 3)
    assert env["pushed"] == []


async def test_价格红线_追凭证的话里受管制品不出数字(env):
    env["fb"].names["v"] = {"受管制类"}
    _proj(env["fb"], 1, "已交付", 9, name="受管制类 A128 项目")
    await bf.check_and_chase(E, 1)
    [(_u, text)] = env["pushed"]
    assert "9 天" not in text and "依规不显示" in text


async def test_业务全景关着什么都不做(env):
    env["fb"].on[E] = False
    _proj(env["fb"], 1, "已交付", 9)
    assert await bf.check_and_chase(E, 1) is False and env["pushed"] == []


async def test_巡看到点的对象_走完了就不再定时看(env):
    _proj(env["fb"], 1, "已回款", 40)
    await bvc.note_change(E, 1)
    [w] = await biz_store.store().list(bvc.WATCH, E, limit=5)
    await biz_store.store().update(bvc.WATCH, E, w["id"], {"due_at": bvc._now()})
    assert await bvc.run_due() == 1
    [w2] = await biz_store.store().list(bvc.WATCH, E, limit=5)
    assert w2["due_at"] is None
    _proj(env["fb"], 2, "已交付", 9)
    await bvc.note_change(E, 2)
    w3 = next(r for r in await biz_store.store().list(bvc.WATCH, E, limit=5) if r["ref"] == "e2")
    await biz_store.store().update(bvc.WATCH, E, w3["id"], {"due_at": bvc._now()})
    await bvc.run_due()
    assert env["pushed"] and "交付已经 9 天" in env["pushed"][0][1]
    w4 = next(r for r in await biz_store.store().list(bvc.WATCH, E, limit=5) if r["ref"] == "e2")
    assert w4["due_at"] is not None and w4["due_at"] > bvc._now()               # 没走完：12 小时后再看
