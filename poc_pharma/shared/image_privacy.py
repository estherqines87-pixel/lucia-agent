"""发布前的图片 / 视频去元数据。

为什么要有这一层：系统内部把素材的拍摄地点粗化到约 1 公里（media_probe.coarse_gps），可发布那一步原来
「符合平台要求就用原图」——带精确 GPS、机身型号、拍摄时间、注释的原始 JPEG 整文件送到了 Meta / TikTok /
公众号（平台展示时会剥 EXIF，但**平台方收到了**），手机素材包也原样打包。本模块是所有「图片 / 视频离开
系统」出口共用的去元数据实现：

  · 图片：从像素重建一张新图（Image.frombytes·同头像 avatar_media._clean 的做法）——原文件的 EXIF / GPS /
    XMP / IPTC / JPEG COM 注释 / PNG 文本块 / GIF 注释 / 尾部夹带数据全都不会跟过来；只把色彩配置（ICC·
    不是个人信息·丢了颜色会偏）显式带回去。JPEG 沿用原片的色度采样（4:2:0 / 4:4:4）、质量不低于调用方要求；
    PNG 无损、透明保留；GIF 逐帧重建（每帧时长 / 循环次数 / 像素一致）。
  · 视频（只给手机素材包里图文稿的原片用·成片不经这里：成片由 ffmpeg -map_metadata -1 直接出）：
    ffmpeg 流拷贝（不重编码·秒级）+ 丢全局 / 流级标签 + 丢章节 + 只留视频与音频轨——iPhone 的 mebx /
    GoPro 的 gpmd 这类「元数据轨」正是 GPS 轨迹所在；旋转信息在 tkhd 显示矩阵（side data）里，流拷贝时
    保留（ffmpeg 6.1 实测）。

convert()+save() 会照抄 JPEG COM 注释（JpegImagePlugin._save 读im.info["comment"]）、PNG copy()+save() 会照抄 ICC；其
它键不抄。frombytes 重建后 info 为空，干净。
"""
from __future__ import annotations

import io
import shutil
import subprocess
from pathlib import Path
from typing import IO, Any

Q_PUBLISH = 95          # 「原图本来就合规」那条路改成重编码时的起始质量：95 + 沿用原片色度采样 ≈ 肉眼无差
Q_FLOOR = 40            # 压不进平台大小上限时逐档降 10，到这里为止（与原转码路一致）
EXT = {"JPEG": "jpg", "PNG": "png", "GIF": "gif"}      # 同格式重建支持的三种；其它一律出 JPEG
VIDEO_MOV_EXTS = frozenset({".mp4", ".mov", ".m4v"})


def digest10(src: Path) -> str:
    """文件内容指纹前 10 位（转码产物起名：同一张原图各平台各一份、原图改了就换名）。"""
    import hashlib
    return hashlib.sha256(src.read_bytes()).hexdigest()[:10]


def _transposed(im: Any) -> Any:
    from PIL import ImageOps
    try:
        return ImageOps.exif_transpose(im) or im
    except Exception:  # noqa: BLE001 EXIF 坏了：按原方向
        return im


def rebuild(im: Any, *, flatten: bool = False) -> Any:
    """像素级重建一张 info 为空的新图（EXIF / GPS / XMP / ICC / 注释 / 尾部夹带数据全丢）。
    先按 EXIF 方向转正——EXIF 一丢，旋转信息就没了，必须先转再丢。
    flatten=True（要存 JPEG）：透明图铺白底成 RGB；否则带透明的留 RGBA。灰度图留 L。"""
    from PIL import Image
    src = _transposed(im)
    has_alpha = src.mode in ("RGBA", "LA", "PA") or "transparency" in src.info
    if has_alpha and flatten:
        rgba = src.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        src, mode = bg, "RGB"
    elif has_alpha:
        mode = "RGBA"
    elif src.mode == "L":
        mode = "L"
    else:
        mode = "RGB"
    try:
        px = src if src.mode == mode else src.convert(mode)
    except ValueError:        # 16 位灰度（部分 TIFF / HEIF）转不成目标模式：先压成 8 位
        px = src.convert("I").point(lambda v: v / 256).convert("L").convert(mode)
    return Image.frombytes(mode, px.size, px.tobytes())


def icc_of(im: Any) -> bytes | None:
    v = im.info.get("icc_profile")
    return bytes(v) if v else None


def jpeg_sampling(im: Any) -> int:
    """原片的色度采样（0=4:4:4 / 1=4:2:2 / 2=4:2:0）；不是 JPEG → -1（用编码器默认）。"""
    try:
        from PIL import JpegImagePlugin
        return int(JpegImagePlugin.get_sampling(im)) if str(im.format or "").upper() == "JPEG" else -1
    except Exception:  # noqa: BLE001
        return -1


def _size(dest: Path | IO[bytes]) -> int:
    if isinstance(dest, Path):
        return dest.stat().st_size
    getvalue = getattr(dest, "getvalue", None)
    return len(getvalue()) if callable(getvalue) else dest.tell()


def _rewind(dest: Path | IO[bytes]) -> None:
    if not isinstance(dest, Path):
        dest.seek(0)
        dest.truncate(0)


