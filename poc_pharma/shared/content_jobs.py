"""内容中心的文件活：素材上传落盘、成片排队与执行、剪辑工程包、手机发布素材包。

只在 main 进程里真正读写文件（main 挂着持久卷 media_spool:/var/spool/qk）；Aria 在销售容器里调
create_short_video 时只往库里写「排队」，由 main 的 render_loop 认领执行——销售容器只读根、没有持久卷。

成片与工程包由两个独立模块实现（并行开发·按约定接口解耦）：
- shared.short_video.render(spec, workdir, *, progress, stop) -> {mp4, srt, cover, timeline}（stop=超时叫停）
- shared.timeline_export.build_package(timeline, media_files, out_dir) -> zip 路径
导入不到 = 「成片模块未就绪」（端点回 503），绝不假装做好了。

安全：文件名一律服务端生成（m_<随机>.<按文件头判定的扩展名>）；类型按文件头魔数判定，不信客户端声明的
类型/文件名；只收图片/视频/音频，SVG/HTML/可执行一律拒；大小边写边数，超限即删。

（专业视频全做·G1「素材进来」）：判型移到 shared.media_sniff（MXF/MTS/M2TS/AVI/MKV/MPEG-PS、索尼 XAVC·佳能 CAEP主品牌、
照片 RAW、视频 RAW/私有格式都收）；大文件分片续传 / 桌面直读 / 服务器文件夹导入与入库判定在 shared.content_upload；上
限改按类型 + 本机剩余磁盘（不再写死 300MB），这里的单请求上传只留给旧版页面与小文件。
"""
from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import importlib
import inspect
import json
import os
import re
import secrets
import shutil
import sys
import threading
import time
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from poc_pharma.shared import content_store as cs
from poc_pharma.shared import video_log, video_lut
from poc_pharma.shared import video_presets as vp

# ── 上限（env 可调）─────────────────────────────────────────────────────
# 按类型给单文件上限（8K RAW 每分钟 18~50GB → 视频默认 512GB）；真正卡住的是本机剩余磁盘与企业素材配额（
# content_upload.ensure_room）。MAX_SINGLE_BYTES=一个请求一次传完的上限（旧版页面·经 Cloudflare 本来就过不了 100MB），
# 新版页面超过一片（CONTENT_CHUNK_MB·默认 32MB）就自动走分片续传。
_MB = 1024 * 1024
MAX_IMAGE_BYTES = int(os.getenv("CONTENT_MAX_IMAGE_MB", "100")) * _MB
MAX_RAW_PHOTO_BYTES = int(os.getenv("CONTENT_MAX_RAW_PHOTO_MB", "1024")) * _MB
MAX_VIDEO_BYTES = int(os.getenv("CONTENT_MAX_VIDEO_MB", str(512 * 1024))) * _MB
MAX_AUDIO_BYTES = int(os.getenv("CONTENT_MAX_AUDIO_MB", "4096")) * _MB
MAX_DRAFT_BYTES = int(os.getenv("CONTENT_MAX_DRAFT_MB", str(2 * 1024 * 1024))) * _MB
MAX_SINGLE_BYTES = int(os.getenv("CONTENT_SINGLE_UPLOAD_MB", "300")) * _MB
RENDER_TIMEOUT_S = float(os.getenv("CONTENT_RENDER_TIMEOUT_S", "900"))
STOP_GRACE_S = 60.0          # 超时叫停后最多等工作线程这么久（它每帧看 stop·通常一两秒就退）再放下一条
PROGRESS_EVERY_S = 3.0       # 成片进度最多几秒写一次库
PROBE_TIMEOUT_S = 20.0
MAX_TOTAL_SECONDS = 180.0

# 收下并能存盘的扩展名 → 读文件时给的类型（扩展名一律由服务端按文件头定）。私有/RAW 格式给 octet-stream：
# 浏览器只会下载、不会去渲染；nosniff 同时生效。这张表也是界面「支持的格式」的唯一来源（素材区引导卡锁它）。
MIME_BY_EXT: dict[str, str] = {
    "jpg": "image/jpeg", "png": "image/png", "gif": "image/gif", "webp": "image/webp", "bmp": "image/bmp",
    "heic": "image/heic", "avif": "image/avif", "jxl": "image/jxl", "tif": "image/tiff", "psd": "application/octet-stream",
    "exr": "application/octet-stream", "dpx": "application/octet-stream",
    "mp4": "video/mp4", "mov": "video/quicktime", "m4v": "video/mp4", "3gp": "video/3gpp", "webm": "video/webm",
    "mkv": "video/x-matroska", "avi": "video/x-msvideo", "mxf": "application/mxf", "mts": "video/mp2t",
    "m2ts": "video/mp2t", "ts": "video/mp2t", "mpg": "video/mpeg", "vob": "video/mpeg", "wmv": "video/x-ms-wmv",
    "flv": "video/x-flv",
    "mp3": "audio/mpeg", "m4a": "audio/mp4", "wav": "audio/wav", "ogg": "audio/ogg", "aac": "audio/aac",
    "flac": "audio/flac", "aif": "audio/aiff", "caf": "audio/x-caf", "ac3": "audio/ac3", "dts": "audio/vnd.dts",
    "amr": "audio/amr", "wma": "audio/x-ms-wma",
    "srt": "text/plain; charset=utf-8", "json": "application/json", "zip": "application/zip",
}
# 照片 RAW / 视频 RAW 与私有格式：收下存档（照片 RAW 另冲一张 JPEG 给成片用；视频 RAW 标「需要转码」）
for _x in ("dng", "cr2", "cr3", "crw", "nef", "nrw", "arw", "srf", "sr2", "raf", "orf", "rw2", "rwl", "pef", "srw", "x3f",
           "3fr", "fff", "iiq", "mos", "mrw", "erf", "kdc", "dcr", "mef", "gpr",
           "braw", "r3d", "nev", "crm", "ari", "insv", "osv", "360"):
    MIME_BY_EXT.setdefault(_x, "application/octet-stream")


def detect_media(head: bytes, name: str = "") -> tuple[str, str] | None:
    """按文件头判定 (kind, ext)（扩展名只辅助区分同头格式）。认不出 / 不是素材 → None。详细判型见 media_sniff.classify。"""
    from poc_pharma.shared import media_sniff
    det = media_sniff.classify(head, name)
    return (str(det["kind"]), str(det["ext"])) if det else None


def _limit_for(kind: str) -> int:
    return {"image": MAX_IMAGE_BYTES, "video": MAX_VIDEO_BYTES, "audio": MAX_AUDIO_BYTES}[kind]


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


async def _probe(path: Path, kind: str) -> tuple[int | None, int | None, float | None]:
    """宽高/时长（尽力而为·拿不到就空）。图片读文件头；音视频用 ffprobe（参数数组·不经 shell）。"""
    if kind == "image":
        def _img() -> tuple[int | None, int | None]:
            try:
                from PIL import Image

                from poc_pharma.media_worker import heif
                try:
                    heif.register_heif_opener()       # HEIC 解码在独立的媒体解码助手进程
                except Exception:  # noqa: BLE001
                    pass
                with Image.open(path) as im:
                    return int(im.size[0]), int(im.size[1])
            except Exception:  # noqa: BLE001
                return None, None
        w, h = await asyncio.to_thread(_img)
        return w, h, None
    try:
        from poc_pharma.shared import media_subprocess as msp
        proc = await msp.create_subprocess_exec(
            "ffprobe", "-v", "error", "-show_entries", "format=duration:stream=width,height",
            "-of", "json", str(path), timeout=PROBE_TIMEOUT_S,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=PROBE_TIMEOUT_S)
        finally:
            if proc.returncode is None:   # 超时/被取消：杀掉 ffprobe，不留孤儿进程
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                with contextlib.suppress(BaseException):
                    await asyncio.wait_for(proc.wait(), timeout=5)
        info = json.loads(out or b"{}")
        dur = float((info.get("format") or {}).get("duration") or 0) or None
        w = h = None
        for st in info.get("streams") or []:
            if st.get("width"):
                w, h = int(st["width"]), int(st["height"])
                break
        return w, h, dur
    except Exception:  # noqa: BLE001
        return None, None, None


async def save_upload(eid: int, draft: dict[str, Any], upload: Any, *, uid: Any = None,
                      scan_out: dict[str, Any] | None = None) -> dict[str, Any]:
    """把上传文件落到草稿目录，返回素材条目。upload=Starlette UploadFile（有 async read）。判型/入库与分片上传共用
    content_upload（照片 RAW 冲 JPEG·解不了的标「需要转码」·不直接拒专业格式）。C10-1：入库前先查毒（uid 只用于查毒记
    录；scan_out 收查毒结果给回包）。"""
    from poc_pharma.shared import content_upload
    return await content_upload.ingest_upload(int(eid), draft, upload, uid=uid, scan_out=scan_out)


_MEDIA_STEM = re.compile(r"^(m_[0-9a-f]{12})\.[a-z0-9]{2,5}$")


def drop_media_file(eid: int, draft_id: int, name: str) -> None:
    """删一个素材的文件。照片 RAW 会有两份（原文件 m_<id>.cr3 + 冲印的 m_<id>.jpg）→ 按 m_<id> 把同名各扩展名一起删。"""
    p = cs.safe_file(eid, draft_id, name)
    if p is not None:
        try:
            p.unlink()
        except OSError:
            pass
    m = _MEDIA_STEM.match(str(name or ""))
    if m is None:
        return
    try:
        base = cs.media_dir(eid, draft_id, create=False)
        for f in base.iterdir():
            hit = _MEDIA_STEM.match(f.name)
            if hit and hit.group(1) == m.group(1) and not f.is_symlink() and f.is_file():
                f.unlink(missing_ok=True)
    except (OSError, cs.ContentError):
        pass


# ── 成片规格 ────────────────────────────────────────────────────────────
# 画幅 / 帧率 / 输出规格 / 码率的取值与选路都在 shared.video_presets（唯一数据源）；这里只做「存库规格 ↔ 成片模块规格」
ASPECTS = tuple(vp.ASPECTS)
_MEDIA_REF = re.compile(r"^media:(m_[0-9a-f]{12})$")
_SID = re.compile(r"^s[0-9a-f]{6}$")                  # 对话剪辑的镜头编号（shared.video_edit 生成）
SHOT_TRANSITIONS = ("dissolve", "cut", "fade_black")  # 与 short_video.TRANSITIONS 同一份（锁）

# 素材识别（G2·shared/media_library·5bb7bbe 起才有）：成片只读 effective_for 给的「人工选择 > 同机型记忆 > 自动识别」
# 合并结果（{素材 id: resolve 结果}），**不直接读 media[i].probe["detect"]**（那是没合并人工选择的原始识别）。
# 模块不在 / 素材还没识别完（不在返回里）/ 出错 → 走老逻辑（成片模块自己按 ffprobe 判 HDR / 帧率 / SAR）。
async def effective_media(eid: Any, draft: dict[str, Any]) -> dict[str, dict[str, Any]]:
    try:
        ml = _mod("media_library")
    except Exception:  # noqa: BLE001 没有素材识别模块（旧版本）= 老逻辑
        return {}
    fn = getattr(ml, "effective_for", None)
    if not callable(fn):
        return {}
    try:
        out = await fn(int(eid), draft)
    except Exception:  # noqa: BLE001 识别表读不到：老逻辑（不拦成片）
        return {}
    return {str(k): v for k, v in out.items() if isinstance(v, dict)} if isinstance(out, dict) else {}


async def effective_media_many(eid: Any, drafts: list[dict[str, Any]]) -> dict[int, dict[str, dict[str, Any]]]:
    """同 effective_media，一次给一批草稿（内容中心列表：人工选择只读一次）。拿不到 → {}（各草稿按「没有识别结果」算）。"""
    if not drafts:
        return {}
    try:
        ml = _mod("media_library")
    except Exception:  # noqa: BLE001
        return {}
    fn = getattr(ml, "effective_many", None)
    if not callable(fn):
        return {}
    try:
        out = await fn(int(eid), drafts)
    except Exception:  # noqa: BLE001 识别表读不到：按没有识别结果算
        return {}
    if not isinstance(out, dict):
        return {}
    return {int(k): {str(m): e for m, e in v.items() if isinstance(e, dict)}
            for k, v in out.items() if isinstance(v, dict)}


def _eff_axis(e: dict[str, Any] | None, axis: str) -> dict[str, Any]:
    x = (e or {}).get(axis)
    return x if isinstance(x, dict) else {}


