"""自动化流程试跑。

锁住：① 用流程引擎**真的模板和判定函数**跑假单子；② 一行真数据都不写（写语句直接抛错·没碰真连接）；③ 假单子缺哪样就停在哪一步并说等什么；
④ 人工步可选「当作已确认」或「停下」；⑤ 每一步列出会做的事（不做）；⑥ 没登记的动作试跑拒绝（插件沙箱底子）；⑦ 记演练记录；⑧ 权限。"""
from __future__ import annotations

import inspect
from typing import Any

import pytest

from poc_pharma.shared import drill_runs, flow_engine, flow_trial


@pytest.fixture(autouse=True)
def _no_real_db(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom() -> Any:
        raise AssertionError("试跑不许碰真数据库")
    monkeypatch.setattr("poc_pharma.db.db_client.get_connection", _boom)
    monkeypatch.setattr(flow_engine, "get_connection", _boom)


async def test_假单子齐了_新客户开发一路走完() -> None:
    tpl = flow_engine.load_template("new_customer")
    r = await flow_trial.run("new_customer", eid=1, by="boss")
    assert r["done"] and r["writes"] == 0 and len(r["steps"]) == len(tpl["steps"])
    autos = [s for s in r["steps"] if s["check"] == "auto"]
    assert autos and all(s["status"] == "auto_ok" for s in autos) and r["queries"] == len(autos)
    assert all("推进流程进度（试跑不写库）" in s["will_do"] for s in r["steps"])
    runs = await drill_runs.list_runs(1, "flow")
    assert runs[0]["status"] == "passed" and runs[0]["summary"]["template"] == "new_customer"


async def test_缺协议_停在那一步_说等什么() -> None:
    r = await flow_trial.run("new_customer", {"customer_agreement": False}, eid=1)
    last = r["steps"][-1]
    assert not r["done"] and last["status"] == "auto_wait" and "协议" in last["evidence"]
    assert (await drill_runs.list_runs(1, "flow"))[0]["status"] == "partial"


async def test_人工步_可选停下() -> None:
    r = await flow_trial.run("market_research", confirm_manual=False, eid=1)
    assert r["stopped_at"] == 1 and r["steps"][0]["status"] == "manual_wait"
    r2 = await flow_trial.run("market_research", eid=1)
    assert r2["done"] and all(s["status"] == "manual_ok" for s in r2["steps"])
    assert any("天没动会提醒老板" in w for w in r2["steps"][0]["will_do"])


async def test_写语句直接拦下() -> None:
    conn = flow_trial.TrialConn(flow_trial.facts_from(None))
    with pytest.raises(flow_trial.TrialError):
        await conn.execute("UPDATE flow_instances SET current_step=1")
    with pytest.raises(flow_trial.TrialError):
        await conn.fetchrow("DELETE FROM orders")


async def test_没登记的动作拒绝_没有模板404(monkeypatch: pytest.MonkeyPatch) -> None:
    real = flow_engine.load_template

    def _tpl(key: str) -> Any:
        t = real("new_customer")
        t["steps"][0]["actions"] = ["send_email_to_all"]
        return t
    monkeypatch.setattr(flow_engine, "load_template", _tpl)
    with pytest.raises(flow_trial.TrialError) as ei:
        await flow_trial.run("new_customer")
    assert "没登记的动作" in ei.value.message
    monkeypatch.setattr(flow_engine, "load_template", real)
    with pytest.raises(flow_trial.TrialError) as e2:
        await flow_trial.run("nope")
    assert e2.value.status == 404


def test_判定函数用的是引擎真的那份_权限() -> None:
    src = inspect.getsource(flow_trial.run)
    assert "flow_engine.CHECKERS" in src and "flow_engine.load_template" in src
    from poc_pharma import flow_trial_api as api
    assert "_biz_viewer" in inspect.getsource(api.flow_trial_run)
