"""以图搜图+ 拍照认商品+ 现场照片检查（行业规则框架）。全程本机、不上云。

**以图搜图**（78）：拿一张图，在素材库（照片 + 视频每段的代表帧）和知识库图片里找「几乎一样 / 很像」的——用与素材库去重同一套
64 位感知指纹（`media_shots.analyze_image_sync`·距离 ≤ 6 = 几乎一样、≤ 12 = 很像）。范围与原有口径相同：素材库老板 / 经理看全企业、
其他人只看自己的草稿；知识库原件只有老板看得到（知识库页本就只给老板）。「同一种东西的不同照片」（语义相似）要等本机图像向量模型——
接口 `image_embed()` 已留好（调识别容器的 `/v1/embed/image`·现在没有这个服务 = 返回 None = 只做指纹），候选模型写在交接里。

**拍照认商品**（79）：本机认字（识别容器 `local_read(ocr)` + 有显卡时补图意）→ 和产品库比对（批准文号 / 产品编号精确命中最高，
其次品名 / 通用名 / 品牌 / 规格出现在认出的字里，再次模糊相似）→ 给最可能的几款（编号 / 品名 / 规格 / 为什么像）。
**结果里永远没有价格**（要价格走原来的查价工具·价格红线照旧）；受管制品类额外带结构化标记与合规提示（出口 filter_rx_price 接管·锁）。

**现场照片检查**（81）：规则包（按行业·JSON）× 一张照片的识别结果（认出的字 / 图意 / 数字）→ 逐条判「通过 / 不通过 / 看不出」。
规则只有四种、全是确定性判断（不让 AI 判对错）：`text_present`（照片里要出现这些字之一）/ `text_absent`（不许出现）/
`number_range`（认出的某个读数要在范围内·仪表读数）/ `count_at_least`（某个字出现至少几次·陈列排面）。出厂带三个示例包：
门店陈列 / 施工进度 / 仪表读数；企业可以自己存规则包（`compliance_packs` 不建表·存在知识库同一台机器的缓存库键里·老板 / 经理改）。
开关：企业功能开关 `FF_VISUAL_SEARCH`（出厂开·本机算）。
"""
from __future__ import annotations

import asyncio
import contextlib
import difflib
import json
import os
import re
import tempfile
import unicodedata
from pathlib import Path
from typing import Any

FLAG = "FF_VISUAL_SEARCH"
NEAR, SIMILAR = 6, 12
MAX_KB_IMAGES = 400
_KB_IMG_MIME = ("image/png", "image/jpeg", "image/gif", "image/webp", "image/bmp", "image/tiff")


def flag_on(eid: Any) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags.is_on_for(int(eid), FLAG, default=True))
    except Exception:  # noqa: BLE001
        return True


def _norm(s: Any) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(s or ""))).strip()


# ═══════════════ 指纹 ═══════════════
def hash_of(raw: bytes, name: str = "q.jpg") -> int | None:
    """一张图 → 64 位感知指纹（与素材库同一算法）。读不出 / 纯黑纯白没细节 → None。"""
    from poc_pharma.shared import media_shots
    fd, p = tempfile.mkstemp(suffix="_" + os.path.basename(name or "q.jpg")[-40:])
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        r = media_shots.analyze_image_sync(Path(p), name)
    finally:
        with contextlib.suppress(OSError):
            os.remove(p)
    hs = r.get("h") or [] if r.get("ok") else []
    try:
        return int(str(hs[0]), 16) if hs else None
    except ValueError:
        return None


def _dist(q: int, hs: list[int]) -> int:
    from poc_pharma.shared.media_shots import hamming
    return min(hamming(q, h) for h in hs) if hs else 99


def _grade(d: int) -> str:
    return "几乎一样" if d <= NEAR else ("很像" if d <= SIMILAR else "")


async def image_embed(raw: bytes) -> list[float] | None:
    """语义图像向量（识别容器 /v1/embed/image）。现在没有这个服务 → None（只做指纹）。"""
    url = (os.getenv("KB_VISION_URL") or "").rstrip("/")
    if not url or os.getenv("VISUAL_EMBED", "0") != "1":
        return None
    try:
        import base64

        import httpx
        async with httpx.AsyncClient(timeout=30.0, trust_env=False) as c:
            r = await c.post(f"{url}/v1/embed/image", json={"image_b64": base64.b64encode(raw).decode("ascii")})
        v = r.json().get("vector") if r.status_code == 200 else None
        return [float(x) for x in v] if isinstance(v, list) and v else None
    except Exception:  # noqa: BLE001
        return None


