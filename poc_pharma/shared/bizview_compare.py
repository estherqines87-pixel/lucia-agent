"""信息一致 / 不一致的判定。

输入是「同一个对象、同一个字段」上各来源最新的说法（`Claim`·来自 bizview.facts），输出每一对说法的关系：
  consistent        一致（口径统一后差在容差内 / 同一个意思）
  conflict          矛盾（同一步骤两种说法 / 数字日期对不上 / 新说法推翻旧说法却没有更新记录）
  different_aspect  说的是不同方面（「交付完成」与「未验收」= 流程上前后两步·不矛盾；明说了是不同步骤）
  change            变化不是冲突（新信息合理地更新了旧信息：流程往前走了 / 带了「更新自那一条」的记录）
  pending           待确认（拿不准：口径对不齐、认不出、判断服务没把握或没接——**绝不当一致放过**）

四步（与讨论全文「判定一致」一节逐条对应）：
1. 同一件事：只比同一对象同一字段（调用方保证）；说法自带「不确定是不是这个对象」（evidence.entity_confidence 低）的
   不参与比——不张冠李戴（另计「未参与比对」）；明说了是不同流程步骤（evidence.step 不同）= 不同方面。
2. 同一套字段：取值统一成数（金额 / 数量）、日期、流程位置、文字。
3. 按类型比：金额 / 价格先统一口径——币种（不同 = 待确认·不做汇率换算）、单位（元 / 千元 / 万元·重量·体积；
   认不出的不同单位 = 待确认）、含税 / 不含税（两边口径不同要有税率才换算，没税率 = 待确认；口径没写而差额正好像
   税率 = 待确认），再按容差（绝对值 / 比例取大）比；数量同理；日期按应用时区换成当天再按天数容差比；
   状态映射到流程步骤（bizview_flow）看是不是同一步骤两种说法；文字交判断服务（judge_slots.claim_agreement·
   只答选择题：一致 / 矛盾 / 不同方面 / 证据不足）——没接 / 拿不准 / 证据不足 = 待确认。
4. 时间先后：状态上新说法比旧说法往前走 = 变化；新说法退回去（旧的说已验收、新的说没验收）= 矛盾；同一时刻两种说法 = 矛盾；
   其它类型新说法带了更新记录（evidence.supersedes 指向旧那条 / evidence.revision）= 变化。
抽取把握低（confidence < 0.5）的说法判出矛盾 → 降为待确认。只读、不写任何东西；价格红线出口在调用方（bizview_conflicts）。
"""
from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from poc_pharma.shared import bizview_flow

CONSISTENT = "consistent"
CONFLICT = "conflict"
ASPECT = "different_aspect"
CHANGE = "change"
PENDING = "pending"
VERDICTS = (CONSISTENT, CONFLICT, ASPECT, CHANGE, PENDING)

# 字段类型
MONEY, PRICE, QTY, DATE, STATUS, COMMIT, TEXT = "money", "price", "qty", "date", "status", "commit", "text"
KINDS = (MONEY, PRICE, QTY, DATE, STATUS, COMMIT, TEXT)

_RE_TOTAL = re.compile(r"amount|total|sum|paid|payment|receiv|balance|deposit|invoice_amt|金额|总价|总额|合计|回款|"
                       r"付款|收款|开票额|开票金额|合同额|合同金额|欠款|定金|订金|jumlah|bayaran")
_RE_PRICE = re.compile(r"price|单价|价格|报价|折扣|discount|rebate|返点|harga|diskaun")
_RE_QTY = re.compile(r"qty|quantity|count|数量|件数|台数|箱数|kuantiti")
_RE_DATE_STRONG = re.compile(r"date|_at$|_on$|deadline|日期|截止|tarikh")
_RE_DATE = re.compile(r"due|eta|时间|交期|到期")
_RE_STATUS = re.compile(r"status|stage|state|progress|状态|阶段|进度|进展|peringkat")
_RE_COMMIT = re.compile(r"term|promise|commit|warranty|guarantee|clause|condition|sla|条款|承诺|保修|质保|付款条件|"
                        r"验收标准|约定|janji|jaminan")
