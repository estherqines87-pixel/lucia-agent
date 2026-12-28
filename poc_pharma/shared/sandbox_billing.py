"""计算环境（AI 同事写程序算数）的托管开放 + 按算力扣积分。

口径照「服务器出片」（shared/compute_billing.py）：**只在我方托管（中央多租户栈·`hosting.is_hosted()`）上收**，私有化客户用自己的
机器、恒 0（本模块所有扣分函数在私有化上直接返回 0，不碰数据库、不碰缓存库·锁）。判定只看服务器配置，请求里任何字段改变不了它。

- **托管开放**：托管企业原来一律「暂未开放」（中央自家企业除外）。现在由服务方后台开关决定：服务方后台（中央缓存库 `vendor:compute_sandbox`
  的 hosted_open）> 环境变量 `COMPUTE_SANDBOX_HOSTED` > 出厂默认关。开关只决定托管企业能不能用；私有化与中央自家企业不受它影响。
- **计费**：成本（美元）= 机器时价（与出片同一个 `usd_per_hour`）× 计费 CPU 秒 ÷ 3600 ÷ 参考机器核数（默认 16·与机器时
  价对应的那台云主机的 vCPU 数）；**计费 CPU 秒 = max(CPU 秒, 墙钟秒)**——整台机器同一时刻只跑一个计算作业，程序睡着不
  算 CPU 也占着名额，至少按 1 核 × 运行时长收。出图（受信渲染）那一趟同样计。一次通常不到 1 分 → 按企业累计（
  `points.accrue_points`）满 1 分才扣。计费总开关与出片同一个（`compute_billing.enabled()`·服务方后台可关）。积分明细
  只写「数据计算」（只许积分口径）。
- **跑前**：要计费的企业先查积分（`points.points_state`·与网关 402 同一判定），不够就不跑。
- **公平**：托管上每家企业同时最多 1 个计算作业（缓存库锁 `compute:ent:{企业}`·带令牌·到时自动过期），别家的作业照常排队。
"""
from __future__ import annotations

import json
import math
import os
import time
from typing import Any

REDIS_KEY = "vendor:compute_sandbox"
HOSTED_ENV = "COMPUTE_SANDBOX_HOSTED"
REF_VCPUS_ENV = "COMPUTE_SANDBOX_REF_VCPUS"
DEFAULT_HOSTED_OPEN = False
DEFAULT_REF_VCPUS = 16.0          # 机器时价 0.80 美元 / 小时对应的参考云主机（16 vCPU）
REF_VCPUS_RANGE = (1.0, 256.0)
NOTE = "数据计算"                  # 积分明细标题（顾客可见·只许积分口径）
REASON = "compute_sandbox"
AGENT = "compute_sandbox"
_REFRESH_S = 60.0
_VENDOR: dict[str, Any] = {}
_VENDOR_AT = [0.0]

MSG: dict[str, str] = {
    "no_points": "积分不足，计算环境暂时不能用：请充值后再试。",
    "busy_ent": "你们公司已经有一个计算正在跑，等它算完再试（同一家公司同时只跑一个）。",
}


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _env_bool(name: str) -> bool | None:
    raw = (os.getenv(name) or "").strip().lower()
    if raw in ("1", "true", "on", "yes"):
        return True
    if raw in ("0", "false", "off", "no"):
        return False
    return None


async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


def _hosted() -> bool:
    try:
        from poc_pharma.shared import hosting
        return bool(hosting.is_hosted())
    except Exception:  # noqa: BLE001
        return False


