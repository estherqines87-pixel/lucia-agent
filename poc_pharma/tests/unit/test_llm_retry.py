"""shared/llm_retry.py 测试：自动重试 + 永不空回复 + 合规锁。"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest

from poc_pharma.agents.orchestrator.tool_runner import _PRICE_PATTERNS
from poc_pharma.shared.llm_retry import _SAFE_FALLBACK, reply_with_retry


@pytest.mark.asyncio
async def test_non_empty_returns_immediately_no_fallback() -> None:
    """首次非空→直接返回，不触发兜底投递。"""
    send_fb = AsyncMock()
    out = await reply_with_retry(AsyncMock(return_value="真答案"), send_fb, attempts=2)
    assert out == "真答案"
    send_fb.assert_not_called()


@pytest.mark.asyncio
async def test_all_empty_returns_fallback_and_sends_once() -> None:
    """连续空→返回 _SAFE_FALLBACK，兜底投递恰好一次。"""
    produce = AsyncMock(return_value="")
    send_fb = AsyncMock()
    out = await reply_with_retry(produce, send_fb, attempts=2, backoff=0.0)
    assert out == _SAFE_FALLBACK
    assert produce.await_count == 2  # 跑满 attempts 次
    send_fb.assert_awaited_once_with(_SAFE_FALLBACK)


@pytest.mark.asyncio
async def test_all_raise_returns_fallback() -> None:
    """连续异常→兜底（异常被当作可重试的空，不外泄半成品）。"""
    produce = AsyncMock(side_effect=RuntimeError("boom"))
    send_fb = AsyncMock()
    out = await reply_with_retry(produce, send_fb, attempts=2, backoff=0.0)
    assert out == _SAFE_FALLBACK
    assert produce.await_count == 2


@pytest.mark.asyncio
async def test_raise_then_success_returns_success() -> None:
    """首次异常、次次成功→返回成功，不兜底。"""
    produce = AsyncMock(side_effect=[RuntimeError("transient"), "第二次成功"])
    send_fb = AsyncMock()
    out = await reply_with_retry(produce, send_fb, attempts=2, backoff=0.0)
    assert out == "第二次成功"
    send_fb.assert_not_called()


@pytest.mark.asyncio
async def test_attempts_one_no_retry_just_fallback() -> None:
    """attempts=1（专员）：不重试，空→直接兜底。"""
    produce = AsyncMock(return_value="")
    out = await reply_with_retry(produce, None, attempts=1, backoff=0.0)
    assert out == _SAFE_FALLBACK
    assert produce.await_count == 1


@pytest.mark.asyncio
async def test_cancelled_error_propagates() -> None:
    """CancelledError 必须透传，不当作可重试错误。"""
    import asyncio

    produce = AsyncMock(side_effect=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await reply_with_retry(produce, None, attempts=2, backoff=0.0)


@pytest.mark.asyncio
async def test_default_backoff_zero_no_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认 backoff=0 → 不真睡眠（测试不被拖慢）。"""
    import poc_pharma.shared.llm_retry as mod

    sleep_spy = AsyncMock()
    monkeypatch.setattr(mod.asyncio, "sleep", sleep_spy)
    await reply_with_retry(AsyncMock(return_value=""), None, attempts=3)  # backoff 默认 0
    sleep_spy.assert_not_called()


def test_fallback_is_compliance_neutral() -> None:
    """合规锁：兜底文案不含任何价格/数字，永不可能泄露处方药价格。"""
    # 不含任何数字
    assert not any(ch.isdigit() for ch in _SAFE_FALLBACK)
    # 匹配不到 filter_rx_price 的价格正则
    for pat in _PRICE_PATTERNS:
        assert pat.search(_SAFE_FALLBACK) is None