DELIVERY_DATE_RE = re.compile(r"deliver|ship|due|deadline|eta|交期|交货|到货|发货|完工|截止|到期|penghantaran")

# 默认容差（企业只能调得更严·见 bizview_conflicts.SETTINGS）
DEFAULT_TOL: dict[str, float] = {"money_abs_tol": 1.0, "money_pct_tol": 0.001, "qty_tol": 0.0, "date_tol_days": 0.0}
LOW_CONF = 0.5
ENTITY_CONF_MIN = 0.6
SAME_MOMENT_S = 3600.0
# 含税 / 不含税常见税率（口径没写、差额正好像其中一个 → 待确认）
_VAT_FACTORS = (1.13, 1.09, 1.06, 1.03, 1.01, 1.10, 1.08, 1.05, 1.07, 1.16, 1.17)


@dataclass
class Claim:
    """某来源对某字段最新的说法（bizview.facts 的一条·调用方已归一）。"""
    source: str
    value: Any
    as_of: float = 0.0                     # epoch 秒；0 = 不知道
    evidence: dict[str, Any] = field(default_factory=dict)
    ref: str = ""
    aid: int | None = None
    tainted: bool = False
    confidence: float | None = None
    by_uid: int | None = None


@dataclass
class Ctx:
    """比对口径：容差 + 含税默认口径 / 税率（口径库）+ 字段名（给判断服务的题干）。"""
    tol: dict[str, float] = field(default_factory=lambda: dict(DEFAULT_TOL))
    tax_default: str = ""                  # "incl" / "excl" / ""（口径库里定过才有）
    tax_rate: float | None = None
    label: str = ""
    flow: dict[str, Any] | None = None
    judge_ok: bool = True                  # 后台让路 / 积分不够时 False → 文字一律待确认（不调判断服务）


@dataclass
class PairVerdict:
    verdict: str
    reason: str
    a: str = ""
    b: str = ""


@dataclass
class FieldVerdict:
    verdict: str                            # conflict / pending / none（没问题）
    pairs: list[PairVerdict] = field(default_factory=list)
    used: list[Claim] = field(default_factory=list)
    skipped: int = 0                        # 不确定是不是这个对象·没参与比的说法条数
    reason: str = ""


# ── 字段类型 ─────────────────────────────────────────────────────────────────
def _n(s: Any) -> str:
    return unicodedata.normalize("NFKC", str(s or "")).lower().strip()


def field_kind(name: str, hint: str = "") -> str:
    """字段名 → 类型。evidence 里显式写了 type（money/price/qty/date/status/commit/text）优先。"""
    h = _n(hint)
    if h in KINDS:
        return h
    f = _n(name)
    if _RE_STATUS.search(f):
        return STATUS
    if _RE_COMMIT.search(f):
        return COMMIT
    if _RE_DATE_STRONG.search(f):
        return DATE
    if _RE_TOTAL.search(f):
        return MONEY
    if _RE_PRICE.search(f):
        return PRICE
    if _RE_QTY.search(f):
        return QTY
    if _RE_DATE.search(f):
        return DATE
    return TEXT


def is_delivery_date(name: str) -> bool:
    return bool(DELIVERY_DATE_RE.search(_n(name)))


# ── 金额 / 数量 ──────────────────────────────────────────────────────────────
_CUR = (("rmb", "CNY"), ("cny", "CNY"), ("人民币", "CNY"), ("￥", "CNY"), ("¥", "CNY"), ("元", "CNY"),
        ("us$", "USD"), ("usd", "USD"), ("美元", "USD"), ("myr", "MYR"), ("rm", "MYR"), ("马币", "MYR"),
        ("令吉", "MYR"), ("s$", "SGD"), ("sgd", "SGD"), ("新币", "SGD"), ("a$", "AUD"), ("aud", "AUD"),
        ("澳币", "AUD"), ("eur", "EUR"), ("€", "EUR"), ("欧元", "EUR"), ("$", "USD"))