async def refresh(force: bool = False) -> None:
    """从中央缓存库读服务方后台设置进进程缓存（60 秒一次·读不到保留旧值）。**私有化上不碰缓存库**。"""
    if not _hosted():
        return
    if not force and time.monotonic() - _VENDOR_AT[0] < _REFRESH_S:
        return
    _VENDOR_AT[0] = time.monotonic()
    try:
        raw = await (await _redis()).get(REDIS_KEY)
    except Exception:  # noqa: BLE001 缓存库抖动：沿用缓存
        return
    data: Any = None
    if raw:
        try:
            data = json.loads(raw)
        except ValueError:
            data = None
    _VENDOR.clear()
    if isinstance(data, dict):
        if isinstance(data.get("hosted_open"), bool):
            _VENDOR["hosted_open"] = bool(data["hosted_open"])
        v = _num(data.get("ref_vcpus"))
        if v is not None and REF_VCPUS_RANGE[0] <= v <= REF_VCPUS_RANGE[1]:
            _VENDOR["ref_vcpus"] = v


def hosted_open() -> bool:
    """托管企业能不能用计算环境：服务方后台 > env > 出厂默认关（读进程缓存·同步·零 IO）。"""
    v = _VENDOR.get("hosted_open")
    if isinstance(v, bool):
        return v
    e = _env_bool(HOSTED_ENV)
    return DEFAULT_HOSTED_OPEN if e is None else e


def hosted_open_source() -> str:
    if isinstance(_VENDOR.get("hosted_open"), bool):
        return "vendor"
    return "env" if _env_bool(HOSTED_ENV) is not None else "default"


def ref_vcpus() -> float:
    v = _VENDOR.get("ref_vcpus")
    if isinstance(v, float) and REF_VCPUS_RANGE[0] <= v <= REF_VCPUS_RANGE[1]:
        return v
    e = _num((os.getenv(REF_VCPUS_ENV) or "").strip() or None)
    if e is not None and REF_VCPUS_RANGE[0] <= e <= REF_VCPUS_RANGE[1]:
        return e
    return DEFAULT_REF_VCPUS


def billable_cpu_s(cpu_s: Any, wall_s: Any) -> float:
    """计费 CPU 秒 = max(CPU 秒, 墙钟秒)（至少按 1 核 × 运行时长·整台机器同时只跑一个作业）。坏值当 0。"""
    c, w = _num(cpu_s) or 0.0, _num(wall_s) or 0.0
    return max(0.0, c, w)


def cost_usd(cpu_s: Any, wall_s: Any) -> float:
    from poc_pharma.shared import compute_billing
    return compute_billing.rates()["usd_per_hour"] * billable_cpu_s(cpu_s, wall_s) / 3600.0 / ref_vcpus()


async def billable(eid: Any) -> bool:
    """这家企业这次要不要计费：只有托管 + 计费总开关开 + 企业明确。私有化不碰缓存库（锁）。"""
    if not _hosted():
        return False
    from poc_pharma.shared import compute_billing
    return await compute_billing.billable(eid)


async def allowed(eid: Any) -> bool:
    """跑前积分闸：不计费 → 恒 True；计费 → points_state(eid).ok（与网关 402 同一判定）。查不到 → 放行（fail-open·同出片）。"""
    if not await billable(eid):
        return True
    try:
        from poc_pharma.shared import points
        return bool((await points.points_state(int(eid))).get("ok", True))
    except Exception:  # noqa: BLE001
        return True


async def charge(eid: Any, *, usage: list[dict[str, Any]]) -> int:
    """算完扣分：usage = 这次各趟作业回报的 {cpu_s, wall_s}（用户程序 + 出图）。返回这次真扣的整数分（私有化 / 关着 → 0·不碰库）。"""
    if not await billable(eid):
        return 0
    try:
        from poc_pharma.shared import compute_billing, points
        cost = sum(cost_usd(u.get("cpu_s"), u.get("wall_s")) for u in usage if isinstance(u, dict))
        if cost <= 0:
            return 0
        pf = compute_billing.points_float(cost)
        whole = await points.accrue_points(f"compute:sbx:frac:{int(eid)}", pf)
        if whole is None:            # 缓存库不可用 → 逐次向上取整（宁多不漏·与判断入账同口径）
            whole = int(math.ceil(pf))
        got = 0
        if whole:
            got = whole if await points.deduct_points(int(eid), int(whole), reason=REASON, note=NOTE) else 0
        await compute_billing._record_usage(AGENT, got, int(round(cost * 1_000_000)), int(eid))
        return got
    except Exception as exc:  # noqa: BLE001 计费 best-effort·绝不让算好的结果变失败
        print(f"[sandbox_billing] 计费失败(忽略): {type(exc).__name__}")
        return 0


