"""素材整理 P1 + P2 的后台循环、存储与素材库查询（专业视频·「第二阶段、第三阶段」）。

后台循环（main lifespan 里挂·在 G2 识别循环之后）：扫已经识别过（probe.ok）的素材，按阶段一个一个做，每做完一个阶段就
**带条件写回**这个素材条目的 `sift`（与 G2 写 probe 同一套：只改「同 id + 同文件指纹 + sift 仍是读到时那一版」的那一项·
**不动 updated_at / 状态 / 内容指纹**——内容指纹只看素材的 sha256，sift 不进指纹，审批不会失效）：
  p1  镜头切分 + 废片 + 指纹（shared.media_shots·纯 CPU·视频 / 照片）
  vis 画面标签 + 一句描述（shared.media_understand.visual·本机识别容器·视频 / 照片）
  asr 讲话转写（shared.media_understand.speech·本机识别容器·有音轨的视频 / 音频·全文另存 media_transcripts 表）
让路：成片 / 对话剪辑出预览 / 打工程包时不开新活、做到一半的视频分析当场停（下一轮重来·不算失败）；kbvision 有别人排队
（知识库精读 / 聊天语音）时 P2 这一轮不做；P2 按 media_understand.plan 的档位走（内存不够降档或只做 P1）。
失败：文件问题按 10 分钟起翻倍退避、最多 3 次；识别服务不在不算次数（10 分钟后再看）。

sift 结构（v=1·字段只增不改名）：
  {"v": 1, "at": 最近一次写回时间, "done": 各阶段都到终点（成功或失败到上限）,
   "p1": media_shots 的结论（视频：shots[{n, in, out, exact, rep, cut, h[指纹], flags[废片结论], q, thumb}] + waste[整个素材的废片结论]；
         照片：h + waste；音频：{"ok": true, "skip": "no_picture"}）,
   "vis": media_understand.visual 的结论（tags[{value=标签键, conf, rule, evidence, shots}] / desc / desc_en / shots[{n, tags, desc}]）,
   "asr": media_understand.speech 的结论（state=done|silent|none / lang / segs / chars / engines / purpose）}
人说了算的部分（「不是废片」「保留这个」「不是重复」）存在 media_sift_marks 表（按文件指纹生效·文件换了自动失效）——
不写进素材条目（重新分析不会把人的判断冲掉）。
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import secrets
import time
import unicodedata
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from poc_pharma.shared import compute_billing
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import media_shots as ms
from poc_pharma.shared import media_tags as mt
from poc_pharma.shared import media_understand as mu

SIFT_VERSION = 1
STAGE_VERSION: dict[str, int] = {"p1": ms.P1_VERSION, "vis": mu.VIS_VERSION, "asr": mu.ASR_VERSION}
START_DELAY_S = float(os.getenv("MEDIA_SIFT_START_DELAY_S", "75"))
IDLE_S = float(os.getenv("MEDIA_SIFT_IDLE_S", "30"))
PAUSE_S = 0.5
LIMIT = 60
BATCH_P1 = 4
BATCH_P2 = 3
MAX_TRIES = 3
RETRY_BASE_S = 600
SERVICE_RETRY_S = 600
SWEEP_EVERY_S = 6 * 3600
ORPHAN_AGE_S = 3600
_SHOT_THUMB = re.compile(r"^shot_([0-9a-f]{16})_(\d{2})\.jpg$")
# 去重阈值（64 位 pHash·随机两张期望汉明距离 32）
DUP_IMG = 10
DUP_SHOT = 10
DUP_PREFILTER = 20
DUP_DUR_RATIO = 0.5
DUP_MAX_UNITS = 4000
DUP_RULES: dict[str, str] = {"D1": "同一个文件（内容指纹相同）", "D2": "照片画面几乎一样（感知指纹相近）",
                             "D3": "镜头画面几乎一样（三张代表帧的感知指纹相近）"}
LAST_PLAN: dict[str, Any] = {"tier": "", "reason": "", "at": 0.0}


def enabled() -> bool:
    return (os.getenv("MEDIA_SIFT") or "1").strip() not in ("0", "false", "off")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _j(v: Any) -> Any:
    if isinstance(v, (str, bytes)):
        try:
            return json.loads(v)
        except ValueError:
            return None
    return v


# ── 建表（迁移 0020 + schema.sql + 这里·三保险同一份 DDL）────────────────────
_DDL = """
CREATE TABLE IF NOT EXISTS media_transcripts (
    eid             INTEGER NOT NULL,
    draft_id        BIGINT NOT NULL,
    media_id        TEXT NOT NULL,
    sha256          TEXT NOT NULL,
    lang            TEXT NOT NULL DEFAULT '',
    segs            JSONB NOT NULL DEFAULT '[]'::jsonb,
    body            TEXT NOT NULL DEFAULT '',
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (eid, draft_id, media_id)
);
CREATE TABLE IF NOT EXISTS media_sift_marks (
    eid             INTEGER NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('waste', 'dup')),
    key             TEXT NOT NULL,
    sha256          TEXT NOT NULL DEFAULT '',
    value           TEXT NOT NULL DEFAULT '',
    set_by          TEXT NOT NULL DEFAULT '',
    set_by_name     TEXT NOT NULL DEFAULT '',
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (eid, kind, key)
);
"""
_DDL_DONE = False


async def ensure_table(conn: Any) -> None:
    global _DDL_DONE
    if _DDL_DONE:
        return
    await conn.execute(_DDL)
    _DDL_DONE = True


# 还没整理完：已识别（probe.ok）的视频 / 照片 / 音频，sift 没有 / 版本落后 / 还没到终点（Python 里再按阶段与退避筛）。
# 先排「一个阶段都没做」的（P1 便宜·先让新素材有镜头和废片），再按草稿最近更新。
_PENDING_SQL = """
SELECT d.id AS draft_id, d.eid AS eid, m.value AS media
FROM content_drafts d CROSS JOIN LATERAL jsonb_array_elements(
    CASE WHEN jsonb_typeof(d.media) = 'array' THEN d.media ELSE '[]'::jsonb END) AS m(value)
WHERE jsonb_typeof(m.value) = 'object' AND COALESCE(m.value->>'sha256', '') <> ''
  AND COALESCE(m.value->>'kind', '') IN ('image', 'video', 'audio')
  AND m.value->'probe'->>'ok' = 'true'
  AND (m.value->'sift' IS NULL OR jsonb_typeof(m.value->'sift') <> 'object'
       OR COALESCE(NULLIF(regexp_replace(COALESCE(m.value->'sift'->>'v', ''), '[^0-9]', '', 'g'), ''), '0')::int < $1
       OR COALESCE(m.value->'sift'->>'done', 'false') <> 'true')