_MONEY_UNIT = {"元": 1.0, "块": 1.0, "千元": 1000.0, "千": 1000.0, "k": 1000.0, "万元": 10000.0, "万": 10000.0,
               "w": 10000.0, "百万": 1_000_000.0, "m": 1_000_000.0, "亿": 100_000_000.0}
_QTY_UNIT = {"g": ("mass", 1.0), "克": ("mass", 1.0), "kg": ("mass", 1000.0), "公斤": ("mass", 1000.0),
             "千克": ("mass", 1000.0), "斤": ("mass", 500.0), "t": ("mass", 1_000_000.0), "吨": ("mass", 1_000_000.0),
             "ml": ("vol", 1.0), "毫升": ("vol", 1.0), "l": ("vol", 1000.0), "升": ("vol", 1000.0)}
_NUM_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def _num_text(s: str) -> float | None:
    m = _NUM_RE.search(s)
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except ValueError:
        return None


def _tax_of(v: Any) -> str:
    s = _n(v)
    if not s:
        return ""
    if "不含" in s or "未含" in s or "excl" in s or "net" in s or "before tax" in s or "sebelum cukai" in s:
        return "excl"
    if "含税" in s or "incl" in s or "gross" in s or "after tax" in s or "termasuk cukai" in s or s == "含":
        return "incl"
    return ""


def money_of(c: Claim) -> tuple[float | None, dict[str, Any]]:
    """金额说法 → (数值·按「元」, {currency, tax, tax_rate})；认不出数 → (None, meta)。"""
    ev = c.evidence or {}
    raw = c.value
    meta: dict[str, Any] = {"currency": "", "tax": _tax_of(ev.get("tax")), "tax_rate": None}
    if isinstance(raw, dict):
        meta["currency"] = str(raw.get("currency") or "")
        meta["tax"] = meta["tax"] or _tax_of(raw.get("tax"))
        raw = raw.get("value", raw.get("amount"))
    cur = str(ev.get("currency") or meta["currency"] or "").upper()
    unit_mult = _MONEY_UNIT.get(_n(ev.get("unit")), 1.0)
    try:
        r: Any = ev.get("tax_rate")
        meta["tax_rate"] = float(r) if r not in (None, "") else None
        if meta["tax_rate"] is not None and meta["tax_rate"] > 1:
            meta["tax_rate"] = meta["tax_rate"] / 100.0
    except (TypeError, ValueError):
        meta["tax_rate"] = None
    if isinstance(raw, bool):
        return None, meta
    if isinstance(raw, (int, float)):
        val: float | None = float(raw)
    else:
        s = _n(raw)
        if not meta["tax"]:
            meta["tax"] = _tax_of(s)
        if not cur:
            for sym, code in _CUR:
                if sym in s:
                    cur = code
                    break
        val = _num_text(s)
        if val is not None:
            for u in sorted(_MONEY_UNIT, key=len, reverse=True):
                if re.search(r"\d\s*" + re.escape(u) + (r"(?![a-z])" if u.isascii() else ""), s):
                    unit_mult = _MONEY_UNIT[u]
                    break
    if val is None or math.isnan(val) or math.isinf(val):
        return None, meta
    meta["currency"] = cur
    return val * unit_mult, meta


