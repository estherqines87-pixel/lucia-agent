"""ERP 之上的经营增值（C8）·纯计算核心：经营异常 / 补货建议 / 应收账龄与催收优先级 / 采购比价。

**判定全是确定性计算**（公式 + 阈值·不调模型·不查库），输入是 `insights_data` 整理好的统一记录；AI 只在别处负责把结论讲清楚。
本模块只许标准库，便于单测与反跑。

统一记录（都是 dict·金额一律 Decimal·日期一律 datetime.date）：
  order    {ref, customer, amount, date, status, returned, source}          订单（Lucia 订单 / 电商订单 / 导入的销售单汇总）
  line     {date, customer, item, code, qty, amount, cost, returned_qty, source}   销售明细（导入的销售单 / 电商订单商品）
  payment  {order_ref, customer, order_date, paid_date, amount}             回款（收款对账里配上的流水）
  ar       {customer, ref, amount, issued, due, source, hidden}             应收（导入的应收表 / 没标回款的订单）
  stock    {item, code, stock, in_transit, safety, unit, source}            库存（导入的库存表优先 / Lucia 产品库存）
  purchase {date, supplier, item, code, qty, unit_price, lead_days, currency, source}   采购（导入的采购记录 / 确认过的单据）

阈值：平台定默认值与上下限（`PARAMS`），企业只能在上下限之内调严或调松（`clamp_cfg`）。
价格红线：本模块不判受管制品——调用方传 `restricted(item) -> bool`（宽名单·读不到 = 一律当受管制）；命中的品**不出任何金额 / 单价 / 毛利**，
数量照给（与库存分析同口径）。
"""
from __future__ import annotations

import math
import re
import statistics
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

# ── 阈值：key → (默认, 下限, 上限, 界面名) ─────────────────────────────────────────────
PARAMS: dict[str, tuple[float, float, float, str]] = {
    "margin_window_days": (30, 7, 90, "毛利率对比的时间窗（天）"),
    "margin_drop_pts": (3.0, 1.0, 20.0, "毛利率下降多少个百分点算异常"),
    "margin_min_revenue": (1000, 0, 10_000_000, "时间窗内销售额至少多少才比较"),
    "silent_factor": (2.0, 1.5, 5.0, "超过平时下单间隔的几倍算不下单"),
    "silent_min_days": (14, 7, 120, "至少多少天没下单才提醒"),
    "silent_min_orders": (4, 3, 50, "客户至少下过几单才按频率判断"),
    "pay_slow_days": (7, 3, 60, "回款天数比以前多出多少天算变慢"),
    "pay_slow_ratio": (1.3, 1.1, 3.0, "回款天数是以前的几倍算变慢"),
    "pay_min_samples": (5, 3, 100, "每段至少几笔回款才比较"),
    "sku_window_days": (14, 7, 60, "单品销量对比的时间窗（天）"),
    "sku_spike_ratio": (2.0, 1.3, 10.0, "销量是平时的几倍算暴涨"),
    "sku_drop_ratio": (0.4, 0.05, 0.8, "销量跌到平时的几成以下算暴跌"),
    "sku_min_base": (10, 1, 100_000, "平时每个时间窗至少卖多少件才判断"),
    "return_window_days": (30, 7, 90, "退货率对比的时间窗（天）"),
    "return_rise_pts": (3.0, 1.0, 30.0, "退货率上升多少个百分点算异常"),
    "return_min_orders": (20, 5, 10_000, "每段至少几单才比较退货率"),
    "restock_window_days": (30, 7, 180, "按最近多少天的销量算速度"),
    "restock_lead_days": (7, 1, 120, "没有交期记录时按几天到货算"),
    "restock_safety_days": (7, 0, 90, "没填安全库存时按几天销量留安全库存"),
    "restock_cover_days": (30, 7, 180, "一次补货够卖多少天"),
    "check_hours": (12, 1, 168, "多久自动检查一次（小时）"),
    "cooldown_days": (7, 1, 90, "同一件事多少天内只提醒一次"),
}
FLOAT_PARAMS = frozenset({"margin_drop_pts", "silent_factor", "pay_slow_ratio", "sku_spike_ratio", "sku_drop_ratio",
                          "return_rise_pts"})
INT_PARAMS = frozenset(PARAMS) - FLOAT_PARAMS

KIND_CN = {"margin": "毛利率下降", "silent": "客户突然不下单", "pay_slow": "回款变慢", "sku_spike": "单品销量暴涨",
           "sku_drop": "单品销量暴跌", "returns": "退货率上升", "restock": "需要补货"}
CLOSED_STATUS = frozenset({"paid", "completed", "cancelled", "refunded", "closed", "draft"})
RETURN_STATUS = frozenset({"refunded", "refunding", "returned", "return"})
BUCKETS = ("0-30", "31-60", "61-90", "90+")
HIDDEN = "【依规不显示】"
_Q2 = Decimal("0.01")