async def _media_units(user: dict[str, Any]) -> list[dict[str, Any]]:
    from poc_pharma.shared import content_store as cs
    from poc_pharma.shared import media_library as ml
    from poc_pharma.shared import media_organize as mo
    eid = int(user["enterprise_id"])
    owners = None if cs.is_manager(user) else cs.owner_keys(user)
    if owners is not None and not owners:
        return []
    drafts = await ml._backend.drafts(eid, owners, None, ml.LIBRARY_DRAFTS)
    entries = [(d, m) for d in drafts for m in d.get("media") or [] if isinstance(m, dict) and m.get("id")]
    return mo.build_units(entries, await mo.load_marks(eid))


async def _kb_images(user: dict[str, Any]) -> list[tuple[str, int]]:
    """知识库原件里的图片（只老板）→ [(资料名, 指纹)]。"""
    if str(user.get("role") or "") != "boss":
        return []
    from poc_pharma.db import db_client
    from poc_pharma.shared import unified_search
    scope = await unified_search._kb_scope(user)
    async with db_client.get_connection() as conn:
        rows = await conn.fetch("SELECT source_name, mime, bytes FROM kb_originals WHERE chat_id=$1 AND mime = ANY($2::text[]) "
                                "ORDER BY created_at DESC LIMIT $3", scope, list(_KB_IMG_MIME), MAX_KB_IMAGES)
    out: list[tuple[str, int]] = []
    for r in rows:
        h = await asyncio.to_thread(hash_of, bytes(r["bytes"]), str(r["source_name"]))
        if h is not None:
            out.append((str(r["source_name"]), h))
    return out


async def search_similar(user: dict[str, Any], raw: bytes, name: str = "q.jpg", *, limit: int = 20) -> dict[str, Any]:
    """→ {ok, items: [{where: media|kb, title, grade, distance, ref}], partial, semantic: bool}。"""
    q = await asyncio.to_thread(hash_of, raw, name)
    if q is None:
        return {"ok": False, "reason": "unreadable", "items": [], "partial": []}
    items: list[dict[str, Any]] = []
    partial: list[str] = []
    try:
        for u in await _media_units(user):
            d = _dist(q, u.get("hs") or [])
            g = _grade(d)
            if g:
                items.append({"where": "media", "title": u.get("label") or u.get("draft_title") or "", "grade": g,
                              "distance": d, "ref": {"draft_id": u.get("draft_id"), "media_id": u.get("media_id"),
                                                     "shot": u.get("shot"), "t": u.get("in")}})
    except Exception as exc:  # noqa: BLE001
        print(f"[visual] 素材库读不到(忽略): {type(exc).__name__}")
        partial.append("media")
    try:
        for nm, h in await _kb_images(user):
            d = _dist(q, [h])
            g = _grade(d)
            if g:
                items.append({"where": "kb", "title": nm, "grade": g, "distance": d, "ref": {"name": nm}})
    except Exception as exc:  # noqa: BLE001
        print(f"[visual] 知识库图片读不到(忽略): {type(exc).__name__}")
        partial.append("kb")
    items.sort(key=lambda x: x["distance"])
    return {"ok": True, "items": items[:limit], "partial": partial, "semantic": False}


# ═══════════════ 拍照认商品 ═══════════════
def _tokens(text: str) -> list[str]:
    t = _norm(text)
    return [x for x in re.split(r"[\s,，;；:：/|()（）【】\[\]]+", t) if len(x) >= 2]


