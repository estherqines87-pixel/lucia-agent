"""计算沙箱·每次计算的花费。

一次计算花的是两样：
1. **算力**——计算容器里跑程序用掉的时间 / CPU 秒 / 内存峰值（作业代理每次都报·运行记录里本来就有）；
2. **积分**——只算「计算本身」：私有化客户机用的是客户自己的机器，**恒 0**；我方托管的企业按算力扣积分（
   `sandbox_billing.charge`·不足 1 分按企业累计、满 1 分才扣）。**记录与回复里的积分 = 这次真扣的整数分**（
   compute_api._charge·原来取这里的 `set_pricer()`、没人接 → 托管记录恒显示「不扣积分」实际在扣）；没扣成整数分时才回
   落 `set_pricer()` 的显示规则。按算力计费的企业另记 `billed`（记录 / 回复据此说明「不足 1 分先累计」，不说「不扣积分」）。
   让同事写程序的那几句对话照平常的积分计（在「我的积分」明细里·和计算本身分开）。客户可见面只许积分口径：这里只给积分
   数与秒数 / 内存，不出现任何模型名、token、美元。
"""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

Pricer = Callable[[Any, dict[str, float], bool], int]
_PRICER: dict[str, Pricer | None] = {"fn": None}


def set_pricer(fn: Pricer | None) -> None:
    """托管算力扣分接这里：fn(企业号, {"cpu_s", "wall_s", "maxrss_mb"}, 是不是后台) → 积分（整数·≥0）。"""
    _PRICER["fn"] = fn


def usage(hdr: dict[str, Any] | None) -> dict[str, float]:
    h = hdr or {}

    def f(k: str) -> float:
        try:
            return max(0.0, float(h.get(k) or 0))
        except (TypeError, ValueError):
            return 0.0
    return {"cpu_s": round(f("cpu_s"), 3), "wall_s": round(f("wall_s"), 3), "maxrss_mb": round(f("maxrss_mb"), 1)}


def points_for(eid: Any, hdr: dict[str, Any] | None, *, background: bool = False) -> int:
    """这次计算本身扣多少积分。私有化恒 0；托管没接扣分规则时也是 0（不编数）。永不抛。"""
    try:
        from poc_pharma.shared import hosting
        if not hosting.is_hosted():
            return 0
    except Exception:  # noqa: BLE001
        return 0
    fn = _PRICER["fn"]
    if fn is None:
        return 0
    try:
        return max(0, int(fn(eid, usage(hdr), background)))
    except Exception:  # noqa: BLE001
        return 0


def summary(hdr: dict[str, Any] | None, points: int, *, billed: bool = False) -> dict[str, Any]:
    """给结果 / 记录看的一份：{"points", "seconds", "cpu_seconds", "memory_mb", "local"}（按算力计费的企业另带 "billed": True）。"""
    u = usage(hdr)
    try:
        from poc_pharma.shared import hosting
        local = not hosting.is_hosted()
    except Exception:  # noqa: BLE001
        local = True
    out: dict[str, Any] = {"points": int(points), "seconds": u["wall_s"], "cpu_seconds": u["cpu_s"],
                           "memory_mb": u["maxrss_mb"], "local": local}
    if billed:
        out["billed"] = True
    return out
