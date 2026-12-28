"""知识库音视频的时间索引：长视频按段找内容+ 画面文字按时间搜。

知识库原来把音视频整段转写成一大段文字入库——搜得到，但不知道在第几分钟。这里在入库那一趟（暂存文件还在的时候）顺手给它补一份
**时间索引**，全程本机算（资料不出这台机器·不扣积分·机密资料照样只在本机）：
- **讲话**：复用素材库同一套分段转写（`media_understand.speech`·约 15 秒一段 {s, e, t}·每段已过注入中和与价格清洗）；
- **画面文字**（只视频）：每隔 KB_MEDIA_OCR_EVERY_S 秒（默认 10·最多 KB_MEDIA_OCR_MAX 帧·默认 180）取一帧本机认字，连续几帧
  文字基本一样的合并成一段（PPT 录屏一页停几分钟只记一段）→ {s, e, t}，同样过注入中和与价格清洗（`rx_scrub`·价格红线文本侧出口）。
存表 `kb_media_index`（知识库 scope + 资料名为键·资料删除时连带删）。**检索**：问一句 → 命中段 [{资料, 讲话 / 画面, 起止秒, 原文片段}]，
界面点一下从那一秒开始。机密资料的索引只有能看机密资料的人（老板）检索得到——与知识库页同口径。

开关：企业功能开关 `FF_KB_MEDIA_INDEX`（出厂开·关了 = 入库时不建索引·已有的照样能搜）；讲话那一份要再转写一遍（本机 CPU），
`KB_MEDIA_INDEX_SPEECH=0` 可只建画面文字索引。三保险：本模块 `_DDL` / 迁移 0044 / schema.sql 同一份。

建索引**不在知识库转写的串行队列里做**了——原来逐段重转写 + 最多 180 帧认字 + 最长 3600 秒都压在`kb_media._sem()` 里、
还排在落库回执之前：资料要多等一倍才查得到，后面排队的也跟着拖。现在入库落表、回执写完之后，`spawn_later` 起一个**单独
的低优先级任务**（自己一条队列 `KB_MEDIA_INDEX_CONCURRENCY` 默认 1·知识库转写在忙就先让路最多 `KB_MEDIA_INDEX_YIELD_S`
秒），暂存文件由它用完再删。资料在索引建好之前已被删掉 → 不落表。价格红线：每段原来各自 rx_scrub——品名在上一段、价格在
这一段时抹不到。现在所有段 + 资料名**整体**用宽名单（compute_guard.restricted_names·读不到当命中）判一次，命中 → 每一
段的价格写法与数字一律抹（品名里自带的数字不动）。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

FLAG = "FF_KB_MEDIA_INDEX"
_DDL = (
    "CREATE TABLE IF NOT EXISTS kb_media_index ("
    " scope TEXT NOT NULL,"
    " source_name TEXT NOT NULL,"
    " kind TEXT NOT NULL DEFAULT '',"
    " duration_s REAL NOT NULL DEFAULT 0,"
    " speech JSONB NOT NULL DEFAULT '[]'::jsonb,"
    " screen JSONB NOT NULL DEFAULT '[]'::jsonb,"
    " body TEXT NOT NULL DEFAULT '',"
    " updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " PRIMARY KEY (scope, source_name))",
    "CREATE INDEX IF NOT EXISTS idx_kb_media_index_scope ON kb_media_index (scope)",
)
_READY: dict[str, bool] = {}
_VIDEO_EXT = (".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".flv", ".wmv", ".3gp", ".mts", ".m2ts", ".ts", ".mpg",
              ".mpeg")
_AUDIO_EXT = (".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".opus", ".amr", ".wma", ".silk", ".aiff", ".aif")
SNIPPET = 80
MAX_SEGS = 2000


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(os.getenv(name) or default)))
    except ValueError:
        return default


def ocr_every_s() -> int:
    return _int_env("KB_MEDIA_OCR_EVERY_S", 10, 2, 600)


def ocr_max_frames() -> int:
    return _int_env("KB_MEDIA_OCR_MAX", 180, 1, 2000)


def kind_of(name: str) -> str:
    n = (name or "").lower()
    if n.endswith(_VIDEO_EXT):
        return "video"
    if n.endswith(_AUDIO_EXT):
        return "audio"
    return ""


def flag_on(eid: Any = None) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        if eid:
            return bool(runtime_flags.is_on_for(int(eid), FLAG, default=True))
        return bool(runtime_flags.is_on(FLAG, default=True))
    except Exception:  # noqa: BLE001
        return True


def _norm(s: Any) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(s or ""))).strip()


def _key(s: str) -> str:
    return re.sub(r"[\s\W_]+", "", _norm(s).lower())


def merge_screen(samples: list[tuple[float, str]], every: float, *, same: float = 0.85) -> list[dict[str, Any]]:
    """(时刻, 认出的文字) 按时间排好 → 合并连续相同（相似度 ≥ same）的画面文字段 [{s, e, t}]。空文字的帧断开一段。"""
    out: list[dict[str, Any]] = []
    for t, txt in sorted(samples, key=lambda x: x[0]):
        k = _key(txt)
        if not k:
            continue
        if out and out[-1]["_k"] and out[-1]["e"] >= t - every - 0.01 and \
                SequenceMatcher(None, out[-1]["_k"], k).ratio() >= same:
            out[-1]["e"] = round(t + every, 2)
            if len(_norm(txt)) > len(out[-1]["t"]):
                out[-1]["t"], out[-1]["_k"] = _norm(txt)[:600], k
            continue
        out.append({"s": round(t, 2), "e": round(t + every, 2), "t": _norm(txt)[:600], "_k": k})
    for seg in out:
        seg.pop("_k", None)
    return out[:MAX_SEGS]


async def _clean(txt: str, eid: Any = None, kind: str = "screen") -> str:
    """外来文字（转写 / 认字）当数据：先按这家企业以前的纠正改对→ 注入中和 → 受管制品名与价格同现抹价（价格红线文本侧·最后做）。"""
    from poc_pharma.shared import media_understand as mu
    t = _norm(txt)[:600]
    try:
        from poc_pharma.shared import recognition_corrections as rc
        t, _applied = await rc.apply(eid, (kind, "ocr") if kind == "screen" else (kind,), t)
    except Exception:  # noqa: BLE001 纠正读不到：原样
        pass
    t, _hit = mu.guard_text(t)
    return await mu.scrub_price(t)


async def _screen(path: str, dur: float, eid: Any = None) -> list[dict[str, Any]]:
    from poc_pharma.shared import media_understand as mu
    from poc_pharma.shared.ocr import ocr_image_bytes
    every = float(ocr_every_s())
    n = int(min(ocr_max_frames(), max(1, int(dur // every) + 1)))
    if dur > 0 and n < int(dur // every) + 1:
        every = max(every, dur / n)       # 太长的视频：拉大间隔、帧数封顶
    samples: list[tuple[float, str]] = []
    for i in range(n):
        t = round(i * every, 2)
        if dur > 0 and t > dur:
            break
        jpg = await mu.grab_frame(Path(path), t, {})
        if not jpg:
            continue
        txt = (await asyncio.to_thread(ocr_image_bytes, jpg) or "").strip()
        if txt:
            samples.append((t, txt))
    segs = merge_screen(samples, every)
    for s in segs:
        s["t"] = await _clean(s["t"], eid, "screen")
    return segs


_PH = "【依规不显示】"
_NUM = re.compile(r"(?<![A-Za-z_])\d[\d,]*(?:\.\d+)?")


async def _restricted_names() -> set[str] | None:
    try:
        from poc_pharma.shared import compute_guard
        return await compute_guard.restricted_names()
    except Exception:  # noqa: BLE001 读不到 → 从严
        return None


async def guard_segments(segs: list[dict[str, Any]], name: str = "") -> int:
    """所有段（讲话 + 画面）+ 资料名整体判一次受管制（宽名单·读不到当命中）；命中 → 每段的价格写法与数字一律抹成占位（受管制
    品名里自带的编号不动）。原地改，返回改了几段。没命中 = 原样（与原来逐字节一样）。"""
    names = await _restricted_names()
    texts = [str(s.get("t") or "") for s in segs if isinstance(s, dict)]
    if names is not None:
        from poc_pharma.shared import compute_guard
        if not compute_guard.any_rx([*texts, str(name or "")], names):
            return 0
    from poc_pharma.shared.rx_scrub import _PRICE_PAT  # 价格写法唯一来源（只读用·不改）
    keep = sorted((n for n in (names or ()) if n), key=len, reverse=True)
    split_re = re.compile("(" + "|".join(re.escape(n) for n in keep) + ")") if keep else None
    changed = 0
    for seg in segs:
        if not isinstance(seg, dict):
            continue
        t0 = str(seg.get("t") or "")
        t = _PRICE_PAT.sub(_PH, t0)
        if split_re is None:
            t = _NUM.sub(_PH, t)
        else:
            t = "".join(p if i % 2 else _NUM.sub(_PH, p) for i, p in enumerate(split_re.split(t)))
        if t != t0:
            seg["t"] = t
            changed += 1
    return changed


def wants(name: str, eid: Any = None) -> bool:
    """这份资料要不要建时间索引：音视频 + 企业开关开 + 不在我方托管（托管上要再转写一遍 = 吃我们的算力：出厂不建·
    KB_MEDIA_INDEX_HOSTED=1 才建·计费口径待定）。"""
    if not kind_of(name) or not flag_on(eid):
        return False
    try:
        from poc_pharma.shared import hosting
        if hosting.is_hosted() and os.getenv("KB_MEDIA_INDEX_HOSTED", "0").strip() != "1":
            return False
    except Exception:  # noqa: BLE001
        return False
    return True


async def capture(name: str, path: str, *, eid: Any = None, timeout_s: float | None = None) -> dict[str, Any] | None:
    """给一份音视频建索引（暂存文件还在）。不是音视频 / 开关关 / 失败 / 超时 → None（绝不影响入库本身）。"""
    kind = kind_of(name)
    if not kind or not path or not os.path.exists(path) or not wants(name, eid):
        return None

    async def _run() -> dict[str, Any]:
        from poc_pharma.shared import media_understand as mu
        from poc_pharma.shared import video_ingest
        dur = float(await asyncio.to_thread(video_ingest._probe_duration, path) or 0.0)
        speech: list[dict[str, Any]] = []
        if os.getenv("KB_MEDIA_INDEX_SPEECH", "1").strip() != "0":
            try:
                _r, segs = await mu.speech(Path(path), purpose="background")
                speech = [{"s": float(x.get("s") or 0), "e": float(x.get("e") or 0), "t": str(x.get("t") or "")}
                          for x in segs if isinstance(x, dict) and str(x.get("t") or "").strip()][:MAX_SEGS]
                if eid:      # 按这家企业以前纠正过的转写错字改对（分段转写本身已过注入中和与抹价·改完再抹一遍）
                    for x in speech:
                        x["t"] = await _clean(x["t"], eid, "asr")
            except Exception as exc:  # noqa: BLE001
                print(f"[kb-index] 分段转写失败(忽略): {type(exc).__name__}")
        screen: list[dict[str, Any]] = []
        if kind == "video":
            try:
                screen = await _screen(path, dur, eid)
            except Exception as exc:  # noqa: BLE001
                print(f"[kb-index] 画面认字失败(忽略): {type(exc).__name__}")
        await guard_segments(speech + screen, name)   # 价格红线：整体判定后再逐段抹
        return {"kind": kind, "duration_s": round(dur, 2), "speech": speech, "screen": screen}

    try:
        res = await asyncio.wait_for(_run(), timeout=timeout_s or float(_int_env("KB_MEDIA_INDEX_TIMEOUT_S", 3600, 60, 6 * 3600)))
    except Exception as exc:  # noqa: BLE001 超时 / 任何失败：不建索引
        print(f"[kb-index] 建索引没成功(忽略): {type(exc).__name__}")
        return None
    return res if (res.get("speech") or res.get("screen")) else None


# ── 入库之后单独补建（低优先级·不占知识库转写队列）──────────────────────────────
_ISEM: asyncio.Semaphore | None = None
_LATER: set[asyncio.Task[Any]] = set()


def _isem() -> asyncio.Semaphore:
    global _ISEM
    if _ISEM is None:
        _ISEM = asyncio.Semaphore(_int_env("KB_MEDIA_INDEX_CONCURRENCY", 1, 1, 4))
    return _ISEM


def _protect(path: str, on: bool) -> None:
    """暂存文件在建索引期间别被暂存目录清扫删掉：进程内保护名单（与知识库转写队列同一张）+ 摸一下修改时间
    （清扫按修改时间算回收线 ≥ 24 小时·不依赖保护名单的先后顺序）。"""
    if on:
        try:
            os.utime(path)
        except OSError:
            pass
    try:
        from poc_pharma.shared import kb_media
        rp = os.path.realpath(path)
        (kb_media._INFLIGHT.add if on else kb_media._INFLIGHT.discard)(rp)
    except Exception:  # noqa: BLE001
        pass


def _rm(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


async def _yield_to_ingest() -> None:
    """低优先级：知识库转写队列正忙就先让路（每 5 秒看一次·最多等 KB_MEDIA_INDEX_YIELD_S 秒·默认 30 分钟）。"""
    try:
        from poc_pharma.shared import kb_media
        sem = kb_media._sem()
    except Exception:  # noqa: BLE001
        return
    waited, cap = 0.0, float(_int_env("KB_MEDIA_INDEX_YIELD_S", 1800, 0, 24 * 3600))
    while sem.locked() and waited < cap:
        await asyncio.sleep(5)
        waited += 5


async def source_exists(scope: str, name: str) -> bool:
    """资料还在不在（含超长自动分卷「原名(第i部分/共N)」）。读不到 → False（不落表·宁可少一份索引）。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            v = await conn.fetchval(
                "SELECT 1 FROM kb_sources WHERE chat_id=$1 AND (source_name=$2 OR "
                "left(source_name, length($2) + 2) = $2 || '(第') LIMIT 1", scope, name)
        return v is not None
    except Exception:  # noqa: BLE001
        return False


