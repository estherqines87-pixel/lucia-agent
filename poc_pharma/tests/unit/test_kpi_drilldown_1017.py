"""全盘检查「看数据的地方点进去变成对话框」（概览四张数据卡）。

沿用：数据/导航按钮绝不丢给 AI（「看数据的按钮不交给 AI」）。本批：
- 概览数据卡：今日成交/本月营收 → 当日/当月订单明细（与卡片同一条 date_trunc 口径）；客户总数 → 客户构成；
  库存预警 → 低于安全线清单（新接口·旧后端回落最缺 5 项）；
- 经营提醒条：点条=库存清单，只有右侧「让 Atlas 出建议 →」才交给 AI；
- 营收图「看分析」→「明细」（确定性）+「让 Atlas 分析」（写明是 AI）；
- 「今日汇总/状态报告」改名「让 Nova 汇总/让 Nova 出报告」（是 AI 干活就写清楚是谁）；
- 帮助与文档 → 打开「快速开始」引导；海外热门没链接 → 打开公开搜索页；深色就绪检查行 → 直接去处理页。
"""
from __future__ import annotations

import contextlib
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
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: False)


@pytest.mark.parametrize(("period", "unit"), [("today", "day"), ("month", "month"), ("TODAY", "day")])
async def test_订单按自然日月取_与数据卡同口径(monkeypatch: pytest.MonkeyPatch, period: str, unit: str) -> None:
    conn = _Conn([])
    _patch_db(monkeypatch, conn)
    r = await dashboard_api.recent_orders(days=31, limit=1000, period=period, user={})
    assert f"o.order_date >= date_trunc('{unit}', NOW())" in conn.sql
    assert conn.args == (1000,) and r["period"] == period.lower()


async def test_订单不带口径照旧按天数_乱填口径也照旧(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _Conn([])
    _patch_db(monkeypatch, conn)
    r = await dashboard_api.recent_orders(days=30, limit=10, user={})
    assert "now() - ($1 * interval '1 day')" in conn.sql and conn.args == (30, 10) and r["period"] == ""
    await dashboard_api.recent_orders(days=7, limit=10, period="'; DROP TABLE orders;--", user={})
    assert "now() - ($1 * interval '1 day')" in conn.sql and "DROP" not in conn.sql


async def test_低库存清单_同阈值_无价格列_租户关闭即空(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = _Conn([{"product_id": "P1", "product_name": "维C片", "category": "保健", "stock": 3}])
    _patch_db(monkeypatch, conn)
    r = await dashboard_api.low_stock_list(user={"enterprise_id": 2})
    assert r["items"] == [{"product_id": "P1", "product": "维C片", "category": "保健", "stock": 3}]
    assert r["threshold"] == dashboard_api.LOW_STOCK_THRESHOLD and conn.args[0] == dashboard_api.LOW_STOCK_THRESHOLD
    assert "stock < $1" in conn.sql and "price" not in conn.sql.lower()
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: True)
    await dashboard_api.low_stock_list(user={"enterprise_id": None})
    assert " AND FALSE" in conn.sql


def test_数据卡与提醒条不再丢给AI() -> None:
    assert "详细讲讲「" not in APP, "数据卡点开不许再变成「详细讲讲」对话"
    assert APP.count("onClick={() => kpiOpen(k.label)}") == 2, "深浅两处数据卡都走确定性明细"
    seg = APP[APP.index("const kpiOpen = "):APP.index("const kpiOpen = ") + 500]
    for want in ('openOrdersSheet("today")', 'openOrdersSheet("month")', "openCustSheet()", "openLowStockSheet()"):
        assert want in seg, want
    assert APP.count("onClick={openLowStockSheet}") == 2
    assert 'onClick={(e) => { e.stopPropagation(); run("让 Atlas 针对库存预警和应收给出处理建议"); }}' in APP, \
        "只有写明「让 Atlas 出建议」的那一小段才交给 AI"


def test_AI按钮写明是谁去做_查看按钮确定性() -> None:
    assert 't("看分析")' not in APP and '<Btn2 onClick={openMonthlySheet}>{t("明细")}</Btn2>' in APP
    assert 't("让 Atlas 分析")' in APP and 't("让 Nova 汇总")' in APP and 't("让 Nova 出报告")' in APP
    assert 't("今日汇总")' not in APP and 't("状态报告")' not in APP


def test_帮助_热门_就绪检查不问AI() -> None:
    assert '["❔", "帮助与文档", () => { setPage("系统上线"); setGuideOpen(true); }]' in APP
    assert "这个话题是什么，讲讲" not in APP and "https://x.com/search?q=" in APP
    assert "没通过，带我把它搞定" not in APP and "goFix(rr)" in APP


def test_订单弹表认点击事件不误当口径() -> None:
    seg = APP[APP.index("const openOrdersSheet = "):APP.index("const openLowStockSheet = ")]
    assert 'period0 === "today" || period0 === "month" ? period0 : ""' in seg
    assert "if (period && !r?.period)" in seg, "旧后端不认口径时前端按日期前缀自己筛"


async def test_本月订单合计由后端按卡片口径给出(monkeypatch: pytest.MonkeyPatch) -> None:
    class _C2(_Conn):
        async def fetchrow(self, sql: str, *a: Any) -> dict[str, Any]:
            self.agg_sql = sql
            return {"cnt": 1234, "amt": 987654.5}

    conn = _C2([])
    _patch_db(monkeypatch, conn)
    r = await dashboard_api.recent_orders(days=31, limit=1000, period="month", user={})
    assert r["total_count"] == 1234 and r["total_amount"] == 987654.5
    assert "date_trunc('month', NOW())" in conn.agg_sql and "COUNT(*)" in conn.agg_sql
    assert "r?.total_amount != null ? Number(r.total_amount)" in APP


async def test_审批申请人账号反查姓名(monkeypatch: pytest.MonkeyPatch) -> None:
    class _C3:
        async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
            if "account = ANY" in sql:
                assert "enterprise_id = $2" in sql and a[1] == 7
                return [{"account": "13812345678", "name": "王经理"}]
            return []

    @contextlib.asynccontextmanager
    async def _gc():  # type: ignore[no-untyped-def]
        yield _C3()

    monkeypatch.setattr(dashboard_api.db_client, "get_connection", _gc)
    out = await dashboard_api._requester_names({"13812345678"}, 7)
    assert out == {"13812345678": "王经理"}