def qty_of(c: Claim) -> tuple[float | None, str, float]:
    """数量说法 → (数值, 量纲, 换到基本单位的倍数)。量纲 "" = 没单位 / 认不出的单位记在 "?:单位"。"""
    raw = c.value
    unit = _n((c.evidence or {}).get("unit"))
    if isinstance(raw, dict):
        unit = unit or _n(raw.get("unit"))
        raw = raw.get("value", raw.get("qty"))
    if isinstance(raw, bool):
        return None, "", 1.0
    if isinstance(raw, (int, float)):
        val: float | None = float(raw)
    else:
        s = _n(raw)
        val = _num_text(s)
        m = re.search(r"\d\s*([a-z一-鿿]+)", s)
        if m and not unit:
            unit = m.group(1)
    if val is None:
        return None, "", 1.0
    if not unit:
        return val, "", 1.0
    if unit in _QTY_UNIT:
        dim, mult = _QTY_UNIT[unit]
        return val, dim, mult
    return val, f"?:{unit}", 1.0


def _tol_ok(a: float, b: float, abs_tol: float, pct_tol: float) -> bool:
    return abs(a - b) <= max(abs_tol, pct_tol * max(abs(a), abs(b))) + 1e-9


def _vat_like(a: float, b: float) -> bool:
    lo, hi = sorted((abs(a), abs(b)))
    if lo <= 0:
        return False
    r = hi / lo
    return any(abs(r - f) <= 0.002 for f in _VAT_FACTORS)


def compare_money(a: Claim, b: Claim, ctx: Ctx) -> PairVerdict:
    va, ma = money_of(a)
    vb, mb = money_of(b)
    if va is None or vb is None:
        return PairVerdict(PENDING, "金额认不出，没法比")
    if ma["currency"] and mb["currency"] and ma["currency"] != mb["currency"]:
        return PairVerdict(PENDING, "币种不同，不做汇率换算，请人确认")
    ta, tb = ma["tax"] or ctx.tax_default, mb["tax"] or ctx.tax_default
    abs_tol, pct = float(ctx.tol.get("money_abs_tol", 1.0)), float(ctx.tol.get("money_pct_tol", 0.001))
    if ta and tb and ta != tb:
        rate = ma["tax_rate"] or mb["tax_rate"] or ctx.tax_rate
        if not rate:
            return PairVerdict(PENDING, "一边含税一边不含税，不知道税率，没法换算")
        va_i = va * (1 + rate) if ta == "excl" else va
        vb_i = vb * (1 + rate) if tb == "excl" else vb
        if _tol_ok(va_i, vb_i, abs_tol, pct):
            return PairVerdict(CONSISTENT, "换成同一口径（含税）后一致")
        return PairVerdict(CONFLICT, "换成同一口径（含税）后金额仍对不上")
    if _tol_ok(va, vb, abs_tol, pct):
        return PairVerdict(CONSISTENT, "金额一致（在容差内）")
    if (not ta or not tb) and _vat_like(va, vb):
        return PairVerdict(PENDING, "差额正好像含税和不含税的差别，口径没写清，请人确认")
    return PairVerdict(CONFLICT, "金额对不上")


def compare_qty(a: Claim, b: Claim, ctx: Ctx) -> PairVerdict:
    va, da, fa = qty_of(a)
    vb, db, fb = qty_of(b)
    if va is None or vb is None:
        return PairVerdict(PENDING, "数量认不出，没法比")
    if da and db and da != db:
        return PairVerdict(PENDING, "单位不同，没法直接比")
    if _tol_ok(va * fa, vb * fb, float(ctx.tol.get("qty_tol", 0.0)), 0.0):
        return PairVerdict(CONSISTENT, "数量一致")
    return PairVerdict(CONFLICT, "数量对不上")


# ── 日期 ─────────────────────────────────────────────────────────────────────
_D_FULL = re.compile(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})")
_D_MD = re.compile(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]?")


def _tz() -> Any:
    try:
        from poc_pharma.shared.clock import tz
        return tz()
    except Exception:  # noqa: BLE001
        return UTC