def match_products(text: str, rows: list[dict[str, Any]], *, top: int = 5) -> list[dict[str, Any]]:
    """认出的字 × 产品库 → 打分排名（纯函数·绝不碰价格字段）。"""
    t = _norm(text)
    tl = t.lower()
    toks = _tokens(t)
    out: list[dict[str, Any]] = []
    for r in rows:
        score, why = 0.0, []
        for col, w in (("approval_no", 10.0), ("product_id", 8.0)):
            v = _norm(r.get(col))
            if v and len(v) >= 4 and v.lower() in tl:
                score += w
                why.append({"approval_no": "批准文号对上", "product_id": "产品编号对上"}[col])
        for col, w in (("product_name", 5.0), ("generic_name", 4.0), ("brand_name", 3.0), ("spec", 2.0),
                       ("manufacturer", 1.0)):
            v = _norm(r.get(col))
            if v and len(v) >= 2 and v.lower() in tl:
                score += w
                why.append({"product_name": "品名", "generic_name": "通用名", "brand_name": "品牌", "spec": "规格",
                            "manufacturer": "厂家"}[col] + "出现在照片里")
        if score == 0 and toks:
            nm = _norm(r.get("product_name"))
            best = max((difflib.SequenceMatcher(None, nm, tk).ratio() for tk in toks), default=0.0) if nm else 0.0
            if best >= 0.75:
                score, why = best * 3.0, ["品名和照片里的字很像"]
        if score > 0:
            out.append({"product_id": str(r.get("product_id") or ""), "product_name": _norm(r.get("product_name")),
                        "spec": _norm(r.get("spec")), "category": _norm(r.get("category")), "score": round(score, 2),
                        "why": why[:4]})
    out.sort(key=lambda x: -x["score"])
    return out[:top]


async def _product_rows(eid: int) -> list[dict[str, Any]]:
    from poc_pharma.db import db_client
    from poc_pharma.shared import tenant
    params: list[Any] = []
    flt = tenant.tenant_and(eid, params)
    async with db_client.get_connection() as conn:
        rows = await conn.fetch("SELECT product_id, product_name, generic_name, brand_name, category, spec, approval_no, "
                                "manufacturer FROM products WHERE COALESCE(status, 'on_sale') <> 'discontinued'" + flt
                                + " LIMIT 20000", *params)
    return [dict(r) for r in rows]


def _is_restricted(category: str) -> bool:
    """品类在受管制 / 敏感名单里（名单唯一来源 rx_categories·只读）。读不到名单 → 当受管制（从严）。"""
    try:
        from poc_pharma.shared import rx_categories
        return any(c and c in category for c in rx_categories.sensitive_categories())
    except Exception:  # noqa: BLE001 名单读不到：从严
        return True


MSG_NO_POINTS = "本企业积分不足，暂时没法识别，请联系管理员充值后再试。"


async def _metered_read(user: dict[str, Any], name: str, raw: bytes) -> str | None:
    """本机认字 + 图意（kb_vision.quick_read）圈在 Metered 里——服务端在我们这里的企业按「资料识别」扣积分（私有化恒 0）；积分
    不够 → None（不识别）。原来两处直接调 quick_read，托管企业拍照认商品 / 现场检查一张都不计量。"""
    from poc_pharma.shared import doc_vision as dv
    from poc_pharma.shared import kb_vision
    eid = user.get("enterprise_id")
    if not await dv.billing_ok(eid):
        return None
    async with dv.Metered(eid):
        return await kb_vision.quick_read(name, raw, describe=True)


async def recognize_product(user: dict[str, Any], raw: bytes, name: str = "photo.jpg",
                            *, ocr_text: str | None = None) -> dict[str, Any]:
    """拍照认商品 → {ok, candidates, text_seen}。结果里永远没有价格；受管制品类带结构化标记（出口过滤接管）。"""
    text = ocr_text
    if text is None:
        got = await _metered_read(user, name, raw)
        if got is None:
            return {"ok": False, "reason": "no_points", "candidates": [], "note": MSG_NO_POINTS}
        text = got
    if not (text or "").strip():
        return {"ok": False, "reason": "no_text", "candidates": [],
                "note": "照片上没认出字（或本机识别服务这会儿不在）：请拍清楚包装正面的品名 / 批准文号再试。"}
    try:
        from poc_pharma.shared import recognition_corrections as rc
        text, _ = await rc.apply(user.get("enterprise_id"), ("product", "ocr"), text)
    except Exception:  # noqa: BLE001
        pass
    cands = match_products(text, await _product_rows(int(user["enterprise_id"])))
    out: dict[str, Any] = {"ok": True, "candidates": cands, "text_seen": await _price_free(_norm(text)[:300], cands),
                           "note": "按照片上认出的字和产品库比对；最可能的排第一，请核对。价格请用查价功能查。"}
    if any(_is_restricted(c["category"]) for c in cands):
        out["is_prescription"] = True
        out["compliance_note"] = "识别到受管制 / 敏感品类：依规不提供任何价格信息。"
    return out


