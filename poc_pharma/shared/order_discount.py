"""「这一张报价单再让价」的文字判定（英文客户批）——纯函数，零 IO，绝不抛。

两件事：
1. `discount_pcts(text)`：一句话里写了哪些折扣数（百分比）。认「5% / 5％ / 5 个点 / 五个点 / 5 percent / 5 peratus」与
   「95 折 / 9.5 折 / 九五折 / 九折」（N 折 → 100 − N×10 或 100 − N）。只认带单位的写法——光秃秃的「5 点」（几点钟）不算。
   用途：报价单「本单特批折扣」核对本轮批过的那张审批单写着的是不是同一个折扣（见 agents/sales/capabilities/special_discount）；
   `figures` / `covers` 还分清这个数是让价 / 折扣，还是返点（批过的「返 3 个点 / rebate 3%」不放行「再让 3% / 3% off」·老板要另批）；
2. `is_order_discount(text)`：这句话是不是**针对一张报价单 / 这一单**的让价（「这单再让 5 个点」「再打 95 折」
   「another 5% off this order」「diskaun tambahan 5%」）——对话中枢分拣时直接派给出报价单的 Aria（不派 Iris）。
   长期价格（「以后都按 80 块」「from now on」「harga perjanjian」）不算：长期协议价照旧归 Iris。

只看用户自己说的话（调用方先去掉附件读取内容）；判不出 → 空集合 / False（调用方走原来的路）。
"""
from __future__ import annotations

import re

