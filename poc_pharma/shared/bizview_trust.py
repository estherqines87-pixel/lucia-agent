"""来源可信度学习（人定规则、AI 在规则里判断）。

讨论全文「人定规则」一节：AI 从历史里学到的规律（「这家的 ERP 总是晚更新几天」）**不会自己悄悄变成规则**，而是先提给老板：
「我发现……要不要以后按这个处理？」老板点头，才升级成正式的公司规矩（bizview.add_company_rule）。

怎么学：
- 判出矛盾 = 错；说的是不同步骤 / 只是往前走了 / 比不了 = 不计（不冤枉人）。选了「以某来源为准」的：那个来源算对，当时
  跟它判成矛盾的来源算错。
- 晚更新：判错的来源记下「等它跟上」；记一次「晚了几天」（从最早说对的那一刻算起·60 天没跟上不再等）。
- 按企业、按字段统计每个来源的对错次数 / 准确率 / 平均晚几天（biz_docs·kind bv_trust·ref=字段）。
- 样本够了（BIZVIEW_TRUST_MIN_SAMPLES·默认 8 次）、最准的来源准确率 ≥ 85% 且比别的来源高出 20 个百分点以上、它又还不是
  这个字段的头号权威来源、也不是外来说法（客户聊天 / 电商平台只当信号）→ 记一条建议（kind bv_suggest）并在通知中心告诉老板一次。老板「以后按这个来」（只老板·界面再验身份）
  → 调 bizview.add_company_rule；「先不用」→ 90 天内不再提。开关 FF_BIZVIEW_TRUST_HINTS（企业级·出厂开·只提建议）。
**全仓只有 accept() 一处调 add_company_rule（锁）**；统计 / 建议都不改任何判定。
"""
from __future__ import annotations

import os
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from poc_pharma.shared import bizview_compare as bc
from poc_pharma.shared import bizview_conflicts as bvc

TRUST = "bv_trust"
SUGGEST = "bv_suggest"
FLAG = "FF_BIZVIEW_TRUST_HINTS"
GOOD = 0.85
MARGIN = 0.20
MUTE_DAYS = 90
CATCHUP_DAYS = 60

MSG = {
    "not_found": "没有这条建议",
    "done": "这条建议已经处理过了",
    "boss_only": "只有老板能把建议定成公司规矩",
    "rule_failed": "这次没定上，请稍后再试",
    "off": "业务全景没有打开（或还没就绪）",
}


class TrustError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(MSG.get(code, code))
        self.code = code


def _now() -> datetime:
    return datetime.now(UTC)


def min_samples() -> int:
    try:
        return max(3, int(os.getenv("BIZVIEW_TRUST_MIN_SAMPLES", "8")))
    except ValueError:
        return 8


def hints_on(eid: Any) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags.is_on_for(eid, FLAG))
    except Exception:  # noqa: BLE001
        return False


# ── 记对错 ──────────────────────────────────────────────────────────────────────
async def judge_sources(doc: dict[str, Any], resolution: dict[str, Any]) -> dict[str, str]:
    """→ {来源: right / wrong}（不计的不出现）。"""
    d = doc.get("data") or {}
    kind = str(d.get("kind") or bc.TEXT)
    claims = bvc.claims_of(doc)
    out: dict[str, str] = {}
    chosen_src = str(resolution.get("source") or "")
    if resolution.get("choice") == "source" and chosen_src:
        out[chosen_src] = "right"
        for p in d.get("pairs") or []:
            if p.get("verdict") != bc.CONFLICT:
                continue
            if p.get("a") == chosen_src and p.get("b"):
                out.setdefault(str(p["b"]), "wrong")
            elif p.get("b") == chosen_src and p.get("a"):
                out.setdefault(str(p["a"]), "wrong")
    truth = bc.Claim(source="human", value=resolution.get("value"), as_of=time.time())
    ctx = bc.Ctx(judge_ok=False)
    for c in claims:
        if c.source in out or c.source == "human":
            continue
        pv = await bc.compare_pair(kind, c, truth, ctx)
        if pv.verdict == bc.CONSISTENT:
            out[c.source] = "right"
        elif pv.verdict == bc.CONFLICT:
            out[c.source] = "wrong"
    return out


