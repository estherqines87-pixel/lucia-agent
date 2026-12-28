"""密钥年龄提醒（全系统时间戳）——「这把钥匙用了多久」只看日期、绝不碰值。

背景：Anthropic / TypeSafe / Cloudflare 通行证三把钥匙存 .env，换没换过、什么时候换的没人记。做法：存钥匙的脚本顺手写
一行`<NAME>_SET_AT=YYYY-MM-DD`；本模块只读这几行日期，算出「用了多少天」：
- 没配日期 = 未知 → 不提醒、不猜（老机器上没这行很正常）；
- 超过 SECRET_ROTATE_DAYS（默认 365）天 → notify_vendor 一次，Redis 记 30 天内不重复；
- `secret_ages()` 给 /debug-config 看：只有天数和日期，**永远没有密钥值**。
全部 fail-soft：Redis/通知挂了只少提醒，绝不抛到调度器。
"""
from __future__ import annotations

import os
from datetime import date
from typing import Any

# 日期变量名 → (老板/运维看得懂的名字, 换钥匙用哪个脚本)
_SECRETS: dict[str, tuple[str, str]] = {
    "ANTHROPIC_API_KEY_SET_AT": ("模型密钥", "手工更新 .env 的 ANTHROPIC_API_KEY 后补一行 ANTHROPIC_API_KEY_SET_AT"),
    "TYPESAFE_API_KEY_SET_AT": ("快速判断密钥", ".env"),
    "CF_ACCESS_ISSUE_SET_AT": ("边缘通行证", ".env"),
}
_NOTIFIED_KEY = "settings:secret_age_notified:"   # + 变量名；30 天内不重复提醒
_NOTIFY_TTL = 30 * 86400


def _rotate_days() -> int:
    """多少天算「该换了」（SECRET_ROTATE_DAYS·默认 365；写坏/≤0 退回默认）。"""
    try:
        v = int(str(os.getenv("SECRET_ROTATE_DAYS", "")).strip() or 365)
    except Exception:  # noqa: BLE001
        return 365
    return v if v > 0 else 365


def _set_at(name: str) -> str:
    """读 `<NAME>_SET_AT` 并规整成 YYYY-MM-DD；没配/格式不对 → 空串（未知不提醒）。"""
    raw = (os.getenv(name) or "").strip().strip('"').strip("'")
    if not raw:
        return ""
    try:
        return date.fromisoformat(raw[:10]).isoformat()
    except Exception:  # noqa: BLE001
        return ""


def _age_days(set_at: str) -> int | None:
    if not set_at:
        return None
    try:
        from datetime import datetime

        from poc_pharma.shared.clock import days_ago, tz
        return days_ago(datetime.combine(date.fromisoformat(set_at), datetime.min.time(), tzinfo=tz()))
    except Exception:  # noqa: BLE001
        return None


def secret_ages() -> dict[str, Any]:
    """{变量名(去 _SET_AT): {label, set_at, age_days, overdue, rotate_after_days}}——只有日期和天数。"""
    limit = _rotate_days()
    out: dict[str, Any] = {}
    for var, (label, _how) in _SECRETS.items():
        s = _set_at(var)
        d = _age_days(s)
        out[var.removesuffix("_SET_AT")] = {
            "label": label,
            "set_at": s,                       # "" = 没记录（未知·不提醒）
            "age_days": d,
            "overdue": bool(d is not None and d > limit),
            "rotate_after_days": limit,
        }
    return out


def _months_cn(days: int) -> str:
    m = max(1, days // 30)
    return f"{m} 个月" if m < 24 else f"{m // 12} 年"


async def _redis() -> Any:
    import redis.asyncio as aioredis
    return aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                             decode_responses=True, socket_connect_timeout=2, socket_timeout=2)


async def check_and_notify() -> list[str]:
    """每天跑一次：超期的钥匙各提醒厂商一句（30 天内不重复）。返回本轮真发出去的变量名。

    发失败不占节流坑（明天再试）；Redis 挂 → 不发（宁可少提醒，不刷屏）。
    """
    sent: list[str] = []
    limit = _rotate_days()
    for var, (label, how) in _SECRETS.items():
        s = _set_at(var)
        d = _age_days(s)
        if d is None or d <= limit:
            continue
        try:
            r = await _redis()
            if await r.exists(_NOTIFIED_KEY + var):
                continue
        except Exception:  # noqa: BLE001
            continue
        text = f"{label}已用 {_months_cn(d)}（自 {s} 起），建议换一把（{how}）。"
        ok = False
        try:
            from poc_pharma.shared import ops_notify
            ok = bool(await ops_notify.notify_vendor(text))
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            continue
        sent.append(var)
        try:
            await r.set(_NOTIFIED_KEY + var, s, ex=_NOTIFY_TTL)
        except Exception:  # noqa: BLE001
            pass
    return sent


__all__ = ["secret_ages", "check_and_notify"]
