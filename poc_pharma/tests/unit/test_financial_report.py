"""财务报表：营收/回款/客单价算式 + 价格红线(只单据级金额·无任何单价字段)。"""
from __future__ import annotations

from contextlib import asynccontextmanager

from poc_pharma.agents.cockpit.capabilities.financial_report import generate_financial_report


class FakeConn:
    def __init__(self, *, fetchrow=None, fetch_seq=None):
        self._fetchrow = fetchrow
        self._fetch_seq = list(fetch_seq or [])

    async def fetchrow(self, sql, *a):
        return self._fetchrow

    async def fetch(self, sql, *a):
        return self._fetch_seq.pop(0) if self._fetch_seq else []


def _patch(monkeypatch, conn):
    @asynccontextmanager
    async def fake():
        yield conn
    # financial_report 是 `from db_client import get_connection`(直接引入)→ patch 它模块里的名字
    import poc_pharma.agents.cockpit.capabilities.financial_report as fr
    monkeypatch.setattr(fr, "get_connection", fake)


async def test_财务概览_算式(monkeypatch) -> None:
    ov = {"cnt": 10, "revenue": 100000, "collected": 60000, "outstanding": 40000}
    months = [{"m": "2026-05", "cnt": 6, "rev": 60000}, {"m": "2026-06", "cnt": 4, "rev": 40000}]
    sales = [{"sp": "王晓明", "cnt": 7, "rev": 70000}]
    custs = [{"nm": "示例连锁药店B", "cnt": 5, "rev": 52000}]
    _patch(monkeypatch, FakeConn(fetchrow=ov, fetch_seq=[months, sales, custs]))
    r = await generate_financial_report(180)
    assert r["orders"] == 10 and r["revenue"] == 100000
    assert r["avg_order"] == 10000.0                 # 100000/10
    assert r["collection_rate"] == 0.6               # 60000/100000
    assert len(r["monthly"]) == 2 and r["top_sales"][0]["name"] == "王晓明"
    assert r["top_customers"][0]["revenue"] == 52000


async def test_价格红线_报表无任何单价字段(monkeypatch) -> None:
    ov = {"cnt": 5, "revenue": 50000, "collected": 50000, "outstanding": 0}
    _patch(monkeypatch, FakeConn(fetchrow=ov, fetch_seq=[[], [], []]))
    r = await generate_financial_report(90)
    blob = str(r)
    # 只有单据级聚合，绝无任何"单价"字段（note 里"不含单价"的说明文字不算泄漏）
    for bad in ("factory_price", "retail_price", "wholesale_price", "vip_price", "unit_price"):
        assert bad not in blob


async def test_零订单_不崩(monkeypatch) -> None:
    ov = {"cnt": 0, "revenue": 0, "collected": 0, "outstanding": 0}
    _patch(monkeypatch, FakeConn(fetchrow=ov, fetch_seq=[[], [], []]))
    r = await generate_financial_report(30)
    assert r["orders"] == 0 and r["avg_order"] == 0.0 and r["collection_rate"] == 0.0


def test_财务工具已挂cockpit_并归RBAC() -> None:
    from poc_pharma.agents.cockpit.tool_runner import COCKPIT_TOOLS, TOOL_DISPATCH
    from poc_pharma.shared import rbac
    assert "generate_financial_report" in {t["name"] for t in COCKPIT_TOOLS}
    assert "generate_financial_report" in TOOL_DISPATCH
    assert "generate_financial_report" in rbac.ROLE_TOOLS["manager"]   # boss/manager 可见
    assert "generate_financial_report" not in rbac.ROLE_TOOLS["sales"]  # 销售看不到财务