ORDER BY (m.value->'sift'->'p1' IS NULL) DESC, d.updated_at DESC
LIMIT $2
"""
# 带条件写回一个素材条目的 sift（同 G2 的 probe 写回：只改匹配的那一项、数组顺序与别的素材原样；
# 不碰 updated_at / status / content_hash；sift.at 对不上 = 期间被别人写过 / 素材被换 / 被删 → 什么都不写）
_WRITE_SQL = """
UPDATE content_drafts AS d SET media = (
    SELECT COALESCE(jsonb_agg(CASE WHEN e.value->>'id' = $3 AND e.value->>'sha256' = $4
                                   THEN e.value || jsonb_build_object('sift', $6::jsonb) ELSE e.value END
                              ORDER BY e.ord), '[]'::jsonb)
    FROM jsonb_array_elements(d.media) WITH ORDINALITY AS e(value, ord))
WHERE d.id = $1 AND d.eid = $2 AND jsonb_typeof(d.media) = 'array'
  AND EXISTS (SELECT 1 FROM jsonb_array_elements(d.media) AS x(value)
              WHERE x.value->>'id' = $3 AND x.value->>'sha256' = $4
                AND COALESCE(x.value->'sift'->>'at', '') = $5)
RETURNING d.id
"""
_SWEEP_TRANSCRIPTS_SQL = """
DELETE FROM media_transcripts t WHERE t.updated_at < now() - interval '1 hour' AND NOT EXISTS (
    SELECT 1 FROM content_drafts d CROSS JOIN LATERAL jsonb_array_elements(
        CASE WHEN jsonb_typeof(d.media) = 'array' THEN d.media ELSE '[]'::jsonb END) AS m(value)
    WHERE d.id = t.draft_id AND d.eid = t.eid AND m.value->>'id' = t.media_id AND m.value->>'sha256' = t.sha256)
"""
# 人工判断（key=「草稿号:素材号[#段]」）对应的草稿 / 素材已不在 → 清（1 小时宽限·与转写同款 NOT EXISTS）。删素材 / 删草
# 稿时已连带删（forget）；这里是兜底（删的那一刻库没连上 / 老数据）。
_SWEEP_MARKS_SQL = """
DELETE FROM media_sift_marks k WHERE k.updated_at < now() - interval '1 hour' AND NOT EXISTS (
    SELECT 1 FROM content_drafts d CROSS JOIN LATERAL jsonb_array_elements(
        CASE WHEN jsonb_typeof(d.media) = 'array' THEN d.media ELSE '[]'::jsonb END) AS m(value)
    WHERE d.eid = k.eid AND d.id::text = split_part(k.key, ':', 1)
      AND left(m.value->>'id', 40) = split_part(split_part(k.key, ':', 2), '#', 1))
"""


def _like(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class _PgBackend:
    def _conn(self) -> Any:
        from poc_pharma.db.db_client import get_connection
        return get_connection()

    async def pending(self, version: int, limit: int) -> list[dict[str, Any]]:
        async with self._conn() as conn:
            await cs.ensure_table(conn)
            rows = await conn.fetch(_PENDING_SQL, int(version), int(limit))
        return [{"draft_id": int(r["draft_id"]), "eid": int(r["eid"]), "media": _j(r["media"]) or {}} for r in rows]

    async def write_sift(self, eid: int, draft_id: int, media_id: str, sha256: str, expect_at: str,
                         sift: dict[str, Any]) -> bool:
        async with self._conn() as conn:
            await cs.ensure_table(conn)
            v = await conn.fetchval(_WRITE_SQL, int(draft_id), int(eid), str(media_id), str(sha256), str(expect_at),
                                    json.dumps(sift, ensure_ascii=False, default=str))
        return v is not None

    async def marks(self, eid: int) -> list[dict[str, Any]]:
        async with self._conn() as conn:
            await ensure_table(conn)
            rows = await conn.fetch("SELECT kind, key, sha256, value, set_by_name, updated_at FROM media_sift_marks "
                                    "WHERE eid=$1 ORDER BY updated_at LIMIT 20000", int(eid))
        return [dict(r) for r in rows]

    async def set_mark(self, eid: int, kind: str, key: str, sha256: str, value: str, by: str, by_name: str) -> None:
        async with self._conn() as conn:
            await ensure_table(conn)
            await conn.execute(
                "INSERT INTO media_sift_marks(eid, kind, key, sha256, value, set_by, set_by_name) "
                "VALUES($1, $2, $3, $4, $5, $6, $7) ON CONFLICT (eid, kind, key) DO UPDATE SET sha256=EXCLUDED.sha256, "
                "value=EXCLUDED.value, set_by=EXCLUDED.set_by, set_by_name=EXCLUDED.set_by_name, updated_at=now()",
                int(eid), kind, key[:120], sha256[:64], value[:20], by[:120], by_name[:80])

    async def del_mark(self, eid: int, kind: str, key: str) -> bool:
        async with self._conn() as conn:
            await ensure_table(conn)
            v = await conn.fetchval("DELETE FROM media_sift_marks WHERE eid=$1 AND kind=$2 AND key=$3 RETURNING key",
                                    int(eid), kind, key)
        return v is not None

    async def del_marks_for(self, eid: int, draft_id: int, media_id: str | None = None) -> int:
        """删掉一条草稿（media_id=None）或其中一个素材的全部人工判断（含分段 key「…#段」）。返回条数。"""
        async with self._conn() as conn:
            await ensure_table(conn)
            if media_id is None:
                res = await conn.execute("DELETE FROM media_sift_marks WHERE eid=$1 AND key LIKE $2 ESCAPE '\\'",
                                         int(eid), f"{int(draft_id)}:%")
            else:
                k = unit_key(int(draft_id), media_id)
                res = await conn.execute("DELETE FROM media_sift_marks WHERE eid=$1 AND (key = $2 OR key LIKE $3 ESCAPE '\\')",
                                         int(eid), k, _esc_like(k) + "#%")
        return _affected(res)

    async def sweep_marks(self) -> int:
        async with self._conn() as conn:
            await ensure_table(conn)
            await cs.ensure_table(conn)
            res = await conn.execute(_SWEEP_MARKS_SQL)
        return _affected(res)

    async def put_transcript(self, eid: int, draft_id: int, media_id: str, sha256: str, lang: str,
                             segs: list[dict[str, Any]]) -> None:
        body = "\n".join(str(s.get("t") or "") for s in segs)
        async with self._conn() as conn:
            await ensure_table(conn)
            if not segs:
                await conn.execute("DELETE FROM media_transcripts WHERE eid=$1 AND draft_id=$2 AND media_id=$3",
                                   int(eid), int(draft_id), str(media_id))
                return
            await conn.execute(
                "INSERT INTO media_transcripts(eid, draft_id, media_id, sha256, lang, segs, body) "
                "VALUES($1, $2, $3, $4, $5, $6::jsonb, $7) ON CONFLICT (eid, draft_id, media_id) DO UPDATE SET "
                "sha256=EXCLUDED.sha256, lang=EXCLUDED.lang, segs=EXCLUDED.segs, body=EXCLUDED.body, updated_at=now()",
                int(eid), int(draft_id), str(media_id), str(sha256), lang[:20], json.dumps(segs, ensure_ascii=False), body)

    async def get_transcript(self, eid: int, draft_id: int, media_id: str) -> dict[str, Any] | None:
        async with self._conn() as conn:
            await ensure_table(conn)
            r = await conn.fetchrow("SELECT sha256, lang, segs FROM media_transcripts WHERE eid=$1 AND draft_id=$2 "
                                    "AND media_id=$3", int(eid), int(draft_id), str(media_id))
        return None if r is None else {"sha256": r["sha256"], "lang": r["lang"], "segs": _j(r["segs"]) or []}

    async def search_transcripts(self, eid: int, draft_ids: list[int], q: str, limit: int) -> list[dict[str, Any]]:
        if not draft_ids:
            return []
        async with self._conn() as conn:
            await ensure_table(conn)
            rows = await conn.fetch(
                "SELECT draft_id, media_id, sha256, segs FROM media_transcripts WHERE eid=$1 AND draft_id = ANY($2::bigint[]) "
                "AND body ILIKE $3 ESCAPE '\\' LIMIT $4", int(eid), [int(x) for x in draft_ids], _like(q), int(limit))
        return [{"draft_id": int(r["draft_id"]), "media_id": str(r["media_id"]), "sha256": str(r["sha256"]),
                 "segs": _j(r["segs"]) or []} for r in rows]

    async def sweep_transcripts(self) -> int:
        async with self._conn() as conn:
            await ensure_table(conn)
            await cs.ensure_table(conn)
            res = await conn.execute(_SWEEP_TRANSCRIPTS_SQL)
        try:
            return int(str(res).rsplit(" ", 1)[-1])
        except ValueError:
            return 0


