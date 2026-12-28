"""C12-4 数据质量体检：每天一次（后台·不花积分·不调模型）把业务视图体检一遍。

查四类（**只读检查，不自动删改任何数据**）：
  · 可能重复的客户：业务视图实体对齐里「中把握」的候选（bizview.pending_candidates 若有）；没有这项能力时自己按名字归一 + 相似度找
    （去「有限公司 / Sdn Bhd」等后缀·全半角·大小写·difflib）——只提示，合并 / 拆开由老板或经理点了才交给业务视图办；
  · 关键字段缺失：客户没有任何联系方式、订单没金额 / 没下单日期、发票没金额 / 没日期、回款没金额、合同没签约日期；
  · 过期数据：某个来源超过 DATA_HEALTH_STALE_DAYS（默认 14）天没有任何更新（可能是连接断了 / 授权过期）；
  · 来源之间长期对不上的字段：同一实体同一字段，两个系统（不含聊天这类未核实来源）最新说法不同、且超过 DATA_HEALTH_DISAGREE_DAYS（默认 14）天没人核对。
体检报告：页面一栏（业务全景 → 数据体检）+ 每周一次通知中心周报（老板与经理·只写各类条数，不写客户名与金额）。
每条带一键处理入口：确认合并 / 拆开（交给业务视图·再验身）/ 去补（打开那条记录）/ 忽略（记下来·内容有变化会再出现）/
以某来源为准（只老板·再验身·调 bizview.add_company_rule 写成企业规矩；聊天来源不能当权威）。
扫描本身复用 shared/bizscan（同一趟·有上限）；结果存共用表 biz_docs（kind="data_health"·ref="latest"）；忽略记 kind="dh_ignore"。
开关 FF_DATA_HEALTH（企业级·出厂开）。
"""
from __future__ import annotations

import asyncio
import difflib
import os
import time
from datetime import datetime
from typing import Any

FLAG = "FF_DATA_HEALTH"
KIND = "data_health"
IGN_KIND = "dh_ignore"
REF = "latest"
DAY = 86400.0
EXAMPLES = 20
MAX_PAIRS = 30

MSG = {
    "not_found": "这条体检结果不在了（可能已经重新体检过），请刷新后再试。",
    "bad_action": "这条体检结果不能这样处理。",
    "no_pending_api": "业务全景这一版还不能从这里合并 / 拆开，请到业务全景的「待确认」里处理这一对。",
    "chat_not_authority": "聊天这类未核实来源不能当成权威来源。",
    "rule_failed": "企业规矩没写进去，请稍后再试。",
    "done_merge": "已交给业务全景合并。",
    "done_split": "已交给业务全景标成不是同一个。",
    "done_ignore": "已忽略；内容有变化时会再出现。",
    "done_rule": "已写成企业规矩，以后这个字段按你选的来源为准。",
    "off": "数据体检是关着的（老板可在「员工与权限」的功能开关里打开）。",
    "never": "还没体检过：每天自动体检一次，也可以点「现在体检」。",
}
UI_TEXT: tuple[str, ...] = ("可能重复的客户", "关键字段缺失", "过期数据", "来源之间长期对不上", "联系方式", "金额", "下单日期",
                            "开票或到期日期", "签约日期",
                            "名字很像，把握中等：是同一家就合并，不是就拆开；系统不会自动合并。",
                            "去业务全景里补上；在来源系统里补好后也会自动同步过来。",
                            "可能是连接断了或授权过期，去「渠道与数据」看一下这个来源的连接状态。",
                            "可以去业务全景看每条的出处；也可以定一条企业规矩「以某个来源为准」（只有老板能定）。")
TYPE_CN = {"duplicate": "可能重复的客户", "missing": "关键字段缺失", "stale": "过期数据", "disagree": "来源之间长期对不上"}
_ORDER = ("duplicate", "missing", "disagree", "stale")


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(os.getenv(name) or default)))
    except ValueError:
        return default


def flag_on(eid: int) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(int(eid), FLAG)
    except Exception:  # noqa: BLE001
        return False


def _store() -> Any:
    from poc_pharma.shared import biz_store
    return biz_store.store()


