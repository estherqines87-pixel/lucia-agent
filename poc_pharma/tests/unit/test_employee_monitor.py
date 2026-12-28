"""员工行为监控板（第6条）测试 —— Phase 1+2+3。

覆盖：按人×事件聚合 + 计数分级升档 + 申诉(已核实/新事件再浮现) + 高危告警(去重/FF 关跳过)
+ 正向活跃度(FF 关 no-op) + 无归因系统事件不冤枉人 + 看板端点 token 闸。
价格红线正交：监控只存事件元数据，断言返回体无任何价格字段。
"""
from __future__ import annotations

import datetime as dt
import json

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from poc_pharma import dashboard_api
from poc_pharma.dashboard_api import router
from poc_pharma.shared import employee_monitor as em
from poc_pharma.shared.operator_context import current_operator

NOW = dt.datetime(2026, 6, 15, 10, 0)


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    """每个用例隔离：重置建表标志 + 清掉相关开关 + 清空 operator（防别的用例 contextvar 泄漏）。"""
    em._acks_ready = False
    for k in ("FF_ACTIVITY_LOG", "FF_MONITOR_ALERTS", "FEISHU_ONCALL_WEBHOOK", "DASHBOARD_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    tok = current_operator.set("")
    try:
        yield
    finally:
        current_operator.reset(tok)


class FakeConn:
    """按 SQL 关键字回种子行的假连接（不连真库）。"""

    def __init__(self, risk=None, acks=None, activity=None, alerted=None):
        self.risk = risk or []
        self.acks = acks or []
        self.activity = activity or []
        self.alerted = alerted
        self.executed: list[str] = []
        self.alert_checks = 0
        self.inserts: list[tuple] = []

    async def execute(self, sql, *args):
        self.executed.append(sql)
        if "INSERT INTO monitor_acks" in sql:
            self.inserts.append(args)

    async def fetch(self, sql, *args):
        if "monitor_acks" in sql:
            return self.acks
        if "active_days" in sql:
            return self.activity
        if "ANY(" in sql:
            return self.risk
        raise AssertionError(f"意外 fetch: {sql}")

    async def fetchrow(self, sql, *args):
        if "monitor_alerted" in sql:
            self.alert_checks += 1
            return self.alerted
        raise AssertionError(f"意外 fetchrow: {sql}")


# ── _escalate 分级 ──
def test_分级_按次数升档():
    assert em._escalate("low", 1) == "low"
    assert em._escalate("low", 5) == "medium"      # >= ESCALATE_MED
    assert em._escalate("low", 10) == "high"       # >= ESCALATE_HIGH
    assert em._escalate("high", 1) == "high"       # 基础高，次数低也是高
    assert em._escalate("medium", 12) == "high"    # 次数把中升成高


# ── Phase1 聚合 ──
async def test_聚合_按人按事件_计数与分级():
    risk = [
        {"op": "ou_w", "event": "rbac_denied", "cnt": 3, "last_ts": NOW},
        {"op": "ou_w", "event": "risk_block", "cnt": 1, "last_ts": NOW},
        {"op": "", "event": "rx_price_filtered", "cnt": 2, "last_ts": NOW},  # 系统/无归因
    ]
    board = await em.aggregate(FakeConn(risk=risk), days=7)
    people = {p["open_id"]: p for p in board["people"]}
    assert "ou_w" in people and "" not in people          # 空 op 不归到员工头上
    w = people["ou_w"]
    assert w["risk_total"] == 4
    assert w["max_severity"] == "medium"                  # risk_block 基础中；rbac 3 次仍轻
    assert len(board["unattributed"]) == 1                # rx_price_filtered 进无归因
    assert board["category_totals"]["越权尝试"] == 3
    assert board["summary"]["risk_events_total"] == 6


async def test_聚合_高危计入open_alerts():
    risk = [{"op": "ou_a", "event": "rbac_denied", "cnt": 12, "last_ts": NOW}]
    board = await em.aggregate(FakeConn(risk=risk))
    p = board["people"][0]
    assert p["findings"][0]["severity"] == "high"         # 12 次升到重
    assert p["open_alerts"] == 1
    assert p["max_severity_label"] == "重"


# ── Phase2 申诉 ──
async def test_申诉_核实后静默_新事件再浮现():
    risk = [{"op": "ou_a", "event": "rx_price_filtered", "cnt": 1, "last_ts": NOW}]
    acked = [{"operator": "ou_a", "event": "rx_price_filtered",
              "acked_at": NOW + dt.timedelta(hours=1)}]   # 核实晚于最近事件 → 已核实
    board = await em.aggregate(FakeConn(risk=risk, acks=acked))
    p = board["people"][0]
    assert p["findings"][0]["acked"] is True
    assert p["max_severity"] == "low" and p["open_alerts"] == 0  # 已核实不计入

    old = [{"operator": "ou_a", "event": "rx_price_filtered",
            "acked_at": NOW - dt.timedelta(days=1)}]       # 核实早于最近事件 → 再浮现
    board2 = await em.aggregate(FakeConn(risk=risk, acks=old))
    p2 = board2["people"][0]
    assert p2["findings"][0]["acked"] is False
    assert p2["open_alerts"] == 1


async def test_acknowledge_写库():
    conn = FakeConn()
    r = await em.acknowledge(conn, "ou_a", "risk_block", by="boss", note="正当问询")
    assert r["ok"] is True
    assert conn.inserts and conn.inserts[0][0] == "ou_a"


async def test_acknowledge_缺参数报错():
    assert "error" in await em.acknowledge(FakeConn(), "", "risk_block")
    assert "error" in await em.acknowledge(FakeConn(), "ou_a", "")


# ── Phase2 告警 ──
async def test_告警_FF关跳过(monkeypatch):
    res = await em.scan_and_alert(FakeConn(), days=7)
    assert res["alerted"] == 0 and "skipped" in res


async def test_告警_高危未核实触发且去重(monkeypatch):
    monkeypatch.setenv("FF_MONITOR_ALERTS", "1")              # FEISHU_ONCALL_WEBHOOK 未配→notify 返 False 不联网
    risk = [{"op": "ou_h", "event": "rx_price_filtered", "cnt": 1, "last_ts": NOW}]
    conn = FakeConn(risk=risk, alerted=None)                 # 未告过警
    res = await em.scan_and_alert(conn, days=7)
    assert res["alerted"] == 1 and conn.alert_checks == 1

    conn2 = FakeConn(risk=risk, alerted={"x": 1})            # 已告过警 → 去重不再告
    res2 = await em.scan_and_alert(conn2, days=7)
    assert res2["alerted"] == 0


# ── Phase3 正向活跃度 ──
async def test_聚合_合并正向活跃度():
    activity = [{"op": "ou_a", "cnt": 42, "active_days": 5}]
    board = await em.aggregate(FakeConn(activity=activity))
    p = board["people"][0]
    assert p["activity_count"] == 42 and p["active_days"] == 5
    assert board["activity_enabled"] is False                # FF 默认关


def test_record_activity_FF关_noop(monkeypatch):
    calls = []
    monkeypatch.setattr(em, "log_decision", lambda *a, **k: calls.append(a))
    em.record_activity("generate_quotation")
    assert calls == []


def test_record_activity_FF开有operator_记一笔(monkeypatch):
    monkeypatch.setenv("FF_ACTIVITY_LOG", "1")
    calls = []
    monkeypatch.setattr(em, "log_decision", lambda *a, **k: calls.append(a))
    tok = current_operator.set("ou_z")
    try:
        em.record_activity("generate_quotation")
    finally:
        current_operator.reset(tok)
    assert calls and calls[0][0] == em.ACTIVITY_EVENT


def test_record_activity_FF开无operator_不记(monkeypatch):
    monkeypatch.setenv("FF_ACTIVITY_LOG", "1")
    calls = []
    monkeypatch.setattr(em, "log_decision", lambda *a, **k: calls.append(a))
    em.record_activity("generate_quotation")                 # 无 operator(系统/定时)
    assert calls == []


# ── 价格红线正交：返回体绝无价格字段 ──
async def test_价格红线_看板无价格字段():
    risk = [{"op": "ou_w", "event": "rx_price_filtered", "cnt": 1, "last_ts": NOW}]
    board = await em.aggregate(FakeConn(risk=risk))
    blob = json.dumps(board, ensure_ascii=False).lower()
    # 查价格字段名/数值泄漏（看板说明文案里"不含任何价格"那句正当含"价格"二字，不算泄漏）
    for banned in ("factory_price", "wholesale_price", "retail_price",
                   "vip_price", "agreed_price", "unit_price", "applicable_price"):
        assert banned not in blob, f"监控看板泄漏价格相关字段: {banned}"


# ── 展示名：用白名单，不调通讯录 ──
def test_展示名_无登记则脱敏open_id():
    assert em._display("ou_abcd1234").startswith("员工…")
    assert em._display("ou_abcd1234").endswith("1234")


def test_展示名_白名单优先(monkeypatch):
    from poc_pharma.shared import rbac
    monkeypatch.setitem(rbac._MEMBER_NAMES, "ou_x", "Aria")
    assert em._display("ou_x") == "Aria"


# ── 看板端点：token 闸 ──
@pytest.fixture
def api_app():
    app = FastAPI()
    app.include_router(router)
    return app


async def test_端点_未登录_401(api_app):
    # P1-b：换真鉴权后，没会话 + 没有效旧 token → 401（未登录）
    transport = ASGITransport(app=api_app)
    async with AsyncClient(transport=transport, base_url="http://t") as ac:
        resp = await ac.get("/api/dashboard/employee-monitor",
                            headers={"X-Dashboard-Token": "x"})
    assert resp.status_code == 401


def _boss_session(monkeypatch):
    """旧共享口令 DASHBOARD_TOKEN 分支已删——端点用例改走真会话（boss）。"""
    async def fake_get_session(tok):
        return {"account": "boss@x", "role": "boss", "name": "老板"} if tok == "TOK-boss" else None
    monkeypatch.setattr(dashboard_api.webauth, "get_session", fake_get_session)
    return {"X-Session-Token": "TOK-boss"}


async def test_端点_对token返回看板(api_app, monkeypatch):
    hdr = _boss_session(monkeypatch)
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_conn(dsn=None):
        yield FakeConn(risk=[{"op": "ou_w", "event": "rbac_denied", "cnt": 2, "last_ts": NOW}])

    monkeypatch.setattr(dashboard_api.db_client, "get_connection", fake_conn)
    transport = ASGITransport(app=api_app)
    async with AsyncClient(transport=transport, base_url="http://t") as ac:
        resp = await ac.get("/api/dashboard/employee-monitor?days=7", headers=hdr)
    assert resp.status_code == 200
    body = resp.json()
    assert body["people"][0]["open_id"] == "ou_w"
    assert body["window_days"] == 7


async def test_端点_权限花名册(api_app, monkeypatch, tmp_path):
    hdr = _boss_session(monkeypatch)
    monkeypatch.setenv("RBAC_WHITELIST_FILE", str(tmp_path / "wl.json"))
    from poc_pharma.shared import rbac, rbac_admin
    rbac._ADMIN_ROLES.clear()
    rbac._MEMBER_NAMES.clear()
    rbac_admin.set_role("ou_a", "sales", name="Aria")
    transport = ASGITransport(app=api_app)
    try:
        async with AsyncClient(transport=transport, base_url="http://t") as ac:
            resp = await ac.get("/api/dashboard/roster", headers=hdr)
        assert resp.status_code == 200
        body = resp.json()
        assert "roles" in body and "roster" in body
        row = {r["open_id"]: r for r in body["roster"]}["ou_a"]
        assert row["name"] == "Aria" and row["role"] == "sales" and row["source"] == "dashboard"
    finally:
        rbac._ADMIN_ROLES.clear()
        rbac._MEMBER_NAMES.clear()