def save_jpeg(im: Any, dest: Path | IO[bytes], *, quality: int = 90, max_bytes: int | None = None,
              icc: bytes | None = None, subsampling: int = -1) -> bool:
    """重建后存 JPEG：质量从 quality 起，超过 max_bytes 就每次降 10 直到 Q_FLOOR。返回是否在上限内（没给上限恒 True）。
    icc 给了就带回去（色彩不偏）；subsampling 0/1/2 沿用原片色度采样（只对彩色图）。"""
    clean = rebuild(im, flatten=True)
    kw: dict[str, Any] = {"optimize": True}
    if icc:
        kw["icc_profile"] = icc
    if subsampling in (0, 1, 2) and clean.mode == "RGB":
        kw["subsampling"] = subsampling
    q = int(quality)
    while True:
        _rewind(dest)
        clean.save(dest, "JPEG", quality=q, **kw)
        if max_bytes is None or _size(dest) <= max_bytes or q <= Q_FLOOR:
            break
        q -= 10
    return max_bytes is None or _size(dest) <= max_bytes


def save_png(im: Any, dest: Path | IO[bytes], *, icc: bytes | None = None) -> None:
    """重建后存 PNG（无损·透明保留·不带文本块 / EXIF）。"""
    clean = rebuild(im)
    kw: dict[str, Any] = {}
    if icc:
        kw["icc_profile"] = icc
    _rewind(dest)
    clean.save(dest, "PNG", **kw)


def save_gif(im: Any, dest: Path | IO[bytes]) -> None:
    """重建后存 GIF：动图逐帧重建（每帧时长 / 循环次数一致·像素一致），注释 / 应用扩展块不带。"""
    from PIL import ImageSequence
    frames: list[Any] = []
    durs: list[int] = []
    for fr in ImageSequence.Iterator(im):
        frames.append(rebuild(fr))
        durs.append(int(fr.info.get("duration") or 100))
    _rewind(dest)
    if len(frames) <= 1:
        frames[0].save(dest, "GIF")
        return
    frames[0].save(dest, "GIF", save_all=True, append_images=frames[1:], duration=durs,
                   loop=int(im.info.get("loop", 0) or 0), disposal=2)


def save_clean(im: Any, dest: Path | IO[bytes], fmt: str, *, quality: int = Q_PUBLISH,
               max_bytes: int | None = None) -> bool:
    """同格式重建保存（发布「原图本来就合规」那条路）：JPEG 带回 ICC + 原片色度采样；PNG 无损带 ICC；GIF 逐帧。
    返回是否在 max_bytes 内（没给上限恒 True）——PNG / GIF 重建后可能比原文件大（原文件压得更狠），超了由调用方决定
    转 JPEG 还是拒绝。"""
    f = str(fmt or "").upper()
    if f == "JPEG":
        return save_jpeg(im, dest, quality=quality, max_bytes=max_bytes, icc=icc_of(im), subsampling=jpeg_sampling(im))
    if f == "PNG":
        save_png(im, dest, icc=icc_of(im))
    elif f == "GIF":
        save_gif(im, dest)
    else:
        raise ValueError(f"unsupported format {f}")
    return max_bytes is None or _size(dest) <= max_bytes


def clean_image_bytes(name: str, raw: bytes, *, quality: int = Q_PUBLISH) -> tuple[bytes, str]:
    """任意照片字节 → (去元数据后的字节, 扩展名)。JPEG→jpg、PNG→png、GIF→gif（动图逐帧）；
    其它（HEIC / WebP / TIFF / BMP / 相机 RAW…）→ jpg。解码走 media_reader.open_image（HEIC / RAW / 扩展名对不上
    都认）。读不了 → ValueError。"""
    from PIL import Image
    fmt = ""
    im: Any = None
    try:
        im = Image.open(io.BytesIO(raw))
        fmt = str(im.format or "").upper()
    except Exception:  # noqa: BLE001 Pillow 不认（HEIC / RAW…）：下面走统一读取层
        im = None
    buf = io.BytesIO()
    if im is not None and fmt in EXT:
        save_clean(im, buf, fmt, quality=quality)
        return buf.getvalue(), EXT[fmt]
    from poc_pharma.shared import media_reader
    img = media_reader.open_image(name, raw)      # 打不开抛 ValueError
    save_jpeg(img, buf, quality=quality, icc=icc_of(img))
    return buf.getvalue(), "jpg"


def strip_video_copy(src: Path, dest: Path, *, timeout: float = 900.0) -> bool:
    """视频流拷贝去元数据（不重编码）：丢全局与流级标签、章节，只留视频与音频轨（iPhone mebx / GoPro gpmd 这类带
    GPS 轨迹的元数据轨、字幕 / 数据轨一并丢掉）；旋转在显示矩阵（side data）里，流拷贝保留。
    没装 ffmpeg / 失败 → False（调用方自己决定拒出还是另想办法——不要悄悄用原片顶上）。"""
    ff = shutil.which("ffmpeg")
    if not ff:
        return False
    cmd = [ff, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
           "-map", "0:v:0", "-map", "0:a?", "-c", "copy", "-dn", "-sn",
           "-map_metadata", "-1", "-map_metadata:s", "-1", "-map_chapters", "-1"]
    if dest.suffix.lower() in VIDEO_MOV_EXTS:
        cmd += ["-movflags", "+faststart"]
    cmd.append(str(dest))
    from poc_pharma.shared import media_subprocess as msp
    try:
        r = msp.run(cmd, capture_output=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    ok = r.returncode == 0 and dest.is_file() and dest.stat().st_size > 0
    if not ok:
        dest.unlink(missing_ok=True)
    return ok