# ── 关键字段 ─────────────────────────────────────────────────────────────────
def _has_contact(cur: dict[str, Any]) -> bool:
    from poc_pharma.shared import datahub_common as dc
    return any(dc.is_contact_field(k) and dc.val(v) not in (None, "", [], {}) for k, v in cur.items())


def _has_money(cur: dict[str, Any]) -> bool:
    from poc_pharma.shared import datahub_common as dc
    return any(dc.is_money_field(k) and dc.num(v) is not None for k, v in cur.items())


def _has_any(keys: tuple[str, ...]) -> Any:
    def _f(cur: dict[str, Any]) -> bool:
        from poc_pharma.shared import datahub_common as dc
        return any(dc.val(cur.get(k)) not in (None, "") for k in keys)
    return _f


KEY_FIELDS: dict[str, tuple[tuple[str, Any], ...]] = {
    "customer": (("联系方式", _has_contact),),
    "order": (("金额", _has_money), ("下单日期", _has_any(("order_date", "ordered_at", "created_at", "date", "下单日期")))),
    "invoice": (("金额", _has_money), ("开票或到期日期", _has_any(("invoice_date", "issued_at", "due_date", "date", "开票日期", "到期日")))),
    "payment": (("金额", _has_money),),
    "contract": (("签约日期", _has_any(("signed_at", "sign_date", "signed_on", "签约日期"))),),
}


def _norm_value(v: Any) -> str:
    from poc_pharma.shared import datahub_common as dc
    x = dc.val(v)
    n = dc.num(x)
    if n is not None and not isinstance(x, bool):
        return f"{round(n, 2):.2f}"
    return str(dc.jsonable(x) or "").strip().lower()


class _Checks:
    """挂在 bizscan 那一趟上的访客：缺字段 / 客户名单（查重）/ 长期对不上。"""

    def __init__(self, now: float, names: set[str] | None = None) -> None:
        self.now = now
        self.names = names
        self.missing: dict[tuple[str, str], dict[str, Any]] = {}
        self.customers: list[tuple[Any, str]] = []
        self.disagree: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        self.days = _int_env("DATA_HEALTH_DISAGREE_DAYS", 14, 1, 3650)

    def entities(self, kind: str, items: list[dict[str, Any]]) -> None:
        from poc_pharma.shared import datahub_common as dc
        for it in items:
            cur = dc.current(it)
            if kind == "customer":
                self.customers.append((it.get("entity_id"), dc.name_of(it)))
            for label, ok in KEY_FIELDS.get(kind, ()):
                if ok(cur):
                    continue
                m = self.missing.setdefault((kind, label), {"count": 0, "examples": []})
                m["count"] += 1
                if len(m["examples"]) < EXAMPLES:
                    m["examples"].append({"entity_id": it.get("entity_id"), "kind": kind, "name": dc.neutral(dc.name_of(it), 60)})

    def facts(self, kind: str, item: dict[str, Any], facts: list[dict[str, Any]]) -> None:
        from poc_pharma.shared import bizscan
        from poc_pharma.shared import datahub_common as dc
        latest: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
        for f in facts:
            if f.get("tainted") or dc.source_family(f.get("source")) in ("chat", "agent"):
                continue
            field, src = str(f.get("field") or ""), str(f.get("source") or "").strip().lower()
            if not field or not src:
                continue
            t = bizscan.fact_time(f) or 0.0
            k = (field, src)
            if k not in latest or t > latest[k][0]:
                latest[k] = (t, f)
        by_field: dict[str, list[tuple[str, float, dict[str, Any]]]] = {}
        for (field, src), (t, f) in latest.items():
            by_field.setdefault(field, []).append((src, t, f))
        for field, rows in by_field.items():
            if len(rows) < 2:
                continue
            vals = {src: _norm_value(f.get("value")) for src, _t, f in rows}
            if len(set(vals.values())) < 2:
                continue
            newest = max(t for _s, t, _f in rows)
            if not newest or self.now - newest < self.days * DAY:
                continue
            srcs = sorted(vals)[:2]
            d = self.disagree.setdefault((kind, field, srcs[0], srcs[1]), {"count": 0, "examples": []})
            d["count"] += 1
            if len(d["examples"]) < EXAMPLES:
                money = dc.is_money_field(field)
                ex = {"entity_id": item.get("entity_id"), "kind": kind, "name": dc.neutral(dc.name_of(item), 60)}
                if not money:     # 金额不出现在体检结果里（只说「金额不同」）；文字里受管制名 + 数字同现照价格红线抹（名单读不到 = 抹）
                    from poc_pharma.shared import compute_guard
                    vals2 = {dc.source_label(s): dc.neutral(dc.jsonable(next(f for s2, _t, f in rows if s2 == s).get("value")), 40)
                             for s in srcs}
                    if compute_guard.rx_hit([*vals2.values(), dc.name_of(item)], self.names):
                        vals2 = {k: compute_guard.mask_price(v, self.names) for k, v in vals2.items()}
                    ex["values"] = vals2
                d["examples"].append(ex)