async def _bump(eid: Any, field: str, d: dict[str, Any], upd: dict[str, dict[str, float]]) -> dict[str, Any]:
    """按字段那一条统计加数（乐观并发：版本号对不上重试 3 次）。"""
    from poc_pharma.shared import biz_store
    st = biz_store.store()
    ref = field[:80]
    for _ in range(3):
        rows = await st.list(TRUST, eid, ref=ref, limit=1)
        doc = rows[0] if rows else None
        data = dict((doc or {}).get("data") or {"field": field, "sources": {}, "v": 0})
        data["field_label"] = d.get("field_label") or bvc.field_label(field)
        data["kind"] = d.get("kind") or ""
        srcs = {k: dict(v) for k, v in (data.get("sources") or {}).items()}
        for src, inc in upd.items():
            s = srcs.setdefault(src, {"n": 0, "right": 0, "wrong": 0, "lag_sum": 0.0, "lag_n": 0})
            for k, v in inc.items():
                s[k] = (s.get(k) or 0) + v
        data["sources"] = srcs
        ver = int(data.get("v") or 0)
        data["v"] = ver + 1
        if doc is None:
            await st.insert(TRUST, eid, data, status="active", ref=ref)
            return data
        if await st.update(TRUST, eid, doc["id"], {"data": data}, expect_data={"v": ver}):
            return data
    return {}


async def record_outcome(eid: int, doc: dict[str, Any], resolution: dict[str, Any]) -> dict[str, str]:
    """记各来源对错、登记要等着跟上的来源、样本够了就看要不要提建议。绝不改任何判定。"""
    from poc_pharma.shared import biz_store
    d = dict(doc.get("data") or {})
    field = str(d.get("field") or "")
    if not field:
        return {}
    marks = await judge_sources(doc, resolution)
    if not marks:
        return {}
    upd: dict[str, dict[str, float]] = {
        src: {"n": 1, "right": 1 if m == "right" else 0, "wrong": 1 if m == "wrong" else 0} for src, m in marks.items()}
    await _bump(eid, field, d, upd)
    rights = [c.as_of for c in bvc.claims_of(doc) if marks.get(c.source) == "right" and c.as_of]
    truth_at = min(rights) if rights else time.time()
    wait = {src: {"truth_at": truth_at, "since": time.time()} for src, m in marks.items() if m == "wrong"}
    if wait:
        fresh = await biz_store.store().get(bvc.KIND, eid, int(doc["id"]))   # 只补「等它跟上」一项，别的照库里此刻的
        if fresh is not None:
            fd = dict(fresh.get("data") or {})
            fd["catchup"] = wait
            await biz_store.store().update(bvc.KIND, eid, fresh["id"], {"data": fd})
    await maybe_suggest(eid, field)
    return marks


async def on_scan(eid: int, entity_id: int, groups: dict[str, list[bc.Claim]]) -> int:
    """看对象时顺带。返回记了几次。"""
    from poc_pharma.shared import biz_store
    st = biz_store.store()
    n = 0
    for fname, claims in groups.items():
        ref = f"e{int(entity_id)}:{fname}"[:80]
        for doc in await st.list(bvc.KIND, eid, status=("resolved",), ref=ref, limit=3):
            d = dict(doc.get("data") or {})
            wait = dict(d.get("catchup") or {})
            res = d.get("resolution") or {}
            if not wait or not isinstance(res, dict):
                continue
            truth = bc.Claim(source="human", value=res.get("value"), as_of=time.time())
            latest = {c.source: c for c in bc.latest_by_source(claims)}
            changed = False
            for src, w in list(wait.items()):
                since = float((w or {}).get("since") or 0)
                c = latest.get(src)
                if time.time() - since > CATCHUP_DAYS * 86400:
                    wait.pop(src)
                    changed = True
                    continue
                if c is None or c.as_of <= since:
                    continue
                pv = await bc.compare_pair(str(d.get("kind") or bc.TEXT), c, truth, bc.Ctx(judge_ok=False))
                if pv.verdict == bc.CONSISTENT:
                    lag = max(0.0, (c.as_of - float((w or {}).get("truth_at") or since)) / 86400.0)
                    await _bump(eid, fname, d, {src: {"lag_sum": round(lag, 2), "lag_n": 1}})
                    wait.pop(src)
                    changed = True
                    n += 1
            if changed:
                d["catchup"] = wait
                await st.update(bvc.KIND, eid, doc["id"], {"data": d})
                if n:
                    await maybe_suggest(eid, fname)
    return n


