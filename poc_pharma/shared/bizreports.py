"""C12-3 跨系统报表：建在业务视图上的四张预置报表，可导出（复用计算沙箱的受信表格重建 + 导出打码）。

  ar_aging         按主体 / 币种的应收账龄（发票的未收金额按到期日分档；没设汇率就分币种并列·设了才另给「折合」行）
  channel_activity 跨渠道客户活跃度（各客户最近 30 天在聊天 / CRM / ERP / 电商 / Lucia… 的往来次数·每天统计一次）
  funnel           商机到回款的转化（项目 / 合同 / 订单按当前所处流程阶段：商机 → 签约 → 交付 → 验收 → 开票 → 回款）
  freshness        各来源数据新鲜度（每个来源最近一次更新·超过 N 天标偏旧 / 过期·每天统计一次）
口径：判定全是确定性计算（不调模型、不花积分）；经营数据只给老板 + 经理（接口判）；看的人交给业务视图过滤（viewer）；
**受管制品**：沾受管制名的发票不计入金额（单列张数），受管制品名单读不到 → 金额类报表整张不出（与计算沙箱「含金额列·名单读不到整份扣下」同口径）；
导出前再过 compute_guard.guard_table（钱类列 + 受管制行置空）与 compute_mask（手机号 / 证件号·同事要求或企业默认打码）。
"""
from __future__ import annotations

import os
import re
from typing import Any

DAY = 86400.0
REPORTS: dict[str, str] = {"ar_aging": "按主体 / 币种的应收账龄", "channel_activity": "跨渠道客户活跃度",
                           "funnel": "商机到回款的转化", "freshness": "各来源数据新鲜度"}
REPORT_DESC: dict[str, str] = {
    "ar_aging": "发票的未收金额按到期日分档；多币种分开列，企业设了汇率表才另给折合行",
    "channel_activity": "每个客户最近 30 天在各渠道的往来次数（每天统计一次）",
    "funnel": "项目、合同、订单按当前所处的流程阶段统计到达数量和转化率",
    "freshness": "每个来源最近一次更新的时间，太久没更新的标出来（每天统计一次）",
}
BUCKETS = ("未到期金额", "1–30 天金额", "31–60 天金额", "61–90 天金额", "90 天以上金额", "没标日期金额")
STEPS = ("商机", "签约", "交付", "验收", "开票", "回款")
NO_LE = "未标主体"
NO_CUR = "未标币种"
MSG = {"unknown": "没有这张报表", "withheld": "这会儿读不到受管制品名单，金额类报表先不出（请稍后再试）。",
       "unavailable": "业务全景这会儿读不到，报表先出不了。", "pending": "还没统计过：每天自动统计一次，也可以点「现在统计」。"}
# 界面上固定显示的文字（列名 / 标题 / 阶段 / 说明）——都进三语词典（test_c12_i18n）
UI_TEXT: tuple[str, ...] = (*REPORTS.values(), *REPORT_DESC.values(), *BUCKETS, *STEPS, NO_LE, NO_CUR,
                            "主体", "币种", "合计金额", "张数", "依规不计金额的张数", "客户", "最近一次往来", "活跃渠道数",
                            "对象", "阶段", "到达数量", "较上一步", "停在这一步", "来源", "最近更新", "距今天数", "涉及记录数",
                            "状态", "新鲜", "偏旧", "过期", "项目", "合同", "订单", "合计")


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(os.getenv(name) or default)))
    except ValueError:
        return default


def catalog() -> list[dict[str, str]]:
    return [{"id": k, "title": v, "desc": REPORT_DESC[k]} for k, v in REPORTS.items()]


def _viewer(user: dict[str, Any]) -> dict[str, Any]:
    return {"user_id": user.get("user_id"), "role": user.get("role"), "enterprise_id": user.get("enterprise_id")}


def _out(rid: str, columns: list[str], rows: list[list[Any]], notes: list[str], **extra: Any) -> dict[str, Any]:
    from poc_pharma.shared import datahub_common as dc
    return {"id": rid, "title": REPORTS[rid], "as_of": dc.iso(dc.now()), "columns": columns, "rows": rows,
            "notes": notes, **extra}


# ── 应收账龄 ──────────────────────────────────────────────────────────────────
_OUTSTANDING = ("outstanding", "balance", "amount_due", "unpaid_amount", "receivable", "未收金额", "应收余额")
_AMOUNT = ("amount", "total", "total_amount", "invoice_amount", "发票金额", "金额")
_DUE = ("due_date", "due_at", "到期日")
_ISSUED = ("invoice_date", "issued_at", "date", "created_at", "开票日期")
_PAID = re.compile(r"已付|已收|已回款|结清|已核销|paid|settled|closed|cleared", re.I)


