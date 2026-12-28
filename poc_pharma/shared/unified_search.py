"""一句话搜所有东西：文字、图片、录音、视频片段、素材库、以前的对话——一个框一起搜。

**全程本机检索**（知识库向量与精排都是本机模型·素材库画面标签与讲话转写是本机算好存着的）——这个功能本身不调用任何云端 AI，
机密资料照旧不上云。结果按「这个人能看到什么」过滤，与各处原来的口径一模一样：
- **公司资料**（知识库·非机密）：与 AI 同事替他查资料时同一个范围（`knowledge_base.search`·本企业内部库）。文件名后缀
  分成「资料 / 图片 / 录音 / 视频」四类；音视频还带时间索引里的命中段（点一下从那一秒开始）。
- **机密资料**：只有老板（知识库页本就只给老板看）；只做本机关键词检索。
- **素材库**：老板 / 经理看全企业，其他人只看自己的草稿（`media_library.library` 同一个 owners 口径）；画面标签 / 描述 / 讲话带时间点。
- **以前的对话**：只搜本人自己的对话中枢会话（`past_chats.search` 同一套·老板也搜不到员工的）。价格红线：所有片段在回
给界面前过 `rx_scrub.scrub_text`（受管制品名与价格同现抹价·价格红线文本侧出口）；再按**整段原文 + 资料名**用宽名单（
compute_guard.restricted_names·读不到当命中）判一次——命中就把片段与标题里的价格写法和数字一律抹掉（片段只截 160 字，品
名在截窗外 / 在资料名里时，rx_scrub 看不到品名、价格原样露出）。读不到的那一路记进 `partial`（界面如实说「部分来源暂时
读不到」，绝不显示成「没有结果」）。企业开关 `FF_UNIFIED_SEARCH`（出厂开）。
"""
from __future__ import annotations

import asyncio
import re
import unicodedata
from typing import Any

FLAG = "FF_UNIFIED_SEARCH"
MAX_Q = 80
_IMG_EXT = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".heif", ".avif", ".svg")
GROUPS: tuple[tuple[str, str], ...] = (("doc", "资料"), ("image", "图片"), ("audio", "录音"), ("video", "视频片段"),
                                       ("media", "素材库"), ("chat", "以前的对话"))
SNIPPET = 160


def flag_on(eid: Any) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags.is_on_for(int(eid), FLAG, default=True)) if eid else bool(runtime_flags.is_on(FLAG, default=True))
    except Exception:  # noqa: BLE001
        return True


def clean_query(q: Any) -> str:
    s = unicodedata.normalize("NFKC", str(q or ""))
    s = re.sub(r"[\x00-\x1f\x7f]", " ", s)
    return re.sub(r"\s+", " ", s).strip()[:MAX_Q]


def kind_of(name: str) -> str:
    n = (name or "").lower()
    if n.endswith(_IMG_EXT):
        return "image"
    from poc_pharma.shared import media_time_index as mti
    return mti.kind_of(n) or "doc"


def _snip(text: str, q: str, width: int = SNIPPET) -> str:
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    toks = [x for x in q.lower().split(" ") if x]
    i = t.lower().find(toks[0]) if toks else -1
    start = max(0, i - 30) if i >= 0 else 0
    return ("…" if start else "") + t[start:start + width] + ("…" if start + width < len(t) else "")


async def _scrub(text: str) -> str:
    from poc_pharma.shared import rx_scrub
    return await rx_scrub.scrub_text(text)


_PH = "【依规不显示】"


async def _restricted_names() -> set[str] | None:
    try:
        from poc_pharma.shared import compute_guard
        return await compute_guard.restricted_names()
    except Exception:  # noqa: BLE001 读不到 → 从严
        return None


def _has_rx(texts: list[str], names: set[str]) -> bool:
    from poc_pharma.shared import compute_guard
    return compute_guard.any_rx(texts, names)


def _price_pat() -> Any:
    from poc_pharma.shared.rx_scrub import _PRICE_PAT  # 价格写法唯一来源（只读用·不改）
    return _PRICE_PAT


_NUM = re.compile(r"(?<![A-Za-z_])\d[\d,]*(?:\.\d+)?")


