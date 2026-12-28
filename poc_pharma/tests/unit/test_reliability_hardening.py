"""第五章 工业级工程基线 - 并发/可靠性硬化 test。

覆盖：APScheduler 防双触发/防重入/防补爆（job_defaults）；LLM 并发闸真限并发。
"""
from __future__ import annotations

import asyncio

import pytest

from poc_pharma.shared import llm_retry
from poc_pharma.shared.scheduler_base import _JOB_DEFAULTS, AgentScheduler

# ---------- APScheduler 双触发硬化 ----------

def test_job_defaults_guard_double_fire() -> None:
    """coalesce/max_instances/misfire_grace_time 三条都在——单容器不双触发、不重入、不补爆。"""
    assert _JOB_DEFAULTS["coalesce"] is True          # 漏跑合并成一次
    assert _JOB_DEFAULTS["max_instances"] == 1        # 同 job 不并发重入
    assert _JOB_DEFAULTS["misfire_grace_time"] >= 1   # 迟到宽限内补、超出跳过


def test_scheduler_applies_job_defaults() -> None:
    """AgentScheduler 真把 job_defaults 传进了 APScheduler。"""
    sched = AgentScheduler("test")
    jd = sched.scheduler._job_defaults  # APScheduler 内部保存的 job 默认值
    assert jd.get("coalesce") is True
    assert jd.get("max_instances") == 1


# ---------- LLM 并发闸 ----------

async def test_llm_semaphore_bounds_concurrency(monkeypatch: pytest.MonkeyPatch) -> None:
    """并发闸把同时在跑的 ask 数压到上限内——多人同发不一拥而上。"""
    monkeypatch.setattr(llm_retry, "_LLM_SEM", asyncio.Semaphore(2))
    live = 0
    peak = 0

    async def produce() -> str:
        nonlocal live, peak
        live += 1
        peak = max(peak, live)
        await asyncio.sleep(0.02)  # 模拟 LLM 调用在飞
        live -= 1
        return "ok"

    await asyncio.gather(*(llm_retry.reply_with_retry(produce, label="t") for _ in range(8)))
    assert peak <= 2  # 8 个并发请求，同时在跑的不超过闸上限 2


async def test_llm_semaphore_still_returns_reply() -> None:
    """加了闸不改变行为：正常产出照样原样返回。"""
    out = await llm_retry.reply_with_retry(lambda: _ok("价格红线安全的回复"), label="t")
    assert out == "价格红线安全的回复"


async def _ok(s: str) -> str:
    return s
