"""内容中心素材判型（专业视频全做·G1「素材进来」）。

各种相机/视频机（大疆/索尼/尼康/佳能…）的各种比例、各种 bit、各种格式、各种码率都要支持，8K RAW 也要能处理。这里只回答
一件事：**这串文件头是什么格式**（扩展名只做辅助，用来分开文件头相同的格式，如 CR3/CRM、.insv/.mp4）。能不能直接用（解
码器在不在、要不要先冲印成 JPEG）由 content_upload 入库时再用 ffprobe / LibRaw 实测决定。

返回的 kind 是「这是哪一类素材」：image / video / audio；family 更细：
- raster      普通图片（成片模块直接能开的不必转换；AVIF/JXL/TIFF/PSD/EXR/DPX 入库时冲一张 JPEG 给成片用）
- photo_raw   相机照片 RAW（LibRaw 冲印成 JPEG·原文件保留）
- video       普通视频（H.264/H.265/ProRes/DNxHR/AV1… 能不能解由 ffprobe 定）
- video_raw   视频 RAW / 私有格式（BRAW/R3D/N-RAW/CRM/ARRIRAW/CinemaDNG/全景原片）——收下、标「需要转码」并给具体做法
- audio       音频
**绝不直接拒收专业格式**：认得出的都收；只拒可执行文件/网页/脚本/文档这类根本不是素材的东西。
"""
from __future__ import annotations

import struct
from typing import Any

HEAD_BYTES = 64 * 1024        # 判型读这么多（MXF 允许最多 64KB 的 run-in；TIFF 的 IFD0 也在这里面）

# ── 需要转码的格式：给人看的名字 + 具体做法（中文原文·英/马译文在前端词典·test_v1020_upload 锁）──
GUIDES: dict[str, str] = {
    "prores_raw": "Apple ProRes RAW 暂时不能直接剪辑。拍摄时同时录了 ProRes 422 或 H.264 的，请传那一份；"
                  "否则请在 Mac 上用 Final Cut Pro 或 DaVinci Resolve 导出 ProRes 422 HQ 或 H.265 后再传。",
    "braw": "Blackmagic RAW 暂时不能直接剪辑。相机同时录了 H.264 代理文件的（如 PYXIS、URSA Cine），请传代理文件；"
            "否则请在 DaVinci Resolve 里导出 ProRes 422 HQ 或 H.265 后再传。",
    "r3d": "RED R3D 暂时不能直接剪辑。请在 REDCINE-X PRO 或 DaVinci Resolve 里导出 ProRes 422 HQ 或 H.265 后再传。",
    "nraw": "尼康 N-RAW（.NEV）暂时不能直接剪辑。Z8、Z9 录 N-RAW 时会同时存一份 MP4 回放文件，请传那一份；"
            "否则请在 DaVinci Resolve Studio 里导出 ProRes 422 HQ 或 H.265 后再传。",
    "crm": "佳能 Cinema RAW Light（.CRM）暂时不能直接剪辑。相机同时录了代理文件的，请传代理文件；"
           "否则请用佳能 Cinema RAW Development 或 DaVinci Resolve 转成 ProRes 422 HQ 或 H.265 后再传。",
    "mxf_codec": "这段 MXF 里的画面编码（如索尼 X-OCN、ARRIRAW）暂时不能直接剪辑。BURANO、VENICE 同时录了 XAVC 的，"
                 "请传 XAVC 那一份；否则请在 Sony RAW Viewer 或 DaVinci Resolve 里导出 ProRes 422 HQ 或 H.265 后再传。",
    "arriraw": "ARRIRAW 暂时不能直接剪辑。请在 DaVinci Resolve 里导出 ProRes 422 HQ 或 H.265 后再传。",
    "cinemadng": "CinemaDNG 是一帧一张的序列，不能直接当视频剪。请在 DaVinci Resolve 里把整段序列导出成 ProRes 422 HQ 或 H.265 后再传。",
    "apv": "三星 APV 编码暂时不能直接剪辑。以后拍摄可在手机相机设置里改用 HEVC；已拍的请用支持 APV 的剪辑软件导出 H.265 后再传。",
    "insv": "Insta360 全景原片（.insv）要先拼接。请在 Insta360 Studio 里导出平面画面（重构图）或全景 MP4 后再传。",
    "osv": "DJI 全景原片（.OSV）要先拼接。请在 DJI Studio 或 DJI Mimo 里导出平面画面或全景 MP4 后再传。",
    "gopro360": "GoPro 全景原片（.360）要先转换。请在 GoPro Player 里导出平面画面或全景 MP4 后再传。",
    "video_codec": "这段视频的编码暂时读不出来。相机同时录了代理或 MP4 的，请传那一份；"
                   "否则请在剪辑软件里导出 ProRes 422 HQ 或 H.265 后再传。",
    "photo_raw": "这张相机 RAW 暂时冲印不出来（可能是很新的机型）。请在相机厂商软件或 Lightroom 里导出 JPEG 或 16 位 TIFF 后再传。",
    "image": "这张图片读不出来。请导出成 JPEG 或 PNG 后再传。",
    "audio": "这段音频读不出来。请导出成 WAV 或 MP3 后再传。",
}