def effective_shot(e: dict[str, Any] | None) -> dict[str, Any]:
    """一个视频素材的合并识别结果 → 成片模块的镜头键（只给识别出来的项·没有 = 老逻辑）：color.family=hdr → color=hlg/pq（出
    SDR 时色调映射·出 HDR 时保留）；人工选「普通 / 不确定（不调色）」→ color=sdr（不做色调映射）；family=log →
    log=True（用户上传了 LUT 且只套 Log 素材时据此套）；Log 是人工点选 / 同机型记忆 / 自动识别高置信、且 OCIO 有内置变
    换 → 另给 log_restore=色彩键 + log_look=观感（渲染容器在时自动还原·video_log.decide）——自动识别中低置信与「疑似
    Log」不给（只在界面提示·不改画面·也就不改预览指纹）；speed=slowmo → speed=1/factor（按 to_fps 的意图慢放）；
    already / timelapse → speed=1（机内已变速·不再变速）；lens≠1 → desqueeze=lens（横向去挤压）；vfr → 成片恒定帧率（
    本来就转）。"""
    out: dict[str, Any] = {}
    if not e or e.get("kind") not in (None, "video"):
        return out
    col = _eff_axis(e, "color")
    fam, val = str(col.get("family") or ""), str(col.get("value") or "")
    if fam == "hdr":
        out["color"] = "pq" if val in ("pq", "dolby_vision_pq") else "hlg"
    elif fam == "sdr" or val == "as_is":
        out["color"] = "sdr"
    elif fam == "log":
        out["log"] = True
        out["log_label"] = str(col.get("label") or "")
        dec = video_log.decide(col)
        if dec["state"] == "auto":
            out["log_restore"] = dec["key"]
            out["log_look"] = video_log.look()
    sp = _eff_axis(e, "speed")
    if sp.get("value") == "slowmo":
        try:
            f = float(sp.get("factor") or 0)
        except (TypeError, ValueError):
            f = 0.0
        if f >= 1.5:
            out["speed"] = round(max(0.1, 1.0 / f), 6)
            out["conform_to"] = str(sp.get("to_fps") or "")
    elif sp.get("value") in ("already", "timelapse"):
        out["speed"] = 1.0
    try:
        lens = float(_eff_axis(e, "lens").get("value") or 1.0)
    except (TypeError, ValueError):
        lens = 1.0
    if abs(lens - 1.0) > 0.01 and 1.0 < lens <= 4.0:
        out["desqueeze"] = round(lens, 4)
    if _eff_axis(e, "vfr").get("value"):
        out["vfr"] = True
    return out