PRICE_HIDDEN = "【价格不显示】"


async def _price_free(text: str, cands: list[dict[str, Any]] | None = None) -> str:
    """拍照认商品的结果「永远不带价格」——照片上认出的字（价签 / 包装上印的价）先抹掉价格写法；照片或候选里出现受管制 / 敏感品
    名（宽名单 compute_guard.restricted_names·读不到 = 从严）→ 其余裸数字也抹（名字 / 规格 / 编号保留）。只调用价格红
    线的价格写法与宽名单，不改任何价格红线逻辑。"""
    if not text:
        return text
    try:
        from poc_pharma.shared import compute_guard as cg
        names = await cg.restricted_names()
        ctx = [str(c.get(k) or "") for c in (cands or []) for k in ("product_name", "category")]
        s = cg._price_pat().sub(PRICE_HIDDEN, text)
        if cg.rx_hit([s, *ctx], names):
            s = cg.mask_price(s, names, PRICE_HIDDEN)
        return s
    except Exception:  # noqa: BLE001 判不了 = 认出的字整段不回（宁可少给）
        return ""


async def _evidence_free(results: list[dict[str, Any]], text: str) -> list[dict[str, Any]]:
    """C10-2：现场检查的「依据」（认出的字 / 读数）——照片里出现受管制 / 敏感品名（读不到名单 = 从严）就把依据里的数字抹掉。"""
    try:
        from poc_pharma.shared import compute_guard as cg
        evs, hit = cg.guard_texts([str(r.get("evidence") or "") for r in results], await cg.restricted_names(),
                                  context=[text], ph=PRICE_HIDDEN)
    except Exception:  # noqa: BLE001
        return [{**r, "evidence": ""} for r in results]
    if not hit:
        return results
    return [{**r, "evidence": e} for r, e in zip(results, evs, strict=True)]


# ═══════════════ 现场照片检查（规则框架）═══════════════
RULE_KINDS = ("text_present", "text_absent", "number_range", "count_at_least")
BUILTIN_PACKS: dict[str, dict[str, Any]] = {
    "retail_display": {"name": "门店陈列", "rules": [
        {"id": "brand", "kind": "text_present", "words": ["示例品牌"], "desc": "货架上要看得到品牌标识"},
        {"id": "price_tag", "kind": "text_present", "words": ["价签", "¥", "元"], "desc": "要有价签"},
        {"id": "facings", "kind": "count_at_least", "word": "示例品牌", "n": 3, "desc": "排面至少 3 个"},
        {"id": "no_expired", "kind": "text_absent", "words": ["过期", "已过期"], "desc": "不能出现过期标识"}]},
    "construction_progress": {"name": "施工进度", "rules": [
        {"id": "board", "kind": "text_present", "words": ["工程概况", "施工公示", "项目名称"], "desc": "要拍到工程公示牌"},
        {"id": "safety", "kind": "text_present", "words": ["安全帽", "安全第一", "安全生产"], "desc": "要有安全标识"}]},
    "meter_reading": {"name": "仪表读数", "rules": [
        {"id": "reading", "kind": "number_range", "min": 0, "max": 1.6, "near": ["MPa", "压力"], "desc": "压力读数在 0–1.6 MPa"}]},
}


def check_rule(rule: dict[str, Any], text: str) -> dict[str, Any]:
    """一条规则 × 认出的字 → {id, desc, result: pass | fail | unknown, evidence}。"""
    t = _norm(text)
    kind = str(rule.get("kind") or "")
    rid, desc = str(rule.get("id") or ""), str(rule.get("desc") or "")
    res, ev = "unknown", ""
    if not t:
        return {"id": rid, "desc": desc, "result": "unknown", "evidence": "照片上没认出字"}
    if kind == "text_present":
        hit = next((w for w in rule.get("words") or [] if w and str(w) in t), "")
        res, ev = ("pass", f"认出「{hit}」") if hit else ("fail", "没认出要求的字")
    elif kind == "text_absent":
        hit = next((w for w in rule.get("words") or [] if w and str(w) in t), "")
        res, ev = ("fail", f"出现了「{hit}」") if hit else ("pass", "没出现")
    elif kind == "count_at_least":
        w, n = str(rule.get("word") or ""), int(rule.get("n") or 1)
        c = t.count(w) if w else 0
        res, ev = ("pass" if c >= n else "fail"), f"认出 {c} 处"
    elif kind == "number_range":
        nums: list[float] = []
        near = [str(x) for x in rule.get("near") or []]
        for m in re.finditer(r"-?\d+(?:\.\d+)?", t):
            ctx = t[max(0, m.start() - 12): m.end() + 12]
            if not near or any(x in ctx for x in near):
                with contextlib.suppress(ValueError):
                    nums.append(float(m.group(0)))
        if not nums:
            res, ev = "unknown", "没认出读数"
        else:
            v = nums[0]
            lo, hi = float(rule.get("min", float("-inf"))), float(rule.get("max", float("inf")))
            res, ev = ("pass" if lo <= v <= hi else "fail"), f"读数 {v:g}"
    return {"id": rid, "desc": desc, "result": res, "evidence": ev}