LABELS: dict[str, str] = {
    "prores_raw": "Apple ProRes RAW", "braw": "Blackmagic RAW", "r3d": "RED R3D", "nraw": "Nikon N-RAW",
    "crm": "Canon Cinema RAW Light", "mxf_codec": "MXF (X-OCN / ARRIRAW)", "arriraw": "ARRIRAW", "cinemadng": "CinemaDNG",
    "apv": "Samsung APV", "insv": "Insta360 360°", "osv": "DJI Osmo 360", "gopro360": "GoPro MAX 360",
    "video_codec": "", "photo_raw": "", "image": "", "audio": "",
}

# ── 每种入库扩展名 → 展示名（容器/格式·不含编码细节——编码由素材识别负责）──
FMT_LABELS: dict[str, str] = {
    "jpg": "JPEG", "png": "PNG", "gif": "GIF", "webp": "WebP", "bmp": "BMP", "heic": "HEIC", "avif": "AVIF", "jxl": "JPEG XL",
    "tif": "TIFF", "psd": "PSD", "exr": "OpenEXR", "dpx": "DPX",
    "dng": "DNG", "cr2": "Canon CR2", "cr3": "Canon CR3", "crw": "Canon CRW", "nef": "Nikon NEF", "nrw": "Nikon NRW",
    "arw": "Sony ARW", "srf": "Sony SRF", "sr2": "Sony SR2", "raf": "Fujifilm RAF", "orf": "Olympus ORF", "rw2": "Panasonic RW2",
    "rwl": "Leica RWL", "pef": "Pentax PEF", "srw": "Samsung SRW", "x3f": "Sigma X3F", "3fr": "Hasselblad 3FR",
    "fff": "Hasselblad FFF", "iiq": "Phase One IIQ", "mos": "Leaf MOS", "mrw": "Minolta MRW", "erf": "Epson ERF",
    "kdc": "Kodak KDC", "dcr": "Kodak DCR", "mef": "Mamiya MEF", "gpr": "GoPro GPR",
    "mp4": "MP4", "mov": "MOV", "m4v": "M4V", "3gp": "3GP", "mxf": "MXF", "mts": "AVCHD (MTS)", "m2ts": "M2TS", "ts": "MPEG-TS",
    "mpg": "MPEG-PS", "vob": "DVD VOB", "avi": "AVI", "mkv": "MKV", "webm": "WebM", "wmv": "WMV", "flv": "FLV",
    "braw": "Blackmagic RAW", "r3d": "RED R3D", "nev": "Nikon N-RAW", "crm": "Canon Cinema RAW Light", "ari": "ARRIRAW",
    "insv": "Insta360", "osv": "DJI Osmo 360", "360": "GoPro 360",
    "mp3": "MP3", "m4a": "M4A", "wav": "WAV", "aif": "AIFF", "caf": "CAF", "flac": "FLAC", "ogg": "Ogg", "aac": "AAC",
    "ac3": "AC-3", "dts": "DTS", "amr": "AMR", "wma": "WMA",
}