async def _later(scope: str, name: str, path: str, eid: Any) -> None:
    try:
        await _yield_to_ingest()
        _protect(path, True)
        async with _isem():
            idx = await capture(name, path, eid=eid)
        if idx and await source_exists(scope, name):
            await store(scope, name, idx)
    except Exception as exc:  # noqa: BLE001 补建失败只记日志（绝不影响已入库的资料）
        print(f"[kb-index] 补建索引没成功(忽略): {type(exc).__name__}")
    finally:
        _protect(path, False)
        _rm(path)


def spawn_later(scope: str, name: str, path: str, *, eid: Any = None) -> bool:
    """知识库转写入库成功之后调：把暂存文件交给一个单独的低优先级任务建时间索引，**文件由它用完再删**。
    返回 True = 已接手（调用方别删文件）；False = 没接手（调用方照常删）。"""
    if not path or not os.path.exists(path) or not wants(name, eid):
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    _protect(path, True)
    t = loop.create_task(_later(scope, name, path, eid))
    _LATER.add(t)
    t.add_done_callback(_LATER.discard)
    return True


async def _ensure(conn: Any) -> None:
    if _READY.get("ok"):
        return
    from poc_pharma.shared import ddl_guard
    await ddl_guard.run(conn, _DDL, label="资料时间索引")
    _READY["ok"] = True