_backend: Any = _PgBackend()


# ── 阶段状态 ────────────────────────────────────────────────────────────
def stages_for(m: dict[str, Any]) -> list[str]:
    kind = str(m.get("kind") or "")
    out: list[str] = []
    if kind in ("video", "image"):
        out += ["p1", "vis"]
    if kind == "audio":
        out.append("p1")
    if kind == "audio" or (kind == "video" and mu.has_audio(m)):
        out.append("asr")
    return out


def _sift(m: dict[str, Any]) -> dict[str, Any]:
    s = m.get("sift")
    if not isinstance(s, dict) or int(s.get("v") or 0) != SIFT_VERSION:
        return {}
    return s


def stage_state(sift: dict[str, Any], stage: str, now: datetime | None = None) -> str:
    """todo（没做 / 版本落后）| done（成功或失败到上限）| retry（失败·到时间了）| wait（失败·退避中）。"""
    st = sift.get(stage)
    if not isinstance(st, dict) or int(st.get("v") or 0) < STAGE_VERSION.get(stage, 1):
        return "todo"
    if st.get("ok"):
        return "done"
    if int(st.get("tries") or 0) >= MAX_TRIES:
        return "done"
    try:
        due = datetime.fromisoformat(str(st.get("retry_at") or ""))
    except ValueError:
        return "retry"
    if due.tzinfo is None:
        due = due.replace(tzinfo=UTC)
    return "retry" if (now or datetime.now(UTC)) >= due else "wait"


def all_done(m: dict[str, Any], sift: dict[str, Any]) -> bool:
    return all(stage_state(sift, s) == "done" for s in stages_for(m))


def due_stages(m: dict[str, Any], sift: dict[str, Any]) -> list[str]:
    """现在能做的阶段（p1 没到终点之前不做 vis：要用 p1 挑代表帧）。"""
    out: list[str] = []
    for s in stages_for(m):
        stt = stage_state(sift, s)
        if s == "vis" and stage_state(sift, "p1") != "done":
            continue
        if stt in ("todo", "retry"):
            out.append(s)
    return out


def _failed(res: dict[str, Any], prev: Any, *, service: bool) -> dict[str, Any]:
    """失败结论：文件问题按次数退避（10 分钟 × 2^(次数-1)·最多 3 次）；识别服务不在不算次数（10 分钟后再看）。"""
    tries = int((prev or {}).get("tries") or 0) if isinstance(prev, dict) and not prev.get("ok") else 0
    if service:
        wait = SERVICE_RETRY_S
    else:
        tries += 1
        wait = RETRY_BASE_S * (2 ** max(0, tries - 1))
    return {**res, "ok": False, "tries": tries, "retry_at": (datetime.now(UTC) + timedelta(seconds=wait)).isoformat(
        timespec="seconds")}


# ── 让路 ────────────────────────────────────────────────────────────────
def busy() -> bool:
    """成片 / 对话剪辑出预览 / 打剪辑工程包在跑 → 让路（同机一次只做一件重活）。"""
    try:
        from poc_pharma.shared import content_jobs as cj
        from poc_pharma.shared import media_library as ml
        return ml._render_busy() or bool(cj._PKG_LOCK.locked())
    except Exception:  # noqa: BLE001
        return False


# ── 文件 ────────────────────────────────────────────────────────────────
def shot_thumb_name(sha256: str, n: int) -> str:
    return f"shot_{str(sha256)[:16]}_{int(n):02d}.jpg"