# ffmpeg 解复用器（给成片/识别直接用 -f 指定·不让 ffmpeg 自己猜）
DEMUXER: dict[str, str] = {
    "mp4": "mov", "mov": "mov", "m4v": "mov", "3gp": "mov", "braw": "mov", "insv": "mov", "osv": "mov", "360": "mov",
    "crm": "mov", "m4a": "mov", "mxf": "mxf", "mts": "mpegts", "m2ts": "mpegts", "ts": "mpegts",
    "mpg": "mpeg", "vob": "mpeg", "avi": "avi", "mkv": "matroska", "webm": "matroska", "wmv": "asf", "wma": "asf",
    "flv": "flv", "wav": "wav", "aif": "aiff", "caf": "caf", "flac": "flac", "ogg": "ogg", "mp3": "mp3", "aac": "aac",
    "ac3": "ac3", "dts": "dts", "amr": "amr",
}

PHOTO_RAW_EXTS = frozenset({"dng", "cr2", "cr3", "crw", "nef", "nrw", "arw", "srf", "sr2", "raf", "orf", "rw2", "rwl",
                            "pef", "srw", "x3f", "3fr", "fff", "iiq", "mos", "mrw", "erf", "kdc", "dcr", "mef", "gpr"})
# 成片模块（Pillow）能直接打开、不必另冲 JPEG 的图片
RENDER_READY_IMAGES = frozenset({"jpg", "png", "gif", "webp", "bmp", "heic"})

# ISO-BMFF 主品牌（小写比较前先去尾空格）。XAVC=索尼 XAVC S/HS·CAEP=佳能相机（ExifTool 品牌表）；
# 其余相机/手机常见：MSNV 索尼·NIKO 尼康·pana 松下·FUJI 富士·caqv 卡西欧……认不得的主品牌再看兼容品牌
_VIDEO_BRANDS = frozenset({b"isom", b"iso2", b"iso3", b"iso4", b"iso5", b"iso6", b"iso7", b"iso8", b"iso9", b"mp41",
                           b"mp42", b"mp71", b"avc1", b"hvc1", b"hev1", b"av01", b"dash", b"msdh", b"msix", b"MSNV",
                           b"3gp4", b"3gp5", b"3gp6", b"3gp7", b"3g2a", b"3g2b", b"3g2c", b"mmp4", b"M4V ", b"M4VP",
                           b"M4VH", b"f4v ", b"XAVC", b"CAEP", b"NIKO", b"pana", b"FUJI", b"caqv", b"KDDI", b"ROSS",
                           b"mqt ", b"MSMV", b"jvc ", b"sdv ", b"niko"})
