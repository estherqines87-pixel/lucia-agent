"""素材库 P0（专业视频全做）。

三件事：
1. **后台识别循环**（main 的 lifespan 里挂·照 content_jobs.render_loop 的写法）：扫内容中心各草稿里还没有 `probe`
   （或识别版本落后 / 失败可重试）的素材，一次一个跑 media_probe 识别 + 生成缩略图，**带条件写回**这一个素材条目：
   - 只改「同一个素材 id + 同一个文件指纹 + probe 仍是读到时那一版」的那一项（SQL 里按数组逐项改写·别的素材原样保留）；
   - **不动 updated_at、不动状态、不进内容指纹**（识别结果不是内容改动——不能让正在改素材的人撞上乐观锁、也不能让审批作废）；
   - 读到之后素材被删 / 被换 / 被别人先写了 → 什么都不写（下一轮按现状重来）。
   别人用旧快照整份写回素材清单时可能把 probe 抹掉——那就下一轮再识别一次（自愈），人工选择不受影响（存在单独的表里）。
   成片进行中先让路（同机一次只做一件重活）；失败退避；只读本机文件、不出网（ffprobe/ffmpeg 只许 file 协议）。
   **不改上传代码**：靠扫描发现新素材。
2. **人工点选与「同机型同设置」记忆**：表 `media_probe_choices`（迁移 0019 + schema.sql + ensure_table 三保险）
   - scope='file'   key=「草稿号:素材号」——这一个素材的人工选择（只在能看这条草稿的人手里改）；
   - scope='preset' key=probe.signature——企业级记忆：同机型、同编码/位深/色度/分辨率/帧率/传递特性/SAR 的新素材自动套
     用（只有老板、经理能记、能删·权限在 media_library_api 判）。合并口径：人工选择 > 同机型记忆 > 自动识别（
     media_probe.resolve）。
3. **素材库查询**：按 日期 / 机型 / 项目(草稿) / 横竖 / 色彩模式 / 帧率 分组与筛选（只看得到自己能看的草稿：老板/经理全企业，
   员工只自己的——与内容中心同口径）。
   素材整理 P1 + P2（shared.media_organize）：每格带整理摘要（镜头段数 / 废片 / 画面标签 / 有没有讲话）；筛选加 废片 /
   重复 / 画面标签 / 有讲话，搜索框分「画面」「讲话」两种（命中带依据与时间点）。人脸识别不做（默认关）。

缩略图：`thumb_<文件指纹前 16 位>.jpg` 放在该草稿的媒体目录（视频只解关键帧取一张·照片按 EXIF 转正）；
读取走 /api/content/drafts/{id}/media/{mid}/thumb（带鉴权·只认素材条目里登记的名字）。草稿删了目录整个删；
素材删了留下的缩略图由每 6 小时一次的清扫删掉。

成片组怎么用：`await media_library.effective_for(eid, draft)` → {素材 id: media_probe.resolve(...) 的结果}。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import secrets
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from poc_pharma.shared import content_store as cs
from poc_pharma.shared import media_probe as mp

START_DELAY_S = float(os.getenv("MEDIA_INDEX_START_DELAY_S", "45"))
IDLE_S = float(os.getenv("MEDIA_INDEX_IDLE_S", "30"))
PAUSE_S = 0.5                    # 两个素材之间歇一下（低优先级·不和前台抢 CPU）
BATCH = 20                       # 一轮最多识别几个
MAX_TRIES = 3                    # 失败最多重试几次（之后标失败·界面提示可人工点选）
RETRY_BASE_S = 600               # 失败退避：10 分钟 × 2^(次数-1)
THUMB_PX = 360
SWEEP_EVERY_S = 6 * 3600
THUMB_ORPHAN_AGE_S = 3600
LIBRARY_DRAFTS = int(os.getenv("MEDIA_LIBRARY_MAX_DRAFTS", "500"))
_THUMB = re.compile(r"^thumb_[0-9a-f]{16}\.jpg$")
_IMG_MAX = 64 * 1024 * 1024

# 界面固定文字（中文原文·英/马译文在前端词典）
GROUP_LABELS: dict[str, str] = {"date": "日期", "camera": "机型", "draft": "项目", "orientation": "横竖",
                                "color": "色彩", "fps": "帧率"}
ORI_LABELS: dict[str, str] = {"landscape": "横拍", "portrait": "竖拍", "square": "方形", "": "方向未知"}
KIND_LABELS: dict[str, str] = {"video": "视频", "image": "照片", "audio": "音频", "transcode": "需要转码"}
UNKNOWN_CAMERA = "未识别机型"
UNKNOWN_DATE = "拍摄日期未知"
NO_FPS = {"image": "照片", "audio": "音频", "": "帧率未知"}


def enabled() -> bool:
    return (os.getenv("MEDIA_INDEX") or "1").strip() not in ("0", "false", "off")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# ── 建表 ────────────────────────────────────────────────────────────────
_DDL = """
CREATE TABLE IF NOT EXISTS media_probe_choices (
    eid             INTEGER NOT NULL,
    scope           TEXT NOT NULL CHECK (scope IN ('file', 'preset')),
    key             TEXT NOT NULL,
    choice          JSONB NOT NULL DEFAULT '{}'::jsonb,
    label           TEXT NOT NULL DEFAULT '',
    set_by          TEXT NOT NULL DEFAULT '',
    set_by_name     TEXT NOT NULL DEFAULT '',
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (eid, scope, key)
);
"""
_DDL_DONE = False


async def ensure_table(conn: Any) -> None:
    global _DDL_DONE
    if _DDL_DONE:
        return
    await conn.execute(_DDL)
    _DDL_DONE = True


def _j(v: Any) -> Any:
    if isinstance(v, (str, bytes)):
        try:
            return json.loads(v)
        except ValueError:
            return None
    return v


# 待识别：没有 probe / 识别版本落后 / 失败且还没到重试上限（按退避时间再在 Python 里筛）
_PENDING_SQL = """
SELECT d.id AS draft_id, d.eid AS eid, m.value AS media
FROM content_drafts d CROSS JOIN LATERAL jsonb_array_elements(
    CASE WHEN jsonb_typeof(d.media) = 'array' THEN d.media ELSE '[]'::jsonb END) AS m(value)
