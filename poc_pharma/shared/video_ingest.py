"""视频摄取（ffmpeg 抽帧 + 复用 asr 转写音轨）——Claude 不能直接读视频，先转成帧+字幕。

仅 main 摄取层调用。ffmpeg 等重依赖懒用；阻塞活丢线程池；死线由调用方 asyncio.wait_for 控。
策略（用户选「完整逐帧/覆盖全程」）：按时长算采样 fps，等间隔覆盖整段，最多 max_frames 帧（控 token），
超出则等间隔降采样并写 note（绝不静默截断）。任何失败优雅兜底，绝不让 webhook 崩。
"""

from __future__ import annotations

import asyncio
import glob
import os
import shutil
import subprocess  # noqa: F401 - 测试钩子：test_launch_gates_r5 打桩 video_ingest.subprocess.run（笼子里的 run 同样经它）
import tempfile

_FRAME_SCALE = 768  # 帧长边缩到 ~768px（省 token、够看清）


def _msp():  # type: ignore[no-untyped-def]
    """ffmpeg / ffprobe 一律经 media_subprocess 的笼子起（环境清洗 / seccomp / 资源上限 / 协议白名单·S-A-07）。"""
    from poc_pharma.shared import media_subprocess
    return media_subprocess


def probe_streams(path: str) -> dict:
    """ffprobe：有没有画面/声音、画面的传输特性（HDR 判定用）。失败 → 空 dict。"""
    import json
    try:
        out = _msp().run(
            ["ffprobe", "-v", "error", "-show_entries",
             "stream=codec_type,color_transfer,color_primaries,pix_fmt,width,height",
             "-of", "json", path], capture_output=True, timeout=60)
        d = json.loads(out.stdout.decode("utf-8", "replace") or "{}")
    except Exception:  # noqa: BLE001
        return {}
    streams = d.get("streams") or []
    v = next((x for x in streams if x.get("codec_type") == "video"), {})
    return {"has_video": bool(v), "has_audio": any(x.get("codec_type") == "audio" for x in streams),
            "transfer": str(v.get("color_transfer") or ""), "pix_fmt": str(v.get("pix_fmt") or ""),
            "width": int(v.get("width") or 0), "height": int(v.get("height") or 0)}


def has_audio(path: str) -> bool:
    """有没有音轨。探测失败按「有」处理（宁可试一次转写）。"""
    info = probe_streams(path)
    return bool(info.get("has_audio", True)) if info else True


def _frame_filter(info: dict, interval: float) -> str:
    """抽帧滤镜链：先缩小（4K/8K 不爆内存）→ 选帧（首帧 + 场景切换 + 固定间隔，字幕换句也抽得到）
    → HDR（PQ/HLG·iPhone 杜比视界/HLG、大疆 HLG）色调映射到 SDR → 缩到 768。
    竖拍/旋转元数据由 ffmpeg 默认的自动转正处理（autorotate）。"""
    thr = os.getenv("VIDEO_SCENE_THRESHOLD", "0.3")
    sel = f"select='eq(n\\,0)+gt(scene\\,{thr})+gte(t-prev_selected_t\\,{interval:.2f})'"
    chain = ["scale='if(gt(iw,ih),min(1280,iw),-2)':'if(gt(iw,ih),-2,min(1280,ih))'", sel]
    if info.get("transfer") in ("smpte2084", "arib-std-b67"):
        chain.append("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
                     "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p")
    chain.append(f"scale={_FRAME_SCALE}:-2")
    return ",".join(chain)


def fix_flat_frame(raw: bytes) -> bytes:
    """Log 灰片（大疆 D-Log/索尼 S-Log 等·没有 HDR 标记）发灰：亮度跨度太窄就拉一下对比度。"""
    try:
        import io

        from PIL import Image, ImageOps
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        g = img.convert("L")
        hist = g.histogram()
        total = sum(hist) or 1
        acc, lo, hi = 0, 0, 255
        for i, c in enumerate(hist):
            acc += c
            if acc >= total * 0.01:
                lo = i
                break
        acc = 0
        for i in range(255, -1, -1):
            acc += hist[i]
            if acc >= total * 0.01:
                hi = i
                break
        if hi - lo >= int(os.getenv("VIDEO_FLAT_SPREAD", "150")):
            return raw
        out = io.BytesIO()
        ImageOps.autocontrast(img, cutoff=1).save(out, format="JPEG", quality=90)
        return out.getvalue()
    except Exception:  # noqa: BLE001
        return raw


def _probe_duration(path: str) -> float:
    """ffprobe 取视频时长（秒）；失败返回 0。"""
    try:
        out = _msp().run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=nw=1:nk=1", path],
            capture_output=True, timeout=30,
        )
        return float(out.stdout.decode("utf-8", "replace").strip() or 0)
    except Exception:
        return 0.0


