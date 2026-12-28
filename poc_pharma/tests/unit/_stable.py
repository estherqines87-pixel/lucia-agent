"""测试用：把记录转成文字查「某个数字 / 片段没出现」之前，先盖掉会偶然撞上的易变部分。

为什么：`"128" not in json.dumps(整份记录)` 这类断言会被时间戳的微秒（…332128）、秒级时间戳（price:P001:1794850132）、
随机编号（run_id c_fe8b640bb4…）偶然撞上——两天 CI / 推送前全量因此红了四次。

只盖三类（都不可能是被查的价格 / 手机号本身）：
- ISO 时间与带微秒的时刻；
- 2023–2030 年的秒 / 毫秒时间戳（1 开头、第二位 7/8、正好 10 或 13 位）——11 位手机号不会被盖；
- 8 位以上、**字母数字混合**的十六进制串（随机编号 / 哈希）——纯数字（手机号、金额）不会被盖。
"""
from __future__ import annotations

import json
import re
from typing import Any

_VOLATILE = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?"
    r"|(?<!\d)\d{2}:\d{2}:\d{2}\.\d+"
    r"|(?<!\d)1[78]\d{8}(?:\d{3})?(?:\.\d+)?(?!\d)"
    r"|(?<![0-9a-f])(?=[0-9a-f]*[a-f])(?=[0-9a-f]*\d)[0-9a-f]{8,}(?![0-9a-f])",
    re.I)


def stable(obj: Any, **_ignored: Any) -> str:
    """记录 → 文字（盖掉易变部分）。多余的关键字参数（原来 json.dumps 的 ensure_ascii 等）忽略。"""
    s = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, default=str, sort_keys=True)
    return _VOLATILE.sub("·", s)