def defaults() -> dict[str, float]:
    return {k: (int(v[0]) if k in INT_PARAMS else float(v[0])) for k, v in PARAMS.items()}


def clamp_cfg(raw: dict[str, Any] | None) -> dict[str, float]:
    """企业设置 → 生效阈值：没设的取平台默认；设了的夹到平台上下限之内（只能在范围里调严或调松）；认不出的丢掉。"""
    out = defaults()
    for k, v in (raw or {}).items():
        if k not in PARAMS:
            continue
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(f):
            continue
        _d, lo, hi, _n = PARAMS[k]
        f = max(lo, min(hi, f))
        out[k] = int(round(f)) if k in INT_PARAMS else round(f, 3)
    return out


# ── 小工具 ─────────────────────────────────────────────────────────────────────
def norm_name(s: Any) -> str:
    """品名 / 客户名 / 供应商名归一（全角半角、空白、括号、大小写一样）——用来把不同来源的同一个东西对上。"""
    t = unicodedata.normalize("NFKC", str(s or "")).lower()
    return re.sub(r"[\s()（）\[\]【】·._\-—,，/]+", "", t)


def money(d: Decimal | None) -> str | None:
    return None if d is None else str(d.quantize(_Q2, rounding=ROUND_HALF_UP))


def qstr(d: Any) -> str:
    """数量 → 文字（去掉多余的 0·不用科学计数法：150 不写成 1.5E+2）。"""
    v = _dec(d)
    if v is None:
        return ""
    t = format(v.normalize(), "f")
    return t if t != "-0" else "0"


def pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def _dec(v: Any) -> Decimal | None:
    if v is None or v == "":
        return None
    try:
        d = Decimal(str(v))
    except Exception:  # noqa: BLE001
        return None
    return d if d.is_finite() else None


def _days(a: date, b: date) -> int:
    return (a - b).days


def _never(_item: str) -> bool:
    return False


# ═══════════════════════════ C8-1 经营异常（五类确定性检测）═══════════════════════════
def _hit(key: str, kind: str, severity: str, title: str, subject: str, facts: dict[str, Any],
         evidence: list[str], hidden: bool = False) -> dict[str, Any]:
    return {"key": key, "kind": kind, "kind_cn": KIND_CN[kind], "severity": severity, "title": title,
            "subject": subject, "facts": facts, "evidence": evidence, "hidden": hidden}


def detect_margin_drop(lines: list[dict[str, Any]], cfg: dict[str, float], today: date,
                       restricted: Callable[[str], bool] = _never) -> list[dict[str, Any]]:
    """毛利率下降：最近一个时间窗 vs 上一个时间窗（同长）·只算同时有金额和成本的明细。
    毛利率 = (Σ金额 − Σ成本) ÷ Σ金额；两段销售额都 ≥ 门槛才比；下降 ≥ 阈值百分点 → 命中，≥ 2 倍阈值 → 高。
    明细里点名掉得最多的品（受管制品不点名金额·整体数字照算：跨品汇总反推不出单价）。"""
    w = int(cfg["margin_window_days"])
    cur_lo, prev_lo = today - timedelta(days=w), today - timedelta(days=2 * w)
    seg: dict[str, dict[str, Decimal]] = {"cur": defaultdict(Decimal), "prev": defaultdict(Decimal)}
    per_item: dict[str, dict[str, list[Decimal]]] = defaultdict(lambda: {"cur": [Decimal(0), Decimal(0)],
                                                                         "prev": [Decimal(0), Decimal(0)]})
    names: dict[str, str] = {}
    for ln in lines:
        amt, cost, d = _dec(ln.get("amount")), _dec(ln.get("cost")), ln.get("date")
        if amt is None or cost is None or not isinstance(d, date) or amt <= 0:
            continue
        part = "cur" if cur_lo < d <= today else ("prev" if prev_lo < d <= cur_lo else "")
        if not part:
            continue
        seg[part]["amt"] += amt
        seg[part]["cost"] += cost
        k = norm_name(ln.get("code") or ln.get("item"))
        names.setdefault(k, str(ln.get("item") or ln.get("code") or ""))
        per_item[k][part][0] += amt
        per_item[k][part][1] += cost
    ca, pa = seg["cur"]["amt"], seg["prev"]["amt"]
    floor = Decimal(str(cfg["margin_min_revenue"]))
    if ca <= 0 or pa <= 0 or ca < floor or pa < floor:
        return []
    cm = float((ca - seg["cur"]["cost"]) / ca)
    pm = float((pa - seg["prev"]["cost"]) / pa)
    drop = (pm - cm) * 100
    thr = float(cfg["margin_drop_pts"])
    if drop < thr:
        return []
    movers = []
    for k, v in per_item.items():
        (a1, c1), (a0, c0) = v["cur"], v["prev"]
        if a1 > 0 and a0 > 0:
            movers.append((float((a0 - c0) / a0) - float((a1 - c1) / a1), k))
    movers.sort(reverse=True)
    ev = [f"最近 {w} 天毛利率 {pct(cm)}，前 {w} 天 {pct(pm)}，下降 {drop:.1f} 个百分点"]
    for delta, k in movers[:3]:
        if delta <= 0:
            break
        nm = names.get(k, k)
        if restricted(nm):
            ev.append(f"「{nm}」是受管制品类，毛利细节依规不显示")
        else:
            ev.append(f"「{nm}」毛利率下降 {delta * 100:.1f} 个百分点")
    facts = {"window_days": w, "margin_now": pct(cm), "margin_before": pct(pm), "drop_pts": f"{drop:.1f}",
             "threshold_pts": f"{thr:.1f}"}
    sev = "high" if drop >= 2 * thr else "mid"
    return [_hit("margin:all", "margin", sev, f"最近 {w} 天毛利率下降 {drop:.1f} 个百分点", "", facts, ev)]