def date_of(c: Claim) -> date | None:
    """日期说法 → 应用时区里的那一天；认不出 / 有歧义（3/11/2026 这种）→ None。"""
    raw = c.value
    if isinstance(raw, dict):
        raw = raw.get("value", raw.get("date"))
    if isinstance(raw, datetime):
        dt = raw if raw.tzinfo else raw.replace(tzinfo=UTC)
        return dt.astimezone(_tz()).date()
    if isinstance(raw, date):
        return raw
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        if raw > 1e11:
            raw = raw / 1000.0
        if raw > 1e8:
            return datetime.fromtimestamp(float(raw), UTC).astimezone(_tz()).date()
        return None
    s = _n(raw)
    if not s:
        return None
    try:
        if "t" in s and re.match(r"\d{4}-\d{2}-\d{2}t", s):
            dt = datetime.fromisoformat(s.upper().replace("Z", "+00:00"))
            dt = dt if dt.tzinfo else dt.replace(tzinfo=_tz())
            return dt.astimezone(_tz()).date()
    except ValueError:
        pass
    m = _D_FULL.search(s)
    try:
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m2 = _D_MD.search(s)
        if m2:
            year = datetime.fromtimestamp(c.as_of, UTC).astimezone(_tz()).year if c.as_of else \
                datetime.now(_tz()).year
            return date(year, int(m2.group(1)), int(m2.group(2)))
    except ValueError:
        return None
    return None


def compare_date(a: Claim, b: Claim, ctx: Ctx) -> PairVerdict:
    da, db = date_of(a), date_of(b)
    if da is None or db is None:
        return PairVerdict(PENDING, "日期认不出，没法比")
    gap = abs((da - db).days)
    if gap <= float(ctx.tol.get("date_tol_days", 0.0)):
        return PairVerdict(CONSISTENT, "日期一致")
    return PairVerdict(CONFLICT, f"日期差了 {gap} 天")


# ── 状态（流程步骤）────────────────────────────────────────────────────────────
def compare_status(a: Claim, b: Claim, ctx: Ctx) -> PairVerdict | None:
    """两句状态说法按流程位置比；任一句认不出 → None（交文字判断）。"""
    flow = ctx.flow or bizview_flow.flow_map()
    ca, cb = bizview_flow.parse_status(_text(a.value), flow), bizview_flow.parse_status(_text(b.value), flow)
    if not ca or not cb:
        return None
    da, na = bizview_flow.position(ca)
    db, nb = bizview_flow.position(cb)
    if da >= na or db >= nb:
        return None
    names = [str(st.get("name") or st.get("key")) for st in bizview_flow.steps(flow)]
    # a 说做完到 da，b 说从 nb 起没做完（nb ≤ da）→ 同一步骤两种说法；反过来同理
    if da >= nb or db >= na:
        a_ahead = da >= nb
        step = names[nb] if a_ahead else names[na]
        newer_ahead = _newer(a, b) if a_ahead else _newer(b, a)
        if newer_ahead is True:
            return PairVerdict(CHANGE, f"「{step}」这一步往前走了：新说法更新了旧说法，是变化不是冲突")
        return PairVerdict(CONFLICT, f"同一步骤「{step}」两种说法")
    if (da, min(na, 10_000)) == (db, min(nb, 10_000)):
        return PairVerdict(CONSISTENT, "流程位置一致")
    return PairVerdict(ASPECT, "说的是流程上不同的步骤，可以同时成立")


def _newer(x: Claim, y: Claim) -> bool | None:
    """x 是不是明显比 y 新（差一小时以上）；时间不知道 → None（当同一时刻·从严）。"""
    if not x.as_of or not y.as_of:
        return None
    if x.as_of - y.as_of > SAME_MOMENT_S:
        return True
    if y.as_of - x.as_of > SAME_MOMENT_S:
        return False
    return None


def _text(v: Any) -> str:
    if isinstance(v, dict):
        v = v.get("value", v.get("text", v))
    if isinstance(v, (list, tuple)):
        return "、".join(str(x) for x in v)
    return str(v if v is not None else "")


# ── 文字 ─────────────────────────────────────────────────────────────────────
_JUDGE_MAP = {"consistent": CONSISTENT, "conflict": CONFLICT, "different_aspect": ASPECT, "insufficient": PENDING}