def source_hints(draft: dict[str, Any], eff: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """整条草稿的素材提示（界面「成片」卡用：Log / HDR / 慢放 / 变形 / 可变帧率的素材 id），来自合并后的识别结果。Log 再按
    video_log.decide 细分——log_auto（引擎增强版在时自动还原）/ log_confirm（自动识别是 Log 但置信不够·确认后自动还原）
    / log_need_lut（OCIO 没有内置变换·要用户自己的 LUT）/ log_suspect（「疑似 Log」·色彩待确认）。"""
    out: dict[str, list[str]] = {"log": [], "hdr": [], "hfr": [], "anamorphic": [], "vfr": [], "log_auto": [],
                                 "log_confirm": [], "log_need_lut": [], "log_suspect": []}
    labels: dict[str, str] = {}
    for m in draft.get("media") or []:
        if not isinstance(m, dict) or m.get("kind") != "video":
            continue
        mid = str(m.get("id") or "")
        e = (eff or {}).get(mid)
        st = video_log.decide(e.get("color") if isinstance(e, dict) and e.get("kind") in (None, "video") else None)
        if st["state"] in ("auto", "confirm", "need_lut", "suspect"):
            out[f"log_{st['state']}"].append(mid)
        h = effective_shot(e)
        for k, on in (("log", bool(h.get("log"))), ("hdr", h.get("color") in ("hlg", "pq")),
                      ("hfr", float(h.get("speed") or 1.0) < 0.99), ("anamorphic", bool(h.get("desqueeze"))),
                      ("vfr", bool(h.get("vfr")))):
            if on:
                out[k].append(mid)
        if h.get("log_label"):
            labels[mid] = str(h["log_label"])
    return {**out, "log_labels": labels}


def _f(v: Any, lo: float, hi: float) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if x != x:   # NaN
        return None
    return max(lo, min(hi, x))


def normalize_spec(raw: dict[str, Any] | None, draft: dict[str, Any]) -> dict[str, Any]:
    """前端/Agent 给的成片规格 → 存库规格（只认已知键·素材只能引用本草稿的素材 id·绝不收路径）。"""
    base = dict((draft.get("video") or {}).get("spec") or {})
    r = dict(raw or {})
    media_ids = {str(m.get("id")) for m in draft.get("media") or [] if isinstance(m, dict)}
    out: dict[str, Any] = {}
    if r.get("aspect") == "source" and "frame_mode" not in r:
        r["frame_mode"] = "source"                     # 「跟随原片」= 按原片入口的原比例
    try:
        extra = vp.normalize(r, base)                  # 画幅入口 / 分辨率 / 编码 / HDR / 位深 / 码率 / 出片方式 / 变形 / 慢放
        if extra.get("frame_mode") == "source":
            asp = "2.39:1" if extra.get("source_fit") in ("scope_matte", "scope_crop") else "source"
        else:
            asp = vp.check_aspect(r.get("aspect", base.get("aspect")) or "9:16")
        fps_v = r.get("fps", base.get("fps", "auto"))
        out["aspect"] = asp
        out["fps"] = vp.check_fps(fps_v)
    except vp.PresetError as exc:
        raise cs.ContentError(str(exc)) from None
    out.update(extra)
    if "shots" in r or "shots" in base:
        shots = []
        kinds = {str(m.get("id")): m.get("kind") for m in draft.get("media") or [] if isinstance(m, dict)}
        for s in (r.get("shots") if "shots" in r else base.get("shots")) or []:
            if not isinstance(s, dict):
                continue
            mid = str(s.get("media_id") or "")
            if mid not in media_ids:
                raise cs.ContentError("镜头引用的素材不在这条内容里")
            item: dict[str, Any] = {"media_id": mid}
            # 对话剪辑（shared.video_edit）：镜头编号 / 入点 / 几行字幕 / 进这个镜头的转场——没有这些键的旧规格逐字节不变
            sid = str(s.get("sid") or "")
            if _SID.match(sid):
                item["sid"] = sid
            if kinds.get(mid) == "video" and s.get("start") not in (None, "", 0, 0.0):
                st0 = _f(s.get("start"), 0, 36000)
                if st0 is not None and st0 > 0:
                    item["start"] = round(st0, 3)
            if isinstance(s.get("lines"), list):
                lines = [x for x in (cs._clean_text(v, 120).replace("\n", " ") for v in s["lines"][:20]
                                     if isinstance(v, str)) if x]
                if lines:
                    item["lines"] = lines
            tr = s.get("transition")
            if tr not in (None, "", "dissolve"):
                if tr not in SHOT_TRANSITIONS:
                    raise cs.ContentError("转场只能是溶解、硬切或黑场过渡")
                item["transition"] = tr
            dur = _f(s.get("dur"), 0.5, 30)
            if dur is not None:
                item["dur"] = round(dur, 2)
            fc = s.get("focus")
            if isinstance(fc, (list, tuple)) and len(fc) == 2:
                fx, fy = _f(fc[0], 0, 1), _f(fc[1], 0, 1)
                if fx is not None and fy is not None:
                    item["focus"] = [round(fx, 3), round(fy, 3)]
            cap = cs._clean_text(s.get("caption"), 120)
            if cap:
                item["caption"] = cap
            rot = s.get("rotate")
            if rot in (90, 180, 270):
                item["rotate"] = int(rot)
            sp = _f(s.get("speed"), 0.1, 4.0) if s.get("speed") not in (None, "", 1, 1.0) else None
            if sp is not None and abs(sp - 1.0) > 1e-6:
                item["speed"] = round(sp, 4)
            if isinstance(s.get("log"), bool):         # 人工确认「是 / 不是 Log」（盖过识别结果）
                item["log"] = s["log"]
            shots.append(item)
            if len(shots) >= 60:
                break
        out["shots"] = shots
    if "captions" in r or "captions" in base:
        caps = []
        for c in (r.get("captions") if "captions" in r else base.get("captions")) or []:
            if not isinstance(c, dict):
                continue
            st, en = _f(c.get("start"), 0, 600), _f(c.get("end"), 0, 600)
            txt = cs._clean_text(c.get("text"), 120)
            if st is None or en is None or en <= st or not txt:
                continue
            caps.append({"start": round(st, 2), "end": round(en, 2), "text": txt})
            if len(caps) >= 300:
                break
        out["captions"] = caps
    # 字幕是不是自动从正文生成的（自动的每次成片按当前正文重排；人给的字幕原样用）
    out["captions_auto"] = False if "captions" in r else bool(base.get("captions_auto", False))
    music = str(r.get("music", base.get("music", "soft_keys")) or "none")
    m = _MEDIA_REF.match(music)
    if music not in ("soft_keys", "none") and not (m and m.group(1) in media_ids):
        raise cs.ContentError("配乐只能选柔和琴音、不要配乐，或这条内容里上传的音频")
    out["music"] = music
    if "end_card" in r or "end_card" in base:
        ec = r.get("end_card") if "end_card" in r else base.get("end_card")
        if isinstance(ec, dict) and (ec.get("title") or ec.get("subtitle")):
            out["end_card"] = {"title": cs._clean_text(ec.get("title"), 40),
                               "subtitle": cs._clean_text(ec.get("subtitle"), 60)}
        else:
            out["end_card"] = None
    ac = r.get("auto_captions")
    out["auto_captions"] = bool(base.get("auto_captions", True) if ac is None else ac)
    lut = r.get("lut") if "lut" in r else base.get("lut")
    if lut:
        try:
            ddir = cs.media_dir(int(draft["eid"]), int(draft["id"]), create=False)
        except (KeyError, TypeError, ValueError, cs.ContentError):
            ddir = None
        ok = video_lut.ref_ok(ddir, lut) if ddir is not None else None
        if ok is None:
            raise cs.ContentError("LUT 文件找不到了，请重新上传")
        out["lut"] = ok
    return out


_SENT = re.compile(r"[^。！？!?；;\n]+[。！？!?；;]?")


def auto_captions(body: str, total: float, lang: str) -> list[dict[str, Any]]:
    """正文 → 均匀铺在视频里的字幕（字幕文字全部取自正文，正文已经过安全闸）。"""
    pieces: list[str] = []
    cjk = lang == "zh"
    lim = 16 if cjk else 40
    for sent in _SENT.findall(body or ""):
        s = sent.strip().rstrip("。；;")
        while s:
            if len(s) <= lim:
                pieces.append(s)
                break
            cut = s.rfind(" ", 0, lim) if not cjk else -1
            cut = cut if cut > lim // 2 else lim
            pieces.append(s[:cut].strip())
            s = s[cut:].strip()
    pieces = [p for p in pieces if p]
    if not pieces or total <= 0:
        return []
    n = min(len(pieces), max(1, int(total // 1.5)))
    pieces = pieces[:n]
    slot = total / n
    return [{"start": round(i * slot, 2), "end": round((i + 1) * slot - 0.05, 2), "text": t}
            for i, t in enumerate(pieces)]


def _mod(name: str) -> Any:
    """成片/工程包模块按名字动态取（并行开发·静态 import 会让类型闸在模块落地前后来回变红）。"""
    return importlib.import_module(f"poc_pharma.shared.{name}")


def render_available() -> bool:
    try:
        return callable(getattr(_mod("short_video"), "render", None))
    except Exception:  # noqa: BLE001
        return False


def package_available() -> bool:
    try:
        return callable(getattr(_mod("timeline_export"), "build_package", None))
    except Exception:  # noqa: BLE001
        return False


async def queue_render(eid: Any, draft_id: Any, spec_patch: dict[str, Any] | None = None, *,
                       lang: str | None = None) -> dict[str, Any]:
    """排队成片（API 与 Aria 共用·只写库）。草稿转为短视频、状态回草稿、清安全闸报告。"""
    d = await cs.get(eid, draft_id)
    if d["status"] not in cs.EDITABLE:
        raise cs.InvalidTransitionError("已发布的内容不能重新成片")
    if d["status"] == "pending":
        raise cs.InvalidTransitionError("审批中的内容不能重新成片，请先修改内容")
    if (d.get("results") or {}).get("publishing"):
        raise cs.InvalidTransitionError("正在发布中，请稍后再改")
    rs = ((d.get("video") or {}).get("render") or {}).get("state")
    if rs in ("queued", "running"):
        return d
    spec = normalize_spec(spec_patch, d)
    visual = [m for m in d.get("media") or [] if isinstance(m, dict) and m.get("kind") in ("image", "video")]
    if not visual:
        raw_only = any(isinstance(m, dict) and m.get("kind") == "transcode" for m in d.get("media") or [])
        raise cs.ContentError(TRANSCODE_ONLY if raw_only else "先上传至少一张图片或一段视频")
    fields: dict[str, Any] = {"kind": "video"}
    if lang:
        fields["lang"] = lang
    f = cs.norm_fields(fields)
    video = {"spec": spec, "render": {"state": "queued", "progress": 0, "queued_at": _now(), "error": ""},
             **{k: None for k in _OUTPUT_KEYS}}
    old_spec = (d.get("video") or {}).get("spec") or {}
    if (d.get("video") or {}).get("edit") and spec != old_spec:
        # 对话剪辑：剪辑描述就是这份规格——从成片设置这边改了它，也记成新的一版（能撤回）
        from poc_pharma.shared import video_edit
        video["edit"] = video_edit.bumped(d, "render_settings", by="")
    # 规格是按读到的那一版算的：带 updated_at 条件写（期间被删了镜头素材/别人也排了成片 → 拒绝，不拿旧规格盖掉）
    out = await cs._backend.update(d["eid"], d["id"], {**f, "video": video, "status": "draft", "guard": None},
                                   expect_status=[d["status"]], expect_updated_at=d.get("updated_at"),
                                   merge_video=True)
    if out is None:
        raise cs.InvalidTransitionError("这条内容刚被别人改动过，请刷新后再试")
    kick()
    return out


TRANSCODE_ONLY = "这些素材是原片（如 RAW），要先转码才能做成视频：请上传相机或软件导出的 MP4 / MOV，或机内同时录的代理文件"


# ── 成片执行（只在 main）────────────────────────────────────────────────
# 成片产物在 video 里的键（重新排队即清空：视频文件永远对应当前规格）
_OUTPUT_KEYS = ("mp4", "mp4_sha256", "srt", "cover", "cover_sha256", "timeline", "package", "package_for",
                "duration", "rendered_at", "rendered_spec", "variants", "mp4_size", "out")
# 产物文件名带内容指纹前缀（video_<sha>.mp4）：新成片绝不覆盖旧文件——库里记的指纹与磁盘上的文件永远对得上
_OUTPUT_FILE = re.compile(r"^(?:video|subs|cover|timeline|aux|preview)_[0-9a-f]{10}(?:_[a-z0-9_]{1,40})?\.[a-z0-9]{2,4}$")
# 对话剪辑：低清草稿预览（video.preview·不进内容指纹·不进素材包·不能发布）的短边与编码
PREVIEW_SHORT = int(os.getenv("CONTENT_PREVIEW_SHORT", "540") or 540)
# 自动发布前按平台要求转码 / 去元数据重建出来的图（channels/publish_meta·publish_tiktok·publish_wechat_mp 生成在草稿目
# 录·results.pub_files 登记）。起原图合规也一律重建：JPEG 之外还有同格式重建的 PNG / GIF。
_PUB_FILE = re.compile(r"^pub_[0-9a-f]{10}_[a-z]{2}\.(?:jpg|png|gif)$")
_EVENT: asyncio.Event | None = None
_SEM = asyncio.Semaphore(1)   # 一台机器同一时间只做一条（CPU/内存护栏）
# 本进程里正在做的成片：(企业, 草稿) → 叫停事件（删掉镜头素材作废了正在做的成片时让它停下，不白跑完）
_RUNNING: dict[tuple[int, int], threading.Event] = {}


def kick() -> None:
    if _EVENT is not None:
        try:
            _EVENT.set()
        except Exception:  # noqa: BLE001
            pass


def cancel_render(eid: Any, draft_id: Any) -> bool:
    """叫停本进程里这条草稿正在做的成片（没在做 → False）。成片模块下一帧就停、杀掉 ffmpeg。"""
    ev = _RUNNING.get((int(eid), int(draft_id)))
    if ev is None:
        return False
    ev.set()
    return True


def _claim_stamp() -> dict[str, Any]:
    """认领成片时写进 render 的戳：run=这一次的随机号（之后进度/结果都带它做条件·旧线程写不回来）。"""
    return {"state": "running", "progress": 10, "started_at": _now(), "run": secrets.token_hex(8), "error": ""}


def _media_by_id(draft: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(m.get("id")): m for m in draft.get("media") or [] if isinstance(m, dict)}


async def _adopt_media(draft: dict[str, Any]) -> dict[str, Any]:
    """Aria 用别的草稿里的素材做新视频时，素材还在原草稿目录——成片前复制过来（只认同一家企业）。

    写库走 content_store.edit_media（按 updated_at 条件写·期间有人加/删素材就重读重算）：原来不带任何条件整份写回，成
    片排队期间员工刚上传/删掉的素材会被这份旧清单盖掉。"""
    eid, did = int(draft["eid"]), int(draft["id"])
    own_prefix = f"{eid}/{did}/"
    if not any(isinstance(m, dict) and str(m.get("rel_path") or "")
               and not str(m.get("rel_path") or "").startswith(own_prefix) for m in draft.get("media") or []):
        return draft
    root = cs.content_root().resolve()
    own = cs.media_dir(eid, did)

    async def _adopt(cur: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        media: list[dict[str, Any]] = []
        for m0 in cur.get("media") or []:
            if not isinstance(m0, dict):
                continue
            m = dict(m0)
            rp = str(m.get("rel_path") or "")
            if rp and not rp.startswith(own_prefix):
                src = (root / rp).resolve()
                if not rp.startswith(f"{eid}/") or src.parent.parent.parent != root or not src.is_file():
                    raise cs.ContentError("引用的素材找不到了，请重新上传")
                name = str(m.get("name") or src.name)
                if not cs._SAFE_NAME.match(name):
                    raise cs.ContentError("引用的素材找不到了，请重新上传")
                dst = own / name
                if not (dst.is_file() and dst.stat().st_size == src.stat().st_size):   # 重算的那一轮不重复拷
                    await asyncio.to_thread(shutil.copy2, src, dst)
                m["rel_path"] = cs.rel_path(eid, did, name)
                m.pop("adopt_from", None)
            media.append(m)
        return media, None

    _before, out = await cs.edit_media(eid, did, _adopt, as_edit=False)
    return out


def codec_closed(m: dict[str, Any]) -> bool:
    """这段视频的编码关着（ProRes RAW·PRORES_RAW_DECODE=0 时·默认开）——开关开着时传上来、后来又关了的素材，成片照「需要转码」
    跳过。"""
    if m.get("kind") != "video" or str(m.get("codec") or "") != "prores_raw":
        return False
    from poc_pharma.shared import render_remote
    return not render_remote.prores_raw_allowed()


def usable_media(m: Any) -> bool:
    """成片能用的画面素材（图片 / 视频·暂不开放的编码除外）。_render_spec 与 _output_spec 必须同一口径（逐镜头对齐）。"""
    return isinstance(m, dict) and m.get("kind") in ("image", "video") and not codec_closed(m)


LOCAL_ONLY = "原片在员工电脑上，服务器不能出终版：请打开 Lucia 应用端出片"   # 与 local_media.MSG["local_only"] 同一句（锁）


def _fps_from_probe(shots_in: list[Any], by_id: dict[str, dict[str, Any]]) -> str | None:
    """「跟随原片」在本机出片时按识别结果定帧率（与 short_video.resolve_fps 同一口径：按镜头时长加权、不套平台下限）。
    有视频镜头读不出帧率 → None（交给成片引擎按老口径处理）。"""
    rates: list[tuple[float, float]] = []
    for s in shots_in:
        m = by_id.get(str((s or {}).get("media_id") if isinstance(s, dict) else ""))
        if not m or m.get("kind") != "video" or not usable_media(m):
            continue
        fps = ((m.get("probe") or {}).get("video") or {}).get("fps") if isinstance(m.get("probe"), dict) else None
        try:
            f = float((fps or {}).get("value") or 0)
        except (TypeError, ValueError, AttributeError):
            return None
        if f <= 0:
            return None
        dur = s.get("dur") if isinstance(s, dict) else None
        d = float(dur) if isinstance(dur, (int, float)) else max(1.0, min(12.0, float(m.get("dur") or 5.0)))
        rates.append((f, max(1.0, min(20.0, d))))
    if not rates:
        return None
    try:
        return vp.auto_fps(rates, mode="source")
    except Exception:  # noqa: BLE001
        return None


def _is_local_only(m: dict[str, Any]) -> bool:
    """素材本地优先：原片只在员工电脑上（服务器上只有代理与截图·shared/local_media）。"""
    return isinstance(m.get("local"), dict) and not str(m.get("name") or "")


async def _render_spec(draft: dict[str, Any], eff: dict[str, dict[str, Any]] | None = None, *,
                       proxies: bool = False, portable: bool = False) -> tuple[dict[str, Any], dict[str, Any], list[Path]]:
    """存库规格 → 交给成片模块的规格（绝对路径）。返回 (render_spec, 要回写的存库规格, 用到的素材文件)。eff = 调用方已经读好
    的素材识别合并结果（草稿预览要把「按哪一份识别结果出的」记进预览指纹·同一份）；不给 = 这里现读。proxies = 草稿预览：
    大素材有已生成好的代理文件就用代理（media_proxy·时间轴与原片逐帧对齐）——**终版 / 工程包一律不传（回原片）**；
    rspec["proxied"] = 用了代理的镜头数。portable = 本机出片：镜头 / 配乐路径写成 media:<素材号>（交给员工电脑上的应用
    端·shared/local_render 再按白名单重建），不要求服务器上有原片；本地优先素材（原片只在员工电脑上）在服务器出片时：
    预览用代理，终版说人话（**绝不拿代理出终版**）。"""
    eid, did = int(draft["eid"]), int(draft["id"])
    v = draft.get("video") or {}
    spec = dict(v.get("spec") or {})
    by_id = _media_by_id(draft)
    shots_in = spec.get("shots") or [{"media_id": m["id"]} for m in draft.get("media") or []
                                     if isinstance(m, dict) and m.get("kind") in ("image", "video")]
    shots: list[dict[str, Any]] = []
    used: list[Path] = []
    total = 0.0
    n_proxy = 0
    for s in shots_in:
        m = by_id.get(str(s.get("media_id")))
        if not m or not usable_media(m):
            continue
        local_only = _is_local_only(m)
        p: Path | None = None
        if portable:
            path_s = f"media:{m['id']}"
        elif local_only:
            pp = _mod("media_proxy").ready_path(eid, did, m) if proxies and m["kind"] == "video" else None
            if pp is None:
                raise cs.ContentError(LOCAL_ONLY)
            path_s = str(pp)
        else:
            p = cs.safe_file(eid, did, str(m.get("name") or ""))
            if p is None:
                raise cs.ContentError("有素材文件找不到了，请重新上传")
            path_s = str(p)
        dur = s.get("dur")
        if dur is None:
            dur = 3.0 if m["kind"] == "image" else max(1.0, min(12.0, float(m.get("dur") or 5.0)))
        shot = {"path": path_s, "kind": m["kind"], "dur": float(dur)}
        if isinstance(m.get("demuxer"), str) and m["demuxer"]:
            shot["demuxer"] = m["demuxer"]          # 上传那一组判好的解复用器（成片模块只认白名单）
        if s.get("focus"):
            shot["focus"] = s["focus"]
        if s.get("caption"):
            shot["caption"] = s["caption"]
        if m["kind"] == "video" and s.get("start"):     # 对话剪辑：入点（视频从第几秒开始用）
            shot["start"] = float(s["start"])
        if s.get("lines"):                               # 这个镜头的几行字幕（安全闸 texts_of 同样查）
            shot["lines"] = [str(x) for x in s["lines"]]
        if s.get("transition") in SHOT_TRANSITIONS:      # 进这个镜头的转场
            shot["transition"] = s["transition"]
        if m["kind"] == "video" and m.get("engine") == "render":
            shot["engine"] = "render"                    # 只有渲染容器能解（APV 等）——本机成片说人话
        if proxies and m["kind"] == "video" and not portable:
            pp = _mod("media_proxy").ready_path(eid, did, m)
            if pp is not None:                           # 预览走代理：H.264 本机也能解 → 不再要求渲染容器
                shot["path"], shot["demuxer"] = str(pp), "mov"
                shot.pop("engine", None)
                n_proxy += 1
        shots.append(shot)
        if p is not None:
            used.append(p)
        total += float(dur)
    # 要先转码的原片（RAW 等·上传那一组标 kind=transcode）与暂不开放的编码：成片直接跳过，并说清楚为什么
    skipped = [cs.safe_label(m.get("label")) or _UNNAMED for m in draft.get("media") or []
               if isinstance(m, dict) and (m.get("kind") == "transcode" or codec_closed(m))]
    if not shots:
        raise cs.ContentError(TRANSCODE_ONLY if skipped else "先上传至少一张图片或一段视频")
    if total > MAX_TOTAL_SECONDS:
        raise cs.ContentError("视频太长了，请控制在三分钟以内")
    lang = str(draft.get("lang") or "zh")
    if (not spec.get("captions") or spec.get("captions_auto")) and spec.get("auto_captions", True) \
            and draft.get("body"):
        spec["captions"] = auto_captions(str(draft["body"]), total, lang)
        spec["captions_auto"] = True
    if "end_card" not in spec:
        spec["end_card"] = await default_end_card(draft)
    music_raw = str(spec.get("music") or "soft_keys")
    music_demuxer = ""
    music: Any = "soft_keys" if music_raw == "soft_keys" else None
    mm = _MEDIA_REF.match(music_raw)
    if mm and mm.group(1) in by_id:
        mp = cs.safe_file(eid, did, str(by_id[mm.group(1)].get("name") or ""))
        if mp is not None:
            music = f"media:{mm.group(1)}" if portable else str(mp)
            used.append(mp)
            if isinstance(by_id[mm.group(1)].get("demuxer"), str):
                music_demuxer = str(by_id[mm.group(1)]["demuxer"])
    rspec = {"aspect": spec.get("aspect") or "9:16", "fps": spec.get("fps") or 30, "shots": shots,
             "captions": list(spec.get("captions") or []), "music": music,
             "end_card": spec.get("end_card"), "lang": lang}
    if music_demuxer:
        rspec["music_demuxer"] = music_demuxer
    if skipped:
        rspec["skipped"] = skipped
    if n_proxy:
        rspec["proxied"] = n_proxy
    fps_now = None
    if rspec["fps"] == "source" and portable:   # 本机出片：服务器上可能没有原片 → 按识别结果里的帧率定（与 resolve_fps 同口径）
        fps_now = _fps_from_probe(shots_in, by_id)
    elif rspec["fps"] == "source":  # 「跟随原片」成片前先按素材定帧率 → 每个平台按自己的范围各出一版（原片 120 → 原版 120）
        fn = getattr(_mod("short_video"), "resolve_fps", None)
        if callable(fn):
            try:
                fps_now = await asyncio.to_thread(fn, shots)
            except Exception:  # noqa: BLE001 读不出素材帧率：成片模块自己会按老口径处理（或报素材读不出）
                fps_now = None
    _output_spec(rspec, spec, draft, eff if eff is not None else await effective_media(eid, draft), fps=fps_now)
    return rspec, spec, used


async def default_end_card(draft: dict[str, Any]) -> dict[str, Any] | None:
    """规格里没写片尾卡时成片用的那一张（对话剪辑起剪辑描述时也照这个写进去·两处同一份）。
    TikTok 发布规范：应用不得在发到 TikTok 的内容里加入品牌名/标志/水印——自动加的片尾卡也算。
    选了 TikTok 的草稿默认不加（任何入口排的成片都一样·显式要片尾卡的仍照给，到 TikTok 会被拦并说明）；
    其余 = 企业名（查不到用标题）。"""
    if "tiktok" in (draft.get("channels") or []):
        return None
    name = ""
    try:
        from poc_pharma.shared import webauth
        name = str(await webauth.get_enterprise_name(int(draft["eid"])) or "")
    except Exception:  # noqa: BLE001
        name = ""
    title = cs._clean_text(name or draft.get("title"), 40)
    return {"title": title, "subtitle": ""} if title else None


def _hw_pref() -> str:
    return "cpu" if (os.getenv("CONTENT_HWENC") or "auto").strip().lower() == "off" else "auto"


def _output_spec(rspec: dict[str, Any], spec: dict[str, Any], draft: dict[str, Any],
                 eff: dict[str, dict[str, Any]] | None = None, *, fps: str | None = None) -> None:
    """按目标平台把「各出各的 / 出一版兼容」算成成片模块能执行的规格（就地写进 rspec）：
    同一合成域（8bit SDR / 10bit / HLG / PQ）的平台共用一次合成、各编各的；不同域另起一组放 rspec["also"]。
    eff = 素材识别合并结果（effective_media）：HDR / 慢放 / 去挤压 / Log 按它来；人工在成片里的逐镜头设置优先。
    fps = 「跟随原片」成片前按素材算好的帧率键：成片按它合成（不再交给成片模块按平台下限整体抬），各平台那一版按自己的
    帧率范围换算（每一路的 fps）。帧率超出平台范围的只改那个平台那一版，所选帧率没有平台用上 → 另出成片原版（主版本）。"""
    eid, did = int(draft["eid"]), int(draft["id"])
    by_id = _media_by_id(draft)
    channels = [c for c in draft.get("channels") or [] if c]
    plan = vp.plan_outputs(spec, channels, fps=fps)
    try:
        cur_fps = None if str(rspec.get("fps")) in vp.FPS_MODES else vp.parse_fps(rspec.get("fps") or 30)
    except vp.PresetError:
        cur_fps = None
    if plan.get("fps") and plan["fps"] != cur_fps:
        # 合成帧率 = 选路定的（「跟随原片」按素材算好的；「出一版兼容」= 所有平台都收的那一个）——老草稿整数 30 等原样不动
        rspec["fps"] = plan["fps"]
    # 镜头：慢放 / 去挤压 / 旋转 / 色彩 / LUT（识别结果有就用，人工在成片里的设置优先）
    conform = spec.get("conform") or "auto"
    lut_ref = spec.get("lut")
    lut_path = None
    if lut_ref:
        ok = video_lut.ref_ok(cs.media_dir(eid, did, create=False), lut_ref)
        if ok is None:
            raise cs.ContentError("LUT 文件找不到了，请重新上传")
        lut_path = str(cs.media_dir(eid, did, create=False) / ok["name"])
    scope = spec.get("lut_scope") or "log"
    stored = spec.get("shots") or [{"media_id": m["id"]} for m in draft.get("media") or []
                                   if isinstance(m, dict) and m.get("kind") in ("image", "video")]
    stored = [x for x in stored if usable_media(by_id.get(str(x.get("media_id"))))]
    for shot, st in zip(rspec["shots"], stored, strict=False):
        if shot.get("kind") != "video":
            continue
        h = effective_shot((eff or {}).get(str(st.get("media_id"))))
        if st.get("rotate"):
            shot["rotate"] = int(st["rotate"])
        if st.get("speed"):
            shot["speed"] = float(st["speed"])
        elif "speed" in h and (h["speed"] >= 0.99 or conform != "off"):
            shot["speed"] = h["speed"]           # 识别出的慢放（conform=off 时不慢放）/ 机内已变速（=1·「全部慢放」也不再变）
        if h.get("desqueeze"):
            shot["desqueeze"] = h["desqueeze"]
        if h.get("color"):
            shot["color"] = h["color"]
        is_log = st["log"] if isinstance(st.get("log"), bool) else bool(h.get("log"))
        if lut_path and (scope == "all" or is_log):
            shot["lut"] = lut_path              # 用户自己的 LUT 优先
        elif h.get("log_restore") and st.get("log") is not False:
            shot["log"] = h["log_restore"]      # 渲染容器在时 OCIO 内置变换还原（不在 = 成片模块原样出）
            rspec["log_look"] = str(h.get("log_look") or video_log.look())
    fm = spec.get("frame_mode") == "source"
    sf = spec.get("source_fit") or "original"
    common: dict[str, Any] = {"fps_min": vp.fps_min(channels), "encoder": _hw_pref(), "conform": conform}
    if spec.get("anamorphic"):
        common["anamorphic"] = float(spec["anamorphic"])
    if fm and sf == "desqueeze":
        common["source_desqueeze"] = True
    if fm and sf == "scope_matte":
        common["matte"] = {"container": spec.get("matte_in") or "16:9"}
    groups = vp.groups(plan)
    base_fps = plan.get("fps") or cur_fps

    def encs(g: list[dict[str, Any]]) -> list[dict[str, Any]]:
        # 每一路只在帧率跟成片帧率不同时才带 fps（平台上限 / 下限换算过的那几路·其余与以前逐字节相同）
        return [{"name": e["name"], "short_side": e["short_side"], "codec": e["codec"], "bit_depth": e["bit_depth"],
                 "hdr": e["hdr"], "rate": e["rate"], "audio_kbps": e["audio_kbps"],
                 **({"fps": e["fps"]} if e.get("fps") and e["fps"] != base_fps else {})} for e in g]

    rspec.update(common)
    rspec["encodes"] = encs(groups[0])
    rspec["short_side"] = max(e["short_side"] for e in groups[0])
    rspec["variant_map"] = dict(plan["per_platform"])
    rspec["output_notes"] = list(plan["notes"])
    also = []
    for g in groups[1:]:
        also.append({**{k: v for k, v in rspec.items() if k not in ("encodes", "short_side", "also")},
                     "encodes": encs(g), "short_side": max(e["short_side"] for e in g)})
    if also:
        rspec["also"] = also


def render_budget_s(rspec: dict[str, Any]) -> float:
    """这一单成片的超时（秒）：基准 = 1080×1920·30 帧·180 秒在 RENDER_TIMEOUT_S 内；4K / 60 帧 / 多组合成 / HDR 按工作量放宽，
    最多 6 倍（超时只用来兜住卡死，不是限速）。"""
    total = sum(float(s.get("dur") or 3.0) for s in rspec.get("shots") or [])
    try:     # 47～60 帧按 60 算、更低按 30 算（与以前同）；高于 60 按实际帧数（119.88 ≈ 4 倍于 30 帧）
        fr = float(vp.fps_fraction(vp.parse_fps(rspec.get("fps")))) if str(rspec.get("fps")) not in vp.FPS_MODES else 30.0
    except vp.PresetError:
        fr = 30.0
    fps = fr if fr > 60.5 else (60.0 if fr >= 47 else 30.0)
    work = 0.0
    for g in [rspec, *(rspec.get("also") or [])]:
        ss = int(g.get("short_side") or 1080)
        hdr = any((e.get("hdr") or "sdr") != "sdr" for e in g.get("encodes") or [])
        n = max(1, len(g.get("encodes") or []))
        work += (ss / 1080.0) ** 2 * (fps / 30.0) * (2.0 if hdr else 1.0) * (1 + 0.35 * (n - 1))
    factor = work * max(total, 1.0) / MAX_TOTAL_SECONDS
    return RENDER_TIMEOUT_S * max(1.0, min(6.0, factor))


def _call_render(spec: dict[str, Any], workdir: Path, progress: Any,
                 stop: threading.Event | None = None) -> dict[str, Any]:
    fn = _mod("short_video").render
    kw: dict[str, Any] = {}
    try:
        params = inspect.signature(fn).parameters
        if "progress" in params:
            kw["progress"] = progress
        if "stop" in params and stop is not None:
            kw["stop"] = stop
    except (TypeError, ValueError):
        pass
    res = fn(spec, str(workdir), **kw)
    if inspect.iscoroutine(res):
        res = asyncio.run(res)
    if not isinstance(res, dict):
        raise RuntimeError("bad render result")
    return res


def _call_render_all(rspec: dict[str, Any], workdir: Path, progress: Any,
                     stop: threading.Event | None = None) -> dict[str, Any]:
    """主组 + 另起的合成组依次成片（同一工作线程·同一次超时 / 叫停）。返回主组结果，另起组的结果放 "_also"。"""
    groups = [rspec, *(rspec.get("also") or [])]
    n = len(groups)
    out: dict[str, Any] = {}
    also: list[tuple[dict[str, Any], Path, dict[str, Any]]] = []
    for i, g in enumerate(groups):
        if stop is not None and stop.is_set():
            raise TimeoutError("render stopped")
        sub = workdir if i == 0 else workdir / f"g{i}"
        sub.mkdir(parents=True, exist_ok=True)

        def _prog(frac: Any, _i: int = i) -> None:
            if progress is not None:
                try:
                    progress((_i + float(frac)) / n)
                except (TypeError, ValueError):
                    pass

        res = _call_render({k: v for k, v in g.items() if k != "also"}, sub, _prog, stop)
        if i == 0:
            out = res
        else:
            also.append((g, sub, res))
    if also:
        out = {**out, "_also": also}
    return out


def _resolve_out(v: Any, workdir: Path) -> Path | None:
    if not v:
        return None
    p = Path(str(v))
    if not p.is_absolute():
        p = workdir / p
    return p if p.is_file() else None


# ── 成片失败的人话──────────────────────────────────────
# 原来成片模块的规格错误/处理错误一律换成「成片失败，请稍后重试」——员工不知道是哪张图坏了、该怎么改。
# 现在：规格错误里人能自己改的（素材格式/像素/镜头数/总时长）原话照给，文件名换成员工上传时的名字（绝不露服务器上的
# 文件名与路径）；只跟内部接口有关的（路径/参数格式）仍给通用话。模板与前端 i18n 词典里的句型逐字一致（{x}=素材名·{n}=数字）。
_GENERIC_FAIL = "成片失败，请稍后重试"
_SPEC_HUMAN: tuple[str, ...] = (
    "视频格式不支持（请用 MP4/MOV/MXF/MTS/MKV/WebM/AVI 等常见格式）：{x}",
    "音乐文件格式不支持（请用 MP3/M4A/WAV/AIFF/FLAC/OGG 等常见格式）：{x}",
    "视频读不出来：{x}",
    "视频里没有画面：{x}",
    "视频画面尺寸读不出来：{x}",
    "图片打不开（请用 JPG/PNG/WebP/HEIC）：{x}",
    "图片像素太多，请压缩后再传：{x}",
    "图片打不开：{x}",
    "画幅不在可选范围内",
    "帧率不在可选范围内",
    "变形倍率不在可选范围内",
    "LUT 文件不对，请重新上传 .cube 文件",
    "至少要有一个镜头",
    "镜头最多 {n} 个",
    "第 {n} 个镜头格式不对",
    "成片总长不能超过 {n} 秒",
    "有素材要用视频引擎增强版才能处理，增强版现在不在，请稍后再试或请管理员检查",
)
_UNNAMED = "未命名素材"
# 处理过程出错（RenderError）里对人有用的：服务器缺组件/字体（找管理员）、视频素材解不开（换一个视频）
_RENDER_HUMAN: dict[str, str] = {
    "服务器缺少视频处理组件，暂时不能生成视频": "服务器缺少视频处理组件，暂时不能生成视频",
    "服务器缺少中文字体，暂时不能生成带中文字幕的视频": "服务器缺少中文字体，暂时不能生成带中文字幕的视频",
    "视频素材解码失败": "有视频素材读不出来，请换一个视频文件后重新成片",
    "视频素材解码超时": "有视频素材读不出来，请换一个视频文件后重新成片",
    "视频引擎增强版中途断开，这条视频里有只有增强版能处理的素材，请稍后重新成片":
        "视频引擎增强版中途断开，这条视频里有只有增强版能处理的素材，请稍后重新成片",
    "视频引擎增强版缺少这一路需要的编码器，这条视频里有只有增强版能处理的素材，请联系服务商":
        "视频引擎增强版缺少这一路需要的编码器，这条视频里有只有增强版能处理的素材，请联系服务商",
}


def _tpl_re(t: str) -> re.Pattern[str]:
    parts = re.split(r"(\{[nx]\})", t)
    src = "".join(r"(\d+)" if p == "{n}" else "(.+)" if p == "{x}" else re.escape(p) for p in parts)
    return re.compile(f"^{src}$", re.S)


_SPEC_RES: tuple[tuple[str, re.Pattern[str]], ...] = tuple((t, _tpl_re(t)) for t in _SPEC_HUMAN)


def spec_error_text(raw: str, draft: dict[str, Any]) -> str:
    """成片模块的规格错误 → 给人看的话（只出模板里的句子；素材名=员工上传时的名字，查不到就「未命名素材」）。"""
    if "不存在" in raw:
        return "有素材文件找不到了，请重新上传"
    labels = {str(m.get("name")): cs.safe_label(m.get("label")) for m in draft.get("media") or []
              if isinstance(m, dict) and m.get("name")}
    for tpl, rx in _SPEC_RES:
        hit = rx.match(raw)
        if hit is None:
            continue
        if "{x}" in tpl:
            return tpl.replace("{x}", labels.get(hit.group(1).strip()) or _UNNAMED)
        return raw
    return _GENERIC_FAIL


def _fail_text(exc: BaseException, draft: dict[str, Any]) -> str:
    sv = sys.modules.get("poc_pharma.shared.short_video")
    spec_err, render_err = getattr(sv, "SpecError", None), getattr(sv, "RenderError", None)
    if isinstance(exc, cs.ContentError):
        return str(exc)
    if isinstance(exc, TimeoutError):
        return "成片超时，请减少素材或缩短时长后重试"
    if isinstance(exc, ImportError):
        return "成片模块未就绪"
    if isinstance(spec_err, type) and isinstance(exc, spec_err):
        return spec_error_text(str(exc), draft)
    if isinstance(render_err, type) and isinstance(exc, render_err) and str(exc) in _RENDER_HUMAN:
        return _RENDER_HUMAN[str(exc)]
    print(f"[content] 成片失败 draft={draft.get('id')}: {type(exc).__name__}: {exc} "
          f"{str(getattr(exc, 'detail', '') or '')[:300]}")
    return _GENERIC_FAIL


async def _dispatch(draft: dict[str, Any]) -> bool:
    """本机出片派单钩子（shared/local_render.maybe_dispatch）：True = 派给员工电脑 / 等电脑上线（服务器不做）。模块不在 / 出
    任何意外 → False（服务器照旧出片）。"""
    try:
        from poc_pharma.shared import local_render
    except Exception:  # noqa: BLE001
        return False
    return bool(await local_render.maybe_dispatch(draft))


async def _drop_dir_if_gone(eid: int, did: int) -> None:
    """成片期间草稿被删了：成片线程会把目录重新建出来（mkdir parents）——查实草稿已不在才整目录删掉。"""
    try:
        gone = await cs._backend.get(eid, did) is None
    except Exception:  # noqa: BLE001 查不到就不动（绝不在不确定时删客户目录）
        return
    if gone:
        cs.remove_media_dir(eid, did)


async def _run_render(draft: dict[str, Any]) -> None:
    """做一条已认领的成片。超时 = 叫停工作线程（成片模块逐帧看 stop、杀掉 ffmpeg）并等它真停下（最多 STOP_GRACE_S）再放下一条；
    进度/结果只写回「本次」认领（run 号 + 开始时间都对得上、仍在成片中）——超时后旧线程的进度回调不会再把「失败」改回「
    成片中」（原来草稿卡死到 main 重启，下一条排在旧线程后面连锁超时）。"""
    eid, did = int(draft["eid"]), int(draft["id"])
    loop = asyncio.get_running_loop()
    r0 = dict((draft.get("video") or {}).get("render") or {})
    run, started = str(r0.get("run") or ""), str(r0.get("started_at") or "")
    stop = threading.Event()
    last = [0.0]

    async def _mark(patch: dict[str, Any], *, touch: bool = False) -> None:
        with contextlib.suppress(Exception):
            await cs.render_mark(eid, did, run, started, patch, touch=touch)

    def _progress(frac: Any) -> None:   # 成片模块在工作线程里回调：节流写进度；已叫停 = 一个字都不再写
        if stop.is_set():
            return
        now = time.monotonic()
        if now - last[0] < PROGRESS_EVERY_S:
            return
        last[0] = now
        try:
            pct = int(max(10, min(95, float(frac) * 100)))
        except (TypeError, ValueError):
            return
        asyncio.run_coroutine_threadsafe(_mark({"progress": pct}), loop)

    work: Path | None = None
    fut: asyncio.Future[dict[str, Any]] | None = None
    preview = r0.get("mode") == "preview"     # 对话剪辑：低清草稿预览（产物只进 video.preview）
    _RUNNING[(eid, did)] = stop
    try:
        async with _SEM:
            try:
                draft = await _adopt_media(draft)
                # 本机出片：先问派单——派给员工电脑上的应用端 / 等电脑上线 → 服务器不做（派单开关关着 = 逐字节同以前）
                if await _dispatch(draft):
                    return
                # 服务端在我们这里（hosted）：服务器出片要扣积分 → 先查积分（与网关 402 / 透支封顶同一个判定）；私有化恒放行、不碰库
                from poc_pharma.shared import compute_billing
                if not await compute_billing.allowed(eid):
                    raise cs.ContentError(compute_billing.MSG["no_points_render"])
                # 草稿预览：识别结果只读这一次——成片用它、预览指纹也记它（成片期间有人改点选 → 归位时对不上 → 按最新的重出）
                eff0 = await effective_media(eid, draft) if preview else None
                rspec, spec_store, _used = await _render_spec(draft, eff0, proxies=preview)
                if preview:
                    preview_spec(rspec)
                work = cs.media_dir(eid, did) / "_render"
                shutil.rmtree(work, ignore_errors=True)
                work.mkdir(parents=True, exist_ok=True)
                fut = loop.run_in_executor(None, functools.partial(_call_render_all, rspec, work, _progress, stop))
                res = await asyncio.wait_for(asyncio.shield(fut), timeout=render_budget_s(rspec))
                if preview:
                    done = await _install_preview(draft, res, work, r0, eff0, proxied=int(rspec.get("proxied") or 0))
                else:
                    done = await _install_outputs(draft, res, work, rspec, spec_store, r0)
                if done:     # 真归位了才计费（作废 / 被改动丢掉的不收·hosted 才收·私有化不碰库）
                    dur = _f(res.get("duration"), 0, 3600) or sum(float(s.get("dur") or 0) for s in rspec["shots"])
                    await compute_billing.charge_render(eid, rspec, float(dur))
            finally:
                stop.set()
                if fut is not None and not fut.done():
                    with contextlib.suppress(BaseException):
                        await asyncio.wait_for(asyncio.shield(fut), timeout=STOP_GRACE_S)
                if fut is not None and fut.done() and not fut.cancelled():
                    fut.exception()       # 取走线程里的异常（超时后它会以「已取消」退出）
                if work is not None:
                    shutil.rmtree(work, ignore_errors=True)   # 失败/超时也不留 _render/（原来只在成功时清）
    except Exception as exc:  # noqa: BLE001 失败如实写进状态，界面显示「成片失败」与原因
        await _mark({"state": "failed", "error": _fail_text(exc, draft), "finished_at": _now()}, touch=True)
    finally:
        _RUNNING.pop((eid, did), None)
        await _drop_dir_if_gone(eid, did)


async def _install_outputs(draft: dict[str, Any], res: dict[str, Any], work: Path, rspec: dict[str, Any],
                           spec_store: dict[str, Any], r0: dict[str, Any]) -> bool:
    """成片产物归位 + 写库（带「仍是本次成片 + updated_at 仍是刚读到的那一版」条件）。返回 True = 真归位了（hosted 据此计费）；
    False = 这次成片已作废 / 草稿已删（产物丢掉）。"""
    eid, did = int(draft["eid"]), int(draft["id"])
    run, started = str(r0.get("run") or ""), str(r0.get("started_at") or "")
    mp4 = _resolve_out(res.get("mp4"), work)
    if mp4 is None:
        raise RuntimeError("no mp4")
    cur = await cs._backend.get(eid, did)
    if cur is None:
        return False   # 成片期间草稿被删了（目录由 _run_render 收尾时清）——不能先建目录再判断
    cr = (cur.get("video") or {}).get("render") or {}
    if cr.get("state") != "running" or str(cr.get("run") or "") != run or str(cr.get("started_at") or "") != started:
        return False   # 这次成片已被作废（删了镜头素材/重新排了成片）：产物丢掉，库里的现状不动
    if r0.get("job") and str(cr.get("job") or "") != str(r0.get("job")):
        return False   # 派给员工电脑的任务在核对期间换了人（新任务号）——旧任务号的成片不归位
    if ((cur.get("video") or {}).get("spec") or {}) != ((draft.get("video") or {}).get("spec") or {}) \
            or cur["status"] not in (cs.EDITABLE - {"pending", "approved"}):
        raise cs.ContentError("成片期间内容有改动，请重新成片")
    ddir = cs.media_dir(eid, did)
    patch: dict[str, Any] = {}
    installed: list[Path] = []
    moved: dict[str, str] = {}   # 临时目录旧路径 → 归位后新路径（时间线里的路径照此改写）

    def _install(src: Path, stem: str, ext: str, sha: str) -> str:
        name = f"{stem}_{sha[:10]}.{ext}"
        shutil.move(str(src), ddir / name)
        installed.append(ddir / name)
        moved[str(src)] = str(ddir / name)
        return cs.rel_path(eid, did, name)

    sha = await asyncio.to_thread(_sha256_file, mp4)
    patch["mp4"], patch["mp4_sha256"] = _install(mp4, "video", "mp4", sha), sha
    srt = _resolve_out(res.get("srt"), work)
    patch["srt"] = _install(srt, "subs", "srt", sha) if srt is not None else None
    cover = _resolve_out(res.get("cover"), work)
    patch["cover"] = patch["cover_sha256"] = None
    if cover is not None:
        ext = cover.suffix.lower().lstrip(".")
        csha = await asyncio.to_thread(_sha256_file, cover)
        patch["cover"] = _install(cover, "cover", ext if ext in ("jpg", "png", "webp") else "jpg", csha)
        patch["cover_sha256"] = csha
    tl = res.get("timeline")
    patch["timeline"] = None
    patch["aux"] = []
    if isinstance(tl, dict):
        # 时间线里引用的成片附带文件（片尾卡图、配乐）也在临时目录里：一起归位并改写路径，否则临时目录一删，之后导出剪辑工程包
        # 就找不到它们（真联调抓到）。已归位的成片/字幕/封面也在 moved 里——时间线 outputs 指向它们，一并改写。

        def _fix(o: Any) -> Any:
            if isinstance(o, dict):
                return {k: _fix(x) for k, x in o.items()}
            if isinstance(o, list):
                return [_fix(x) for x in o]
            if isinstance(o, str) and o.startswith(str(work) + "/"):
                src = Path(o)
                if o not in moved and src.is_file() and src.parent == work:
                    stem = re.sub(r"[^a-z0-9_]", "_", src.stem.lower())[:40] or "file"
                    name = f"aux_{sha[:10]}_{stem}{src.suffix.lower()}"
                    shutil.move(str(src), ddir / name)
                    installed.append(ddir / name)
                    moved[o] = str(ddir / name)
                    patch["aux"].append(cs.rel_path(eid, did, name))
                return moved.get(o, o)
            return o
        tl = _fix(tl)
        tname = f"timeline_{sha[:10]}.json"
        (ddir / tname).write_text(json.dumps(tl, ensure_ascii=False), encoding="utf-8")
        installed.append(ddir / tname)
        patch["timeline"] = cs.rel_path(eid, did, tname)
    elif tl:
        tp = _resolve_out(tl, work)
        if tp is not None:
            patch["timeline"] = _install(tp, "timeline", "json", sha)
    dur = res.get("duration")
    if dur is None and isinstance(tl, dict):
        dur = tl.get("duration")
    patch["duration"] = _f(dur, 0, 3600) or round(sum(s["dur"] for s in rspec["shots"]), 2)
    # 每路输出的实际规格 + 按平台各出一版（成片记录按平台存：video.variants[平台] = 这个平台发哪一个文件）
    patch["mp4_size"] = (ddir / patch["mp4"].rsplit("/", 1)[-1]).stat().st_size
    raw_encs = res.get("encodes")
    encs: dict[str, Any] = raw_encs if isinstance(raw_encs, dict) else {}
    prim = str(((rspec.get("encodes") or [{}])[0] or {}).get("name") or next(iter(encs), "e0"))
    raw_first = encs.get(prim)
    first: dict[str, Any] = raw_first if isinstance(raw_first, dict) else {}
    patch["out"] = _out_summary(first.get("info"), rspec, res)
    groups: list[tuple[dict[str, Any], Path, dict[str, Any]]] = [(rspec, work, res), *(res.get("_also") or [])]
    files: dict[str, tuple[str, str, int, dict[str, Any]]] = {   # 编码名 → (相对路径, 指纹, 大小, 规格)
        prim: (patch["mp4"], sha, patch["mp4_size"], patch["out"])}
    for g, sub, gres in groups:
        raw_g = gres.get("encodes")
        gencs: dict[str, Any] = raw_g if isinstance(raw_g, dict) else {}
        for name, d in gencs.items():
            if not isinstance(d, dict) or (g is rspec and name == prim):
                continue
            src = _resolve_out(d.get("mp4"), sub)
            if src is None:
                continue
            vsha = await asyncio.to_thread(_sha256_file, src)
            vname = f"video_{vsha[:10]}.mp4"
            if not (ddir / vname).is_file():
                shutil.move(str(src), ddir / vname)
                installed.append(ddir / vname)
            files[name] = (cs.rel_path(eid, did, vname), vsha, (ddir / vname).stat().st_size,
                           _out_summary(d.get("info"), g, gres))
    raw_map = rspec.get("variant_map")
    vmap: dict[str, Any] = raw_map if isinstance(raw_map, dict) else {}
    variants = {}
    for plat, name in vmap.items():
        hit = files.get(str(name))
        if hit is not None:
            variants[plat] = {"mp4": hit[0], "mp4_sha256": hit[1], "mp4_size": hit[2], **hit[3]}
    # 只有平台拿到的不是主版本那个文件才存（所有平台同一版 = 不存：内容指纹与以前逐字节相同）。主版本可以是「成片原版」（如
    # 119.88 帧·不归任何平台）——这时哪怕只勾了一个平台，它那一版（59.94）也和主版本不同，必须存
    patch["variants"] = variants if any(v["mp4_sha256"] != sha for v in variants.values()) else None
    patch["rendered_at"] = _now()
    patch["package"] = patch["package_for"] = None   # 旧工程包随成片作废
    patch["spec"] = spec_store   # 回写自动字幕/片尾卡（之后的安全闸会查它们）
    patch["rendered_spec"] = cs.spec_hash(spec_store)   # 成片对应的规格（规格再变而没重做 → 安全闸拦）
    patch["render"] = {**r0, "state": "done", "progress": 100, "error": "", "finished_at": _now()}
    if rspec.get("skipped"):   # 有原片（RAW 等）没用上：界面在成片卡里说一句（数量 + 名字）
        patch["render"]["skipped"] = list(rspec["skipped"])[:20]
    shutil.rmtree(work, ignore_errors=True)
    out = await cs._backend.update(eid, did, {"video": patch, "status": "draft", "guard": None},
                                   expect_status=[cur["status"]], expect_updated_at=cur.get("updated_at"),
                                   merge_video=True)
    if out is None:   # 读完到写库这一刻被人改了（如删了素材）：新文件作废，库里的现状原样不动
        for f in installed:
            f.unlink(missing_ok=True)
        raise cs.ContentError("成片期间内容有改动，请重新成片")
    _cleanup_outputs(ddir, out)
    return True


def _out_summary(info: Any, rspec: dict[str, Any], res: dict[str, Any]) -> dict[str, Any]:
    """一路成片的实际规格（ffprobe 回读）摘要；成片模块没给（替身 / 旧模块）就按规格填。"""
    i = info if isinstance(info, dict) else {}
    enc0 = (rspec.get("encodes") or [{}])[0] if isinstance(rspec.get("encodes"), list) else {}
    fps = str(i.get("fps") or "")
    if not fps and isinstance(res.get("rate"), list):
        fps = "/".join(str(x) for x in res["rate"])
    return {"w": int(i.get("w") or 0), "h": int(i.get("h") or 0), "fps": fps,
            "codec": str(i.get("codec") or enc0.get("codec") or "h264"),
            "bit_depth": int(i.get("bit_depth") or enc0.get("bit_depth") or 8),
            "hdr": {"arib-std-b67": "hlg", "smpte2084": "pq"}.get(str(i.get("color_transfer") or ""),
                                                                 str(enc0.get("hdr") or "sdr")),
            "bit_rate": int(i.get("bit_rate") or 0), "encoder": str(i.get("encoder_family") or "cpu"),
            "aspect": str(res.get("aspect") or rspec.get("aspect") or "")}


# ── 对话剪辑路 A v1：低清草稿预览 + 按库里规格原样排队（预览 / 终版同一份规格）──────────────
def preview_spec(rspec: dict[str, Any]) -> None:
    """成片规格就地改成低清草稿预览：一路 H.264 8bit SDR、短边 PREVIEW_SHORT、草稿画质、CPU、不按平台分版本。
    画面内容（镜头 / 入出点 / 速度 / 转场 / 字幕 / 画幅 / 配乐 / 片尾）与终版是同一份规格，只是更小更快。"""
    short = max(120, min(1080, int(PREVIEW_SHORT))) // 2 * 2
    rspec.pop("also", None)
    rspec["short_side"] = short
    rspec["quality"] = "draft"
    rspec["encoder"] = "cpu"
    rspec["encodes"] = [{"name": "e0", "short_side": short, "codec": "h264", "bit_depth": 8, "hdr": "sdr",
                         "rate": None, "audio_kbps": 128}]
    rspec["variant_map"] = {}
    rspec["output_notes"] = []


def media_intent(draft: dict[str, Any], eff: dict[str, dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    """这条草稿镜头里用到的视频素材，经素材识别合并（effective_media·人工点选 > 同机型记忆 > 自动识别）后成片真正会用的那几项：
    色彩（HDR 色调映射 / Log）、帧率意图（慢放 / 机内已变速 / 延时）、镜头（变形去挤压）、可变帧率——= effective_shot 的结果，
    按素材 id 排好。只取成片会吃的项：改机型、选了和自动识别一样的值（来源从「自动」变「人工」）这类不改变画面的，结果不变。
    没用上的素材、图片、还没识别完的不列；什么都没有 → {}。"""
    if not eff:
        return {}
    v = draft.get("video") or {}
    raw_spec = v.get("spec")
    spec: dict[str, Any] = raw_spec if isinstance(raw_spec, dict) else {}
    by_id = _media_by_id(draft)
    shots = spec.get("shots") or [{"media_id": m.get("id")} for m in draft.get("media") or []
                                  if isinstance(m, dict) and m.get("kind") in ("image", "video")]
    out: dict[str, dict[str, Any]] = {}
    for s in shots:
        mid = str((s or {}).get("media_id") or "") if isinstance(s, dict) else ""
        if mid in out or (by_id.get(mid) or {}).get("kind") != "video":
            continue
        h = effective_shot(eff.get(mid))
        if h:
            out[mid] = h
    return out


def media_intent_digest(draft: dict[str, Any], eff: dict[str, dict[str, Any]] | None) -> str:
    """media_intent 的稳定指纹（键排序的紧凑 JSON 取 sha256）；没有任何识别结果 → 空串。"""
    mi = media_intent(draft, eff)
    if not mi:
        return ""
    raw = json.dumps(mi, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def render_key(draft: dict[str, Any], eff: dict[str, dict[str, Any]] | None = None) -> str:
    """一条草稿「成片会长什么样」的输入指纹（草稿预览对不对得上当前内容就看它）：规格 + 用到的素材文件 + 语言 + 目标平台（平
    台影响帧率下限与默认片尾卡）+ 规格里没写死时才起作用的正文（自动字幕）/ 标题（默认片尾卡）+ ：镜头用到的素材经识别
    合并后成片会用的那几项（eff = effective_media 的结果·media_intent_digest）——有人在素材识别里改了色彩 / 帧率意图 /
    镜头（含同机型记忆），这一版预览就对不上了。eff 不给或没有任何识别结果时与以前逐字节相同（只有图片的草稿、识别还没
    跑完的老预览不会无故过期）。不含成片进度、审批状态、机型这类不改变画面的识别项。"""
    v = draft.get("video") or {}
    raw_spec = v.get("spec")
    spec: dict[str, Any] = raw_spec if isinstance(raw_spec, dict) else {}
    canon: dict[str, Any] = {
        "spec": spec,
        "media": [[str(m.get("id") or ""), str(m.get("sha256") or "")] for m in draft.get("media") or []
                  if isinstance(m, dict)],
        "lang": str(draft.get("lang") or "zh"), "channels": sorted(str(c) for c in draft.get("channels") or []),
    }
    if (not spec.get("captions") or spec.get("captions_auto")) and spec.get("auto_captions", True):
        canon["body"] = str(draft.get("body") or "")
    if "end_card" not in spec:
        canon["title"] = str(draft.get("title") or "")
    dig = media_intent_digest(draft, eff)
    if dig:
        canon["media_intent"] = dig
    raw = json.dumps(canon, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def preview_fresh(draft: dict[str, Any], eff: dict[str, dict[str, Any]] | None = None) -> bool:
    """草稿预览是按当前内容出的（规格 / 素材 / 正文 / 素材识别里成片会用的那几项…都没变过）。
    eff = 现在的素材识别合并结果（effective_media）——界面、出终版前的核对都要传（不传 = 只按内容核对）。"""
    p = (draft.get("video") or {}).get("preview")
    return isinstance(p, dict) and bool(p.get("mp4")) and str(p.get("key") or "") == render_key(draft, eff)


def preview_stale_reason(draft: dict[str, Any], eff: dict[str, dict[str, Any]] | None = None) -> str:
    """草稿预览为什么过期：media = 剪辑与内容都没动，只是素材的色彩 / 帧率意图 / 镜头（识别结果或人工点选）变了；
    edit = 剪辑 / 素材 / 正文等内容变了；"" = 没有预览或没过期。老预览没记 key_base → 一律按 edit。"""
    p = (draft.get("video") or {}).get("preview")
    if not isinstance(p, dict) or not p.get("mp4") or preview_fresh(draft, eff):
        return ""
    return "media" if str(p.get("key_base") or "") == render_key(draft) else "edit"


async def _install_preview(draft: dict[str, Any], res: dict[str, Any], work: Path, r0: dict[str, Any],
                           eff: dict[str, dict[str, Any]] | None = None, *, proxied: int = 0,
                           where: str | None = None) -> bool:
    """草稿预览产物归位：只写 video.preview + 本次成片状态，**不动状态 / 安全闸报告 / 终版 / 内容指纹**（预览不是内容改动·不
    能发布）。预览期间剪辑又改了、或素材识别的点选改了（渲染输入指纹变了）→ 丢掉这一版、按最新的再排一次（不算失败）；
    草稿被删 / 本次成片已作废 → 什么都不写。eff = 这次成片用的素材识别结果（不给 = 现读）。预览记 key（含识别结果）+
    key_base（只按内容）：过期时据此分辨是「剪辑改了」还是「只是素材设置变了」。where=desktop = 员工电脑出的预览（终版
    核对时只算「自洽」参照·见 local_render._visual_check）。返回 True = 真写进去了（hosted 据此计费）。"""
    eid, did = int(draft["eid"]), int(draft["id"])
    run, started = str(r0.get("run") or ""), str(r0.get("started_at") or "")
    mp4 = _resolve_out(res.get("mp4"), work)
    if mp4 is None:
        raise RuntimeError("no mp4")
    if eff is None:
        eff = await effective_media(eid, draft)
    key, key_base = render_key(draft, eff), render_key(draft)
    ddir = cs.media_dir(eid, did)
    sha = await asyncio.to_thread(_sha256_file, mp4)
    name = f"preview_{sha[:10]}.mp4"
    shutil.move(str(mp4), ddir / name)
    installed = [ddir / name]
    cover = _resolve_out(res.get("cover"), work)
    cname = None
    if cover is not None:
        cname = f"preview_{sha[:10]}_cover.jpg"
        shutil.move(str(cover), ddir / cname)
        installed.append(ddir / cname)
    dur = _f(res.get("duration"), 0, 3600)
    settled = False     # True = 不用写了（草稿没了 / 本次成片已作废 / 已按最新内容重新排队）
    for _ in range(4):
        cur = await cs._backend.get(eid, did)
        if cur is None:
            settled = True
            break
        cr = (cur.get("video") or {}).get("render") or {}
        if cr.get("state") != "running" or str(cr.get("run") or "") != run \
                or str(cr.get("started_at") or "") != started \
                or (bool(r0.get("job")) and str(cr.get("job") or "") != str(r0.get("job"))):   # E-03：任务换了人
            settled = True
            break
        if render_key(cur, await effective_media(eid, cur)) != key:
            from poc_pharma.shared import local_render as lr
            # 与 local_render._changed 同一套清法（审计 G-Y4）：派单键全清、状态回 queued；run / started_at / finished_at 去掉
            again = {k: v for k, v in cr.items() if k not in ("run", "started_at", "finished_at")}
            again.update(lr.requeue_patch())
            if await cs._backend.update(eid, did, {"video": {"render": again}}, merge_video=True,
                                        expect_updated_at=cur.get("updated_at")) is not None:
                kick()
                settled = True
                break
            continue
        rev = int(((cur.get("video") or {}).get("edit") or {}).get("rev") or 0)
        prev = {"mp4": cs.rel_path(eid, did, name), "mp4_sha256": sha,
                "cover": cs.rel_path(eid, did, cname) if cname else None, "duration": dur,
                "key": key, "key_base": key_base, "rev": rev, "rendered_at": _now(), "short_side": int(PREVIEW_SHORT)}
        if proxied:
            prev["proxied"] = int(proxied)   # 几个镜头用了代理文件（终版回原片）
        if where:
            prev["where"] = str(where)       # 员工电脑出的预览（服务器出的不写这一项·与以前逐字节相同）
        done = {**cr, "state": "done", "progress": 100, "error": "", "finished_at": _now()}
        out = await cs._backend.update(eid, did, {"video": {"preview": prev, "render": done}}, merge_video=True,
                                       expect_updated_at=cur.get("updated_at"))
        if out is not None:
            _cleanup_outputs(ddir, out)
            return True
    for f in installed:
        f.unlink(missing_ok=True)
    if not settled:
        raise cs.ContentError("预览期间内容有改动，请重新出预览")
    return False


async def queue_exact(draft: dict[str, Any], mode: str) -> dict[str, Any]:
    """按库里现有规格**原样**排队（不重新规整）：对话剪辑的草稿预览 / 终版用——两次成片必须是同一份规格。
    mode=preview：只写成片状态（不改状态、不清终版）；mode=final：与 queue_render 同口径（清旧产物、回草稿、清安全闸报告）。
    已经在排队 / 在做 → 原样返回（调用方看 render.mode 判断是不是自己要的那种）。"""
    d = draft
    if d["status"] not in cs.EDITABLE:
        raise cs.InvalidTransitionError("已发布的内容不能重新成片")
    if d["status"] == "pending" or (mode == "preview" and d["status"] == "approved"):
        raise cs.InvalidTransitionError("审批中的内容不能重新成片，请先修改内容")
    if (d.get("results") or {}).get("publishing"):
        raise cs.InvalidTransitionError("正在发布中，请稍后再改")
    rs = ((d.get("video") or {}).get("render") or {}).get("state")
    if rs in ("queued", "running"):
        return d
    visual = [m for m in d.get("media") or [] if isinstance(m, dict) and m.get("kind") in ("image", "video")]
    if not visual:
        raw_only = any(isinstance(m, dict) and m.get("kind") == "transcode" for m in d.get("media") or [])
        raise cs.ContentError(TRANSCODE_ONLY if raw_only else "先上传至少一张图片或一段视频")
    render: dict[str, Any] = {"state": "queued", "progress": 0, "queued_at": _now(), "error": ""}
    fields: dict[str, Any]
    if mode == "preview":
        fields = {"video": {"render": {**render, "mode": "preview"}}}
        expect_status = None
    else:
        fields = {"kind": "video", "video": {"render": render, **{k: None for k in _OUTPUT_KEYS}},
                  "status": "draft", "guard": None}
        expect_status = [d["status"]]
    out = await cs._backend.update(d["eid"], d["id"], fields, expect_status=expect_status,
                                   expect_updated_at=d.get("updated_at"), merge_video=True)
    if out is None:
        raise cs.InvalidTransitionError("这条内容刚被别人改动过，请刷新后再试")
    kick()
    return out


def video_for(draft: dict[str, Any], platform: str) -> dict[str, Any]:
    """这个平台该发哪一个成片文件：{mp4（相对路径）, mp4_sha256, mp4_size, w, h, fps, codec, bit_depth, hdr, …}。按平台各出一
    版时取 video.variants[平台]；没有分版本 / 这个平台是成片后才加的 → 主版本。（给发布适配器、规则表与手机素材包用：
    发布适配器接入这一个函数即可拿到本平台的版本与真实宽高。）宽高 = 成片时 ffprobe 回读的真实像素；之前的老成片没记 →
    按规格画幅在 1080 档算（老成片就是这么出的：9:16=1080×1920 / 16:9=1920×1080 / 1:1=1080×1080），并标 dims="spec"；
    画幅是「按原片」又没记 → 不给宽高。"""
    v = draft.get("video") or {}
    var = (v.get("variants") or {}).get(platform) if isinstance(v.get("variants"), dict) else None
    if isinstance(var, dict) and var.get("mp4"):
        res = dict(var)
    else:
        out = dict(v.get("out") or {}) if isinstance(v.get("out"), dict) else {}
        res = {**out, "mp4": v.get("mp4"), "mp4_sha256": v.get("mp4_sha256"), "mp4_size": v.get("mp4_size")}
    if not (_f(res.get("w"), 0, 1e6) and _f(res.get("h"), 0, 1e6)):
        res.pop("w", None)
        res.pop("h", None)
        raw_spec = v.get("spec")
        spec: dict[str, Any] = raw_spec if isinstance(raw_spec, dict) else {}
        r = vp.ratio_of(str(res.get("aspect") or spec.get("aspect") or "9:16"))
        if r is not None:
            res["w"], res["h"] = vp.frame_size(r, 1080)
            res["dims"] = "spec"
    return res


def _cleanup_outputs(ddir: Path, draft: dict[str, Any]) -> None:
    """删掉库里已不再引用的旧成片产物（只认带指纹前缀的产物文件名 + 作废的工程包 + 没登记的发布转码图）。"""
    keep = cs.referenced_files(draft)
    try:
        for f in ddir.iterdir():
            if f.name not in keep and (_OUTPUT_FILE.match(f.name) or _PUB_FILE.match(f.name)
                                       or f.name == "package.zip"):
                f.unlink(missing_ok=True)
    except OSError:
        pass


# ── 草稿目录残留清扫──────────────────────────────────
SWEEP_EVERY_S = 6 * 3600
RESIDUE_AGE_S = 2 * 3600       # 远大于成片超时 + 叫停宽限：到这个岁数的临时目录/半截压缩包一定没人在用
PUB_FILE_AGE_S = 24 * 3600     # 发布转码图：发布结束一天后清（正在发布的草稿不碰）


async def sweep_residue(now: float | None = None) -> int:
    """清草稿目录里服务端自己留下的残留：崩溃/超时留下的成片临时目录 _render/、工程包临时目录 _pkg/、
    素材包半截文件 .share_*.zip、发布时按平台转码的 pub_*.jpg。只认这几种服务端起的名字——客户素材（m_*）、
    成片产物一概不碰；要查草稿状态（pub 图）时查不到就跳过。返回清掉的个数。"""
    t = time.time() if now is None else float(now)
    try:
        root = cs.content_root()
    except cs.ContentError:
        return 0
    n = 0
    with contextlib.suppress(Exception):   # 分片上传的过期/失败会话（content/_uploads·不在下面的企业目录里）
        from poc_pharma.shared import content_upload
        n += await content_upload.sweep_sessions(t)
    try:
        edirs = [p for p in root.iterdir() if p.name.isdigit() and p.is_dir() and not p.is_symlink()]
    except OSError:
        return 0
    for edir in edirs:
        try:
            ddirs = [p for p in edir.iterdir() if p.name.isdigit() and p.is_dir() and not p.is_symlink()]
        except OSError:
            continue
        for ddir in ddirs:
            n += await _sweep_draft_dir(int(edir.name), int(ddir.name), ddir, t)
    return n


async def _sweep_draft_dir(eid: int, did: int, ddir: Path, t: float) -> int:
    n = 0
    pubs: list[Path] = []
    busy = (eid, did) in _RUNNING
    try:
        entries = list(ddir.iterdir())
    except OSError:
        return 0
    for f in entries:
        try:
            st = f.lstat()
        except OSError:
            continue
        age = t - st.st_mtime
        if f.is_symlink():
            continue
        if f.name in ("_render", "_pkg") and f.is_dir():
            if not busy and age > RESIDUE_AGE_S:
                shutil.rmtree(f, ignore_errors=True)
                n += 1
        elif f.name.startswith(".share_") and f.is_file():     # 半截压缩包 / 去元数据时的临时视频（.share_xxxx.mov）
            if age > RESIDUE_AGE_S:
                f.unlink(missing_ok=True)
                n += 1
        elif _PUB_FILE.match(f.name) and f.is_file() and age > PUB_FILE_AGE_S:
            pubs.append(f)
    if pubs:
        try:
            d = await cs._backend.get(eid, did)
        except Exception:  # noqa: BLE001 查不到草稿状态：这一轮不动
            return n
        if d is None or not (d.get("results") or {}).get("publishing"):
            for f in pubs:
                f.unlink(missing_ok=True)
                n += 1
    return n


async def render_loop(interval_s: float = 10.0) -> None:
    """main 进程里的成片队列：重启时把上一代没做完的标失败（不自动重跑），之后逐条认领执行；每 6 小时清一次残留。"""
    global _EVENT
    _EVENT = asyncio.Event()
    await asyncio.sleep(15)
    try:
        await cs._backend.fail_stale_renders({"state": "failed", "error": "成片被系统重启打断，请重新成片",
                                              "finished_at": _now()})
    except Exception:  # noqa: BLE001
        pass
    next_sweep = 0.0
    while True:
        if time.monotonic() >= next_sweep:
            next_sweep = time.monotonic() + SWEEP_EVERY_S
            with contextlib.suppress(Exception):
                await sweep_residue()
        try:
            while True:
                d = await cs._backend.claim_render(_claim_stamp())
                if d is None:
                    break
                await _run_render(d)
        except Exception:  # noqa: BLE001
            pass
        try:
            await asyncio.wait_for(_EVENT.wait(), timeout=interval_s)
        except TimeoutError:
            pass
        _EVENT.clear()


# ── 剪辑工程包（达芬奇 / 剪映 / CapCut 通用）────────────────────────────
_PKG_LOCK = asyncio.Lock()


async def build_package(draft: dict[str, Any]) -> Path:
    eid, did = int(draft["eid"]), int(draft["id"])
    v = draft.get("video") or {}
    if not v.get("mp4") or not v.get("timeline"):
        raise cs.ContentError("先成片，再导出剪辑工程包")
    async with _PKG_LOCK:
        cur = await cs.get(eid, did)
        v = cur.get("video") or {}
        ddir = cs.media_dir(eid, did)
        if v.get("package") and v.get("package_for") == v.get("mp4_sha256") and (ddir / "package.zip").is_file():
            return ddir / "package.zip"
        tl_path = cs.safe_file(eid, did, str(v.get("timeline") or "").rsplit("/", 1)[-1], cur)
        if tl_path is None:
            raise cs.ContentError("先成片，再导出剪辑工程包")
        timeline = json.loads(tl_path.read_text(encoding="utf-8"))
        try:
            _r, _s, used = await _render_spec(cur)
        except cs.ContentError:   # 成片之后素材被删/换了：现在的素材已经拼不出那条成片
            raise cs.ContentError("素材有变动，请重新成片后再导出") from None
        timeline_export = _mod("timeline_export")
        pkg_err = getattr(timeline_export, "PackageError", None)
        out_dir = ddir / "_pkg"
        shutil.rmtree(out_dir, ignore_errors=True)
        out_dir.mkdir(parents=True, exist_ok=True)

        def _build() -> Any:
            r = timeline_export.build_package(timeline, [str(p) for p in used], str(out_dir))
            return asyncio.run(r) if inspect.iscoroutine(r) else r

        try:
            zp = await asyncio.to_thread(_build)
            zpath = Path(str(zp))
            if not zpath.is_absolute():
                zpath = out_dir / zpath
            if not zpath.is_file():
                raise RuntimeError("no package")
            shutil.move(str(zpath), ddir / "package.zip")
        except FileNotFoundError:   # 打包途中素材文件没了
            raise cs.ContentError("素材有变动，请重新成片后再导出") from None
        except Exception as exc:
            # 时间线引用的素材/成片文件已不在（导出模块的 PackageError 继承 ValueError·原来漏成 500）
            if isinstance(pkg_err, type) and isinstance(exc, pkg_err):
                raise cs.ContentError("素材有变动，请重新成片后再导出") from None
            raise
        finally:
            shutil.rmtree(out_dir, ignore_errors=True)   # 失败也不留 _pkg/
        await cs.merge_video(eid, did, {"package": cs.rel_path(eid, did, "package.zip"),
                                        "package_for": v.get("mp4_sha256")})
        return ddir / "package.zip"


# ── 手机发布素材包（抖音 / 小红书：审批通过后员工在 App 里发布）──────────
# 全部自动平台都失败（failed）也给素材包：失败原因里「下载素材包手动发布」（如当日额度用完）要真能做到
SHARE_READY = frozenset({"approved", "published", "partially_published", "failed"})


def guard_failed(draft: dict[str, Any]) -> bool:
    """发布前复查没通过（任一平台结果 kind=guard_blocked）= 内容本身不合规：素材包和手动标记都不给，只能改稿重提。"""
    ch = (draft.get("results") or {}).get("channels") or {}
    return isinstance(ch, dict) and any(isinstance(x, dict) and x.get("kind") == "guard_blocked"
                                        for x in ch.values())


def share_allowed(draft: dict[str, Any]) -> bool:
    return draft.get("status") in SHARE_READY and not guard_failed(draft)


RECHECK_FAILED = "发布前复查没有通过，请修改内容后重新提交"


async def share_recheck(draft: dict[str, Any]) -> None:
    """出素材包前把发布安全闸的确定性规则再跑一遍：只选抖音/小红书等手动渠道的稿子，批准执行时没有任何平台适配器复查，提交到
    批准之间受管制品名单/规则可能已经变了。不调审查员（审查员不可用不算拦），只看拦截项；成片和当前设置对不上也拦。没
    过 → 与「发布前复查没有通过」同一句人话。"""
    from poc_pharma.shared import publish_guard as pg
    rep = await pg.check(pg.texts_of(draft), str(draft.get("lang") or "zh"), draft.get("channels") or [],
                         draft.get("eid"), review=False)
    if rep.get("blocked") or pg.video_stale(draft):
        raise cs.InvalidTransitionError(RECHECK_FAILED)


_README = (
    "【怎么发布】\n"
    "1. 在手机上打开抖音 / 小红书等 App，点「发布」，从相册选这里的视频或图片"
    "（有 video_douyin.mp4 这类带平台名的视频时，发哪个平台就用哪个）。\n"
    "2. 打开 caption.txt，把标题、正文和话题复制粘贴进去。\n"
    "3. 发布完成后回到 Lucia 内容中心，点「标记已发布」。\n"
    "※ 这里的图片与视频已去除拍摄位置、机身型号、拍摄时间等信息。\n\n"
    "[How to post]\n"
    "1. Open the app (e.g. Douyin / Xiaohongshu / TikTok), tap Post and pick the video or images in this pack"
    " (if there are videos named after a platform, e.g. video_douyin.mp4, use the one for that platform).\n"
    "2. Open caption.txt and paste the title, text and hashtags.\n"
    "3. After posting, go back to Lucia Content Center and tap \"Mark as published\".\n"
    "Note: location, camera model and capture-time metadata have been removed from the images and videos in this pack.\n\n"
    "[Cara menyiar]\n"
    "1. Buka aplikasi, tekan Siar dan pilih video atau gambar dalam pek ini"
    " (jika ada video bernama platform, cth. video_douyin.mp4, gunakan yang untuk platform itu).\n"
    "2. Buka caption.txt dan tampal tajuk, teks dan hashtag.\n"
    "3. Selepas menyiar, kembali ke Pusat Kandungan Lucia dan tekan \"Tandakan sudah disiarkan\".\n"
    "Nota: metadata lokasi, model kamera dan masa rakaman telah dibuang daripada gambar dan video dalam pek ini.\n"
)
# 图文稿原图 / 原片读不了就不出包（绝不悄悄塞原图进去）——前端词典有英 / 马译文
SHARE_STRIP_FAILED = "素材「{x}」读取失败，无法去除拍摄位置等信息，素材包未生成"


def _caption_text(d: dict[str, Any]) -> str:
    parts = [str(d.get("title") or "").strip(), str(d.get("body") or "").strip(),
             " ".join("#" + t for t in d.get("hashtags") or [])]
    return "\n\n".join(p for p in parts if p) + "\n"


async def build_share_pack(draft: dict[str, Any]) -> Path:
    """审批通过后的素材包：成片/封面/字幕或图片 + caption.txt + 三语说明。内容指纹不变就复用。"""
    eid, did = int(draft["eid"]), int(draft["id"])
    if guard_failed(draft):
        raise cs.InvalidTransitionError(RECHECK_FAILED)
    if draft.get("status") not in SHARE_READY:
        raise cs.InvalidTransitionError("老板确认发布后才能下载素材包")
    await share_recheck(draft)
    h = str(draft.get("content_hash") or cs.content_hash(draft))
    ddir = cs.media_dir(eid, did)
    final = ddir / "share_pack.zip"
    r = draft.get("results") or {}
    if r.get("share_pack") and r.get("share_pack_for") == h and final.is_file():
        return final
    files: list[tuple[Path, str]] = []
    raw_items: list[tuple[Path, int, str, str]] = []     # 图文稿的原图 / 原片：(文件, 序号, 类型, 原文件名)
    v = draft.get("video") or {}
    if draft.get("kind") == "video" and v.get("mp4"):
        for key, arc in (("mp4", "video.mp4"), ("cover", None), ("srt", "subtitles.srt")):
            if v.get(key):
                n = str(v[key]).rsplit("/", 1)[-1]
                p = cs.safe_file(eid, did, n)
                if p is not None:
                    files.append((p, arc or n))
        # 按平台各出一版时：每个勾选平台自己那一版也放进去（文件名带平台：video_douyin.mp4；几家同一版 =
        # video_douyin_xiaohongshu.mp4 只放一份）。手动发的平台（抖音/小红书/视频号/朋友圈）靠它；自动发的平台
        # 也放——自动发布失败或「这次先手动发」时用素材包补发，拿到的同样是这个平台那一版。
        by_file: dict[str, list[str]] = {}
        for ch in draft.get("channels") or []:
            var = video_for(draft, ch)
            if var.get("mp4") and var.get("mp4") != v.get("mp4"):
                by_file.setdefault(str(var["mp4"]), []).append(str(ch))
        for rel, chs in by_file.items():
            p = cs.safe_file(eid, did, rel.rsplit("/", 1)[-1])
            if p is not None:
                files.append((p, f"video_{'_'.join(chs)}.mp4"))
    else:
        i = 0
        for m in draft.get("media") or []:
            if isinstance(m, dict) and m.get("kind") in ("image", "video"):
                p = cs.safe_file(eid, did, str(m.get("name") or ""))
                if p is not None:
                    i += 1
                    # 图文稿的原图 / 原片不再原样打包——打包时去元数据（见 _zip）
                    raw_items.append((p, i, str(m["kind"]), str(m.get("label") or p.name)))
    cap = _caption_text(draft)
    tmp = ddir / f".share_{secrets.token_hex(4)}.zip"

    def _zip() -> None:
        from poc_pharma.shared import image_privacy as ip
        with zipfile.ZipFile(tmp, "w") as z:
            z.writestr("caption.txt", cap, compress_type=zipfile.ZIP_DEFLATED)
            z.writestr("README.txt", _README, compress_type=zipfile.ZIP_DEFLATED)
            for p, arc in files:            # 成片 / 封面 / 字幕：服务器出的，本来就不带元数据
                z.write(p, arc, compress_type=zipfile.ZIP_STORED)
            for p, n, kind, label in raw_items:
                if kind == "image":         # 像素重建：JPEG→jpg / PNG→png / GIF→gif，HEIC 等→jpg；读不了就不出包
                    try:
                        data, ext = ip.clean_image_bytes(label, p.read_bytes())
                    except Exception:  # noqa: BLE001
                        raise cs.ContentError(SHARE_STRIP_FAILED.format(x=label[:60])) from None
                    z.writestr(f"{n:02d}.{ext}", data, compress_type=zipfile.ZIP_STORED)
                    continue
                ext = p.suffix.lower() if p.suffix.lower() in ip.VIDEO_MOV_EXTS else ".mp4"
                tv = ddir / f".share_{secrets.token_hex(4)}{ext}"    # 流拷贝去元数据（不重编码）→ 临时文件 → 进包即删
                try:
                    if not ip.strip_video_copy(p, tv):
                        raise cs.ContentError(SHARE_STRIP_FAILED.format(x=label[:60]))
                    z.write(tv, f"{n:02d}{ext}", compress_type=zipfile.ZIP_STORED)
                finally:
                    tv.unlink(missing_ok=True)
        os.replace(tmp, final)

    try:
        await asyncio.to_thread(_zip)
    finally:
        tmp.unlink(missing_ok=True)
    await cs.merge_results(eid, did, {"share_pack": cs.rel_path(eid, did, "share_pack.zip"), "share_pack_for": h})
    return final