def _first(cur: dict[str, Any], keys: tuple[str, ...]) -> Any:
    from poc_pharma.shared import datahub_common as dc
    for k in keys:
        if k in cur and dc.val(cur.get(k)) not in (None, ""):
            return dc.val(cur.get(k))
    return None


def _bucket(now: float, due: float | None, issued: float | None) -> int:
    if due is not None:
        if due > now:
            return 0
        days = (now - due) / DAY
    elif issued is not None:
        days = (now - issued) / DAY
    else:
        return 5
    return 1 if days <= 30 else 2 if days <= 60 else 3 if days <= 90 else 4


async def ar_aging(eid: int, user: dict[str, Any], legal_entity: str | None = None) -> dict[str, Any]:
    from poc_pharma.shared import compute_guard
    from poc_pharma.shared import datahub_common as dc
    cap = _int_env("DATAHUB_REPORT_PER_KIND", 5000, 10, 50_000)
    items, trunc = await dc.iter_entities(eid, "invoice", cap=cap, viewer=_viewer(user), legal_entity=legal_entity)
    if items is None:
        return _out("ar_aging", [], [], [MSG["unavailable"]], unavailable=True)
    names = await compute_guard.restricted_names()
    if names is None:
        return _out("ar_aging", [], [], [MSG["withheld"]], withheld=True)
    now = dc.now()
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    full_amount = 0
    for it in items:
        cur = dc.current(it)
        le = str(it.get("legal_entity") or dc.val(cur.get("legal_entity")) or "") or NO_LE
        c = dc.item_currency(it) or NO_CUR
        g = groups.setdefault((le, c), {"b": [0.0] * len(BUCKETS), "n": 0, "rx": 0})
        if dc.restricted(it, names):
            g["rx"] += 1
            continue
        out = dc.num(_first(cur, _OUTSTANDING))
        if out is None:
            status = str(dc.val(cur.get("status")) or "") + str(dc.val(cur.get("payment_status")) or "")
            if _PAID.search(status):
                continue
            out = dc.num(_first(cur, _AMOUNT))
            if out is not None and out > 0:
                full_amount += 1
        if out is None or out <= 0:
            continue
        b = _bucket(now, dc.ts(_first(cur, _DUE)), dc.ts(_first(cur, _ISSUED)))
        g["b"][b] += out
        g["n"] += 1
    columns = ["主体", "币种", *BUCKETS, "合计金额", "张数", "依规不计金额的张数"]
    rows: list[list[Any]] = []
    for (le, c), g in sorted(groups.items()):
        if not g["n"] and not g["rx"]:
            continue
        rows.append([le, c, *[round(x, 2) for x in g["b"]], round(sum(g["b"]), 2), g["n"], g["rx"]])
    notes = ["数据来源：业务全景里的发票（各来源按规则算出的当前值）；有到期日的按逾期天数分档，没有的按开票日算。"]
    fx = await dc.fx_rates(eid)
    curs = sorted({c for (_le, c) in groups if c != NO_CUR})
    if len(curs) + (1 if any(c == NO_CUR for (_le, c) in groups) else 0) > 1:
        if fx:
            miss = [c for c in curs if c != fx["base"] and c not in fx["rates"]]
            for le in sorted({le for (le, _c) in groups}):
                tot = [0.0] * len(BUCKETS)
                ok = True
                for (le2, c), g in groups.items():
                    if le2 != le:
                        continue
                    for i, v in enumerate(g["b"]):
                        conv = dc.convert(v, c if c != NO_CUR else "", fx) if v else 0.0
                        if conv is None:
                            ok = False
                        else:
                            tot[i] += conv
                if ok:
                    rows.append([le, f"折合 {fx['base']}", *[round(x, 2) for x in tot], round(sum(tot), 2), None, None])
            notes.append(f"「折合 {fx['base']}」行按企业汇率表换算{('（' + fx['as_of'] + '）') if fx['as_of'] else ''}"
                         + (f"；缺 {'、'.join(miss)} 的汇率或有没标币种的发票的主体不出折合行" if miss or any(c == NO_CUR for (_l, c) in groups) else "")
                         + "。")
        else:
            notes.append("有多种币种：按币种分开列，没设汇率不做换算、不相加。")
    if full_amount:
        notes.append(f"有 {full_amount} 张发票没有「未收金额」，按发票全额算（可能已经部分回款）。")
    if any(g["rx"] for g in groups.values()):
        notes.append("涉及受管制品类的发票依规不计入金额，只算张数。")
    if trunc:
        notes.append("发票太多，只统计了前一部分。")
    return _out("ar_aging", columns, rows, notes, money=True)


