"""员工调用额度/熔断框架接口（ay59 空壳预留）。

现在不定真实阈值：FF 关 / 空 operator / 未配上限 → 一律放行(no-op)，零行为变化。
正交价格红线/风控/RBAC。Redis 不可用 fail-open（此处测不到，因默认 limit=0 不碰 Redis）。
"""
from __future__ import annotations

from poc_pharma.shared import quota
from poc_pharma.shared.operator_context import current_operator


async def test_FF关_直接放行(monkeypatch) -> None:
    monkeypatch.delenv("FF_QUOTA", raising=False)
    current_operator.set("ou_x")
    assert await quota.check_and_consume() is None


async def test_空operator_系统调用放行(monkeypatch) -> None:
    monkeypatch.setenv("FF_QUOTA", "1")
    current_operator.set("")
    assert await quota.check_and_consume() is None


async def test_未配上限_放行(monkeypatch) -> None:
    monkeypatch.setenv("FF_QUOTA", "1")
    monkeypatch.delenv("QUOTA_DAILY_DEFAULT", raising=False)
    current_operator.set("ou_x")
    # 未配 QUOTA_DAILY_* → limit=0 → 放行（不碰 Redis）
    assert await quota.check_and_consume(weight=3) is None


def test_每日上限_默认0(monkeypatch) -> None:
    monkeypatch.delenv("QUOTA_DAILY_DEFAULT", raising=False)
    assert quota._daily_limit_for("ou_unknown") == 0


def test_每日上限_按角色env可配(monkeypatch) -> None:
    monkeypatch.setenv("QUOTA_DAILY_DEFAULT", "120")
    assert quota._daily_limit_for("ou_unknown") == 120  # 未知成员=default 角色