_HEIF_BRANDS = frozenset({b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1"})
_AUDIO_BRANDS = frozenset({b"M4A ", b"M4B ", b"M4P ", b"F4A ", b"F4B "})

_MXF_KEY = bytes.fromhex("060e2b34020501010d010201")     # 分区包键（头分区·ExifTool/SMPTE 377）
_ASF_GUID = bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")
_EXR = b"\x76\x2f\x31\x01"
_JXL_BOX = b"\x00\x00\x00\x0cJXL \r\n\x87\n"


def ext_hint(name: str) -> str:
    n = str(name or "").rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    return n.rsplit(".", 1)[-1].lower() if "." in n else ""


def _dangerous(h: bytes) -> bool:
    """明显不是素材的东西（可执行文件/脚本/网页/文档/压缩包/纯文本）——任何扩展名都不收。"""
    if h[:2] == b"MZ" or h[:4] in (b"\x7fELF", b"\xca\xfe\xba\xbe", b"\xfe\xed\xfa\xce", b"\xfe\xed\xfa\xcf",
                                   b"\xce\xfa\xed\xfe", b"\xcf\xfa\xed\xfe", b"PK\x03\x04", b"%PDF", b"{\\rt", b"Rar!"):
        return True
    if h[:2] == b"#!" and not h.startswith(b"#!AMR"):
        return True
    s = h[:512].lstrip(b"\xef\xbb\xbf \t\r\n")
    if s[:1] in (b"<", b"{", b"["):
        return True
    sample = h[:512]
    return bool(sample) and all(32 <= c < 127 or c in (9, 10, 13) for c in sample)


def _r(kind: str, ext: str, family: str, *, transcode: str = "", fmt: str = "", verified: bool = True) -> dict[str, Any]:
    out: dict[str, Any] = {"kind": kind, "ext": ext, "family": family, "fmt": fmt or ext,
                           "fmt_label": FMT_LABELS.get(ext, ext.upper()), "demuxer": DEMUXER.get(ext, ""),
                           "transcode": transcode, "verified": verified}
    out["derive"] = (family == "photo_raw") or (family == "raster" and ext not in RENDER_READY_IMAGES)
    return out


# ── TIFF 族：读 IFD0 的 Make / DNGVersion / CinemaDNG 标签 ─────────────────
def _tiff_tags(h: bytes) -> dict[int, Any]:
    """IFD0 里少数几个标签（只在文件头 64KB 内解析·越界就当没有）。"""
    try:
        bo = "<" if h[:2] == b"II" else ">"
        (off,) = struct.unpack(bo + "I", h[4:8])
        if off < 8 or off + 2 > len(h):
            return {}
        (n,) = struct.unpack(bo + "H", h[off:off + 2])
        out: dict[int, Any] = {}
        for i in range(min(n, 512)):
            e = off + 2 + i * 12
            if e + 12 > len(h):
                break
            tag, typ, cnt = struct.unpack(bo + "HHI", h[e:e + 8])
            if tag == 0x010F and typ == 2:            # Make（ASCII）
                vo = e + 8 if cnt <= 4 else struct.unpack(bo + "I", h[e + 8:e + 12])[0]
                if vo + cnt <= len(h):
                    out[tag] = h[vo:vo + cnt].split(b"\x00", 1)[0].decode("latin-1", "ignore").strip()
            elif tag in (0xC612, 0xC763, 0xC764):     # DNGVersion / TimeCodes / FrameRate（CinemaDNG）
                out[tag] = True
        return out
    except (struct.error, ValueError):
        return {}


_MAKE_RAW: tuple[tuple[str, str], ...] = (
    ("NIKON", "nef"), ("SONY", "arw"), ("PENTAX", "pef"), ("RICOH", "pef"), ("SAMSUNG", "srw"), ("HASSELBLAD", "3fr"),
    ("PHASE ONE", "iiq"), ("LEAF", "mos"), ("KODAK", "dcr"), ("EASTMAN KODAK", "dcr"), ("MAMIYA", "mef"),
    ("SEIKO EPSON", "erf"), ("EPSON", "erf"), ("CANON", "cr2"), ("GOPRO", "gpr"),
)


def _tiff(h: bytes, hint: str) -> dict[str, Any]:
    if h[8:10] == b"CR" and h[10:11] == b"\x02":
        return _r("image", "cr2", "photo_raw")
    tags = _tiff_tags(h)
    if 0xC612 in tags:
        if 0xC763 in tags or 0xC764 in tags:
            return _r("video", "dng", "video_raw", transcode="cinemadng", fmt="cinemadng")
        return _r("image", "gpr" if hint == "gpr" else "dng", "photo_raw")
    if hint in PHOTO_RAW_EXTS:                       # 同一家有好几个扩展名（NEF/NRW·ARW/SRF/SR2…）：扩展名分
        return _r("image", hint, "photo_raw")
    make = str(tags.get(0x010F) or "").upper()
    for key, ext in _MAKE_RAW:
        if make.startswith(key):
            if ext == "cr2":                         # 佳能 TIFF 头而不是 CR2 标记：多半是普通 TIFF 照片
                break
            return _r("image", ext, "photo_raw")
    return _r("image", "tif", "raster")


# ── ISO-BMFF / QuickTime ────────────────────────────────────────────────
def _compat_brands(h: bytes) -> list[bytes]:
    try:
        (size,) = struct.unpack(">I", h[:4])
    except struct.error:
        return []
    size = min(size, len(h), 4096)
    return [h[i:i + 4] for i in range(16, size - 3, 4)]


_QT_ATOMS = (b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot", b"uuid")


def _isobmff(h: bytes, hint: str) -> dict[str, Any] | None:
    if h[4:8] != b"ftyp":                             # 老 QuickTime 不写 ftyp、第一个盒子直接是 moov/mdat/wide
        return _special_by_hint(hint, "mov") if h[4:8] in _QT_ATOMS and len(h) >= 12 else None
    brand = h[8:12]
    if brand == b"crx ":                             # CR3 与 CRM 主品牌相同（ExifTool：靠压缩器版本区分）→ 扩展名分
        if hint == "crm":
            return _r("video", "crm", "video_raw", transcode="crm")
        return _r("image", "cr3", "photo_raw")
    if brand in _HEIF_BRANDS:
        return _r("image", "heic", "raster")
    if brand in (b"avif", b"avis"):
        return _r("image", "avif", "raster")
    if brand in _AUDIO_BRANDS:
        return _r("audio", "m4a", "audio")
    if brand == b"qt  ":
        base = "mov"
    elif brand in _VIDEO_BRANDS:
        base = "mp4"
    else:
        compat = _compat_brands(h)
        if any(b == b"qt  " for b in compat):
            base = "mov"
        elif any(b in _VIDEO_BRANDS for b in compat):
            base = "mp4"
        elif any(b in _HEIF_BRANDS for b in compat):
            return _r("image", "heic", "raster")
        else:
            return None
    return _special_by_hint(hint, base)


def _special_by_hint(hint: str, base: str) -> dict[str, Any]:
    """文件头只是普通 MP4/MOV 的私有格式：Blackmagic RAW / 全景原片 / 尼康 N-RAW → 扩展名分。"""
    if hint == "braw":
        return _r("video", "braw", "video_raw", transcode="braw")
    if hint == "insv":
        return _r("video", "insv", "video_raw", transcode="insv")
    if hint == "osv":
        return _r("video", "osv", "video_raw", transcode="osv")
    if hint == "360":
        return _r("video", "360", "video_raw", transcode="gopro360")
    if hint == "nev":
        return _r("video", "nev", "video_raw", transcode="nraw")
    if base == "mp4" and hint in ("m4v", "3gp", "3g2"):
        return _r("video", "m4v" if hint == "m4v" else "3gp", "video")
    return _r("video", base, "video")


def _ebml_doctype(h: bytes) -> str:
    i = h.find(b"\x42\x82", 4, 80)
    if i < 0:
        return ""
    ln = h[i + 2] & 0x7F if i + 2 < len(h) else 0
    return h[i + 3:i + 3 + ln].decode("ascii", "ignore")


def _mpeg_ts(h: bytes, stride: int, start: int) -> bool:
    need = start + stride * 3
    return len(h) > need and all(h[start + k * stride] == 0x47 for k in range(4))


def classify(head: bytes, name: str = "") -> dict[str, Any] | None:
    """文件头（最多 HEAD_BYTES）+ 客户端文件名 → 素材格式说明；认不出/不是素材 → None。

    返回 {kind, ext, family, fmt, fmt_label, demuxer, transcode, derive, verified}：ext=服务端存盘用的扩展名；
    transcode≠"" 表示文件头/扩展名已经能断定要转码；derive=入库时要冲一张 JPEG 给成片用；verified=False 表示只凭扩展名
    认的（文件头没有公开的特征）。"""
    h = head or b""
    hint = ext_hint(name)
    if len(h) < 4:
        return None
    # 图片
    if h.startswith(b"\xff\xd8\xff"):
        return _r("image", "jpg", "raster")
    if h.startswith(b"\x89PNG\r\n\x1a\n"):
        return _r("image", "png", "raster")
    if h[:6] in (b"GIF87a", b"GIF89a"):
        return _r("image", "gif", "raster")
    if h[:4] == b"RIFF" and h[8:12] == b"WEBP":
        return _r("image", "webp", "raster")
    if h[:2] == b"BM" and len(h) >= 18 and h[6:10] == b"\x00\x00\x00\x00" and h[14] in (12, 40, 52, 56, 64, 108, 124):
        return _r("image", "bmp", "raster")
    if h.startswith(b"\xff\x0a") or h.startswith(_JXL_BOX):
        return _r("image", "jxl", "raster")
    if h[:4] in (b"II*\x00", b"MM\x00*"):
        return _tiff(h, hint)
    if h[:4] in (b"IIRO", b"IIRS", b"MMOR"):
        return _r("image", "orf", "photo_raw")
    if h[:4] == b"IIU\x00":
        return _r("image", "rwl" if hint == "rwl" else "rw2", "photo_raw")
    if h.startswith(b"FUJIFILMCCD-RAW"):
        return _r("image", "raf", "photo_raw")
    if h[:4] == b"FOVb":
        return _r("image", "x3f", "photo_raw")
    if h[:4] == b"\x00MRM":
        return _r("image", "mrw", "photo_raw")
    if h[:2] == b"II" and h[6:14] in (b"HEAPCCDR", b"HEAPJPGM"):
        return _r("image", "crw", "photo_raw")
    if h[:4] == b"8BPS":
        return _r("image", "psd", "raster")
    if h[:4] == _EXR:
        return _r("image", "exr", "raster")
    if h[:4] in (b"SDPX", b"XPDS"):
        return _r("image", "dpx", "raster")
    # 视频 RAW / 私有
    if h[4:8] in (b"RED1", b"RED2"):
        return _r("video", "r3d", "video_raw", transcode="r3d")
    if h[:4] == b"ARRI":
        return _r("video", "ari", "video_raw", transcode="arriraw")
    # 音频（RIFF/RF64/BW64 要在 AVI 之前看第 8 字节）
    if h[:4] in (b"RIFF", b"RF64", b"BW64") and h[8:12] == b"WAVE":
        return _r("audio", "wav", "audio")
    if h[:4] == b"RIFF" and h[8:12] in (b"AVI ", b"AVIX"):
        return _r("video", "avi", "video")
    if h[:4] == b"FORM" and h[8:12] in (b"AIFF", b"AIFC"):
        return _r("audio", "aif", "audio")
    if h[:4] == b"caff":
        return _r("audio", "caf", "audio")
    # 容器
    if len(h) >= 12 and (h[4:8] == b"ftyp" or h[4:8] in _QT_ATOMS):
        return _isobmff(h, hint)
    if h.startswith(b"\x1a\x45\xdf\xa3"):
        return _r("video", "webm" if _ebml_doctype(h) == "webm" else "mkv", "video")
    mxf_at = h.find(_MXF_KEY, 0, HEAD_BYTES)
    if 0 <= mxf_at:
        return _r("video", "mxf", "video")
    if _mpeg_ts(h, 188, 0):
        return _r("video", "ts", "video")
    if _mpeg_ts(h, 192, 4):                          # BDAV/AVCHD：每包前 4 字节时间戳 → 192 字节一包
        return _r("video", "mts" if hint == "mts" else "m2ts", "video")
    if h[:4] == b"\x00\x00\x01\xba":
        return _r("video", "vob" if hint == "vob" else "mpg", "video")
    if h[:16] == _ASF_GUID:
        return _r("audio", "wma", "audio") if hint == "wma" else _r("video", "wmv", "video")
    if h[:4] == b"FLV\x01":
        return _r("video", "flv", "video")
    if h.startswith(b"OggS"):
        return _r("audio", "ogg", "audio")
    if h.startswith(b"fLaC"):
        return _r("audio", "flac", "audio")
    if h.startswith(b"#!AMR"):
        return _r("audio", "amr", "audio")
    if h[:2] == b"\x0b\x77":
        return _r("audio", "ac3", "audio")
    if h[:4] == b"\x7f\xfe\x80\x01":
        return _r("audio", "dts", "audio")
    if h.startswith(b"ID3") or (h[0] == 0xFF and h[1] in (0xFB, 0xF3, 0xF2, 0xFA)):
        return _r("audio", "mp3", "audio")
    if h[0] == 0xFF and h[1] in (0xF1, 0xF9):
        return _r("audio", "aac", "audio")
    # 文件头没有公开特征的私有视频 RAW：只凭扩展名收（不是可执行/文本才收·入库标「需要转码」）
    if not _dangerous(h):
        if hint == "nev":
            return _r("video", "nev", "video_raw", transcode="nraw", verified=False)
        if hint == "braw":
            return _r("video", "braw", "video_raw", transcode="braw", verified=False)
        if hint == "crm":
            return _r("video", "crm", "video_raw", transcode="crm", verified=False)
    return None


def guide(key: str) -> dict[str, str]:
    """需要转码的说明（界面显示）：{key, label, guide}。"""
    k = key if key in GUIDES else "video_codec"
    return {"key": k, "label": LABELS.get(k, ""), "guide": GUIDES[k]}


__all__ = ["DEMUXER", "FMT_LABELS", "GUIDES", "HEAD_BYTES", "LABELS", "PHOTO_RAW_EXTS", "RENDER_READY_IMAGES",
           "classify", "ext_hint", "guide"]