# ── 转化漏斗 ─────────────────────────────────────────────────────────────────
_STAGE_KEYS = ("step", "process_step", "stage", "status", "payment_status")
_STAGE_WORDS: tuple[tuple[int, re.Pattern[str]], ...] = (
    (5, re.compile(r"回款|已收款|已付款|结清|paid|payment|settled|collected", re.I)),
    (4, re.compile(r"开票|已开票|invoiced|billed|billing", re.I)),
    (3, re.compile(r"验收|已验收|accepted|acceptance|signed off", re.I)),
    (2, re.compile(r"交付|已交付|发货|已发货|完成|已完成|delivered|shipped|completed|done", re.I)),
    (1, re.compile(r"签约|已签|合同|won|signed|contracted|confirmed|确认订单", re.I)),
    (0, re.compile(r"商机|线索|洽谈|报价|跟进|opportunit|lead|prospect|quot|negotiat|proposal", re.I)),
)
_NOT_YET = re.compile(r"未|待|没|尚未|not\s|pending|awaiting|to be\s", re.I)
_FUNNEL_KINDS = (("project", "项目"), ("contract", "合同"), ("order", "订单"))


def stage_of(cur: dict[str, Any]) -> int | None:
    """当前所处阶段（0 商机 … 5 回款）：先看业务视图算好的 step，再看 stage / status。认不出 → None。
    「完成」落在「交付」（ERP 的完成一般指交付完成·与 C1 流程口径一致）。"""
    from poc_pharma.shared import datahub_common as dc
    for k in _STAGE_KEYS:
        v = dc.val(cur.get(k))
        if isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 5 and k in ("step", "process_step"):
            return v
        s = str(v or "").strip()
        if not s:
            continue
        if s in STEPS:
            return STEPS.index(s)
        for idx, rx in _STAGE_WORDS:
            if rx.search(s):
                # 「待开票 / 未回款 / 待验收 / pending payment」= 还没到这一步，算停在上一步
                return max(idx - 1, 0) if _NOT_YET.search(s) else idx
    return None


async def funnel(eid: int, user: dict[str, Any], legal_entity: str | None = None) -> dict[str, Any]:
    from poc_pharma.shared import datahub_common as dc
    cap = _int_env("DATAHUB_REPORT_PER_KIND", 5000, 10, 50_000)
    rows: list[list[Any]] = []
    unknown = 0
    any_read = False
    trunc_any = False
    for kind, cn in _FUNNEL_KINDS:
        items, trunc = await dc.iter_entities(eid, kind, cap=cap, viewer=_viewer(user), legal_entity=legal_entity)
        if items is None:
            continue
        any_read = True
        trunc_any = trunc_any or trunc
        at = [0] * len(STEPS)
        for it in items:
            s = stage_of(dc.current(it))
            if s is None:
                unknown += 1
            else:
                at[s] += 1
        if not sum(at):
            continue
        reached = [sum(at[i:]) for i in range(len(STEPS))]
        for i, step in enumerate(STEPS):
            prev = reached[i - 1] if i else None
            rate = f"{round(100 * reached[i] / prev)}%" if prev else ("—" if i else "")
            rows.append([cn, step, reached[i], rate, at[i]])
    if not any_read:
        return _out("funnel", [], [], [MSG["unavailable"]], unavailable=True)
    notes = ["阶段按业务全景算出的当前状态（有凭证的以凭证为准）；「到达数量」= 走到这一步及以后的，「停在这一步」= 现在正处在这一步的。"]
    if unknown:
        notes.append(f"另有 {unknown} 条记录认不出所处阶段，没计入。")
    if trunc_any:
        notes.append("记录太多，只统计了前一部分。")
    return _out("funnel", ["对象", "阶段", "到达数量", "较上一步", "停在这一步"], rows, notes)


# ── 活跃度 / 新鲜度（读最近一次扫描）──────────────────────────────────────────────
_FAMS = ("chat", "crm", "erp", "ecom", "lucia", "doc", "human", "other")