def _extract_frames_path_blocking(src: str, max_frames: int) -> tuple[list[bytes], list[str]]:
    """抽帧（路径版）：**不把视频读进内存**（视频多大都能传）。帧本身很小，仍返回字节。"""
    notes: list[str] = []
    frame_dir = tempfile.mkdtemp(prefix="vid_frames_")
    try:
        out_pat = os.path.join(frame_dir, "f_%04d.jpg")
        tmo = int(os.getenv("VIDEO_FFMPEG_TIMEOUT", "3600"))
        info = probe_streams(src)
        if info and not info.get("has_video"):
            return [], notes
        dur = _probe_duration(src)
        interval = max(float(os.getenv("VIDEO_FRAME_INTERVAL", "2")), dur / max(1, max_frames * 4))
        proc = _msp().run(
            ["ffmpeg", "-y", "-i", src, "-map", "0:v:0", "-vf", _frame_filter(info, interval),
             "-vsync", "vfr", "-q:v", "4", out_pat], capture_output=True, timeout=tmo)
        files = sorted(glob.glob(os.path.join(frame_dir, "f_*.jpg")))
        if not files:
            _msp().run(
                ["ffmpeg", "-y", "-i", src, "-vf", f"fps=0.5,scale={_FRAME_SCALE}:-2",
                 "-q:v", "4", out_pat], capture_output=True, timeout=tmo)
            files = sorted(glob.glob(os.path.join(frame_dir, "f_*.jpg")))
        if not files:
            notes.append(f"视频抽帧失败或无画面（ffmpeg: {proc.stderr.decode('utf-8','replace')[-150:]}）。")
            return [], notes
        total = len(files)
        if total > max_frames:
            # 原来是 `files[int(i*step)]`，最大下标 < total-1 → **末尾的场景恒被丢掉**（实测末帧从 SCENE 59 退到 SCENE 57）。而三条
            # 录入入口本轮刚切到这条路径版，等于把"视频最后几屏的字"静默丢了——顶在铁律②上。用与字节版同一个口径：等间隔且**必含首尾
            # **。
            idxs = _even_idxs(total, max_frames)
            files = [files[i] for i in idxs]
            notes.append(f"画面变化多，已按场景挑 {len(files)} 帧覆盖全部不同画面（原 {total} 个场景）。")
        out = []
        for fp in files:
            try:
                with open(fp, "rb") as fh:
                    out.append(fix_flat_frame(fh.read()))
            except OSError:
                continue
        return out, notes
    finally:
        shutil.rmtree(frame_dir, ignore_errors=True)


def _even_idxs(total: int, max_frames: int) -> list[int]:
    """从 total 帧里等间隔挑 max_frames 帧——**必含首尾**。

    路径版原来用 `files[int(i*step)]`，最大下标 < total-1 → 视频最后几屏的字被静默丢掉；而字节版用的是另一个公式。两个
    版本口径分叉过一次，就别再留两份。`max_frames<=1` 时原公式会除零（env 误配可达），这里直接兜住。
    """
    if total <= 0 or max_frames <= 0:
        return []
    if max_frames == 1:
        return [0]
    if total <= max_frames:
        return list(range(total))
    return sorted({round(i * (total - 1) / (max_frames - 1)) for i in range(max_frames)})


async def extract_video_path(src: str, max_frames: int = 40,
                             purpose: str = "background") -> tuple[list[bytes], str, list[str]]:
    """路径版：抽帧 + 音轨转写，内存占用与视频大小无关。没有音轨的视频不转写（也不报「转写失败」）。"""
    frames, notes = await asyncio.to_thread(_extract_frames_path_blocking, src, max_frames)
    transcript = ""
    if await asyncio.to_thread(has_audio, src):
        try:
            from poc_pharma.shared import asr
            transcript = await asr.transcribe_audio_path(src, purpose=purpose)
        except Exception as e:  # noqa: BLE001
            print(f"[video] 音轨转写失败: {type(e).__name__}")
            notes.append("视频里的声音没能转写")
    return frames, transcript, notes


async def extract_video(raw: bytes, max_frames: int = 40,
                        purpose: str = "chat") -> tuple[list[bytes], str, list[str]]:
    """字节版（飞书/对话中枢的视频消息）：落盘后走**同一条**路径版链路（转正/HDR/字幕帧/无音轨判定一致）。"""
    if not raw:
        return [], "", ["视频为空。"]
    fd, src = tempfile.mkstemp(suffix=".mp4", prefix="vid_src_")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        return await extract_video_path(src, max_frames=max_frames, purpose=purpose)
    finally:
        try:
            os.remove(src)
        except OSError:
            pass