# ── 重复客户 ─────────────────────────────────────────────────────────────────
async def _pending_from_bizview(eid: int) -> list[dict[str, Any]] | None:
    """业务视图提供「实体对齐中把握候选」时用它（C1 约定·见交接第 9 节）；没有这项能力 → None。"""
    from poc_pharma.shared import datahub_common as dc
    bv = dc.bizview()
    fn = getattr(bv, "pending_candidates", None) if bv is not None else None
    if fn is None:
        return None
    try:
        got = await fn(int(eid), kind="customer", limit=MAX_PAIRS * 2)
    except Exception:  # noqa: BLE001
        return None
    out = []
    for x in got if isinstance(got, list) else []:
        if isinstance(x, dict) and x.get("a") is not None and x.get("b") is not None:
            out.append({"a": x["a"], "b": x["b"], "confidence": float(x.get("confidence") or 0.6),
                        "a_name": str(x.get("a_name") or ""), "b_name": str(x.get("b_name") or "")})
    return out


def own_duplicates(customers: list[tuple[Any, str]]) -> list[dict[str, Any]]:
    """自己找（业务视图没提供候选时）：名字归一后一样 / 很像（相似度 ≥ 0.86）的两家。只提示。"""
    from poc_pharma.shared import datahub_common as dc
    buckets: dict[str, list[tuple[Any, str, str]]] = {}
    for eid_, name in customers:
        n = dc.norm_name(name)
        if len(n) < 2:
            continue
        buckets.setdefault(n[:2], []).append((eid_, name, n))
    pairs: list[dict[str, Any]] = []
    for rows in buckets.values():
        rows = rows[:200]
        for i in range(len(rows)):
            for j in range(i + 1, len(rows)):
                a, b = rows[i], rows[j]
                if a[0] == b[0]:
                    continue
                r = 1.0 if a[2] == b[2] else difflib.SequenceMatcher(None, a[2], b[2]).ratio()
                if r >= 0.86:
                    pairs.append({"a": a[0], "b": b[0], "confidence": round(0.9 * r, 2), "a_name": a[1], "b_name": b[1]})
    pairs.sort(key=lambda p: -p["confidence"])
    return pairs[:MAX_PAIRS]


# ── 一次体检 ─────────────────────────────────────────────────────────────────
def _sig(*parts: Any) -> str:
    from poc_pharma.shared import datahub_common as dc
    return dc.stable_id(*parts)


