# ruff: noqa: N802
"""自助开通的体验企业（没充值 / 兑换过）不享受欠费缓冲，体验积分用到 0 即停；充值 / 兑换过一次就回到正常规则（缓冲窗 + 透
支上限）。判定仍只在 points.points_state 一处。只用替身连接，不连库。"""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from poc_pharma.shared import points

ROOT = Path(__file__).resolve().parents[3]
FUTURE = datetime.now(UTC) + timedelta(hours=3)
PAST = datetime.now(UTC) - timedelta(hours=1)


class _Conn:
    """按积分明细里的原因真算「只拿过体验积分、没付过钱」。"""

    def __init__(self, st: dict[str, Any]) -> None:
        self.st = st

    async def fetchrow(self, sql: str, *a: Any) -> Any:
        assert "FROM enterprises" in sql
        return self.st["ent"]

    async def fetchval(self, sql: str, *a: Any) -> Any:
        self.st["ledger_queries"] += 1
        if self.st.get("boom"):
            raise RuntimeError("ledger unavailable")
        assert sql == points._TRIAL_ONLY_SQL and a[1] == list(points.PAID_REASONS)
        reasons = self.st["reasons"]
        return ("trial_grant" in reasons) and not any(r in reasons for r in a[1])


def _patch(monkeypatch: pytest.MonkeyPatch, bal: int, grace: Any, reasons: list[str], **kw: Any) -> dict[str, Any]:
    import poc_pharma.db.db_client as db_client
    st: dict[str, Any] = {"ent": {"points_balance": bal, "points_grace_until": grace}, "reasons": reasons,
                          "ledger_queries": 0, **kw}

    @asynccontextmanager
    async def fake() -> Any:
        yield _Conn(st)
    monkeypatch.setattr(db_client, "get_connection", fake)
    return st


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("POINTS_OVERDRAFT_CAP", "POINTS_GRACE_HOURS"):
        monkeypatch.delenv(k, raising=False)


async def test_体验企业_用到0即停_缓冲窗内也不放行(monkeypatch: pytest.MonkeyPatch) -> None:
    """审计复现：体验积分刚用完（余额首次 ≤0）会自动给 4 小时缓冲、最多再欠 20000——现在没付过钱的不给。"""
    assert points._grace_after(0, None) is not None                       # 缓冲到点照旧会被写上（扣分路径没动）
    for bal in (0, -1, -500, -19999):
        _patch(monkeypatch, bal, FUTURE, ["trial_grant", "usage_deduct", "gateway_usage"])
        s = await points.points_state(7)
        assert s["ok"] is False and s["in_grace"] is False and s["balance"] == bal, bal


async def test_体验积分还没用完_照常用_不多查一次(monkeypatch: pytest.MonkeyPatch) -> None:
    st = _patch(monkeypatch, 1, None, ["trial_grant"])
    s = await points.points_state(7)
    assert s["ok"] is True and st["ledger_queries"] == 0                    # 正余额热路径不多一次查询


@pytest.mark.parametrize("paid", ["pay_recharge", "cdk_grant", "recharge"])
async def test_充值或兑换过_回到正常规则(monkeypatch: pytest.MonkeyPatch, paid: str) -> None:
    _patch(monkeypatch, -500, FUTURE, ["trial_grant", paid, "usage_deduct"])
    s = await points.points_state(7)
    assert s["ok"] is True and s["in_grace"] is True                       # 缓冲窗内、没欠过上限 → 放行
    _patch(monkeypatch, -20001, FUTURE, ["trial_grant", paid])
    assert (await points.points_state(7))["ok"] is False                   # 透支上限照旧
    _patch(monkeypatch, -500, PAST, ["trial_grant", paid])
    assert (await points.points_state(7))["ok"] is False                   # 缓冲到点照旧


async def test_不是体验企业_规则一字不变(monkeypatch: pytest.MonkeyPatch) -> None:
    for reasons in ([], ["usage_deduct"], ["recharge"], ["cdk_grant", "gateway_usage"]):
        _patch(monkeypatch, -500, FUTURE, reasons)
        s = await points.points_state(7)
        assert s["ok"] is True and s["in_grace"] is True, reasons            # 私有化装机的开通缓冲、老客户的欠费缓冲都还在
        _patch(monkeypatch, 0, FUTURE, reasons)
        assert (await points.points_state(7))["ok"] is True


async def test_明细查不出来_按原规则(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch(monkeypatch, -500, FUTURE, ["trial_grant"], boom=True)
    s = await points.points_state(7)
    assert s["ok"] is True and s["in_grace"] is True


async def test_替身连接没有这句查询_按原规则(monkeypatch: pytest.MonkeyPatch) -> None:
    """既有测试的假连接对任何查询都回同一行 / 没有 fetchval：只有明确回 True 才算体验企业。"""
    import poc_pharma.db.db_client as db_client

    class _Old:
        async def fetchrow(self, *_a: Any) -> Any:
            return {"points_balance": 0, "points_grace_until": FUTURE}

    class _Odd(_Old):
        async def fetchval(self, *_a: Any) -> Any:
            return 4321
    for cls in (_Old, _Odd):
        @asynccontextmanager
        async def fake(c: Any = cls) -> Any:
            yield c()
        monkeypatch.setattr(db_client, "get_connection", fake)
        assert (await points.points_state(1))["ok"] is True