# ── 建议（只提·老板点头才成规矩）──────────────────────────────────────────────────
def _acc(s: dict[str, Any]) -> float:
    n = int(s.get("right") or 0) + int(s.get("wrong") or 0)
    return (int(s.get("right") or 0) / n) if n else 0.0


def _lag(s: dict[str, Any]) -> float | None:
    ln = int(s.get("lag_n") or 0)
    return (float(s.get("lag_sum") or 0) / ln) if ln else None


def pick(sources: dict[str, dict[str, Any]], need: int) -> tuple[str, str] | None:
    """(最准的来源, 最不准的来源)——够格才返回：样本够、准确率 ≥ 85%、比最不准的高 20 个百分点以上。"""
    graded = {k: v for k, v in sources.items() if int(v.get("right") or 0) + int(v.get("wrong") or 0) >= need}
    if len(graded) < 2:
        return None
    # 客户聊天 / 电商平台这类外来说法只当信号，永远不建议当「以它为准」的来源；人工确认本身也不算一个来源
    inner = [k for k in graded if not bvc.is_external(k) and k != "human"]
    if not inner:
        return None
    best = max(inner, key=lambda k: (_acc(graded[k]), int(graded[k].get("right") or 0), k))
    worst = min(graded, key=lambda k: (_acc(graded[k]), -int(graded[k].get("wrong") or 0)))
    if best == worst or _acc(graded[best]) < GOOD or _acc(graded[best]) - _acc(graded[worst]) < MARGIN:
        return None
    return best, worst


def suggestion_text(field_label: str, best: str, worst: str, sources: dict[str, dict[str, Any]]) -> str:
    b, w = sources[best], sources[worst]
    total = max(int(b.get("right") or 0) + int(b.get("wrong") or 0), 1)
    lag = _lag(w)
    lag_s = f"，平均晚更新 {lag:.0f} 天" if lag is not None and lag >= 1 else ""
    return (f"过去 {total} 次「{field_label}」对不上时，{bvc.source_label(best)}有 {int(b.get('right') or 0)} 次是对的"
            f"（{round(_acc(b) * 100)}%）；{bvc.source_label(worst)}有 {int(w.get('wrong') or 0)} 次不对{lag_s}。"
            f"以后「{field_label}」以{bvc.source_label(best)}为准？")


async def maybe_suggest(eid: Any, field: str) -> dict[str, Any] | None:
    from poc_pharma.shared import biz_store
    if not hints_on(eid):
        return None
    st = biz_store.store()
    rows = await st.list(TRUST, eid, ref=field[:80], limit=1)
    if not rows:
        return None
    data = rows[0].get("data") or {}
    sources = data.get("sources") or {}
    got = pick(sources, min_samples())
    if got is None:
        return None
    best, worst = got
    auth = bvc.authority(int(eid), field)
    if auth and (auth[0] == best or auth[0] == best.split(":", 1)[0]):
        return None                                                  # 已经是头号权威来源：不用提
    for old in await st.list(SUGGEST, eid, ref=field[:80], limit=5):
        if old.get("status") in ("open", "accepted"):
            return None
        due = old.get("due_at")
        if old.get("status") == "declined" and isinstance(due, datetime) and due > _now():
            return None                                              # 老板说过先不用：90 天内不再提
    fl = str(data.get("field_label") or bvc.field_label(field))
    order = [best] + [s for s in sorted(sources, key=lambda k: -_acc(sources[k])) if s != best]
    for a in auth:
        if a not in order:
            order.append(a)
    sug = {"field": field, "field_label": fl, "prefer": best, "worst": worst, "order": order[:8],
           "text": suggestion_text(fl, best, worst, sources),
           "stats": {k: {kk: v.get(kk) for kk in ("right", "wrong", "lag_sum", "lag_n")} for k, v in sources.items()}}
    sid = await st.insert(SUGGEST, eid, sug, status="open", ref=field[:80])
    try:
        from poc_pharma.shared.secretary_outbox import notify_secretary
        names = await bvc.names_now()
        text = bvc.guard(["我发现：" + str(sug["text"]) + "要不要以后按这个处理？请到 Lucia「业务全景 → 信息不一致 → 来源可信度」里看一眼。"],
                         names)[0]
        await notify_secretary(text, from_agent="cockpit", eid=eid, audience="boss")
    except Exception:  # noqa: BLE001
        pass
    bvc._audit("bizview_trust_suggested", eid=eid, id=sid, field=field[:40])
    return {**sug, "id": sid}