async def store(scope: str, name: str, idx: dict[str, Any] | None) -> None:
    """入库成功之后落表（同名覆盖）。失败只记日志。"""
    if not idx or not scope or not name:
        return
    speech, screen = list(idx.get("speech") or []), list(idx.get("screen") or [])
    body = "\n".join(str(s.get("t") or "") for s in speech + screen)
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await _ensure(conn)
            await conn.execute(
                "INSERT INTO kb_media_index(scope, source_name, kind, duration_s, speech, screen, body) "
                "VALUES($1, $2, $3, $4, $5::jsonb, $6::jsonb, $7) ON CONFLICT (scope, source_name) DO UPDATE SET "
                "kind=EXCLUDED.kind, duration_s=EXCLUDED.duration_s, speech=EXCLUDED.speech, screen=EXCLUDED.screen, "
                "body=EXCLUDED.body, updated_at=now()",
                scope, name[:300], str(idx.get("kind") or ""), float(idx.get("duration_s") or 0),
                json.dumps(speech, ensure_ascii=False), json.dumps(screen, ensure_ascii=False), body)
    except Exception as exc:  # noqa: BLE001
        print(f"[kb-index] 落表失败(忽略): {type(exc).__name__}")


async def forget(scope: str, name: str = "") -> None:
    """资料删了 / 整个库清了 → 连带删时间索引。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await _ensure(conn)
            if name:
                await conn.execute("DELETE FROM kb_media_index WHERE scope=$1 AND source_name=$2", scope, name)
            else:
                await conn.execute("DELETE FROM kb_media_index WHERE scope=$1", scope)
    except Exception:  # noqa: BLE001
        pass


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def seg_hits(segs: list[dict[str, Any]], q: str, kind: str, limit: int = 3) -> list[dict[str, Any]]:
    """段里出现查询的全部词（空格分开·不分大小写·全角半角一样）→ [{kind, s, e, text}]。"""
    qq = _norm(q).lower()
    toks = [t for t in re.split(r"\s+", qq) if t] or [qq]
    out: list[dict[str, Any]] = []
    for s in segs:
        if not isinstance(s, dict):
            continue
        txt = str(s.get("t") or "")
        low = _norm(txt).lower()
        if toks and all(t in low for t in toks):
            i = max(0, low.find(toks[0]) - 18)
            out.append({"kind": kind, "s": float(s.get("s") or 0), "e": float(s.get("e") or 0),
                        "text": _norm(txt)[i:i + SNIPPET]})
            if len(out) >= limit:
                break
    return out


# （交回的发现·价格红线 / 隐私）：时间索引按**原资料名**存，而超长音视频入库会自动分卷（`原名(第i部分/共N)`·就地再拆的
# `原名(第i-j部分)`）——原来按原名精确 LEFT JOIN kb_sources，分卷资料一卷都对不上→ 密级回落「内部」→ **分卷的机密音视频，
# 其时间命中段非老板也能在全局搜索里搜到**。现在查密级同时认同名原篇与它的各卷（`knowledge_base.series_base` 同口径·任
# 一卷机密即机密）；密级为空 / 不认识 → 当机密；一卷都对不上（资料已删 / 查不到密级）→ 不给任何人（索引是由资料派生的，
# 资料不在了就不该再被搜到）。
_SQL_HITS = ("SELECT i.source_name, i.kind, i.speech, i.screen FROM kb_media_index i "
             "WHERE i.scope = $1 AND i.body ILIKE $2 ESCAPE '\\' ORDER BY i.updated_at DESC LIMIT $3")
_SQL_SENS = ("SELECT n.base, s.source_name, s.sensitivity FROM unnest($2::text[]) AS n(base) "
             "JOIN kb_sources s ON s.chat_id = $1 AND (s.source_name = n.base "
             "OR left(s.source_name, length(n.base) + 2) = n.base || '(第')")
_OPEN_SENS = ("public", "internal")
MISSING = "missing"


def series_sens(base: str, members: list[tuple[str, Any]]) -> str:
    """一份音视频（原资料名）的实际密级：只认同名原篇与它的分卷（别的资料名恰好以「原名(第」开头的不算）。
    一卷都没对上 → MISSING（不给任何人）；任一卷机密 / 密级为空或不认识 → confidential；都公开 → public；其余 internal。"""
    from poc_pharma.shared import knowledge_base as kb
    vals = [str(sens or "") for nm, sens in members if nm == base or kb.series_base(str(nm or "")) == base]
    if not vals:
        return MISSING
    if any(v not in _OPEN_SENS for v in vals):
        return "confidential"
    return "public" if all(v == "public" for v in vals) else "internal"


async def _sens_of(conn: Any, scope: str, names: list[str]) -> dict[str, str]:
    """[原资料名] → {原资料名: 实际密级}（一次查询·各卷一起取回再按 series_sens 判）。"""
    uniq = list(dict.fromkeys(n for n in names if n))
    if not uniq:
        return {}
    rows = await conn.fetch(_SQL_SENS, scope, uniq)
    got: dict[str, list[tuple[str, Any]]] = {}
    for r in rows or []:
        got.setdefault(str(r["base"] or ""), []).append((str(r["source_name"] or ""), r["sensitivity"]))
    return {n: series_sens(n, got.get(n, [])) for n in uniq}


async def search(scope: str, q: str, *, include_confidential: bool = False, limit: int = 20) -> list[dict[str, Any]]:
    """这个知识库里音视频的时间命中：[{source, media_kind, hits:[{kind: speech|screen, s, e, text}]}]。
    机密资料（kb_sources.sensitivity = confidential·分卷的任一卷机密即机密·密级查不到也算）只在 include_confidential 时给；
    资料已不在知识库里的索引谁都不给。"""
    q = _norm(q)[:80]
    if not q or not scope:
        return []
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        rows = await conn.fetch(_SQL_HITS, scope, _like(q.split(" ")[0] if " " in q else q),
                                max(1, min(100, int(limit)) * 3))
        sens_of = await _sens_of(conn, scope, [str(r["source_name"] or "") for r in rows or []])
    out: list[dict[str, Any]] = []
    for r in rows or []:
        sens = sens_of.get(str(r["source_name"] or ""), MISSING)
        if sens == MISSING or (sens == "confidential" and not include_confidential):
            continue

        def _j(v: Any) -> list[dict[str, Any]]:
            if isinstance(v, str):
                try:
                    v = json.loads(v)
                except ValueError:
                    return []
            return [x for x in v or [] if isinstance(x, dict)]
        hits = seg_hits(_j(r["speech"]), q, "speech") + seg_hits(_j(r["screen"]), q, "screen")
        if hits:
            out.append({"source": str(r["source_name"]), "media_kind": str(r["kind"] or ""),
                        "confidential": sens == "confidential", "hits": hits})
        if len(out) >= limit:
            break
    return out


__all__ = ["FLAG", "capture", "flag_on", "forget", "guard_segments", "kind_of", "merge_screen", "search", "seg_hits",
           "series_sens", "spawn_later", "store", "wants"]
