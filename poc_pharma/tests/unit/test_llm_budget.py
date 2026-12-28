"""LLM 成本护栏 test（全局清单#4）：估价数学 + 闸行为(关/超额/fail-open) + 记账 + 熔断集成。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from poc_pharma.shared import llm_budget
from poc_pharma.shared.llm_budget import BudgetExceededError, estimate_cost_usd


def _usage(**kw):  # type: ignore[no-untyped-def]
    return SimpleNamespace(**kw)


# ---------- 估价数学 ----------

def test_estimate_basic_models() -> None:
    u = _usage(input_tokens=1_000_000, output_tokens=1_000_000)
    assert estimate_cost_usd("claude-opus-4-8", u) == pytest.approx(30.0)     # 5+25
    assert estimate_cost_usd("claude-sonnet-4-6", u) == pytest.approx(18.0)   # 3+15
    assert estimate_cost_usd("claude-haiku-4-5", u) == pytest.approx(6.0)     # 1+5
    # 未知按最贵估：护栏与计费同一张表，兜底档=全表逐列最高（15+75）；原 30 = 5+25 并不是最贵
    assert estimate_cost_usd("mystery-model", u) == pytest.approx(90.0)


def test_estimate_cache_fields_and_missing_fields() -> None:
    u = _usage(input_tokens=0, output_tokens=0,
               cache_read_input_tokens=1_000_000, cache_creation_input_tokens=1_000_000)
    # opus: 读 5*0.1 + 写 5*1.25
    assert estimate_cost_usd("claude-opus-4-8", u) == pytest.approx(0.5 + 6.25)
    assert estimate_cost_usd("claude-opus-4-8", _usage()) == 0.0  # 字段全缺 → 0,不抛
    assert estimate_cost_usd("claude-opus-4-8", None) == 0.0


# ---------- 闸行为 ----------

class _FakeRedis:
    def __init__(self, spend: float = 0.0, broken: bool = False) -> None:
        self.spend, self.broken = spend, broken
        self.expire_called = False

    async def get(self, key):  # type: ignore[no-untyped-def]
        if self.broken:
            raise ConnectionError("redis down")
        return str(self.spend)

    async def incrbyfloat(self, key, v):  # type: ignore[no-untyped-def]
        if self.broken:
            raise ConnectionError("redis down")
        self.spend += v
        return self.spend

    async def expire(self, key, ttl):  # type: ignore[no-untyped-def]
        self.expire_called = True


@pytest.fixture()
def fake_redis(monkeypatch: pytest.MonkeyPatch):
    r = _FakeRedis()

    async def _get():  # type: ignore[no-untyped-def]
        return r

    monkeypatch.setattr(llm_budget, "_get_redis", _get)
    return r


async def test_budget_off_never_touches_redis(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LLM_BUDGET_MONTHLY_USD", raising=False)

    async def _boom():  # type: ignore[no-untyped-def]
        raise AssertionError("预算关着不该碰 Redis")

    monkeypatch.setattr(llm_budget, "_get_redis", _boom)
    assert await llm_budget.allow_call() is True
    await llm_budget.record("claude-haiku-4-5", _usage(input_tokens=100))  # no-op 不抛


async def test_budget_blocks_when_exhausted(fake_redis, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_BUDGET_MONTHLY_USD", "100")
    fake_redis.spend = 100.0
    assert await llm_budget.allow_call() is False
    fake_redis.spend = 99.0
    assert await llm_budget.allow_call() is True


async def test_budget_fail_open_on_redis_down(fake_redis, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_BUDGET_MONTHLY_USD", "100")
    fake_redis.broken = True
    assert await llm_budget.allow_call() is True   # 护栏挂了不挡业务
    await llm_budget.record("claude-opus-4-8", _usage(input_tokens=1000))  # 记账失败也不抛


async def test_record_accumulates(fake_redis, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_BUDGET_MONTHLY_USD", "100")
    await llm_budget.record("claude-sonnet-4-6", _usage(input_tokens=1_000_000))
    assert fake_redis.spend == pytest.approx(3.0) and fake_redis.expire_called


# ---------- 熔断集成：超额时根本不碰真模型 ----------

async def test_fallback_proxy_blocks_before_model_call(fake_redis, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared.llm_fallback import FallbackAnthropic
    monkeypatch.setenv("LLM_BUDGET_MONTHLY_USD", "100")
    fake_redis.spend = 100.0

    class _NeverCall:
        class messages:  # noqa: N801
            @staticmethod
            async def create(**kw):  # type: ignore[no-untyped-def]
                raise AssertionError("超额时不该调用模型")

    w = FallbackAnthropic(_NeverCall(), ["claude-haiku-4-5"])
    with pytest.raises(BudgetExceededError):
        await w.messages.create(model="claude-opus-4-8", max_tokens=10)