async def compare_text(a: Claim, b: Claim, ctx: Ctx) -> PairVerdict:
    ta, tb = _text(a.value).strip(), _text(b.value).strip()
    if not ta or not tb:
        return PairVerdict(PENDING, "有一边没说具体内容")
    if re.sub(r"\W+", "", _n(ta)) == re.sub(r"\W+", "", _n(tb)):
        return PairVerdict(CONSISTENT, "说法相同")
    if not ctx.judge_ok:
        return PairVerdict(PENDING, "文字说法不同，这次没做语义判断，请人确认")
    got: str | None = None
    try:
        from poc_pharma.shared import judge_slots
        got = await judge_slots.claim_agreement(ctx.label or "同一件事", ta, tb)
    except Exception:  # noqa: BLE001 - 判断服务非承重：出错 = 待确认
        got = None
    v = _JUDGE_MAP.get(got or "", PENDING)
    reason = {CONSISTENT: "两种说法意思相同", CONFLICT: "两种说法对同一件事说得不一样",
              ASPECT: "两种说法说的是不同方面", PENDING: "文字说法拿不准，请人确认"}[v]
    return PairVerdict(v, reason)


# ── 一对 / 一组 ───────────────────────────────────────────────────────────────
async def compare_pair(kind: str, a: Claim, b: Claim, ctx: Ctx) -> PairVerdict:
    ea, eb = a.evidence or {}, b.evidence or {}
    sa, sb = _n(ea.get("step")), _n(eb.get("step"))
    if sa and sb and sa != sb:
        return _named(PairVerdict(ASPECT, "明说了是不同的流程步骤"), a, b)
    if kind in (MONEY, PRICE):
        pv = compare_money(a, b, ctx)
    elif kind == QTY:
        pv = compare_qty(a, b, ctx)
    elif kind == DATE:
        pv = compare_date(a, b, ctx)
    elif kind == STATUS:
        pv = compare_status(a, b, ctx) or await compare_text(a, b, ctx)
    else:
        pv = await compare_text(a, b, ctx)
    if pv.verdict == CONFLICT and kind != STATUS:
        newer, older = (b, a) if _newer(b, a) else ((a, b) if _newer(a, b) else (None, None))
        if newer is not None and older is not None:
            sup = str((newer.evidence or {}).get("supersedes") or "")
            if (sup and sup == older.ref) or (newer.evidence or {}).get("revision"):
                pv = PairVerdict(CHANGE, "新说法带了更新记录，是变化不是冲突")
    if pv.verdict == CONFLICT and any(c.confidence is not None and c.confidence < LOW_CONF for c in (a, b)):
        pv = PairVerdict(PENDING, pv.reason + "；但有一边抽取得不确定，请人确认")
    return _named(pv, a, b)


def _named(pv: PairVerdict, a: Claim, b: Claim) -> PairVerdict:
    pv.a, pv.b = a.source, b.source
    return pv


def latest_by_source(claims: list[Claim]) -> list[Claim]:
    """每个来源只留最新一条（同一来源自己改了口 = 以新的为准，不算冲突）。"""
    best: dict[str, Claim] = {}
    for c in claims:
        cur = best.get(c.source)
        if cur is None or (c.as_of, c.aid or 0) > (cur.as_of, cur.aid or 0):
            best[c.source] = c
    return sorted(best.values(), key=lambda c: (c.as_of, c.source))


def after_last_human(claims: list[Claim]) -> list[Claim]:
    """人拍过板的（source=human 最新那条）之前的说法都算被定过了：只比它和它之后出来的。"""
    hs = [c for c in claims if c.source == "human"]
    if not hs:
        return claims
    last = max(hs, key=lambda c: (c.as_of, c.aid or 0))
    return [c for c in claims if c is last or c.as_of > last.as_of]