def _masker(names: set[str] | None) -> Any:
    """命中受管制的结果：价格写法 → 占位；再把其余数字也抹掉（受管制品名里自带的编号 / 数字不动）。
    为什么连裸数字一起抹：片段是截窗，「出厂 88 / 盒」这种没货币符号的写法价格正则认不出（同 compute_guard.mask_rx_lines 的理由）。"""
    keep = sorted((n for n in (names or ()) if n), key=len, reverse=True)
    split_re = re.compile("(" + "|".join(re.escape(n) for n in keep) + ")") if keep else None

    def _mask(text: str) -> str:
        s = _price_pat().sub(_PH, text or "")
        if split_re is None:
            return _NUM.sub(_PH, s)
        parts = split_re.split(s)
        return "".join(p if i % 2 else _NUM.sub(_PH, p) for i, p in enumerate(parts))
    return _mask


def _is_boss(user: dict[str, Any]) -> bool:
    return str(user.get("role") or "") == "boss"


async def _kb_scope(user: dict[str, Any]) -> str:
    from poc_pharma.dashboard_api import _kb_scope as scope_of
    return await scope_of("", user)


async def _kb_leg(user: dict[str, Any], q: str) -> list[dict[str, Any]]:
    from poc_pharma.shared import knowledge_base as kb
    scope = await _kb_scope(user)
    hits = await kb.search(scope, q, top_k=10)
    out: list[dict[str, Any]] = []
    for h in hits:
        name = str(h.get("source_name") or "")
        out.append({"group": kind_of(name), "title": name, "snippet": _snip(str(h.get("text") or ""), q),
                    "score": float(h.get("score") or 0), "source": "kb", "ref": {"name": name},
                    "_full": str(h.get("text") or "")})
    return out


async def _kb_confidential_leg(user: dict[str, Any], q: str) -> list[dict[str, Any]]:
    """机密资料：只给老板；只做本机关键词（库里查·不调任何模型）。"""
    if not _is_boss(user):
        return []
    from poc_pharma.db import db_client
    scope = await _kb_scope(user)
    like = "%" + q.split(" ")[0].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    async with db_client.get_connection() as conn:
        rows = await conn.fetch(
            "SELECT source_name, text FROM kb_chunks WHERE chat_id=$1 AND sensitivity='confidential' "
            "AND text ILIKE $2 ESCAPE '\\' LIMIT 10", scope, like)
    return [{"group": kind_of(str(r["source_name"])), "title": str(r["source_name"]),
             "snippet": _snip(str(r["text"] or ""), q), "score": 0.5, "source": "kb", "confidential": True,
             "ref": {"name": str(r["source_name"])}, "_full": str(r["text"] or "")} for r in rows]


async def _time_leg(user: dict[str, Any], q: str) -> list[dict[str, Any]]:
    from poc_pharma.shared import media_time_index as mti
    scope = await _kb_scope(user)
    rows = await mti.search(scope, q, include_confidential=_is_boss(user), limit=10)
    out: list[dict[str, Any]] = []
    for r in rows:
        for h in r.get("hits") or []:
            out.append({"group": r.get("media_kind") or "video", "title": r["source"], "snippet": str(h.get("text") or ""),
                        "t": h.get("s"), "t_end": h.get("e"), "hit_kind": h.get("kind"), "score": 0.9,
                        "source": "kb_time", "confidential": bool(r.get("confidential")),
                        "ref": {"name": r["source"], "t": h.get("s")},
                        "_full": " ".join(str(x.get("text") or "") for x in r.get("hits") or [])})
    return out


async def _media_leg(user: dict[str, Any], q: str) -> list[dict[str, Any]]:
    from poc_pharma.shared import content_store as cs
    from poc_pharma.shared import media_library as ml
    eid = int(user["enterprise_id"])
    owners = None if cs.is_manager(user) else cs.owner_keys(user)
    lib = await ml.library(eid, owners=owners, q=q, mode="all", limit=20)
    out: list[dict[str, Any]] = []
    for it in lib.get("items") or []:
        hits = [h for h in it.get("hits") or [] if isinstance(h, dict)]
        if not hits:
            continue
        h = hits[0]
        snippet = str(h.get("text") or h.get("tag") or "")
        proxy = it.get("proxy") if isinstance(it.get("proxy"), dict) else {}
        out.append({"group": "media", "title": str(it.get("label") or it.get("draft_title") or it.get("media_id") or ""),
                    "snippet": snippet, "t": h.get("t"), "hit_kind": h.get("type"), "score": 0.8, "source": "media",
                    "thumb_url": it.get("thumb_url"),
                    "ref": {"draft_id": it.get("draft_id"), "media_id": it.get("media_id"), "t": h.get("t"),
                            "play_url": proxy.get("url")},
                    "_full": " ".join(str(x.get("text") or x.get("tag") or "") for x in hits)})
    return out