def detect_silent_customers(orders: list[dict[str, Any]], cfg: dict[str, float], today: date,
                            limit: int = 20) -> list[dict[str, Any]]:
    """客户突然不下单（相对他自己的历史频率）：近一年至少下过 N 单的客户，平时下单间隔取中位数 m，
    距上一单 d 天；d ≥ max(最少天数, m × 倍数) → 命中；d ≥ 2 × 门槛 → 高。按 d ÷ m 从大到小。"""
    since = today - timedelta(days=365)
    by_c: dict[str, list[date]] = defaultdict(list)
    shown: dict[str, str] = {}
    for o in orders:
        d, c = o.get("date"), str(o.get("customer") or "").strip()
        if not c or not isinstance(d, date) or d < since or d > today or o.get("returned"):
            continue
        k = norm_name(c)
        by_c[k].append(d)
        shown.setdefault(k, c)
    out = []
    min_n, factor, min_days = int(cfg["silent_min_orders"]), float(cfg["silent_factor"]), int(cfg["silent_min_days"])
    for k, ds in by_c.items():
        days = sorted(set(ds))
        if len(days) < min_n:
            continue
        gaps = [_days(b, a) for a, b in zip(days, days[1:], strict=False) if _days(b, a) > 0]
        if len(gaps) < min_n - 1:
            continue
        m = statistics.median(gaps)
        since_last = _days(today, days[-1])
        bar = max(min_days, m * factor)
        if since_last < bar:
            continue
        sev = "high" if since_last >= 2 * bar else "mid"
        name = shown[k]
        facts = {"customer": name, "usual_gap_days": f"{m:.0f}", "days_since_last": since_last,
                 "last_order": days[-1].isoformat(), "orders_last_year": len(days)}
        ev = [f"「{name}」近一年下过 {len(days)} 单，平时约每 {m:.0f} 天下一单",
              f"上一单是 {days[-1].isoformat()}，已经 {since_last} 天没下单"]
        out.append((since_last / max(m, 1), _hit(f"silent:{k}", "silent", sev,
                                                  f"「{name}」已经 {since_last} 天没下单（平时约每 {m:.0f} 天一单）",
                                                  name, facts, ev)))
    out.sort(key=lambda x: -x[0])
    return [h for _s, h in out[:limit]]


