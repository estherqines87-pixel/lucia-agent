# ruff: noqa: N802
"""经理也能改经营提醒的阈值：改动留痕（谁 / 哪几项 / 从多少到多少）并点名告诉老板。

- 老板、经理能改；员工 / 没角色不能；接口依赖是「老板 + 经理」；
- 留痕：阈值文档里留最近 30 次（界面「改动记录」）+ audit_log 事件 `insight_cfg_set` 带改动人与前后值；没有实际变化不记；
- 通知：经理改的 → 只点名给老板（不给经理自己、不进群）；老板自己改的不通知；通知送不到不影响保存；
- 平台上下限照旧（经理也只能在范围里调）。
"""
from __future__ import annotations

import inspect
from typing import Any

import pytest

from poc_pharma.shared import biz_store, insights
from poc_pharma.shared import insights_core as core

BOSS = {"user_id": 1, "enterprise_id": 7, "role": "boss", "name": "王总"}
MGR = {"user_id": 5, "enterprise_id": 7, "role": "manager", "name": "李经理"}


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Any:
    biz_store.use_memory()
    st: dict[str, Any] = {"sent": [], "audit": [], "bosses": [1, 2], "deliver": True}

    async def _bosses(eid: Any) -> list[int]:
        return list(st["bosses"])
    monkeypatch.setattr(insights, "_boss_uids", _bosses)
    import poc_pharma.shared.secretary_outbox as so

    async def _notify(text: str, from_agent: str = "team", eid: Any = None, **kw: Any) -> bool:
        st["sent"].append((text, kw.get("to_uid"), eid))
        return bool(st["deliver"])
    monkeypatch.setattr(so, "notify_secretary", _notify)
    monkeypatch.setattr(insights, "_audit", lambda event, **kw: st["audit"].append((event, kw)))
    yield st
    biz_store.use_postgres()


async def test_经理能改_夹到平台范围_员工不能(env: Any) -> None:
    c = await insights.set_cfg(7, MGR, {"margin_drop_pts": 50, "silent_factor": 3, "hack": 1})
    assert c["margin_drop_pts"] == core.PARAMS["margin_drop_pts"][2] and c["silent_factor"] == 3.0   # 经理也只能在范围里调
    assert (await insights.get_cfg(7))["silent_factor"] == 3.0
    for role in ("staff", "", "viewer"):
        with pytest.raises(PermissionError):
            await insights.set_cfg(7, {"user_id": 9, "role": role}, {"silent_factor": 2.5})
    assert (await insights.get_cfg(7))["silent_factor"] == 3.0
    assert insights.can_edit_cfg(BOSS) and insights.can_edit_cfg(MGR) and not insights.can_edit_cfg({"role": "staff"})


async def test_经理改了_留痕_只点名告诉老板(env: Any) -> None:
    d0 = core.defaults()
    await insights.set_cfg(7, MGR, {"silent_factor": 3, "cooldown_days": 10})
    assert [uid for _t, uid, _e in env["sent"]] == [1, 2] and all(e == 7 for _t, _u, e in env["sent"])   # 只给老板·不给经理自己
    text = env["sent"][0][0]
    assert "李经理（经理）" in text and core.PARAMS["silent_factor"][3] in text and core.PARAMS["cooldown_days"][3] in text
    assert f"{insights._num_text(d0['silent_factor'])} → 3" in text and "改回来" in text
    log = await insights.cfg_log(7)
    assert len(log) == 1 and log[0]["by"] == "李经理" and log[0]["role"] == "manager"
    assert {c["name"]: (c["from"], c["to"]) for c in log[0]["changes"]} == {
        core.PARAMS["silent_factor"][3]: (d0["silent_factor"], 3.0), core.PARAMS["cooldown_days"][3]: (d0["cooldown_days"], 10)}
    ev, kw = next(x for x in env["audit"] if x[0] == "insight_cfg_set")
    assert kw["by_uid"] == 5 and kw["role"] == "manager" and kw["eid"] == 7
    assert {c["key"] for c in kw["changes"]} == {"silent_factor", "cooldown_days"}


async def test_老板自己改_留痕但不通知_没变化不记(env: Any) -> None:
    await insights.set_cfg(7, BOSS, {"silent_factor": 3})
    assert env["sent"] == [] and len(await insights.cfg_log(7)) == 1
    await insights.set_cfg(7, MGR, {"silent_factor": 3})            # 和现值一样：没有变化 → 不记、不通知
    assert env["sent"] == [] and len(await insights.cfg_log(7)) == 1
    await insights.set_cfg(7, MGR, {"silent_factor": None})         # 回默认 = 有变化
    assert len(env["sent"]) == 2 and (await insights.cfg_log(7))[0]["by"] == "李经理"   # 新的在前


async def test_通知送不到_照样保存_留一条没送到的痕(env: Any) -> None:
    env["deliver"] = False
    c = await insights.set_cfg(7, MGR, {"silent_factor": 3})
    assert c["silent_factor"] == 3.0 and len(await insights.cfg_log(7)) == 1
    assert any(e == "insight_cfg_notify_failed" for e, _k in env["audit"])
    env["bosses"] = []                                               # 读不到老板名单同理
    await insights.set_cfg(7, MGR, {"silent_factor": 2.5})
    assert sum(1 for e, _k in env["audit"] if e == "insight_cfg_notify_failed") == 2


async def test_改动记录只留最近30次(env: Any) -> None:
    for i in range(insights.CFG_LOG_MAX + 5):
        await insights.set_cfg(7, BOSS, {"cooldown_days": 5 + (i % 2)})
    from poc_pharma.shared import biz_store as bs
    doc = (await bs.store().list(insights.CFG_KIND, 7, limit=1))[0]
    assert len(doc["data"]["log"]) == insights.CFG_LOG_MAX
    assert len(await insights.cfg_log(7, limit=100)) == insights.CFG_LOG_MAX and len(await insights.cfg_log(7)) == 10


def test_接口_改阈值依赖老板加经理_带改动记录() -> None:
    from poc_pharma import insights_api
    src = inspect.getsource(insights_api.insights_config_set)
    assert "Depends(_biz_viewer)" in src and "_boss_only" not in src and "insights.set_cfg(" in src
    assert '"can_edit": insights.can_edit_cfg(user)' in inspect.getsource(insights_api.insights_config)
    assert '"can_edit_cfg": insights.can_edit_cfg(user)' in inspect.getsource(insights_api.insights_overview)
    assert "cfg_log" in inspect.getsource(insights_api.insights_config)
