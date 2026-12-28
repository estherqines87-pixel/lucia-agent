"""AI 同事月度表现报告：纠正识别（三语·不存原话）/ 按同事汇总 / 多租户诚实标空 / 私有化积分从中央拿 /月初推送去重 / 接口
只给老板经理 / 迁移三保险 / 价格红线正交。"""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import ai_report

ROOT = Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"


def test_纠正识别_三语_只认明确否定() -> None:
    yes = ("不对，是 300 箱", "错了", "你算错了吧", "你搞错了客户", "不是这样的", "That's wrong", "wrong, it was Monday",
           "You're wrong", "salah, bukan itu", "Tak betul")
    no = ("对", "好的谢谢", "不错", "这个对不对？", "我错了", "wrong number? 帮我查一下" * 30, "", "错题本整理一下",
          "you are right", "no problem", "Salam")
    for s in yes:
        assert ai_report.is_correction(s), s
    for s in no:
        assert not ai_report.is_correction(s), s


def test_月份工具() -> None:
    assert ai_report.month_of(date(2026, 1, 5)) == "2026-01"
    assert ai_report.prev_month("2026-01") == "2025-12" and ai_report.prev_month("2026-11") == "2026-10"
    assert ai_report.month_range("2026-12") == (date(2026, 12, 1), date(2027, 1, 1))
    for bad in ("2026-13", "26-01", "2026-1", "", None, "2026-00"):
        assert not ai_report.valid_month(bad)


class _Conn:
    def __init__(self, data: dict[str, list[dict]]) -> None:
        self.data = data
        self.exec: list[tuple[str, tuple]] = []

    async def fetch(self, sql: str, *a: Any) -> list[dict]:
        for key, rows in self.data.items():
            if key in sql:
                return rows
        return []

    async def execute(self, sql: str, *a: Any) -> str:
        self.exec.append((sql, a))
        return "INSERT 1"


def _patch_db(monkeypatch: pytest.MonkeyPatch, conn: _Conn) -> None:
    import poc_pharma.db.db_client as db_client

    @asynccontextmanager
    async def fake() -> Any:
        yield conn
    monkeypatch.setattr(db_client, "get_connection", fake)
    monkeypatch.setattr(ai_report, "_READY", True)


_DATA = {
    "FROM flywheel_signals": [
        {"agent": "sales", "quality": "ok", "c": 40, "b": 0}, {"agent": "sales", "quality": "retry", "c": 2, "b": 0},
        {"agent": "sales", "quality": "error", "c": 3, "b": 0}, {"agent": "cockpit", "quality": "blocked", "c": 1, "b": 1},
        {"agent": "unknown", "quality": "ok", "c": 5, "b": 0}],
    "FROM audit_log": [
        {"event": "approval_submitted", "agent": "sales", "c": 4},
        {"event": "reviewer_revised", "agent": "orchestrator", "c": 2}],
    "FROM ai_report_counters": [
        {"agent": "concierge", "metric": "handoff", "n": 6}, {"agent": "sales", "metric": "corrected", "n": 3}],
    "FROM vendor_usage": [
        {"agent": "sales", "p": 1200, "c": 50}, {"agent": "orchestrator", "p": 800, "c": 30},
        {"agent": "team_feed", "p": 20, "c": 4}],
}


