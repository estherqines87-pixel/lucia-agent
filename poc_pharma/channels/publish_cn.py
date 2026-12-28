"""国内平台自动发布的公共件（B站 / 快手 / 微信公众号 / 企业微信客户朋友圈）。

只放几家都要用、又和平台无关的小件：
- 结果形状（与 publish_meta / publish_tiktok 同形：{ok, post_id, link, at, note?} / {ok:False, manual:True, …} / {ok:False, error, …}）；
- 幂等键（publish_meta.platform_fingerprint：只取这个平台会露出的内容 + 本平台自己的选项）与「已发出」记录；
- 封面：成片有封面就用成片封面，没有就用 ffmpeg 取视频第一帧；统一转成平台收的 JPEG（转出来的文件登记进草稿·签名地址/读取端点只认登记过的）；
- 按块读文件（分片上传用·不把整段视频读进内存）。
不碰成片/素材识别代码（只读草稿里已登记的成片与封面）。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from poc_pharma.channels import base, diagnose
from poc_pharma.channels import publish_meta as pm
from poc_pharma.shared import content_store as cs

DONE_TTL = 90 * 86400


def now_iso() -> str:
    from datetime import UTC, datetime
    return datetime.now(UTC).isoformat(timespec="seconds")


def manual(platform: str, kind: str, note: str = "") -> dict[str, Any]:
    r = pm._result_manual(platform, kind)
    return {**r, **({"note": note} if note else {})}


def fail(diag: dict[str, Any], note: str = "") -> dict[str, Any]:
    r = pm._result_fail(diag)
    return {**r, **({"note": note} if note else {})}


def run_key(prefix: str, platform: str, draft: dict[str, Any]) -> str:
    return f"{prefix}:{int(draft['eid'])}:{int(draft['id'])}:{pm.platform_fingerprint(draft, platform)[:24]}"


async def done_record(key: str) -> dict[str, Any] | None:
    try:
        raw = await base.kv_get(f"{key}:done")
        rec = json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001
        return None
    return rec if isinstance(rec, dict) else None


async def save_done(key: str, rec: dict[str, Any]) -> None:
    await base.kv_set(f"{key}:done", json.dumps(rec, ensure_ascii=False), DONE_TTL)


def log(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass


# ── 文件 ──────────────────────────────────────────────────────────────────
def read_slice(path: Path, offset: int, length: int) -> bytes:
    with path.open("rb") as fh:
        fh.seek(offset)
        return fh.read(length)


async def file_chunks(path: Path, size: int = 1024 * 1024) -> AsyncIterator[bytes]:
    with path.open("rb") as fh:
        while True:
            chunk = await asyncio.to_thread(fh.read, size)
            if not chunk:
                break
            yield chunk


async def register_pub_file(draft: dict[str, Any], name: str) -> None:
    """自动发布前转出来的文件登记进草稿（results.pub_files），读取端点才认它。"""
    eid, did = int(draft["eid"]), int(draft["id"])
    cur = await cs._backend.get(eid, did)
    have = list(((cur or {}).get("results") or {}).get("pub_files") or [])
    if name not in have:
        await cs.merge_results(eid, did, {"pub_files": [*have, name][-60:]})


def _extract_frame_sync(video: Path, dest: Path) -> bool:
    """ffmpeg 取第一帧（0.5 秒处·避开黑场）→ JPEG。没装 ffmpeg / 失败 → False。"""
    ff = shutil.which("ffmpeg")
    if not ff:
        return False
    from poc_pharma.shared import media_subprocess as msp
    try:
        r = msp.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-ss", "0.5", "-i", str(video),
                     "-frames:v", "1", "-q:v", "3", str(dest)], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and dest.is_file() and dest.stat().st_size > 0


def _to_jpeg_sync(src: Path, dest: Path, max_bytes: int, max_side: int = 1920) -> bool:
    """转成 JPEG（转正方向·去透明白底·长边 ≤max_side·压到 max_bytes 内）。从像素重建——原图的 EXIF / GPS / XMP / 注释不跟过来，
    只带回色彩配置。"""
    from PIL import Image

    from poc_pharma.shared import image_privacy as ip
    try:
        with Image.open(src) as im:
            icc = ip.icc_of(im)
            img = ip.rebuild(im, flatten=True)
    except Exception:  # noqa: BLE001 - 坏图
        return False
    w, h = img.size
    scale = min(1.0, max_side / max(w, h))
    if scale < 1.0:
        img = img.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.LANCZOS)
    if not ip.save_jpeg(img, dest, quality=90, max_bytes=max_bytes, icc=icc):
        dest.unlink(missing_ok=True)
        return False
    return True


async def cover_jpeg(draft: dict[str, Any], video: Path, tag: str, *, max_bytes: int,
                     min_size: tuple[int, int] = (0, 0)) -> Path | None:
    """这条要发的视频的封面（JPEG·不超过 max_bytes）：成片封面优先，没有就取视频一帧。拿不到 / 小于 min_size → None。"""
    eid, did = int(draft["eid"]), int(draft["id"])
    v = draft.get("video") or {}
    src: Path | None = None
    if draft.get("kind") == "video" and v.get("cover"):
        src = cs.safe_file(eid, did, str(v["cover"]).rsplit("/", 1)[-1], draft)
    digest = hashlib.sha256(f"{video.name}:{tag}".encode()).hexdigest()[:10]
    if src is None:
        frame = video.parent / f"pub_{digest}_{tag}f.jpg"
        if not frame.is_file() and not await asyncio.to_thread(_extract_frame_sync, video, frame):
            return None
        await register_pub_file(draft, frame.name)
        src = frame
    dest = video.parent / f"pub_{digest}_{tag}c.jpg"
    if not await asyncio.to_thread(_to_jpeg_sync, src, dest, max_bytes):
        return None
    try:
        from PIL import Image
        with Image.open(dest) as im:
            w, h = im.size
    except Exception:  # noqa: BLE001
        return None
    if w < min_size[0] or h < min_size[1]:
        return None
    await register_pub_file(draft, dest.name)
    return dest


def rule_gate(platform: str, draft: dict[str, Any], items: list[dict[str, Any]]) -> None:
    """发布前按规则表自查（文件大小/格式按真实文件）：第一条没满足的官方硬性要求 → PublishFailedError（不调平台）。"""
    pm._rule_gate(platform, draft, items)


def gate_fail(platform: str, step: str, kind: str, note: str = "") -> pm.PublishFailedError:
    d = dict(diagnose.publish_diagnose(platform, step, reason=kind))
    if note:
        d["note"] = note
    return pm.PublishFailedError(d)
