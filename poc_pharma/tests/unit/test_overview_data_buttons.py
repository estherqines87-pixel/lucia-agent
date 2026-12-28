"""经营概览「明细 / Top 客户 / 导出」改直读。

锁住：①三个按钮不再把一句话丢给 AI；②近期订单接口只出单据级字段、无单价、租户 fail-closed、条数封顶；
③「销售排行」金额读后端真实字段 revenue（原读 amount → 真实客户恒 ¥0）。
"""
from __future__ import annotations

import contextlib
import datetime as dt
import pathlib
from typing import Any

import pytest

from poc_pharma import dashboard_api
from poc_pharma.shared import tenant

ROOT = pathlib.Path(__file__).resolve().parents[3]
APP = (ROOT / "frontend" / "src" / "LiquidApp.tsx").read_text(encoding="utf-8")


class _Conn:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows, self.sql, self.args = rows, "", ()

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        self.sql, self.args = sql, args
        return self.rows


def _patch_db(monkeypatch: pytest.MonkeyPatch, conn: _Conn) -> None:
    @contextlib.asynccontextmanager
    async def _gc():  # type: ignore[no-untyped-def]
        yield conn
    monkeypatch.setattr(dashboard_api.db_client, "get_connection", _gc)


_ROW = {"order_id": 7, "customer_name": "康泰连锁", "total_amount": 12345.5, "status": "paid",
        "order_date": dt.datetime(2026, 10, 11, 9, 30), "sales_person": "李娜"}


async def test_recent_orders_single_tenant_shape(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: False)
    conn = _Conn([_ROW])
    _patch_db(monkeypatch, conn)
    r = await dashboard_api.recent_orders(days=30, limit=1000, user={"enterprise_id": 3})
    assert r["orders"] == [{"order_id": 7, "customer": "康泰连锁", "amount": 12345.5, "status": "paid",
                            "date": "2026-10-11 09:30", "sales": "李娜"}]
    assert r["capped"] is False and r["days"] == 30
    assert "enterprise_id" not in conn.sql            # 单租户：查询不带企业过滤（零改动口径）
    assert conn.args == (30, 1000)
    low = conn.sql.lower()
    assert "price" not in low and "agreement" not in low   # 价格红线正交：不碰价格表、无单价列


async def test_recent_orders_multi_tenant_fail_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: True)
    conn = _Conn([])
    _patch_db(monkeypatch, conn)
    await dashboard_api.recent_orders(days=30, limit=10, user={"enterprise_id": None})
    assert " AND FALSE" in conn.sql
    await dashboard_api.recent_orders(days=30, limit=10, user={"enterprise_id": 5})
    assert "o.enterprise_id = $2" in conn.sql and "LIMIT $3" in conn.sql and conn.args == (30, 5, 10)


async def test_recent_orders_clamps_and_caps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: False)
    conn = _Conn([_ROW, _ROW])
    _patch_db(monkeypatch, conn)
    r = await dashboard_api.recent_orders(days=99999, limit=2, user={})
    assert conn.args == (366, 2) and r["capped"] is True
    await dashboard_api.recent_orders(days=0, limit=10**9, user={})
    assert conn.args == (30, 5000)


def test_overview_buttons_no_longer_ask_ai() -> None:
    for gone in ('run("给我客户构成的明细")', 'run("给我 Top 客户与销售排行")', 'run("把最近的订单动态导出一份给我")'):
        assert gone not in APP
    for wired in ("onClick={openCustSheet}", "onClick={openTopCust}"):
        assert wired in APP
    # openOrdersSheet 加了「今日/本月」口径参数，按钮改写成显式无参调用（防把点击事件当口径）
    assert "onClick={openOrdersSheet}" in APP or "onClick={() => openOrdersSheet()}" in APP
    # 「今日汇总」需要 AI 归纳 → 保留走对话
    assert 'run("把今天团队都干了什么汇总给我")' in APP


def test_sales_ranking_reads_revenue_field() -> None:
    assert "wan(r.revenue ?? r.amount)" in APP
    assert "wan(r.amount)]" not in APP


def test_csv_export_guards_formula_injection() -> None:
    assert "/^[=+\\-@\\t\\r]/.test(v)" in APP