WHERE jsonb_typeof(m.value) = 'object' AND COALESCE(m.value->>'sha256', '') <> ''
  AND COALESCE(m.value->>'kind', '') IN ('image', 'video', 'audio', 'transcode')
  AND (m.value->'probe' IS NULL OR jsonb_typeof(m.value->'probe') <> 'object'
       OR COALESCE(NULLIF(regexp_replace(COALESCE(m.value->'probe'->>'v', ''), '[^0-9]', '', 'g'), ''), '0')::int < $1
       OR (m.value->'probe'->>'ok' = 'false'
           AND COALESCE(NULLIF(regexp_replace(COALESCE(m.value->'probe'->>'tries', ''), '[^0-9]', '', 'g'), ''),
                        '0')::int < $2))
ORDER BY (m.value->'probe' IS NULL) DESC, d.updated_at DESC
LIMIT $3
"""
# 带条件写回一个素材条目：同 id + 同文件指纹 + probe 仍是读到时那一版（at 对得上）才改；数组顺序与别的素材原样保留；
# 不碰 updated_at / status / content_hash（识别结果不是内容改动）。并发下另一个写先提交 → 行锁后按新版本重算条件与新值。
_WRITE_SQL = """
UPDATE content_drafts AS d SET media = (
    SELECT COALESCE(jsonb_agg(CASE WHEN e.value->>'id' = $3 AND e.value->>'sha256' = $4
                                   THEN e.value || $6::jsonb ELSE e.value END ORDER BY e.ord), '[]'::jsonb)
    FROM jsonb_array_elements(d.media) WITH ORDINALITY AS e(value, ord))
WHERE d.id = $1 AND d.eid = $2 AND jsonb_typeof(d.media) = 'array'
  AND EXISTS (SELECT 1 FROM jsonb_array_elements(d.media) AS x(value)
              WHERE x.value->>'id' = $3 AND x.value->>'sha256' = $4
                AND COALESCE(x.value->'probe'->>'at', '') = $5)
RETURNING d.id
"""


class _PgBackend:
    def _conn(self) -> Any:
        from poc_pharma.db.db_client import get_connection
        return get_connection()

    async def pending(self, version: int, max_tries: int, limit: int) -> list[dict[str, Any]]:
        async with self._conn() as conn:
            await cs.ensure_table(conn)
            rows = await conn.fetch(_PENDING_SQL, int(version), int(max_tries), int(limit))
        return [{"draft_id": int(r["draft_id"]), "eid": int(r["eid"]), "media": _j(r["media"]) or {}} for r in rows]

    async def write_probe(self, eid: int, draft_id: int, media_id: str, sha256: str, expect_at: str,
                          patch: dict[str, Any]) -> bool:
        async with self._conn() as conn:
            await cs.ensure_table(conn)
            v = await conn.fetchval(_WRITE_SQL, int(draft_id), int(eid), str(media_id), str(sha256), str(expect_at),
                                    json.dumps(patch, ensure_ascii=False, default=str))
        return v is not None

    async def drafts(self, eid: int, owners: list[str] | None, draft_id: int | None,
                     limit: int) -> list[dict[str, Any]]:
        async with self._conn() as conn:
            await cs.ensure_table(conn)
            rows = await conn.fetch(
                "SELECT id, eid, title, status, created_by, created_by_name, created_at, updated_at, media "
                "FROM content_drafts WHERE eid=$1 AND ($2::text[] IS NULL OR created_by = ANY($2::text[])) "
                "AND ($3::bigint IS NULL OR id = $3) AND media <> '[]'::jsonb "
                "ORDER BY updated_at DESC, id DESC LIMIT $4",
                int(eid), owners, draft_id, int(limit))
        out = []
        for r in rows:
            d = dict(r)
            d["media"] = _j(d.get("media")) if isinstance(_j(d.get("media")), list) else []
            out.append(d)
        return out

    async def choices(self, eid: int, scope: str | None = None) -> list[dict[str, Any]]:
        async with self._conn() as conn:
            await ensure_table(conn)
            rows = await conn.fetch(
                "SELECT scope, key, choice, label, set_by, set_by_name, updated_at FROM media_probe_choices "
                "WHERE eid=$1 AND ($2::text IS NULL OR scope=$2) ORDER BY updated_at DESC LIMIT 5000",
                int(eid), scope)
        return [{**dict(r), "choice": _j(r["choice"]) or {}} for r in rows]

    async def set_choice(self, eid: int, scope: str, key: str, choice: dict[str, Any], label: str, by: str,
                         by_name: str) -> None:
        async with self._conn() as conn:
            await ensure_table(conn)
            await conn.execute(
                "INSERT INTO media_probe_choices(eid, scope, key, choice, label, set_by, set_by_name) "
                "VALUES($1, $2, $3, $4::jsonb, $5, $6, $7) ON CONFLICT (eid, scope, key) DO UPDATE SET "
                "choice=EXCLUDED.choice, label=EXCLUDED.label, set_by=EXCLUDED.set_by, "
                "set_by_name=EXCLUDED.set_by_name, updated_at=now()",
                int(eid), scope, key, json.dumps(choice, ensure_ascii=False), label[:200], by[:120], by_name[:80])

    async def delete_choice(self, eid: int, scope: str, key: str) -> bool:
        async with self._conn() as conn:
            await ensure_table(conn)
            v = await conn.fetchval("DELETE FROM media_probe_choices WHERE eid=$1 AND scope=$2 AND key=$3 "
                                    "RETURNING key", int(eid), scope, key)
        return v is not None

    async def del_file_choices_for(self, eid: int, draft_id: int, media_id: str | None = None) -> int:
        """删掉一条草稿（media_id=None）或其中一个素材的人工点选（scope='file'·同机型记忆 preset 不动）。返回条数。"""
        async with self._conn() as conn:
            await ensure_table(conn)
            if media_id is None:
                res = await conn.execute("DELETE FROM media_probe_choices WHERE eid=$1 AND scope='file' "
                                         "AND key LIKE $2 ESCAPE '\\'", int(eid), f"{int(draft_id)}:%")
            else:
                res = await conn.execute("DELETE FROM media_probe_choices WHERE eid=$1 AND scope='file' AND key=$2",
                                         int(eid), file_key(int(draft_id), media_id))
        return _affected(res)

    async def sweep_file_choices(self) -> int:
        async with self._conn() as conn:
            await ensure_table(conn)
            await cs.ensure_table(conn)
            res = await conn.execute(_SWEEP_FILE_CHOICES_SQL)
        return _affected(res)


# 人工点选（scope='file'·key=「草稿号:素材号」）对应的草稿 / 素材已不在 → 清（1 小时宽限）。删素材 / 删草稿时已连带删（
# forget）；这里是兜底，由 media_organize.sweep 每 6 小时调一次。
_SWEEP_FILE_CHOICES_SQL = """
DELETE FROM media_probe_choices c WHERE c.scope = 'file' AND c.updated_at < now() - interval '1 hour' AND NOT EXISTS (
    SELECT 1 FROM content_drafts d CROSS JOIN LATERAL jsonb_array_elements(
        CASE WHEN jsonb_typeof(d.media) = 'array' THEN d.media ELSE '[]'::jsonb END) AS m(value)
    WHERE d.eid = c.eid AND d.id::text = split_part(c.key, ':', 1) AND left(m.value->>'id', 40) = split_part(c.key, ':', 2))
