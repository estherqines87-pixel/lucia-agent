"""多维表格类型化值转换（字段类型整合）。

背景：台账字段从「全文本」升级为真类型（日期/货币/数字/单选/进度/评分），
飞书 API 对类型化字段要求对应的值格式：
- 日期(DateTime)  → Unix 毫秒时间戳 int
- 数字/货币/评分  → int/float
- 进度(Progress)  → 0~1 的 float（显示为百分比）
- 单选(SingleSelect) → 选项名字符串（写新值会自动建选项）
- 超链接(Url)     → {"text": ..., "link": ...}

本模块是所有台账写入器与迁移脚本共用的转换层；解析失败一律返回 None
（调用方跳过该字段=留空，绝不写错型值导致整行写入失败）。
价格红线正交：这里只做格式转换，不产生任何价格——处方药价为 None 时调用方
本来就不会调到这里。
"""

from __future__ import annotations

import math
import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Shanghai")

_DT_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d",
    "%Y/%m/%d %H:%M",
    "%Y/%m/%d",
)

# 数字串里允许剥掉的修饰：货币符/千分位/空白/常见单位后缀
_NUM_STRIP = re.compile(r"[¥￥,，\s]")
_NUM_SUFFIX = re.compile(r"(款|页|条|件|个|份)$")


def now_ms() -> int:
    """当前时间 → 飞书日期字段毫秒时间戳。"""
    return int(datetime.now(TZ).timestamp() * 1000)


def ms_timestamp(value: object) -> int | None:
    """日期(字符串/date/datetime) → 毫秒时间戳；解析不了 → None（留空）。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo else value.replace(tzinfo=TZ)
        return int(dt.timestamp() * 1000)
    if isinstance(value, date):
        dt = datetime(value.year, value.month, value.day, tzinfo=TZ)
        return int(dt.timestamp() * 1000)
    text = str(value).strip()
    if not text:
        return None
    for fmt in _DT_FORMATS:
        try:
            dt = datetime.strptime(text, fmt).replace(tzinfo=TZ)
            return int(dt.timestamp() * 1000)
        except ValueError:
            continue
    return None


def num(value: object) -> float | None:
    """数字串 → float（剥 ¥/千分位/「3款」类单位后缀）；非数字/非有限数 → None。

    NaN/inf 必须挡：透传会让 json.dumps 产出非法 JSON `NaN`，飞书拒收**整行**——比留空一个字段严重得多。
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        return f if math.isfinite(f) else None
    text = _NUM_STRIP.sub("", str(value).strip())
    text = _NUM_SUFFIX.sub("", text)
    if not text:
        return None
    try:
        f = float(text)
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def pct01(value: object) -> float | None:
    """百分比 → 0~1 的 float（进度字段用）。

    「25.0%」→0.25；「60%」→0.6；0.6→0.6；60→0.6（>1 视为百分数）。
    解析不了 → None。
    """
    if value is None:
        return None
    text = str(value).strip()
    had_pct = text.endswith(("%", "％"))
    n = num(text.rstrip("%％"))
    if n is None:
        return None
    if had_pct or n > 1:
        n = n / 100
    if n < 0:
        return None
    return min(n, 1.0)


def url_value(value: object) -> dict[str, str] | None:
    """超链接字段值：仅接受 http(s) 链接，其余 None（留空，避免整行写入失败）。"""
    text = str(value or "").strip()
    if not text.startswith(("http://", "https://")):
        return None
    return {"text": text, "link": text}
