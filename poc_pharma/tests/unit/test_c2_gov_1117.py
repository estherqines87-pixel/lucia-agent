# ruff: noqa: N802
"""信息不一致的自动动作接上 C6 动作风险登记表 + AI 工作日志。

- 自动问负责人 / 生成待办 / 备请客户确认草稿 / 追凭证之前问 `action_risk.begin`：企业把这类动作调严成要审批、熔断暂停、
  紧急锁定、判不了 → 不自动做，照实写进这条的处理记录；
- 做了就记一条 AI 工作日志（key = ask_owner / chase_evidence·安全值守与每周价值报告按它数）。
"""
from __future__ import annotations

import pytest

from poc_pharma.shared import biz_store
from poc_pharma.shared import bizview_actions as bva
from poc_pharma.shared import bizview_conflicts as bvc
from poc_pharma.tests.unit._c2_fakes import fake_bv as fake_bv  # noqa: PLC0414 - 夹具按名字注入
from poc_pharma.tests.unit.test_c2_bizview_actions import E, _one, _status
from poc_pharma.tests.unit.test_c2_bizview_actions import env as env  # noqa: PLC0414

_REAL_BEGIN = bva.gov_begin


@pytest.fixture
def real_gov(env, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict]]:
    """走真的 action_risk.begin（紧急锁定换成「没锁」免得连库）；工作日志记到列表里。"""
    from poc_pharma.shared import auto_breaker

    async def _unlocked(eid):
        return False
    monkeypatch.setattr(auto_breaker, "_locked", _unlocked)
    monkeypatch.setattr(bva, "gov_begin", _REAL_BEGIN)
    logs: list[tuple[str, dict]] = []

    async def _log(eid, key, **kw):
        logs.append((key, kw))
    monkeypatch.setattr(bva, "gov_log", _log)
    return logs


async def test_平台默认_问负责人照常自动_记一条工作日志(env, real_gov):
    _status(env["fb"])
    await bvc.scan_entity(E, 1)
    d = await _one()
    assert d["status"] == "asked" and [u for u, _t in env["pushed"]] == [21]
    [(key, kw)] = real_gov
    assert key == "ask_owner" and kw["owner_uid"] == 21 and kw["ok"] is True
    assert "滨江改造项目" in kw["summary"] and "已验收" not in kw["summary"]      # 摘要不放各来源的原话
    assert kw["basis"].startswith("平台规则")


async def test_企业把问负责人调成要审批_就不自动问_处理记录里写明(env, real_gov, monkeypatch):
    from poc_pharma.shared import governance
    monkeypatch.setattr(governance, "risk_overrides", lambda eid: {"ask_owner": "high"})
    _status(env["fb"])
    r = await bvc.scan_entity(E, 1)
    d = await _one()
    assert env["pushed"] == [] and real_gov == []
    assert d["status"] != "asked"
    hist = " ".join(str(h) for h in (d["data"].get("history") or []))
    assert "没有自动去问" in hist and "审批" in hist
    assert await biz_store.store().list(bva.TODO, E, limit=5) == []
    assert r is not None


async def test_判不了_宁可不自动做(env, monkeypatch):
    async def _boom(eid, key):
        raise RuntimeError("x")
    from poc_pharma.shared import action_risk
    monkeypatch.setattr(bva, "gov_begin", _REAL_BEGIN)
    monkeypatch.setattr(action_risk, "begin", _boom)
    _status(env["fb"])
    await bvc.scan_entity(E, 1)
    assert env["pushed"] == []