def _write_thumbs(eid: int, draft_id: int, sha: str, res: dict[str, Any], thumbs: Sequence[bytes | None]) -> list[str]:
    """每段代表帧落盘（与素材同目录）→ 写进 res.shots[i].thumb。返回写了哪些文件（写回失败时删）。"""
    try:
        d = cs.media_dir(eid, draft_id)
    except cs.ContentError:
        return []
    out: list[str] = []
    for s, jpg in zip(res.get("shots") or [], thumbs):
        if not jpg:
            continue
        name = shot_thumb_name(sha, int(s.get("n") or 0))
        tmp = d / f".shot_{secrets.token_hex(4)}.jpg"
        try:
            tmp.write_bytes(jpg)
            os.replace(tmp, d / name)
        except OSError:
            tmp.unlink(missing_ok=True)
            continue
        s["thumb"] = name
        out.append(name)
    return out


async def _drop_files(eid: int, draft_id: int, names: list[str]) -> None:
    """没写进去：这些代表帧现在没被任何素材引用就删掉（草稿没了连目录一起删）。"""
    with contextlib.suppress(Exception):
        d = await cs._backend.get(eid, draft_id)
        if d is None:
            cs.remove_media_dir(eid, draft_id)
            return
        keep = referenced_thumbs(d)
        base = cs.media_dir(eid, draft_id, create=False)
        for n in names:
            if n not in keep:
                (base / n).unlink(missing_ok=True)


