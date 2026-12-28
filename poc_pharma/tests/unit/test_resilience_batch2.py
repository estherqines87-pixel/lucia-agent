"""第五章 韧性 test：熔断器状态机 + LLM 降级/熔断 + 共享 httpx 连接池。"""
from __future__ import annotations

import pytest

from poc_pharma.shared import http_client
from poc_pharma.shared.circuit_breaker import AsyncCircuitBreaker, CircuitOpenError
from poc_pharma.shared.llm_fallback import FallbackAnthropic, _is_retryable, wrap_with_fallback

# ---------- 熔断器状态机 ----------

def test_breaker_opens_after_threshold_and_fast_fails() -> None:
    t = [0.0]
    br = AsyncCircuitBreaker("x", fail_threshold=3, reset_timeout=10, clock=lambda: t[0])
    assert br.allow() and br.state == "closed"
    for _ in range(3):
        br.record_failure()
    assert br.state == "open"
    assert br.allow() is False  # 跳闸：快速拒绝


def test_breaker_half_open_then_recovers() -> None:
    t = [0.0]
    br = AsyncCircuitBreaker("x", fail_threshold=1, reset_timeout=10, clock=lambda: t[0])
    br.record_failure()                 # → open
    assert br.allow() is False
    t[0] = 10.0                         # 冷却到点
    assert br.allow() is True and br.state == "half_open"  # 放一个试探
    br.record_success()                # 试探成功 → 合闸
    assert br.state == "closed"


def test_breaker_half_open_failure_reopens() -> None:
    t = [0.0]
    br = AsyncCircuitBreaker("x", fail_threshold=1, reset_timeout=5, clock=lambda: t[0])
    br.record_failure()
    t[0] = 5.0
    assert br.allow() is True           # half_open
    br.record_failure()                 # 试探又挂 → 立刻再跳闸
    assert br.state == "open"


# ---------- LLM 降级 / 熔断 ----------

class _FakeError(Exception):
    def __init__(self, status: int) -> None:
        self.status_code = status


class _FakeMessages:
    def __init__(self, behavior: dict) -> None:
        self.behavior = behavior
        self.calls: list[str] = []

    async def create(self, **kw):  # type: ignore[no-untyped-def]
        self.calls.append(kw["model"])
        b = self.behavior[kw["model"]]
        if isinstance(b, Exception):
            raise b
        return b


class _FakeClient:
    def __init__(self, behavior: dict) -> None:
        self.messages = _FakeMessages(behavior)
        self.api_key = "real-key"


def test_is_retryable_status_codes() -> None:
    assert _is_retryable(_FakeError(529)) and _is_retryable(_FakeError(500)) and _is_retryable(_FakeError(429))
    assert not _is_retryable(_FakeError(400)) and not _is_retryable(Exception("x"))


async def test_fallback_downgrades_on_overload() -> None:
    real = _FakeClient({"primary": _FakeError(529), "backup": "resp-backup"})
    w = FallbackAnthropic(real, ["backup"])
    out = await w.messages.create(model="primary", max_tokens=10)
    assert out == "resp-backup"
    assert real.messages.calls == ["primary", "backup"]  # 主挂→换备用


async def test_fallback_not_triggered_on_400() -> None:
    real = _FakeClient({"primary": _FakeError(400)})
    w = FallbackAnthropic(real, ["backup"])
    with pytest.raises(_FakeError):
        await w.messages.create(model="primary")
    assert real.messages.calls == ["primary"]  # 400 不换模型、不计熔断


async def test_fallback_circuit_opens_after_all_models_fail() -> None:
    real = _FakeClient({"primary": _FakeError(529), "backup": _FakeError(529)})
    br = AsyncCircuitBreaker("anthropic", fail_threshold=1)
    w = FallbackAnthropic(real, ["backup"], breaker=br)
    with pytest.raises(_FakeError):
        await w.messages.create(model="primary")   # 两个都挂 → 记一次失败 → 跳闸
    with pytest.raises(CircuitOpenError):
        await w.messages.create(model="primary")   # 熔断打开 → 快速失败


def test_fallback_forwards_other_attrs() -> None:
    real = _FakeClient({})
    w = FallbackAnthropic(real, ["backup"])
    assert w.api_key == "real-key"  # 非 messages 的属性透传真实 client


def test_wrap_noop_when_no_fallbacks() -> None:
    real = _FakeClient({})
    assert wrap_with_fallback(real, []) is real  # 没配降级链 → 原样返回，零行为变化


# ---------- 共享 httpx 连接池 ----------

def test_shared_client_is_singleton() -> None:
    assert http_client.get_client() is http_client.get_client()


async def test_shared_client_recreated_after_close() -> None:
    c1 = http_client.get_client()
    await http_client.aclose()
    c2 = http_client.get_client()
    assert c1 is not c2 and not c2.is_closed
