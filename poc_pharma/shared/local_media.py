"""素材本地优先·服务器侧。

一段本地优先的视频 = 草稿 media 里的一条素材，特征：`name` / `rel_path` 为空（服务器上没有原片）+ `local` 块：
    local = {"holders": [电脑号…], "labels": {电脑号: 电脑名}, "by": 登记人, "at": 版本戳, "proxy_at": 代理传上来的时间}
- 原片指纹 sha256、大小、格式、识别结果（应用端交的 ffprobe 结果经 media_probe.analyze 规整·与上传原片同一套规则）照常记；
- 代理 = 应用端按 media_proxy 同一规格做好传上来，落在 `proxy_<原片 sha 前 16 位>.mp4`（与服务器自己生成的代理同名同位置：
  草稿预览 / 素材库播放 / 讲话跳时间点自动用它）；截图落在 `thumb_<sha>.jpg`（素材库格子）；
- AI 识别（素材识别 / 整理 P1·P2）吃代理（analysis_path）；**终版绝不拿代理出**（content_jobs._render_spec 只在预览时用代理）。

只对视频生效（图片 / 音频小，照旧上传）。企业要开了「本地优先」（hosting.local_first）才收新登记。
holders / 代理 / 截图这类变化不是内容改动：带条件写回、不动 updated_at / 状态 / 内容指纹（同 media_library 的识别写回）。
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import os
import re
import secrets
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from poc_pharma.shared import content_store as cs

MAX_HOLDERS = 5
FFPROBE_MAX = 256 * 1024
THUMB_MAX = 2 * 1024 * 1024
PROXY_MAX_SHORT = 720
PROXY_MAX_BYTES = 8 * 1024 ** 3

# 给界面 / 应用端的固定文字（中文原文·英/马在前端词典·锁）
MSG: dict[str, str] = {
    "local_off": "本企业没有开启素材本地优先，请直接上传原片",
    "video_only": "本地优先只用于视频素材，图片和音频请直接上传",
    "not_local": "这段素材不是本地优先的素材",
    "not_holder": "这台电脑上没有这段原片",
    "not_same": "选的文件和原片不是同一个（校验不一致）",
    "proxy_bad": "代理文件不对：要 H.264 编码、短边不超过 720，时长和原片一致",
    "thumb_bad": "截图只收 2MB 以内的 JPEG 图片",
    "bad_info": "素材信息不完整，请重新选择文件",
    "missing": "这段原片不在任何一台登记过的电脑上：请在 Lucia 应用端「找回原片」选同一个文件，或重新上传原片",
    "on_agent": "原片在 {x} 的电脑上",
    "local_only": "原片在员工电脑上，服务器不能出终版：请打开 Lucia 应用端出片",
}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def is_local(m: Any) -> bool:
    """本地优先素材：有 local 块、服务器上没有原片文件。"""
    return isinstance(m, dict) and isinstance(m.get("local"), dict) and not str(m.get("name") or "")


def holders(m: Any) -> list[str]:
    loc = m.get("local") if isinstance(m, dict) else None
    return [str(x) for x in (loc or {}).get("holders") or []] if isinstance(loc, dict) else []


def holder_labels(m: Any) -> list[str]:
    loc = m.get("local") if isinstance(m, dict) else None
    if not isinstance(loc, dict):
        return []
    raw = loc.get("labels")
    labels: dict[str, Any] = raw if isinstance(raw, dict) else {}
    return [str(labels.get(a) or "") for a in holders(m) if labels.get(a)]


def proxy_path(eid: int, draft_id: int, m: dict[str, Any]) -> Path | None:
    from poc_pharma.shared import media_proxy
    return media_proxy.ready_path(int(eid), int(draft_id), m)


def analysis_path(eid: int, draft_id: int, m: dict[str, Any]) -> Path | None:
    """AI 识别读哪个文件：本地优先素材 = 代理（没传上来 = None·这一轮跳过）；别的素材不归这里管。"""
    return proxy_path(eid, draft_id, m) if is_local(m) else None


def waiting_proxy(eid: int, draft_id: int, m: Any) -> bool:
    """本地优先素材还没有代理（识别循环据此跳过·不记失败）。"""
    return is_local(m) and analysis_path(eid, draft_id, m) is None


def view_of(m: dict[str, Any]) -> dict[str, Any] | None:
    """草稿视图里的本地优先状态：{state: ok|missing, labels, proxy}。不是本地优先 → None。"""
    if not is_local(m):
        return None
    hs = holders(m)
    return {"state": "ok" if hs else "missing", "labels": holder_labels(m),
            "proxy": bool((m.get("local") or {}).get("proxy_at"))}


# ── 带条件写回 local / thumb（不动 updated_at·同 media_library._WRITE_SQL 口径）────────
_PATCH_SQL = """
UPDATE content_drafts AS d SET media = (
    SELECT COALESCE(jsonb_agg(CASE WHEN e.value->>'id' = $3 AND e.value->>'sha256' = $4
                                   THEN e.value || $6::jsonb ELSE e.value END ORDER BY e.ord), '[]'::jsonb)
    FROM jsonb_array_elements(d.media) WITH ORDINALITY AS e(value, ord))
