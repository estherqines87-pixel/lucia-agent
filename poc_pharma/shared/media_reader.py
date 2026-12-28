"""统一读取层。

知识库上传 / 简历 / 对话中枢 / 飞书与企业微信收到的文件——**格式判断、解码、转正、转换都只在这里写一份**：
- 照片：JPEG/PNG/WebP/GIF/BMP/TIFF/HEIC·HEIF（含 10-bit·多图）/AVIF/JPEG XL/APNG/SVG，
  相机 RAW（DNG/CR2/CR3/NEF/ARW/RAF/RW2/ORF/PEF 等·LibRaw 解码），Motion Photo（JPEG 尾部带短视频），
  Ultra HDR（按普通 JPEG 读基础图）；**一律先按 EXIF 方向转正**（横拍竖拍不转正，认字准确率断崖）。
- 文档：老格式/WPS/苹果三件套 → 本机隔离容器里 LibreOffice 转成 docx/pptx/xlsx 再走原解析器；
  工程文件（先接 CAD 图纸 DWG/DXF）→ 本机隔离容器里解析 + 程序精确计数（图块 / 属性值 / 编号文字·按图分开），出来的是
  统计摘要；类型表在 eng_files（工程文件读取框架·后面 PCB / 机械 / 私有格式同一套）；
  网页只取可见文字（隐藏文字含注入一律丢弃）；SVG 取文字层；Lottie 取文字图层。
- 音视频：格式表在这里；转码/抽帧（转正、HDR/Log 色调映射、大分辨率先缩小）在 video_ingest/asr。

只做「字节 → 标准化字节/文字」，不碰任何价格判定；产出的文字照旧过注入防护与价格红线输出过滤。
"""
from __future__ import annotations

import io
import json
import os
import re
from pathlib import Path
from typing import Any

# ── 格式表（全部入口共用）──
RASTER_EXTS = (".jpg", ".jpeg", ".jfif", ".png", ".gif", ".webp", ".bmp", ".tiff", ".tif",
               ".heic", ".heif", ".hif", ".avif", ".jxl", ".apng")
RAW_EXTS = (".dng", ".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".srf", ".sr2", ".raf", ".rw2",
            ".orf", ".pef", ".srw", ".x3f", ".3fr", ".iiq", ".erf", ".mrw", ".rwl", ".kdc", ".dcr")
SVG_EXTS = (".svg",)
IMAGE_EXTS = RASTER_EXTS + RAW_EXTS + SVG_EXTS
ANIMATED_EXTS = (".gif", ".apng", ".webp")

AUDIO_EXTS = (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".oga", ".opus", ".flac", ".amr", ".awb", ".wma",
              ".silk", ".slk", ".aif", ".aiff", ".caf", ".m4b", ".3ga", ".spx", ".weba")
VIDEO_EXTS = (".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm", ".wmv", ".flv", ".mpg", ".mpeg", ".ts",
              ".mts", ".m2ts", ".mxf", ".3gp", ".3g2", ".insv", ".lrv", ".vob", ".dv", ".ogv")
# 没有开源解码器的相机私有格式：明说怎么导出，不崩、不假装
UNDECODABLE_VIDEO = {
    ".crm": "佳能 Cinema RAW Light（.crm）没有可用的开源解码器，请在相机或 Canon 软件里导出 MP4 后再传",
    ".braw": "Blackmagic RAW（.braw）没有可用的开源解码器，请用 DaVinci Resolve 导出 MP4 后再传",
    ".r3d": "RED RAW（.r3d）没有可用的开源解码器，请导出 MP4 后再传",
}
MEDIA_EXTS = AUDIO_EXTS + VIDEO_EXTS

# 老格式 → 先转换（LibreOffice·在不能出网的隔离容器里跑）
CONVERT_TARGET: dict[str, str] = {
    ".doc": "docx", ".wps": "docx", ".rtf": "docx", ".pages": "docx", ".odt": "docx",
    ".ppt": "pptx", ".dps": "pptx", ".key": "pptx", ".odp": "pptx",
    ".xls": "xlsx", ".et": "xlsx", ".numbers": "xlsx", ".ods": "xlsx",
}
WEB_EXTS = (".html", ".htm", ".xhtml")
OFFICE_EXTS = (".docx", ".pptx", ".xlsx")
# 工程文件：类型表只在 eng_files（第一类 = CAD 图纸 DWG / DXF）→ eng_reader ↔ kbvision /v1/eng/summarize，出来的是统计
# 摘要文字。这里只取「只属于工程文件」的扩展名（共用扩展名要看文件头·由 eng_reader 在抽取时再认）。
from poc_pharma.shared import eng_files as _eng  # noqa: E402 纯数据表·不 import 任何解析库

