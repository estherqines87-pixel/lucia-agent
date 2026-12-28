"""员工 API 调用额度 / 熔断 —— 框架接口（空壳预留，ay59）。

决策：现在**不定真实阈值**（还看不清员工实际怎么调，用一阵再按数据算）。本模块先把**稳定的调用点接口**搭好，以后填阈值
时不用再动调用点：

- `FF_QUOTA` 默认关 → `check_and_consume` 直接放行（no-op），零行为变化；
- 开了且按角色配了每日上限（env `QUOTA_DAILY_<ROLE>`）→ 按 operator(open_id)+日期 Redis 计数，
  超额返回友好拦截、**不进 LLM**（省成本）；未配上限 → 放行（fail-open）。

正交于价格红线/风控/RBAC（本层失效，Rx 仍 0 价、大额仍审批、越权仍拦）。Redis 不可用 → fail-open。
"""
from __future__ import annotations

import os
from typing import Any

from poc_pharma.shared.operator_context import get_operator

_QUOTA_EXCEEDED_MSG = "今日调用额度已用满，明天会自动恢复；如需提额请联系管理员。"


_redis: Any = None


async def _get_redis() -> Any:
    """懒建 aioredis 客户端（与 chat_memory/llm_budget 同款）。"""
    global _redis
    if _redis is None:
        import redis.asyncio as aioredis  # 懒导入

        _redis = aioredis.from_url(
            os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
            encoding="utf-8", decode_responses=True,
        )
    return _redis


def _enabled() -> bool:
    return os.getenv("FF_QUOTA", "0") == "1"


def _daily_limit_for(operator: str) -> int:
    """该发起人每日调用上限（按角色分层，预留 env）。<=0 = 不限（当前默认，等实际用后再配）。"""
    try:
        from poc_pharma.shared import rbac

        role = rbac.role_of(operator)
    except Exception:
        role = "default"
    raw = os.getenv(f"QUOTA_DAILY_{role.upper()}", os.getenv("QUOTA_DAILY_DEFAULT", "0"))
    try:
        return int(raw)
    except ValueError:
        return 0


async def check_and_consume(weight: int = 1, operator: str | None = None) -> dict[str, Any] | None:
    """调用前额度闸：放行 → None；超额 → {quota_exceeded, error}。

    Args:
        weight: 本次调用权重（重型生成如 PPT/图可 >1，多扣额度）。当前空壳已接收、暂不计。
        operator: 发起人；默认从 operator_context 读。

    放行边界（与 RBAC 一致）：FF 关 / 空 operator（定时/晨会/系统）/ 未配上限 → 放行。
    """
    if not _enabled():
        return None
    op = operator if operator is not None else get_operator()
    if not op:                                  # 系统/定时：不计额度
        return None
    limit = _daily_limit_for(op)
    if limit <= 0:                              # 未配上限 → 放行（框架就位，阈值待填）
        return None
    # ── 以下为预留实现骨架（实际用后启用）：Redis 按 op+日 计数 + fail-open ──
    try:
        from datetime import date

        r = await _get_redis()
        key = f"quota:{op}:{date.today().isoformat()}"
        used = await r.incrby(key, max(1, int(weight)))
        if used == max(1, int(weight)):
            await r.expire(key, 172800)         # 2 天 TTL，跨天自动清
        if used > limit:
            return {"quota_exceeded": True, "error": _QUOTA_EXCEEDED_MSG}
    except Exception as exc:  # noqa: BLE001 - Redis 不可用 → fail-open，绝不误拦
        print(f"[quota] Redis 不可用，额度闸 fail-open: {type(exc).__name__}")
        return None
    return None
