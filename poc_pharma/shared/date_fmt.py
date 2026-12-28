"""导入文件的日期格式（纯函数·只许标准库）：进销存 / 财务导出文件导入与经营提醒导入**同一处实现**。

为什么：`01/02/2026` 这种写法，马来西亚 / 欧洲的软件是「日/月/年」（2 月 1 日），美国的软件是「月/日/年」（1 月 2 日）。
原来经营提醒导入默认按日/月/年读（美国导出会读反），进销存导入干脆不认（时间留空）。现在：
  - 人可以选：自动 / 日月年 / 月日年；
  - 「自动」= 先看这份表里有没有能判定的写法：第一段出现过 > 12 的（25/01/2026）→ 日月年；第二段出现过 > 12 的
    （01/25/2026）→ 月日年；判得出就用判定结果并告诉人；**判不出（全都 ≤ 12）或者两种都出现过（互相打架）→ 不猜，要求人选**；
  - 选定之后逐格按这一种读：读不通的那一格（如选了月日年却出现 25/01/2026）当「没认出」，绝不偷偷换一种读法。不会看错
的写法（2026/11/1 / 2026年11月1日 / 20261101）不受选择影响，永远照字面读。
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date, datetime
from typing import Any

CHOICES: tuple[str, ...] = ("auto", "dmy", "mdy")
ORDER_CN: dict[str, str] = {"dmy": "日/月/年", "mdy": "月/日/年"}
MSG: dict[str, str] = {
    "need_choice": "这份表里的日期（如 {sample}）分不清是「日/月/年」还是「月/日/年」，请先选好日期格式再导入。",
    "conflict": "这份表里的日期两种写法都有（如 {a} 和 {b}），系统判断不了，请先选好日期格式再导入；选定后读不通的那几格会留空。",
    "detected": "这份表的日期按「{order}」读（表里出现了 {sample} 这样的写法）。",
    "chosen": "这份表的日期按你选的「{order}」读。",
}

_YMD = re.compile(r"^(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")
_XY = re.compile(r"^(\d{1,2})\s*[-/.]\s*(\d{1,2})\s*[-/.]\s*(\d{4})(?!\d)")
_D8 = re.compile(r"^(\d{4})(\d{2})(\d{2})$")


def _text(v: Any) -> str:
    return str(v if v is not None else "").strip()


def ambiguous_parts(v: Any) -> tuple[int, int, int] | None:
    """是不是「两段在前、四位年在后」的写法（01/02/2026 · 1-2-2026 · 01.02.2026）→ (第一段, 第二段, 年)；不是 → None。"""
    if isinstance(v, (date, datetime)):
        return None
    m = _XY.match(_text(v))
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def scan(values: Iterable[Any], *, limit: int = 20000) -> dict[str, Any]:
    """看一批日期格子：→ {"slash": 这种写法有几格, "detected": "dmy" | "mdy" | "", "conflict": 两种都出现过,
    "need_choice": 有这种写法却判不出, "sample": 一格判不出的例子, "proof": 判定依据的那一格}。
    没有这种写法 → slash=0、need_choice=False（不需要选）。"""
    n = 0
    first_gt = second_gt = ""
    sample = ""
    for i, v in enumerate(values):
        if i >= limit:
            break
        p = ambiguous_parts(v)
        if p is None:
            continue
        n += 1
        a, b, _y = p
        s = _text(v)[:10]
        if a > 12 and b > 12:          # 两段都 > 12：哪种读法都不通（坏格子）——不拿它当依据
            continue
        if a > 12:
            first_gt = first_gt or s
        elif b > 12:
            second_gt = second_gt or s
        else:
            sample = sample or s
    conflict = bool(first_gt and second_gt)
    detected = "" if conflict else ("dmy" if first_gt else "mdy" if second_gt else "")
    return {"slash": n, "detected": detected, "conflict": conflict, "need_choice": bool(n) and not detected,
            "sample": sample or first_gt or second_gt, "proof": first_gt or second_gt,
            "proof_dmy": first_gt, "proof_mdy": second_gt}


def resolve(choice: Any, sc: dict[str, Any]) -> dict[str, Any]:
    """人的选择 + 扫描结果 → {"order": "dmy" | "mdy" | "", "by": "chosen" | "detected" | "", "need_choice": bool, "note": 人话}。
    选了日月年 / 月日年 → 照人选的（就算表里看着像另一种·读不通的格子留空）；自动 → 判得出用判定的，判不出要求人选。"""
    c = str(choice or "auto").strip().lower()
    if c not in CHOICES:
        c = "auto"
    if not sc.get("slash"):
        return {"order": c if c in ORDER_CN else "", "by": "", "need_choice": False, "note": ""}
    if c in ORDER_CN:
        return {"order": c, "by": "chosen", "need_choice": False, "note": MSG["chosen"].format(order=ORDER_CN[c])}
    if sc.get("detected"):
        d = str(sc["detected"])
        return {"order": d, "by": "detected", "need_choice": False,
                "note": MSG["detected"].format(order=ORDER_CN[d], sample=sc.get("proof") or "")}
    if sc.get("conflict"):
        note = MSG["conflict"].format(a=sc.get("proof_dmy") or "", b=sc.get("proof_mdy") or "")
    else:
        note = MSG["need_choice"].format(sample=sc.get("sample") or "01/02/2026")
    return {"order": "", "by": "", "need_choice": True, "note": note}


def view(choice: Any, sc: dict[str, Any]) -> dict[str, Any]:
    """给界面的一块：有没有需要选、判出来是什么、现在按什么读、要不要人选、一句人话。"""
    r = resolve(choice, sc)
    c = str(choice or "auto").strip().lower()
    return {"needed": bool(sc.get("slash")), "choice": c if c in CHOICES else "auto", "detected": sc.get("detected") or "",
            "order": r["order"], "by": r["by"], "need_choice": r["need_choice"], "note": r["note"],
            "sample": sc.get("sample") or ""}


def parse(v: Any, order: str = "") -> date | None:
    """日期文字 → 日期（只取日期部分·不经时区换算）。不会看错的写法照字面读；「01/02/2026」这种按 order 读：
    dmy = 日/月/年、mdy = 月/日/年；order 为空 = 没选也没判出来 → 只有一种读法说得通（有一段 > 12）才读，否则 None（不猜）。
    读不通（月 > 12、日期不存在）→ None，绝不换一种读法。"""
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = _text(v)
    if not s:
        return None
    try:
        m = _D8.match(s)
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = _YMD.match(s)
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        p = ambiguous_parts(s)
        if p is None:
            return None
        a, b, y = p
        if order == "dmy":
            return date(y, b, a)
        if order == "mdy":
            return date(y, a, b)
        if a > 12 >= b:
            return date(y, b, a)
        if b > 12 >= a:
            return date(y, a, b)
        return None
    except ValueError:
        return None


def iso(v: Any, order: str = "") -> str:
    d = parse(v, order)
    return d.isoformat() if d else ""


__all__ = ["CHOICES", "MSG", "ORDER_CN", "ambiguous_parts", "iso", "parse", "resolve", "scan", "view"]