# ── 公平：托管上每家企业同时最多 1 个 ─────────────────────────────────────────────
async def take_slot(eid: Any, ttl_s: int) -> str | None:
    """拿这家企业的计算名额：拿到 → 令牌；已有一个在跑 → None。私有化 / 缓存库不通 → 'free'（不拦·本机本就只跑一个）。"""
    if not _hosted() or not eid:
        return "free"
    tok = os.urandom(8).hex()
    try:
        r = await _redis()
        ok = await r.set(f"compute:ent:{int(eid)}", tok, ex=max(30, int(ttl_s)), nx=True)
        return tok if ok else None
    except Exception:  # noqa: BLE001
        return "free"


async def release_slot(eid: Any, tok: str | None) -> None:
    """只删自己拿到的那个名额（令牌对上才删·过期后别人拿到的不误删）。"""
    if not tok or tok == "free" or not eid:
        return
    try:
        r = await _redis()
        key = f"compute:ent:{int(eid)}"
        cur = await r.get(key)
        cur = cur.decode() if isinstance(cur, (bytes, bytearray)) else cur
        if cur == tok:
            await r.delete(key)
    except Exception:  # noqa: BLE001
        pass


# ── 服务方后台 ──────────────────────────────────────────────────────────────────
class SettingError(ValueError):
    """服务方后台设置不合法（给厂商看的人话）。"""


async def set_settings(patch: dict[str, Any], *, by: str = "") -> dict[str, Any]:
    """服务方后台改：hosted_open（开 / 关 / null 清掉回落 env·默认）、ref_vcpus（1～256 / null 清掉）。返回改后的厂商视图。"""
    clean: dict[str, Any] = {}
    for k, v in (patch or {}).items():
        if k == "hosted_open":
            if v is not None and not isinstance(v, bool):
                raise SettingError("hosted_open 只能是开（true）或关（false）")
            clean[k] = v
        elif k == "ref_vcpus":
            if v is None:
                clean[k] = None
                continue
            f = _num(v)
            if f is None or not REF_VCPUS_RANGE[0] <= f <= REF_VCPUS_RANGE[1]:
                raise SettingError(f"ref_vcpus 要在 {REF_VCPUS_RANGE[0]:g}～{REF_VCPUS_RANGE[1]:g} 之间")
            clean[k] = f
    await refresh(force=True)
    cur = dict(_VENDOR)
    for k, v in clean.items():
        if v is None:
            cur.pop(k, None)
        else:
            cur[k] = v
    r = await _redis()
    await r.set(REDIS_KEY, json.dumps({**cur, "by": str(by or "")[:80], "at": int(time.time())}))
    _VENDOR.clear()
    _VENDOR.update(cur)
    _VENDOR_AT[0] = time.monotonic()
    return vendor_view()


def vendor_view() -> dict[str, Any]:
    from poc_pharma.shared import compute_billing
    return {"hosted": _hosted(), "hosted_open": hosted_open(), "hosted_open_source": hosted_open_source(),
            "hosted_open_default": DEFAULT_HOSTED_OPEN, "ref_vcpus": ref_vcpus(),
            "ref_vcpus_range": list(REF_VCPUS_RANGE), "usd_per_hour": compute_billing.rates()["usd_per_hour"],
            "billing_enabled": compute_billing.enabled(), "note": NOTE}


__all__ = ["DEFAULT_HOSTED_OPEN", "MSG", "NOTE", "REASON", "SettingError", "allowed", "billable", "billable_cpu_s",
           "charge", "cost_usd", "hosted_open", "ref_vcpus", "refresh", "release_slot", "set_settings", "take_slot",
           "vendor_view"]