async def channel_activity(eid: int, user: dict[str, Any], legal_entity: str | None = None) -> dict[str, Any]:
    from poc_pharma.shared import bizscan
    from poc_pharma.shared import datahub_common as dc
    st = await bizscan.latest(eid)
    if not st:
        return _out("channel_activity", [], [], [MSG["pending"]], pending=True)
    fams = [f for f in _FAMS if any((a.get("d30") or {}).get(f) for a in st.get("activity") or [])]
    columns = ["客户", "最近一次往来", "活跃渠道数", *[dc.FAMILY_CN[f] for f in fams]]
    rows: list[list[Any]] = []
    tot = [0] * len(fams)
    for a in st.get("activity") or []:
        d30 = a.get("d30") or {}
        vals = [int(d30.get(f) or 0) for f in fams]
        tot = [x + y for x, y in zip(tot, vals, strict=False)]
        rows.append([a.get("name") or f"#{a.get('entity_id')}", dc.iso(a.get("last"))[:10],
                     sum(1 for v in vals if v), *vals])
    if rows:
        rows.append(["合计", "", None, *tot])
    notes = [f"统计于 {dc.iso(st.get('ran_at'))[:16].replace('T', ' ')}（每天一次）；看的是最近有往来的前 {len(rows) - 1 if rows else 0} 个客户、"
             "最近 30 天各渠道里关于他们的记录条数。"]
    if st.get("truncated"):
        notes.append("记录太多，只统计了一部分客户。")
    return _out("channel_activity", columns, rows, notes, ran_at=dc.iso(st.get("ran_at")))


def freshness_state(days: float | None) -> str:
    fresh = _int_env("DATAHUB_FRESH_DAYS", 3, 1, 365)
    stale = _int_env("DATA_HEALTH_STALE_DAYS", 14, 2, 3650)
    if days is None:
        return "过期"
    return "新鲜" if days <= fresh else ("偏旧" if days <= stale else "过期")


async def freshness(eid: int, user: dict[str, Any], legal_entity: str | None = None) -> dict[str, Any]:
    from poc_pharma.shared import bizscan
    from poc_pharma.shared import datahub_common as dc
    st = await bizscan.latest(eid)
    if not st:
        return _out("freshness", [], [], [MSG["pending"]], pending=True)
    now = dc.now()
    rows: list[list[Any]] = []
    for s in st.get("sources") or []:
        last = s.get("last")
        days = round((now - float(last)) / DAY, 1) if last else None
        rows.append([dc.source_label(s.get("source")), dc.iso(last)[:16].replace("T", " ") if last else "", days,
                     int(s.get("entities") or 0), freshness_state(days)])
    rows.sort(key=lambda r: -(r[2] if isinstance(r[2], (int, float)) else 1e9))
    notes = [f"统计于 {dc.iso(st.get('ran_at'))[:16].replace('T', ' ')}（每天一次）；"
             f"{_int_env('DATAHUB_FRESH_DAYS', 3, 1, 365)} 天内更新过算新鲜，超过 {_int_env('DATA_HEALTH_STALE_DAYS', 14, 2, 3650)} 天算过期。"]
    return _out("freshness", ["来源", "最近更新", "距今天数", "涉及记录数", "状态"], rows, notes, ran_at=dc.iso(st.get("ran_at")))


_FN = {"ar_aging": ar_aging, "channel_activity": channel_activity, "funnel": funnel, "freshness": freshness}


async def build(rid: str, eid: int, user: dict[str, Any], legal_entity: str | None = None) -> dict[str, Any] | None:
    fn = _FN.get(rid)
    if fn is None:
        return None
    le = (legal_entity or "").strip()[:80] or None
    return await fn(eid, user, le)


# ── 导出（复用受信表格重建 + 导出打码）──────────────────────────────────────────
async def export(rid: str, eid: int, user: dict[str, Any], *, fmt: str = "xlsx", legal_entity: str | None = None,
                 mask: list[str] | None = None, lang: str = "zh") -> tuple[str, bytes, str] | None:
    """→ (文件名, 内容, 媒体类型)；报表不在 → None；名单读不到又含金额列 / 报表本身扣下 → ValueError(人话)。"""
    from poc_pharma.shared import clock, compute_guard, compute_mask
    rep = await build(rid, eid, user, legal_entity)
    if rep is None:
        return None
    if rep.get("withheld"):
        raise ValueError(MSG["withheld"])
    if rep.get("unavailable"):
        raise ValueError(MSG["unavailable"])
    if rep.get("pending"):
        raise ValueError(MSG["pending"])
    t = {"columns": list(rep["columns"]), "rows": [list(r) for r in rep["rows"]], "fmt": fmt}
    names = await compute_guard.restricted_names()
    gt, info = compute_guard.guard_table(t, names)
    if gt is None:
        raise ValueError(MSG["withheld"])
    kinds = compute_mask.wanted(mask or [], eid)
    if kinds:
        gt, _c = compute_mask.mask_table(gt, kinds)
    note = bool(info.get("cells_hidden"))
    lang = lang if lang in ("zh", "en", "ms") else "zh"
    day = clock.now_local().strftime("%Y%m%d")
    if fmt == "csv":
        return f"{rid}_{day}.csv", compute_guard.build_csv(gt, note, lang), "text/csv; charset=utf-8"
    return (f"{rid}_{day}.xlsx", compute_guard.build_xlsx(gt, note, lang),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
