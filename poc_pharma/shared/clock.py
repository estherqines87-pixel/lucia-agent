"""本地时钟（全系统时间戳批）——「今天几号」只有一个出处。

为什么要有这个文件：盘点发现全仓没有任何地方把当前日期告诉 AI，各处各自 datetime.now()
时区还不统一（调度器用 Asia/Kuala_Lumpur、别处裸 now()）。以后凡是要「今天/现在/几天前」
一律从这里拿，时区由 APP_TIMEZONE 一处决定（默认与调度器一致）。

纯函数、零 I/O、绝不抛：时区名配坏了回落 UTC+8（马来西亚与中国同一时钟）。
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo

_DEFAULT_TZ = "Asia/Kuala_Lumpur"
_WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


def tz() -> tzinfo:
    """应用时区：APP_TIMEZONE（默认 Asia/Kuala_Lumpur）；名字配坏 → 固定 UTC+8。"""
    name = (os.getenv("APP_TIMEZONE") or _DEFAULT_TZ).strip()
    try:
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001
        return timezone(timedelta(hours=8))


def now_local() -> datetime:
    """带时区的「现在」。"""
    return datetime.now(tz())


def today_str() -> str:
    """'2026-10-08'。"""
    return now_local().strftime("%Y-%m-%d")


def now_line() -> str:
    """给 AI 看的一行：'2026-10-08 周四 14:05（Asia/Kuala_Lumpur）'。"""
    n = now_local()
    return f"{n.strftime('%Y-%m-%d')} {_WEEKDAY_CN[n.weekday()]} {n.strftime('%H:%M')}（{n.tzname() or ''}）"


def days_ago(ts: datetime | None) -> int | None:
    """某时刻距今几天（向下取整·未来=0·None→None）。naive 时间按应用时区理解。"""
    if ts is None:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=tz())
    delta = now_local() - ts
    return max(0, delta.days)


def ago_cn(ts: datetime | None) -> str:
    """人话相对时间：'今天' / '3 天前' / '2 个月前' / '' (None)。"""
    d = days_ago(ts)
    if d is None:
        return ""
    if d == 0:
        return "今天"
    if d < 30:
        return f"{d} 天前"
    if d < 365:
        return f"{d // 30} 个月前"
    return f"{d // 365} 年前"
