# ruff: noqa: N802
"""attack ：AI 买家前台每天的次数上限，匿名与持钥匙的伙伴分开计。原来共用一个数：匿名流量把它用完后，老板发了钥匙的合作方
当天全部 429。缓存库打桩成不可用（走进程内计数），不连任何服务。"""
from __future__ import annotations

from typing import Any

import pytest

from poc_pharma.shared import agent_storefront as sf


@pytest.fixture(autouse=True)
def _no_redis(monkeypatch: pytest.MonkeyPatch) -> Any:
    async def _boom() -> Any:
        raise RuntimeError("no redis")
    monkeypatch.setattr(sf, "_get_redis", _boom)
    sf._mem.clear()
    notes: list[str] = []

    async def _quiet(eid: Any, u: Any, group: str = "calls") -> None:
        notes.append(group)
    monkeypatch.setattr(sf, "_notify_cap_once", _quiet)
    yield notes
    sf._mem.clear()


ANON = sf.principal_anon("198.51.100.9")
KEY = sf.principal_key({"id": 1, "name": "伙伴", "prefix": "sfk_xxxx", "rpm": 30}, "198.51.100.9")


async def test_匿名打满_持钥匙的伙伴不受连累(_no_redis: list[str]) -> None:
    eid, cfg = 7, dict(sf.DEFAULT_CFG)
    cap = sf.effective_caps(cfg)["calls_cap"]
    for _ in range(cap):
        await sf.charge_call(eid, "catalog", ANON)
    assert await sf.over_day(eid, cfg, who=ANON) is True            # 匿名自己的名额用完了
    assert await sf.over_day(eid, cfg, who=KEY) is False            # 审计复现：原来这里是 True
    assert _no_redis == ["anon_calls"]                              # 提醒照实说是匿名那一边


async def test_持钥匙的打满_匿名不受连累_各自都有上限(_no_redis: list[str]) -> None:
    eid, cfg = 7, {**sf.DEFAULT_CFG, "calls_cap": 3}
    for _ in range(3):
        await sf.charge_call(eid, "catalog", KEY)
    assert await sf.over_day(eid, cfg, who=KEY) is True
    assert await sf.over_day(eid, cfg, who=ANON) is False
    for _ in range(3):
        await sf.charge_call(eid, "info", ANON)
    assert await sf.over_day(eid, cfg, who=ANON) is True
    u = await sf.usage(eid)
    assert (u["calls"], u["anon_calls"], u["key_calls"]) == (6, 3, 3)   # 合计照旧记（设置页「今天接待 N 次」用）


async def test_积分预算仍是合在一起的总闸(_no_redis: list[str]) -> None:
    eid, cfg = 7, {**sf.DEFAULT_CFG, "points_cap": 2, "calls_cap": 0}
    await sf.charge_call(eid, "ask", ANON)
    await sf.charge_call(eid, "ask", ANON)                          # 每次问答先按最低 1 分占预算
    assert await sf.over_day(eid, cfg, ask=True, who=KEY) is True
    assert await sf.over_day(eid, cfg, ask=False, who=KEY) is False


async def test_没给身份的老调用口径不变() -> None:
    eid, cfg = 7, {**sf.DEFAULT_CFG, "calls_cap": 2}
    await sf.charge_call(eid, "catalog")
    await sf.charge_call(eid, "catalog")
    assert await sf.over_day(eid, cfg) is True
    u = await sf.usage(eid)
    assert (u["calls"], u["anon_calls"], u["key_calls"]) == (2, 0, 0)


def test_闸里把来访者身份传给计数与判定() -> None:
    import inspect

    from poc_pharma.agents.concierge import storefront_api
    src = inspect.getsource(storefront_api.gate)
    assert 'sf.over_day(eid, cfg, ask=(op == "ask"), who=who)' in src and "sf.charge_call(eid, op, who)" in src


async def test_到顶提醒_两边各提醒一次_文字照实(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()                                               # 用回真的 _notify_cap_once

    async def _boom() -> Any:
        raise RuntimeError("no redis")
    monkeypatch.setattr(sf, "_get_redis", _boom)
    sf._mem.clear()
    seen: list[tuple[str, str]] = []
    from poc_pharma.shared import argus

    async def _sig(eid: int, f: Any, **k: Any) -> bool:
        seen.append((f.dedup if hasattr(f, "dedup") else str(f), str(getattr(f, "detail", "") or f)))
        return True
    monkeypatch.setattr(argus, "signal", _sig)
    u = {"calls": 9, "anon_calls": 5, "key_calls": 4, "points": None}
    for g in ("anon_calls", "anon_calls", "key_calls", "calls"):
        await sf._notify_cap_once(7, u, g)
    assert len(seen) == 3                                            # 同一边一天只说一次
    texts = " ".join(t for _k, t in seen)
    assert "匿名来访的接待名额已用完" in texts and "持访问钥匙的合作方另算" in texts
    assert "持访问钥匙的合作方的接待名额已用完" in texts