def entity_uncertain(c: Claim) -> bool:
    ev = c.evidence or {}
    for k in ("entity_confidence", "match_confidence"):
        v = ev.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and float(v) < ENTITY_CONF_MIN:
            return True
    return False


async def judge_field(kind: str, claims: list[Claim], ctx: Ctx, *, max_sources: int = 6) -> FieldVerdict:
    """一组说法 → 字段结论：有一对矛盾 = conflict；否则有一对拿不准 = pending；都没问题 = none。"""
    usable = [c for c in claims if not entity_uncertain(c)]
    skipped = len(claims) - len(usable)
    latest = after_last_human(latest_by_source(usable))[-max_sources:]
    if len(latest) < 2:
        return FieldVerdict("none", used=latest, skipped=skipped, reason="只有一个来源")
    pairs: list[PairVerdict] = []
    for i in range(len(latest)):
        for j in range(i + 1, len(latest)):
            pairs.append(await compare_pair(kind, latest[i], latest[j], ctx))
    vs = {p.verdict for p in pairs}
    if CONFLICT in vs:
        out = "conflict"
    elif PENDING in vs:
        out = "pending"
    else:
        out = "none"
    reason = next((p.reason for p in pairs if p.verdict == CONFLICT), "") or \
        next((p.reason for p in pairs if p.verdict == PENDING), "")
    return FieldVerdict(out, pairs, latest, skipped, reason)


def to_epoch(v: Any) -> float:
    """时间戳归一成 epoch 秒：数 / datetime / ISO 文字；认不出 → 0。"""
    if v is None or isinstance(v, bool):
        return 0.0
    if isinstance(v, (int, float)):
        x = float(v)
        return x / 1000.0 if x > 1e11 else x
    if isinstance(v, datetime):
        return (v if v.tzinfo else v.replace(tzinfo=UTC)).timestamp()
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day, tzinfo=_tz()).timestamp()
    s = str(v).strip()
    if not s:
        return 0.0
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return (dt if dt.tzinfo else dt.replace(tzinfo=UTC)).timestamp()
    except ValueError:
        return 0.0


def claim_from_fact(f: dict[str, Any]) -> Claim | None:
    """bizview.facts 的一条 → Claim（字段名照约定·多认几个别名，C1 实现细节不一致时也能读）。"""
    if not isinstance(f, dict):
        return None
    src = str(f.get("source") or "").strip()
    if not src:
        return None
    ev = f.get("evidence")
    conf = f.get("confidence")
    aid = f.get("id", f.get("assertion_id"))
    try:
        aid_i = int(aid) if aid is not None else None
    except (TypeError, ValueError):
        aid_i = None
    by = f.get("by_uid")
    return Claim(source=src[:60], value=f.get("value"),
                 as_of=to_epoch(f.get("as_of") or f.get("recorded_at") or f.get("created_at")),
                 evidence=dict(ev) if isinstance(ev, dict) else {}, ref=str(f.get("source_ref") or "")[:120],
                 aid=aid_i, tainted=bool(f.get("tainted")),
                 confidence=float(conf) if isinstance(conf, (int, float)) and not isinstance(conf, bool) else None,
                 by_uid=int(by) if isinstance(by, int) and not isinstance(by, bool) else None)


def days_between(t1: float, t2: float) -> float:
    return abs(t2 - t1) / 86400.0 if t1 and t2 else 0.0


def ago_days(t: float, now: float | None = None) -> int:
    if not t:
        return 0
    n = now if now is not None else datetime.now(UTC).timestamp()
    return max(0, int((n - t) // 86400))


def fmt_day(t: float) -> str:
    if not t:
        return ""
    return datetime.fromtimestamp(t, UTC).astimezone(_tz()).strftime("%m-%d")


__all__ = ["CONSISTENT", "CONFLICT", "ASPECT", "CHANGE", "PENDING", "Claim", "Ctx", "PairVerdict", "FieldVerdict",
           "field_kind", "compare_pair", "judge_field", "claim_from_fact", "to_epoch"]
