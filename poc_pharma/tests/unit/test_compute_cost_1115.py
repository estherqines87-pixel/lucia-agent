# ruff: noqa: N802, F811 - 测试名用中文写清楚锁的是什么；夹具从 compute_fakes_b3 导入后作参数（F811 是误报）
"""显示每次花费（积分或算力）。

- 积分只算计算本身：私有化恒 0；托管按批9 接进 compute_cost.set_pricer 的规则（没接 = 0·不编数）；定时重算按后台口径传给规则；
- 算力：用时 / CPU 秒 / 内存峰值；结果带 cost、运行记录带积分；计算记录界面显示（只许积分口径：不出现模型名 / token / 美元）。
"""
from __future__ import annotations

import pathlib

import pytest

from poc_pharma.shared import compute_cost as cc
from poc_pharma.shared import compute_runs as cr
from poc_pharma.tests.unit.compute_fakes_b3 import cenv, cpipe, go, res  # noqa: F401

ROOT = pathlib.Path(__file__).resolve().parents[3]
HDR = {"cpu_s": 1.234, "wall_s": 2.5, "maxrss_mb": 138.0}


@pytest.fixture(autouse=True)
def _reset():
    yield
    cc.set_pricer(None)


def test_私有化恒0_托管没接规则也是0(monkeypatch):
    from poc_pharma.shared import hosting
    monkeypatch.setattr(hosting, "is_hosted", lambda: False)
    cc.set_pricer(lambda eid, u, bg: 99)
    assert cc.points_for(1, HDR) == 0
    monkeypatch.setattr(hosting, "is_hosted", lambda: True)
    cc.set_pricer(None)
    assert cc.points_for(1, HDR) == 0


def test_托管按接进来的规则_后台口径_坏规则不抛(monkeypatch):
    from poc_pharma.shared import hosting
    monkeypatch.setattr(hosting, "is_hosted", lambda: True)
    seen = []

    def pricer(eid, u, bg):
        seen.append((eid, u, bg))
        return 7
    cc.set_pricer(pricer)
    assert cc.points_for(5, HDR, background=True) == 7
    assert seen == [(5, {"cpu_s": 1.234, "wall_s": 2.5, "maxrss_mb": 138.0}, True)]
    cc.set_pricer(lambda eid, u, bg: 1 / 0)
    assert cc.points_for(5, HDR) == 0
    cc.set_pricer(lambda eid, u, bg: -3)
    assert cc.points_for(5, HDR) == 0


def test_主流程_结果带花费_记录带积分(cpipe, monkeypatch):
    cpipe["result"] = res("ok")
    out = go(code="import lucia\nprint(1)")
    assert out["cost"] == {"points": 0, "seconds": 1.2, "cpu_seconds": 1.0, "memory_mb": 120.0, "local": True}
    row = next(iter(cpipe["env"]["mem"].rows.values()))
    v = cr.view(row)
    assert v["points"] == 0 and v["cpu_ms"] == 1000 and v["wall_ms"] == 1200
    from poc_pharma.shared import hosting
    monkeypatch.setattr(hosting, "is_hosted", lambda: True)
    cc.set_pricer(lambda eid, u, bg: 3)
    out = go(code="import lucia\nprint(2)")
    assert out["cost"]["points"] == 3 and out["cost"]["local"] is False and any("3 积分" in n for n in out["notes"])


def test_报错的运行也记积分(cpipe, monkeypatch):
    from poc_pharma.shared import hosting
    monkeypatch.setattr(hosting, "is_hosted", lambda: True)
    cc.set_pricer(lambda eid, u, bg: 2)
    cpipe["result"] = res("Traceback\nKeyError: 'x'", rc=1)
    go(code="import lucia\nprint(1)")
    row = next(iter(cpipe["env"]["mem"].rows.values()))
    assert row["outputs"]["points"] == 2


def test_界面只许积分口径():
    src = (ROOT / "frontend/src/ComputeRuns.tsx").read_text(encoding="utf-8")
    seg = src[src.index("export function costText"):src.index("export function costText") + 800]
    for bad in ("token", "Token", "USD", "US$", "美元", "Claude", "Opus"):
        assert bad not in seg
    assert 't("积分")' in seg and 't("不扣积分")' in seg
