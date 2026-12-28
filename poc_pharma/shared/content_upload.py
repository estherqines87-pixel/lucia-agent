"""内容中心素材进来（专业视频全做）：大文件三条路 + 入库判型。

各种相机/视频机的各种格式、各种 bit、各种码率都要支持，8K RAW 也要能处理——「全做」。相机素材 1 分钟就可能几个 GB，8K
RAW 每分钟 18~50GB；远程访问经 Cloudflare 隧道，单个请求最多 100MB。所以：

1. **网页分片断点续传**（自定协议·tus 风格）：建上传 → 按片号传（每片 ≤ 90MB·乱序/并行/重传都行）→ 传完带整文件 sha256
   收尾 → 后台核对 + 入库，前端轮询。临时片放持久卷 content/_uploads/（不放 72 小时自动清的输出目录），拼完原子改名落位；
   断网/关页面后 72 小时内（CONTENT_UPLOAD_TTL_H）选同一个文件接着传；失败的当场删数据，过期的定时清。
2. **桌面端直读本地文件/文件夹**：Electron 主进程只读用户在系统对话框里选中的文件（界面拿不到也给不了任意路径），
   读出来的片仍走第 1 条同一个协议——服务端不区分来源，只记 source。
3. **服务器 / NAS 文件夹导入**：宿主把素材目录只读挂到容器 /import（装机 .env 配 LUCIA_IMPORT_DIR 才开），
   只许选这个目录里的文件（解析真实路径后必须仍在目录内：防 ../ 穿越与符号链接逃逸），后台拷进素材卷再入库。

上限不再写死 300MB：单文件按类型（env 可调·默认视频 512GB）+ **按本机剩余磁盘**（留 CONTENT_DISK_RESERVE_GB/PCT 余量·
扣掉进行中上传的预占）+ 可选的企业素材配额（CONTENT_QUOTA_GB·默认不限）；超了说人话。

入库（三条路与旧的单请求上传共用 finish_item）：按文件头判型（media_sniff）→
- 普通图片：成片能直接开的照原样；AVIF/JXL/TIFF/PSD/EXR/DPX 与**照片 RAW**（LibRaw）冲一张 JPEG 给成片/发布用，原文件保留可下载；
- 音视频：ffprobe 实测——有解码器 = 可用；没有（ProRes RAW/BRAW/X-OCN/APV…）或全景原片/视频 RAW → **收下、标「需要转码」
  **，附按格式写的具体做法。**绝不直接拒收专业格式**；只拒根本不是素材的文件。后半：本机判「需要转码」的 ProRes RAW /
  APV / 读不出的编码，渲染容器在时**再问渲染容器里的 ffprobe**——它能解就改成「可用」（条目记 engine=render·codec=编码
  名：成片 / 代理只在渲染容器里做）。ProRes RAW 另有开关PRORES_RAW_DECODE（默认 1·晚改口「要开放·前提是法律条文要弄好」
  ·商标说明在系统页「视频引擎」）：设 0 时照旧「需要转码」+ 做法；APV 默认放行。
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import threading
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from poc_pharma.shared import content_jobs as cj
from poc_pharma.shared import content_store as cs
from poc_pharma.shared import media_sniff as ms

_MB = 1024 * 1024
_GB = 1024 * _MB
CHUNK_HARD_MAX = 90 * _MB                       # Cloudflare Free/Pro 单请求 100MB：每片封顶 90MB（留出头部余量）
CHUNK_BYTES = max(5, min(90, int(os.getenv("CONTENT_CHUNK_MB", "32")))) * _MB
UPLOAD_TTL_S = float(os.getenv("CONTENT_UPLOAD_TTL_H", "72")) * 3600     # 多久没动静的上传算放弃（周末也接得上）
DONE_KEEP_S = 6 * 3600                          # 已完成/失败的上传记录留多久（给界面轮询到结果）
DISK_RESERVE_GB = float(os.getenv("CONTENT_DISK_RESERVE_GB", "20"))
DISK_RESERVE_PCT = float(os.getenv("CONTENT_DISK_RESERVE_PCT", "5"))
QUOTA_GB = float(os.getenv("CONTENT_QUOTA_GB", "0"))                   # 每家企业素材总量上限（0=不限·只看磁盘）
MAX_SESSIONS = int(os.getenv("CONTENT_UPLOAD_MAX_SESSIONS", "20"))     # 一家企业同时进行中的上传/导入
DERIVE_MAX_SIDE = int(os.getenv("CONTENT_DERIVE_MAX_SIDE", "6144"))    # 冲印出的 JPEG 长边（够 4K 成片取景）
IMPORT_MOUNT = os.getenv("CONTENT_IMPORT_MOUNT", "/import")
IMPORT_LIST_MAX = 2000
PROBE_TIMEOUT_S = 30.0

STATES = ("receiving", "processing", "done", "failed")
_SID = re.compile(r"^u_[0-9a-f]{24}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SAFE_FP = re.compile(r"[^\w.:\-]")

# 给界面的固定文字（中文原文·英/马译文在前端词典·test_v1020_upload 锁）
MSG: dict[str, str] = {
    "not_media": "只支持图片、视频、音频文件",
    "bad_size": "文件大小不对，请重新选择文件",
    "too_big": "文件太大了，超过了这类素材的上限",
    "single_too_big": "文件太大，请刷新页面后再传（新版页面会自动分片上传大文件）",
    "too_many": "素材太多了，一条最多 30 个",
    "too_many_sessions": "同时进行的上传太多了，请等前面的传完再加",
    "no_session": "这次上传已经过期或被取消了，请重新选择文件",
    "not_receiving": "这次上传已经在处理或已结束",
    "bad_index": "分片编号不对",
    "chunk_short": "这一片没传完整，请重试",
    "chunk_long": "这一片比约定的大，已丢弃",
    "chunk_bad_sha": "这一片在传输中损坏了，请重试",
    "bad_sha": "文件校验值格式不对",
    "sha_mismatch": "文件校验不一致（传输中可能出错了），请重新上传",
    "first_chunk": "第一片还没传上来，请稍后再试",
    "process_failed": "素材处理没成功，请重新上传",
    "draft_gone": "这条内容已经删除了",
    "interrupted": "上传处理被系统重启打断了，请重新上传",
    "import_off": "服务器文件夹导入没有开启",
    "import_outside": "只能选择导入目录里的文件",
    "import_missing": "导入目录里找不到这个文件",
    "import_not_file": "只能导入文件，不能导入文件夹或链接",
    "import_changed": "导入时文件还在变化，请等拷贝完成后再导入",
    "import_empty": "请先选择要导入的文件",
    "disk_unknown": "素材存储暂时不可用，请联系管理员检查服务器存储",
}
# 带数字/大小的句型（前端词典按句型代入·{a}{b}=大小文字·{n}=数字）
TPL_DISK = "服务器存储空间不够了：还能放约 {a}，这个文件有 {b}。请删掉不用的素材，或请管理员扩容"
TPL_QUOTA = "本企业的素材空间不够了：还能放约 {a}，这个文件有 {b}。请删掉不用的素材，或请管理员调高素材空间"
TPL_MISSING = "还有 {n} 片没传完"


class StorageFullError(cs.ContentError):
    status = 507


class UploadGoneError(cs.ContentError):
    status = 404


class UploadStateError(cs.ContentError):
    status = 409


class ChunkIntegrityError(cs.ContentError):
    """这一片不完整/多了/校验不对：前端自动重传这一片（422=可重试）。"""
    status = 422


def _human(n: float) -> str:
    """给人看的大小（整数不带 .0·≥1TB 用 TB·与前端 fmtSize 同口径）。"""
    n = max(0.0, float(n))

    def _num(x: float) -> str:
        return str(round(x)) if abs(x - round(x)) < 0.05 else f"{x:.1f}"

    if n >= 1024 * _GB:
        return f"{_num(n / (1024 * _GB))} TB"
    if n >= _GB:
        return f"{_num(n / _GB)} GB"
    return f"{n / _MB:.0f} MB"


def _now_iso() -> str:
    return cj._now()


# ── 上限 ────────────────────────────────────────────────────────────────
def limit_for(det: dict[str, Any]) -> int:
    """单文件上限（按判出的类型·env 可调）。照片 RAW 单独一档，视频 RAW 与视频同档。"""
    fam = str(det.get("family") or "")
    if fam == "photo_raw":
        return cj.MAX_RAW_PHOTO_BYTES
    if fam == "raster":
        return cj.MAX_IMAGE_BYTES
    if fam == "audio":
        return cj.MAX_AUDIO_BYTES
    return cj.MAX_VIDEO_BYTES


def max_file_bytes() -> int:
    return max(cj.MAX_IMAGE_BYTES, cj.MAX_RAW_PHOTO_BYTES, cj.MAX_VIDEO_BYTES, cj.MAX_AUDIO_BYTES)


# ── 会话目录 ────────────────────────────────────────────────────────────
def sessions_root() -> Path:
    """content/_uploads（与素材同一个持久卷 → 拼完 os.replace 原子落位、不用再拷一遍）。"""
    return cs.content_root() / "_uploads"


def _sdir(eid: int, sid: str) -> Path:
    if not _SID.match(sid or ""):
        raise UploadGoneError(MSG["no_session"])
    return sessions_root() / str(int(eid)) / sid


def _read_meta(d: Path) -> dict[str, Any] | None:
    try:
        m = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        return m if isinstance(m, dict) else None
    except (OSError, ValueError):
        return None


def _write_meta(d: Path, meta: dict[str, Any]) -> None:
    meta["updated_at"] = time.time()
    tmp = d / f".meta.{secrets.token_hex(4)}.tmp"
    tmp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, d / "meta.json")


_LOCKS: dict[str, asyncio.Lock] = {}
_TASKS: dict[str, asyncio.Task[Any]] = {}       # 本进程里正在跑的后台处理/导入（sid → 任务）
_CANCEL: dict[str, threading.Event] = {}         # 导入拷贝的叫停信号（删除上传时置位）
_PROGRESS: dict[str, int] = {}                   # 后台核对/拷贝进度（字节）
_PROC_SEM = asyncio.Semaphore(2)                 # 同时核对入库几条（整文件 sha256 是纯读盘）
_COPY_SEM = asyncio.Semaphore(2)                 # 同时从服务器文件夹拷几条
_DERIVE_SEM = asyncio.Semaphore(1)               # 同时冲印几张 RAW（LibRaw 一张大图要几百 MB 内存）


def _lock(sid: str) -> asyncio.Lock:
    lk = _LOCKS.get(sid)
    if lk is None:
        lk = _LOCKS[sid] = asyncio.Lock()
    return lk


def _chunk_len(meta: dict[str, Any], index: int) -> int:
    size, cs_ = int(meta["size"]), int(meta["chunk_size"])
    return min(cs_, size - index * cs_)


def _received(d: Path) -> list[int]:
    try:
        return sorted(int(p.name) for p in (d / "chunks").iterdir() if p.name.isdigit())
    except OSError:
        return []


def _ranges(idx: list[int]) -> list[list[int]]:
    out: list[list[int]] = []
    for i in idx:
        if out and out[-1][1] == i - 1:
            out[-1][1] = i
        else:
            out.append([i, i])
    return out


def _activity(d: Path, meta: dict[str, Any]) -> float:
    t = float(meta.get("updated_at") or 0)
    with contextlib.suppress(OSError):
        t = max(t, (d / "chunks").stat().st_mtime)
    with contextlib.suppress(OSError):
        t = max(t, (d / "data.part").stat().st_mtime)
    return t


class ScanBlockedError(cs.ContentError):
    """查毒拦下（422·message 是拦下时告诉上传人的那句话）。"""
    status = 422


def _scan_view(scan: dict[str, Any]) -> dict[str, Any]:
    """界面要的那几项（不含指纹 / 记录号以外的内部字段）。"""
    return {"state": scan.get("state"), "label": scan.get("label"), "blocked": bool(scan.get("blocked")),
            "safe": bool(scan.get("safe")), "findings": list(scan.get("findings") or [])}


async def _scan_path(eid: int, uid: Any, name: str, path: Path) -> dict[str, Any]:
    """素材入库（判型 / 冲印 / 探测）之前先查毒——与其它上传入口同一口径（universal_reader.scan_first·按落盘路径扫·指纹与结构
    检查在线程里）。没配引擎 = 「未启用查毒」照原样入库；拦下 → 调用方删文件、不入库。永不抛。"""
    from poc_pharma.shared import universal_reader
    return await universal_reader.scan_first(name or path.name, path=str(path), source="content",
                                             enterprise_id=eid, user_id=uid)


def view(meta: dict[str, Any], d: Path | None = None) -> dict[str, Any]:
    """一次上传给界面的样子（不含任何服务器路径）。"""
    sid = str(meta.get("id"))
    got = _received(d) if d is not None and meta.get("source") != "import" else []
    size, csz = int(meta.get("size") or 0), int(meta.get("chunk_size") or CHUNK_BYTES)
    rb = sum(min(csz, size - i * csz) for i in got) if meta.get("source") != "import" else _PROGRESS.get(sid, 0)
    st = str(meta.get("state") or "receiving")
    if st in ("done",):
        rb = size
    exp = (_activity(d, meta) if d is not None else float(meta.get("updated_at") or 0)) + UPLOAD_TTL_S
    return {"id": sid, "label": meta.get("label") or "", "size": size, "chunk_size": csz,
            "n_chunks": int(meta.get("n_chunks") or 0), "received_ranges": _ranges(got), "received_bytes": rb,
            "state": st, "error": meta.get("error") or "", "media_id": meta.get("media_id") or "",
            "source": meta.get("source") or "web", "fp": meta.get("fp") or "",
            "progress": _PROGRESS.get(sid, 0) if st == "processing" else (rb if st == "receiving" else size),
            "kind": (meta.get("det") or {}).get("kind") or "", "fmt_label": (meta.get("det") or {}).get("fmt_label") or "",
            "created_at": meta.get("created_at"), "expires_at": int(exp) if st == "receiving" else None,
            **({"scan": meta["scan"]} if isinstance(meta.get("scan"), dict) else {})}


def _iter_sessions(eid: int | None = None) -> list[tuple[Path, dict[str, Any]]]:
    out: list[tuple[Path, dict[str, Any]]] = []
    try:
        root = sessions_root()
    except cs.ContentError:
        return out
    try:
        edirs = [root / str(int(eid))] if eid is not None else [p for p in root.iterdir() if p.name.isdigit()]
    except OSError:
        return out
    for ed in edirs:
        try:
            subs = [p for p in ed.iterdir() if _SID.match(p.name) and p.is_dir() and not p.is_symlink()]
        except OSError:
            continue
        for sd in subs:
            m = _read_meta(sd)
            if m is not None:
                out.append((sd, m))
    return out


def _fail(d: Path, meta: dict[str, Any], msg: str) -> dict[str, Any]:
    """失败：数据当场删（不占盘），只留一条记录给界面看原因（DONE_KEEP_S 后清）。"""
    shutil.rmtree(d / "chunks", ignore_errors=True)
    (d / "data.part").unlink(missing_ok=True)
    meta.update(state="failed", error=msg)
    with contextlib.suppress(OSError):
        _write_meta(d, meta)
    _PROGRESS.pop(str(meta.get("id")), None)
    return meta


# ── 磁盘 / 配额 ─────────────────────────────────────────────────────────
def _pending_reserved() -> int:
    """进行中的上传/导入还没写下来的字节（预占：两个人同时传 100GB 不会都以为空间够）。"""
    n = 0
    for d, m in _iter_sessions():
        if m.get("state") not in ("receiving", "processing"):
            continue
        try:
            st = (d / "data.part").stat()
            have = int(getattr(st, "st_blocks", 0)) * 512 or st.st_size
        except OSError:
            have = 0
        n += max(0, int(m.get("size") or 0) - have)
    return n


_DU_CACHE: dict[int, tuple[float, int]] = {}


def _ent_used(eid: int) -> int:
    hit = _DU_CACHE.get(int(eid))
    if hit and time.monotonic() - hit[0] < 60:
        return hit[1]
    total = 0
    with contextlib.suppress(OSError, cs.ContentError):
        for dp, _dirs, files in os.walk(cs.content_root() / str(int(eid))):
            for f in files:
                with contextlib.suppress(OSError):
                    total += os.lstat(os.path.join(dp, f)).st_size
    for _d, m in _iter_sessions(eid):
        if m.get("state") in ("receiving", "processing"):
            total += int(m.get("size") or 0)
    _DU_CACHE[int(eid)] = (time.monotonic(), total)
    return total


def disk_status(eid: int | None = None) -> dict[str, Any]:
    """{free, reserve, pending, available, quota, quota_left}（字节）。拿不到磁盘信息 → available=None。"""
    try:
        du = shutil.disk_usage(cs.content_root())
    except (OSError, cs.ContentError):
        return {"free": None, "reserve": None, "pending": 0, "available": None, "quota": 0, "quota_left": None}
    reserve = int(max(DISK_RESERVE_GB * _GB, du.total * DISK_RESERVE_PCT / 100.0))
    pending = _pending_reserved()
    avail = max(0, int(du.free) - reserve - pending)
    quota = int(QUOTA_GB * _GB) if QUOTA_GB > 0 else 0
    left = max(0, quota - _ent_used(eid)) if (quota and eid is not None) else None
    return {"free": int(du.free), "reserve": reserve, "pending": pending, "available": avail, "quota": quota,
            "quota_left": left}


def ensure_room(eid: int, need: int) -> None:
    st = disk_status(eid)
    if st["available"] is None:
        raise StorageFullError(MSG["disk_unknown"])
    if need > st["available"]:
        raise StorageFullError(TPL_DISK.replace("{a}", _human(st["available"])).replace("{b}", _human(need)))
    if st["quota_left"] is not None and need > st["quota_left"]:
        raise StorageFullError(TPL_QUOTA.replace("{a}", _human(st["quota_left"])).replace("{b}", _human(need)))


# ── 探测（ffprobe）/ 冲印（LibRaw）──────────────────────────────────────
_DECODERS: frozenset[str] | None = None
_DECODERS_TRIED = False


def decoders() -> frozenset[str] | None:
    """本机 ffmpeg 带的解码器名（缓存）。ffmpeg 不在 → None（不按解码器判）。"""
    global _DECODERS, _DECODERS_TRIED
    if _DECODERS_TRIED:
        return _DECODERS
    _DECODERS_TRIED = True
    try:
        from poc_pharma.shared import media_subprocess as msp
        out = msp.run(["ffmpeg", "-hide_banner", "-decoders"], capture_output=True, text=True, timeout=20,
                      check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    names: set[str] = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and len(parts[0]) == 6 and parts[0][0] in "VAS":
            names.add(parts[1])
    _DECODERS = frozenset(names) if names else None
    return _DECODERS


_PROBE_ENTRIES = ("format=duration,bit_rate,format_name:stream=index,codec_type,codec_name,codec_tag_string,profile,"
                  "width,height,pix_fmt,r_frame_rate,avg_frame_rate,bit_rate,sample_rate,channels,bits_per_raw_sample,"
                  "color_transfer:stream_disposition=attached_pic")


async def probe_streams(path: Path) -> dict[str, Any] | str | None:
    """ffprobe 流信息（参数数组·不经 shell）。返回 dict / "missing"（没有 ffprobe）/ "timeout" / None（读不出来）。"""
    try:
        from poc_pharma.shared import media_subprocess as msp
        proc = await msp.create_subprocess_exec(
            "ffprobe", "-v", "error", "-show_entries", _PROBE_ENTRIES, "-of", "json", str(path),
            timeout=PROBE_TIMEOUT_S, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return None
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=PROBE_TIMEOUT_S)
    except TimeoutError:
        return "timeout"
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(proc.wait(), timeout=5)
    if proc.returncode != 0:
        return None
    try:
        info = json.loads(out or b"{}")
    except ValueError:
        return None
    return info if isinstance(info, dict) else None


_PRORES_RAW_TAGS = frozenset({"aprn", "aprh"})
# 本机判「需要转码」后值得再问渲染容器的几类（视频 RAW 里只有 ProRes RAW / APV 是 FFmpeg 9 能解的；BRAW / R3D / N-RAW 等不行）
RENDER_RETRY = frozenset({"prores_raw", "apv", "video_codec", "mxf_codec"})


async def probe_streams_remote(path: Path) -> dict[str, Any] | None:
    """同 probe_streams，在渲染容器里跑 ffprobe（自编 FFmpeg 9.0.2·认得 ProRes RAW / APV）。不在 / 读不出 → None。"""
    from poc_pharma.shared import render_remote as rr
    if not rr.available():
        return None
    try:
        p = await asyncio.to_thread(rr.run, ["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-show_entries",
                                             _PROBE_ENTRIES, "-of", "json", f"file:{path}"], timeout=PROBE_TIMEOUT_S)
    except (rr.RemoteError, subprocess.TimeoutExpired, OSError):
        return None
    if p.returncode != 0:
        return None
    try:
        info = json.loads(p.stdout or b"{}")
    except ValueError:
        return None
    return info if isinstance(info, dict) else None


async def judge_render(det: dict[str, Any], tkey: str, path: Path) -> tuple[str, str, dict[str, Any]] | None:
    """本机判「需要转码」的（RENDER_RETRY 那几类）再问渲染容器：它能解 → ("video", "", 摘要)；ProRes RAW 开关关着 /
    渲染容器不在 / 也解不了 → None（照旧需要转码）。"""
    from poc_pharma.shared import render_remote as rr
    if tkey not in RENDER_RETRY or det.get("transcode") or str(det.get("family")) == "audio" or not rr.available():
        return None
    info = await probe_streams_remote(path)
    c = rr.caps()
    if info is None or c is None:
        return None
    kind, key, summary = judge_av(det, info, c["decoders"], prores_raw_ok=rr.prores_raw_allowed())
    return (kind, key, summary) if kind == "video" else None


def judge_av(det: dict[str, Any], info: dict[str, Any] | str | None,
             decs: frozenset[str] | None, *, prores_raw_ok: bool = False) -> tuple[str, str, dict[str, Any]]:
    """音视频能不能直接用。返回 (kind, 转码说明键或 "", 摘要)。kind=video/audio/transcode。prores_raw_ok = ：ProRes RAW 放不
    放行（只在渲染容器的判型里、PRORES_RAW_DECODE=1 时为真·且解码器真在）。"""
    family, ext = str(det.get("family")), str(det.get("ext"))
    if det.get("transcode"):
        return "transcode", str(det["transcode"]), {}
    if isinstance(info, str):                    # 本机没有 ffprobe / 读超时：按文件头放行（与旧版一致·不误判成要转码）
        return ("audio" if family == "audio" else "video"), "", {}
    if info is None:
        return "transcode", ("audio" if family == "audio" else ("mxf_codec" if ext == "mxf" else "video_codec")), {}
    streams = [s for s in info.get("streams") or [] if isinstance(s, dict)]
    vs = [s for s in streams if s.get("codec_type") == "video"
          and not int(((s.get("disposition") or {}).get("attached_pic")) or 0)]
    aus = [s for s in streams if s.get("codec_type") == "audio"]
    fmt = info.get("format") or {}

    def ok(name: str) -> bool:
        return bool(name) and name not in ("none", "unknown") and (decs is None or name in decs)

    summary: dict[str, Any] = {}
    with contextlib.suppress(TypeError, ValueError):
        summary["duration"] = float(fmt.get("duration") or 0) or None
    if family != "audio" and vs:
        v = vs[0]
        name, tag = str(v.get("codec_name") or ""), str(v.get("codec_tag_string") or "").lower()
        summary.update({k: v.get(k) for k in ("codec_name", "codec_tag_string", "profile", "pix_fmt", "width", "height",
                                               "r_frame_rate", "bits_per_raw_sample", "color_transfer") if v.get(k)})
        if tag in _PRORES_RAW_TAGS or name == "prores_raw":
            if prores_raw_ok and name == "prores_raw" and ok(name):
                return "video", "", summary
            return "transcode", "prores_raw", summary
        if tag.startswith("brw") or (tag.startswith("br") and ext == "braw"):
            return "transcode", "braw", summary
        if tag == "apv1" or name == "apv":
            if not (name == "apv" and ok(name)):
                return "transcode", "apv", summary
        if tag == "craw":
            return "transcode", "crm", summary
        if not ok(name):
            return "transcode", ("mxf_codec" if ext == "mxf" else "video_codec"), summary
        return "video", "", summary
    if aus:
        a = aus[0]
        summary.update({k: a.get(k) for k in ("codec_name", "sample_rate", "channels", "bits_per_raw_sample") if a.get(k)})
        if ok(str(a.get("codec_name") or "")):
            return "audio", "", summary
        return "transcode", "audio", summary
    return "transcode", ("audio" if family == "audio" else ("mxf_codec" if ext == "mxf" else "video_codec")), summary


def _develop(src: Path, ext: str, out: Path) -> tuple[int, int]:
    """照片 RAW / 成片打不开的图片 → 转正后的 JPEG（长边 ≤ DERIVE_MAX_SIDE）。失败抛 ValueError。"""
    from PIL import Image, ImageOps

    from poc_pharma.shared import media_reader as mr
    Image.MAX_IMAGE_PIXELS = mr._MAX_PIXELS
    img: Any = None
    if ext in ms.PHOTO_RAW_EXTS:
        try:
            import rawpy
            with rawpy.imread(str(src)) as r:
                big = int(r.sizes.width) * int(r.sizes.height) > 30_000_000
                rgb = r.postprocess(use_camera_wb=True, half_size=big, no_auto_bright=False, output_bps=8)
                img = Image.fromarray(rgb)
        except Exception:  # noqa: BLE001 LibRaw 还不认的新机型 → 取 RAW 里内嵌的预览 JPEG
            img = None
        if img is None:
            with src.open("rb") as fh:
                raw = fh.read(min(src.stat().st_size, 600 * _MB))
            try:
                img = ImageOps.exif_transpose(mr._embedded_jpeg(raw))
            except Exception as exc:  # noqa: BLE001
                raise ValueError("raw develop failed") from exc
    else:
        try:
            img = mr.open_image(f"x.{ext}", src.read_bytes())
        except Exception as exc:  # noqa: BLE001
            raise ValueError("image decode failed") from exc
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGBA").convert("RGB") if "A" in img.mode or img.mode == "P" else img.convert("RGB")
    if max(img.size) > DERIVE_MAX_SIDE:
        img.thumbnail((DERIVE_MAX_SIDE, DERIVE_MAX_SIDE), Image.Resampling.LANCZOS)
    img.save(out, format="JPEG", quality=92)
    return int(img.size[0]), int(img.size[1])


# ── 入库（单请求上传 / 分片 / 桌面 / 服务器导入共用）───────────────────────
async def finish_item(eid: int, draft: dict[str, Any], path: Path, det: dict[str, Any], *, label: str, sha: str,
                      size: int, source: str) -> dict[str, Any]:
    """草稿目录里已落位的原文件（m_<id>.<ext>）→ 素材条目。判「可用 / 需要转码」，要冲印的冲一张 JPEG。
    出错时由调用方删掉这个素材的全部文件（cj.drop_media_file 按 m_<id> 删同名各扩展名）。"""
    did = int(draft["id"])
    mid, ext = path.stem, str(det["ext"])
    family = str(det.get("family"))
    item: dict[str, Any] = {"id": mid, "kind": det["kind"], "name": path.name, "rel_path": cs.rel_path(eid, did, path.name),
                            "mime": cj.MIME_BY_EXT.get(ext, "application/octet-stream"), "size": int(size),
                            "w": None, "h": None, "dur": None, "sha256": sha, "label": label, "added_at": _now_iso(),
                            "fmt": ext, "fmt_label": det.get("fmt_label") or ext.upper(), "source": source}
    if det.get("demuxer"):
        item["demuxer"] = det["demuxer"]
    tkey = ""
    if family in ("raster", "photo_raw"):
        if det.get("derive"):
            jpg = path.with_suffix(".jpg")
            try:
                async with _DERIVE_SEM:
                    w, h = await asyncio.to_thread(_develop, path, ext, jpg)
            except (ValueError, OSError, MemoryError):
                jpg.unlink(missing_ok=True)
                tkey = "photo_raw" if family == "photo_raw" else "image"
            else:
                jsha = await asyncio.to_thread(cj._sha256_file, jpg)
                jsize = jpg.stat().st_size
                item.update(kind="image", name=jpg.name, rel_path=cs.rel_path(eid, did, jpg.name), mime="image/jpeg",
                            w=w, h=h, sha256=jsha, size=int(size) + jsize,
                            original={"name": path.name, "size": int(size), "sha256": sha, "fmt": ext,
                                      "mime": cj.MIME_BY_EXT.get(ext, "application/octet-stream")})
        else:
            iw, ih, _d = await cj._probe(path, "image")
            item.update(kind="image", w=iw, h=ih)
    else:
        info = None if det.get("transcode") else await probe_streams(path)
        kind, tkey, summary = judge_av(det, info, decoders() if isinstance(info, dict) else None)
        if kind == "transcode":
            again = await judge_render(det, tkey, path)
            if again is not None:      # 本机解不了、渲染容器能解 → 可用（成片 / 代理只在渲染容器里做）
                kind, tkey, summary = again
                item["engine"] = "render"
                item["codec"] = str(summary.get("codec_name") or "")[:32]
        if summary:
            # 只取宽高/时长；完整识别结果由素材识别（media_library·G2）写进条目的 probe 键——这里不写同名键，免得两套形状打架
            with contextlib.suppress(TypeError, ValueError):
                item["w"] = int(summary["width"]) if summary.get("width") else None
                item["h"] = int(summary["height"]) if summary.get("height") else None
            item["dur"] = summary.get("duration")
        if kind in ("video", "audio"):
            item["kind"] = kind
            if kind == "audio" and family != "audio":
                item["mime"] = "audio/mp4" if ext in ("mp4", "mov", "m4v") else item["mime"]
        if isinstance(info, str) and kind in ("video", "audio"):     # 没有 ffprobe：至少按旧法补宽高/时长
            pw, ph, dur = await cj._probe(path, kind)
            item.update(w=pw, h=ph, dur=dur)
    if tkey:
        item["kind"] = "transcode"
        item["family"] = family
        item["transcode"] = ms.guide(tkey)
    return item


async def add_to_draft(eid: int, did: int, item: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """把素材条目追加进草稿（条件写·与单请求上传同口径）；审批中被改回草稿的旧单撤回。"""
    async def _add(cur: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        media = [m for m in cur.get("media") or [] if isinstance(m, dict)]
        if sum(int(m.get("size") or 0) for m in media) + int(item["size"]) > cj.MAX_DRAFT_BYTES:
            raise cs.ContentError(MSG["too_big"])
        return [*media, item], None

    before, out = await cs.edit_media(eid, did, _add)
    if before.get("status") == "pending" and out.get("status") != "pending" and before.get("approval_id"):
        with contextlib.suppress(Exception):
            from poc_pharma.shared import publish_approval as pa
            await pa.withdraw(eid, int(before["approval_id"]))
    _DU_CACHE.pop(int(eid), None)
    return before, out


# ── ① 分片上传 ──────────────────────────────────────────────────────────
def _active_for(eid: int, did: int | None = None) -> list[tuple[Path, dict[str, Any]]]:
    return [(d, m) for d, m in _iter_sessions(eid)
            if m.get("state") in ("receiving", "processing") and (did is None or int(m.get("draft_id") or 0) == int(did))]


async def create(eid: int, draft: dict[str, Any], actor: str, *, name: str, size: Any, fp: str = "",
                 source: str = "web") -> dict[str, Any]:
    """建一次分片上传（或接着上次没传完的：同一个人、同一条内容、同一个文件指纹 → 返回原来那次）。"""
    try:
        n = int(size)
    except (TypeError, ValueError):
        raise cs.ContentError(MSG["bad_size"]) from None
    if n <= 0:
        raise cs.ContentError(MSG["bad_size"])
    did = int(draft["id"])
    fp = _SAFE_FP.sub("", str(fp or ""))[:160]
    src = source if source in ("web", "desktop") else "web"
    if fp:
        for d, m in _active_for(eid, did):
            if m.get("actor") == actor and m.get("fp") == fp and int(m.get("size") or 0) == n \
                    and m.get("state") == "receiving" and m.get("source") != "import":
                return view(m, d)
    if n > max_file_bytes():
        raise cs.ContentError(MSG["too_big"])
    media = [m for m in draft.get("media") or [] if isinstance(m, dict)]
    if len(media) + len(_active_for(eid, did)) >= cs.MAX_MEDIA:
        raise cs.ContentError(MSG["too_many"])
    if sum(int(m.get("size") or 0) for m in media) + n > cj.MAX_DRAFT_BYTES:
        raise cs.ContentError(MSG["too_big"])
    if len(_active_for(eid)) >= MAX_SESSIONS:
        raise cs.ContentError(MSG["too_many_sessions"])
    ensure_room(eid, n)
    sid = "u_" + secrets.token_hex(12)
    d = _sdir(eid, sid)
    (d / "chunks").mkdir(parents=True, exist_ok=False)
    (d / "data.part").touch()
    csz = CHUNK_BYTES
    meta = {"id": sid, "eid": int(eid), "draft_id": did, "actor": actor, "label": cs.safe_label(name), "name_hint": ms.ext_hint(name),
            "size": n, "chunk_size": csz, "n_chunks": (n + csz - 1) // csz, "fp": fp, "source": src, "state": "receiving",
            "created_at": _now_iso(), "det": None}
    _write_meta(d, meta)
    _DU_CACHE.pop(int(eid), None)
    return view(meta, d)


def load(eid: int, sid: str, actor: str | None = None, did: int | None = None) -> tuple[Path, dict[str, Any]]:
    d = _sdir(eid, sid)
    m = _read_meta(d)
    if m is None or int(m.get("eid") or 0) != int(eid) or (actor is not None and m.get("actor") != actor) \
            or (did is not None and int(m.get("draft_id") or 0) != int(did)):
        raise UploadGoneError(MSG["no_session"])
    return d, m


async def put_chunk(eid: int, sid: str, actor: str, did: int, index: int, body: AsyncIterator[bytes],
                    chunk_sha: str = "") -> dict[str, Any]:
    """收一片（片号 0 起·写到 data.part 的对应位置·乱序/并行/重传都行）。边收边数，多一个字节都不要。"""
    d, meta = load(eid, sid, actor, did)
    if meta.get("state") != "receiving" or meta.get("source") == "import":
        raise UploadStateError(MSG["not_receiving"])
    n_chunks = int(meta["n_chunks"])
    if not (0 <= int(index) < n_chunks):
        raise cs.ContentError(MSG["bad_index"])
    want = _chunk_len(meta, int(index))
    with contextlib.suppress(OSError):
        free = shutil.disk_usage(d).free
        if free < want + 64 * _MB:
            raise StorageFullError(TPL_DISK.replace("{a}", _human(max(0, free - 64 * _MB))).replace("{b}", _human(want)))
    off = int(index) * int(meta["chunk_size"])
    h = hashlib.sha256()
    got = 0
    head = b""
    buf = bytearray()
    fd = os.open(d / "data.part", os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        async for piece in body:
            if not piece:
                continue
            got += len(piece)
            if got > want:
                raise ChunkIntegrityError(MSG["chunk_long"])
            h.update(piece)
            if int(index) == 0 and len(head) < ms.HEAD_BYTES:
                head += piece[:ms.HEAD_BYTES - len(head)]
            buf += piece
            if len(buf) >= 4 * _MB:
                pos, data = off + got - len(buf), bytes(buf)
                buf.clear()
                await asyncio.to_thread(os.pwrite, fd, data, pos)
        if buf:
            await asyncio.to_thread(os.pwrite, fd, bytes(buf), off + got - len(buf))
    finally:
        os.close(fd)
    if got != want:
        raise ChunkIntegrityError(MSG["chunk_short"])
    hexd = h.hexdigest()
    if chunk_sha and chunk_sha.lower() != hexd:
        raise ChunkIntegrityError(MSG["chunk_bad_sha"])
    if int(index) == 0:
        async with _lock(sid):
            meta = _read_meta(d) or meta
            det = ms.classify(head, str(meta.get("label") or ""))
            if det is None:
                _fail(d, meta, MSG["not_media"])
                raise cs.ContentError(MSG["not_media"])
            if int(meta["size"]) > limit_for(det):
                _fail(d, meta, MSG["too_big"])
                raise cs.ContentError(MSG["too_big"])
            meta["det"] = det
            _write_meta(d, meta)
    try:                                     # 这期间被取消了（目录已删）：别再写标记
        tmp = d / "chunks" / f".{index}.{secrets.token_hex(3)}"
        tmp.write_text(hexd, encoding="ascii")
        os.replace(tmp, d / "chunks" / str(int(index)))
    except FileNotFoundError:
        raise UploadGoneError(MSG["no_session"]) from None
    got_list = _received(d)
    return {"index": int(index), "received": len(got_list), "n_chunks": n_chunks,
            "received_bytes": sum(_chunk_len(meta, i) for i in got_list)}


async def complete(eid: int, sid: str, actor: str, did: int, sha256: str, *, uid: Any = None) -> dict[str, Any]:
    """全部片都到了 → 后台核对整文件 sha256 + 入库（界面轮询这次上传直到 done/failed）。
    uid（C10-1）：上传人账号号，只用于查毒记录（员工在查毒记录里能看到自己的那条）。"""
    want = str(sha256 or "").strip().lower()
    if not _HEX64.match(want):
        raise cs.ContentError(MSG["bad_sha"])
    async with _lock(sid):
        d, meta = load(eid, sid, actor, did)
        if meta.get("state") == "processing" or meta.get("state") == "done":
            return view(meta, d)
        if meta.get("state") != "receiving" or meta.get("source") == "import":
            raise UploadStateError(MSG["not_receiving"])
        missing = int(meta["n_chunks"]) - len(_received(d))
        if missing > 0:
            raise UploadStateError(TPL_MISSING.replace("{n}", str(missing)))
        if not meta.get("det"):
            raise UploadStateError(MSG["first_chunk"])
        meta.update(state="processing", client_sha=want, stage="verify")
        if uid is not None:
            meta["uid"] = uid
        _write_meta(d, meta)
    _spawn(eid, sid, _process(eid, sid))
    return view(meta, d)


def _spawn(eid: int, sid: str, coro: Any) -> None:
    if sid in _TASKS and not _TASKS[sid].done():
        coro.close()
        return
    task: asyncio.Task[Any] = asyncio.create_task(coro)
    _TASKS[sid] = task

    def _done(t: asyncio.Task[Any]) -> None:
        if _TASKS.get(sid) is t:
            _TASKS.pop(sid, None)

    task.add_done_callback(_done)


def _hash_file(p: Path, sid: str) -> str:
    h = hashlib.sha256()
    done = 0
    with p.open("rb") as fh:
        while True:
            block = fh.read(8 * _MB)
            if not block:
                break
            h.update(block)
            done += len(block)
            _PROGRESS[sid] = done
    return h.hexdigest()


async def _process(eid: int, sid: str, known_sha: str = "") -> None:
    """核对 + 落位 + 入库。任何一步没过 → 这次上传标失败（原因给人看）、文件删干净。"""
    async with _PROC_SEM:
        try:
            d, meta = load(eid, sid)
        except cs.ContentError:
            return
        if meta.get("state") != "processing":
            return
        did = int(meta["draft_id"])
        det = dict(meta.get("det") or {})
        data = d / "data.part"
        name = ""
        try:
            if not data.is_file() or data.stat().st_size != int(meta["size"]):
                if meta.get("placed"):              # 上一代进程已把文件挪进素材目录、还没登记进草稿就重启了：别留孤儿文件
                    cj.drop_media_file(eid, did, str(meta["placed"]))
                _fail(d, meta, MSG["interrupted"])
                return
            sha = known_sha or await asyncio.to_thread(_hash_file, data, sid)
            if meta.get("client_sha") and sha != meta["client_sha"]:
                _fail(d, meta, MSG["sha_mismatch"])
                return
            # 入库之前先查毒（分片上传 / 桌面直读 / 服务器导入都走这里）——拦下 → 这次上传标失败（那句话给人看）、数据当场删，不进素
            # 材；没配引擎 = 照原样入库，结果里标「未启用查毒」
            scan = await _scan_path(eid, meta.get("uid"), str(meta.get("label") or ""), data)
            meta["scan"] = _scan_view(scan)
            if scan.get("blocked"):
                _fail(d, meta, str(scan.get("message") or MSG["process_failed"]))
                return
            try:
                draft = await cs.get(eid, did)
            except cs.DraftNotFoundError:
                _fail(d, meta, MSG["draft_gone"])
                return
            mid = "m_" + secrets.token_hex(6)
            name = f"{mid}.{det['ext']}"
            dest = cs.media_dir(eid, did) / name
            meta["placed"] = name                       # 先记下要落到哪（中途重启能把它清掉）
            _write_meta(d, meta)
            os.replace(data, dest)                      # 同一个卷：原子改名，不再拷一遍
            item = await finish_item(eid, draft, dest, det, label=str(meta.get("label") or ""), sha=sha,
                                     size=int(meta["size"]), source=str(meta.get("source") or "web"))
            await add_to_draft(eid, did, item)
        except cs.ContentError as exc:
            if name:
                cj.drop_media_file(eid, did, name)
            meta.pop("placed", None)
            _fail(d, meta, str(exc))
            return
        except Exception as exc:  # noqa: BLE001 意外：记日志、给人话
            print(f"[content_upload] 处理失败 sid={sid}: {type(exc).__name__}: {exc}")
            if name:
                cj.drop_media_file(eid, did, name)
            meta.pop("placed", None)
            _fail(d, meta, MSG["process_failed"])
            return
        shutil.rmtree(d / "chunks", ignore_errors=True)
        meta.update(state="done", media_id=item["id"], error="")
        meta.pop("client_sha", None)
        meta.pop("placed", None)
        _write_meta(d, meta)
        _PROGRESS.pop(sid, None)


async def cancel(eid: int, sid: str, actor: str, did: int) -> None:
    d, _m = load(eid, sid, actor, did)
    ev = _CANCEL.get(sid)
    if ev is not None:
        ev.set()
    task = _TASKS.get(sid)
    if task is not None and not task.done() and _m.get("state") == "processing":
        raise UploadStateError(MSG["not_receiving"])     # 正在入库：等它做完（结果可以再删素材）
    shutil.rmtree(d, ignore_errors=True)
    _PROGRESS.pop(sid, None)
    _LOCKS.pop(sid, None)
    _DU_CACHE.pop(int(eid), None)


def list_for(eid: int, did: int, actor: str) -> list[dict[str, Any]]:
    """这条内容里本人的上传（进行中 + 最近结束的）。顺手把本进程没在跑的后台处理接起来（重启后）。"""
    out = []
    for d, m in _iter_sessions(eid):
        if int(m.get("draft_id") or 0) != int(did) or m.get("actor") != actor:
            continue
        kick_orphan(eid, d, m)
        out.append(view(m, d))
    out.sort(key=lambda x: str(x.get("created_at") or ""))
    return out


def kick_orphan(eid: int, d: Path, m: dict[str, Any]) -> None:
    """重启后接着做：处理中 / 服务器导入拷贝中、而本进程没在跑的 → 重新开始这一步。"""
    sid = str(m.get("id"))
    if sid in _TASKS:
        return
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    if m.get("state") == "processing":
        _spawn(eid, sid, _process(eid, sid))
    elif m.get("state") == "receiving" and m.get("source") == "import":
        _spawn(eid, sid, _copy_in(eid, sid))


async def sweep_sessions(now: float | None = None) -> int:
    """定时清：多久没动静的上传（UPLOAD_TTL_S）/ 结束很久的记录（DONE_KEEP_S）→ 整个目录删掉；本进程没在跑的处理接起来。"""
    t = time.time() if now is None else float(now)
    n = 0
    for d, m in _iter_sessions():
        sid = str(m.get("id"))
        st = m.get("state")
        if sid in _TASKS:
            continue
        age = t - _activity(d, m)
        if (st in ("done", "failed") and age > DONE_KEEP_S) or (st == "receiving" and age > UPLOAD_TTL_S):
            shutil.rmtree(d, ignore_errors=True)
            _PROGRESS.pop(sid, None)
            _LOCKS.pop(sid, None)
            n += 1
        elif st in ("processing",) or (st == "receiving" and m.get("source") == "import"):
            kick_orphan(int(m.get("eid") or 0), d, m)
    # 空的企业目录顺手删
    with contextlib.suppress(OSError, cs.ContentError):
        for ed in sessions_root().iterdir():
            if ed.is_dir() and not ed.is_symlink() and ed.name.isdigit() and not any(ed.iterdir()):
                ed.rmdir()
    return n


# ── ③ 服务器 / NAS 文件夹导入 ───────────────────────────────────────────
def import_root() -> Path | None:
    """开启条件：单租户客户实例 + 装机 .env 配了 LUCIA_IMPORT_DIR（宿主目录·只读挂到容器 /import）+ 挂载点在。"""
    try:
        from poc_pharma.shared import tenant
        if tenant.is_multi_tenant_sync():
            return None                              # 中央多租户栈：一个目录不能给所有企业看
    except Exception:  # noqa: BLE001
        return None
    if not (os.getenv("LUCIA_IMPORT_DIR") or "").strip():
        return None
    p = Path(IMPORT_MOUNT)
    return p if p.is_dir() else None


def _inside(rel: str) -> Path:
    """导入目录里的相对路径 → 真实路径。不许绝对路径/空字节；解析符号链接后必须仍在导入目录里。"""
    root = import_root()
    if root is None:
        raise UploadStateError(MSG["import_off"])
    r = str(rel or "").replace("\\", "/").strip()
    if "\x00" in r or r.startswith("/") or re.match(r"^[A-Za-z]:", r):
        raise cs.ContentError(MSG["import_outside"])
    base = root.resolve()
    try:
        p = (base / r).resolve(strict=True)
    except (OSError, RuntimeError):
        raise cs.ContentError(MSG["import_missing"]) from None
    if p != base and base not in p.parents:
        raise cs.ContentError(MSG["import_outside"])
    return p


_IMPORT_EXTS = frozenset(set(ms.FMT_LABELS) | {"jpeg", "tiff", "heif", "hif", "mpeg", "m2t", "mod", "tod", "lrv", "thm",
                                               "aiff", "opus", "oga", "m4b", "3g2", "bw64", "rf64", "mxf"})


def browse(rel: str = "") -> dict[str, Any]:
    """列导入目录里的一层（只列子目录和像素材的文件·隐藏文件不列·最多 IMPORT_LIST_MAX 项）。"""
    root = import_root()
    if root is None:
        return {"enabled": False, "path": "", "parent": None, "dirs": [], "files": [], "hidden": 0, "truncated": False}
    p = _inside(rel) if rel else root.resolve()
    if not p.is_dir():
        raise cs.ContentError(MSG["import_missing"])
    base = root.resolve()
    dirs: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    hidden = 0
    truncated = False
    try:
        entries = sorted(os.scandir(p), key=lambda e: e.name.lower())
    except OSError:
        raise cs.ContentError(MSG["import_missing"]) from None
    for e in entries:
        if e.name.startswith("."):
            continue
        if len(dirs) + len(files) >= IMPORT_LIST_MAX:
            truncated = True
            break
        try:
            real = Path(e.path).resolve(strict=True)
        except (OSError, RuntimeError):
            continue
        if real != base and base not in real.parents:   # 指到目录外的链接：不列
            continue
        relp = str(real.relative_to(base)) if real != base else ""
        if real.is_dir():
            dirs.append({"name": e.name, "path": relp})
            continue
        ext = ms.ext_hint(e.name)
        if ext not in _IMPORT_EXTS:
            hidden += 1
            continue
        try:
            st = real.stat()
        except OSError:
            continue
        files.append({"name": e.name, "path": relp, "size": int(st.st_size), "mtime": int(st.st_mtime),
                      "fmt_label": ms.FMT_LABELS.get(ext, ext.upper())})
    cur = str(p.relative_to(base)) if p != base else ""
    parent = None if not cur else (str(Path(cur).parent) if str(Path(cur).parent) != "." else "")
    return {"enabled": True, "path": cur, "parent": parent, "dirs": dirs, "files": files, "hidden": hidden,
            "truncated": truncated}


def _open_regular(p: Path) -> int:
    fd = os.open(p, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise cs.ContentError(MSG["import_not_file"])
    return fd


async def start_import(eid: int, draft: dict[str, Any], actor: str, paths: list[str], *, uid: Any = None) -> dict[str, Any]:
    """从服务器文件夹导入（每个文件一条后台任务：拷进素材卷 → 入库）。返回 {sessions, errors}。
    uid（C10-1）：导入人账号号，只用于查毒记录。"""
    rels = [str(x) for x in (paths or []) if str(x or "").strip()][:cs.MAX_MEDIA]
    if not rels:
        raise cs.ContentError(MSG["import_empty"])
    if import_root() is None:
        raise UploadStateError(MSG["import_off"])
    did = int(draft["id"])
    media = [m for m in draft.get("media") or [] if isinstance(m, dict)]
    out: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []
    for rel in rels:
        label = cs.safe_label(rel)
        try:
            if len(media) + len(_active_for(eid, did)) >= cs.MAX_MEDIA:
                raise cs.ContentError(MSG["too_many"])
            if len(_active_for(eid)) >= MAX_SESSIONS:
                raise cs.ContentError(MSG["too_many_sessions"])
            p = _inside(rel)
            fd = _open_regular(p)
            try:
                size = os.fstat(fd).st_size
                head = os.pread(fd, ms.HEAD_BYTES, 0)
            finally:
                os.close(fd)
            det = ms.classify(head, p.name)
            if det is None:
                raise cs.ContentError(MSG["not_media"])
            if size <= 0 or size > limit_for(det):
                raise cs.ContentError(MSG["too_big"] if size > 0 else MSG["bad_size"])
            ensure_room(eid, size)
            sid = "u_" + secrets.token_hex(12)
            d = _sdir(eid, sid)
            d.mkdir(parents=True)
            base = import_root()
            meta = {"id": sid, "eid": int(eid), "draft_id": did, "actor": actor, "label": cs.safe_label(p.name),
                    "size": int(size), "chunk_size": CHUNK_BYTES, "n_chunks": 0, "fp": "", "source": "import",
                    "import_rel": str(p.relative_to(base.resolve())) if base else rel, "state": "receiving",
                    "created_at": _now_iso(), "det": det}
            if uid is not None:
                meta["uid"] = uid
            _write_meta(d, meta)
            _spawn(eid, sid, _copy_in(eid, sid))
            out.append(view(meta, d))
        except cs.ContentError as exc:
            errors.append({"path": label, "error": str(exc)})
    _DU_CACHE.pop(int(eid), None)
    return {"sessions": out, "errors": errors}


async def _copy_in(eid: int, sid: str) -> None:
    """后台拷贝：服务器文件夹 → 素材卷（边拷边算 sha256）→ 入库。文件中途变了 / 被取消 → 失败或停下。"""
    async with _COPY_SEM:
        try:
            d, meta = load(eid, sid)
        except cs.ContentError:
            return
        if meta.get("state") != "receiving" or meta.get("source") != "import":
            return
        ev = _CANCEL.setdefault(sid, threading.Event())
        try:
            src = _inside(str(meta.get("import_rel") or ""))
            fd = _open_regular(src)
        except cs.ContentError as exc:
            _fail(d, meta, str(exc))
            return

        def _copy() -> str:
            h = hashlib.sha256()
            done = 0
            try:
                with open(d / "data.part", "wb") as out:
                    while True:
                        if ev.is_set():
                            raise InterruptedError
                        block = os.read(fd, 8 * _MB)
                        if not block:
                            break
                        out.write(block)
                        h.update(block)
                        done += len(block)
                        _PROGRESS[sid] = done
            finally:
                os.close(fd)
            if done != int(meta["size"]):
                raise cs.ContentError(MSG["import_changed"])
            return h.hexdigest()

        try:
            sha = await asyncio.to_thread(_copy)
        except InterruptedError:
            return
        except cs.ContentError as exc:
            _fail(d, meta, str(exc))
            return
        except OSError:
            _fail(d, meta, MSG["import_missing"])
            return
        finally:
            _CANCEL.pop(sid, None)
        if not d.is_dir():
            return
        meta.update(state="processing", stage="ingest")
        _write_meta(d, meta)
    await _process(eid, sid, known_sha=sha)


# ── 单请求上传（旧版页面 / 小文件）────────────────────────────────────────
async def ingest_upload(eid: int, draft: dict[str, Any], upload: Any, *, uid: Any = None,
                        scan_out: dict[str, Any] | None = None) -> dict[str, Any]:
    """multipart 一次传完：边写边数 → 查毒（C10-1）→ 判型 → 入库条目（追加进草稿由端点做）。
    scan_out：给了就把查毒结果（界面那几项）写进去，由端点放进回包。"""
    media = list(draft.get("media") or [])
    if len(media) >= cs.MAX_MEDIA:
        raise cs.ContentError(MSG["too_many"])
    used = sum(int(m.get("size") or 0) for m in media if isinstance(m, dict))
    fname = str(getattr(upload, "filename", "") or "")
    head = await upload.read(ms.HEAD_BYTES)
    det = ms.classify(head, fname)
    if det is None:
        raise cs.ContentError(MSG["not_media"])
    kind_limit = limit_for(det)
    limit = min(kind_limit, cj.MAX_SINGLE_BYTES, max(0, cj.MAX_DRAFT_BYTES - used))
    declared = getattr(upload, "size", None)
    if isinstance(declared, int) and declared > 0:
        ensure_room(eid, declared)
    did = int(draft["id"])
    mid = "m_" + secrets.token_hex(6)
    name = f"{mid}.{det['ext']}"
    dest = cs.media_dir(eid, did) / name
    sha = hashlib.sha256()
    size = 0
    try:
        with dest.open("xb") as fh:
            chunk = head
            while chunk:
                size += len(chunk)
                if size > limit:
                    raise cs.ContentError(MSG["single_too_big"] if size <= kind_limit else MSG["too_big"])
                sha.update(chunk)
                fh.write(chunk)
                chunk = await upload.read(1024 * 1024)
        scan = await _scan_path(eid, uid, fname, dest)
        if scan_out is not None:
            scan_out.update(_scan_view(scan))
        if scan.get("blocked"):
            raise ScanBlockedError(str(scan.get("message") or MSG["process_failed"]))
        return await finish_item(eid, draft, dest, det, label=cs.safe_label(fname), sha=sha.hexdigest(), size=size,
                                 source="web")
    except BaseException:
        cj.drop_media_file(eid, did, name)
        raise


__all__ = ["CHUNK_BYTES", "CHUNK_HARD_MAX", "MSG", "STATES", "TPL_DISK", "TPL_MISSING", "TPL_QUOTA", "ChunkIntegrityError",
           "ScanBlockedError",
           "StorageFullError",
           "UploadGoneError", "UploadStateError", "add_to_draft", "browse", "cancel", "complete", "create",
           "disk_status", "ensure_room", "finish_item", "import_root", "ingest_upload", "judge_av", "limit_for",
           "list_for", "load", "probe_streams", "put_chunk", "start_import", "sweep_sessions", "view"]