ENG_EXTS = _eng.exclusive_exts()
DOC_EXTS = (".pdf",) + OFFICE_EXTS + tuple(CONVERT_TARGET) + WEB_EXTS + ENG_EXTS + (".txt", ".md", ".markdown",
                                                                                     ".csv", ".tsv", ".json")

_URL = os.getenv("KB_VISION_URL", "http://kbvision:8000").strip()
_MAX_PIXELS = int(os.getenv("IMAGE_MAX_PIXELS", "120000000"))   # 解码炸弹闸（1.2 亿像素）


def ext_of(name: str) -> str:
    return Path(name or "").suffix.lower()


def kind_of(name: str) -> str:
    """image / audio / video / undecodable_video / legacy / web / pdf / office / eng / text / zip / ''。"""
    e = ext_of(name)
    if e in IMAGE_EXTS:
        return "image"
    if e in AUDIO_EXTS:
        return "audio"
    if e in VIDEO_EXTS:
        return "video"
    if e in UNDECODABLE_VIDEO:
        return "undecodable_video"
    if e in CONVERT_TARGET:
        return "legacy"
    if e in WEB_EXTS:
        return "web"
    if e == ".pdf":
        return "pdf"
    if e in OFFICE_EXTS:
        return "office"
    if e in ENG_EXTS:
        return "eng"
    if e == ".zip":
        return "zip"
    if e in (".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".log", ".xml", ".yaml", ".yml"):
        return "text"
    return ""


# ══════════ 照片解码（转正 + 各种手机/相机格式）══════════
def _register_heif() -> None:
    """登记 HEIC/HEIF 读取插件（解码在独立的媒体解码助手进程里·本进程不加载 pillow_heif）。"""
    try:
        from poc_pharma.media_worker import heif
        heif.register_heif_opener()
    except Exception:  # noqa: BLE001
        pass


def _ffmpeg_decode_to_png(raw: bytes, suffix: str) -> bytes:
    """用 ffmpeg 把单张图（JPEG XL 等 Pillow 不认的）解成 PNG。"""
    import tempfile
    fd, src = tempfile.mkstemp(suffix=suffix, prefix="img_src_")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        from poc_pharma.shared import media_subprocess as msp
        p = msp.run(["ffmpeg", "-v", "error", "-i", src, "-frames:v", "1", "-f", "image2pipe",
                     "-vcodec", "png", "-"], capture_output=True, timeout=120, check=False)
        if p.returncode != 0 or not p.stdout:
            raise ValueError("ffmpeg decode failed")
        return p.stdout
    finally:
        try:
            os.remove(src)
        except OSError:
            pass


def _embedded_jpeg(raw: bytes) -> Any:
    """RAW 文件里内嵌的最大一张预览 JPEG（几乎所有相机都存一张全尺寸或半尺寸预览）。"""
    from PIL import Image
    best, best_px = None, 0
    i = raw.find(b"\xff\xd8\xff")
    tries = 0
    while i >= 0 and tries < 64:
        tries += 1
        try:
            im = Image.open(io.BytesIO(raw[i:]))
            px = im.size[0] * im.size[1]
            if px > best_px and im.format == "JPEG":
                im.load()
                best, best_px = im, px
        except Exception:  # noqa: BLE001
            pass
        i = raw.find(b"\xff\xd8\xff", i + 3)
    if best is None:
        raise ValueError("no preview")
    return best


def _decode_raw_photo(raw: bytes) -> Any:
    """相机 RAW → RGB（LibRaw）。新机型 LibRaw 还不认 → 取 RAW 里内嵌的预览 JPEG（够认字）。"""
    from PIL import Image
    try:
        import rawpy
        with rawpy.imread(io.BytesIO(raw)) as r:
            try:
                rgb = r.postprocess(use_camera_wb=True, half_size=True, no_auto_bright=False, output_bps=8)
                return Image.fromarray(rgb)
            except Exception:  # noqa: BLE001
                th = r.extract_thumb()
                if th.format == rawpy.ThumbFormat.JPEG:
                    return Image.open(io.BytesIO(bytes(th.data)))
                return Image.fromarray(th.data)
    except Exception:  # noqa: BLE001 没装 rawpy / LibRaw 打不开
        pass
    try:
        return _embedded_jpeg(raw)
    except Exception:  # noqa: BLE001
        return Image.open(io.BytesIO(raw))      # DNG/TIFF 系 Pillow 还能读出预览


def open_image(name: str, raw: bytes) -> Any:
    """任意照片字节 → PIL.Image（已按 EXIF 方向转正、RGB 或保留透明）。打不开抛 ValueError。"""
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = _MAX_PIXELS
    _register_heif()
    animated = False
    e = ext_of(name)
    try:
        if e in RAW_EXTS:
            img = _decode_raw_photo(raw)
        elif e == ".jxl":
            img = Image.open(io.BytesIO(_ffmpeg_decode_to_png(raw, ".jxl")))
        else:
            try:
                img = Image.open(io.BytesIO(raw))
                img.load()
            except Exception:  # noqa: BLE001 扩展名对不上实际格式 / Pillow 不认 → ffmpeg 再试一次
                img = Image.open(io.BytesIO(_ffmpeg_decode_to_png(raw, e or ".bin")))
    except Exception as exc:  # noqa: BLE001
        raise ValueError("image decode failed") from exc
    animated = int(getattr(img, "n_frames", 1) or 1) > 1
    if not animated:          # 动图转正会丢掉其余帧；动图本身也几乎不带旋转
        try:
            img = ImageOps.exif_transpose(img) or img
        except Exception:  # noqa: BLE001 EXIF 坏了不影响读图
            pass
    if img.mode in ("I;16", "I;16B", "I", "F"):   # 16-bit 灰度（部分 TIFF/HEIF）→ 8-bit
        img = ImageOps.autocontrast(img.convert("I").point(lambda v: v / 256).convert("L"))
    return img


def _encode(img: Any, fmt: str = "JPEG", max_side: int = 0, quality: int = 90) -> bytes:
    """编码前先从像素重建（Pillow 13 的 convert()+save() 会把 JPEG COM 注释段照抄进输出——截图 / 缩略图 / 送模型的图 / 转码图
    都经这里，注释里的坐标 / 人名 / 设备说明不能跟过来）。色彩配置带回去。"""
    from PIL import Image

    from poc_pharma.shared import image_privacy as ip
    if max_side and max(img.size) > max_side:
        img = img.copy()
        img.thumbnail((max_side, max_side), Image.LANCZOS)
    icc = ip.icc_of(img)
    if fmt == "JPEG":
        img = ip.rebuild(img, flatten=True)
    else:
        img = ip.rebuild(img)
    buf = io.BytesIO()
    kw: dict[str, Any] = {"quality": quality} if fmt == "JPEG" else {}
    if icc:
        kw["icc_profile"] = icc
    img.save(buf, format=fmt, **kw)
    return buf.getvalue()


def to_jpeg(name: str, raw: bytes, max_side: int = 0) -> bytes:
    """任意照片 → 转正后的 JPEG（给看图模型/云端模型/OCR 用）。"""
    return _encode(open_image(name, raw), "JPEG", max_side)


def image_frames(name: str, raw: bytes, max_frames: int = 4) -> list[bytes]:
    """动图（GIF/APNG/动态 WebP）→ 去重后的若干帧 PNG；静态图 → [转正 JPEG]（长截图切块）。"""
    from PIL import Image, ImageChops, ImageSequence
    img = open_image(name, raw)
    n = int(getattr(img, "n_frames", 1) or 1)
    if n > 1 and ext_of(name) in ANIMATED_EXTS + (".png",):
        want = sorted({round(i * (n - 1) / max(1, max_frames - 1)) for i in range(max_frames)})
        out: list[bytes] = []
        seen: list[Any] = []
        for idx, fr in enumerate(ImageSequence.Iterator(img)):
            if idx not in want:
                continue
            rgb = fr.convert("RGB")
            sig = rgb.convert("L").resize((max(1, rgb.width // 2), max(1, rgb.height // 2)))
            if any(ImageChops.difference(sig, s0).getextrema()[1] < 24 for s0 in seen):
                continue
            seen.append(sig)
            out.append(_encode(rgb, "PNG"))
        return out or [_encode(img.convert("RGB"), "PNG")]
    jpg = _encode(img, "JPEG")
    w, h = img.size
    if w and h > w * 2.2 and h >= 2000:          # 长截图：切块免得缩到看不清
        from poc_pharma.shared import resume_formats as rf
        return rf.split_long_image(jpg)
    del Image
    return [jpg]


_CLAUDE_FMT = {"PNG": "image/png", "JPEG": "image/jpeg", "GIF": "image/gif", "WEBP": "image/webp"}


def model_image(name: str, raw: bytes, *, max_bytes: int, max_dim: int) -> tuple[str, bytes, str]:
    """给云端模型的原生图片块：只收 jpeg/png/gif/webp → 其余格式（HEIC/AVIF/TIFF/BMP/RAW/JXL/APNG…）
    一律转 JPEG；带 EXIF 旋转的照片也重编码（模型不认 EXIF，横拍会读成躺倒的字）。
    返回 (media_type, 字节, 处理方式："" 原样 / "convert" 转格式或转正 / "resize" 缩小)。"""
    from PIL import Image
    _register_heif()
    try:
        probe = Image.open(io.BytesIO(raw))
        fmt = (probe.format or "").upper()
        orient = int((probe.getexif() or {}).get(274, 1) or 1)
        w, h = probe.size
        animated = int(getattr(probe, "n_frames", 1) or 1) > 1
    except Exception:  # noqa: BLE001
        fmt, orient, w, h, animated = "", 1, 0, 0, False
    media = _CLAUDE_FMT.get(fmt)
    if fmt == "PNG" and animated:               # APNG：模型只看第一帧，转成静态 PNG 免得被拒
        media = None
    if media and orient == 1 and len(raw) <= max_bytes and max(w, h) <= max_dim and ext_of(name) not in RAW_EXTS:
        return media, raw, ""
    img = open_image(name, raw)
    why = "resize" if (len(raw) > max_bytes or max(img.size) > max_dim) else "convert"
    return "image/jpeg", _encode(img, "JPEG", max_dim, 85), why


# ── Motion Photo（三星/谷歌·JPEG 尾部嵌一段 MP4）──
_MP4_BRANDS = (b"ftypmp4", b"ftypisom", b"ftypmp42", b"ftypqt", b"ftypheic", b"ftypavc1", b"ftypiso")


def motion_photo_video(raw: bytes) -> bytes | None:
    """JPEG 里嵌的短视频 → MP4 字节；没有 → None。只找 JPEG 结束标记之后的 MP4 头。"""
    if raw[:2] != b"\xff\xd8":
        return None
    eoi = raw.find(b"\xff\xd9", 2)
    while eoi > 0:
        for b in _MP4_BRANDS:
            i = raw.find(b, eoi)
            if i >= 4:
                start = i - 4
                size = int.from_bytes(raw[start:i], "big")
                if 8 <= size <= 64 and len(raw) - start > 1024:
                    return raw[start:]
        nxt = raw.find(b"\xff\xd9", eoi + 2)
        eoi = nxt
    return None


# ══════════ 文档：老格式转换 / SVG / Lottie / 网页 ══════════
def convert_legacy(name: str, raw: bytes, timeout: float = 240) -> tuple[str, bytes]:
    """老格式（doc/wps/rtf/ppt/xls/et/key/pages/numbers…）→ (新文件名, docx/pptx/xlsx 字节)。
    交给本机隔离容器转换（同步调用·调用方放线程池）。转不了 → ("", b"")。"""
    if ext_of(name) not in CONVERT_TARGET or not raw or not _URL or _URL.lower() == "off":
        return "", b""
    import base64

    import httpx
    try:
        with httpx.Client(timeout=timeout, trust_env=False) as c:
            r = c.post(f"{_URL}/v1/convert", json={"name": name, "data_b64": base64.b64encode(raw).decode("ascii")})
        d = r.json() if r.status_code == 200 else {}
        if d.get("ok") and d.get("data_b64"):
            return str(d.get("name") or ""), base64.b64decode(d["data_b64"])
    except Exception as exc:  # noqa: BLE001
        print(f"[media-reader] 文档转换失败: {type(exc).__name__}")
    return "", b""


def legacy_hint(name: str) -> str:
    e = ext_of(name)
    what = {".doc": "老版 Word", ".wps": "WPS 文字", ".rtf": "RTF", ".pages": "Pages", ".odt": "ODT",
            ".ppt": "老版 PPT", ".dps": "WPS 演示", ".key": "Keynote", ".odp": "ODP",
            ".xls": "老版 Excel", ".et": "WPS 表格", ".numbers": "Numbers", ".ods": "ODS"}.get(e, "这种")
    to = {"docx": "Word（.docx）或 PDF", "pptx": "PPT（.pptx）或 PDF", "xlsx": "Excel（.xlsx）"}.get(
        CONVERT_TARGET.get(e, ""), "PDF")
    return f"{what}文件这次没能转换，请另存为 {to} 后再传"


def svg_text(raw: bytes) -> str:
    """SVG 里的文字（<text>/<tspan>/<title>/<desc>）。不解析外部实体、不联网。"""
    try:
        from lxml import etree
        parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
        root = etree.fromstring(raw, parser=parser)
    except Exception:  # noqa: BLE001
        s = raw.decode("utf-8", "replace")
        return " ".join(re.sub(r"<[^>]+>", " ", m) for m in re.findall(r"<text[^>]*>(.*?)</text>", s, re.S)).strip()
    out: list[str] = []
    for el in root.iter():
        tag = str(el.tag).rsplit("}", 1)[-1].lower() if isinstance(el.tag, str) else ""
        if tag in ("text", "title", "desc"):
            t = " ".join("".join(el.itertext()).split())
            if t:
                out.append(t)
    return "\n".join(dict.fromkeys(out))


def lottie_text(raw: bytes) -> str | None:
    """Lottie 动画 JSON → 文字图层里的字。不是 Lottie → None（按普通 JSON 处理）。"""
    try:
        d = json.loads(raw.decode("utf-8-sig"))
    except Exception:  # noqa: BLE001
        return None
    if not (isinstance(d, dict) and "layers" in d and ("fr" in d or "ip" in d) and "v" in d):
        return None
    out: list[str] = []

    def walk(layers: Any) -> None:
        for ly in layers or []:
            if not isinstance(ly, dict):
                continue
            t = ly.get("t")
            if isinstance(t, dict):
                for k in ((t.get("d") or {}).get("k") or []):
                    s = ((k or {}).get("s") or {}).get("t")
                    if isinstance(s, str) and s.strip():
                        out.append(s.strip().replace("\r", "\n"))
            if ly.get("nm") and ly.get("ty") == 5:
                pass
            walk(ly.get("layers"))
    walk(d.get("layers"))
    for a in d.get("assets") or []:
        if isinstance(a, dict):
            walk(a.get("layers"))
    title = str(d.get("nm") or "").strip()
    lines = list(dict.fromkeys(out))
    return "\n".join(([f"[动画] {title}"] if title else []) + lines)


def web_visible_text(raw: bytes) -> tuple[str, dict[str, Any]]:
    """网页 → 可见文字（脚本不执行、隐藏文字丢弃·含注入）。与简历同一个实现。"""
    from poc_pharma.shared import resume_formats as rf
    return rf.html_to_text(raw)


def is_web_project(names: list[str]) -> bool:
    """zip 是不是一个网页项目（有网页 + 有脚本/样式）——是就整包渲染，不是就逐个文档入库。"""
    low = [n.lower() for n in names]
    return any(n.endswith(WEB_EXTS) for n in low) and any(n.endswith((".js", ".css", ".mjs")) for n in low)


__all__ = ["ANIMATED_EXTS", "AUDIO_EXTS", "CONVERT_TARGET", "ENG_EXTS", "DOC_EXTS", "IMAGE_EXTS", "MEDIA_EXTS", "RAW_EXTS",
           "RASTER_EXTS", "SVG_EXTS", "UNDECODABLE_VIDEO", "VIDEO_EXTS", "WEB_EXTS", "convert_legacy", "ext_of",
           "image_frames", "is_web_project", "kind_of", "legacy_hint", "lottie_text", "model_image",
           "motion_photo_video", "open_image", "svg_text", "to_jpeg", "web_visible_text"]