def detect_payment_slowdown(payments: list[dict[str, Any]], cfg: dict[str, float], today: date,
                            limit: int = 10) -> list[dict[str, Any]]:
    """回款变慢：回款天数 = 到账日 − 下单日。整体：最近 90 天到账的 vs 再往前 90 天的中位数；
    多出 ≥ 阈值天且 ≥ 阈值倍数 → 命中。单个客户：最近 3 笔平均 vs 更早的平均，同口径。"""
    rows = []
    for p in payments:
        od, pd = p.get("order_date"), p.get("paid_date")
        if not isinstance(od, date) or not isinstance(pd, date) or pd < od or pd > today:
            continue
        rows.append((pd, _days(pd, od), str(p.get("customer") or "").strip()))
    n_min, add, ratio = int(cfg["pay_min_samples"]), float(cfg["pay_slow_days"]), float(cfg["pay_slow_ratio"])
    out: list[dict[str, Any]] = []
    cur = [d for pd, d, _c in rows if pd > today - timedelta(days=90)]
    prev = [d for pd, d, _c in rows if today - timedelta(days=180) < pd <= today - timedelta(days=90)]
    if len(cur) >= n_min and len(prev) >= n_min:
        mc, mp = statistics.median(cur), statistics.median(prev)
        if mc - mp >= add and mc >= mp * ratio:
            sev = "high" if mc - mp >= 2 * add else "mid"
            facts = {"median_days_now": f"{mc:.0f}", "median_days_before": f"{mp:.0f}", "samples_now": len(cur),
                     "samples_before": len(prev)}
            out.append(_hit("pay_slow:all", "pay_slow", sev,
                            f"整体回款变慢：最近 90 天平均 {mc:.0f} 天到账，之前是 {mp:.0f} 天", "", facts,
                            [f"最近 90 天 {len(cur)} 笔回款，回款天数中位数 {mc:.0f} 天",
                             f"再往前 90 天 {len(prev)} 笔，中位数 {mp:.0f} 天"]))
    by_c: dict[str, list[tuple[date, int]]] = defaultdict(list)
    shown: dict[str, str] = {}
    for pd, d, c in rows:
        if c:
            by_c[norm_name(c)].append((pd, d))
            shown.setdefault(norm_name(c), c)
    per = []
    for k, items in by_c.items():
        items.sort()
        if len(items) < 6:
            continue
        recent = [d for _p, d in items[-3:]]
        early = [d for _p, d in items[:-3]]
        ar, ae = sum(recent) / len(recent), sum(early) / len(early)
        if ar - ae >= add and ar >= ae * ratio:
            name = shown[k]
            sev = "high" if ar - ae >= 2 * add else "mid"
            facts = {"customer": name, "avg_days_recent": f"{ar:.0f}", "avg_days_before": f"{ae:.0f}"}
            per.append((ar - ae, _hit(f"pay_slow:{k}", "pay_slow", sev,
                                      f"「{name}」回款变慢：最近 3 笔平均 {ar:.0f} 天到账，以前平均 {ae:.0f} 天",
                                      name, facts, [f"「{name}」最近 3 笔回款平均 {ar:.0f} 天",
                                                    f"更早的 {len(early)} 笔平均 {ae:.0f} 天"])))
    per.sort(key=lambda x: -x[0])
    return out + [h for _s, h in per[:limit]]


def detect_sku_anomaly(lines: list[dict[str, Any]], cfg: dict[str, float], today: date,
                       limit: int = 10) -> list[dict[str, Any]]:
    """单品销量异常：最近一个时间窗的销量 vs 之前 6 个同长时间窗销量的中位数（平时）。
    平时 ≥ 门槛：最近 ≥ 平时 × 暴涨倍数 → 暴涨；最近 ≤ 平时 × 暴跌比例 → 暴跌。只看数量（不涉金额）。"""
    w = int(cfg["sku_window_days"])
    k_win = 6
    qty: dict[str, list[Decimal]] = defaultdict(lambda: [Decimal(0)] * (k_win + 1))
    names: dict[str, str] = {}
    for ln in lines:
        d, q = ln.get("date"), _dec(ln.get("qty"))
        if not isinstance(d, date) or q is None or q <= 0 or d > today:
            continue
        idx = _days(today, d) // w
        if idx > k_win:
            continue
        k = norm_name(ln.get("code") or ln.get("item"))
        if not k:
            continue
        names.setdefault(k, str(ln.get("item") or ln.get("code") or ""))
        qty[k][idx] += q
    base_min = Decimal(str(cfg["sku_min_base"]))
    spike, drop = Decimal(str(cfg["sku_spike_ratio"])), Decimal(str(cfg["sku_drop_ratio"]))
    out = []
    for k, arr in qty.items():
        base = statistics.median(arr[1:])
        if base < base_min:
            continue
        now = arr[0]
        nm = names[k]
        if now >= base * spike:
            r = float(now / base)
            facts = {"item": nm, "qty_now": qstr(now), "qty_usual": qstr(base), "window_days": w}
            out.append((r, _hit(f"sku_spike:{k}", "sku_spike", "high" if r >= 2 * float(spike) else "mid",
                                f"「{nm}」最近 {w} 天卖了 {qstr(now)} 件，是平时的 {r:.1f} 倍", nm, facts,
                                [f"「{nm}」平时每 {w} 天约卖 {qstr(base)} 件（前 6 段的中位数）",
                                 f"最近 {w} 天卖了 {qstr(now)} 件"])))
        elif now <= base * drop:
            r = float(now / base) if base else 0.0
            facts = {"item": nm, "qty_now": qstr(now), "qty_usual": qstr(base), "window_days": w}
            out.append((1 - r, _hit(f"sku_drop:{k}", "sku_drop", "high" if r <= float(drop) / 2 else "mid",
                                    f"「{nm}」最近 {w} 天只卖了 {qstr(now)} 件，平时约 {qstr(base)} 件",
                                    nm, facts, [f"「{nm}」平时每 {w} 天约卖 {qstr(base)} 件（前 6 段的中位数）",
                                                f"最近 {w} 天只卖了 {qstr(now)} 件"])))
    out.sort(key=lambda x: -x[0])
    return [h for _s, h in out[:limit]]