async def suggestions(eid: Any) -> list[dict[str, Any]]:
    from poc_pharma.shared import biz_store
    names = await bvc.names_now()
    out = []
    for r in await biz_store.store().list(SUGGEST, eid, limit=50):
        if r.get("status") not in ("open", "accepted"):
            continue
        d = r.get("data") or {}
        out.append({"id": r["id"], "status": r.get("status"), "field_label": d.get("field_label") or "",
                    "prefer_label": bvc.source_label(str(d.get("prefer") or "")),
                    "text": bvc.guard([str(d.get("text") or "")], names)[0],
                    "created_at": biz_store.iso(r.get("created_at"))})
    return out


async def stats(eid: Any) -> list[dict[str, Any]]:
    from poc_pharma.shared import biz_store
    out = []
    for r in await biz_store.store().list(TRUST, eid, limit=200):
        d = r.get("data") or {}
        for src, s in (d.get("sources") or {}).items():
            n = int(s.get("right") or 0) + int(s.get("wrong") or 0)
            lag = _lag(s)
            out.append({"field": d.get("field"), "field_label": d.get("field_label") or "", "source": src,
                        "source_label": bvc.source_label(src), "samples": n, "right": int(s.get("right") or 0),
                        "wrong": int(s.get("wrong") or 0), "accuracy": round(_acc(s), 3) if n else None,
                        "lag_days": round(lag, 1) if lag is not None else None})
    out.sort(key=lambda x: (str(x["field_label"]), -(x["samples"] or 0)))
    return out


async def _sug(user: dict[str, Any], sid: int) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    doc: dict[str, Any] | None = await biz_store.store().get(SUGGEST, user.get("enterprise_id"), int(sid))
    if not doc:
        raise TrustError("not_found")
    if doc.get("status") != "open":
        raise TrustError("done")
    return doc


async def accept(user: dict[str, Any], sid: int) -> dict[str, Any]:
    """老板点头：把建议定成公司规矩（bizview.add_company_rule）。**全仓唯一调 add_company_rule 的地方**。"""
    from poc_pharma.shared import biz_store
    if user.get("role") != "boss":
        raise TrustError("boss_only")
    doc = await _sug(user, sid)
    d = dict(doc.get("data") or {})
    m = bvc.bv()
    if m is None:
        raise TrustError("off")
    rule = {"type": "authority", "field": d.get("field"), "prefer": [d.get("prefer")], "order": d.get("order") or [],
            "note": d.get("text") or "", "origin": "trust_suggestion", "suggestion_id": int(doc["id"])}
    try:
        rid = await m.add_company_rule(int(user["enterprise_id"]), rule, by_uid=int(user["user_id"]))
    except Exception:  # noqa: BLE001
        rid = None
    if not rid:
        raise TrustError("rule_failed")
    d.update({"rule_id": int(rid), "accepted_by": int(user["user_id"]), "accepted_at": _now().isoformat()})
    if not await biz_store.store().update(SUGGEST, user.get("enterprise_id"), doc["id"],
                                          {"status": "accepted", "data": d}, expect_status="open"):
        raise TrustError("done")
    bvc._audit("bizview_trust_accepted", eid=user.get("enterprise_id"), id=doc["id"], uid=user.get("user_id"),
               rule=int(rid))
    return {"id": doc["id"], "status": "accepted", "rule_id": int(rid)}


async def decline(user: dict[str, Any], sid: int) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    if user.get("role") != "boss":
        raise TrustError("boss_only")
    doc = await _sug(user, sid)
    await biz_store.store().update(SUGGEST, user.get("enterprise_id"), doc["id"],
                                   {"status": "declined", "due_at": _now() + timedelta(days=MUTE_DAYS)},
                                   expect_status="open")
    bvc._audit("bizview_trust_declined", eid=user.get("enterprise_id"), id=doc["id"], uid=user.get("user_id"))
    return {"id": doc["id"], "status": "declined"}


async def sweep() -> int:
    """「先不用」满 90 天的建议放开（下次样本再达标时可以再提一次）。"""
    from poc_pharma.shared import biz_store
    st = biz_store.store()
    n = 0
    for r in await st.due(SUGGEST, _now(), status=("declined",), limit=200):
        await st.update(SUGGEST, r["enterprise_id"], r["id"], {"status": "expired", "due_at": None})
        n += 1
    return n
