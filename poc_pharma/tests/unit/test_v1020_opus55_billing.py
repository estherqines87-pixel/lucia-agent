"""新旗舰升级准备·计费与价目锁。

官方价（查）：输入 $4 / 5 分钟缓存写 $5 / 1 小时缓存写 $8 / 缓存读 $0.20（=输入×0.05）/ 输出 $20（每百万 token）。计费
  公式不变：本文件锁「成本端」新增一行。（现役 4.8 的成本行从老 Opus 4 价 15/75/1.5 改为官方 5/25/0.5，原「4.8 逐字不
  变」三处改按新口径锁·详见 test_v1020_cost_official.py。）
"""
from __future__ import annotations

import math
from types import SimpleNamespace

import pytest

from poc_pharma.shared import brain_tiers as bt
from poc_pharma.shared import llm_budget, model_registry, points

M48, M55 = bt.MAX, bt.MAX55


@pytest.fixture(autouse=True)
def _no_cost_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for fam in ("OPUS", "OPUS55", "OPUS_LEGACY", "UNKNOWN"):
        for k in ("IN", "OUT", "CACHE", "CACHEW"):
            monkeypatch.delenv(f"MODEL_COST_{fam}_{k}", raising=False)


def test_新旗舰编号_码点化取值() -> None:
    assert M55 == "claude-opus-5-5"
    assert M48 == "claude-opus-4-8"            # 现役默认不动


@pytest.mark.parametrize("mid", [M55, "anthropic." + M55, M55.upper()])
def test_新旗舰_成本家族与官方单价(mid: str) -> None:
    assert model_registry.family_of(mid) == "opus55"
    assert model_registry.cost_per_mtok(mid) == (4.0, 20.0, 0.2)
    assert model_registry.cache_write_per_mtok(mid) == 5.0      # 5 分钟缓存写=输入×1.25


def test_现役48_成本行_官方价() -> None:
    # 改口径：原锁 15/75/1.5（老 Opus 4 价）→ 官方 5/25/0.5·缓存写 6.25
    assert model_registry.family_of(M48) == "opus"
    assert model_registry.cost_per_mtok(M48) == (5.0, 25.0, 0.5)
    assert model_registry.cache_write_per_mtok(M48) == 5.0 * 1.25


def test_新旗舰_env可逐项覆盖(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MODEL_COST_OPUS55_OUT", "21")
    monkeypatch.setenv("MODEL_COST_OPUS55_CACHEW", "6")
    assert model_registry.cost_per_mtok(M55) == (4.0, 21.0, 0.2)
    assert model_registry.cache_write_per_mtok(M55) == 6.0
    assert model_registry.cost_per_mtok(M48) == (5.0, 25.0, 0.5)    # 不串到 4.8（4.8=官方 5/25/0.5）


def test_真实成本_四项各按官方单价() -> None:
    m = 1_000_000
    assert points.cost_usd_for_usage(M55, m, m, m, m) == pytest.approx(4 + 20 + 0.2 + 5)
    assert points.cost_usd_for_usage(M55, 0, m, 0, 0) == pytest.approx(20.0)


def test_扣分公式不变_成本乘加价除锚点向上取整(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(points, "usd_cny", lambda: 7.2)
    monkeypatch.setattr(points, "_markup", lambda: 1.4)
    monkeypatch.setattr(points, "yuan_per_point", lambda: 0.01)
    m = 1_000_000
    cost55 = points.cost_usd_for_usage(M55, m, m, m, m)
    assert points.points_for_usage(M55, m, m, m, m) == math.ceil(cost55 * 7.2 * 1.4 / 0.01)
    cost48 = points.cost_usd_for_usage(M48, 400, 700, 0, 8000)
    assert points.points_for_usage(M48, 400, 700, 0, 8000) == math.ceil(cost48 * 7.2 * 1.4 / 0.01)


def test_预算护栏估价_新旗舰按官方价_48不变() -> None:
    u = SimpleNamespace(input_tokens=1_000_000, output_tokens=1_000_000,
                        cache_read_input_tokens=1_000_000, cache_creation_input_tokens=1_000_000)
    assert llm_budget.estimate_cost_usd(M55, u) == pytest.approx(4 + 20 + 0.2 + 5)
    assert llm_budget.estimate_cost_usd(M48, u) == pytest.approx(5 + 25 + 0.5 + 6.25)


def test_服务方后台模型池_新增可指派条目_opus键仍是48() -> None:
    assert model_registry.model_id_of("opus") == M48
    assert model_registry.model_id_of("opus55") == M55
    assert model_registry.is_assignable("opus55")
    assert model_registry.provider_of(M55) == bt.PROVIDER_A
    assert not model_registry.is_openai_compatible(M55)
    keys = [m["key"] for m in model_registry.catalog()]
    assert keys.count("opus55") == 1 and "opus" in keys


def test_按模型拆账_家族键能找回服务方后台名称() -> None:
    fam = model_registry.family_of(M55)
    m = model_registry.get(fam)
    assert m is not None and m["model_id"] == M55


def test_默认模型是55_AGENT_MODEL一处回退(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENT_MODEL", raising=False)
    assert model_registry.default_model() == M55
    monkeypatch.setenv("AGENT_MODEL", "")
    assert model_registry.default_model() == M55               # 空串 = 出厂默认（compose 透传留空的情形）
    monkeypatch.setenv("AGENT_MODEL", M48)
    assert model_registry.default_model() == M48               # 回旧版只改 .env 一行