def referenced_thumbs(d: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    for m in d.get("media") or []:
        if not isinstance(m, dict):
            continue
        p1 = _sift(m).get("p1")
        for s in (p1 or {}).get("shots") or [] if isinstance(p1, dict) else []:
            if isinstance(s, dict) and s.get("thumb"):
                out.add(str(s["thumb"]))
    return out


# ── 做一个阶段 ──────────────────────────────────────────────────────────
async def run_stage(eid: int, draft_id: int, m: dict[str, Any], stage: str, plan: dict[str, Any]) -> bool:
    """做这个素材的一个阶段并带条件写回。返回是否写进去了。让路（YieldedError）向上抛。"""
    from poc_pharma.shared import media_library as ml
    mid, sha = str(m.get("id") or ""), str(m.get("sha256") or "")
    if not mid or not sha:
        return False
    sift = _sift(m)                               # 版本对不上 = 从头整理（旧结论不沿用）
    raw = m.get("sift")
    expect = str(raw.get("at") or "") if isinstance(raw, dict) else ""   # 条件写回认的是库里现在那一份
    kind = str(m.get("kind") or "")
    path = ml.media_path(eid, draft_id, m)
    if path is None and isinstance(m.get("local"), dict):
        # 素材本地优先：原片在员工电脑上——整理与 AI 识别读应用端传上来的代理；代理还没到 = 不做也不记失败
        from poc_pharma.shared import local_media
        path = local_media.analysis_path(eid, draft_id, m)
        if path is None:
            return False
    prev = sift.get(stage)
    files: list[str] = []
    res: dict[str, Any]
    # 服务端在我们这里（hosted）按看了几张 / 转写了几分钟扣积分；私有化不收、不碰库。扣分挪到**条件写回成功之后**——写回没落
    # 地（期间素材被换 / 别人先写）这一阶段下一轮会重做，原来先扣后写 = 白做一次还扣两次；现在写进去了才扣（客户拿到结果才
    # 付）。
    bill: dict[str, Any] | None = None
    if path is None:
        res = _failed({"v": STAGE_VERSION[stage], "error": "file_missing", "at": _now()}, prev, service=False)
    elif stage == "p1":
        if kind == "audio":
            res = {"v": ms.P1_VERSION, "ok": True, "error": "", "at": _now(), "kind": "audio", "skip": "no_picture"}
        elif kind == "image":
            res = await ms.analyze_image(path, str(m.get("label") or ""))
        else:
            probe = m.get("probe") if isinstance(m.get("probe"), dict) else {}
            res, thumbs = await ms.analyze_video(path, probe or {}, should_stop=busy)
            if res.get("ok"):
                files = await asyncio.to_thread(_write_thumbs, eid, draft_id, sha, res, thumbs)
        if not res.get("ok"):
            res = _failed(res, prev, service=False)
    elif stage == "vis":
        r = await mu.visual(path, m, sift.get("p1") if isinstance(sift.get("p1"), dict) else None,
                            frames=int(plan.get("frames") or 1), should_stop=busy)
        res = {**r, "at": _now()} if r.get("ok") else _failed({**r, "at": _now()}, prev, service=r.get("error") == "service")
        if r.get("ok"):
            bill = {"images": max(1, int(r.get("frames") or 1))}
    else:  # asr
        if not mu.has_audio(m):
            res = {"v": mu.ASR_VERSION, "ok": True, "error": "", "state": "none", "at": _now()}
        else:
            r, segs = await mu.speech(path, purpose=str(plan.get("speech") or "chat"), should_stop=busy)
            if r.get("ok"):
                # 转写先入库可以（按 sha 对得上才用·不会脏）；扣分仍等写回
                await _backend.put_transcript(eid, draft_id, mid, sha, str(r.get("lang") or ""), segs)
                res = {**r, "at": _now()}
                bill = {"audio_minutes": float(r.get("dur") or 0) / 60.0}   # 静音段也算·识别服务真跑了
            else:
                res = _failed({**r, "at": _now()}, prev, service=r.get("error") == "service")
    new = {**sift, "v": SIFT_VERSION, "at": _now(), stage: res}
    if new["at"] == expect:                       # 同一秒里两次写：换个时间戳（条件写回靠它分辨版本）
        new["at"] = datetime.now(UTC).isoformat(timespec="microseconds")
    new["done"] = all_done(m, new)
    ok = await _backend.write_sift(eid, draft_id, mid, sha, expect, new)
    if not ok and files:
        await _drop_files(eid, draft_id, files)
    if ok and bill:
        await compute_billing.charge_media_ai(eid, **bill)
    return bool(ok)


async def _mark_stage_failed(eid: int, draft_id: int, m: dict[str, Any], stage: str, error: str) -> bool:
    """这个阶段做的过程本身抛出来了：按「文件问题」记一次失败（次数 +1·退避·到上限成终态），带条件写回。本身绝不抛。"""
    try:
        mid, sha = str(m.get("id") or ""), str(m.get("sha256") or "")
        if not mid or not sha:
            return False
        sift = _sift(m)
        raw = m.get("sift")
        expect = str(raw.get("at") or "") if isinstance(raw, dict) else ""
        res = _failed({"v": STAGE_VERSION.get(stage, 1), "error": error, "at": _now()}, sift.get(stage), service=False)
        new = {**sift, "v": SIFT_VERSION, "at": _now(), stage: res}
        if new["at"] == expect:
            new["at"] = datetime.now(UTC).isoformat(timespec="microseconds")
        new["done"] = all_done(m, new)
        return bool(await _backend.write_sift(eid, draft_id, mid, sha, expect, new))
    except Exception as exc:  # noqa: BLE001
        print(f"[media_organize] 记失败结论也没写进去(忽略): {type(exc).__name__}")
        return False


# ── 一轮 / 循环 ────────────────────────────────────────────────────────
async def current_plan(force: bool = False) -> dict[str, Any]:
    """这一刻 P2 的档位（60 秒缓存·素材库也读它给界面显示）。"""
    now = time.monotonic()
    if not force and LAST_PLAN.get("tier") and now - float(LAST_PLAN.get("at") or 0) < 60:
        return dict(LAST_PLAN)
    st = await mu.kb_status()
    p = mu.plan(st, mu.host_mem())
    p["queue"] = int((st or {}).get("queue") or 0)
    p["loaded"] = str((st or {}).get("loaded") or "")
    LAST_PLAN.clear()
    LAST_PLAN.update({**p, "at": now})
    return p


def _local_ok(eid: int) -> bool:
    try:
        from poc_pharma.shared import kb_vision
        return kb_vision.local_configured(eid)
    except Exception:  # noqa: BLE001
        return False


async def run_once() -> int:
    """一轮：先做 P1（便宜·新素材先有镜头和废片），再按档位做 P2（同一类活攒在一起·少换模型）。返回做了几个阶段。"""
    rows = await _backend.pending(SIFT_VERSION, LIMIT)
    if not rows:
        return 0
    n = 0
    p1_rows, vis_rows, asr_rows = [], [], []
    for r in rows:
        m = r.get("media") or {}
        if isinstance(m.get("local"), dict) and not m.get("name"):
            # 本地优先：代理还没传上来的不占这一轮的名额
            from poc_pharma.shared import local_media
            if local_media.waiting_proxy(int(r["eid"]), int(r["draft_id"]), m):
                continue
        due = due_stages(m, _sift(m))
        if "p1" in due:
            p1_rows.append(r)
        if "vis" in due:
            vis_rows.append(r)
        if "asr" in due:
            asr_rows.append(r)
    for r in p1_rows[:BATCH_P1]:
        if busy():
            return n
        try:
            await run_stage(int(r["eid"]), int(r["draft_id"]), r["media"], "p1", {})
        except ms.YieldedError:
            return n
        except Exception as exc:  # noqa: BLE001
            # 一个素材抛出来原来整轮中断、下一轮它仍排前面再抛 → 全企业整理停摆。改为这条记一次「internal」失败（退避 / 到上限成终
            # 态），日志一条，接着做下一条。
            _log_stage_error(exc, r, "p1")
            await _mark_stage_failed(int(r["eid"]), int(r["draft_id"]), r["media"], "p1", "internal")
        n += 1
        await asyncio.sleep(PAUSE_S)
    if not (vis_rows or asr_rows) or busy():
        return n
    plan = await current_plan(force=True)
    if not (plan.get("visual") or plan.get("speech")) or int(plan.get("queue") or 0) > 0:
        return n
    groups = [("vis", vis_rows if plan.get("visual") else []), ("asr", asr_rows if plan.get("speech") else [])]
    if plan.get("loaded") == "asr":                 # 识别服务现在装着语音模型 → 先把讲话做完再换看图模型
        groups.reverse()
    flags: dict[int, bool] = {}
    for stage, rs in groups:
        done_here = 0
        for r in rs:
            if done_here >= BATCH_P2:
                break
            eid = int(r["eid"])
            if eid not in flags:
                # hosted 上积分用完（与网关 402 / 透支封顶同一判定）→ 这家的画面 / 讲话识别先停，充值后自动接着做；私有化 allowed 恒为
                # 真、不碰库
                flags[eid] = _local_ok(eid) and await compute_billing.allowed(eid)
            if not flags[eid]:
                continue
            if busy():
                return n
            st = await mu.kb_status()
            if st is None or int(st.get("queue") or 0) > 0:
                return n
            # 刷新一下这条素材（上一个阶段可能刚写过 sift·用新的 at 做条件）
            fresh = await _reload(eid, int(r["draft_id"]), str((r.get("media") or {}).get("id") or ""))
            if fresh is None or stage not in due_stages(fresh, _sift(fresh)):
                continue
            try:
                await run_stage(eid, int(r["draft_id"]), fresh, stage, plan)
            except ms.YieldedError:
                return n
            except Exception as exc:  # noqa: BLE001 同 P1：一条出错不拖垮整轮（见上）
                _log_stage_error(exc, r, stage)
                await _mark_stage_failed(eid, int(r["draft_id"]), fresh, stage, "internal")
            n += 1
            done_here += 1
            await asyncio.sleep(PAUSE_S)
    return n


def _log_stage_error(exc: BaseException, r: dict[str, Any], stage: str) -> None:
    raw = r.get("media")
    m: dict[str, Any] = raw if isinstance(raw, dict) else {}
    print(f"[media_organize] 整理一个素材的 {stage} 阶段出错(已记失败·继续下一条): {type(exc).__name__} "
          f"eid={r.get('eid')} draft={r.get('draft_id')} media={m.get('id')}")


async def _reload(eid: int, draft_id: int, media_id: str) -> dict[str, Any] | None:
    d = await cs._backend.get(eid, draft_id)
    if not d:
        return None
    return next((x for x in d.get("media") or [] if isinstance(x, dict) and str(x.get("id")) == media_id), None)


async def sweep(now: float | None = None) -> int:
    """清孤儿：草稿目录里不再被引用的镜头代表帧 / 写到一半的临时文件（>1 小时）；没有对应素材的转写。"""
    t = time.time() if now is None else float(now)
    n = 0
    try:
        root = cs.content_root()
    except cs.ContentError:
        return 0
    for edir in [p for p in root.iterdir() if p.name.isdigit() and p.is_dir() and not p.is_symlink()]:
        for ddir in [p for p in edir.iterdir() if p.name.isdigit() and p.is_dir() and not p.is_symlink()]:
            olds = [f for f in ddir.iterdir() if (_SHOT_THUMB.match(f.name) or f.name.startswith(".shot_"))
                    and f.is_file() and not f.is_symlink() and t - f.stat().st_mtime > ORPHAN_AGE_S]
            if not olds:
                continue
            try:
                d = await cs._backend.get(int(edir.name), int(ddir.name))
            except Exception:  # noqa: BLE001
                continue
            if d is None:
                continue
            keep = referenced_thumbs(d)
            for f in olds:
                if f.name not in keep:
                    f.unlink(missing_ok=True)
                    n += 1
    with contextlib.suppress(Exception):
        n += await _backend.sweep_transcripts()
    with contextlib.suppress(Exception):     # 没对应素材的人工判断 / 人工点选
        n += await _backend.sweep_marks()
    with contextlib.suppress(Exception):
        from poc_pharma.shared import media_library as ml
        n += await ml._backend.sweep_file_choices()
    return n


def _esc_like(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _affected(res: Any) -> int:
    try:
        return int(str(res).rsplit(" ", 1)[-1])
    except ValueError:
        return 0


async def forget(eid: int, draft_id: int, media_id: str | None = None) -> None:
    """删素材 / 删草稿时连带删人工判断。失败不抛（表读不到 / 库不通）——6 小时一轮的 sweep 兜底。"""
    with contextlib.suppress(Exception):
        await _backend.del_marks_for(int(eid), int(draft_id), media_id)


async def loop(interval_s: float | None = None) -> None:
    """main 里的素材整理循环：开机先等一会儿（在 G2 识别循环之后）；有活一个接一个、没活每 30 秒看一眼；出错 15 秒起
    翻倍退避（最多 10 分钟）；每 6 小时清一次孤儿。MEDIA_SIFT=0 关掉（MEDIA_AI=off 只关 P2）。"""
    if not enabled():
        return
    idle = IDLE_S if interval_s is None else float(interval_s)
    await asyncio.sleep(START_DELAY_S)
    backoff = 0.0
    next_sweep = time.monotonic() + 900
    while True:
        n = 0
        try:
            n = await run_once()
            backoff = 0.0
        except Exception:  # noqa: BLE001 库连不上等：退避后再试，绝不拖垮 main
            backoff = min(600.0, max(15.0, backoff * 2))
        if time.monotonic() >= next_sweep:
            next_sweep = time.monotonic() + SWEEP_EVERY_S
            with contextlib.suppress(Exception):
                await sweep()
        await asyncio.sleep(backoff or (2.0 if n else idle))


# ── 人的判断（不是废片 / 保留这个 / 不是重复）──────────────────────────────
def unit_key(draft_id: int, media_id: str, shot: int | None = None) -> str:
    k = f"{int(draft_id)}:{str(media_id)[:40]}"
    return f"{k}#{int(shot)}" if shot else k


class Marks:
    def __init__(self, rows: Sequence[dict[str, Any]]) -> None:
        self.rows: dict[tuple[str, str], dict[str, Any]] = {}
        for r in rows:
            self.rows[(str(r.get("kind")), str(r.get("key")))] = dict(r)

    def get(self, kind: str, key: str, sha: str) -> dict[str, Any] | None:
        r = self.rows.get((kind, key))
        return r if r is not None and str(r.get("sha256") or "") == str(sha or "") else None

    def value(self, kind: str, key: str, sha: str) -> str:
        r = self.get(kind, key, sha)
        return str(r.get("value") or "") if r else ""


async def load_marks(eid: int) -> Marks:
    try:
        return Marks(await _backend.marks(int(eid)))
    except Exception:  # noqa: BLE001 表读不到：按自动结论显示
        return Marks([])


MARK_VALUES: dict[str, tuple[str, ...]] = {"waste": ("not_waste",), "dup": ("keep", "not_dup")}


# ── 素材库：每个素材的整理摘要 ─────────────────────────────────────────────
def _ok_stage(sift: dict[str, Any], stage: str) -> dict[str, Any] | None:
    st = sift.get(stage)
    return st if isinstance(st, dict) and st.get("ok") and int(st.get("v") or 0) >= STAGE_VERSION.get(stage, 1) else None


def shots_view(draft_id: int, m: dict[str, Any], marks: Marks) -> list[dict[str, Any]]:
    """镜头分段（界面 / Aria 用）：每段入出点、代表帧地址、废片结论（扣掉人说「不是废片」的）、画面描述。"""
    sift = _sift(m)
    p1 = _ok_stage(sift, "p1")
    vis = _ok_stage(sift, "vis") or {}
    vshots = {int(s.get("n") or 0): s for s in vis.get("shots") or [] if isinstance(s, dict)}
    mid, sha = str(m.get("id") or ""), str(m.get("sha256") or "")
    raw = [s for s in (p1 or {}).get("shots") or [] if isinstance(s, dict)]
    # 只有一段的视频：这一段就是整个素材——人在哪一级说「不是废片」都算
    whole = len(raw) == 1 and marks.value("waste", unit_key(draft_id, mid), sha) == "not_waste"
    out: list[dict[str, Any]] = []
    for s in raw:
        n = int(s.get("n") or 0)
        flags = [f for f in s.get("flags") or [] if isinstance(f, dict)]
        cleared = whole or marks.value("waste", unit_key(draft_id, mid, n), sha) == "not_waste"
        vs = vshots.get(n) or {}
        out.append({"n": n, "in": s.get("in"), "out": s.get("out"), "exact": bool(s.get("exact")),
                    "conf": str(s.get("conf") or ("high" if s.get("exact") else "medium")),
                    "cut": str(s.get("cut") or ""), "rep": s.get("rep"),
                    "thumb_url": shot_thumb_url(draft_id, mid, n) if s.get("thumb") else None,
                    "flags": [] if cleared else flags, "auto_flags": flags, "cleared": cleared,
                    "tags": list(vs.get("tags") or []), "desc": str(vs.get("desc") or "")})
    return out


def shot_thumb_url(draft_id: int, media_id: str, n: int) -> str:
    return f"/api/content/drafts/{int(draft_id)}/media/{media_id}/shots/{int(n)}/thumb"


def effective_waste(draft_id: int, m: dict[str, Any], marks: Marks) -> tuple[list[dict[str, Any]], bool]:
    """整个素材的废片结论（人说「不是废片」→ 空）→ (结论, 是否被人改回)。"""
    p1 = _ok_stage(_sift(m), "p1")
    raw = [w for w in (p1 or {}).get("waste") or [] if isinstance(w, dict)]
    mid, sha = str(m.get("id") or ""), str(m.get("sha256") or "")
    single = len([s for s in (p1 or {}).get("shots") or [] if isinstance(s, dict)]) == 1
    if raw and (marks.value("waste", unit_key(draft_id, mid), sha) == "not_waste"
                or (single and marks.value("waste", unit_key(draft_id, mid, 1), sha) == "not_waste")):
        return [], True
    return raw, False


def summary(draft_id: int, m: dict[str, Any], marks: Marks) -> dict[str, Any]:
    """素材库格子要的整理摘要（不含转写全文）。state：pending 还在整理 / ok / partial（有阶段失败到上限）。"""
    sift = _sift(m)
    stages = stages_for(m)
    states = {s: stage_state(sift, s) for s in stages}
    done = [s for s in stages if states[s] == "done"]
    failed = [s for s in done if not _ok_stage(sift, s)]
    st = "pending" if len(done) < len(stages) else ("partial" if failed else "ok")
    waste, cleared = effective_waste(draft_id, m, marks)
    shots = shots_view(draft_id, m, marks) if m.get("kind") == "video" else []
    vis = _ok_stage(sift, "vis") or {}
    asr = _ok_stage(sift, "asr") or {}
    return {"state": st, "stages": states, "failed": failed,
            "waste": waste, "waste_cleared": cleared, "shots": len(shots),
            "bad_shots": sum(1 for s in shots if s["flags"]),
            "tags": [str(t.get("value")) for t in vis.get("tags") or [] if isinstance(t, dict)],
            "desc": str(vis.get("desc") or ""), "desc_en": str(vis.get("desc_en") or ""),
            "speech": asr.get("state") == "done", "lang": str(asr.get("lang") or ""),
            "tainted": bool(vis.get("tainted") or asr.get("tainted"))}


# ── 检索 ────────────────────────────────────────────────────────────────
def _norm(s: Any) -> str:
    return unicodedata.normalize("NFKC", str(s or "")).lower().strip()


def query_tags(q: str) -> list[str]:
    """查询里提到的标签（中 / 英 / 马同义词·「门店里的人」→ store + person）。"""
    qq = _norm(q)
    if not qq:
        return []
    out: list[str] = []
    for k, zh, _hint, syn in mt.TAGS:
        words = [_norm(w) for w in (zh, *syn) if w]
        cjk = bool(re.search(r"[\u3400-\u9fff]", qq))
        rev = len(qq) >= (2 if cjk else 4)           # 查询是同义词的一部分（「产」不算·「prod」算）
        if any(w and (w in qq or (rev and qq in w)) for w in words):
            out.append(k)
    return out


def visual_hits(m: dict[str, Any], q: str) -> list[dict[str, Any]]:
    """画面检索命中：标签（多语种同义词）或描述（中 / 英）里出现查询词。"""
    sift = _sift(m)
    vis = _ok_stage(sift, "vis")
    if not vis:
        return []
    qq = _norm(q)
    toks = [t for t in re.split(r"\s+", qq) if t] or [qq]
    want = set(query_tags(q))
    have = [t for t in vis.get("tags") or [] if isinstance(t, dict)]
    hits: list[dict[str, Any]] = []
    for t in have:
        if t.get("value") in want:
            sh = [int(x) for x in t.get("shots") or [] if x]
            hits.append({"type": "tag", "tag": t.get("value"), "conf": t.get("conf"), "shot": sh[0] if sh else None})
    texts: list[tuple[int | None, str]] = [(None, str(vis.get("desc") or "")), (None, str(vis.get("desc_en") or ""))]
    texts += [(int(s.get("n") or 0) or None, str(s.get("desc") or "")) for s in vis.get("shots") or [] if isinstance(s, dict)]
    for n, txt in texts:
        low = _norm(txt)
        if txt and all(t in low for t in toks):
            hits.append({"type": "desc", "shot": n, "text": txt[:80]})
            break
    return hits


def speech_hits(segs: list[dict[str, Any]], q: str, limit: int = 3) -> list[dict[str, Any]]:
    qq = _norm(q)
    toks = [t for t in re.split(r"\s+", qq) if t] or [qq]
    out: list[dict[str, Any]] = []
    for s in segs:
        low = _norm(s.get("t"))
        if all(t in low for t in toks):
            txt = str(s.get("t") or "")
            i = max(0, low.find(toks[0]) - 18)
            out.append({"type": "speech", "t": s.get("s"), "e": s.get("e"), "text": txt[i:i + 80]})
            if len(out) >= limit:
                break
    return out


# ── 去重分组 ────────────────────────────────────────────────────────────
def _h(v: Any) -> int | None:
    try:
        return int(str(v), 16)
    except (TypeError, ValueError):
        return None


def build_units(entries: Sequence[tuple[dict[str, Any], dict[str, Any]]], marks: Marks) -> list[dict[str, Any]]:
    """参加去重的单元：照片一张 = 一个；视频每段 = 一个（只有一段的视频就是整段）。没有可用指纹的（黑 / 白 / 没细节）不参加；
    人说「不是重复」的不参加。entries = [(草稿, 素材条目)]。"""
    out: list[dict[str, Any]] = []
    for d, m in entries:
        did, mid, sha = int(d["id"]), str(m.get("id") or ""), str(m.get("sha256") or "")
        p1 = _ok_stage(_sift(m), "p1")
        if not p1 or m.get("kind") not in ("image", "video"):
            continue
        base = {"draft_id": did, "media_id": mid, "sha": sha, "label": cs.safe_label(m.get("label")),
                "draft_title": str(d.get("title") or ""), "size": m.get("size"), "w": m.get("w"), "h": m.get("h"),
                "asset_waste": bool(effective_waste(did, m, marks)[0])}
        if m.get("kind") == "image":
            hs = [x for x in (_h(v) for v in p1.get("h") or []) if x is not None]
            key = unit_key(did, mid)
            if hs and marks.value("dup", key, sha) != "not_dup":
                q = p1.get("q") or {}
                out.append({**base, "key": key, "kind": "image", "shot": None, "hs": hs, "dur": None,
                            "sharp": float(q.get("sharp") or 0), "in": None, "out": None})
            continue
        shots = [s for s in p1.get("shots") or [] if isinstance(s, dict)]
        for s in shots:
            n = int(s.get("n") or 0)
            hs = [x for x in (_h(v) for v in s.get("h") or []) if x is not None]
            key = unit_key(did, mid, n if len(shots) > 1 else None)
            if not hs or marks.value("dup", key, sha) == "not_dup":
                continue
            q = s.get("q") or {}
            out.append({**base, "key": key, "kind": "shot", "shot": n if len(shots) > 1 else None, "hs": hs,
                        "dur": float(s.get("out") or 0) - float(s.get("in") or 0), "sharp": float(q.get("sharp") or 0),
                        "in": s.get("in"), "out": s.get("out"), "thumb": bool(s.get("thumb")), "n": n})
    return out[:DUP_MAX_UNITS]


def _shot_dist(a: list[int], b: list[int]) -> float:
    """三张代表帧互相找最近（容忍首尾剪掉一点）→ 两个方向取大。"""
    from poc_pharma.shared.media_shots import hamming
    ab = sum(min(hamming(x, y) for y in b) for x in a) / len(a)
    ba = sum(min(hamming(x, y) for y in a) for x in b) / len(b)
    return max(ab, ba)


def _keeper_score(u: dict[str, Any]) -> tuple[Any, ...]:
    px = int(u.get("w") or 0) * int(u.get("h") or 0)
    return (not u.get("asset_waste"), px, float(u.get("dur") or 0), float(u.get("sharp") or 0), int(u.get("size") or 0))


def dup_groups(units: list[dict[str, Any]], marks: Marks) -> list[dict[str, Any]]:
    """近似重复分组（只标不删）：同一文件（D1）/ 照片指纹相近（D2）/ 镜头指纹相近（D3）→ 并查集连成组，每组选一个保留的。"""
    import numpy as np
    n = len(units)
    parent = list(range(n))
    edge: dict[int, tuple[str, float]] = {}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int, rule: str, dist: float) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra
        for r in (a, b):
            prev = edge.get(r)
            if prev is None or dist > prev[1]:
                edge[r] = (rule, dist)

    by_sha: dict[tuple[str, int | None], int] = {}
    for i, u in enumerate(units):          # D1：同一个文件出现在不同的内容里（整段 / 同一段）
        k = (str(u["sha"]), u.get("n"))
        first = units[by_sha[k]] if k in by_sha else None
        if first is not None and (first["draft_id"], first["media_id"]) != (u["draft_id"], u["media_id"]):
            union(by_sha[k], i, "D1", 0.0)
        else:
            by_sha.setdefault(k, i)
    for kind, thr in (("image", DUP_IMG), ("shot", DUP_SHOT)):
        idx = [i for i, u in enumerate(units) if u["kind"] == kind]
        if len(idx) < 2:
            continue
        mid = np.array([units[i]["hs"][len(units[i]["hs"]) // 2] for i in idx], dtype=np.uint64)
        dmat = np.bitwise_count(mid[:, None] ^ mid[None, :])
        cand = np.argwhere(np.triu(dmat <= (thr if kind == "image" else DUP_PREFILTER), k=1))
        for a, b in cand:
            ua, ub = units[idx[int(a)]], units[idx[int(b)]]
            if ua["sha"] == ub["sha"] and ua["media_id"] == ub["media_id"] and ua["draft_id"] == ub["draft_id"]:
                continue                     # 同一个视频里的两段不互相算重复（同一个机位反复回来是正常剪辑素材）
            if kind == "image":
                d = float(dmat[int(a), int(b)])
                union(idx[int(a)], idx[int(b)], "D2", d)
                continue
            da, db = float(ua["dur"] or 0), float(ub["dur"] or 0)
            if min(da, db) <= 0 or min(da, db) / max(da, db) < DUP_DUR_RATIO:
                continue
            d = _shot_dist(ua["hs"], ub["hs"])
            if d <= thr:
                union(idx[int(a)], idx[int(b)], "D3", d)
    comps: dict[int, list[int]] = {}
    for i in range(n):
        comps.setdefault(find(i), []).append(i)
    out: list[dict[str, Any]] = []
    for members in comps.values():
        if len(members) < 2:
            continue
        mem = [units[i] for i in members]
        keeps = [(marks.get("dup", u["key"], u["sha"]) or {}, u) for u in mem]
        chosen = [(r.get("updated_at"), u) for r, u in keeps if r.get("value") == "keep"]
        if chosen:
            keeper = max(chosen, key=lambda x: str(x[0] or ""))[1]
        else:
            keeper = max(mem, key=_keeper_score)
        rules = [edge[i] for i in members if i in edge]
        rule = "D1" if all(r[0] == "D1" for r in rules) else ("D3" if any(r[0] == "D3" for r in rules) else "D2")
        dist = max((r[1] for r in rules), default=0.0)
        conf = "high" if rule == "D1" or dist <= 4 else "medium"
        gid = hashlib.sha1("|".join(sorted(u["key"] for u in mem)).encode(), usedforsecurity=False).hexdigest()[:12]
        out.append({"id": gid, "rule": rule, "conf": conf, "dist": round(dist, 1), "keeper": keeper["key"],
                    "manual": bool(chosen),
                    "members": [{k: u.get(k) for k in ("key", "draft_id", "media_id", "shot", "label", "draft_title", "kind",
                                                       "in", "out", "dur", "w", "h", "size", "asset_waste")}
                                | {"keeper": u["key"] == keeper["key"],
                                   "thumb_url": (shot_thumb_url(u["draft_id"], u["media_id"], int(u.get("n") or 1))
                                                 if u["kind"] == "shot" and u.get("thumb") else None)}
                                for u in sorted(mem, key=lambda u: (u["key"] != keeper["key"], u["key"]))]})
    out.sort(key=lambda g: (-len(g["members"]), g["id"]))
    return out


def dup_index(groups: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """素材（草稿:素材）→ {groups: 在几组里, extra: 有几段不是保留的那份}。"""
    out: dict[str, dict[str, Any]] = {}
    for g in groups:
        for mbr in g["members"]:
            k = unit_key(int(mbr["draft_id"]), str(mbr["media_id"]))
            e = out.setdefault(k, {"groups": 0, "extra": 0, "ids": []})
            e["groups"] += 1
            e["ids"].append(g["id"])
            if not mbr["keeper"]:
                e["extra"] += 1
    return out


async def transcript(eid: int, draft_id: int, m: dict[str, Any]) -> list[dict[str, Any]]:
    try:
        row = await _backend.get_transcript(int(eid), int(draft_id), str(m.get("id") or ""))
    except Exception:  # noqa: BLE001
        return []
    if not row or str(row.get("sha256") or "") != str(m.get("sha256") or ""):
        return []
    return [s for s in row.get("segs") or [] if isinstance(s, dict)]


def media_file(eid: int, draft_id: int, m: dict[str, Any]) -> Path | None:
    from poc_pharma.shared import media_library as ml
    return ml.media_path(eid, draft_id, m)
