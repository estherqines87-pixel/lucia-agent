"""头像媒体处理（个人资料批）。

输入：用户上传的原文件字节（≤10MB）。**按文件头识别类型，不信文件名/Content-Type**：
  静态：PNG / JPEG / WebP（以及 HEIC——装了 pillow-heif 才认）；
  动态：GIF / 动态 WebP / APNG；
  短视频：MP4 / MOV（≤3 秒，超过 3 秒截取前 3 秒，超过 15 秒直接拒）。
输出：服务端**从像素重建**的干净图（逐帧 Image.frombytes → 原文件的 EXIF/GPS/XMP/ICC/尾部夹带数据
一律不可能带过来），居中裁成正方形：
  静态 → 512px WebP；动态 → ≤320px 动态 WebP（帧数 ≤48、时长 ≤6 秒、体积 ≤2MB，超了逐级降尺寸/质量）
  + 首帧静态图（减少动画/列表里不悬停时只显示它）。
防护：像素总数上限（防解压炸弹）、源帧数上限、处理在线程池里做并限并发（CPU 活别卡事件循环）。
所有失败抛 AvatarError（message=给用户看的人话），绝不把内部异常名露给前端。
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import os
import shutil
import tempfile
from dataclasses import dataclass
from typing import Any

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
STATIC_SIZE = 512
ANIM_SIZES = (320, 256, 192)          # 动态头像逐级降尺寸（体积超限时）
MAX_PIXELS = 40_000_000               # 单帧像素上限（约 6300×6300）
MAX_SRC_FRAMES = 400                  # 源文件最多读这么多帧（再多的直接截断）
MAX_OUT_FRAMES = 48
MAX_ANIM_MS = 6000
VIDEO_MAX_SEC = 3.0
VIDEO_REJECT_SEC = 15.0
VIDEO_FPS = 12
MAX_OUT_BYTES = 2 * 1024 * 1024

SUPPORTED_HINT = "仅支持 PNG、JPEG、WebP、GIF、APNG，或 3 秒以内的 MP4/MOV 短视频"
_SEM = asyncio.Semaphore(int(os.getenv("AVATAR_CONCURRENCY", "2")))


class AvatarError(ValueError):
    """给用户看的人话错误。"""


@dataclass
class ProcessedAvatar:
    data: bytes
    mime: str
    still: bytes
    animated: bool
    version: str
    frames: int = 1


def sniff(head: bytes) -> str | None:
    """文件头 → 类型。不认识 → None。"""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1", b"avif"):
            return "heic" if brand != b"avif" else None
        return "video"
    if head[4:8] in (b"moov", b"mdat", b"wide", b"free", b"skip"):   # 老式 QuickTime 无 ftyp
        return "video"
    return None


def _square(im: Any) -> Any:
    w, h = im.size
    s = min(w, h)
    left, top = (w - s) // 2, (h - s) // 2
    return im.crop((left, top, left + s, top + s))


def _clean(im: Any) -> Any:
    """从像素重建一张不带任何元数据的新图（EXIF/ICC/XMP/注释全丢）。"""
    from PIL import Image
    mode = "RGBA" if im.mode in ("RGBA", "LA", "P", "PA") or "transparency" in im.info else "RGB"
    px = im.convert(mode)
    return Image.frombytes(mode, px.size, px.tobytes())


def _fit(im: Any, size: int) -> Any:
    from PIL import Image
    im = _square(im)
    if im.size[0] > size:
        im = im.resize((size, size), Image.Resampling.LANCZOS)
    return im


def _webp(im: Any, quality: int = 86) -> bytes:
    buf = io.BytesIO()
    im.save(buf, "WEBP", quality=quality, method=4)
    return buf.getvalue()


def _check_pixels(size: tuple[int, int]) -> None:
    w, h = size
    if w <= 0 or h <= 0:
        raise AvatarError("无法读取该图片，请换一张试试")
    if w * h > MAX_PIXELS:
        raise AvatarError("图片尺寸太大，请换一张小一些的图片")


def _encode_anim(frames: list[Any], durations: list[int]) -> tuple[bytes, bytes, int]:
    """帧序列 → (动态 WebP, 首帧静态 WebP, 输出帧数)。体积超限逐级降尺寸/质量。"""
    from PIL import Image
    # 帧数过多 → 均匀抽帧（被抽掉的帧时长并进保留帧，总时长不变）
    if len(frames) > MAX_OUT_FRAMES:
        step = len(frames) / MAX_OUT_FRAMES
        keep: list[Any] = []
        kd: list[int] = []
        for i in range(MAX_OUT_FRAMES):
            a, b = int(i * step), int((i + 1) * step)
            keep.append(frames[a])
            kd.append(sum(durations[a:b]) or 100)
        frames, durations = keep, kd
    durations = [max(20, min(int(d), 2000)) for d in durations]
    last_err = ""
    for size, quality in ((ANIM_SIZES[0], 72), (ANIM_SIZES[1], 62), (ANIM_SIZES[2], 52)):
        out = []
        for f in frames:
            g = _fit(f, size)
            out.append(Image.frombytes(g.mode, g.size, g.tobytes()))
        buf = io.BytesIO()
        out[0].save(buf, "WEBP", save_all=True, append_images=out[1:], duration=durations,
                    loop=0, quality=quality, method=4)
        data = buf.getvalue()
        if len(data) <= MAX_OUT_BYTES:
            return data, _webp(out[0], 86), len(out)
        last_err = "too-big"
    raise AvatarError("动态头像处理后仍然太大，请换一段更短或更简单的动图" if last_err else "无法处理该动图")


def _process_image(data: bytes, kind: str) -> ProcessedAvatar:
    from PIL import Image, ImageOps, ImageSequence
    if kind == "heic":
        try:
            from poc_pharma.media_worker import heif  # HEIC 解码在独立的媒体解码助手进程
            heif.register_heif_opener()
        except Exception as exc:  # noqa: BLE001
            raise AvatarError(SUPPORTED_HINT) from exc
    try:
        im: Any = Image.open(io.BytesIO(data))
        _check_pixels(im.size)
        n = int(getattr(im, "n_frames", 1) or 1)
        animated = bool(getattr(im, "is_animated", False)) and n > 1 and kind in ("gif", "webp", "png")
        if not animated:
            im.load()
            im = ImageOps.exif_transpose(im) or im   # 手机照片按 EXIF 方向转正后再丢 EXIF
            clean = _clean(_fit(_clean(im), STATIC_SIZE))
            out = _webp(clean, 88)
            return ProcessedAvatar(out, "image/webp", out, False, _ver(out))
        frames: list[Any] = []
        durations: list[int] = []
        total = 0
        for i, fr in enumerate(ImageSequence.Iterator(im)):
            if i >= MAX_SRC_FRAMES or total >= MAX_ANIM_MS:
                break
            clean = _clean(fr)           # 先解码再读时长：动态 WebP 的 duration 只有 load() 之后才在 info 里
            d = int(fr.info.get("duration") or 100)   # （Pillow 13 起 seek 会清掉上一帧的值；以前读到的是上一帧的时长）
            d = 100 if d <= 0 else d
            frames.append(clean)
            durations.append(d)
            total += d
    except AvatarError:
        raise
    except Exception as exc:  # noqa: BLE001 - 坏文件/截断/解码器异常一律人话
        raise AvatarError("无法读取该图片，请换一张试试") from exc
    if len(frames) <= 1:
        clean = _clean(_fit(frames[0], STATIC_SIZE)) if frames else None
        if clean is None:
            raise AvatarError("无法读取该图片，请换一张试试")
        out = _webp(clean, 88)
        return ProcessedAvatar(out, "image/webp", out, False, _ver(out))
    anim, still, nf = _encode_anim(frames, durations)
    return ProcessedAvatar(anim, "image/webp", still, True, _ver(anim), nf)


def _video_frames_pyav(data: bytes) -> tuple[list[Any], list[int]]:
    """PyAV 取帧——在独立的媒体解码助手进程里做（GPL 隔离），取帧规则不变（见 media_worker/worker.py op_video_frames）；这里只
    把回来的 RGB 像素装回图像并按角度转正。助手拉不起来 → 退回 ffmpeg 命令行取帧。"""
    from PIL import Image

    from poc_pharma.media_worker import client as mw
    try:
        got = mw.video_frames(data, max_sec=VIDEO_MAX_SEC, reject_sec=VIDEO_REJECT_SEC, fps=VIDEO_FPS,
                              max_frames=int(VIDEO_MAX_SEC * VIDEO_FPS) + 1, max_pixels=MAX_PIXELS, timeout=40)
    except mw.VideoRejectedError as exc:
        if exc.code == "no_video":
            raise AvatarError("视频里没有画面，请换一段视频") from None
        if exc.code == "too_long":
            raise AvatarError("视频太长了，请上传 3 秒以内的短视频") from None
        _check_pixels(exc.size or (0, 0))
        raise AvatarError("视频处理失败，请换一段视频试试") from None
    except mw.WorkerUnavailableError:
        return _video_frames_ffmpeg(data)
    frames: list[Any] = []
    for f in got:
        img = Image.frombytes(f.mode, f.size, bytes(f.data))
        if f.angle:
            img = img.rotate(-f.angle, expand=True)
        frames.append(img)
    return frames, [int(1000 / VIDEO_FPS)] * len(frames)


def _video_frames_ffmpeg(data: bytes) -> tuple[list[Any], list[int]]:
    from PIL import Image
    ff = shutil.which("ffmpeg")
    if not ff:
        raise AvatarError("暂不支持视频头像，请上传 GIF 或动态 WebP")
    with tempfile.TemporaryDirectory(prefix="qk_avatar_") as d:
        src = os.path.join(d, "in.bin")
        with open(src, "wb") as fh:
            fh.write(data)
        from poc_pharma.shared import media_subprocess as msp
        try:
            p = msp.run(
                [ff, "-v", "error", "-nostdin", "-i", src, "-t", str(VIDEO_MAX_SEC),
                 "-vf", f"fps={VIDEO_FPS}", "-frames:v", str(int(VIDEO_MAX_SEC * VIDEO_FPS) + 1),
                 os.path.join(d, "f%03d.png")],
                capture_output=True, timeout=40, check=False)
        except Exception as exc:  # noqa: BLE001
            raise AvatarError("视频处理失败，请换一段视频试试") from exc
        names = sorted(n for n in os.listdir(d) if n.startswith("f") and n.endswith(".png"))
        if p.returncode != 0 or not names:
            raise AvatarError("视频处理失败，请换一段视频试试")
        frames = []
        for n in names:
            with Image.open(os.path.join(d, n)) as im:
                _check_pixels(im.size)
                frames.append(_clean(im))
    return frames, [int(1000 / VIDEO_FPS)] * len(frames)


def _process_video(data: bytes) -> ProcessedAvatar:
    try:
        import importlib.util
        if importlib.util.find_spec("av") is not None:
            frames, durations = _video_frames_pyav(data)
        else:
            frames, durations = _video_frames_ffmpeg(data)
    except AvatarError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise AvatarError("视频处理失败，请换一段视频试试") from exc
    if not frames:
        raise AvatarError("视频处理失败，请换一段视频试试")
    frames = [_clean(f) for f in frames]
    if len(frames) == 1:
        out = _webp(_clean(_fit(frames[0], STATIC_SIZE)), 88)
        return ProcessedAvatar(out, "image/webp", out, False, _ver(out))
    anim, still, nf = _encode_anim(frames, durations)
    return ProcessedAvatar(anim, "image/webp", still, True, _ver(anim), nf)


def _ver(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def process(data: bytes) -> ProcessedAvatar:
    """同步处理（测试/线程池用）。"""
    if not data:
        raise AvatarError("文件是空的，请重新选择")
    if len(data) > MAX_UPLOAD_BYTES:
        raise AvatarError("文件不能超过 10MB")
    kind = sniff(data[:32])
    if kind is None:
        raise AvatarError(SUPPORTED_HINT)
    if kind == "video":
        return _process_video(data)
    return _process_image(data, kind)


async def process_async(data: bytes) -> ProcessedAvatar:
    """线程池里处理 + 限并发（转码是 CPU 活，绝不卡住主服务事件循环）。"""
    async with _SEM:
        return await asyncio.to_thread(process, data)
