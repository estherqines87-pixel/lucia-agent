# ruff: noqa: N802, F811
"""自动动作的可靠性（审计 reliability Y-1 / Y-2 / Y-3）。

- Y-1：升级前就已经走到那一步的老订单不追凭证（功能首次启用的时刻作基线）；每天逐条推送再设一个更低的上限，
        其余的只记待办、每人每天并成一条提醒；
- Y-2：追凭证是内部提醒 → 归「通知」类；各动作自己名额以内的量不算「异常激增」（追满当天名额不再把整类停掉）；
        一个动作用满自己的名额只停它自己（到点自动恢复），整类只在超出名额的量异常时才暂停；
- Y-3：被熔断 / 紧急锁定拦下的「问负责人」排了下一次，恢复后会补问。
"""
from __future__ import annotations

import inspect
import time
from datetime import timedelta
from typing import Any

import pytest

from poc_pharma.shared import action_risk as ar
from poc_pharma.shared import ai_worklog as wl
from poc_pharma.shared import auto_breaker as ab
from poc_pharma.shared import biz_store
from poc_pharma.shared import bizview_actions as bva
from poc_pharma.shared import bizview_conflicts as bvc
from poc_pharma.shared import bizview_flow as bf
from poc_pharma.shared import governance as gov
from poc_pharma.tests.unit._c2_fakes import fake_bv as fake_bv  # noqa: F401, PLC0414
from poc_pharma.tests.unit.test_c2_bizview_actions import _one, _status
from poc_pharma.tests.unit.test_c2_bizview_actions import env as act_env  # noqa: F401, PLC0414
from poc_pharma.tests.unit.test_c2_bizview_flow import DAY, E, _proj
from poc_pharma.tests.unit.test_c2_bizview_flow import env as flow_env  # noqa: F401, PLC0414
from poc_pharma.tests.unit.test_c6_governance import mem as mem  # noqa: F401, PLC0414