def detect_return_rise(orders: list[dict[str, Any]], lines: list[dict[str, Any]], cfg: dict[str, float],
                       today: date) -> list[dict[str, Any]]:
    """退货率上升：按订单数算（退款 / 退货状态的单 ÷ 全部单），最近一个时间窗 vs 上一个；
    明细里有「退货数量」的再按件数算一遍（取两者里上升更多的）。两段都 ≥ 最少单数才比。"""
    w = int(cfg["return_window_days"])
    lo1, lo0 = today - timedelta(days=w), today - timedelta(days=2 * w)
    cnt = {"cur": [0, 0], "prev": [0, 0]}
    for o in orders:
        d = o.get("date")
        if not isinstance(d, date) or o.get("count_only"):     # 从明细 / 业务全景合成的订单只给「不下单」用，不算退货率分母
            continue
        part = "cur" if lo1 < d <= today else ("prev" if lo0 < d <= lo1 else "")
        if part:
            cnt[part][0] += 1
            cnt[part][1] += 1 if o.get("returned") else 0
    qty = {"cur": [Decimal(0), Decimal(0)], "prev": [Decimal(0), Decimal(0)]}
    for ln in lines:
        d, q, rq = ln.get("date"), _dec(ln.get("qty")), _dec(ln.get("returned_qty"))
        if not isinstance(d, date) or q is None:
            continue
        part = "cur" if lo1 < d <= today else ("prev" if lo0 < d <= lo1 else "")
        if part:
            qty[part][0] += abs(q)
            qty[part][1] += abs(rq or Decimal(0)) + (abs(q) if q < 0 else Decimal(0))
    n_min, thr = int(cfg["return_min_orders"]), float(cfg["return_rise_pts"])
    best: tuple[float, dict[str, Any]] | None = None
    if cnt["cur"][0] >= n_min and cnt["prev"][0] >= n_min:
        r1, r0 = cnt["cur"][1] / cnt["cur"][0], cnt["prev"][1] / cnt["prev"][0]
        rise = (r1 - r0) * 100
        if rise >= thr:
            best = (rise, {"basis": "订单数", "rate_now": pct(r1), "rate_before": pct(r0), "rise_pts": f"{rise:.1f}",
                           "orders_now": cnt["cur"][0], "orders_before": cnt["prev"][0]})
    if qty["cur"][0] > 0 and qty["prev"][0] > 0 and (qty["cur"][1] or qty["prev"][1]):
        q1 = float(qty["cur"][1] / qty["cur"][0])
        q0 = float(qty["prev"][1] / qty["prev"][0])
        rise = (q1 - q0) * 100
        if rise >= thr and (best is None or rise > best[0]):
            best = (rise, {"basis": "件数", "rate_now": pct(q1), "rate_before": pct(q0), "rise_pts": f"{rise:.1f}"})
    if best is None:
        return []
    rise, facts = best
    facts["window_days"] = w
    ev = [f"按{facts['basis']}算：最近 {w} 天退货率 {facts['rate_now']}，前 {w} 天 {facts['rate_before']}"]
    return [_hit("returns:all", "returns", "high" if rise >= 2 * thr else "mid",
                 f"最近 {w} 天退货率升到 {facts['rate_now']}（之前 {facts['rate_before']}）", "", facts, ev)]


def detect_all(data: dict[str, list[dict[str, Any]]], cfg: dict[str, float], today: date,
               restricted: Callable[[str], bool] = _never) -> list[dict[str, Any]]:
    lines, orders = data.get("lines") or [], data.get("orders") or []
    return (detect_margin_drop(lines, cfg, today, restricted) + detect_silent_customers(orders, cfg, today)
            + detect_payment_slowdown(data.get("payments") or [], cfg, today) + detect_sku_anomaly(lines, cfg, today)
            + detect_return_rise(orders, lines, cfg, today))


def numbers_of(obj: Any) -> set[str]:
    """一份事实里出现的所有数字（规范化：去千分位、去多余的 0）——拿来核对 AI 写的话里有没有编出来的数。"""
    out: set[str] = set()
    for s in _strings(obj):
        for m in re.finditer(r"\d[\d,]*(?:\.\d+)?", s):
            out.add(_norm_num(m.group(0)))
    return out


def _norm_num(s: str) -> str:
    t = s.replace(",", "")
    if "." in t:
        t = t.rstrip("0").rstrip(".")
    return t.lstrip("0") or "0"


