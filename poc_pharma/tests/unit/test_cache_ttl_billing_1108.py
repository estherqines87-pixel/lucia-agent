"""人设大段缓存改保留 1 小时（llm_cache·PROMPT_CACHE_TTL）——计费必须跟上：官方写价 5 分钟 = 1.25×输入、1 小时 = 2×输入。
四处计钱（本机用量 usage_tracker / 网关 _meter / 客服当日预算 / 预算护栏）都经points.billable_cache_write 折算：5 分钟
那部分原样、1 小时那部分 ×1.6（向上取整·只多不少）；没有拆分字段＝原样。网关流式要把 message_start / message_delta 里
的 cache_creation 拆分一起收（原来只收数字字段·拆分会被丢）。"""
from __future__ import annotations

import math
from types import SimpleNamespace

from poc_pharma.shared import points


def _u(total: int, h1: int | None = None, m5: int | None = None, as_dict: bool = False):
    cc = None if h1 is None else {"ephemeral_1h_input_tokens": h1, "ephemeral_5m_input_tokens": m5 or 0}
    if as_dict:
        d = {"input_tokens": 10, "output_tokens": 5, "cache_creation_input_tokens": total}
        if cc is not None:
            d["cache_creation"] = cc
        return d
    return SimpleNamespace(input_tokens=10, output_tokens=5, cache_creation_input_tokens=total,
                           cache_creation=None if cc is None else SimpleNamespace(**cc))


def test_factor_is_official_ratio() -> None:
    assert math.isclose(points.CACHE_1H_FACTOR, 2.0 / 1.25)


def test_billable_cache_write_cases() -> None:
    assert points.billable_cache_write(_u(1000)) == 1000                      # 没拆分＝原样（旧响应）
    assert points.billable_cache_write(_u(1000, h1=0, m5=1000)) == 1000       # 全是 5 分钟
    assert points.billable_cache_write(_u(1000, h1=1000)) == 1600             # 全是 1 小时 ×1.6
    assert points.billable_cache_write(_u(1000, h1=400, m5=600)) == 600 + 640
    assert points.billable_cache_write(_u(1001, h1=1001)) == 1001 + 601        # 600.6 → 601
    assert points.billable_cache_write(_u(3, h1=3)) == 3 + math.ceil(3 * 0.6)   # 向上取整·只多不少
    assert points.billable_cache_write(_u(1000, h1=1000, as_dict=True)) == 1600  # 网关拿到的是 dict
    assert points.billable_cache_write(_u(1000, h1=5000)) == 1600            # 拆分比总量大 → 按总量封顶
    assert points.billable_cache_write(None) == 0
    assert points.billable_cache_write({"cache_creation_input_tokens": "x"}) == 0
    assert points.billable_cache_write(SimpleNamespace()) == 0


def test_one_hour_write_cost_equals_official_2x_input() -> None:
    """折算后按 5 分钟写价算出来的成本 = 官方 1 小时写价（2×输入）——不亏本。"""
    from poc_pharma.shared import model_registry
    for model in ("claude-opus-5-5", "claude-opus-4-8"):
        ci, _co, _cc = model_registry.cost_per_mtok(model)
        cw = model_registry.cache_write_per_mtok(model)
        assert math.isclose(cw, ci * 1.25, rel_tol=1e-6)
        billed = points.cost_usd_for_usage(model, 0, 0, 0, points.billable_cache_write(_u(1_000_000, h1=1_000_000)))
        assert math.isclose(billed, ci * 2.0, rel_tol=1e-6)


def test_llm_budget_estimate_counts_1h_at_2x() -> None:
    from poc_pharma.shared import llm_budget, model_registry
    ci, _co, _cc = model_registry.cost_per_mtok("claude-opus-5-5")
    u = SimpleNamespace(input_tokens=0, output_tokens=0, cache_read_input_tokens=0,
                        cache_creation_input_tokens=1_000_000,
                        cache_creation=SimpleNamespace(ephemeral_1h_input_tokens=1_000_000, ephemeral_5m_input_tokens=0))
    assert math.isclose(llm_budget.estimate_cost_usd("claude-opus-5-5", u), ci * 2.0, rel_tol=1e-6)


async def test_usage_tracker_bills_1h_writes(monkeypatch) -> None:
    """本机用量：1 小时缓存写按 ×1.6 计钱，token 统计列仍记原始量。"""
    from poc_pharma.shared import usage_tracker
    seen: dict = {}

    def fake_points(model, in_t, out_t, cache_r, cache_w):
        seen["pts_cw"] = cache_w
        return 1
    monkeypatch.setattr(points, "points_for_usage", fake_points)
    monkeypatch.setattr(points, "cost_usd_for_usage", lambda model, i, o, r, w: seen.setdefault("cost_cw", w) and 0.0)
    monkeypatch.setattr(usage_tracker, "_spawn", lambda coro: (seen.setdefault("spawned", True), coro.close()))
    resp = SimpleNamespace(model="claude-opus-5-5", usage=_u(1000, h1=1000))
    resp.usage.cache_read_input_tokens = 0
    usage_tracker.record(resp, "orchestrator")
    assert seen.get("pts_cw") == 1600 and seen.get("cost_cw") == 1600