def validate_pack(pack: dict[str, Any]) -> dict[str, Any]:
    """企业自己存的规则包：只收认识的四种规则、字段封顶（规则是数据不是程序）。不合法抛 ValueError。"""
    if not isinstance(pack, dict) or not isinstance(pack.get("rules"), list) or not pack["rules"]:
        raise ValueError("规则包要有至少一条规则")
    rules = []
    for r in pack["rules"][:40]:
        if not isinstance(r, dict) or r.get("kind") not in RULE_KINDS:
            raise ValueError("规则只能是：要出现 / 不许出现 / 读数范围 / 至少几次")
        clean = {"id": str(r.get("id") or len(rules) + 1)[:30], "kind": r["kind"], "desc": _norm(r.get("desc"))[:80]}
        for k in ("words", "near"):
            if isinstance(r.get(k), list):
                clean[k] = [_norm(x)[:30] for x in r[k][:20] if _norm(x)]
        if "word" in r:
            clean["word"] = _norm(r["word"])[:30]
        for k in ("n", "min", "max"):
            if k in r:
                clean[k] = float(r[k]) if k != "n" else int(r[k])
        rules.append(clean)
    return {"name": _norm(pack.get("name"))[:40] or "自定义规则", "rules": rules}


async def check_photo(user: dict[str, Any], raw: bytes, pack: dict[str, Any], name: str = "site.jpg",
                      *, seen_text: str | None = None) -> dict[str, Any]:
    """一张现场照片 × 规则包 → {ok, pack, results, summary}。识别只在本机（认字 + 图意）。"""
    text = seen_text
    if text is None:
        got = await _metered_read(user, name, raw)
        if got is None:
            return {"ok": False, "reason": "no_points", "pack": pack.get("name"), "results": [],
                    "summary": {"pass": 0, "fail": 0, "unknown": 0}, "note": MSG_NO_POINTS}
        text = got
    results = await _evidence_free([check_rule(r, text or "") for r in pack.get("rules") or []], text or "")
    n = {k: sum(1 for r in results if r["result"] == k) for k in ("pass", "fail", "unknown")}
    return {"ok": True, "pack": pack.get("name"), "results": results, "summary": n,
            "note": "按照片上认出的字逐条判断；「看不出」的请人工核对。"}


async def load_pack(eid: int, key: str) -> dict[str, Any] | None:
    if key in BUILTIN_PACKS:
        return BUILTIN_PACKS[key]
    try:
        from poc_pharma.shared.webauth import _get_redis
        raw = await (await _get_redis()).hget(f"site_check:packs:{int(eid)}", key)
        return json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001
        return None


async def save_pack(eid: int, key: str, pack: dict[str, Any]) -> dict[str, Any]:
    if not re.fullmatch(r"[a-z0-9_]{2,30}", key or "") or key in BUILTIN_PACKS:
        raise ValueError("规则包名字只能用小写字母、数字、下划线，且不能和出厂示例重名")
    clean = validate_pack(pack)
    from poc_pharma.shared.webauth import _get_redis
    await (await _get_redis()).hset(f"site_check:packs:{int(eid)}", key, json.dumps(clean, ensure_ascii=False))
    return clean


__all__ = ["BUILTIN_PACKS", "FLAG", "RULE_KINDS", "check_photo", "check_rule", "hash_of", "image_embed", "load_pack",
           "match_products", "recognize_product", "save_pack", "search_similar", "validate_pack"]