async def test_单租户_按同事汇总(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    _patch_db(monkeypatch, _Conn(_DATA))
    rep = await ai_report.build(1, "2026-10")
    by = {r["agent"]: r for r in rep["agents"]}
    assert by["sales"]["done"] == 42 and by["sales"]["failed"] == 3 and by["sales"]["approvals"] == 4
    assert by["sales"]["corrected"] == 3 and by["sales"]["points"] == 1200 and by["sales"]["name"] == "Aria"
    assert by["concierge"]["handoff"] == 6 and by["concierge"]["name"] == "Ann"
    assert by["cockpit"]["blocked"] == 1 and by["orchestrator"]["reviewer_fixed"] == 2
    assert by["其它"]["done"] == 5 and by["其它"]["points"] == 20 and by["其它"]["name"] == "后台与其它"
    assert rep["totals"]["points"] == 2020 and rep["totals"]["done"] == 47 and rep["unavailable"] == []
    assert "Iris" not in {r["name"] for r in rep["agents"]}          # 全是 0 的同事不出现


async def test_多租户_匿名统计与留痕不分企业_诚实标统计不到(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)
    conn = _Conn(_DATA)
    _patch_db(monkeypatch, conn)
    rep = await ai_report.build(7, "2026-10")
    assert {"done", "approvals", "reviewer_fixed"} <= set(rep["unavailable"])
    assert rep["totals"]["done"] == 0 and rep["totals"]["points"] == 2020


async def test_私有化_积分总数从中央拿_按同事只给次数(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import commerce_client as cc
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    monkeypatch.setenv("SOUL_REMOTE_URL", "https://llm.example.test")
    _patch_db(monkeypatch, _Conn(_DATA))
    m = ai_report.month_of()
    first = date.fromisoformat(m + "-01")

    async def fake_call(method: str, path: str, **kw: Any) -> tuple[int, Any]:
        assert path == "/config/points"
        return 200, {"usage": {"daily": [{"day": first.isoformat(), "points": 900}, {"day": "2000-01-01", "points": 5}]}}
    monkeypatch.setattr(cc, "call", fake_call)
    rep = await ai_report.build(1, m)
    assert rep["totals"]["points"] == 900 and rep["per_agent_points"] is False
    assert all(r["points"] is None for r in rep["agents"])

    async def down(*a: Any, **k: Any) -> tuple[int, Any]:
        return 0, None
    monkeypatch.setattr(cc, "call", down)
    rep = await ai_report.build(1, m)
    assert rep["totals"]["points"] is None and "points_total" in rep["unavailable"]


async def test_纠正计数_只记次数不存原话(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _Conn({})
    _patch_db(monkeypatch, conn)
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    ai_report.note_user_turn("sales", "不对，客户叫张三丰，电话 13800000000", "dash:5:9:abc")
    ai_report.note_user_turn("sales", "好的", "dash:5:9:abc")
    import asyncio
    for _ in range(5):
        await asyncio.sleep(0)
    assert len(conn.exec) == 1
    sql, args = conn.exec[0]
    assert "INSERT INTO ai_report_counters" in sql and args[1:4] == (5, "sales", "corrected")
    assert "张三丰" not in repr(conn.exec) and "13800000000" not in repr(conn.exec)


async def test_关了开关就不计数(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _Conn({})
    _patch_db(monkeypatch, conn)
    monkeypatch.setattr(ai_report, "enabled_for", lambda eid: False)
    ai_report.note_user_turn("sales", "错了", "dash:5:9:abc")
    import asyncio
    for _ in range(5):
        await asyncio.sleep(0)
    assert conn.exec == []


def test_月初推送文案只有数字与积分口径() -> None:
    rep = {"month": "2026-10", "totals": {"done": 47, "handoff": 6, "approvals": 4, "corrected": 3, "reviewer_fixed": 2,
                                           "points": 2020}}
    s = ai_report.summary_text(rep)
    assert "办成 47 件" in s and "被纠正 5 次" in s and "2,020 积分" in s
    for bad in ("token", "Claude", "Opus", "$", "美元"):
        assert bad not in s
    assert "积分用量暂时统计不到" in ai_report.summary_text({**rep, "totals": {**rep["totals"], "points": None}})


async def test_月初推送_每企业每月只推一次(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import secretary_outbox, tenant
    sent: list = []

    class _R:
        def __init__(self) -> None:
            self.keys: set[str] = set()

        async def set(self, k: str, v: str, nx: bool = False, ex: int = 0) -> bool:
            if nx and k in self.keys:
                return False
            self.keys.add(k)
            return True
    r = _R()

    async def gr() -> _R:
        return r

    async def own() -> int:
        return 3

    async def fake_build(eid: int, m: str) -> dict:
        return {"month": m, "agents": [{"agent": "sales"}], "totals": {"done": 1, "points": 10}}

    async def notify(text: str, **kw: Any) -> bool:
        sent.append((text, kw))
        return True
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    monkeypatch.setattr(secretary_outbox, "_get_redis", gr)
    monkeypatch.setattr(secretary_outbox, "notify_secretary", notify)
    monkeypatch.setattr(tenant, "own_eid", own)
    monkeypatch.setattr(ai_report, "build", fake_build)
    monkeypatch.setattr(ai_report, "enabled_for", lambda eid: True)
    assert await ai_report.push_last_month(date(2026, 11, 1)) == 1
    assert await ai_report.push_last_month(date(2026, 11, 2)) == 0
    assert sent[0][1]["audience"] == "all" and sent[0][1]["eid"] == 3 and "2026-10" in sent[0][0]


async def test_接口_只给老板经理_月份校验_关了如实说(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from poc_pharma import ai_report_api
    src = (PKG / "ai_report_api.py").read_text(encoding="utf-8")
    assert "Depends(_biz_viewer)" in src
    with pytest.raises(HTTPException):
        await ai_report_api.ai_report_get("2026-13", {"enterprise_id": 1, "role": "boss"})
    monkeypatch.setattr(ai_report, "enabled_for", lambda eid: False)
    r = await ai_report_api.ai_report_get("2026-10", {"enterprise_id": 1, "role": "manager"})
    assert r["off"] is True and r["agents"] == []

    async def fake_build(eid: int, m: str) -> dict:
        return {"month": m, "enterprise_id": eid, "agents": [], "totals": {}, "unavailable": []}
    monkeypatch.setattr(ai_report, "enabled_for", lambda eid: True)
    monkeypatch.setattr(ai_report, "build", fake_build)
    r = await ai_report_api.ai_report_get("", {"enterprise_id": 1, "role": "manager"})
    assert "enterprise_id" not in r and r["can_toggle"] is False and r["month"] == ai_report.month_of()


def test_迁移三保险_同一份DDL() -> None:
    from poc_pharma.shared import ddl_guard
    mig = (PKG / "db" / "migrations" / ai_report.MIGRATION_FILE).read_text(encoding="utf-8")
    assert "@central-only" not in mig
    assert ddl_guard.split_statements(mig) == ddl_guard.split_statements(ai_report.DDL)
    assert ddl_guard.split_statements(ai_report.DDL)[0] in ddl_guard.split_statements(
        (PKG / "db" / "schema.sql").read_text(encoding="utf-8"))


def test_接点_对话咽喉与客服转真人() -> None:
    cm = (PKG / "shared" / "chat_memory.py").read_text(encoding="utf-8")
    assert "ai_report.note_user_turn(agent, user_text, chat_id)" in cm
    eg = (PKG / "agents" / "concierge" / "external_gate.py").read_text(encoding="utf-8")
    i = eg.index('verdict = await gate_verdict("handoff", session_id, once=once)')
    assert 'ai_report.note_handoff("concierge")' in eg[i:i + 600]       # 在「同一会话一小时一次」去重之后
    from poc_pharma.shared import runtime_flags
    assert ai_report.FLAG in runtime_flags.TOGGLEABLE and ai_report.FLAG in runtime_flags._DEFAULT_ON


def test_价格红线正交_报告不碰价格与产品() -> None:
    s = (PKG / "shared" / "ai_report.py").read_text(encoding="utf-8")
    for bad in ("FROM products", "FROM prices", "lookup_price", "customer_agreements", "unit_price"):
        assert bad not in s


def test_后端发到界面的月报文案都有英文马来语() -> None:
    import json
    import re

    from poc_pharma import ai_report_api

    def keys(name: str) -> set[str]:
        out: set[str] = set()
        for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*"', (ROOT / "frontend" / "src" / name).read_text(encoding="utf-8")):
            try:
                out.add(json.loads(m.group(1)))
            except ValueError:
                pass
        return out
    en, ms = keys("i18n_en.ts"), keys("i18n_ms.ts")
    texts = list(ai_report_api.MSG.values()) + ["后台与其它", ai_report.NOTE]
    miss = [x for x in texts if x not in en or x not in ms]
    assert not miss, miss
