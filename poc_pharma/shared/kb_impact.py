"""知识库影响预演：上传新资料前，看它会改变 AI 哪些回答。只读、不入库、不调用 AI、不扣积分（只在本机算向量）。

怎么算：
  1. 新资料按入库同一套切片（`knowledge_base.chunk_text`）、同一个嵌入模型（`embeddings.embed_texts`·本机）算向量——**不写库**；
  2. 拿一组问题（老板这次写的几句 + 最近一次「知识库自测」用过的题）逐个检索：现有资料按入库后同一套「向量 + 关键词加权」排名
    （`knowledge_base._finish_hits`·不走二审精排、不记命中次数），再把新资料的片段放进同一个候选池重排；
  3. 新资料的片段挤进前 5、且相关度够（`KB_IMPACT_MIN_SCORE` 默认 0.5）→ 这个问题的回答**可能会变**：列出现在靠前的资料、改完后靠前的资料、新资料里最相关的那一段（过 rx_scrub）；
  4. 同名 / 同系列资料已在库里 → 提示「入库后会替换 / 归进同一份资料」；选了「机密」→ 提示同事检索本来就不看机密资料、不会改变回答。
近似说明：真实回答还会经过二审精排与同事自己的判断——这里只说「哪些问题会查到新资料」，界面如实写。
"""
from __future__ import annotations

import asyncio
import os
from typing import Any

TOP_K = 5
MAX_QUESTIONS = 20
# 「查得到」的最低相关度：新片段挤进前 5 还要够相关才算会改变回答（现有资料不足 5 篇时，弱相关的片段也会排进去）
MIN_SCORE = float(os.getenv("KB_IMPACT_MIN_SCORE", "0.5"))
MAX_CHUNKS = 200
MSG: dict[str, str] = {
    "no_text": "这份资料里没读出文字，没法预演",
    "no_questions": "请写几个想看的问题（也可以先跑一次「知识库自测」，它出的题会自动带上）",
    "confidential": "选了「机密」：同事检索本来就不看机密资料，入库后不会改变他们的回答。",
    "approx": "这里只算「哪些问题会查到新资料」：真实回答还会经过精排和同事自己的判断，以入库后实际回答为准。",
    "same_name": "库里已有同名资料，入库后会按新内容替换它",
    "series": "库里有同一份资料的其它部分",
}


class ImpactError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message, self.status = message, status


async def _self_test_questions(eid: int | None) -> list[str]:
    try:
        from poc_pharma.shared import kb_self_test
        last = await kb_self_test.last_result(eid)
        items = (last or {}).get("misses") or []      # 自测只存了没命中的题（正好是最该看的）
        out = []
        for d in items if isinstance(items, list) else []:
            q = str((d or {}).get("q") or (d or {}).get("question") or "").strip()
            if q:
                out.append(q)
        return out
    except Exception:  # noqa: BLE001
        return []


async def _existing(scope: str, qv: list[float], query: str) -> list[dict[str, Any]]:
    from poc_pharma.shared import knowledge_base as kb
    if kb.KB_BACKEND == "pgvector":
        cands = await kb._search_pgvector(scope, qv, TOP_K * 4)
        return kb._merge_candidates(cands, await kb._recall_by_exact_tokens(scope, query))
    cands = await kb._search_array(scope, qv)
    if len(cands) >= kb.KB_SEARCH_SCAN:
        cands = kb._merge_candidates(cands, await kb._recall_by_exact_tokens(scope, query))
    return cands


async def preview(scope: str, name: str, text: str, questions: list[str], *, eid: int | None = None,
                  sensitivity: str = "internal") -> dict[str, Any]:
    from poc_pharma.shared import knowledge_base as kb
    from poc_pharma.shared.embeddings import embed_query, embed_texts, rank_by_cosine
    from poc_pharma.shared.rx_scrub import scrub_text
    text = str(text or "").strip()
    if not text:
        raise ImpactError(MSG["no_text"])
    qs = [str(q).strip()[:300] for q in (questions or []) if str(q or "").strip()]
    qs = list(dict.fromkeys(qs + await _self_test_questions(eid)))[:MAX_QUESTIONS]
    if not qs:
        raise ImpactError(MSG["no_questions"])
    name = (name or "新资料").strip()[:120]
    chunks = kb.chunk_text(text, name)[:MAX_CHUNKS]
    if not chunks:
        raise ImpactError(MSG["no_text"])
    vecs = await asyncio.to_thread(embed_texts, [c["contextual"] for c in chunks])
    notes = [MSG["approx"]]
    if sensitivity == "confidential":
        notes.insert(0, MSG["confidential"])
    try:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            members = await kb.series_members(conn, scope, name)
        if any(m[0] == name for m in members):
            notes.append(MSG["same_name"])
        elif members:
            notes.append(MSG["series"])
    except Exception:  # noqa: BLE001
        pass
    results: list[dict[str, Any]] = []
    for q in qs:
        qv = await asyncio.to_thread(embed_query, q)
        try:
            cur = await _existing(scope, qv, q)
        except Exception:  # noqa: BLE001 库没建 / 读不到：当现在没有资料
            cur = []
        before = kb._finish_hits([dict(c) for c in cur], q, TOP_K)
        new_cands = [{"chunk_id": f"new:{i}", "source_name": name, "chunk_idx": chunks[i]["idx"],
                      "text": chunks[i]["raw"], "vector_score": round(float(s), 4), "new": True}
                     for i, s in rank_by_cosine(qv, vecs)[:TOP_K * 2]]
        after = kb._finish_hits([dict(c) for c in cur] + new_cands, q, TOP_K)
        entered = [h for h in after if h.get("new") and float(h.get("score") or 0) >= MIN_SCORE]
        if sensitivity == "confidential" or not entered:
            results.append({"question": q, "changes": False, "before": _names(before), "after": _names(before)})
            continue
        results.append({"question": q, "changes": True, "before": _names(before), "after": _names(after),
                        "new_rank": next(i for i, h in enumerate(after, 1) if h is entered[0]),
                        "excerpt": (await scrub_text(str(entered[0]["text"] or "")))[:200]})
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("kb_impact_preview", enterprise_id=eid, questions=len(qs),
                     changed=sum(1 for r in results if r["changes"]))
    except Exception:  # noqa: BLE001
        pass
    results.sort(key=lambda r: (not r["changes"], r.get("new_rank") or 99))
    return {"name": name, "chunks": len(chunks), "questions": len(qs), "changed_n": sum(1 for r in results if r["changes"]),
            "results": results, "notes": notes}


def _names(hits: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for h in hits:
        n = str(h.get("source_name") or "")
        if n and n not in out:
            out.append(n)
    return out


__all__ = ["MSG", "ImpactError", "TOP_K", "preview"]