WHERE d.id = $1 AND d.eid = $2 AND jsonb_typeof(d.media) = 'array'
  AND EXISTS (SELECT 1 FROM jsonb_array_elements(d.media) AS x(value)
              WHERE x.value->>'id' = $3 AND x.value->>'sha256' = $4
                AND COALESCE(x.value->'local'->>'at', '') = $5)
RETURNING d.id
"""
_HOLDER_SQL = """
SELECT d.id AS draft_id, d.media AS media FROM content_drafts d
WHERE d.eid = $1 AND jsonb_typeof(d.media) = 'array'
  AND EXISTS (SELECT 1 FROM jsonb_array_elements(d.media) AS x(value)
              WHERE jsonb_typeof(x.value->'local') = 'object' AND x.value->'local'->'holders' ? $2)
LIMIT 500
"""


class _PgBackend:
    def _conn(self) -> Any:
        from poc_pharma.db.db_client import get_connection
        return get_connection()

    async def patch_media(self, eid: int, draft_id: int, media_id: str, sha256: str, expect_at: str,
                          patch: dict[str, Any]) -> bool:
        async with self._conn() as conn:
            await cs.ensure_table(conn)
            v = await conn.fetchval(_PATCH_SQL, int(draft_id), int(eid), str(media_id), str(sha256), str(expect_at),
                                    json.dumps(patch, ensure_ascii=False, default=str))
        return v is not None

    async def drafts_with_holder(self, eid: int, agent_id: str) -> list[dict[str, Any]]:
        async with self._conn() as conn:
            await cs.ensure_table(conn)
            rows = await conn.fetch(_HOLDER_SQL, int(eid), str(agent_id))
        out = []
        for r in rows:
            mv = r["media"]
            if isinstance(mv, (str, bytes)):
                mv = json.loads(mv)
            out.append({"draft_id": int(r["draft_id"]), "media": mv if isinstance(mv, list) else []})
        return out


_backend: Any = _PgBackend()


def _find(draft: dict[str, Any], mid: str) -> dict[str, Any] | None:
    return next((m for m in draft.get("media") or [] if isinstance(m, dict) and str(m.get("id")) == str(mid)), None)


async def update_local(eid: int, draft_id: int, mid: str, fn: Any, *, extra: dict[str, Any] | None = None,
                       attempts: int = 5) -> dict[str, Any] | None:
    """读改写一条本地优先素材的 local 块（版本戳 local.at 做条件·期间别人改过就重读重算）。fn(local) → 新 local。"""
    for _ in range(max(1, attempts)):
        d = await cs._backend.get(int(eid), int(draft_id))
        m = _find(d or {}, mid)
        if d is None or m is None or not is_local(m):
            return None
        loc = dict(m.get("local") or {})
        new = fn(dict(loc))
        new["at"] = _now_iso()
        if await _backend.patch_media(int(eid), int(draft_id), str(mid), str(m.get("sha256") or ""),
                                      str(loc.get("at") or ""), {"local": new, **(extra or {})}):
            return {**m, "local": new, **(extra or {})}
    return None


# ── 登记 ──────────────────────────────────────────────────────────────────
def _probe_from(ff: Any, *, label: str, size: int, head: bytes, fmt: str) -> dict[str, Any] | None:
    """应用端交的 ffprobe JSON（-show_format -show_streams）→ 识别结果（与上传原片同一套 media_probe.analyze 规则）。"""
    if not isinstance(ff, dict) or not (ff.get("streams") or ff.get("format")):
        return None
    try:
        if len(json.dumps(ff)) > FFPROBE_MAX:
            return None
        from poc_pharma.shared import media_probe as mp
        p = mp.analyze(ff, label=label, size=size, head=head[:32], ext_fmt=fmt)
    except Exception:  # noqa: BLE001 认不出：留给识别循环读代理
        return None
    if not isinstance(p, dict) or not p.get("ok") or p.get("kind") != "video":
        return None
    p["at"] = _now_iso()
    p["tool"] = "desktop"
    p["source_file"] = "desktop"
    return p


async def register(user: dict[str, Any], eid: int, draft: dict[str, Any], agent: dict[str, Any],
                   body: dict[str, Any]) -> dict[str, Any]:
    """应用端登记员工电脑上的一段原片（本地优先）。同一条内容里已有同一个文件（指纹相同）→ 把这台电脑加进 holders、原样返回。"""
    from poc_pharma.shared import content_upload as cu
    from poc_pharma.shared import hosting
    from poc_pharma.shared import media_sniff as msn
    if not hosting.local_first(eid):
        raise cs.ContentError(MSG["local_off"])
    sha = str(body.get("sha256") or "").lower()
    try:
        size = int(body.get("size") or 0)
        head = base64.b64decode(str(body.get("head_b64") or ""), validate=True)[: msn.HEAD_BYTES]
    except (TypeError, ValueError):
        raise cs.ContentError(MSG["bad_info"]) from None
    if not re.fullmatch(r"[0-9a-f]{64}", sha) or size <= 0 or len(head) < 16:
        raise cs.ContentError(MSG["bad_info"])
    label = cs.safe_label(body.get("label") or "")
    det = msn.classify(head, label)
    if not det or det.get("kind") != "video" or det.get("transcode"):
        raise cs.ContentError(MSG["video_only"])
    aid = str(agent["agent_id"])
    alabel = str((agent.get("info") or {}).get("label") or "")
    same = next((m for m in draft.get("media") or [] if isinstance(m, dict) and str(m.get("sha256")) == sha), None)
    if same is not None:
        if is_local(same) and aid not in holders(same):
            await update_local(eid, int(draft["id"]), str(same["id"]), lambda loc: _add_holder(loc, aid, alabel))
        return {"media_id": str(same["id"]), "existed": True}
    if size > cu.max_file_bytes():
        raise cs.ContentError(cu.MSG["too_big"])
    probe = _probe_from(body.get("ffprobe"), label=label, size=size, head=head, fmt=str(det.get("ext") or ""))
    v = (probe or {}).get("video") or {}
    dur = ((probe or {}).get("container") or {}).get("duration")
    item: dict[str, Any] = {
        "id": "m_" + secrets.token_hex(6), "kind": "video", "name": "", "rel_path": "",
        "mime": "video/mp4", "size": size, "w": v.get("display_width") or v.get("width"),
        "h": v.get("display_height") or v.get("height"), "dur": dur, "sha256": sha, "label": label,
        "added_at": _now_iso(), "fmt": det.get("ext"), "fmt_label": det.get("fmt_label"), "source": "desktop_local",
        "local": {"holders": [aid], "labels": {aid: alabel}, "by": cs.actor_key(user), "at": _now_iso()}}
    if det.get("demuxer"):
        item["demuxer"] = det["demuxer"]
    if probe is not None:
        item["probe"] = probe
    await cu.add_to_draft(int(eid), int(draft["id"]), item)
    return {"media_id": item["id"], "existed": False}


def _add_holder(loc: dict[str, Any], aid: str, label: str) -> dict[str, Any]:
    hs = [h for h in loc.get("holders") or [] if h != aid]
    labels = {k: v for k, v in (loc.get("labels") or {}).items() if k in hs}
    hs = [*hs, aid][-MAX_HOLDERS:]
    labels[aid] = label
    return {**loc, "holders": hs, "labels": {k: v for k, v in labels.items() if k in hs}}


def _drop(loc: dict[str, Any], aid: str) -> dict[str, Any]:
    hs = [h for h in loc.get("holders") or [] if h != aid]
    return {**loc, "holders": hs, "labels": {k: v for k, v in (loc.get("labels") or {}).items() if k in hs}}


async def relink(eid: int, draft: dict[str, Any], mid: str, agent: dict[str, Any], sha256: str) -> dict[str, Any]:
    """换电脑 / 原片挪了位置：这台电脑证明自己有同一个文件（整文件 sha256 一致）→ 加进 holders。"""
    m = _find(draft, mid)
    if m is None or not is_local(m):
        raise cs.ContentError(MSG["not_local"])
    if str(sha256 or "").lower() != str(m.get("sha256") or ""):
        raise cs.ContentError(MSG["not_same"])
    out = await update_local(eid, int(draft["id"]), mid,
                             lambda loc: _add_holder(loc, str(agent["agent_id"]),
                                                     str((agent.get("info") or {}).get("label") or "")))
    return view_of(out or m) or {}


async def drop_holder(eid: int, agent_id: str, shas: set[str]) -> int:
    """应用端心跳报「这些原片在我这找不到了」→ 把这台电脑从对应素材的 holders 里去掉。返回改了几条。"""
    n = 0
    for row in await _backend.drafts_with_holder(int(eid), str(agent_id)):
        for m in row["media"]:
            if isinstance(m, dict) and is_local(m) and str(m.get("sha256")) in shas and agent_id in holders(m):
                if await update_local(eid, int(row["draft_id"]), str(m["id"]), lambda loc: _drop(loc, agent_id)):
                    n += 1
    return n


# ── 代理 / 截图 ──────────────────────────────────────────────────────────
def _pdir(eid: int, mid: str) -> Path:
    from poc_pharma.shared import local_render as lr
    if not re.fullmatch(r"m_[0-9a-f]{12}", str(mid)):
        raise cs.ContentError(MSG["not_local"])
    return lr.staging_root() / str(int(eid)) / f"lp_{mid}"


def _holder_item(draft: dict[str, Any], mid: str, agent: dict[str, Any]) -> dict[str, Any]:
    m = _find(draft, mid)
    if m is None or not is_local(m):
        raise cs.ContentError(MSG["not_local"])
    if str(agent["agent_id"]) not in holders(m):
        raise cs.ContentError(MSG["not_holder"])
    return m


async def proxy_start(eid: int, draft: dict[str, Any], mid: str, agent: dict[str, Any], size: Any,
                      sha256: Any) -> dict[str, Any]:
    from poc_pharma.shared import local_render as lr
    _holder_item(draft, mid, agent)
    return lr.blob_start(_pdir(eid, mid), "proxy.mp4", size, sha256, max_bytes=PROXY_MAX_BYTES, eid=int(eid))


async def proxy_put(eid: int, draft: dict[str, Any], mid: str, agent: dict[str, Any], index: int,
                    body: AsyncIterator[bytes], chunk_sha: str = "") -> dict[str, Any]:
    from poc_pharma.shared import local_render as lr
    _holder_item(draft, mid, agent)
    return await lr.blob_put(_pdir(eid, mid), "proxy.mp4", index, body, chunk_sha)


def check_proxy(p: Path, m: dict[str, Any]) -> None:
    """代理规格核对（服务器 ffprobe 回读）：MP4、一路 H.264 画面、短边 ≤ 720、时长与原片差 ≤ 1 秒（原片时长已知时）。"""
    from poc_pharma.shared import local_render as lr
    try:
        with p.open("rb") as fh:
            head = fh.read(12)
    except OSError:
        head = b""
    info = lr._ffprobe(p) if head[4:8] == b"ftyp" else {}
    vs = [s for s in info.get("streams") or [] if s.get("codec_type") == "video"]
    if not vs or str(vs[0].get("codec_name") or "") != "h264" or "mp4" not in str((info.get("format") or {}).get(
            "format_name") or ""):
        raise cs.ContentError(MSG["proxy_bad"])
    w, h = int(vs[0].get("width") or 0), int(vs[0].get("height") or 0)
    if not w or not h or min(w, h) > PROXY_MAX_SHORT:
        raise cs.ContentError(MSG["proxy_bad"])
    want = m.get("dur")
    try:
        got = float((info.get("format") or {}).get("duration") or 0)
        if want and abs(got - float(want)) > max(1.0, float(want) * 0.01):
            raise cs.ContentError(MSG["proxy_bad"])
    except (TypeError, ValueError):
        raise cs.ContentError(MSG["proxy_bad"]) from None


class ProxyIncomplete(cs.ContentError):
    """代理还没传完：status 409 + 已收几片 / 共几片 / 缺哪几片（应用端据此续传·暂存没动）。"""

    def __init__(self, msg: str, missing: list[int], received: int, chunks: int) -> None:
        super().__init__(msg)
        self.status = 409
        self.missing = list(missing)
        self.received = int(received)
        self.chunks = int(chunks)

    def body(self) -> dict[str, Any]:
        return {"detail": str(self), "missing": self.missing, "received": self.received, "chunks": self.chunks}


def _clear_pdir(d: Path) -> None:
    with contextlib.suppress(Exception):
        import shutil
        shutil.rmtree(d, ignore_errors=True)


async def proxy_complete(eid: int, draft: dict[str, Any], mid: str, agent: dict[str, Any]) -> dict[str, Any]:
    """代理传完：整文件指纹 → 规格核对 → 落在 proxy_<原片 sha 前 16 位>.mp4（原子改名）→ 记 proxy_at。
    还没传完（A-1）→ ProxyIncomplete（409·暂存留着·带缺哪几片）；指纹对不上 / 规格不对 → 清暂存、照原来的人话拒。"""
    from poc_pharma.shared import local_render as lr
    from poc_pharma.shared import media_proxy
    m = _holder_item(draft, mid, agent)
    d = _pdir(eid, mid)
    try:
        try:
            p = await lr.blob_finish(d, "proxy.mp4")
        except lr.LocalRenderError as exc:
            # 「还没传完」（409）暂存原样留着、把缺哪几片回给应用端续传——与终版回传同口径；只有整文件指纹对不上（422·blob_finish 自
            # 己已删掉半截文件）才清目录从头来
            if exc.status == 409:
                meta = lr._read_meta(d, "proxy.mp4") or {}
                got = {int(x) for x in meta.get("got") or []}
                n = int(meta.get("n") or 0)
                raise ProxyIncomplete(str(exc), [i for i in range(n) if i not in got][:50],
                                      len(got & set(range(n))), n) from None
            raise
        await asyncio.to_thread(check_proxy, p, m)
        dest = cs.media_dir(int(eid), int(draft["id"])) / media_proxy.name_for(str(m["sha256"]))
        os.replace(p, dest)
    except ProxyIncomplete:
        raise
    except BaseException:
        _clear_pdir(d)
        raise
    _clear_pdir(d)
    out = await update_local(eid, int(draft["id"]), mid, lambda loc: {**loc, "proxy_at": _now_iso()})
    return view_of(out or m) or {}


def _thumb_jpeg(raw: bytes) -> bytes:
    """截图从像素重建（去掉 EXIF / GPS / XMP / 注释等一切元数据）·长边不超过素材库缩略图尺寸。原来 convert()+save() 在 Pillow
    13 会照抄 JPEG COM 注释段——改走 image_privacy.rebuild（frombytes）。"""
    from PIL import Image

    from poc_pharma.shared import image_privacy as ip
    from poc_pharma.shared import media_library as ml
    with Image.open(io.BytesIO(raw)) as src:
        if src.format != "JPEG":
            raise ValueError("not jpeg")
        im = ip.rebuild(src, flatten=True)
    im.thumbnail((ml.THUMB_PX, ml.THUMB_PX))
    out = io.BytesIO()
    im.save(out, format="JPEG", quality=85)
    return out.getvalue()


async def thumb(eid: int, draft: dict[str, Any], mid: str, agent: dict[str, Any], raw: bytes) -> dict[str, Any]:
    from poc_pharma.shared import media_library as ml
    m = _holder_item(draft, mid, agent)
    if not raw or len(raw) > THUMB_MAX or raw[:3] != b"\xff\xd8\xff":
        raise cs.ContentError(MSG["thumb_bad"])
    try:
        jpg = await asyncio.to_thread(_thumb_jpeg, raw)
    except Exception:  # noqa: BLE001
        raise cs.ContentError(MSG["thumb_bad"]) from None
    name = ml.thumb_name(str(m["sha256"]))
    ddir = cs.media_dir(int(eid), int(draft["id"]))
    tmp = ddir / f".thumb_{secrets.token_hex(4)}.jpg"
    tmp.write_bytes(jpg)
    os.replace(tmp, ddir / name)
    out = await update_local(eid, int(draft["id"]), mid, lambda loc: loc, extra={"thumb": name})
    return view_of(out or m) or {}


__all__ = ["MSG", "analysis_path", "check_proxy", "drop_holder", "holder_labels", "holders", "is_local",
           "proxy_complete", "proxy_path", "proxy_put", "proxy_start", "register", "relink", "thumb", "update_local",
           "view_of", "waiting_proxy"]