def _strings(obj: Any) -> Iterable[str]:
    if isinstance(obj, (str, int, float, Decimal)):
        yield str(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _strings(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _strings(v)


def invented_numbers(text: str, facts: Any) -> list[str]:
    """AI 写的话里、事实里没有的数字（年份 / 一位数的序号除外）。非空 = 有编出来的数 → 调用方改用模板话术。"""
    allowed = numbers_of(facts)
    bad = []
    for m in re.finditer(r"\d[\d,]*(?:\.\d+)?", text or ""):
        n = _norm_num(m.group(0))
        if n in allowed or (len(n) <= 1) or re.fullmatch(r"20\d\d", n):
            continue
        bad.append(m.group(0))
    return bad


# ═══════════════════════════ C8-2 补货建议 ═══════════════════════════
def restock(stock: list[dict[str, Any]], lines: list[dict[str, Any]], purchases: list[dict[str, Any]],
            cfg: dict[str, float], today: date) -> dict[str, Any]:
    """按近 N 天销量速度 + 安全库存 + 在途 → 建议补货量与最晚下单日期。**只给建议**，下采购单仍要人。
    速度 = 近 N 天销量 ÷ N；交期 = 这个品采购记录里的交期中位数（没有就用默认）；安全库存 = 表里填的（没填按 N 天销量）；
    再订货点 = 速度 × 交期 + 安全库存；可用 = 库存 + 在途；可用 ≤ 再订货点 → 现在就该下单；7 天内会到 → 快到了。
    建议量 = 速度 × (交期 + 一次补够天数) + 安全库存 − 可用（向上取整）。没有销量数据 → 不建议（不靠猜）。"""
    win = int(cfg["restock_window_days"])
    since = today - timedelta(days=win)
    sold: dict[str, Decimal] = defaultdict(Decimal)
    have_sales = False
    for ln in lines:
        d, q = ln.get("date"), _dec(ln.get("qty"))
        if not isinstance(d, date) or q is None or q <= 0 or not (since < d <= today):
            continue
        have_sales = True
        for k in {norm_name(ln.get("code")), norm_name(ln.get("item"))} - {""}:
            sold[k] += q
    leads: dict[str, list[int]] = defaultdict(list)
    for p in purchases:
        ld = p.get("lead_days")
        if isinstance(ld, int) and 0 <= ld <= 365:
            for k in {norm_name(p.get("code")), norm_name(p.get("item"))} - {""}:
                leads[k].append(ld)
    default_lead, safety_days, cover = int(cfg["restock_lead_days"]), int(cfg["restock_safety_days"]), int(cfg["restock_cover_days"])
    out: list[dict[str, Any]] = []
    for s in stock:
        keys = [k for k in (norm_name(s.get("code")), norm_name(s.get("item"))) if k]
        if not keys:
            continue
        q = max((sold.get(k, Decimal(0)) for k in keys), default=Decimal(0))
        if q <= 0:
            continue
        v = q / Decimal(win)
        lk = next((leads[k] for k in keys if leads.get(k)), [])
        lead = int(statistics.median(lk)) if lk else default_lead
        safety = _dec(s.get("safety"))
        safety_from = "表里填的安全库存" if safety is not None else f"{safety_days} 天销量"
        if safety is None:
            safety = v * safety_days
        avail = (_dec(s.get("stock")) or Decimal(0)) + (_dec(s.get("in_transit")) or Decimal(0))
        rop = v * lead + safety
        days_cover = float(avail / v) if v > 0 else 0.0
        if avail <= rop:
            urgency, order_by = "now", today
        else:
            slack = int(math.floor(float((avail - rop) / v)))
            if slack > 7:
                continue
            urgency, order_by = "soon", today + timedelta(days=slack)
        need = v * (lead + cover) + safety - avail
        suggest = int(math.ceil(float(need))) if need > 0 else 0
        if suggest <= 0:
            continue
        out.append({"item": str(s.get("item") or s.get("code") or ""), "code": str(s.get("code") or ""),
                    "stock": qstr(_dec(s.get("stock")) or Decimal(0)),
                    "in_transit": qstr(_dec(s.get("in_transit")) or Decimal(0)),
                    "daily_sales": f"{float(v):.2f}", "days_cover": f"{days_cover:.0f}", "lead_days": lead,
                    "lead_from": "采购记录里的交期" if lk else "默认交期", "safety": f"{float(safety):.0f}",
                    "safety_from": safety_from, "suggest_qty": suggest, "order_by": order_by.isoformat(),
                    "urgency": urgency, "unit": str(s.get("unit") or ""), "source": str(s.get("source") or "")})
    out.sort(key=lambda r: (r["urgency"] != "now", float(r["days_cover"])))
    note = "" if have_sales else "没有销量数据：导入销售明细或电商订单后，才能按销售速度算补货"
    return {"items": out[:100], "window_days": win, "has_sales": have_sales, "note": note}


def restock_hits(res: dict[str, Any]) -> list[dict[str, Any]]:
    """库存预警：补货建议里「现在就该下单」的品 → 提醒（到货前就会卖完 = 高）。只给建议，下采购单仍要人。"""
    out = []
    for r in res.get("items") or []:
        if r.get("urgency") != "now":
            continue
        cover, lead = float(r["days_cover"]), int(r["lead_days"])
        nm = r["item"]
        facts = {"item": nm, "days_cover": r["days_cover"], "lead_days": lead, "suggest_qty": r["suggest_qty"],
                 "stock": r["stock"], "in_transit": r["in_transit"], "daily_sales": r["daily_sales"]}
        ev = [f"「{nm}」库存 {r['stock']}、在途 {r['in_transit']}，最近每天约卖 {r['daily_sales']}",
              f"按这个速度还能卖约 {r['days_cover']} 天，到货要 {lead} 天"]
        out.append(_hit(f"restock:{norm_name(r.get('code') or nm)}", "restock", "high" if cover < lead else "mid",
                        f"「{nm}」该补货了：还能卖约 {r['days_cover']} 天，建议补 {r['suggest_qty']}{r.get('unit') or ''}",
                        nm, facts, ev))
    return out


# ═══════════════════════════ C8-3 应收账龄与催收优先级 ═══════════════════════════
def bucket_of(days: int) -> str:
    return "0-30" if days <= 30 else ("31-60" if days <= 60 else ("61-90" if days <= 90 else "90+"))


def aging(ars: list[dict[str, Any]], today: date) -> dict[str, Any]:
    """账龄：有到期日按逾期天数（今天 − 到期日·没到期算 0）、没有按单据天数（今天 − 开单日）分 0-30 / 31-60 / 61-90 / 90+。
    按客户汇总：欠款合计、最久一笔多少天、笔数。催收优先级（确定性）：
      高 = 有 90 天以上的，或 61-90 天且欠款在前四分之一；中 = 有 31-90 天的；低 = 都在 30 天内。
    金额被价格红线藏起来的（hidden）照算天数与笔数、不进金额合计；客户的合计里有藏起来的就整行金额不显示。"""
    totals = dict.fromkeys(BUCKETS, Decimal(0))
    counts = dict.fromkeys(BUCKETS, 0)
    by_c: dict[str, dict[str, Any]] = {}
    for a in ars:
        amt = _dec(a.get("amount"))
        if amt is not None and amt <= 0:
            continue
        due, issued = a.get("due"), a.get("issued")
        if isinstance(due, date):
            days = max(0, _days(today, due))
        elif isinstance(issued, date):
            days = max(0, _days(today, issued))
        else:
            continue
        b = bucket_of(days)
        hidden = bool(a.get("hidden")) or amt is None
        counts[b] += 1
        if not hidden and amt is not None:
            totals[b] += amt
        name = str(a.get("customer") or "").strip() or "（未写客户）"
        k = norm_name(name)
        c = by_c.setdefault(k, {"customer": name, "total": Decimal(0), "hidden": False, "max_days": 0, "count": 0,
                                "refs": [], "buckets": dict.fromkeys(BUCKETS, 0), "sources": set()})
        c["count"] += 1
        c["buckets"][b] += 1
        c["max_days"] = max(c["max_days"], days)
        c["sources"].add(str(a.get("source") or ""))
        if hidden:
            c["hidden"] = True
        elif amt is not None:
            c["total"] += amt
        if len(c["refs"]) < 20:
            c["refs"].append({"ref": str(a.get("ref") or ""), "days": days, "bucket": b,
                              "amount": None if hidden else money(amt), "due": due.isoformat() if isinstance(due, date) else "",
                              "issued": issued.isoformat() if isinstance(issued, date) else ""})
    vis = sorted(c["total"] for c in by_c.values() if not c["hidden"] and c["total"] > 0)
    q3 = vis[int(len(vis) * 0.75)] if vis else Decimal(0)
    rows = []
    for k, c in by_c.items():
        b = c["buckets"]
        if b["90+"] or (b["61-90"] and not c["hidden"] and c["total"] >= q3 and q3 > 0):
            pr = "high"
        elif b["31-60"] or b["61-90"]:
            pr = "mid"
        else:
            pr = "low"
        rows.append({"key": k, "customer": c["customer"], "total": None if c["hidden"] else money(c["total"]),
                     "hidden": c["hidden"], "max_days": c["max_days"], "bucket": bucket_of(c["max_days"]),
                     "count": c["count"], "priority": pr, "refs": sorted(c["refs"], key=lambda r: -r["days"]),
                     "sources": sorted(x for x in c["sources"] if x)})
    order = {"high": 0, "mid": 1, "low": 2}
    rows.sort(key=lambda r: (order[r["priority"]], -r["max_days"], -float(r["total"] or 0)))
    return {"buckets": [{"bucket": b, "count": counts[b], "amount": money(totals[b])} for b in BUCKETS],
            "customers": rows[:200]}


# ═══════════════════════════ C8-4 采购比价 ═══════════════════════════
def purchase_compare(purchases: list[dict[str, Any]], today: date,
                     restricted: Callable[[str], bool] = _never, days: int = 180) -> dict[str, Any]:
    """同一商品不同供应商的单价与交期：按「编号（没有就品名）+ 币种」分组，只看近 days 天、至少两家供应商的品。
    每家：最近单价、最低 / 平均单价、平均交期、最近采购日、次数、近 90 天采购量。
    建议（确定性）：最便宜的那家 vs 买得最多的那家——不同就算「改从便宜那家买，近 90 天的量能省多少」；
    便宜那家交期明显更长（多 ≥ 3 天）照实写出来。受管制品：单价与金额一律不显示（只列供应商与交期）。"""
    since = today - timedelta(days=days)
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    for p in purchases:
        d = p.get("date")
        sup = str(p.get("supplier") or "").strip()
        if not isinstance(d, date) or d < since or d > today or not sup:
            continue
        key = norm_name(p.get("code") or p.get("item"))
        if not key:
            continue
        cur = str(p.get("currency") or "").upper()
        g = groups.setdefault((key, cur), {"item": str(p.get("item") or p.get("code") or ""),
                                           "code": str(p.get("code") or ""), "currency": cur, "sup": {}})
        s = g["sup"].setdefault(norm_name(sup), {"supplier": sup, "prices": [], "leads": [], "last": None,
                                                 "last_price": None, "qty90": Decimal(0), "n": 0})
        s["n"] += 1
        up = _dec(p.get("unit_price"))
        if up is not None and up > 0:
            s["prices"].append(up)
            if s["last"] is None or d >= s["last"]:
                s["last_price"] = up
        if s["last"] is None or d > s["last"]:
            s["last"] = d
        if isinstance(p.get("lead_days"), int):
            s["leads"].append(int(p["lead_days"]))
        q = _dec(p.get("qty"))
        if q is not None and q > 0 and d > today - timedelta(days=90):
            s["qty90"] += q
    out = []
    for (_k, _c), g in groups.items():
        sups = [s for s in g["sup"].values()]
        if len(sups) < 2:
            continue
        hide = restricted(g["item"]) or restricted(g["code"])
        rows = []
        for s in sups:
            avg_lead = round(sum(s["leads"]) / len(s["leads"]), 1) if s["leads"] else None
            rows.append({"supplier": s["supplier"], "times": s["n"], "last_date": s["last"].isoformat() if s["last"] else "",
                         "avg_lead_days": avg_lead, "qty_90d": qstr(s["qty90"]),
                         "last_price": None if hide else money(s["last_price"]),
                         "min_price": None if hide or not s["prices"] else money(min(s["prices"])),
                         "avg_price": None if hide or not s["prices"] else money(sum(s["prices"]) / len(s["prices"])),
                         "_last": s["last_price"], "_lead": avg_lead, "_qty": s["qty90"]})
        priced = [r for r in rows if r["_last"] is not None]
        advice, saving = "", None
        if priced:
            cheap = min(priced, key=lambda r: r["_last"])
            main = max(rows, key=lambda r: (r["_qty"], r["times"]))
            if main is not cheap and main["_last"] is not None and cheap["_last"] < main["_last"]:
                save = (main["_last"] - cheap["_last"]) * main["_qty"]
                saving = None if hide else money(save)
                if hide:
                    advice = f"「{cheap['supplier']}」比常用的「{main['supplier']}」便宜（受管制品类，价格依规不显示）"
                else:
                    advice = (f"「{cheap['supplier']}」最近单价 {money(cheap['_last'])}，比常用的「{main['supplier']}」"
                              f"（{money(main['_last'])}）便宜；按近 90 天 {qstr(main['_qty'])} 件算约省 {money(save)}")
                if cheap["_lead"] is not None and main["_lead"] is not None and cheap["_lead"] - main["_lead"] >= 3:
                    advice += f"；但交期平均多 {cheap['_lead'] - main['_lead']:.0f} 天，备货要提前"
            elif main is cheap:
                advice = f"常用的「{main['supplier']}」已经是最便宜的一家"
        for r in rows:
            for k in ("_last", "_lead", "_qty"):
                r.pop(k, None)
        rows.sort(key=lambda r: (r["last_price"] is None, Decimal(r["last_price"] or 0)))
        out.append({"item": g["item"], "code": g["code"], "currency": g["currency"], "hidden": hide,
                    "suppliers": rows, "advice": advice, "saving": saving})
    out.sort(key=lambda r: -float(r["saving"] or 0))
    return {"items": out[:100], "days": days}


__all__ = ["BUCKETS", "KIND_CN", "PARAMS", "aging", "bucket_of", "clamp_cfg", "defaults", "detect_all",
           "detect_margin_drop", "detect_payment_slowdown", "detect_return_rise", "detect_silent_customers",
           "detect_sku_anomaly", "invented_numbers", "money", "norm_name", "numbers_of", "purchase_compare", "restock",
           "restock_hits"]