async def run_one(eid: int) -> dict[str, Any] | None:
    """体检一次（复用 bizscan 那一趟）→ 报告（并存成 latest）。业务视图不在 / 没开 → None。"""
    from poc_pharma.shared import bizscan, compute_guard
    from poc_pharma.shared import datahub_common as dc
    now = dc.now()
    chk = _Checks(now, await compute_guard.restricted_names())
    stats = await bizscan.scan(eid, visitors=(chk,))
    if stats is None:
        return None
    findings: list[dict[str, Any]] = []
    pend = await _pending_from_bizview(eid)
    names = {e: n for e, n in chk.customers}
    for p in (pend if pend is not None else own_duplicates(chk.customers))[:MAX_PAIRS]:
        a_name = dc.neutral(p.get("a_name") or names.get(p["a"]) or f"#{p['a']}", 60)
        b_name = dc.neutral(p.get("b_name") or names.get(p["b"]) or f"#{p['b']}", 60)
        fid = _sig("dup", min(str(p["a"]), str(p["b"])), max(str(p["a"]), str(p["b"])))
        findings.append({"id": fid, "type": "duplicate", "severity": "medium",
                         "title": f"可能是同一个客户：「{a_name}」和「{b_name}」",
                         "detail": "名字很像，把握中等：是同一家就合并，不是就拆开；系统不会自动合并。",
                         "count": 1, "confidence": p.get("confidence"), "pair": [p["a"], p["b"]],
                         "examples": [{"entity_id": p["a"], "kind": "customer", "name": a_name},
                                      {"entity_id": p["b"], "kind": "customer", "name": b_name}],
                         "actions": ["merge", "split", "ignore"], "sig": fid, "via": "bizview" if pend is not None else "names"})
    for (kind, label), m in sorted(chk.missing.items()):
        fid = _sig("miss", kind, label)
        findings.append({"id": fid, "type": "missing", "severity": "low",
                         "title": f"{m['count']} 个{dc.KIND_CN[kind]}没有{label}",
                         "detail": "去业务全景里补上；在来源系统里补好后也会自动同步过来。", "count": m["count"],
                         "examples": m["examples"], "actions": ["fill", "ignore"],
                         "sig": _sig(fid, m["count"], *[e["entity_id"] for e in m["examples"]])})
    for (kind, field, s1, s2), d in sorted(chk.disagree.items()):
        fid = _sig("dis", kind, field, s1, s2)
        fl = field[7:] if field.startswith("custom:") else field
        findings.append({"id": fid, "type": "disagree", "severity": "medium" if dc.is_money_field(field) else "low",
                         "title": f"{dc.source_label(s1)} 和 {dc.source_label(s2)} 对「{dc.neutral(fl, 40)}」长期说法不同（{d['count']} 条{dc.KIND_CN[kind]}）",
                         "detail": "可以去业务全景看每条的出处；也可以定一条企业规矩「以某个来源为准」（只有老板能定）。",
                         "count": d["count"], "field": field, "kind": kind, "sources": [s1, s2],
                         "source_labels": [dc.source_label(s1), dc.source_label(s2)],
                         "examples": d["examples"], "actions": ["fill", "rule", "ignore"],
                         "sig": _sig(fid, d["count"], *[e["entity_id"] for e in d["examples"]])})
    stale_days = _int_env("DATA_HEALTH_STALE_DAYS", 14, 2, 3650)
    for s in stats.get("sources") or []:
        last = s.get("last")
        if s.get("source") in ("lucia", "human"):
            continue
        days = int((now - float(last)) // DAY) if last else None
        if days is not None and days < stale_days:
            continue
        fid = _sig("stale", s.get("source"))
        findings.append({"id": fid, "type": "stale", "severity": "medium",
                         "title": (f"来源「{dc.source_label(s.get('source'))}」已经 {days} 天没有更新" if days is not None
                                   else f"来源「{dc.source_label(s.get('source'))}」一直没有带时间的更新"),
                         "detail": "可能是连接断了或授权过期，去「渠道与数据」看一下这个来源的连接状态。",
                         "count": int(s.get("entities") or 0), "source": s.get("source"), "examples": [],
                         "actions": ["fill", "ignore"], "sig": _sig(fid, days)})
    findings.sort(key=lambda f: (_ORDER.index(f["type"]), -int(f.get("count") or 0)))
    report = {"ran_at": now, "findings": findings,
              "counts": {t: sum(1 for f in findings if f["type"] == t) for t in _ORDER},
              "scanned": {"counts": stats.get("counts"), "truncated": stats.get("truncated"), "failed": stats.get("failed")}}
    prev = await latest(eid)
    report["weekly_sent_at"] = (prev or {}).get("weekly_sent_at")
    await _save(eid, report)
    return report


async def _save(eid: int, report: dict[str, Any]) -> None:
    st = _store()
    rows = await st.list(KIND, eid, ref=REF, limit=1)
    if rows:
        await st.update(KIND, eid, int(rows[0]["id"]), {"data": report, "status": "done"})
    else:
        await st.insert_capped(KIND, eid, REF, 1, ("done",), report, status="done")


async def latest(eid: int) -> dict[str, Any] | None:
    rows = await _store().list(KIND, eid, ref=REF, limit=1)
    return dict(rows[0].get("data") or {}) if rows else None


async def _ignored(eid: int) -> dict[str, str]:
    return {str(r.get("ref") or ""): str((r.get("data") or {}).get("sig") or "")
            for r in await _store().list(IGN_KIND, eid, limit=2000)}


async def view(eid: int) -> dict[str, Any]:
    """页面一栏：最近一次体检（已忽略且内容没变的不显示·内容有变化的再出现并标出来）。"""
    from poc_pharma.shared import datahub_common as dc
    rep = await latest(eid)
    if not rep:
        return {"ran_at": None, "findings": [], "counts": {}, "ignored": 0, "message": MSG["never"]}
    ign = await _ignored(eid)
    shown, hidden = [], 0
    for f in rep.get("findings") or []:
        if f["id"] in ign:
            if ign[f["id"]] == f.get("sig"):
                hidden += 1
                continue
            f = dict(f, changed_since_ignore=True)
        shown.append(f)
    return {"ran_at": dc.iso(rep.get("ran_at")), "findings": shown,
            "counts": {t: sum(1 for f in shown if f["type"] == t) for t in _ORDER}, "ignored": hidden,
            "scanned": rep.get("scanned") or {}}


class HealthError(Exception):
    def __init__(self, code: str, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


async def _finding(eid: int, fid: str) -> dict[str, Any]:
    rep = await latest(eid)
    for f in (rep or {}).get("findings") or []:
        if f.get("id") == fid:
            return dict(f)
    raise HealthError("not_found", MSG["not_found"], 404)


async def act(eid: int, fid: str, action: str, *, user: dict[str, Any], source: str = "") -> dict[str, Any]:
    """一键处理（人点了才做）：merge / split（交给业务视图）/ ignore / rule（只老板·接口另判）。fill 不经这里（前端打开那条记录）。"""
    from poc_pharma.shared import datahub_common as dc
    f = await _finding(eid, fid)
    if action not in (f.get("actions") or []) or action == "fill":
        raise HealthError("bad_action", MSG["bad_action"])
    by = user.get("user_id")
    if action == "ignore":
        st = _store()
        rows = await st.list(IGN_KIND, eid, ref=fid, limit=1)
        data = {"sig": f.get("sig"), "by": by, "at": dc.iso(dc.now()), "type": f.get("type")}
        if rows:
            await st.update(IGN_KIND, eid, int(rows[0]["id"]), {"data": data})
        else:
            await st.insert_capped(IGN_KIND, eid, fid, 1, ("ignored",), data, status="ignored")
        _audit("data_health_ignore", eid=eid, uid=by, type=f.get("type"))
        return {"ok": True, "message": MSG["done_ignore"]}
    if action in ("merge", "split"):
        bv = dc.bizview()
        # decide_pending 是按「待确认记录编号」处理的（签名 eid, pending_id, action），这里只知道两边编号 →调 C1 补的
        # decide_pair（原来直接调 decide_pending 参数位置全错 = 永远「请到业务全景处理」）
        fn = getattr(bv, "decide_pair", None) if bv is not None else None
        if fn is None:
            return {"ok": False, "message": MSG["no_pending_api"]}
        a, b = (f.get("pair") or [None, None])[:2]
        try:
            ok = await fn(int(eid), a, b, action, by_uid=by)
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            return {"ok": False, "message": MSG["no_pending_api"]}
        _audit("data_health_pair", eid=eid, uid=by, decision=action)
        return {"ok": True, "message": MSG["done_merge"] if action == "merge" else MSG["done_split"]}
    if action == "rule":
        src = str(source or "").strip().lower()
        if src not in (f.get("sources") or []):
            raise HealthError("bad_action", MSG["bad_action"])
        if dc.source_family(src) in ("chat", "agent"):
            raise HealthError("chat_not_authority", MSG["chat_not_authority"])
        bv = dc.bizview()
        if bv is None:
            raise HealthError("rule_failed", MSG["rule_failed"], 503)
        rule = {"type": "authority", "entity_kind": f.get("kind"), "field": f.get("field"), "prefer": src,
                "origin": "data_health", "note": f"数据体检：{dc.source_label(src)} 为准"}
        try:
            rid = await bv.add_company_rule(int(eid), rule, by_uid=int(by or 0))
        except Exception:  # noqa: BLE001
            rid = None
        if not rid:
            raise HealthError("rule_failed", MSG["rule_failed"], 503)
        _audit("data_health_rule", eid=eid, uid=by, field=str(f.get("field") or "")[:60], prefer=src[:40])
        return {"ok": True, "message": MSG["done_rule"], "rule_id": rid}
    raise HealthError("bad_action", MSG["bad_action"])


def _audit(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass


# ── 周报（通知中心·老板与经理·只写条数）────────────────────────────────────────────
def weekly_text(report: dict[str, Any]) -> str:
    c = report.get("counts") or {}
    parts = [f"{TYPE_CN[t]} {int(c.get(t) or 0)} 条" for t in _ORDER if int(c.get(t) or 0)]
    if not parts:
        return ""
    return "数据体检周报：" + "、".join(parts) + "。去「业务全景 → 数据体检」逐条处理（确认合并 / 拆开 / 去补 / 忽略）；系统不会自动改任何数据。"


async def maybe_weekly(eid: int, report: dict[str, Any]) -> bool:
    from poc_pharma.shared import datahub_common as dc
    last = float(report.get("weekly_sent_at") or 0)
    if last and dc.now() - last < 7 * DAY - 3600:
        return False
    text = weekly_text(report)
    if not text:
        return False
    try:
        from poc_pharma.shared.secretary_outbox import notify_secretary
        await notify_secretary(text, from_agent="cockpit", eid=eid, audience="all")
    except Exception:  # noqa: BLE001
        return False
    report["weekly_sent_at"] = dc.now()
    await _save(eid, report)
    return True


# ── 后台循环 ─────────────────────────────────────────────────────────────────
async def _eids() -> list[int]:
    from poc_pharma.shared import field_mapping
    return await field_mapping._eids()


async def tick() -> int:
    """到了每天该体检的时刻（本机时间 DATA_HEALTH_HOUR 点之后）且今天还没体检过 → 体检一次（同一家同时一趟）。"""
    from poc_pharma.shared import bizscan, clock
    from poc_pharma.shared import datahub_common as dc
    if not dc.available():
        return 0
    now = clock.now_local()
    if now.hour < _int_env("DATA_HEALTH_HOUR", 3, 0, 23):
        return 0
    done = 0
    for eid in await _eids():
        if not flag_on(eid) or not dc.enabled(eid):
            continue
        prev = await latest(eid)
        if prev and prev.get("ran_at"):
            ran = datetime.fromtimestamp(float(prev["ran_at"]), clock.tz())
            if ran.date() == now.date():
                continue
        if not await bizscan.try_lock(eid):
            continue
        try:
            rep = await run_one(eid)
            if rep is not None:
                done += 1
                await maybe_weekly(eid, rep)
        except Exception as exc:  # noqa: BLE001
            print(f"[data_health] 体检失败: {type(exc).__name__}")
        finally:
            await bizscan.unlock(eid)
        await asyncio.sleep(0)
    return done


async def loop() -> None:
    """main 生命周期里每 DATA_HEALTH_TICK_SEC（默认 30 分钟）看一趟；=0 关（应急）。"""
    every = _int_env("DATA_HEALTH_TICK_SEC", 1800, 0, 86400)
    if every <= 0:
        return
    await asyncio.sleep(900)
    while True:
        t0 = time.monotonic()
        try:
            await tick()
        except Exception as exc:  # noqa: BLE001
            print(f"[data_health] 这一趟失败: {type(exc).__name__}")
        await asyncio.sleep(max(60.0, every - (time.monotonic() - t0)))
