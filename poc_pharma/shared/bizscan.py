"""数据中枢·业务视图扫描（C12-3 报表的「跨渠道客户活跃度 / 各来源数据新鲜度」+ C12-4 数据体检共用的那一趟）。

只读：按页取实体（bizview.entities）+ 抽一部分实体看它们的断言（bizview.facts），算
  · 各来源最近一次说话的时间 / 断言条数 / 涉及多少实体（新鲜度）；
  · 客户在各渠道最近 30 / 90 天的往来次数（活跃度·前 50 个最近有往来的客户）；
有上限（每类实体最多 DATAHUB_SCAN_PER_KIND 条·每类最多看 DATAHUB_SCAN_FACTS_PER_KIND 个实体的断言：一半最近更新的、一半最久没更新的
——只看最近更新的会漏掉已经不更新的来源），每 25 次查询让一下事件循环；不花积分、不调模型。
结果存共用表 biz_docs（kind="datahub_scan"·ref="latest"·一家企业一条·覆盖写）。其它模块可以挂「访客」在同一趟里顺手做自己的检查
（data_health 的体检就是这样挂上来的），不用再扫一遍。
"""
from __future__ import annotations

import asyncio
import os
import time
from collections import Counter
from typing import Any, Protocol

KIND = "datahub_scan"
REF = "latest"
DAY = 86400.0


class Visitor(Protocol):
    def entities(self, kind: str, items: list[dict[str, Any]]) -> None: ...

    def facts(self, kind: str, item: dict[str, Any], facts: list[dict[str, Any]]) -> None: ...


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(os.getenv(name) or default)))
    except ValueError:
        return default


def _sample(items: list[dict[str, Any]], cap: int) -> list[dict[str, Any]]:
    """一半最近更新的 + 一半最久没更新的（按 updated_at·认不出时间的排在最旧）。"""
    from poc_pharma.shared import datahub_common as dc
    if len(items) <= cap:
        return list(items)
    srt = sorted(items, key=lambda it: dc.ts(it.get("updated_at")) or 0.0, reverse=True)
    half = cap // 2
    picked = srt[:half] + srt[-(cap - half):]
    seen: set[Any] = set()
    out = []
    for it in picked:
        if it.get("entity_id") not in seen:
            seen.add(it.get("entity_id"))
            out.append(it)
    return out


def fact_time(f: dict[str, Any]) -> float | None:
    from poc_pharma.shared import datahub_common as dc
    return dc.ts(f.get("as_of")) or dc.ts(f.get("recorded_at")) or dc.ts(f.get("created_at"))


async def scan(eid: int, *, visitors: tuple[Any, ...] = ()) -> dict[str, Any] | None:
    """扫一趟 → 统计（并存成 latest）。业务视图不在 / 没开 / 第一类就读不到 → None。"""
    from poc_pharma.shared import datahub_common as dc
    if not dc.enabled(eid):
        return None
    per_kind = _int_env("DATAHUB_SCAN_PER_KIND", 2000, 10, 50_000)
    facts_cap = _int_env("DATAHUB_SCAN_FACTS_PER_KIND", 300, 0, 5000)
    now = dc.now()
    counts: dict[str, int] = {}
    truncated = False
    failed: list[str] = []
    src: dict[str, dict[str, Any]] = {}
    activity: list[dict[str, Any]] = []
    calls = 0
    for kind in dc.KINDS:
        items, trunc = await dc.iter_entities(eid, kind, cap=per_kind)
        if items is None:
            failed.append(kind)
            continue
        counts[kind] = len(items)
        truncated = truncated or trunc
        for v in visitors:
            v.entities(kind, items)
        for it in _sample(items, facts_cap):
            fs = await dc.facts(eid, it.get("entity_id"))
            calls += 1
            if calls % 25 == 0:
                await asyncio.sleep(0)
            if fs is None:
                continue
            d30: Counter[str] = Counter()
            d90: Counter[str] = Counter()
            last = 0.0
            for f in fs:
                s = str(f.get("source") or "").strip().lower() or "other"
                t = fact_time(f)
                e = src.setdefault(s, {"last": 0.0, "facts": 0, "entities": set(), "kinds": set()})
                e["facts"] += 1
                e["entities"].add((kind, it.get("entity_id")))
                e["kinds"].add(kind)
                if t:
                    e["last"] = max(e["last"], t)
                    last = max(last, t)
                    fam = dc.source_family(s)
                    if now - t <= 30 * DAY:
                        d30[fam] += 1
                    if now - t <= 90 * DAY:
                        d90[fam] += 1
            if kind == "customer" and last:
                activity.append({"entity_id": it.get("entity_id"), "name": dc.neutral(dc.name_of(it), 60), "last": last,
                                 "d30": dict(d30), "d90": dict(d90)})
            for v in visitors:
                v.facts(kind, it, fs)
    if not counts:
        return None
    activity.sort(key=lambda a: -float(a["last"]))
    stats = {"ran_at": now, "counts": counts, "truncated": truncated, "failed": failed, "facts_calls": calls,
             "sources": sorted(({"source": s, "label": dc.source_label(s), "last": e["last"] or None, "facts": e["facts"],
                                 "entities": len(e["entities"]), "kinds": sorted(e["kinds"])} for s, e in src.items()),
                               key=lambda x: x["source"]),
             "activity": activity[:50], "sampled_customers": len(activity)}
    await save(eid, stats)
    return stats


def _store() -> Any:
    from poc_pharma.shared import biz_store
    return biz_store.store()


async def save(eid: int, stats: dict[str, Any]) -> None:
    st = _store()
    rows = await st.list(KIND, eid, ref=REF, limit=1)
    if rows:
        await st.update(KIND, eid, int(rows[0]["id"]), {"data": stats, "status": "done"})
    else:
        await st.insert_capped(KIND, eid, REF, 1, ("done",), stats, status="done")


async def latest(eid: int) -> dict[str, Any] | None:
    rows = await _store().list(KIND, eid, ref=REF, limit=1)
    return dict(rows[0].get("data") or {}) if rows else None


# ── 同一家企业同一时间只扫一趟 ────────────────────────────────────────────────
_RUNNING: set[int] = set()


async def try_lock(eid: int, ttl: int = 1800) -> bool:
    if eid in _RUNNING:
        return False
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        if not await r.set(f"datahub:scan:lock:{int(eid)}", str(time.time()), ex=ttl, nx=True):
            return False
    except Exception:  # noqa: BLE001 - 缓存库不在：只在本进程里排（main 是单进程）
        pass
    _RUNNING.add(eid)
    return True


async def unlock(eid: int) -> None:
    _RUNNING.discard(eid)
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        await r.delete(f"datahub:scan:lock:{int(eid)}")
    except Exception:  # noqa: BLE001
        pass
