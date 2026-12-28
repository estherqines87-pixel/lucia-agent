"""计算沙箱·导出时打码（main 侧受信代码·纯函数）。

算出的表要发给别人时，手机号、身份证号可选打码：
- 同事按用户的话在 compute_sandbox 里带 mask=["phone", "id_card"]；或老板开了企业开关「导出的表默认打码」（FF_COMPUTE_MASK_DEFAULT）。
- 打码只动导出给用户的表格（xlsx / csv）和给同事看的程序输出文字；图表规格里的标签也一样处理。
- 认得：中国大陆手机号（1[3-9] 开头 11 位）、马来西亚手机号（01x / +601x）、中国大陆 18 位身份证号（**校验位对得上才算**·
  避免把 18 位订单号当身份证）、马来西亚身份证号（YYMMDD-PB-####）。打成「138****5678」「110101********1234」「******-**-1234」。
- 没打码但表里有这些 → 告诉同事「要发给别人可以打码后再出一份」。
"""
from __future__ import annotations

import re
from typing import Any

KINDS = ("phone", "id_card")
FLAG = "FF_COMPUTE_MASK_DEFAULT"

_CN_MOBILE = re.compile(r"(?<![\d+])(1[3-9]\d)(\d{4})(\d{4})(?!\d)")
_MY_MOBILE = re.compile(r"(?<!\d)((?:\+?60|0)1\d)[-\s]?(\d{3,4})[-\s]?(\d{4})(?!\d)")
_CN_ID = re.compile(r"(?<![\dXx])(\d{6})(\d{8})(\d{3}[\dXx])(?![\dXx])")
_MY_IC = re.compile(r"(?<!\d)(\d{6})-(\d{2})-(\d{4})(?!\d)")
_W = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_CHECK = "10X98765432"


def cn_id_ok(s: str) -> bool:
    """18 位身份证号的校验位对得上（GB 11643）。"""
    if len(s) != 18 or not s[:17].isdigit():
        return False
    total = sum(int(c) * w for c, w in zip(s[:17], _W, strict=False))
    return _CHECK[total % 11] == s[17].upper()


def mask_text(text: str, kinds: tuple[str, ...] | list[str]) -> tuple[str, dict[str, int]]:
    """一段文字里的手机号 / 身份证号打码 → (打码后, {种类: 个数})。"""
    counts = {"phone": 0, "id_card": 0}
    s = text
    if "id_card" in kinds:
        def _cn(m: re.Match[str]) -> str:
            if not cn_id_ok(m.group(0)):
                return m.group(0)
            counts["id_card"] += 1
            return m.group(1) + "********" + m.group(0)[-4:]

        def _my(m: re.Match[str]) -> str:
            counts["id_card"] += 1
            return "******-**-" + m.group(3)
        s = _CN_ID.sub(_cn, s)
        s = _MY_IC.sub(_my, s)
    if "phone" in kinds:
        def _cnm(m: re.Match[str]) -> str:
            counts["phone"] += 1
            return m.group(1) + "****" + m.group(3)

        def _mym(m: re.Match[str]) -> str:
            counts["phone"] += 1
            return m.group(1) + "*" * len(m.group(2)) + m.group(3)
        s = _CN_MOBILE.sub(_cnm, s)
        s = _MY_MOBILE.sub(_mym, s)
    return s, counts


def detect_text(text: str) -> dict[str, int]:
    _s, c = mask_text(text, KINDS)
    return c


def _cell(v: Any, kinds: tuple[str, ...] | list[str]) -> tuple[Any, dict[str, int]]:
    if isinstance(v, bool) or v is None:
        return v, {"phone": 0, "id_card": 0}
    if isinstance(v, int):                      # 手机号存成了数字（13812345678）
        s = str(v)
        out, c = mask_text(s, kinds)
        return (out if out != s else v), c
    if isinstance(v, str):
        return mask_text(v, kinds)
    return v, {"phone": 0, "id_card": 0}


def mask_table(t: dict[str, Any], kinds: tuple[str, ...] | list[str]) -> tuple[dict[str, Any], dict[str, int]]:
    """表格里每一格都过一遍（表头不动）。→ (新表, {种类: 个数})。"""
    total = {"phone": 0, "id_card": 0}
    rows = []
    for r in t.get("rows") or []:
        nr = []
        for v in r:
            nv, c = _cell(v, kinds)
            for k in total:
                total[k] += c[k]
            nr.append(nv)
        rows.append(nr)
    return dict(t, rows=rows), total


def detect_table(t: dict[str, Any]) -> dict[str, int]:
    _t, c = mask_table(t, KINDS)
    return c


def mask_chart(spec: dict[str, Any], kinds: tuple[str, ...] | list[str]) -> dict[str, Any]:
    """图表规格里的横轴标签 / 标题也打码（数值不动）。"""
    out = dict(spec)
    out["x"] = [mask_text(x, kinds)[0] if isinstance(x, str) else x for x in (spec.get("x") or [])]
    for k in ("title", "x_label", "y_label"):
        if isinstance(spec.get(k), str):
            out[k] = mask_text(spec[k], kinds)[0]
    return out


def wanted(requested: Any, eid: Any) -> tuple[str, ...]:
    """这次要打码的种类：同事带的 mask（只认登记过的）∪ 企业开关「导出的表默认打码」（开 = 两种都打）。"""
    got = {str(x) for x in (requested if isinstance(requested, list) else []) if str(x) in KINDS}
    try:
        from poc_pharma.shared import runtime_flags
        if eid is not None and runtime_flags.is_on_for(int(eid), FLAG):
            got |= set(KINDS)
    except Exception:  # noqa: BLE001
        pass
    return tuple(k for k in KINDS if k in got)