"""


def _affected(res: Any) -> int:
    try:
        return int(str(res).rsplit(" ", 1)[-1])
    except ValueError:
        return 0


_backend: Any = _PgBackend()


async def forget(eid: int, draft_id: int, media_id: str | None = None) -> None:
    """删素材 / 删草稿时连带删人工点选。失败不抛（表读不到 / 库不通）——sweep 兜底。"""
    import contextlib
    with contextlib.suppress(Exception):
        await _backend.del_file_choices_for(int(eid), int(draft_id), media_id)


# ── 文件位置 ────────────────────────────────────────────────────────────
def media_path(eid: int, draft_id: int, m: dict[str, Any]) -> Path | None:
    """素材条目 → 本机文件（可能在别的草稿目录里：Aria 引用了别的草稿的素材、成片前才拷过来）。只认本企业目录、不跟链接。"""
    name = str(m.get("name") or "")
    rp = str(m.get("rel_path") or "") or cs.rel_path(eid, draft_id, name)
    if not rp.startswith(f"{int(eid)}/") or ".." in rp:
        return None
    try:
        root = cs.content_root().resolve()
        p = root / rp
        if p.is_symlink() or not cs._SAFE_NAME.match(p.name):
            return None
        p = p.resolve()
        if p.parent.parent.parent != root or not p.is_file():
            return None
        return p
    except (OSError, cs.ContentError):
        return None


def original_path(eid: int, draft_id: int, m: dict[str, Any]) -> Path | None:
    """冲印过的素材（照片 RAW / AVIF / TIFF / PSD…·上传组 content_upload.finish_item）：条目 name/rel_path 是冲出来的 JPEG
    （没有 EXIF），原文件名在 original.name、和 JPEG 落在同一个目录。只认本企业目录里的那个文件，不跟链接。"""
    orig = m.get("original")
    if not isinstance(orig, dict):
        return None
    name = str(orig.get("name") or "")
    if not name or "/" in name or not cs._SAFE_NAME.match(name):
        return None
    rp = str(m.get("rel_path") or "") or cs.rel_path(eid, draft_id, str(m.get("name") or ""))
    folder = rp.rsplit("/", 1)[0] if "/" in rp else ""
    return media_path(eid, draft_id, {"name": name, "rel_path": f"{folder}/{name}" if folder else name})


def _use_display_dims(probe: dict[str, Any], w: Any, h: Any) -> None:
    """照片 RAW 读原文件时，Pillow 报的常是内嵌缩略图的尺寸——横竖与宽高以冲出来的 JPEG 为准（已按机内方向转正）。"""
    ph = probe.get("photo")
    try:
        iw, ih = int(w), int(h)
    except (TypeError, ValueError):
        return
    if not isinstance(ph, dict) or not ph.get("raw") or iw <= 0 or ih <= 0:
        return
    ph.update(width=iw, height=ih, display_width=iw, display_height=ih)
    ori = "portrait" if ih > iw * 1.05 else "landscape" if iw > ih * 1.05 else "square"
    probe.setdefault("detect", {})["orientation"] = mp._det(ori, "high", "R3", f"{iw}x{ih} 冲印 JPEG")


def thumb_name(sha256: str) -> str:
    return f"thumb_{str(sha256)[:16]}.jpg"


def _spread(path: Path) -> float | None:
    """缩略图亮度分布宽度（p2~p98 / 255）——R14 灰平判断用。"""
    try:
        from PIL import Image
        with Image.open(path) as im:
            hist = im.convert("L").histogram()
    except Exception:  # noqa: BLE001
        return None
    total = sum(hist)
    if not total:
        return None
    acc, lo, hi = 0, 0, 255
    for i, c in enumerate(hist):
        acc += c
        if acc >= total * 0.02:
            lo = i
            break
    acc = 0
    for i in range(255, -1, -1):
        acc += hist[i]
        if acc >= total * 0.02:
            hi = i
            break
    return max(0.0, (hi - lo) / 255.0)


def _thumb_vf(probe: dict[str, Any]) -> str:
    v = probe.get("video") or {}
    sar = str(v.get("sar") or "1:1")
    pre = "scale='trunc(iw*sar/2)*2':ih,setsar=1," if sar != "1:1" else ""
    return (f"{pre}thumbnail=3,scale=w={THUMB_PX}:h={THUMB_PX}:force_original_aspect_ratio=decrease,"
            "format=yuvj420p")


def thumb_cmd(src: Path, dst: Path, probe: dict[str, Any], *, keyframes: bool = True) -> list[str]:
    """视频缩略图：只解关键帧（-skip_frame nokey），在开头几个关键帧里挑最有代表性的一张（thumbnail 滤镜）；
    只许读本地文件、单线程、低优先级。不用 -ss 定位：只有一个关键帧的短片定位后一帧都出不来（本机实测）。
    keyframes=False = 兜底（不跳帧·取第一帧）。"""
    skip = ["-skip_frame", "nokey"] if keyframes else []
    return [*mp._nice(), "ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file", *skip,
            "-i", f"file:{src}", "-an", "-sn", "-dn", "-frames:v", "1", "-threads", "1",
            "-vf", _thumb_vf(probe) if keyframes else _thumb_vf(probe).replace("thumbnail=3,", ""),
            "-q:v", "5", "-f", "image2", "-update", "1", "-y", str(dst)]


def _image_thumb(src: Path, dst: Path, label: str) -> None:
    from poc_pharma.shared import media_reader
    if src.stat().st_size > _IMG_MAX:
        raise ValueError("too large")
    dst.write_bytes(media_reader.to_jpeg(label or src.name, src.read_bytes(), max_side=THUMB_PX))


async def make_thumb(eid: int, draft_id: int, src: Path, kind: str, sha256: str, probe: dict[str, Any],
                     label: str = "", engine: str = "") -> tuple[str | None, float | None]:
    """生成（或复用）缩略图 → (文件名, 亮度分布宽度)。生成不了 → (None, None)；绝不抛异常。engine=render（只有渲染容器能解的
    素材）→ 在渲染容器里解关键帧（不在就生成不了，下次识别再试）。"""
    if kind not in ("image", "video") or not sha256:
        return None, None
    try:
        d = cs.media_dir(eid, draft_id)
    except cs.ContentError:
        return None, None
    name = thumb_name(sha256)
    dest = d / name
    if not dest.is_file():
        tmp = d / f".thumb_{secrets.token_hex(4)}.jpg"
        try:
            if kind == "video":
                runner = mp.run_render if engine == "render" else mp.run_capped
                for kf in (True, False):     # 关键帧取不出（个别编码 / 定位异常）→ 从头解第一帧兜底
                    code, _ = await runner(thumb_cmd(src, tmp, probe, keyframes=kf), mp.TIMEOUT_S * 2, limit=4096)
                    if code == 0 and tmp.is_file() and tmp.stat().st_size > 0:
                        break
                else:
                    raise ValueError("thumb failed")
            else:
                await asyncio.wait_for(asyncio.to_thread(_image_thumb, src, tmp, label), timeout=mp.TIMEOUT_S * 2)
            os.replace(tmp, dest)
        except (Exception, asyncio.CancelledError) as exc:
            tmp.unlink(missing_ok=True)
            if isinstance(exc, asyncio.CancelledError):
                raise
            return None, None
    return name, await asyncio.to_thread(_spread, dest)


# ── 识别一个素材 / 一轮 / 循环 ────────────────────────────────────────────
def _render_busy() -> bool:
    """本进程正在成片 → 识别先让路（同机一次只做一件重活）。"""
    try:
        from poc_pharma.shared import content_jobs as cj
        return bool(getattr(cj, "_RUNNING", None))
    except Exception:  # noqa: BLE001
        return False


def _retry_due(probe: dict[str, Any], now: datetime | None = None) -> bool:
    tries = int(probe.get("tries") or 1)
    try:
        at = datetime.fromisoformat(str(probe.get("at") or ""))
    except ValueError:
        return True
    if at.tzinfo is None:
        at = at.replace(tzinfo=UTC)
    wait = timedelta(seconds=RETRY_BASE_S * (2 ** max(0, tries - 1)))
    return (now or datetime.now(UTC)) >= at + wait


async def index_item(eid: int, draft_id: int, m: dict[str, Any]) -> bool:
    """识别一个素材条目并带条件写回。返回是否写进去了（没写 = 期间素材变了 / 已被别人写过）。"""
    mid, sha = str(m.get("id") or ""), str(m.get("sha256") or "")
    if not mid or not sha:
        return False
    old = m.get("probe") if isinstance(m.get("probe"), dict) else None
    expect = str((old or {}).get("at") or "")
    kind = str(m.get("kind") or "")
    label, fmt = str(m.get("label") or ""), str(m.get("fmt") or "")
    tc_raw = m.get("transcode")
    tc: dict[str, Any] = tc_raw if isinstance(tc_raw, dict) else {}
    # kind=transcode（上传组：收下了但暂时剪不了）：照片 RAW 冲印失败的按照片读，其余（视频 RAW / 私有编码 / 全景原片）按音视频读
    as_image = kind == "image" or (kind == "transcode" and str(m.get("family") or "") in ("photo_raw", "raster"))
    path = media_path(eid, draft_id, m)
    if path is None and isinstance(m.get("local"), dict):
        # 素材本地优先：原片在员工电脑上，识别读应用端传上来的代理；代理还没到 = 这一轮跳过（不记失败）
        from poc_pharma.shared import local_media
        path = local_media.analysis_path(eid, draft_id, m)
        if path is None:
            return False
    probe: dict[str, Any] | None = None
    orig = m.get("original") if isinstance(m.get("original"), dict) else None
    if as_image and orig:      # 冲印过的：先读原文件的 EXIF，读不到再退回冲出来的 JPEG
        op = original_path(eid, draft_id, m)
        if op is not None:
            probe = await mp.probe_path(op, kind="image", label=label or str(orig.get("name") or ""),
                                        fmt=str(orig.get("fmt") or ""))
            if probe.get("ok"):
                probe["source_file"] = "original"
                _use_display_dims(probe, m.get("w"), m.get("h"))
            else:
                probe = None
    if probe is None:
        if path is None:
            probe = mp.failed("file_missing", "image" if as_image else (kind or "unknown"))
            probe["at"] = _now()
        elif as_image:
            probe = await mp.probe_path(path, kind="image", label=label, fmt=fmt)
            if orig and probe.get("ok"):
                probe["source_file"] = "derived"
        else:
            probe = await mp.probe_path(path, label=label, fmt=fmt, transcode=str(tc.get("key") or ""),
                                        engine=str(m.get("engine") or ""))
    if isinstance(m.get("local"), dict) and not m.get("name") and probe.get("ok"):
        probe["source_file"] = "proxy"   # 读的是代理（编码 / 位深是代理的·机型与色彩标记按原样保留的那部分）
    thumb = None
    tkind = kind
    if kind == "transcode":     # 需要转码的：照片 RAW 冲印失败 = 没有能看的图；视频只在读得出画面编码时试一次（做不出来就不做）
        vcodec = str(((probe.get("video") or {}) if probe.get("ok") else {}).get("codec") or "")
        tkind = "video" if not as_image and vcodec and vcodec != "none" else ""
    if probe.get("ok") and path is not None and tkind in ("image", "video"):
        thumb, spread = await make_thumb(eid, draft_id, path, tkind, sha, probe, label, engine=str(m.get("engine") or ""))
        if spread is not None:
            mp.apply_flat_hint(probe, spread)
    if not probe.get("ok"):
        prev = int((old or {}).get("tries") or 0) if (old or {}).get("ok") is False else 0
        probe["tries"] = prev + 1
    patch: dict[str, Any] = {"probe": probe}
    if thumb:
        patch["thumb"] = thumb
    ok = await _backend.write_probe(eid, draft_id, mid, sha, expect, patch)
    if not ok and thumb:
        await _drop_thumb_if_unused(eid, draft_id, thumb)
    return bool(ok)


async def _drop_thumb_if_unused(eid: int, draft_id: int, thumb: str) -> None:
    """没写进去：草稿没了（连同生成缩略图时重新建出来的目录一起删）/ 这个文件已不在草稿里 → 刚生成的缩略图删掉（还在用的不动）。"""
    with contextlib.suppress(Exception):
        d = await cs._backend.get(eid, draft_id)
        if d is None:
            cs.remove_media_dir(eid, draft_id)
            return
        keep = {thumb_name(str(x.get("sha256") or "")) for x in (d or {}).get("media") or []
                if isinstance(x, dict) and x.get("sha256")}
        if thumb not in keep:
            (cs.media_dir(eid, draft_id, create=False) / thumb).unlink(missing_ok=True)


async def index_once(limit: int = BATCH) -> int:
    """一轮：取待识别清单，逐个识别（成片中让路·失败按退避跳过）。返回本轮处理了几个。"""
    rows = await _backend.pending(mp.PROBE_VERSION, MAX_TRIES, limit * 3)
    n = 0
    for r in rows:
        if n >= limit or _render_busy():
            break
        m = r.get("media") or {}
        old = m.get("probe") if isinstance(m.get("probe"), dict) else None
        if old and old.get("ok") is False and int(old.get("v") or 0) >= mp.PROBE_VERSION and not _retry_due(old):
            continue
        if isinstance(m.get("local"), dict) and not m.get("name"):
            # 本地优先：代理还没传上来的不占这一轮的名额
            from poc_pharma.shared import local_media
            if local_media.waiting_proxy(int(r["eid"]), int(r["draft_id"]), m):
                continue
        try:
            await index_item(int(r["eid"]), int(r["draft_id"]), m)
        except Exception as exc:  # noqa: BLE001
            # 一个素材识别时抛出来（畸形元数据 / 缩略图 / 路径…），原来整轮中断、index_loop 退避后这条仍排第一再抛 → 后面所有企业的
            # 素材永远轮不到。改为：这条按「internal」失败记一次（次数 +1·带条件写回·让退避与「到上限不再试」接管），日志一条，接着
            # 做下一条。
            print(f"[media_library] 识别一个素材时出错(已记失败·继续下一条): {type(exc).__name__} "
                  f"eid={r.get('eid')} draft={r.get('draft_id')} media={m.get('id')}")
            await _mark_failed(int(r["eid"]), int(r["draft_id"]), m, "internal")
        n += 1
        await asyncio.sleep(PAUSE_S)
    return n


async def _mark_failed(eid: int, draft_id: int, m: dict[str, Any], error: str) -> bool:
    """识别过程本身出错时的失败结论（与 index_item 失败分支同形：ok=False·tries=上次+1·at=现在），带条件写回。
    写不进去（期间素材变了）= 下一轮按新版本重来；这里本身绝不抛。"""
    try:
        mid, sha = str(m.get("id") or ""), str(m.get("sha256") or "")
        if not mid or not sha:
            return False
        old = m.get("probe") if isinstance(m.get("probe"), dict) else None
        expect = str((old or {}).get("at") or "")
        probe = mp.failed(error, str(m.get("kind") or "unknown"))
        probe["at"] = _now()
        prev = int((old or {}).get("tries") or 0) if (old or {}).get("ok") is False else 0
        probe["tries"] = prev + 1
        return bool(await _backend.write_probe(eid, draft_id, mid, sha, expect, {"probe": probe}))
    except Exception as exc:  # noqa: BLE001
        print(f"[media_library] 记失败结论也没写进去(忽略): {type(exc).__name__}")
        return False


async def sweep_thumbs(now: float | None = None) -> int:
    """删掉草稿目录里不再被任何素材引用的缩略图（素材删了留下的）与生成到一半的临时文件。查不到草稿就不动。"""
    t = time.time() if now is None else float(now)
    try:
        root = cs.content_root()
    except cs.ContentError:
        return 0
    n = 0
    for edir in [p for p in root.iterdir() if p.name.isdigit() and p.is_dir() and not p.is_symlink()]:
        for ddir in [p for p in edir.iterdir() if p.name.isdigit() and p.is_dir() and not p.is_symlink()]:
            olds = [f for f in ddir.iterdir() if (_THUMB.match(f.name) or f.name.startswith(".thumb_"))
                    and f.is_file() and not f.is_symlink() and t - f.stat().st_mtime > THUMB_ORPHAN_AGE_S]
            if not olds:
                continue
            try:
                d = await cs._backend.get(int(edir.name), int(ddir.name))
            except Exception:  # noqa: BLE001
                continue
            if d is None:
                continue
            keep = {str(m.get("thumb")) for m in d.get("media") or [] if isinstance(m, dict) and m.get("thumb")}
            for f in olds:
                if f.name not in keep:
                    f.unlink(missing_ok=True)
                    n += 1
    return n


async def index_loop(interval_s: float | None = None) -> None:
    """main 进程里的后台识别：开机先等一会儿（不和启动抢资源），之后有活就一个接一个做、没活每 30 秒看一眼；
    出错按 15 秒起翻倍退避（最多 10 分钟）；每 6 小时清一次孤儿缩略图。MEDIA_INDEX=0 关掉。"""
    if not enabled():
        return
    idle = IDLE_S if interval_s is None else float(interval_s)
    await asyncio.sleep(START_DELAY_S)
    backoff = 0.0
    next_sweep = time.monotonic() + 600
    while True:
        n = 0
        try:
            n = await index_once()
            backoff = 0.0
        except Exception:  # noqa: BLE001 库连不上等：退避后再试，绝不拖垮 main
            backoff = min(600.0, max(15.0, backoff * 2))
        if time.monotonic() >= next_sweep:
            next_sweep = time.monotonic() + SWEEP_EVERY_S
            with contextlib.suppress(Exception):
                await sweep_thumbs()
        await asyncio.sleep(backoff or (1.0 if n else idle))


# ── 人工选择 / 记忆 ─────────────────────────────────────────────────────
def file_key(draft_id: int, media_id: str) -> str:
    return f"{int(draft_id)}:{str(media_id)[:40]}"


class Choices:
    """一家企业的人工选择（file）与同机型记忆（preset）。"""

    def __init__(self, rows: Sequence[dict[str, Any]]) -> None:
        self.file: dict[str, dict[str, Any]] = {}
        self.preset: dict[str, dict[str, Any]] = {}
        self.preset_rows: dict[str, dict[str, Any]] = {}
        for r in rows:
            c = r.get("choice") if isinstance(r.get("choice"), dict) else {}
            if r.get("scope") == "file":
                self.file[str(r.get("key"))] = dict(c or {})
            elif r.get("scope") == "preset":
                self.preset[str(r.get("key"))] = dict(c or {})
                self.preset_rows[str(r.get("key"))] = dict(r)


async def load_choices(eid: int) -> Choices:
    try:
        return Choices(await _backend.choices(int(eid)))
    except Exception:  # noqa: BLE001 表读不到：按全自动识别显示（不拦素材库）
        return Choices([])


def _probe_of(m: dict[str, Any]) -> dict[str, Any] | None:
    p = m.get("probe")
    return p if isinstance(p, dict) else None


def effective(draft_id: int, m: dict[str, Any], ch: Choices) -> dict[str, Any] | None:
    p = _probe_of(m)
    if not p or not (p.get("ok") or p.get("partial")):   # partial：读不出来的视频 RAW 也给出机型（低置信）与 RAW 标识
        return None
    fc = ch.file.get(file_key(draft_id, str(m.get("id") or "")))
    pc = ch.preset.get(str(p.get("signature") or "")) if p.get("kind") == "video" and p.get("signature") else None
    return mp.resolve(p, fc, pc)


def _effective_with(draft: dict[str, Any], ch: Choices) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for m in draft.get("media") or []:
        if isinstance(m, dict):
            e = effective(int(draft["id"]), m, ch)
            if e is not None:
                out[str(m.get("id"))] = e
    return out


async def effective_for(eid: int, draft: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """成片组用：这条草稿每个素材「人工 > 记忆 > 自动」合并后的识别结果（还没识别 / 识别失败的不在里面）。"""
    return _effective_with(draft, await load_choices(eid))


async def effective_many(eid: int, drafts: Sequence[dict[str, Any]]) -> dict[int, dict[str, dict[str, Any]]]:
    """同 effective_for，一次给一批草稿（内容中心列表用·人工选择与记忆只读一次）。{草稿号: {素材 id: 合并结果}}。"""
    ch = await load_choices(eid)
    return {int(d["id"]): _effective_with(d, ch) for d in drafts if isinstance(d, dict) and d.get("id") is not None}


async def save_choice(eid: int, draft: dict[str, Any], media_id: str, raw: dict[str, Any], *, remember: bool,
                      by: str, by_name: str) -> None:
    """存人工点选：这一个素材的选择 + （remember 且是视频）同机型同设置的企业级记忆。值不认识 → ValueError。"""
    m = next((x for x in draft.get("media") or [] if isinstance(x, dict) and str(x.get("id")) == media_id), None)
    if m is None:
        raise KeyError(media_id)
    sets, resets = mp.norm_choice(raw)
    ch = await load_choices(eid)
    fk = file_key(int(draft["id"]), media_id)
    cur = {k: v for k, v in (ch.file.get(fk) or {}).items() if k not in resets}
    cur.update(sets)
    label = str(m.get("label") or "")[:120]
    if cur:
        await _backend.set_choice(eid, "file", fk, cur, label, by, by_name)
    elif fk in ch.file:
        await _backend.delete_choice(eid, "file", fk)
    p = _probe_of(m)
    if not remember or not p or not p.get("ok") or p.get("kind") != "video" or not p.get("signature"):
        return
    sig = str(p["signature"])
    pre = {k: v for k, v in (ch.preset.get(sig) or {}).items() if k not in resets}
    pre.update(sets)
    if pre:
        await _backend.set_choice(eid, "preset", sig, pre, mp.settings_label(p), by, by_name)
    elif sig in ch.preset:
        await _backend.delete_choice(eid, "preset", sig)


# ── 素材库查询 ──────────────────────────────────────────────────────────
def thumb_url(draft_id: int, media_id: str) -> str:
    return f"/api/content/drafts/{int(draft_id)}/media/{media_id}/thumb"


def _local_date(iso: Any) -> str:
    try:
        dt = datetime.fromisoformat(str(iso))
    except ValueError:
        return ""
    if dt.tzinfo is not None:
        dt = dt.astimezone()
    return dt.date().isoformat()


def item_view(d: dict[str, Any], m: dict[str, Any], ch: Choices, marks: Any = None) -> dict[str, Any]:
    """一条素材 → 素材库格子要的形状（不露存储路径·缩略图给带鉴权的读取地址）。marks = media_organize.Marks（人的判断）。"""
    from poc_pharma.shared import media_organize as mo
    did, mid = int(d["id"]), str(m.get("id") or "")
    p = _probe_of(m)
    state = "pending" if p is None or int(p.get("v") or 0) < mp.PROBE_VERSION else "ok" if p.get("ok") else "failed"
    if state == "failed" and p is not None and int(p.get("tries") or 0) < MAX_TRIES:
        state = "retrying"   # 还会自动再试
    eff = effective(did, m, ch) if state != "pending" else None
    kind = str(m.get("kind") or "")
    # 需要转码的素材按识别出的类别分组（视频 RAW 进帧率「未知」·照片 RAW 进「照片」）；类型筛选仍是「需要转码」
    mkind = str((p or {}).get("kind") or "") if kind == "transcode" else kind
    mkind = mkind if mkind in ("video", "image", "audio") else ("video" if kind == "transcode" else kind)
    shot = (p or {}).get("shot") or {}
    date, date_src = (str(shot.get("date") or ""), "shot") if shot.get("date") else (_local_date(m.get("added_at")),
                                                                                      "upload")
    cam = (eff or {}).get("camera") or {}
    col = (eff or {}).get("color") or {}
    fps_l = (eff or {}).get("fps_label") or ""
    fkey = fps_l if mkind == "video" and fps_l else ("" if mkind == "video" else mkind)
    keys = {"date": date, "camera": f"{cam.get('brand') or ''}|{cam.get('model') or ''}" if cam.get("brand") else "",
            "draft": str(did), "orientation": str(((eff or {}).get("orientation") or {}).get("value") or ""),
            "color": str(col.get("value") or "") if mkind == "video" else "", "fps": fkey, "kind": kind}
    tc_raw = m.get("transcode")
    tc: dict[str, Any] = tc_raw if isinstance(tc_raw, dict) else {}
    return {
        "draft_id": did, "draft_title": str(d.get("title") or ""), "draft_status": str(d.get("status") or ""),
        "media_id": mid, "kind": kind, "label": cs.safe_label(m.get("label")), "size": m.get("size"),
        "fmt_label": str(m.get("fmt_label") or "")[:40], "transcode": str(tc.get("label") or "")[:60] if kind == "transcode" else "",
        "dur": m.get("dur"), "w": m.get("w"), "h": m.get("h"), "added_at": m.get("added_at"),
        "thumb_url": thumb_url(did, mid) if m.get("thumb") and _THUMB.match(str(m.get("thumb"))) else None,
        "state": state, "error": str((p or {}).get("error") or "") if state in ("failed", "retrying") else "",
        "eff": eff, "date": date, "date_source": date_src, "keys": keys,
        "can_remember": bool(p and p.get("ok") and p.get("kind") == "video" and p.get("signature")),
        "sift": mo.summary(did, m, marks if marks is not None else mo.Marks([])),
        "proxy": _proxy_view(int(d.get("eid") or 0), did, mid, m) if kind == "video" else None,
    }


def _proxy_view(eid: int, did: int, mid: str, m: dict[str, Any]) -> dict[str, Any] | None:
    """代理文件状态（素材库格子 / 详情）：没有要代理的 → None；生成好了带播放地址（带鉴权·终版不走它）。"""
    from poc_pharma.shared import media_proxy
    st = media_proxy.state_of(eid, did, m) if eid else {"state": "none"}
    if st["state"] == "none":
        return None
    return {**st, "url": f"/api/content/drafts/{int(did)}/media/{mid}/proxy" if st["state"] == "ready" else None}


def _group_label(axis: str, key: str, it: dict[str, Any]) -> str:
    eff = it.get("eff") or {}
    if axis == "date":
        return key or UNKNOWN_DATE
    if axis == "camera":
        cam = eff.get("camera") or {}
        return " ".join(x for x in (cam.get("brand_label"), cam.get("model_label") or cam.get("model")) if x) \
            or UNKNOWN_CAMERA
    if axis == "draft":
        return it.get("draft_title") or "未命名内容"
    if axis == "orientation":
        return ORI_LABELS.get(key, key)
    if axis == "color":
        return mp.color_label(key) if key else "—"
    if axis == "fps":
        if key in NO_FPS:
            return NO_FPS[key]
        try:
            return f"{key}fps" + ("（高帧率）" if float(key) >= mp.HIGH_FPS else "")
        except ValueError:
            return key
    if axis == "kind":
        return KIND_LABELS.get(key, key)
    return key


_COLOR_ORDER = {"unknown": 0, "log": 1, "hdr": 2, "sdr": 3}


def _group_sort(axis: str, groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if axis == "date":   # 新→旧，「拍摄日期未知」放最后
        return sorted(groups, key=lambda g: (g["key"] != "", g["key"]), reverse=True)
    if axis == "orientation":
        order = {"portrait": 0, "landscape": 1, "square": 2, "": 3}
        return sorted(groups, key=lambda g: order.get(g["key"], 4))
    if axis == "color":
        return sorted(groups, key=lambda g: (_COLOR_ORDER.get(mp.color_family(g["key"]) if g["key"] else "sdr", 5),
                                             -g["n"]))
    if axis == "fps":
        def _fv(k: str) -> float:
            try:
                return -float(k)
            except ValueError:
                return 1e9
        return sorted(groups, key=lambda g: _fv(g["key"]))
    if axis == "draft":
        return groups   # 草稿按最近更新（取数时已排好）
    return sorted(groups, key=lambda g: (g["key"] == "", -g["n"]))


AXIS_KEYS: tuple[str, ...] = ("date", "camera", "draft", "orientation", "color", "fps")


SEARCH_MODES: tuple[str, ...] = ("all", "visual", "speech")


async def library(eid: int, *, owners: list[str] | None, group: str = "date", filters: dict[str, str] | None = None,
                  only_pending: bool = False, draft_id: int | None = None, limit: int = 600, waste: bool = False,
                  dup: bool = False, tag: str | None = None, speech: bool = False, q: str = "",
                  mode: str = "all") -> dict[str, Any]:
    """素材库：可见草稿里的全部素材 → 按 group 分组（日期/机型/项目/横竖/色彩/帧率）+ 各轴筛选项（带数量）。owners=None = 全
    企业（老板/经理）；员工传自己的归属键（空 = 什么都看不到）。素材整理：waste=只看废片（整段是废片或有废镜头）；dup=
    只看有重复的（同时返回分组 dup_groups）；tag=画面标签；speech=只看有讲话的；q + mode（all / visual 画面 / speech
    讲话）= 搜索（每条带命中 hits：标签 / 描述 / 讲话时间点）。"""
    from poc_pharma.shared import media_organize as mo
    if group not in AXIS_KEYS:
        group = "date"
    mode = mode if mode in SEARCH_MODES else "all"
    q = str(q or "").strip()[:60]
    if owners is not None and not owners:
        return {"items": [], "groups": [], "facets": {}, "total": 0, "pending": 0, "group": group, "truncated": False,
                "sift": {"waste": 0, "dup_groups": 0, "speech": 0, "pending": 0}, "dup_groups": []}
    drafts = await _backend.drafts(int(eid), owners, draft_id, LIBRARY_DRAFTS)
    ch = await load_choices(eid)
    marks = await mo.load_marks(eid)
    items: list[dict[str, Any]] = []
    raw: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    for d in drafts:
        for m in d.get("media") or []:
            if isinstance(m, dict) and m.get("id"):
                items.append(item_view(d, m, ch, marks))
                raw[mo.unit_key(int(d["id"]), str(m["id"]))] = (d, m)
    pending = sum(1 for it in items if it["state"] in ("pending", "retrying"))
    flt = {k: v for k, v in (filters or {}).items() if k in AXIS_KEYS + ("kind",) and v is not None}
    # 去重分组：在「这个人看得到的全部素材」里算（员工只在自己的草稿里互相比）
    groups_dup = mo.dup_groups(mo.build_units(list(raw.values()), marks), marks)
    dix = mo.dup_index(groups_dup)
    for it in items:
        it["sift"]["dup"] = dix.get(mo.unit_key(it["draft_id"], it["media_id"]))
    # 搜索：画面（标签同义词 + 描述）/ 讲话（转写全文·命中带时间点）
    if q:
        sp: dict[str, list[dict[str, Any]]] = {}
        if mode in ("all", "speech"):
            try:
                rows = await mo._backend.search_transcripts(int(eid), sorted({int(d["id"]) for d in drafts}), q, 400)
            except Exception:  # noqa: BLE001 转写表读不到：讲话检索当没命中
                rows = []
            for r in rows:
                k = mo.unit_key(int(r["draft_id"]), str(r["media_id"]))
                dm = raw.get(k)
                if dm is not None and str(dm[1].get("sha256") or "") == str(r.get("sha256") or ""):
                    sp[k] = mo.speech_hits(list(r.get("segs") or []), q)
        for it in items:
            k = mo.unit_key(it["draft_id"], it["media_id"])
            hits: list[dict[str, Any]] = []
            if mode in ("all", "visual"):
                hits += mo.visual_hits(raw[k][1], q)
            hits += sp.get(k) or []
            it["hits"] = hits

    def _is_waste(it: dict[str, Any]) -> bool:
        sf = it.get("sift") or {}
        return bool(sf.get("waste") or sf.get("bad_shots"))

    def _ok(it: dict[str, Any], skip: str = "") -> bool:
        if only_pending and not ((it.get("eff") or {}).get("needs_confirm") or it["state"] != "ok"):
            return False
        sf = it.get("sift") or {}
        if waste and not _is_waste(it):
            return False
        if dup and not sf.get("dup"):
            return False
        if speech and not sf.get("speech"):
            return False
        if tag and skip != "tag" and tag not in (sf.get("tags") or []):
            return False
        if q and not it.get("hits"):
            return False
        return all(it["keys"].get(k) == v for k, v in flt.items() if k != skip)

    shown = [it for it in items if _ok(it)]
    shown.sort(key=lambda it: (it["date"] or "", str(it.get("added_at") or "")), reverse=True)
    if q:                                           # 有搜索：标签命中（高置信）> 描述 > 讲话，再按日期
        shown.sort(key=lambda it: -max((2 if h["type"] == "tag" and h.get("conf") == "high" else 1)
                                       for h in it.get("hits") or [{"type": ""}]))
    truncated = len(shown) > limit
    shown = shown[:limit]
    facets: dict[str, list[dict[str, Any]]] = {}
    tcount: dict[str, int] = {}
    for it in items:
        if _ok(it, skip="tag"):
            for k in (it.get("sift") or {}).get("tags") or []:
                tcount[k] = tcount.get(k, 0) + 1
    facets["tag"] = [{"key": k, "label": mt_label(k), "n": tcount[k]} for k in sorted(tcount, key=lambda x: -tcount[x])]
    for axis in AXIS_KEYS + ("kind",):
        cnt: dict[str, dict[str, Any]] = {}
        for it in items:
            if not _ok(it, skip=axis):
                continue
            k = it["keys"].get(axis, "")
            if k not in cnt:
                cnt[k] = {"key": k, "label": _group_label(axis, k, it), "n": 0}
            cnt[k]["n"] += 1
        facets[axis] = _group_sort(axis, list(cnt.values()))
    gmap: dict[str, dict[str, Any]] = {}
    for it in shown:
        k = it["keys"].get(group, "")
        if k not in gmap:
            gmap[k] = {"key": k, "label": _group_label(group, k, it), "n": 0}
        gmap[k]["n"] += 1
    groups = _group_sort(group, list(gmap.values()))
    shown_keys = {mo.unit_key(it["draft_id"], it["media_id"]) for it in shown}
    return {"items": shown, "groups": groups, "facets": facets, "total": len(items), "pending": pending,
            "group": group, "truncated": truncated,
            "confirm": sum(1 for it in items if (it.get("eff") or {}).get("needs_confirm")),
            "sift": {"waste": sum(1 for it in items if _is_waste(it)), "dup_groups": len(groups_dup),
                     "speech": sum(1 for it in items if (it.get("sift") or {}).get("speech")),
                     "pending": sum(1 for it in items if (it.get("sift") or {}).get("state") == "pending")},
            "dup_groups": [g for g in groups_dup if any(mo.unit_key(int(x["draft_id"]), str(x["media_id"])) in shown_keys
                                                        for x in g["members"])][:100] if dup else []}


def mt_label(key: str) -> str:
    from poc_pharma.shared import media_tags
    return media_tags.TAG_LABELS.get(key, key)


async def presets(eid: int) -> list[dict[str, Any]]:
    rows = await _backend.choices(int(eid), "preset")
    return [{"key": str(r.get("key")), "label": str(r.get("label") or ""), "choice": r.get("choice") or {},
             "set_by_name": str(r.get("set_by_name") or ""), "set_by": str(r.get("set_by") or ""),
             "updated_at": cs.ts(r.get("updated_at"))} for r in rows]