# ═══════════════ Y-1 升级前的老订单不追 ═══════════════
async def test_Y1_审计复现_三十张早就做完的老订单_升级后一条都不追(flow_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """reliability Y-1 的复现改写：原来第一天推给老板 20 条 + 20 条待办，30 个对象都留着 12 小时后再看。"""
    monkeypatch.setattr(bf, "baseline", bf._baseline_real)              # 用真的基线（夹具默认把基线拨到很早以前）
    for i in range(1, 31):
        _proj(flow_env["fb"], i, "completed", 120 + i, owner=None, src="lucia", name=f"订单 {1000 + i}", kind="order")
    kept = 0
    for i in range(1, 31):
        kept += bool(await bf.check_and_chase(E, i))
    assert flow_env["pushed"] == [] and await biz_store.store().list(bva.TODO, E, limit=100) == []
    assert kept == 0                                                    # 老账不再定时回来看（有新说法才再看）
    base = await bf.baseline(E)
    assert time.time() - 5 < base <= time.time()                        # 第一次检查的时刻就是基线
    assert await bf.baseline(E) == base                                 # 只记一次


async def test_Y1_启用之后才走到这一步的_照常追(flow_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bf, "baseline", bf._baseline_real)
    _proj(flow_env["fb"], 1, "已交付", 200)                              # 先来一个老的：第一次检查 → 记下基线、不追
    assert await bf.check_and_chase(E, 1) is False and flow_env["pushed"] == []
    doc = (await biz_store.store().list(bf.FLOW_DOC, E, ref=bf.BASE_REF, limit=1))[0]
    await biz_store.store().update(bf.FLOW_DOC, E, doc["id"], {"data": {"since": time.time() - 30 * DAY}})   # 30 天前启用的
    bf._BASE.clear()
    _proj(flow_env["fb"], 2, "已交付", 9)                                # 启用之后才交付、已经 9 天没验收
    assert await bf.check_and_chase(E, 2) is True
    assert len(flow_env["pushed"]) == 1 and "交付已经 9 天" in flow_env["pushed"][0][1]
    _proj(flow_env["fb"], 3, "已交付", 45)                               # 启用之前就交付了的：不追
    assert await bf.check_and_chase(E, 3) is False and len(flow_env["pushed"]) == 1


async def test_Y1_基线读不到_这一轮不追_也不乱记(flow_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def _boom(eid: int) -> float:
        raise ConnectionError("db down")
    monkeypatch.setattr(bf, "baseline", _boom)
    _proj(flow_env["fb"], 1, "已交付", 9)
    assert await bf.check_and_chase(E, 1) is True and flow_env["pushed"] == []    # 判断不了是不是老账：先不追，下次再看


async def test_Y1_每天逐条推送有更低的上限_其余只记待办_每人每天并成一条(flow_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BIZVIEW_FLOW_PUSH_DAILY", raising=False)
    monkeypatch.delenv("BIZVIEW_FLOW_DAILY_CAP", raising=False)
    assert bf.push_daily() == 5
    for i in range(1, 31):
        _proj(flow_env["fb"], i, "已交付", 9 + i, owner=None, name=f"项目 {i}")
    for i in range(1, 31):
        await bf.check_and_chase(E, i)
    texts = [t for _u, t in flow_env["pushed"]]
    single = [t for t in texts if "还没收到验收的凭证" in t]
    merged = [t for t in texts if "不再逐条提醒" in t]
    assert len(single) == 5 and len(merged) == 1 and len(texts) == 6     # 5 条逐条 + 1 条汇总（原来 20 条）
    assert "我的待办" in merged[0]
    todos = await biz_store.store().list(bva.TODO, E, limit=100)
    assert len(todos) == 20                                              # 当天总名额仍是 20：都在待办里，没有丢
    assert sum(1 for t in todos if t.get("due_at") is not None) == 5     # 只有逐条提醒的那 5 条两天后再提醒一次
    assert await bf.chases_since(E, bvc._now().replace(year=2020)) == 20


def test_Y1_逐条推送上限_可配_不超过当天总名额(monkeypatch: pytest.MonkeyPatch) -> None:
    for raw, want in (("3", 3), ("0", 0), ("999", 20), ("x", 5)):
        monkeypatch.setenv("BIZVIEW_FLOW_PUSH_DAILY", raw)
        assert bf.push_daily() == want
    monkeypatch.setenv("BIZVIEW_FLOW_DAILY_CAP", "2")
    monkeypatch.setenv("BIZVIEW_FLOW_PUSH_DAILY", "5")
    assert bf.push_daily() == 2


# ═══════════════ Y-2 熔断误停 ═══════════════
def test_Y2_追凭证归通知类_不再算对外消息() -> None:
    assert ar.category_of("chase_evidence") == "notify"
    assert ar.category_of("dunning_auto_send") == "external_msg" and ar.category_of("email_auto_receipt") == "external_msg"
    assert ar.category_of("ask_owner") == "notify"


def test_Y2_各动作自己的名额登记在一处_与各模块读的是同一个环境变量和默认值() -> None:
    from poc_pharma.channels import email_receipt
    from poc_pharma.shared import insights_dunning
    assert ab.OWN_QUOTA == {"chase_evidence": ("BIZVIEW_FLOW_DAILY_CAP", 20), "ask_owner": ("BIZVIEW_ASK_DAILY_CAP", 30),
                            "email_auto_receipt": ("EMAIL_RECEIPT_HOUR_CAP", 15),
                            "dunning_auto_send": ("DUNNING_AUTO_DAILY_CAP", 5)}
    assert '_env_int("BIZVIEW_FLOW_DAILY_CAP", 20)' in inspect.getsource(bf._chase)
    assert '_int_env("BIZVIEW_ASK_DAILY_CAP", 30)' in inspect.getsource(bva._quota_ok)
    assert '_cap("EMAIL_RECEIPT_HOUR_CAP", 15)' in inspect.getsource(email_receipt)
    assert '_int_env("DUNNING_AUTO_DAILY_CAP", 5)' in inspect.getsource(insights_dunning.auto_round)
    for key in ab.OWN_QUOTA:
        assert ar.known(key) and ar.category_of(key) in ab.DEFAULTS


async def test_Y2_审计复现_追满当天名额_不再把任何一类停掉_催收与回执照常(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """reliability Y-2 的复现改写（原 test_r2 第一条）：真 ai_worklog.record + 真 action_risk.begin·出厂默认值。"""
    _g, _w, signals = mem
    for k in ("BREAKER_SURGE_MIN", "BREAKER_SURGE_X", "BIZVIEW_FLOW_DAILY_CAP"):
        monkeypatch.delenv(k, raising=False)
    for i in range(20):
        assert (await ar.begin(1, "chase_evidence"))["allowed"] is True, f"第 {i + 1} 次之前不该被拦"
        await wl.record(1, "chase_evidence", actor="bizview", owner_uid=7, summary="提醒负责人跟进凭证", ok=True)
    assert not (gov.breaker(1).get("external_msg") or {}).get("paused")
    assert not (gov.breaker(1).get("notify") or {}).get("paused") and signals == []     # 没停、也没惊动老板
    for key in ("dunning_auto_send", "email_auto_receipt", "ask_owner", "create_todo"):
        assert (await ar.begin(1, key))["allowed"] is True, key
    assert (await ar.begin(1, "chase_evidence"))["allowed"] is True      # 正好做满：仍由追凭证自己那道当天名额说「到上限」
    await wl.record(1, "chase_evidence", actor="bizview", owner_uid=7, summary="提醒负责人跟进凭证", ok=True)
    d = await ar.begin(1, "chase_evidence")                              # 超出了自己的名额（模块那道没拦住）：只停它自己
    assert d["allowed"] is False and "追凭证" in d["reason"] and "下个小时自动恢复" in d["reason"]
    for key in ("dunning_auto_send", "email_auto_receipt", "ask_owner", "create_todo"):
        assert (await ar.begin(1, key))["allowed"] is True, key          # 同类别 / 别的类别的动作照常
    assert not (gov.breaker(1).get("notify") or {}).get("paused")


async def test_Y2_审计复现_二十条问负责人_通知类不暂停(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("BREAKER_SURGE_MIN", "BREAKER_SURGE_X", "BIZVIEW_ASK_DAILY_CAP"):
        monkeypatch.delenv(k, raising=False)
    for _ in range(20):
        await wl.record(1, "ask_owner", actor="bizview", owner_uid=7, summary="问了负责人", ok=True)
    assert not (gov.breaker(1).get("notify") or {}).get("paused")
    assert (await ar.begin(1, "ask_owner"))["allowed"] is True and (await ar.begin(1, "create_todo"))["allowed"] is True


async def test_Y2_两个动作都用满名额_整类也不停_超出名额的量异常才停(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _g, _w, signals = mem
    for k in ("BREAKER_SURGE_MIN", "BREAKER_SURGE_X"):
        monkeypatch.delenv(k, raising=False)
    for _ in range(20):
        await wl.record(1, "chase_evidence", summary="追凭证")
    for _ in range(30):
        await wl.record(1, "ask_owner", summary="问负责人")
    assert not (gov.breaker(1).get("notify") or {}).get("paused")        # 50 件全在各自名额以内：正常
    for _ in range(19):
        await wl.record(1, "create_todo", summary="待办")                # 没登记名额的动作：19 件还没到下限
    assert not (gov.breaker(1).get("notify") or {}).get("paused")
    await wl.record(1, "create_todo", summary="待办")                    # 第 20 件：超出名额的量到了下限 → 整类暂停
    st = gov.breaker(1)["notify"]
    assert st["paused"] and "远超平时" in st["paused_reason"] and signals[-1][1].code == "sys.auto_breaker"


async def test_Y2_某个动作绕过了自己的名额_超出的部分照样计入激增(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("BREAKER_SURGE_MIN", "BREAKER_SURGE_X"):
        monkeypatch.delenv(k, raising=False)
    for _ in range(39):
        await wl.record(1, "chase_evidence", summary="追凭证")           # 名额 20：超出 19 件
    assert not (gov.breaker(1).get("notify") or {}).get("paused")
    await wl.record(1, "chase_evidence", summary="追凭证")               # 超出 20 件 = 真的失控了
    assert gov.breaker(1)["notify"]["paused"]


async def test_Y2_锁_单个动作的名额以内永远触发不了激增(mem: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("BREAKER_SURGE_MIN", "BREAKER_SURGE_X"):
        monkeypatch.delenv(k, raising=False)
    for key, (name, default) in ab.OWN_QUOTA.items():
        monkeypatch.delenv(name, raising=False)
        assert ab.own_quota(key) == default
        cat = ar.category_of(key)
        for _ in range(default):
            await wl.record(1, key, summary="x")
        assert not (gov.breaker(1).get(cat) or {}).get("paused"), key
    monkeypatch.setenv("BIZVIEW_FLOW_DAILY_CAP", "50")                   # 运维把名额调大：激增判断跟着认
    assert ab.own_quota("chase_evidence") == 50
    assert ab.own_quota("create_todo") is None


async def test_Y2_判不了就不自动做_照旧(mem: Any) -> None:
    _g, w, _ = mem
    w.fail = True
    assert (await ab.check(1, "notify", "chase_evidence")) == (False, ab.MSG["unknown"])
    assert "auto_breaker.check(eid, d[\"category\"], d[\"key\"])" in inspect.getsource(ar.begin)


# ═══════════════ Y-3 恢复后补问 ═══════════════
async def _sweep_after(monkeypatch: pytest.MonkeyPatch, **delta: Any) -> None:
    real = bva._now
    monkeypatch.setattr(bva, "_now", lambda: real() + timedelta(**delta))
    await bva.remind_due()
    monkeypatch.setattr(bva, "_now", real)


async def test_Y3_审计复现_熔断暂停时发现的重要不一致_恢复后补问(act_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    state = {"ok": False}

    async def _gov(eid: Any, key: str) -> tuple[bool, str]:
        return (True, "") if state["ok"] else (False, "「通知」这一类自动操作已暂停（一小时内做了 20 件，远超平时）")
    monkeypatch.setattr(bva, "gov_begin", _gov)
    _status(act_env["fb"])
    await bvc.scan_entity(E, 1)
    d = await _one()
    assert d["status"] == "open" and act_env["pushed"] == [] and d.get("due_at") is not None    # 排了下一次
    assert "没有自动去问" in str(d["data"]["history"])
    await _sweep_after(monkeypatch, hours=2)                             # 还没恢复：再试还是不问，但继续排着
    d = await _one()
    assert d["status"] == "open" and act_env["pushed"] == [] and d.get("due_at") is not None
    assert str(d["data"]["history"]).count("没有自动去问") == 1           # 同一句不重复记
    state["ok"] = True                                                   # 老板点了「恢复」
    await _sweep_after(monkeypatch, hours=4)
    d = await _one()
    assert d["status"] == "asked" and [u for u, _t in act_env["pushed"]] == [21]


async def test_Y3_审计复现_紧急锁定期间发现的_解锁后补问(act_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    locked = {"v": True}

    async def _lk(eid: Any) -> bool:
        return locked["v"]
    monkeypatch.setattr(bva, "_locked", _lk)
    _status(act_env["fb"])
    await bvc.scan_entity(E, 1)
    d = await _one()
    assert d["status"] == "open" and act_env["pushed"] == [] and d.get("due_at") is not None
    locked["v"] = False
    await _sweep_after(monkeypatch, hours=2)
    d = await _one()
    assert d["status"] == "asked" and [u for u, _t in act_env["pushed"]] == [21]


async def test_Y3_被拦着的时候不占当天问人的名额(act_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    used = {"n": 0}

    async def _quota(eid: Any) -> bool:
        used["n"] += 1
        return True

    async def _gov(eid: Any, key: str) -> tuple[bool, str]:
        return False, "这一类自动操作已暂停"
    monkeypatch.setattr(bva, "_quota_ok", _quota)
    monkeypatch.setattr(bva, "gov_begin", _gov)
    _status(act_env["fb"])
    await bvc.scan_entity(E, 1)
    for h in (2, 4, 6):
        await _sweep_after(monkeypatch, hours=h)
    assert used["n"] == 0                                                # 先问熔断、再占名额：暂停几天也不会把名额耗光
