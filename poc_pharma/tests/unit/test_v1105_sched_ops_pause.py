"""运维暂停清单：sched:ops_paused 里的任务到点不执行；读不到照常执行。"""
from __future__ import annotations

from typing import Any

import pytest

from poc_pharma.shared import scheduler_base as sb


class _R:
    def __init__(self, ids: set[str] | None, boom: bool = False) -> None:
        self.ids, self.boom = ids or set(), boom

    async def smembers(self, k: str) -> set[str]:
        if self.boom:
            raise ConnectionError("down")
        assert k == sb.OPS_PAUSED_KEY
        return set(self.ids)


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sb._PAUSED_CACHE, "ts", 0.0)
    monkeypatch.setitem(sb._PAUSED_CACHE, "ids", frozenset())


def _use(monkeypatch: pytest.MonkeyPatch, r: Any) -> None:
    from poc_pharma.shared import webauth

    async def _g():
        return r
    monkeypatch.setattr(webauth, "_get_redis", _g)


async def test_paused_job_does_not_run(monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, _R({"cockpit_weekly_report"}))
    ran: list[str] = []

    async def task() -> None:
        ran.append("x")
    s = sb.AgentScheduler("测试")
    w = s._wrap_task(task, "cockpit_weekly_report", "周报")
    await w()
    assert ran == [] and s._job_log[-1]["status"] == "paused"
    w2 = s._wrap_task(task, "cockpit_sync_business_ledgers", "台账同步")
    await w2()
    assert ran == ["x"], "不在清单里的照常执行"


async def test_redis_down_runs_normally(monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, _R(None, boom=True))
    assert await sb.ops_paused("cockpit_weekly_report") is False


async def test_empty_list_runs_normally(monkeypatch: pytest.MonkeyPatch) -> None:
    _use(monkeypatch, _R(set()))
    assert await sb.ops_paused("client_daily_summary") is False


async def test_lockdown_pauses_all_but_maintenance(monkeypatch: pytest.MonkeyPatch) -> None:
    """紧急锁定期间：所有定时任务暂停（日报、流程巡检、健康广播、提醒类都不再往外发），只留两项纯维护。"""
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)          # 单租户客户机
    _use(monkeypatch, _R(set()))
    from poc_pharma.shared import lockdown

    async def _locked(job: str) -> bool:
        return True
    monkeypatch.setattr(lockdown, "background_paused", _locked)
    ran: list[str] = []

    def mk(name: str):
        async def t() -> None:
            ran.append(name)
        return t
    s = sb.AgentScheduler("测试")
    for jid in ("orchestrator_daily_summary", "orchestrator_flow_patrol", "orchestrator_health_patrol",
                "cockpit_monitor_scan", "cockpit_history_retention"):
        await s._wrap_task(mk(jid), jid, jid)()
    assert ran == ["cockpit_monitor_scan", "cockpit_history_retention"]


async def test_终审_中央多租户_锁定不走全局暂停_不波及所有托管企业(monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    """中央多租户时调度器替所有托管企业跑，home_locked()（中央自家那把锁）一停就是全部企业一起停→ 多租户下这道全局暂停不走（
    已知限制：托管企业锁定不暂停定时任务）；单租户客户机照旧暂停。"""
    _use(monkeypatch, _R(set()))
    from poc_pharma.shared import hosting, lockdown, tenant
    asked: list[str] = []

    async def _hl() -> bool:
        asked.append("home_locked")
        return True
    monkeypatch.setattr(lockdown, "home_locked", _hl)
    ran: list[str] = []

    async def t() -> None:
        ran.append("x")
    s = sb.AgentScheduler("测试")
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    tenant.reset_cache()
    assert hosting.is_hosted()
    await s._wrap_task(t, "orchestrator_daily_summary", "日报")()
    assert ran == ["x"] and asked == [], "多租户：不看中央自家那把锁、照常执行"
    # 单租户（客户机钉了企业号）：锁着照旧暂停
    monkeypatch.setenv("INSTANCE_ENTERPRISE_ID", "1")
    tenant.reset_cache()
    assert not hosting.is_hosted()
    await s._wrap_task(t, "orchestrator_daily_summary", "日报")()
    assert ran == ["x"] and asked == ["home_locked"] and s._job_log[-1]["status"] == "paused"
    tenant.reset_cache()


async def test_staff_watch_inherits_legacy_monitor_alerts(monkeypatch: pytest.MonkeyPatch) -> None:
    """升级前开着员工行为告警（FF_MONITOR_ALERTS）的老客户：老板没在安全值守页表过态 → 照常收到。"""
    from poc_pharma.shared import argus, runtime_flags

    class _H:
        def __init__(self, raw):
            self.raw = raw

        async def hgetall(self, k):
            return dict(self.raw)
    ctx = argus.Ctx(eid=None, sfx="", multi=False, instance=True, now=0.0, r=_H({}))
    monkeypatch.setattr(runtime_flags, "is_on", lambda n: n == "FF_MONITOR_ALERTS")
    assert (await argus.get_settings(ctx))["staff_watch"] == "1"
    ctx2 = argus.Ctx(eid=None, sfx="", multi=False, instance=True, now=0.0, r=_H({"staff_watch": "0"}))
    assert (await argus.get_settings(ctx2))["staff_watch"] == "0", "老板明确关了就是关"
    monkeypatch.setattr(runtime_flags, "is_on", lambda n: False)
    assert (await argus.get_settings(ctx))["staff_watch"] == "0", "原来没开 → 照默认关"
