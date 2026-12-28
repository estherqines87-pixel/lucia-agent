"""LLM 成本护栏（全局清单#4 收尾）：月度预算上限 + 花费熔断。

为什么现在能做： 已把 4 Agent 全部 LLM 调用收敛到唯一构造点(llm_fallback)，在那里记账+设闸=一处生效全局生效；账本放
Redis（4 个 Agent 容器共享同一个月额度）。

行为契约：
- `LLM_BUDGET_MONTHLY_USD` 未设/<=0 → 护栏整体关闭（不碰 Redis，单测/本地零行为变化）。
- 超额 → 调用前抛 BudgetExceededError → 上层 reply_with_retry 返回安全兜底（绝不静默烧钱）。
- 花费到 80% → 决策留痕+日志告警一次（每进程每月）。
- Redis 不可用 → **fail-open**（护栏挂了不挡业务），只记日志——护栏是闸不是单点。
- 金额是**估算**（按公开单价折算 usage token），用于刹车而非会计对账。
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import Any

from poc_pharma.shared import metrics, model_registry
from poc_pharma.shared.observability import log_decision


class BudgetExceededError(Exception):
    """本月 LLM 预算已用尽，调用被熔断（上层走安全兜底）。"""


# 单价与计费同一张表（model_registry 成本表·官方价·输入/输出/缓存读/缓存写四项）。统一：这里原来另有一份按前缀写死的价
# 目（所有 Opus 一律 5/25、未知也按 5/25 却注释「按最贵估」），与计费表两套口径——Opus 4/4.1 会被低估三倍。现在未知模型
# 走计费表的兜底最贵档（护栏宁紧勿松）。

_redis = None          # 懒建的 aioredis 客户端
_warned_month = ""     # 80% 告警去重（每进程每月一次）


def monthly_cap_usd() -> float:
    try:
        return float(os.getenv("LLM_BUDGET_MONTHLY_USD", "0") or 0)
    except ValueError:
        return 0.0


def _month_key(now: datetime | None = None) -> str:
    d = now or datetime.now(UTC)
    return f"llm_cost_usd:{d:%Y-%m}"


def _billable_cw(usage: Any) -> float:
    """缓存写按 TTL 折算（一小时缓存·与计费同一个 points.billable_cache_write）；拿不到 → 原始量。"""
    try:
        from poc_pharma.shared import points
        return float(points.billable_cache_write(usage))
    except Exception:  # noqa: BLE001
        return float(getattr(usage, "cache_creation_input_tokens", 0) or 0)


def estimate_cost_usd(model: str, usage: Any) -> float:
    """按 usage 估算单次调用花费。usage 字段缺省按 0（鲁棒，不抛）。单价=计费成本表（同一张）。"""
    inp, out, cache_r = model_registry.cost_per_mtok(model or "")
    cache_w = model_registry.cache_write_per_mtok(model or "")
    g = lambda f: float(getattr(usage, f, 0) or 0)  # noqa: E731
    cost = (
        g("input_tokens") * inp
        + g("output_tokens") * out
        + g("cache_read_input_tokens") * cache_r
        + _billable_cw(usage) * cache_w
    ) / 1_000_000
    return cost


async def _get_redis():  # type: ignore[no-untyped-def]
    global _redis
    if _redis is None:
        import redis.asyncio as aioredis  # 懒导入

        _redis = aioredis.from_url(
            os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
            decode_responses=True, socket_connect_timeout=2, socket_timeout=2,
        )
    return _redis


async def get_month_spend() -> float:
    r = await _get_redis()
    v = await r.get(_month_key())
    return float(v) if v else 0.0


async def allow_call() -> bool:
    """调用前的闸：预算关/查询失败 → 放行(fail-open)；已超额 → False。"""
    cap = monthly_cap_usd()
    if cap <= 0:
        return True
    try:
        spent = await get_month_spend()
    except Exception as exc:
        # fail-open 加留痕+指标——Redis 长挂期间预算闸形同虚设，原来只 print 无人知；现在 log_decision + 指标，可在监控里看到"护
        # 栏失效中"。
        print(f"[llm-budget] Redis 不可用，护栏 fail-open: {type(exc).__name__}")
        try:
            metrics.BUDGET_FAILOPEN.inc()
        except Exception:
            pass
        log_decision("llm_budget_failopen", error=type(exc).__name__)
        return True
    if spent >= cap:
        try:
            metrics.BUDGET_BLOCKS.inc()
        except Exception:
            pass
        log_decision("llm_budget_block", spent_usd=round(spent, 2), cap_usd=cap)
        return False
    return True


async def record(model: str, usage: Any) -> None:
    """调用成功后记账（INCRBYFLOAT 月键，TTL 62 天滚动清理）+ 80% 告警 + 指标。永不抛。"""
    global _warned_month
    cap = monthly_cap_usd()
    if cap <= 0:
        return
    try:
        cost = estimate_cost_usd(model, usage)
        r = await _get_redis()
        key = _month_key()
        spent = float(await r.incrbyfloat(key, cost))
        await r.expire(key, 62 * 24 * 3600)
        try:
            metrics.LLM_COST_MONTH.set(spent)
            metrics.LLM_BUDGET_CAP.set(cap)
        except Exception:
            pass
        if spent >= cap * 0.8 and _warned_month != key:
            _warned_month = key
            print(f"[llm-budget] ⚠️ 本月 LLM 花费 ${spent:.2f} 已达预算 ${cap} 的 80%")
            log_decision("llm_budget_warn80", spent_usd=round(spent, 2), cap_usd=cap)
    except Exception as exc:
        print(f"[llm-budget] 记账失败(不影响业务): {type(exc).__name__}: {exc}")
