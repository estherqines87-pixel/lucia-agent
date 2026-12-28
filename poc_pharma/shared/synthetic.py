"""模拟真人巡检的测试企业——统一判据（巡检修复 Agent）。

每小时一次 AI 整链）。它必须**不进任何统计与活跃度**。所以全系统只认这一个判据：

    测试企业编号 = 环境变量 `SYNTHETIC_EIDS`（逗号分隔）∪ Redis 集合 `synthetic:eids`（建测试企业的一次性脚本写入）

排除点（各自调用本模块）：
- 用量：`usage_tracker._persist` 把测试企业的用量行 operator 记成 `synthetic:{企业}`（积分照扣到测试企业），
  服务方后台全部用量聚合 SQL 带 `USAGE_SQL_EXCLUDE` 排除；
- 活跃度：`vendor_monitor.enterprise_activity` 去掉测试企业；
- 服务方后台企业列表与汇总：`vendor_enterprises` 去掉测试企业；
- 匿名统计：`signals.record_signal / record_sample` 在测试企业的会话里直接不采；
- 厂商告警：积分预警 / 欠费过半（`points`）与注入告警（`injection_guard`）对测试企业只在服务方后台告警流记一笔并标「测
  试」（`alert_notify.alert(test=True)`），不推运维告警群与手机，巡检不据此立事件；注入命中也不计入 S3 统计。

没配任何测试企业 → 全部判据为假，行为逐字节不变。

**演示 / 练习企业**（缓存库集合 `demo:eids`·权威在登记表 demo_enterprises·shared/demo_enterprise）同样不进上述统计，
`synthetic_eids()` 返回两者之并；不会选到演示企业。
"""
from __future__ import annotations

import os
import time
from typing import Any

REDIS_KEY = "synthetic:eids"
DEMO_KEY = "demo:eids"       # 演示 / 练习企业（shared/demo_enterprise.REDIS_KEY 同一个键）
OPERATOR_PREFIX = "synthetic:"
USAGE_SQL_EXCLUDE = "AND v.operator NOT LIKE 'synthetic:%' "
_TTL = 60.0
_cache: dict[str, Any] = {"at": 0.0, "eids": frozenset(), "demo": frozenset()}


def _env_eids() -> set[int]:
    out: set[int] = set()
    for p in (os.getenv("SYNTHETIC_EIDS") or "").split(","):
        p = p.strip()
        if p.isdigit():
            out.add(int(p))
    return out


def synthetic_eids() -> frozenset[int]:
    """同步取（环境变量 ∪ 最近一次从 Redis 读到的）。

    注意：缓存是**进程内**的，只有 `refresh()` / `eids()` 跑过才有值——main 与各同事进程的刷新循环每分钟刷一次；`docker
    exec … python` 新起的进程从没刷过，直接调它必然是空集合（不是 bug）。不在刷新循环里的调用方（例如中央网关）要用异
    步的 `await eids()` 或 `await is_synthetic_async()`。"""
    return frozenset(_env_eids() | set(_cache["eids"]) | set(_cache.get("demo") or ()))


async def refresh(r: Any = None) -> frozenset[int]:
    """从 Redis 读测试企业集合进缓存。读不到 → 保留上次的（不把已知测试企业「忘掉」）。"""
    try:
        if r is None:
            from poc_pharma.shared.webauth import _get_redis
            r = await _get_redis()
        vals = await r.smembers(REDIS_KEY) or set()
        _cache["eids"] = frozenset(int(v) for v in vals if str(v).strip().isdigit())
        try:
            dv = await r.smembers(DEMO_KEY) or set()
            _cache["demo"] = frozenset(int(v) for v in dv if str(v).strip().isdigit())
        except Exception:  # noqa: BLE001 读不到演示集合：保留上次的
            pass
        _cache["at"] = time.monotonic()
    except Exception:  # noqa: BLE001
        pass
    return synthetic_eids()


async def eids(r: Any = None) -> frozenset[int]:
    """异步取：缓存超过 60 秒就先刷新。"""
    if time.monotonic() - float(_cache["at"]) > _TTL:
        await refresh(r)
    return synthetic_eids()


def is_synthetic(eid: Any) -> bool:
    try:
        return eid is not None and int(eid) in synthetic_eids()
    except (TypeError, ValueError):
        return False


async def is_synthetic_async(eid: Any, r: Any = None) -> bool:
    """异步判定（缓存超过 60 秒先从 Redis 刷新）：给不在刷新循环里的进程用。绝不抛。"""
    try:
        return eid is not None and int(eid) in await eids(r)
    except Exception:  # noqa: BLE001
        return False


def chat_eid(chat_id: str | None) -> int | None:
    """`dash:{企业}:…` → 企业编号；其它形态 → None。"""
    s = str(chat_id or "")
    if s.startswith("dash:"):
        part = s.split(":")[1] if s.count(":") >= 1 else ""
        if part.isdigit():
            return int(part)
    return None


def current_is_synthetic() -> bool:
    """当前请求上下文（会话 chat_id）是不是测试企业的。同步、绝不抛。"""
    try:
        from poc_pharma.shared.kb_tool import current_chat_id
        return is_synthetic(chat_eid(current_chat_id.get()))
    except Exception:  # noqa: BLE001
        return False


def drop_synthetic(rows: list[dict[str, Any]], key: str = "enterprise_id") -> list[dict[str, Any]]:
    """从一组按企业的行里去掉测试企业。"""
    ids = synthetic_eids()
    if not ids:
        return rows
    return [x for x in rows if not (x.get(key) is not None and _as_int(x.get(key)) in ids)]


def _as_int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None