_NUM = r"(\d+(?:\.\d+)?)"
# 带单位的百分比：% ％ / 个点 / percent / per cent / pct / peratus
_PCT_RE = re.compile(_NUM + r"\s*(?:%|％|个点|個點|(?:percent|per\s+cent|pct|peratus)\b)", re.I)
_CN_PCT_RE = re.compile(r"(?<![一二两三四五六七八九十零])([一二两三四五六七八九十]{1,3})\s*(?:个点|個點)")
# N 折（9 折 = 让 10%；95 折 = 让 5%；9.5 折 = 让 5%）
_ZHE_RE = re.compile(_NUM + r"\s*折")
_CN_ZHE_RE = re.compile(r"(?<![一二三四五六七八九零十])([一二三四五六七八九][一二三四五六七八九零]?)\s*折")
_CN_DIGIT = {"零": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_int(s: str) -> int | None:
    """一 ~ 九十九（「五」「十」「十五」「二十」「二十五」）；别的写法 → None。"""
    if not s:
        return None
    if "十" in s:
        a, _, b = s.partition("十")
        if (a and a not in _CN_DIGIT) or (b and b not in _CN_DIGIT) or "十" in b:
            return None
        return (_CN_DIGIT[a] if a else 1) * 10 + (_CN_DIGIT[b] if b else 0)
    if len(s) == 1:
        return _CN_DIGIT.get(s)
    return None


def _zhe_pct(v: float) -> float | None:
    if 0 < v < 10:
        return round(100 - v * 10, 4)
    if 10 <= v < 100:
        return round(100 - v, 4)
    return None


DISCOUNT, REBATE, UNKNOWN = "discount", "rebate", "unknown"
# 这个数是「让价 / 折扣」还是「返点」。先看数后面紧跟的（英文「5% off / 5% rebate」、中文「5% 折扣 / 5 个点的返点」），
# 再看数前面最近的那个词（中文「让 5 个点 / 返 3 个点」）；都没有 → 说不清（unknown）。同一处两种词都在、一样近 → 当返
# 点（从严）。
_DISC_WORDS = (r"让利|让价|折让|让|优惠|便宜|降价|(?<!下)降|减价|少收|折扣|打折|"
               r"discount|markdown|\boff\b|diskaun|potongan")
_REBATE_WORDS = (r"返点|返利|返现|返佣|返|回扣|回佣|佣金|提成|"
                 r"rebate|rebat|kick-?back|commission|cash\s*back|komisen|wang\s+kopi|duit\s+kopi")
_PRE_DISC = re.compile(_DISC_WORDS, re.I)
_PRE_REBATE = re.compile(_REBATE_WORDS, re.I)
_POST_DISC = re.compile(r"^\s*(?:的\s*)?(?:more\s+)?(?:off\b|discount|折扣|优惠|让利|diskaun|potongan)", re.I)
_POST_REBATE = re.compile(r"^\s*(?:的\s*)?(?:rebate|rebat|返点|返利|返现|返佣|回扣|佣金|提成|cash\s*back|kick-?back|"
                          r"commission|komisen)", re.I)
_PRE_WIN = 24
_POST_WIN = 16
_CLAUSE = re.compile(r"[，,、；;。！!？?\n]|\.\s")   # 前面那个词只认同一小句里的（「让 5 个点、税 6%」的 6 不算让价）


def _kind(t: str, start: int, end: int) -> str:
    post = t[end:end + _POST_WIN]
    if _POST_REBATE.search(post):
        return REBATE
    if _POST_DISC.search(post):
        return DISCOUNT
    pre = _CLAUSE.split(t[max(0, start - _PRE_WIN):start])[-1]
    d = max((m.end() for m in _PRE_DISC.finditer(pre)), default=-1)
    r = max((m.end() for m in _PRE_REBATE.finditer(pre)), default=-1)
    if r < 0 and d < 0:
        return UNKNOWN
    return REBATE if r >= d else DISCOUNT


def figures(text: object) -> list[tuple[float, str]]:
    """一句话里写着的百分比数各是什么：[(让多少 %, discount / rebate / unknown)]。「N 折」本身就是折扣。坏输入 → []。"""
    out: list[tuple[float, str]] = []
    try:
        t = str(text or "")
        for m in _PCT_RE.finditer(t):
            v = float(m.group(1))
            if 0 < v < 100:
                out.append((round(v, 4), _kind(t, m.start(), m.end())))
        for m in _CN_PCT_RE.finditer(t):
            iv = _cn_int(m.group(1))
            if iv is not None and 0 < iv < 100:
                out.append((float(iv), _kind(t, m.start(), m.end())))
        for m in _ZHE_RE.finditer(t):
            p = _zhe_pct(float(m.group(1)))
            if p is not None and p > 0:
                out.append((p, DISCOUNT))
        for m in _CN_ZHE_RE.finditer(t):
            digits = "".join(str(_CN_DIGIT[c]) for c in m.group(1))
            p = _zhe_pct(float(digits))
            if p is not None and p > 0:
                out.append((p, DISCOUNT))
    except Exception:  # noqa: BLE001
        return []
    return out


def discount_pcts(text: object) -> set[float]:
    """一句话里写着的百分比数（不分让价 / 返点）。没有 / 坏输入 → 空集合。"""
    return {v for v, _k in figures(text)}


def covers(text: object, pct: object) -> bool:
    """这句话**明说是折扣 / 让价**的数恰好只有一个、而且就是 pct → True。
    - 返点类的数（「返 3 个点」「rebate 3%」）不算折扣——返点批过的单不放行本单特批折扣（老板要另批）；
    - 说不清是什么的数（「税 6%」「给 5 个点」）只要不是 pct 就不放行（宁可让人再批一次）；
    - 一个折扣数都没写 → False。"""
    try:
        want = round(float(pct), 4)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False
    figs = figures(text)
    disc = {v for v, k in figs if k == DISCOUNT}
    other = {v for v, k in figs if k == UNKNOWN}
    return (len(disc) == 1 and abs(next(iter(disc)) - want) < 1e-6
            and all(abs(v - want) < 1e-6 for v in other))


# ── 「这一单再让价」判定 ──────────────────────────────────────────────────────────────
_N = r"[\d一二两三四五六七八九十\.]+"
_ZH_DISC = re.compile(
    r"再\s*(?:让(?:利)?|便宜|优惠|降|减|少|打)\s*" + _N + r"\s*(?:个点|個點|%|％|折)"
    r"|(?:让(?:利)?|便宜|优惠|降价?|减|少收?)\s*" + _N + r"\s*(?:个点|個點|%|％)"
    r"|打\s*" + _N + r"\s*折"
    r"|特批(?:折扣|让价|让利|优惠|降价)")
_ZH_ORDER = re.compile(r"这单|这一单|本单|此单|该单|这个单|这笔|这张(?:报价)?单|这份报价|这次(?:的)?(?:报价|订单)|这个(?:订单|报价)|刚才(?:那张|那份|的)?报价")
_ZH_AGAIN = re.compile(r"再\s*(?:让|便宜|优惠|降|减|少|打)")
_EN_DISC = re.compile(
    r"\b(?:another|an?\s+(?:extra|additional|further)|extra|additional|further)\s+\d+(?:\.\d+)?\s*(?:%|percent\b|per\s+cent\b)"
    r"|\d+(?:\.\d+)?\s*(?:%|percent\b|per\s+cent\b)\s*(?:more\s+)?(?:off|discount)\b[^.?!\n]{0,40}?\b(?:this|the|that)\s+(?:order|quote|quotation|deal)\b"
    r"|\b(?:special|extra|additional)\s+discount\b[^.?!\n]{0,40}?\b(?:this|the|that)\s+(?:order|quote|quotation|deal)\b"
    r"|\bdiscount\s+(?:on|for)\s+(?:this|the|that)\s+(?:order|quote|quotation|deal)\b", re.I)
_MS_DISC = re.compile(
    r"\bdiskaun\s+(?:tambahan|lagi|khas)\b|\d+(?:\.\d+)?\s*(?:%|peratus\b)\s*lagi\b"
    r"|\bdiskaun\b[^.?!\n]{0,40}?\b(?:sebut\s+harga|pesanan|tempahan)\s+ini\b", re.I)
# 长期价格（归 Iris 的协议价 / 正常价），出现就不算「这一单」
_LONG_TERM = re.compile(
    r"以后|往后|今后|长期|一直|每次|每单|所有订单|协议价|都按|永久"
    r"|\b(?:from\s+now\s+on|going\s+forward|in\s+(?:the\s+)?future|always|every\s+order|all\s+(?:future\s+)?orders"
    r"|agreement\s+price|agreed\s+price|contract\s+price|standing\s+price|permanent(?:ly)?)\b"
    r"|\b(?:mulai\s+sekarang|seterusnya|untuk\s+semua\s+pesanan|setiap\s+pesanan|harga\s+perjanjian|sentiasa|kekal)\b",
    re.I)
# 一句里还有别的事（交给分拣员拆）——这里不抢
_MULTI = re.compile(r"然后|另外|顺便|同时|以及|还有|再帮|第[一二三]|[①②③]"
                    r"|\b(?:also|and\s+then|as\s+well\s+as|plus\s+(?:check|send|make))\b|\b(?:juga|kemudian|selain\s+itu)\b",
                    re.I)


def is_order_discount(text: object) -> bool:
    """「针对一张报价单的让价」→ True（派 Aria）；长期价格 / 一句里还有别的事 / 判不出 → False。"""
    try:
        t = str(text or "").strip()
        if not t or len(t) > 600 or _LONG_TERM.search(t) or _MULTI.search(t):
            return False
        if _EN_DISC.search(t) or _MS_DISC.search(t):
            return True
        if not _ZH_DISC.search(t):
            return False
        # 中文：点名「这单 / 本单 / 这张报价单…」，或「再让 / 再打…折」（接着刚出的那张单说）
        return bool(_ZH_ORDER.search(t) or _ZH_AGAIN.search(t) or "特批" in t)
    except Exception:  # noqa: BLE001
        return False


__all__ = ["covers", "discount_pcts", "is_order_discount"]