async def _chat_leg(user: dict[str, Any], q: str) -> list[dict[str, Any]]:
    from poc_pharma.shared import past_chats
    eid, uid = int(user["enterprise_id"]), int(user["user_id"])
    res = await past_chats.search(user, "", f"dash:{eid}:{uid}:search", q, 5)
    if res.get("error"):
        raise RuntimeError("past_chats_unavailable")
    out: list[dict[str, Any]] = []
    for r in res.get("results") or []:
        ex = [str(x) for x in r.get("excerpts") or []]
        out.append({"group": "chat", "title": str(r.get("title") or ""), "snippet": (ex[0] if ex else "")[:SNIPPET],
                    "date": r.get("date"), "score": 0.6, "source": "chat", "ref": {}, "_full": " ".join(ex)})
    return out


_LEGS = (("kb", _kb_leg), ("kb_confidential", _kb_confidential_leg), ("kb_time", _time_leg), ("media", _media_leg),
         ("chat", _chat_leg))


async def search_all(user: dict[str, Any], q: Any, *, per_group: int = 8) -> dict[str, Any]:
    """→ {q, groups: [{key, title, items}], total, partial: [读不到的那几路]}。user = 已登录的本人（企业号 / 账号 / 角色）。"""
    qq = clean_query(q)
    if not qq:
        return {"q": "", "groups": [], "total": 0, "partial": []}
    results = await asyncio.gather(*(fn(user, qq) for _k, fn in _LEGS), return_exceptions=True)
    items: list[dict[str, Any]] = []
    partial: list[str] = []
    for (key, _fn), res in zip(_LEGS, results, strict=True):
        if isinstance(res, BaseException):
            print(f"[unified-search] {key} 读不到(忽略): {type(res).__name__}")
            partial.append(key)
            continue
        items.extend(res)
    # 同一份资料：时间索引那条（带秒数）优先、普通片段去重
    seen: set[tuple[str, str, Any]] = set()
    uniq: list[dict[str, Any]] = []
    for it in sorted(items, key=lambda x: -float(x.get("score") or 0)):
        k = (str(it.get("source")), str(it.get("title")), it.get("t") if it.get("t") is not None else it.get("snippet", "")[:40])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(it)
    names = await _restricted_names()
    mask = _masker(names)
    for it in uniq:                                   # 价格红线文本侧：受管制品名与价格同现抹价
        full = str(it.pop("_full", "") or "")
        it["snippet"] = await _scrub(str(it.get("snippet") or ""))
        it["title"] = await _scrub(str(it.get("title") or ""))
        # 整段原文 + 资料名用宽名单判（读不到 = 命中）；命中 → 片段与标题的价格写法与数字一律抹
        if names is None or _has_rx([full, it["title"], it["snippet"]], names):
            it["snippet"], it["title"] = mask(it["snippet"]), mask(it["title"])
            ref = it.get("ref")
            if isinstance(ref, dict) and isinstance(ref.get("name"), str) and _price_pat().search(ref["name"]):
                ref["name"] = _price_pat().sub(_PH, ref["name"])   # 资料名里直接写了价格：跳转键也不留价
            it["rx_masked"] = True
    for it in items:
        it.pop("_full", None)
    groups = []
    for key, title in GROUPS:
        g = [it for it in uniq if it.get("group") == key][:per_group]
        if g:
            groups.append({"key": key, "title": title, "items": g})
    return {"q": qq, "groups": groups, "total": sum(len(g["items"]) for g in groups), "partial": partial}


__all__ = ["FLAG", "GROUPS", "clean_query", "flag_on", "kind_of", "search_all"]
