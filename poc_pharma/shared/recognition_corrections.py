"""改过就越用越准：按企业记住人纠正过的识别结果，下次自动用上。

认字（扫描件 / 照片 / 画面文字）、转写（录音 / 视频讲话）、素材画面标签、拍照认商品这几类识别，总有几个词老认错（产品型号、人名、
方言词、行业术语）。人改过一次，系统记下「原来认成什么 → 正确是什么」，以后同一家企业再认出同样的错字就直接改对，并把改对的词
作为「热词」交给识别（能接热词的识别引擎据此更准）。

规矩：
- **按企业隔离**（enterprise_id·中央多租户各家互不影响）；只存本系统里，不上云。
- **谁改的算数**：老板 / 经理改一次就生效；其他人改的先当「候选」，**两个不同的人**都这样改过才生效（防一个人改坏全公司的识别）。
  老板 / 经理随时可删。
- 改的内容当数据不当指令：过注入防护（命中就不收）、长度封顶；涉价的不收（「改」成一个价格数字 = 不是识别纠错，价格红线正交）。
- 应用时只做**整词替换**：原文里出现「认错的写法」才换成「正确写法」；同一段最多换 50 处。返回改了哪几处（界面可标「已
按以前的纠正改过」）。接口（「认不准的标出来」那一批接在这后面）：人在界面里改了一个标出来的识别结果 → 调 `remember()`；
识别流程出结果后调`apply()`；要热词调 `hot_terms()`。开关 `FF_RECOG_LEARN`（企业级·出厂开）。三保险：`_DDL` / 迁移
0045 / schema.sql 同一份。
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Any

FLAG = "FF_RECOG_LEARN"
KINDS = ("ocr", "asr", "tag", "product", "cad", "screen")
MAX_TEXT = 120
MAX_REPLACE = 50
_DDL = (
    "CREATE TABLE IF NOT EXISTS recognition_corrections ("
    " enterprise_id INTEGER NOT NULL,"
    " kind TEXT NOT NULL,"
    " key_hash TEXT NOT NULL,"
    " original TEXT NOT NULL,"
    " corrected TEXT NOT NULL,"
    " confirmers JSONB NOT NULL DEFAULT '[]'::jsonb,"
    " by_manager BOOLEAN NOT NULL DEFAULT FALSE,"
    " hits INTEGER NOT NULL DEFAULT 0,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " PRIMARY KEY (enterprise_id, kind, key_hash))",
    "CREATE INDEX IF NOT EXISTS idx_recog_corr_ent ON recognition_corrections (enterprise_id, kind)",
)
_READY: dict[str, bool] = {}
_PRICEISH = re.compile(r"[¥￥$€]|\d+(?:\.\d+)?\s*(?:元|块|美元|RM|USD)", re.I)


class CorrectionError(ValueError):
    """不收的纠正（给人看的人话）。"""


def norm(s: Any) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(s or ""))).strip()


def key_of(kind: str, original: str) -> str:
    return hashlib.sha256(f"{kind}\0{norm(original).lower()}".encode()).hexdigest()[:40]


def flag_on(eid: Any) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags.is_on_for(int(eid), FLAG, default=True))
    except Exception:  # noqa: BLE001
        return True


def is_manager(role: str) -> bool:
    return role in ("boss", "manager")


def check(kind: str, original: str, corrected: str) -> tuple[str, str]:
    """校验一条纠正 → (原文, 改正)。不收的抛 CorrectionError。"""
    if kind not in KINDS:
        raise CorrectionError("不认识的识别类别")
    o, c = norm(original), norm(corrected)
    if not o or not c:
        raise CorrectionError("原来的和改正后的都要写")
    if o == c:
        raise CorrectionError("改正后的和原来一样")
    if len(o) > MAX_TEXT or len(c) > MAX_TEXT:
        raise CorrectionError(f"一条纠正最多 {MAX_TEXT} 个字（只记容易认错的词或短语）")
    if _PRICEISH.search(c) and not _PRICEISH.search(o):
        raise CorrectionError("改成价格数字不算识别纠错，不记")
    from poc_pharma.shared import injection_guard as ig
    if ig.scan(c).risk != "none" or ig.scan(o).risk != "none":
        raise CorrectionError("这条内容像指令，不记")
    return o, c


async def _ensure(conn: Any) -> None:
    if _READY.get("ok"):
        return
    from poc_pharma.shared import ddl_guard
    await ddl_guard.run(conn, _DDL, label="识别纠正")
    _READY["ok"] = True


def _confirmers(v: Any) -> list[int]:
    if isinstance(v, str):
        import json
        try:
            v = json.loads(v)
        except ValueError:
            return []
    return [int(x) for x in v or [] if str(x).isdigit()]


async def remember(eid: int, kind: str, original: str, corrected: str, *, by_uid: int, role: str) -> dict[str, Any]:
    """记一条纠正 → {state: active | candidate, confirmers: n}。同一个「认错的写法」改成不同的正确写法 → 以最新的为准、确认人重算。"""
    import json
    o, c = check(kind, original, corrected)
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        k = key_of(kind, o)
        row = await conn.fetchrow("SELECT corrected, confirmers, by_manager FROM recognition_corrections "
                                  "WHERE enterprise_id=$1 AND kind=$2 AND key_hash=$3", int(eid), kind, k)
        mgr = is_manager(role)
        if row and norm(row["corrected"]) == c:
            conf = sorted(set(_confirmers(row["confirmers"])) | {int(by_uid)})
            bm = bool(row["by_manager"]) or mgr
        else:
            conf, bm = [int(by_uid)], mgr
        await conn.execute(
            "INSERT INTO recognition_corrections(enterprise_id, kind, key_hash, original, corrected, confirmers, by_manager) "
            "VALUES($1, $2, $3, $4, $5, $6::jsonb, $7) ON CONFLICT (enterprise_id, kind, key_hash) DO UPDATE SET "
            "original=EXCLUDED.original, corrected=EXCLUDED.corrected, confirmers=EXCLUDED.confirmers, "
            "by_manager=EXCLUDED.by_manager, updated_at=now()",
            int(eid), kind, k, o, c, json.dumps(conf), bm)
    _CACHE.pop(int(eid), None)
    active = bm or len(conf) >= 2
    return {"state": "active" if active else "candidate", "confirmers": len(conf)}


_CACHE: dict[int, tuple[float, list[dict[str, Any]]]] = {}
_CACHE_TTL = 60.0


async def active_rules(eid: int) -> list[dict[str, Any]]:
    """这家企业生效的纠正（老板 / 经理改过的，或两个不同的人都改过的）。60 秒进程缓存；读不到 → []。"""
    import time
    hit = _CACHE.get(int(eid))
    if hit and time.monotonic() - hit[0] < _CACHE_TTL:
        return hit[1]
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await _ensure(conn)
            rows = await conn.fetch("SELECT kind, original, corrected, confirmers, by_manager FROM recognition_corrections "
                                    "WHERE enterprise_id=$1 ORDER BY length(original) DESC LIMIT 2000", int(eid))
    except Exception:  # noqa: BLE001
        return []
    out = [{"kind": r["kind"], "original": r["original"], "corrected": r["corrected"]} for r in rows
           if bool(r["by_manager"]) or len(_confirmers(r["confirmers"])) >= 2]
    if len(_CACHE) > 500:
        _CACHE.clear()
    _CACHE[int(eid)] = (time.monotonic(), out)
    return out


def apply_rules(text: str, rules: list[dict[str, Any]], kinds: tuple[str, ...]) -> tuple[str, list[dict[str, str]]]:
    """纯函数：按规则（长的先换）把认错的写法换成正确写法；同一段最多换 MAX_REPLACE 处。→ (新文字, 改了哪几条)。"""
    out, applied, n = str(text or ""), [], 0
    for r in rules:
        if r.get("kind") not in kinds:
            continue
        o, c = str(r.get("original") or ""), str(r.get("corrected") or "")
        if not o or o not in out or n >= MAX_REPLACE:
            continue
        cnt = min(out.count(o), MAX_REPLACE - n)
        out = out.replace(o, c, cnt)
        n += cnt
        applied.append({"from": o, "to": c})
    return out, applied


async def apply(eid: Any, kind: str | tuple[str, ...], text: str) -> tuple[str, list[dict[str, str]]]:
    """识别流程出结果后调：按这家企业生效的纠正改一遍。开关关 / 没有企业号 / 读不到 → 原样。"""
    if not eid or not text or not flag_on(eid):
        return text, []
    kinds = (kind,) if isinstance(kind, str) else tuple(kind)
    return apply_rules(text, await active_rules(int(eid)), kinds)


async def hot_terms(eid: Any, kind: str = "asr", limit: int = 100) -> list[str]:
    """给能接热词的识别引擎：这家企业纠正过的「正确写法」（去重·短的优先）。"""
    if not eid or not flag_on(eid):
        return []
    terms = [r["corrected"] for r in await active_rules(int(eid)) if r["kind"] == kind]
    return sorted(dict.fromkeys(terms), key=len)[:limit]


async def list_for(eid: int, limit: int = 200) -> list[dict[str, Any]]:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        rows = await conn.fetch("SELECT kind, key_hash, original, corrected, confirmers, by_manager, hits, updated_at "
                                "FROM recognition_corrections WHERE enterprise_id=$1 ORDER BY updated_at DESC LIMIT $2",
                                int(eid), int(limit))
    return [{"kind": r["kind"], "id": r["key_hash"], "original": r["original"], "corrected": r["corrected"],
             "confirmers": len(_confirmers(r["confirmers"])), "state": "active" if (r["by_manager"] or
             len(_confirmers(r["confirmers"])) >= 2) else "candidate",
             "updated_at": r["updated_at"].isoformat() if r["updated_at"] else None} for r in rows]


async def forget(eid: int, kind: str, key_hash: str) -> bool:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        res = await conn.execute("DELETE FROM recognition_corrections WHERE enterprise_id=$1 AND kind=$2 AND key_hash=$3",
                                 int(eid), kind, key_hash)
    _CACHE.pop(int(eid), None)
    return not str(res).endswith(" 0")


__all__ = ["FLAG", "KINDS", "CorrectionError", "active_rules", "apply", "apply_rules", "check", "forget", "hot_terms",
           "list_for", "remember"]
