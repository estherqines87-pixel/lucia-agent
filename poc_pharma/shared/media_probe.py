"""素材自动识别（专业视频全做）。

一个媒体文件 → 统一结构 `probe`（字段契约见下·给成片组 / 素材库 / AI 同事用）。只读本机文件，不出网：
- 视频 / 音频：ffprobe（参数数组·不经 shell·`-protocol_whitelist file` 只许读本地文件·超时杀进程·低优先级 nice）；
  另取前 240 个视频包的时间戳判可变帧率。
- 照片（JPEG / HEIC / PNG / WebP / 相机 RAW）：Pillow 读 EXIF（HEIC 走 media_reader 已注册的 HEIF 读取插件·解码在独立的媒体解码助手进程，
  RAW 读不开时取 media_reader 的内嵌预览图 EXIF；CR3 读 CMT1 盒里的 TIFF）。
- 厂商私有块（Sony NRT XML、Canon uuid/CNTH、Nikon NCTG、Panasonic PANA、GoPro GPMF…）ffprobe 读不到 →
  `register_vendor_reader()` 登记的读取器补（接了 ExifTool·独立进程·见 media_exiftool·机器上没有 exiftool就跳过）。DJI
  dvtm 的色彩模式、Canon cndm 的变形倍率 ExifTool 也读不到（telemetry-parser 才有·未引入）。

识别规则编号对照调研报告附录 P3「R1–R28」；每一项结论都带置信度（high / medium / low）与依据（规则号 + 证据），
低置信的进 `needs_confirm`，界面让人点选（品牌→型号 + 色彩 / 帧率意图 / 镜头 三个开关），选完按「同机型同设置」记住
（企业级·见 media_library）。

══ probe 字段契约（v=2·字段只增不改名；改语义必须升 PROBE_VERSION·旧素材会被后台自动重识别）══
probe = {
  "v": 2, "ok": bool, "error": "" | "file_missing" | "unreadable" | "timeout" | "no_tool" | "no_engine",
  "at": "2026-10-20T08:00:00+00:00",          # 识别时间（UTC）
  "tool": "ffprobe" | "pillow",
  "kind": "video" | "audio" | "image" | "unknown",
  "container": {"format": "mov,mp4,…", "label": "MOV", "brand": "qt  ", "duration": 12.3 | None,
                "bit_rate": 12345678 | None, "size": 1234 | None},
  "video": None | {
      "codec": "hevc", "codec_label": "H.265", "profile": "Main 10", "codec_tag": "hvc1",
      "pix_fmt": "yuv420p10le", "bit_depth": 10 | None, "chroma": "4:2:0" | "4:2:2" | "4:4:4" | "RGB" | … | None,
      "width": 3840, "height": 2160,                       # 存储（编码）宽高
      "sar": "1:1", "dar": "16:9" | None,
      "rotation": 0,                                       # ffprobe 显示矩阵角度（FFmpeg 口径=逆时针度数·-90=要顺时针转 90 才正）
      "display_width": 3840, "display_height": 2160,       # 按 SAR 去挤压 + 按旋转转正之后的显示宽高
      "fps": {"num": 120000, "den": 1001, "value": 119.88, "label": "119.88"} | None,   # 有效帧率（可变帧率用平均帧率）
      "r_fps": {…} | None, "avg_fps": {…} | None,          # ffprobe r_frame_rate / avg_frame_rate 原值
      "vfr": bool, "frames": int | None, "duration": float | None, "bit_rate": int | None,
      "field_order": "progressive" | "tt" | "bb" | … | None,
      "color": {"primaries": "bt2020", "transfer": "arib-std-b67", "matrix": "bt2020nc", "range": "tv"},
      "hdr": {"format": "sdr" | "hlg" | "pq" | "dolby_vision", "dv_profile": int | None, "dv_compat_id": int | None,
              "mastering": bool, "cll": bool},
      "timecode": "01:02:03:04" | None,
      "spherical": None | {"projection": "equirectangular" | "cubemap" | …, "yaw": 0, "pitch": 0, "roll": 0},
      "stereo3d": str | None },
  "audio": [{"codec": "pcm_f32le", "codec_label": "PCM 32bit 浮点", "sample_rate": 48000, "channels": 2,
             "layout": "stereo", "bit_depth": 32 | None, "float": bool, "bit_rate": int | None}],
  "data_tracks": ["tmcd", "rtmd", …],                     # 定时/私有元数据轨的四字符码（只记名字·内容不解析）
  "camera": {"make": "Sony", "model": "ILME-FX3", "software": "", "lens": "", "brand": "sony" | "",
             "brand_label": "Sony" | "", "model_label": "FX3" | ""},
  "shot": None | {"at": "2026-10-01T16:30:00+08:00", "date": "2026-10-01", "tz": "local" | "utc", "source": "…"},
  "place": None | {"lat": 31.23, "lon": 121.47, "precision_km": 1.1, "source": "ISO6709" | "EXIF"},  # 只存粗化坐标
  "photo": None | {"format": "JPEG", "exposure": "1/125", "f_number": 2.8, "iso": 400, "focal_mm": 35.0,
                   "lens": "…", "raw": bool, "animated": bool, "orientation": 1, "bit_depth": 8 | None},
  "detect": {轴: {"value": …, "conf": "high" | "medium" | "low", "rule": "R4", "evidence": "color_transfer=arib-std-b67", …}},
      # 轴：camera / orientation / color(+family·suspect) / speed(+factor·to_fps) / lens / vfr / spherical /
      #      audio_float / timecode(+source) / raw —— 照片只有 camera / orientation / raw；音频只有 camera / audio_float / timecode
  "needs_confirm": ["camera" | "color" | "speed" | "lens"],   # 识别不到 / 低置信 → 界面让人点选
  "signature": "16 位十六进制", "signature_text": "video|sony|ILME-FX3|hevc|Main 10|10|4:2:0|3840x2160|120000/1001|bt709|bt709|1:1",
  "unavailable": ["vendor_log", "sq_mode", "lens_name"],      # 需要厂商私有块读取器才能识别的项（本期没有）
}
值的取值表：color.value ∈ COLOR_OPTS 键；speed.value ∈ {"normal","slowmo","already","timelapse"}；lens.value ∈ 倍率浮
点（1.0 = 不是变形）；orientation.value ∈ {"landscape","portrait","square"}；spherical.value ∈ {"none","equirect",
"cubemap","unstitched"(全景原片要先拼接·R23/R24)}；raw.value ∈ {"none","photo_raw","video_raw"}。（只增不改·v 不变）：
- "partial": True —— 视频 RAW / 全景原片 ffprobe 读不出来（ok=False·照常退避重试·到上限就停），detect 里仍有
  raw(R28·文件头/扩展名/上传组转码键) 与 camera(R1c·文件名或格式推品牌·低置信)，必要时 spherical(R23/R24)；
- "source_file": "original" | "derived" —— 照片 RAW 等冲印过的素材：读的是上传组保留的原文件（original.name·与 JPEG 同目录），
  原文件读不到才退回读冲印出的 JPEG（没有 EXIF）。
v=2（接 ExifTool 读厂商私有块·字段只增）：
- "vendor": {"tool": "exiftool", "version": "13.25"} —— 厂商读取器真跑过才有（没装 exiftool 的机器没有这一项）；
- "engine": "render" —— 后半：本机 ffprobe 认不得、上传那一组判给渲染容器的素材（条目 engine=render·APV 等），识别改在
  渲染容器里跑 ffprobe（不在 → ok=False·error="no_engine"·照常退避重试）；
- detect 里可能出现 R2（私有块里的机型·camera 结论另带 make / model，并入时同步改 camera 块与 signature）、
  R7 / R8 / R9（Sony / Canon / Panasonic 私有块里的色彩设置）、R13（Nikon 读到机型但没有 N-Log 标记·仍待确认）、
  R15 / R17 / R18（Sony XML 采集帧率 vs 记录帧率）；全景原片 / 视频 RAW（partial）也会补机型。

成片组怎么用：别直接读 probe["detect"]——用 `resolve(probe, file_choice, preset_choice)`（或
media_library.effective_for）拿「人工选择 > 同机型记忆 > 自动识别」合并后的结果：color.family=hdr → 出 SDR 时色调映射；
log → 需要还原；speed.value=slowmo → 按 speed.to_fps conform（输入端 -r）·already/timelapse 不变速；lens.value≠1 → 横
向 ×lens 去挤压；video.rotation / display_* 判横竖；audio[].float → 先归一再转定点。

隐私：GPS 只存约 1km 粗化坐标（MEDIA_GPS_MODE=coarse 默认 / off 不存）；原始位置标签、逐帧轨迹一律不存；
人脸、画面内容、语音转写不在本期。
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import inspect
import io
import json
import math
import os
import re
import shutil
import statistics
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from pathlib import Path
from typing import Any

PROBE_VERSION = 2              # 1→2 接 ExifTool（后台把旧素材重新识别一遍）
SCHEMA = "lucia.probe/1"
TIMEOUT_S = float(os.getenv("MEDIA_PROBE_TIMEOUT_S", "20"))
PACKET_SAMPLE = 240           # 判可变帧率时读前多少个视频包的时间戳
HIGH_FPS = 90.0               # ≥ 这个帧率算高帧率（报告 R15 写 100·放宽到 90 以收 96/100/119.88）
_MAX_IMAGE_READ = 64 * 1024 * 1024
CONF_ORDER = {"low": 0, "medium": 1, "high": 2}

# ── 界面点选用的取值表（中文原文·英/马译文在前端词典）──────────────────────────
# 品牌 → 常见型号（只用于点选的建议列表；型号也可以手填·显示名不进任何判定）。出处：调研报告附录 P1a / P1b
BRANDS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("sony", "Sony", ("FX3", "FX30", "FX6", "BURANO", "A7S III", "A7 IV", "A7 V", "ZV-E1", "ZV-E10 II")),
    ("canon", "Canon", ("EOS R5 Mark II", "EOS R6 Mark II", "EOS R6 Mark III", "EOS C50", "EOS C70", "EOS C400")),
    ("nikon", "Nikon", ("Z8", "Z9", "Z6III", "ZR")),
    ("dji", "DJI", ("Mavic 4 Pro", "Air 3S", "Mini 5 Pro", "Osmo Pocket 3", "Osmo Pocket 4", "Osmo Action 5 Pro",
                    "Osmo Action 6", "Ronin 4D", "Inspire 3")),
    ("apple", "Apple", ("iPhone 16 Pro", "iPhone 17 Pro", "iPhone 18 Pro")),
    ("blackmagic", "Blackmagic", ("Pocket Cinema Camera 6K Pro", "Pocket Cinema Camera 6K G2", "Pocket Cinema Camera 4K",
                                  "PYXIS 6K", "PYXIS 12K", "URSA Cine 12K LF", "Blackmagic Camera App")),
    ("panasonic", "Panasonic", ()),
    ("fujifilm", "Fujifilm", ()),
    ("gopro", "GoPro", ()),
    ("insta360", "Insta360", ()),
    ("samsung", "Samsung", ("Galaxy S26 Ultra",)),
    ("xiaomi", "Xiaomi", ("17 Ultra",)),
    ("huawei", "HUAWEI", ("Pura 80 Ultra",)),
    ("oppo", "OPPO", ("Find X9 Ultra",)),
    ("vivo", "vivo", ("X300 Ultra",)),
    ("google", "Google", ()),
    ("zoom", "Zoom", ("F3",)),
    ("other", "其他", ()),
)
BRAND_LABEL: dict[str, str] = {k: lb for k, lb, _ in BRANDS}

# 色彩：键 → (显示名, 家族 sdr/hdr/log/unknown, 适用品牌（空=通用）, 能不能人工选)
COLOR_OPTS: dict[str, tuple[str, str, tuple[str, ...], bool]] = {
    "sdr": ("普通（SDR）", "sdr", (), True),
    "hlg": ("HLG", "hdr", (), True),
    "pq": ("PQ（HDR10）", "hdr", (), True),
    "dolby_vision": ("杜比视界", "hdr", ("apple",), True),
    "dolby_vision_hlg": ("杜比视界（兼容 HLG）", "hdr", (), False),
    "dolby_vision_pq": ("杜比视界（兼容 HDR10）", "hdr", (), False),
    "slog3_sgamut3cine": ("S-Log3 · S-Gamut3.Cine", "log", ("sony",), True),
    "slog3_sgamut3": ("S-Log3 · S-Gamut3", "log", ("sony",), True),
    "slog2": ("S-Log2", "log", ("sony",), True),
    "clog3": ("Canon Log 3", "log", ("canon",), True),
    "clog2": ("Canon Log 2", "log", ("canon",), True),
    "clog": ("Canon Log", "log", ("canon",), True),
    "nlog": ("N-Log", "log", ("nikon",), True),
    "vlog": ("V-Log", "log", ("panasonic",), True),
    "dlog": ("D-Log", "log", ("dji",), True),
    "dlog_m": ("D-Log M", "log", ("dji",), True),
    "apple_log": ("Apple Log", "log", ("apple",), True),
    "apple_log2": ("Apple Log 2", "log", ("apple",), True),
    "flog": ("F-Log", "log", ("fujifilm",), True),
    "flog2": ("F-Log2", "log", ("fujifilm",), True),
    "bmd_film": ("Blackmagic Film", "log", ("blackmagic",), True),
    "ilog": ("I-Log", "log", ("insta360",), True),
    "log_other": ("其他 Log", "log", (), True),
    "as_is": ("不确定（不调色）", "unknown", (), True),
    "unknown": ("色彩待确认", "unknown", (), False),   # 自动识别专用：看不出来（人选「不确定」用 as_is）
}
SPEED_OPTS: dict[str, str] = {
    "normal": "正常速度",
    "slowmo": "慢放（按成片帧率放慢）",
    "already": "机内已变速（不再变速）",
    "timelapse": "延时摄影（不变速）",
}
LENS_OPTS: tuple[float, ...] = (1.0, 1.33, 1.5, 1.6, 1.8, 2.0)
AXES: tuple[str, ...] = ("camera", "color", "speed", "lens")

# 规则号 → 依据说明（界面「依据」一栏·证据原文跟在后面）
RULES: dict[str, str] = {
    "R1": "文件里的机型字段",
    "R1b": "机型私有数据轨 / 文件品牌标识",
    "R1c": "文件名规律（只作参考）",
    "R2": "相机私有数据里的机型",
    "R3": "显示旋转与画面宽高",
    "R4": "色彩传递特性为 HLG",
    "R5": "色彩传递特性为 PQ",
    "R6": "杜比视界配置记录",
    "R7": "Sony 相机私有数据里的伽马曲线设置",
    "R8": "Canon 相机私有数据里的 Canon Log 设置",
    "R9": "Panasonic 相机私有数据里的照片风格（V-Log 等）",
    "R12": "苹果机型 + BT.2020 原色 + 非 HLG/PQ，疑似 Apple Log",
    "R13": "Nikon 机型，文件里没有可靠的 N-Log 标记",
    "R14": "画面整体灰平，疑似 Log",
    "R15": "高帧率素材，默认按慢放处理",
    "R16": "苹果「按全帧率播放」标记",
    "R17": "采集帧率高于播放帧率，机内已变成慢动作",
    "R18": "采集帧率低于播放帧率，是延时摄影",
    "R19": "像素宽高比（SAR）不是 1:1",
    "R21": "专业机型 4:3 / 开闸画幅，可能是变形镜头",
    "R22": "全景投影元数据",
    "R25": "32bit 浮点录音",
    "R26": "时间码",
    "R23": "Insta360 / GoPro 全景原片，要先拼接",
    "R24": "DJI 全景原片（.OSV），要先拼接",
    "R27": "照片 RAW 文件",
    "R28": "视频 RAW 文件",
    "L1": "10bit 及以上素材，标准色彩字段不是 HLG/PQ；厂商 Log 标识在私有元数据里读不到",
    "L2": "专业机型素材，标准色彩字段看不出是不是 Log",
    "S1": "标准色彩字段为 Rec.709",
    "S2": "没有色彩标记，按普通素材处理",
    "V1": "前若干帧时间间隔不均匀",
    "V2": "平均帧率与标称帧率不一致",
    "N1": "普通帧率，按正常速度",
    "K1": "SAR 为 1:1",
    "M1": "人工选择",
    "M2": "按同机型同设置的上次选择",
}
# 需要厂商私有块读取器才能识别的项（有 ExifTool：Sony / Canon / Panasonic 的 Log 与 Sony S&Q 能读·DJI / Nikon / Apple
# 的 Log 与镜头名仍读不到）——界面照实说
UNAVAILABLE: tuple[str, ...] = ("vendor_log", "sq_mode", "lens_name")

# 色彩可能是 Log 的专业机型（标准字段看不出来 → 让人确认一次，之后按同机型同设置记住）
_PRO_BRANDS = frozenset({"sony", "canon", "nikon", "panasonic", "fujifilm", "dji", "blackmagic", "red", "arri",
                         "zcam", "insta360", "gopro"})
_BRAND_MAP: tuple[tuple[str, str], ...] = (
    ("sony", "sony"), ("canon", "canon"), ("nikon", "nikon"), ("dji", "dji"), ("apple", "apple"),
    ("gopro", "gopro"), ("insta360", "insta360"), ("arashi vision", "insta360"), ("panasonic", "panasonic"),
    ("lumix", "panasonic"), ("fujifilm", "fujifilm"), ("fuji", "fujifilm"), ("samsung", "samsung"),
    ("xiaomi", "xiaomi"), ("redmi", "xiaomi"), ("huawei", "huawei"), ("honor", "honor"), ("oneplus", "oneplus"),
    ("oppo", "oppo"), ("vivo", "vivo"), ("google", "google"), ("blackmagic", "blackmagic"), ("arri", "arri"),
    ("red digital", "red"), ("z cam", "zcam"), ("zcam", "zcam"), ("zoom", "zoom"), ("leica", "leica"),
    ("ricoh", "ricoh"), ("olympus", "om"), ("om digital", "om"), ("kandao", "kandao"),
)
_EXTRA_BRAND_LABEL = {"honor": "HONOR", "oneplus": "OnePlus", "red": "RED", "arri": "ARRI", "zcam": "Z CAM",
                      "leica": "Leica", "ricoh": "RICOH", "om": "OM System", "kandao": "Kandao"}
# 机身代号 → 常用叫法（只做显示·不进任何判定）
_MODEL_ALIAS: dict[str, str] = {
    "ILME-FX3": "FX3", "ILME-FX3A": "FX3", "ILME-FX30": "FX30", "ILME-FX6V": "FX6", "ILME-FX6": "FX6",
    "ILME-FX2": "FX2", "ILCE-7SM3": "A7S III", "ILCE-7M4": "A7 IV", "ILCE-7M5": "A7 V", "ILCE-7RM5": "A7R V",
    "ILCE-1": "A1", "ILCE-1M2": "A1 II", "ILCE-9M3": "A9 III", "MPC-2610": "BURANO", "ZV-E10M2": "ZV-E10 II",
    "ZV-E1": "ZV-E1", "CANON EOS R5M2": "EOS R5 Mark II", "CANON EOS R6M2": "EOS R6 Mark II",
    "CANON EOS R6M3": "EOS R6 Mark III",
}
# 文件名规律（低置信·只在文件里没有任何机型字段时参考）
_NAME_HINTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"^C\d{4}\.(MP4|MXF)$", re.I), "sony"),
    (re.compile(r"^DJI_\d", re.I), "dji"),
    (re.compile(r"^G[HXL]\d{6}\.(MP4|LRV)$", re.I), "gopro"),
    (re.compile(r"^MVI_\d{4}\.", re.I), "canon"),
    (re.compile(r"^PXL_\d{8}", re.I), "google"),
    (re.compile(r"\.(insv|insp)$", re.I), "insta360"),
)
_CODEC_LABEL: dict[str, str] = {
    "h264": "H.264", "hevc": "H.265", "av1": "AV1", "vp9": "VP9", "vp8": "VP8", "prores": "ProRes",
    "dnxhd": "DNxHD/DNxHR", "mjpeg": "MJPEG", "cfhd": "CineForm", "mpeg2video": "MPEG-2", "mpeg4": "MPEG-4",
    "apv": "APV", "rawvideo": "未压缩", "vvc": "H.266", "dvvideo": "DV", "theora": "Theora",
    "aac": "AAC", "mp3": "MP3", "opus": "Opus", "vorbis": "Vorbis", "flac": "FLAC", "alac": "ALAC", "ac3": "AC-3",
    "eac3": "E-AC-3", "pcm_s16le": "PCM 16bit", "pcm_s24le": "PCM 24bit", "pcm_s32le": "PCM 32bit",
    "pcm_s16be": "PCM 16bit", "pcm_s24be": "PCM 24bit", "pcm_f32le": "PCM 32bit 浮点", "pcm_f32be": "PCM 32bit 浮点",
    "pcm_f64le": "PCM 64bit 浮点", "pcm_f64be": "PCM 64bit 浮点",
}
# 视频 RAW 的四字符码（ffprobe 认不出编码也会报 codec_tag_string）
_VIDEO_RAW_TAGS: dict[str, str] = {"aprn": "ProRes RAW", "aprh": "ProRes RAW HQ", "brxq": "Blackmagic RAW",
                                   "brst": "Blackmagic RAW", "brvn": "Blackmagic RAW", "brs2": "Blackmagic RAW",
                                   "brxp": "Blackmagic RAW"}
_PHOTO_RAW_EXTS = (".dng", ".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".srf", ".sr2", ".raf", ".rw2",
                   ".orf", ".pef", ".srw", ".x3f", ".3fr", ".iiq", ".erf", ".mrw", ".rwl", ".kdc", ".dcr", ".gpr")
_VIDEO_RAW_EXTS = {".crm": "Canon Cinema RAW Light", ".braw": "Blackmagic RAW", ".r3d": "RED R3D", ".nev": "Nikon N-RAW",
                   ".ari": "ARRIRAW"}
# 上传组（G1·content_upload）标「需要转码」时给的做法键 → 视频 RAW 的名字（R28）/ 全景原片（R23·R24）
_RAW_TKEYS: dict[str, str] = {"prores_raw": "Apple ProRes RAW", "braw": "Blackmagic RAW", "r3d": "RED R3D",
                              "nraw": "Nikon N-RAW", "crm": "Canon Cinema RAW Light", "arriraw": "ARRIRAW",
                              "cinemadng": "CinemaDNG", "mxf_codec": "MXF（X-OCN / ARRIRAW）"}
_PANO: dict[str, tuple[str, str]] = {".insv": ("R23", "Insta360"), ".osv": ("R24", "DJI Osmo 360"),
                                     ".360": ("R23", "GoPro 360"), "insv": ("R23", "Insta360"),
                                     "osv": ("R24", "DJI Osmo 360"), "gopro360": ("R23", "GoPro 360")}
# 只有这家相机出这种格式（低置信·R1c）：文件里读不出机型字段时按格式推品牌
_FMT_BRAND: dict[str, str] = {"braw": "blackmagic", "r3d": "red", "nev": "nikon", "nraw": "nikon", "crm": "canon",
                              "ari": "arri", "arriraw": "arri", "insv": "insta360", "osv": "dji", "360": "gopro",
                              "gopro360": "gopro"}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# ── 小工具 ──────────────────────────────────────────────────────────────
def _int(v: Any) -> int | None:
    try:
        x = int(float(str(v)))
    except (TypeError, ValueError):
        return None
    return x


def _float(v: Any) -> float | None:
    try:
        x = float(str(v))
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _clean(v: Any, n: int = 80) -> str:
    s = re.sub(r"[\x00-\x1f\x7f]", "", str(v or "")).strip()
    return s[:n]


def rational(s: Any) -> dict[str, Any] | None:
    """"30000/1001" → {num, den, value, label}；0/0、负数、离谱值 → None。"""
    txt = str(s or "").strip()
    m = re.match(r"^(\d+)(?:[/:](\d+))?$", txt)
    if not m:
        f = _float(txt)
        if f is None or f <= 0:
            return None
        fr = Fraction(f).limit_denominator(1001)
        num, den = fr.numerator, fr.denominator
    else:
        num, den = int(m.group(1)), int(m.group(2) or 1)
    if num <= 0 or den <= 0:
        return None
    val = num / den
    if not 0.01 <= val <= 10000:
        return None
    return {"num": num, "den": den, "value": round(val, 4), "label": fps_label(val, den)}


def fps_label(val: float, den: int = 1) -> str:
    if den == 1001 or abs(val - round(val)) > 0.001:
        return f"{val:.3f}".rstrip("0").rstrip(".")
    return str(int(round(val)))


def res_label(w: int | None, h: int | None) -> str:
    """显示宽高 → 「4K / 1080p …」（只做显示）。"""
    if not w or not h:
        return ""
    long_, short = max(w, h), min(w, h)
    for lim, lb in ((7600, "8K"), (6000, "6K"), (5000, "5K"), (3800, "4K"), (2600, "2.7K")):
        if long_ >= lim:
            return lb
    if short >= 1000 or long_ >= 1900:
        return "1080p"
    if short >= 700 or long_ >= 1260:
        return "720p"
    return f"{short}p"


def _det(value: Any, conf: str, rule: str, evidence: str = "", **extra: Any) -> dict[str, Any]:
    return {"value": value, "conf": conf, "rule": rule, "evidence": _clean(evidence, 160), **extra}


# ── 机型 ────────────────────────────────────────────────────────────────
def brand_of(make: str) -> str:
    m = (make or "").strip().lower()
    if not m:
        return ""
    if m == "red":
        return "red"
    for needle, key in _BRAND_MAP:
        if needle in m:
            return key
    return "other"


def brand_label(brand: str, make: str = "") -> str:
    if brand in BRAND_LABEL and brand != "other":
        return BRAND_LABEL[brand]
    if brand in _EXTRA_BRAND_LABEL:
        return _EXTRA_BRAND_LABEL[brand]
    return _clean(make, 40)


def model_label(model: str, make: str = "") -> str:
    """机身代号 → 常用叫法；去掉型号里重复的品牌前缀（「Canon EOS R5」→「EOS R5」·「NIKON Z 8」→「Z 8」）。"""
    m = _clean(model, 60)
    if not m:
        return ""
    alias = _MODEL_ALIAS.get(m.upper())
    if alias:
        return alias
    for w in {_clean(make, 40).split(" ")[0], "NIKON", "Canon", "SONY", "Apple", "DJI"}:
        if w and m.lower().startswith(w.lower() + " "):
            return m[len(w) + 1:].strip()
    return m


def camera_block(make: str, model: str, software: str = "", lens: str = "") -> dict[str, Any]:
    b = brand_of(make)
    return {"make": _clean(make, 60), "model": _clean(model, 60), "software": _clean(software, 60),
            "lens": _clean(lens, 80), "brand": b, "brand_label": brand_label(b, make) if b else "",
            "model_label": model_label(model, make)}


# ── 时间与地点 ──────────────────────────────────────────────────────────
def _sane(dt: datetime) -> bool:
    now = datetime.now(UTC)
    d = dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    return datetime(1995, 1, 1, tzinfo=UTC) <= d <= now + timedelta(days=1)


def parse_when(s: str, source: str) -> dict[str, Any] | None:
    """拍摄时间：带时区偏移的 = 当地时间（日期按当地）；只有 UTC 的 = 按本机时区换算日期。离谱值（1904/1970 等相机没设时钟）丢弃。"""
    txt = str(s or "").strip()
    if not txt:
        return None
    t = re.sub(r"^(\d{4}):(\d{2}):(\d{2})", r"\1-\2-\3", txt)             # EXIF 2026:10:01 16:30:00
    t = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", t.replace(" ", "T", 1))   # +0800 → +08:00
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(t)
    except ValueError:
        return None
    if not _sane(dt):
        return None
    if dt.tzinfo is None:
        return {"at": dt.isoformat(timespec="seconds"), "date": dt.date().isoformat(), "tz": "local",
                "source": source}
    if dt.utcoffset() == timedelta(0) and ("Z" in txt or txt.endswith("+00:00") or "creation_time" in source):
        loc = dt.astimezone()
        return {"at": dt.isoformat(timespec="seconds"), "date": loc.date().isoformat(), "tz": "utc", "source": source}
    return {"at": dt.isoformat(timespec="seconds"), "date": dt.date().isoformat(), "tz": "local", "source": source}


def gps_mode() -> str:
    """MEDIA_GPS_MODE：coarse（默认·约 1km 粗化）/ off（不存地点）。精确坐标本期不提供（个保法行踪轨迹·待 /法务定）。"""
    v = (os.getenv("MEDIA_GPS_MODE") or "coarse").strip().lower()
    return "off" if v in ("off", "0", "none", "false") else "coarse"


def coarse_gps(lat: float | None, lon: float | None, source: str) -> dict[str, Any] | None:
    """经纬度 → 粗化到 0.01°（纬向约 1.1km）。超范围 / (0,0) / 关掉 → None。原始坐标不返回、不落库。"""
    if gps_mode() == "off" or lat is None or lon is None:
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (abs(lat) < 1e-6 and abs(lon) < 1e-6):
        return None
    return {"lat": round(lat, 2), "lon": round(lon, 2), "precision_km": 1.1, "source": source}


def _iso_part(sign: str, digits: str, deg_len: int) -> float | None:
    ip, _, fp = digits.partition(".")
    frac = float("0." + fp) if fp else 0.0
    try:
        if len(ip) <= deg_len:
            v = int(ip) + frac
        elif len(ip) == deg_len + 2:
            v = int(ip[:deg_len]) + (int(ip[deg_len:]) + frac) / 60
        elif len(ip) == deg_len + 4:
            v = int(ip[:deg_len]) + int(ip[deg_len:deg_len + 2]) / 60 + (int(ip[deg_len + 2:]) + frac) / 3600
        else:
            return None
    except ValueError:
        return None
    return -v if sign == "-" else v


def parse_iso6709(s: str) -> tuple[float, float] | None:
    """「+31.2304+121.4737+005.000/」（十进制度·也认 DDMM / DDMMSS 写法）→ (lat, lon)。"""
    m = re.match(r"^\s*([+-])(\d+(?:\.\d+)?)([+-])(\d+(?:\.\d+)?)", str(s or ""))
    if not m:
        return None
    lat = _iso_part(m.group(1), m.group(2), 2)
    lon = _iso_part(m.group(3), m.group(4), 3)
    if lat is None or lon is None:
        return None
    return lat, lon


# ── 像素格式 → 位深 / 色度 ──────────────────────────────────────────────
_CHROMA = {"420": "4:2:0", "422": "4:2:2", "444": "4:4:4", "440": "4:4:0", "411": "4:1:1", "410": "4:1:0"}


def pix_info(pix: str, bits_raw: Any = None, profile: str = "") -> tuple[int | None, str | None]:
    p = (pix or "").lower()
    depth: int | None = None
    chroma: str | None = None
    m = re.match(r"^yuva?j?(420|422|444|440|411|410)p(\d+)?(le|be)?$", p)
    if m:
        depth, chroma = int(m.group(2) or 8), _CHROMA[m.group(1)]
    elif re.match(r"^nv(12|21)$", p):
        depth, chroma = 8, "4:2:0"
    elif p == "nv16":
        depth, chroma = 8, "4:2:2"
    elif re.match(r"^nv(24|42)$", p):
        depth, chroma = 8, "4:4:4"
    elif (mm := re.match(r"^p(0|2|4)(1[026])(le|be)?$", p)):
        depth, chroma = int(mm.group(2)), {"0": "4:2:0", "2": "4:2:2", "4": "4:4:4"}[mm.group(1)]
    elif (mm := re.match(r"^[yv]21(0|2|6)", p)):
        depth, chroma = {"0": 10, "2": 12, "6": 16}[mm.group(1)], "4:2:2"
    elif (mm := re.match(r"^gbra?p(\d+)?", p)):
        depth, chroma = int(mm.group(1) or 8), "RGB"
    elif p in ("rgb24", "bgr24", "rgba", "bgra", "argb", "abgr", "rgb0", "bgr0", "0rgb", "0bgr"):
        depth, chroma = 8, "RGB"
    elif re.match(r"^(rgb|bgr)a?(48|64)", p):
        depth, chroma = 16, "RGB"
    elif (mm := re.match(r"^gray(\d+)?", p)):
        depth, chroma = int(mm.group(1) or 8), "单色"
    elif p.startswith("bayer_"):
        depth, chroma = (16 if "16" in p else 8), "Bayer"
    if depth is None:
        depth = _int(bits_raw)
        if depth is None and profile:
            mp = re.search(r"\b(10|12|16)\b", profile)
            depth = int(mp.group(1)) if mp else None
    return depth, chroma


# ── 容器 ────────────────────────────────────────────────────────────────
def container_label(fmt: str, brand: str) -> str:
    f, b = (fmt or "").lower(), (brand or "").strip()
    if "mov" in f or "mp4" in f:
        if b == "qt":
            return "MOV"
        if b.upper() == "XAVC":
            return "MP4 (XAVC)"
        if b.upper() == "CAEP":
            return "MP4 (Canon)"
        if b.lower().startswith("crx"):
            return "CR3 / CRM"
        return "MP4"
    for needle, lb in (("matroska", "MKV / WebM"), ("mxf", "MXF"), ("mpegts", "MPEG-TS"), ("avi", "AVI"),
                       ("wav", "WAV"), ("w64", "W64"), ("aiff", "AIFF"), ("mp3", "MP3"), ("flac", "FLAC"),
                       ("ogg", "Ogg"), ("aac", "AAC")):
        if needle in f:
            return lb
    return f.split(",")[0].upper() if f else ""


# ── 厂商私有块读取器（接了 ExifTool·见 media_exiftool）──────────────────────────
# 读取器签名：fn(path: Path, probe: dict) -> dict | None（也可以是 async def）——返回要并入 probe["detect"] 的轴（如
# {"color": _det("slog3_sgamut3cine", "high", "R7", "XML CaptureGammaEquation=…")}）。返回 None = 没读到。
# 并入规则（_merge_vendor）：读取器结论只在其置信度高于现有结论时替换（不会把高置信的标准字段结论改低）；
# 唯一例外是「都是待确认、同样低置信」时换成读取器给的依据（R13：结论不变、只说清楚为什么还要确认）。
# camera 结论带 make / model 时同步改 camera 块（并重算 signature·「同机型」按真实型号认）。
VendorReader = Callable[[Path, dict[str, Any]], Any]
_VENDOR_READERS: list[VendorReader] = []
_VENDOR_AXES = frozenset({"camera", "color", "speed", "lens", "timecode", "spherical"})
_DEFAULT_READERS = {"done": False}


def register_vendor_reader(fn: VendorReader) -> None:
    """登记一个厂商私有块读取器（独立进程调用 ExifTool / telemetry-parser 的封装由引入方实现）。"""
    if fn not in _VENDOR_READERS:
        _VENDOR_READERS.append(fn)


def _ensure_default_readers() -> None:
    """第一次真识别文件时登记内置读取器（ExifTool）。懒登记 = 不在 import 时互相引用，只测纯函数的用例也不受影响。"""
    if _DEFAULT_READERS["done"]:
        return
    _DEFAULT_READERS["done"] = True
    try:
        from poc_pharma.shared import media_exiftool
    except Exception:  # noqa: BLE001 读取器模块坏了 = 只用 ffprobe（绝不拖垮识别）
        return
    register_vendor_reader(media_exiftool.read)


def _merge_vendor(probe: dict[str, Any], extra: Any) -> bool:
    """并入一个读取器的结论；返回机型有没有变（变了要重算 signature）。"""
    if not isinstance(extra, dict):
        return False
    cam_changed = False
    for axis, det in extra.items():
        if not isinstance(det, dict) or axis not in _VENDOR_AXES:
            continue
        cur = probe["detect"].get(axis) or {}
        new_c, cur_c = CONF_ORDER.get(str(det.get("conf")), -1), CONF_ORDER.get(str(cur.get("conf")), -1)
        refine = new_c == cur_c and det.get("value") == "unknown" and cur.get("value") == "unknown"
        if not (new_c > cur_c or refine):
            continue
        probe["detect"][axis] = det
        if axis == "camera" and (det.get("make") or det.get("model")):
            old = probe.get("camera") or {}
            probe["camera"] = camera_block(str(det.get("make") or ""), str(det.get("model") or ""),
                                           str(old.get("software") or ""), str(old.get("lens") or ""))
            cam_changed = True
    return cam_changed


def _vendor_done(probe: dict[str, Any], cam_changed: bool) -> None:
    probe["needs_confirm"] = _needs_confirm(probe)
    if cam_changed and probe.get("ok"):
        _sign(probe)


def _apply_vendor(path: Path, probe: dict[str, Any]) -> None:
    """同步读取器（async 的跳过·识别循环走 _apply_vendor_async）。"""
    changed = False
    for fn in list(_VENDOR_READERS):
        if inspect.iscoroutinefunction(fn):
            continue
        try:
            changed = _merge_vendor(probe, fn(path, probe)) or changed
        except Exception:  # noqa: BLE001 读取器出错 = 当它没读到（绝不拖垮识别）
            continue
    _vendor_done(probe, changed)


async def _apply_vendor_async(path: Path, probe: dict[str, Any]) -> None:
    """识别循环用：同步 / 异步读取器都跑（ExifTool 是异步子进程·不卡事件循环）。"""
    _ensure_default_readers()
    changed = False
    for fn in list(_VENDOR_READERS):
        try:
            res = fn(path, probe)
            if inspect.isawaitable(res):
                res = await res
            changed = _merge_vendor(probe, res) or changed
        except Exception:  # noqa: BLE001 读取器出错 / 超时 = 当它没读到（绝不拖垮识别）
            continue
    _vendor_done(probe, changed)


# ── 分析 ffprobe 结果（纯函数·可直接喂 JSON 测）────────────────────────────
def _tags(d: dict[str, Any] | None) -> dict[str, str]:
    t = (d or {}).get("tags") or {}
    return {str(k): str(v) for k, v in t.items()} if isinstance(t, dict) else {}


def _side(stream: dict[str, Any], kind: str) -> dict[str, Any] | None:
    for sd in stream.get("side_data_list") or []:
        if isinstance(sd, dict) and str(sd.get("side_data_type") or "").lower().startswith(kind.lower()):
            return sd
    return None


def _camera_from(fmt_tags: dict[str, str], streams: list[dict[str, Any]], label: str,
                 brand_major: str, fmts: tuple[str, ...] = ()) -> tuple[dict[str, Any], dict[str, Any]]:
    """R1 标准字段 → R1b 私有轨/文件品牌 → R1c 文件名。返回 (camera 块, detect.camera)。"""
    low = {k.lower(): v for k, v in fmt_tags.items()}
    pairs = (("com.apple.quicktime.make", "com.apple.quicktime.model", "com.apple.quicktime.software"),
             ("com.android.manufacturer", "com.android.model", "com.android.version"),
             ("make", "model", "software"))
    for mk, md, sw in pairs:
        make, model = low.get(mk, ""), low.get(md, "")
        if make or model:
            cam = camera_block(make, model, low.get(sw, "") or low.get("com.apple.quicktime.software", ""),
                               low.get("com.apple.quicktime.camera.lens_model", ""))
            if not cam["brand"] and model:
                cam["brand"], cam["brand_label"] = "other", ""
            return cam, _det(cam["brand"] or "other", "high", "R1", f"{mk}={make} {md}={model}".strip())
    orig = low.get("encoded_by") or low.get("originator") or ""
    if orig:   # 录音机 WAV 的 bext 发起方（如「ZOOM F3」）
        b = brand_of(orig)
        if b and b != "other":
            parts = orig.split(None, 1)
            cam = camera_block(parts[0], parts[1] if len(parts) > 1 else "")
            return cam, _det(b, "medium", "R1", f"bext originator={orig}")
    tags = {str(s.get("codec_tag_string") or "").lower() for s in streams}
    handlers = " ".join(_tags(s).get("handler_name", "") for s in streams).lower()
    hint = ""
    if "rtmd" in tags:
        hint = "sony"
    elif "gpmd" in tags or "gopro" in handlers:
        hint = "gopro"
    elif "djmd" in tags or "dji" in handlers:
        hint = "dji"
    elif brand_major.upper() == "XAVC":
        hint = "sony"
    elif brand_major.upper() == "CAEP":
        hint = "canon"
    if hint:
        cam = camera_block(BRAND_LABEL.get(hint, hint), "")
        return cam, _det(hint, "medium", "R1b", f"tracks={','.join(sorted(t for t in tags if t))} brand={brand_major}")
    return name_hint(label, fmts)


def name_hint(label: str, fmts: tuple[str, ...] = ()) -> tuple[dict[str, Any], dict[str, Any]]:
    """R1c（低置信）：文件名规律，再看格式（BRAW / R3D / N-RAW / CRM / 全景原片只有那一家出）。认不出 → 空机型。"""
    name = Path(label or "").name
    for rx, b in _NAME_HINTS:
        if rx.search(name):
            return camera_block(BRAND_LABEL.get(b, b), ""), _det(b, "low", "R1c", f"name={name[:40]}")
    for f in (Path(name).suffix.lower().lstrip("."), *fmts):
        b = _FMT_BRAND.get(str(f or "").lower(), "")
        if b:
            return camera_block(BRAND_LABEL.get(b, _EXTRA_BRAND_LABEL.get(b, b)), ""), _det(b, "low", "R1c", f"fmt={f}")
    return camera_block("", ""), _det("", "low", "R1", "没有机型字段")


def _fps_pair(st: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    return rational(st.get("r_frame_rate")), rational(st.get("avg_frame_rate"))


def _vfr(r: dict[str, Any] | None, avg: dict[str, Any] | None,
         pts: list[float] | None) -> tuple[bool, dict[str, Any] | None]:
    if pts:
        ts = sorted(set(pts))[:-8] if len(set(pts)) > 40 else sorted(set(pts))
        deltas = [b - a for a, b in zip(ts, ts[1:], strict=False) if b > a]
        if len(deltas) >= 20:
            med = statistics.median(deltas)
            odd = [d for d in deltas if abs(d - med) > 0.25 * med]
            if med > 0 and len(odd) / len(deltas) > 0.05:
                return True, _det(True, "high", "V1", f"{len(odd)}/{len(deltas)} 个间隔偏离中位数")
            if med > 0:
                return False, _det(False, "high", "V1", f"{len(deltas)} 个间隔均匀")
    if r and avg and abs(r["value"] - avg["value"]) / r["value"] > 0.02:
        return True, _det(True, "medium", "V2", f"r_frame_rate={r['num']}/{r['den']} avg={avg['num']}/{avg['den']}")
    return False, None


def _conform_target(fps: dict[str, Any]) -> dict[str, Any]:
    """高帧率 → 按哪个成片帧率 conform（整数倍优先·NTSC 素材配 NTSC 帧率）。"""
    v = float(fps["value"])
    ntsc = fps["den"] == 1001
    for base in (30, 25, 24):
        k = round(v / base)
        if k >= 1 and (abs(v / base - k) < 0.02 or (ntsc and abs(v * 1.001 / base - k) < 0.02)):
            num, den = (base * 1000, 1001) if ntsc else (base, 1)
            to = num / den
            return {"to_fps": f"{num}/{den}", "factor": round(v / to, 3)}
    return {"to_fps": "30/1", "factor": round(v / 30, 3)}


def analyze(ff: dict[str, Any], *, pts: list[float] | None = None, label: str = "", size: int | None = None,
            head: bytes = b"", ext_fmt: str = "", transcode: str = "") -> dict[str, Any]:
    """ffprobe JSON（-show_format -show_streams）→ probe（不含 at/tool·由 probe_path 补）。纯函数。"""
    fmt = ff.get("format") or {}
    streams = [s for s in ff.get("streams") or [] if isinstance(s, dict)]
    ftags = _tags(fmt)
    brand_major = str(ftags.get("major_brand") or "").strip()
    vids = [s for s in streams if s.get("codec_type") == "video"
            and not int((s.get("disposition") or {}).get("attached_pic") or 0)]
    auds = [s for s in streams if s.get("codec_type") == "audio"]
    datas = [s for s in streams if s.get("codec_type") in ("data", "subtitle", "attachment")]
    dur = _float(fmt.get("duration"))
    out: dict[str, Any] = {
        "v": PROBE_VERSION, "ok": True, "error": "",
        "kind": "video" if vids else "audio" if auds else "unknown",
        "container": {"format": _clean(fmt.get("format_name"), 60),
                      "label": container_label(str(fmt.get("format_name") or ""), brand_major),
                      "brand": _clean(brand_major, 8), "duration": round(dur, 3) if dur else None,
                      "bit_rate": _int(fmt.get("bit_rate")), "size": size if size is not None else _int(fmt.get("size"))},
        "video": None, "audio": [], "photo": None, "place": None, "shot": None,
        "data_tracks": sorted({_clean(s.get("codec_tag_string"), 8) for s in datas
                               if _clean(s.get("codec_tag_string"), 8) and s.get("codec_tag_string") != "[0][0][0][0]"}),
        "detect": {}, "unavailable": list(UNAVAILABLE),
    }
    det: dict[str, Any] = out["detect"]
    cam, cam_det = _camera_from(ftags, streams, label, brand_major, (ext_fmt, transcode))
    out["camera"] = cam
    det["camera"] = cam_det
    # 拍摄时间
    low = {k.lower(): v for k, v in ftags.items()}
    for key in ("com.apple.quicktime.creationdate", "creation_time", "date"):
        if low.get(key):
            sh = parse_when(low[key], key)
            if sh:
                out["shot"] = sh
                break
    if out["shot"] is None and low.get("origination_date"):   # BWF bext
        out["shot"] = parse_when(f"{low['origination_date']}T{low.get('origination_time', '00:00:00')}", "bext")
    # 地点（只存粗化）
    for key in ("com.apple.quicktime.location.iso6709", "location", "location-eng", "com.android.location"):
        if low.get(key):
            ll = parse_iso6709(low[key])
            if ll:
                out["place"] = coarse_gps(ll[0], ll[1], "ISO6709")
                break
    # 音轨
    for a in auds:
        codec = str(a.get("codec_name") or "")
        is_float = codec.startswith(("pcm_f32", "pcm_f64"))
        out["audio"].append({
            "codec": _clean(codec, 24), "codec_label": _CODEC_LABEL.get(codec, codec.upper()[:24]),
            "sample_rate": _int(a.get("sample_rate")), "channels": _int(a.get("channels")),
            "layout": _clean(a.get("channel_layout"), 24), "float": is_float,
            "bit_depth": (64 if "64" in codec else 32) if is_float else (_int(a.get("bits_per_raw_sample"))
                                                                         or _int(a.get("bits_per_sample")) or None),
            "bit_rate": _int(a.get("bit_rate"))})
    if out["audio"]:
        fl = [x for x in out["audio"] if x["float"]]
        det["audio_float"] = _det(bool(fl), "high", "R25", f"codec={fl[0]['codec']}" if fl else
                                  f"codec={out['audio'][0]['codec']}")
    # 时间码（R26）：视频流 / tmcd 轨 / 全局 / WAV bext time_reference
    tc, tc_src = "", ""
    for s in vids + datas:
        if _tags(s).get("timecode"):
            tc, tc_src = _tags(s)["timecode"], "tmcd" if s.get("codec_tag_string") == "tmcd" else "stream"
            break
    if not tc and ftags.get("timecode"):
        tc, tc_src = ftags["timecode"], "container"
    if not tc and low.get("time_reference") and out["audio"]:
        sr = out["audio"][0].get("sample_rate") or 0
        tr = _int(low["time_reference"])
        if sr and tr is not None and tr >= 0:
            sec = tr / sr
            h, rem = divmod(sec, 3600)
            m_, s_ = divmod(rem, 60)
            tc, tc_src = f"{int(h) % 24:02d}:{int(m_):02d}:{s_:06.3f}", "bext"
    if tc:
        det["timecode"] = _det(_clean(tc, 20), "high", "R26", f"{tc_src}={tc}", source=tc_src)
    # 视频 RAW（R28）
    ext = Path(label or "").suffix.lower()
    vraw = ""
    for s in vids:
        tag = str(s.get("codec_tag_string") or "").lower()
        if tag in _VIDEO_RAW_TAGS:
            vraw = _VIDEO_RAW_TAGS[tag]
    if not vraw and ext in _VIDEO_RAW_EXTS:
        vraw = _VIDEO_RAW_EXTS[ext]
    if not vraw and head[4:8] in (b"RED1", b"RED2"):
        vraw = "RED R3D"
    if not vraw and f".{ext_fmt}".lower() in _VIDEO_RAW_EXTS:
        vraw = _VIDEO_RAW_EXTS[f".{ext_fmt}".lower()]
    if not vraw and transcode in _RAW_TKEYS:       # 上传组按文件头/解码器实测判过「视频 RAW 要转码」
        vraw = _RAW_TKEYS[transcode]
    if out["kind"] in ("video", "unknown"):
        det["raw"] = _det("video_raw" if vraw else "none", "high" if vraw else "medium", "R28",
                          vraw or "编码不是视频 RAW")
    pano = _PANO.get(ext) or _PANO.get(f".{ext_fmt}".lower()) or _PANO.get(transcode)
    if not vids:
        out["needs_confirm"] = _needs_confirm(out)
        _sign(out)
        return out
    v = vids[0]
    codec = str(v.get("codec_name") or "")
    profile = _clean(v.get("profile"), 40)
    depth, chroma = pix_info(str(v.get("pix_fmt") or ""), v.get("bits_per_raw_sample"), profile)
    w, h = _int(v.get("width")) or 0, _int(v.get("height")) or 0
    sar = str(v.get("sample_aspect_ratio") or "1:1")
    sar_r = rational(sar.replace(":", "/")) if sar not in ("0:1", "N/A", "") else None
    sar_v = float(sar_r["num"]) / float(sar_r["den"]) if sar_r else 1.0
    dm = _side(v, "Display Matrix")
    rot = _int((dm or {}).get("rotation"))
    if rot is None:
        rot = -(_int(_tags(v).get("rotate")) or 0)   # 老写法 rotate 标签是顺时针度数（显示矩阵是逆时针）
    rot = int(round(rot / 90.0)) * 90 % 360           # 0 / 90 / 180 / 270
    rot = rot - 360 if rot == 270 else rot            # → 0 / 90 / 180 / -90（与 ffprobe 口径一致）
    dw = int(round(w * sar_v)) if sar_v > 0 else w
    dh = h
    if abs(rot) == 90:
        dw, dh = dh, dw
    r_fps, avg_fps = _fps_pair(v)
    vfr, vfr_det = _vfr(r_fps, avg_fps, pts)
    fps = (avg_fps or r_fps) if vfr else (r_fps or avg_fps)
    col = {"primaries": _clean(v.get("color_primaries"), 24), "transfer": _clean(v.get("color_transfer"), 24),
           "matrix": _clean(v.get("color_space"), 24), "range": _clean(v.get("color_range"), 8)}
    dovi = _side(v, "DOVI configuration")
    hdr_fmt = "sdr"
    if dovi:
        hdr_fmt = "dolby_vision"
    elif col["transfer"] == "arib-std-b67":
        hdr_fmt = "hlg"
    elif col["transfer"] == "smpte2084":
        hdr_fmt = "pq"
    sph = _side(v, "Spherical")
    st3 = _side(v, "Stereo 3D") or _side(v, "Stereo3D")
    vdur = _float(v.get("duration"))
    out["video"] = {
        "codec": _clean(codec, 24), "codec_label": (_CODEC_LABEL.get(codec, codec.upper()[:24])
                                                    + (f" {profile}" if codec in ("prores", "dnxhd") and profile else "")),
        "profile": profile, "codec_tag": _clean(v.get("codec_tag_string"), 8), "pix_fmt": _clean(v.get("pix_fmt"), 24),
        "bit_depth": depth, "chroma": chroma, "width": w, "height": h, "sar": sar if sar_r else "1:1",
        "dar": _clean(v.get("display_aspect_ratio"), 12) or None, "rotation": rot,
        "display_width": dw, "display_height": dh, "fps": fps, "r_fps": r_fps, "avg_fps": avg_fps, "vfr": vfr,
        "frames": _int(v.get("nb_frames")), "duration": round(vdur, 3) if vdur else None,
        "bit_rate": _int(v.get("bit_rate")), "field_order": _clean(v.get("field_order"), 12) or None,
        "color": col,
        "hdr": {"format": hdr_fmt, "dv_profile": _int((dovi or {}).get("dv_profile")),
                "dv_compat_id": _int((dovi or {}).get("dv_bl_signal_compatibility_id")),
                "mastering": bool(_side(v, "Mastering display")), "cll": bool(_side(v, "Content light"))},
        "timecode": _clean(tc, 20) or None,
        "spherical": ({"projection": _clean(sph.get("projection"), 24), "yaw": _float(sph.get("yaw")) or 0,
                       "pitch": _float(sph.get("pitch")) or 0, "roll": _float(sph.get("roll")) or 0} if sph else None),
        "stereo3d": _clean((st3 or {}).get("type"), 24) or None,
    }
    if vfr_det:
        det["vfr"] = vfr_det
    # 横竖（R3）
    if dw and dh:
        ori = "portrait" if dh > dw * 1.05 else "landscape" if dw > dh * 1.05 else "square"
        det["orientation"] = _det(ori, "high", "R3", f"{dw}x{dh} rotation={rot}")
    # 色彩（R4/R5/R6/R12/L1/L2/S1/S2）
    brand = cam["brand"]
    if dovi:
        cid = _int(dovi.get("dv_bl_signal_compatibility_id"))
        val = "dolby_vision_hlg" if cid == 4 else "dolby_vision_pq" if cid == 1 else "dolby_vision"
        det["color"] = _det(val, "high", "R6", f"dv_profile={dovi.get('dv_profile')} compat={cid}", family="hdr")
    elif hdr_fmt == "hlg":
        det["color"] = _det("hlg", "high", "R4", "color_transfer=arib-std-b67", family="hdr")
    elif hdr_fmt == "pq":
        det["color"] = _det("pq", "high", "R5", "color_transfer=smpte2084", family="hdr")
    elif brand == "apple" and col["primaries"] == "bt2020":
        det["color"] = _det("unknown", "low", "R12", f"primaries=bt2020 transfer={col['transfer'] or '未标'}",
                            family="unknown", suspect="apple_log")
    elif (depth or 8) >= 10:
        det["color"] = _det("unknown", "low", "L1", f"{depth}bit transfer={col['transfer'] or '未标'}",
                            family="unknown", suspect="log")
    elif brand in _PRO_BRANDS:
        det["color"] = _det("unknown", "low", "L2", f"{cam['brand_label']} transfer={col['transfer'] or '未标'}",
                            family="unknown", suspect="log")
    elif col["transfer"] in ("bt709", "smpte170m", "bt470bg", "iec61966-2-1"):
        det["color"] = _det("sdr", "medium", "S1", f"color_transfer={col['transfer']}", family="sdr")
    else:
        det["color"] = _det("sdr", "low", "S2", f"color_transfer={col['transfer'] or '未标'}", family="sdr")
    # 帧率意图（R15/R16/R17/R18）
    apple_intent = low.get("com.apple.quicktime.full-frame-rate-playback-intent")
    cap = _float(low.get("com.android.capture.fps"))
    if fps:
        fv = float(fps["value"])
        tgt = _conform_target(fps)
        if fv >= HIGH_FPS:
            if apple_intent == "1":
                det["speed"] = _det("normal", "high", "R16", "full-frame-rate-playback-intent=1")
            elif apple_intent == "0":
                det["speed"] = _det("slowmo", "high", "R15", "full-frame-rate-playback-intent=0", **tgt)
            elif cap and cap >= fv * 0.95:
                det["speed"] = _det("slowmo", "high", "R15", f"com.android.capture.fps={cap:g}", **tgt)
            else:
                det["speed"] = _det("slowmo", "medium", "R15", f"fps={fps['label']}", **tgt)
        elif cap and cap > fv * 1.05:
            det["speed"] = _det("already", "high", "R17", f"com.android.capture.fps={cap:g} > {fps['label']}")
        elif cap and cap < fv * 0.95:
            det["speed"] = _det("timelapse", "high", "R18", f"com.android.capture.fps={cap:g} < {fps['label']}")
        else:
            det["speed"] = _det("normal", "medium", "N1", f"fps={fps['label']}")
    # 变形（R19/R21）
    if abs(sar_v - 1.0) > 0.01:
        det["lens"] = _det(round(sar_v, 3), "high", "R19", f"SAR={sar}")
    elif brand in _PRO_BRANDS and w and h and w / h <= 1.55 and h >= 1080:
        det["lens"] = _det(1.0, "low", "R21", f"{w}x{h} SAR=1:1")
    else:
        det["lens"] = _det(1.0, "medium", "K1", f"SAR={sar}")
    # 全景（R22）·全景原片要先拼接（R23 Insta360/GoPro·R24 DJI）
    if pano:
        det["spherical"] = _det("unstitched", "high", pano[0], pano[1])
    elif sph:
        proj = str(sph.get("projection") or "").lower()
        det["spherical"] = _det("cubemap" if "cube" in proj else "equirect", "high", "R22", f"projection={proj}")
    else:
        det["spherical"] = _det("none", "medium", "R22", "没有全景投影元数据")
    out["needs_confirm"] = _needs_confirm(out)
    _sign(out)
    return out


def _needs_confirm(p: dict[str, Any]) -> list[str]:
    """哪些轴要让人点选：色彩看不出 / 高帧率不是高置信 / 可能是变形 / 专业素材认不出机型。照片、音频不问。"""
    if p.get("kind") != "video":
        return []
    det = p.get("detect") or {}
    out: list[str] = []
    v = p.get("video") or {}
    fps = (v.get("fps") or {}).get("value") or 0
    pro = (v.get("bit_depth") or 8) >= 10 or fps >= HIGH_FPS or str(v.get("sar") or "1:1") != "1:1"
    if not (p.get("camera") or {}).get("brand") and pro:
        out.append("camera")
    if (det.get("color") or {}).get("value") == "unknown":
        out.append("color")
    sp = det.get("speed") or {}
    if fps >= HIGH_FPS and sp.get("conf") != "high":
        out.append("speed")
    if (det.get("lens") or {}).get("conf") == "low":
        out.append("lens")
    return out


def signature_text(p: dict[str, Any]) -> str:
    v = p.get("video") or {}
    cam = p.get("camera") or {}
    fps = v.get("r_fps") or v.get("fps") or {}
    col = v.get("color") or {}
    parts = [str(p.get("kind") or ""), str(cam.get("brand") or "?"), str(cam.get("model") or "?").upper(),
             str(v.get("codec") or ""), str(v.get("profile") or ""), str(v.get("bit_depth") or ""),
             str(v.get("chroma") or ""), f"{v.get('width') or 0}x{v.get('height') or 0}",
             f"{fps.get('num') or 0}/{fps.get('den') or 1}", str(col.get("transfer") or ""),
             str(col.get("primaries") or ""), str(v.get("sar") or "1:1")]
    return "|".join(parts)


def _sign(p: dict[str, Any]) -> None:
    txt = signature_text(p)
    p["signature_text"] = txt
    p["signature"] = hashlib.sha1(txt.encode("utf-8"), usedforsecurity=False).hexdigest()[:16]


def settings_label(p: dict[str, Any]) -> str:
    """「Sony FX3 · H.265 10bit 4:2:2 · 3840×2160 · 119.88fps」——记忆项的说明（只做显示）。"""
    v = p.get("video") or {}
    cam = p.get("camera") or {}
    who = " ".join(x for x in (cam.get("brand_label"), cam.get("model_label") or cam.get("model")) if x) or "未识别机型"
    tech = " ".join(str(x) for x in (v.get("codec_label"), f"{v['bit_depth']}bit" if v.get("bit_depth") else "",
                                     v.get("chroma") or "") if x)
    parts = [who, tech, f"{v.get('width')}×{v.get('height')}" if v.get("width") else "",
             f"{(v.get('fps') or {}).get('label')}fps" if v.get("fps") else ""]
    return " · ".join(x for x in parts if x)


def apply_flat_hint(p: dict[str, Any], spread: float) -> None:
    """R14：缩略图亮度分布很窄（灰平）→ 原本只是「低/中置信普通」的改成「色彩待确认·疑似 Log」。高置信结论不动；
    相机私有数据里明写的色彩设置（R7 / R8 / R9·如 Panasonic Cinelike D 本来就偏灰）也不动。"""
    det = p.get("detect") or {}
    c = det.get("color") or {}
    if p.get("kind") != "video" or spread >= 0.45 or c.get("conf") == "high" or c.get("rule") in ("R7", "R8", "R9"):
        return
    if c.get("value") == "sdr":
        det["color"] = _det("unknown", "low", "R14", f"亮度分布宽度 {spread:.2f}", family="unknown", suspect="log")
    elif c.get("value") == "unknown":
        det["color"] = {**c, "evidence": _clean(f"{c.get('evidence', '')}；画面灰平 {spread:.2f}", 160)}
    p["needs_confirm"] = _needs_confirm(p)


# ── 照片 ────────────────────────────────────────────────────────────────
def _ratio(v: Any) -> float | None:
    try:
        if isinstance(v, tuple) and len(v) == 2:
            return float(v[0]) / float(v[1]) if float(v[1]) else None
        return float(v)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _gps_from_exif(g: Any) -> tuple[float, float] | None:
    try:
        lat_v, lon_v = g.get(2), g.get(4)
        if not lat_v or not lon_v:
            return None

        def _dms(x: Any) -> float:
            parts = [(_ratio(p) or 0.0) for p in x]
            while len(parts) < 3:
                parts.append(0.0)
            return parts[0] + parts[1] / 60 + parts[2] / 3600

        lat, lon = _dms(lat_v), _dms(lon_v)
        if str(g.get(1) or "N").upper().startswith("S"):
            lat = -lat
        if str(g.get(3) or "E").upper().startswith("W"):
            lon = -lon
        return lat, lon
    except Exception:  # noqa: BLE001 坏 GPS 块 = 当它没有
        return None


def _cr3_exif(raw: bytes) -> Any:
    """CR3（ISO BMFF）里 CMT1 盒 = IFD0（TIFF 头起），Pillow 的 Exif.load 能直接解。"""
    from PIL import Image
    i = raw.find(b"CMT1")
    if i < 4:
        return None
    n = int.from_bytes(raw[i - 4:i], "big")
    body = raw[i + 4:i - 4 + n]
    if body[:2] not in (b"II", b"MM"):
        return None
    ex = Image.Exif()
    ex.load(body)
    return ex


_RAW_HEAD_READ = 16 * 1024 * 1024


def _raw_header_exif(path: Path, size: int) -> Any:
    """Pillow 打不开的相机 RAW：只读文件开头一段找 EXIF（不读整个几十上百 MB 的文件）——
    TIFF 族（含 ORF「IIRO」/ RW2「IIU」这类改了魔数的·按原字节序换成标准 TIFF 头再解）、CR3 的 CMT1、
    RAF 头里指向的内嵌 JPEG、再不行在这一段里找内嵌预览 JPEG。都没有 → None。"""
    from PIL import Image, TiffImagePlugin

    from poc_pharma.shared import media_reader
    with path.open("rb") as fh:
        buf = fh.read(min(size, _RAW_HEAD_READ))
    cands: list[Any] = []
    if buf[:2] in (b"II", b"MM"):
        std = b"II*\x00" if buf[:2] == b"II" else b"MM\x00*"
        tiff = buf if buf[:4] in TiffImagePlugin.PREFIXES else std + buf[4:]
        with contextlib.suppress(Exception):
            ex = Image.Exif()
            ex.load(tiff)
            cands.append(ex)
    if buf[4:12] == b"ftypcrx ":
        with contextlib.suppress(Exception):
            cands.append(_cr3_exif(buf))
    if buf[:15] == b"FUJIFILMCCD-RAW" and len(buf) >= 92:
        off, ln = int.from_bytes(buf[84:88], "big"), int.from_bytes(buf[88:92], "big")
        if 0 < ln <= 32 * 1024 * 1024 and off + ln <= size:
            with contextlib.suppress(Exception), path.open("rb") as fh:
                fh.seek(off)
                cands.append(Image.open(io.BytesIO(fh.read(ln))).getexif())
    with contextlib.suppress(Exception):
        cands.append(media_reader._embedded_jpeg(buf).getexif())
    for ex in cands:
        if ex is not None and (ex.get(0x010F) or ex.get(0x0110)):
            return ex
    return None


def probe_image_sync(path: Path, label: str = "", fmt: str = "") -> dict[str, Any]:
    """照片 → probe（Pillow 只读头与 EXIF·不解码整图·RAW 读不开时只读文件开头找 EXIF / 内嵌预览图）。
    fmt=上传组存盘的扩展名（label 没扩展名时用它判是不是 RAW）。"""
    from PIL import Image

    from poc_pharma.shared import media_reader
    media_reader._register_heif()
    Image.MAX_IMAGE_PIXELS = int(os.getenv("IMAGE_MAX_PIXELS", "120000000"))
    ext = Path(label or "").suffix.lower()
    if fmt and ext not in _PHOTO_RAW_EXTS and f".{fmt}".lower() in _PHOTO_RAW_EXTS:
        ext = f".{fmt}".lower()
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            head = fh.read(32)
    except OSError:
        return failed("file_missing", "image")
    is_raw = ext in _PHOTO_RAW_EXTS or head[4:12] == b"ftypcrx " or head[:15] == b"FUJIFILMCCD-RAW"
    fmt, w, h, mode, frames = "", 0, 0, "", 1
    exif: Any = None
    try:
        with Image.open(path) as im:
            fmt, (w, h), mode = str(im.format or ""), im.size, str(im.mode or "")
            frames = int(getattr(im, "n_frames", 1) or 1)
            exif = im.getexif()
    except Exception:  # noqa: BLE001 Pillow 打不开：RAW 先只读开头一段找 EXIF，小文件再整份找内嵌预览图
        if not is_raw:
            return failed("unreadable", "image")
        fmt = "RAW"
        try:
            exif = _raw_header_exif(path, size)
        except Exception:  # noqa: BLE001
            exif = None
        if exif is None:
            if size > _MAX_IMAGE_READ:
                return failed("unreadable", "image")
            try:
                prev = media_reader._embedded_jpeg(path.read_bytes())
                exif, (w, h) = prev.getexif(), prev.size
            except Exception:  # noqa: BLE001
                return failed("unreadable", "image")

    def get(k: int) -> Any:
        return exif.get(k) if exif is not None else None

    try:
        exi = exif.get_ifd(0x8769) if exif is not None else {}
        gps = exif.get_ifd(0x8825) if exif is not None else {}
    except Exception:  # noqa: BLE001
        exi, gps = {}, {}
    orient = _int(get(274)) or 1
    dw, dh = (h, w) if orient in (5, 6, 7, 8) else (w, h)
    cam = camera_block(str(get(0x010F) or ""), str(get(0x0110) or ""), str(get(0x0131) or ""),
                       str(exi.get(0xA434) or ""))
    out: dict[str, Any] = {
        "v": PROBE_VERSION, "ok": True, "error": "", "kind": "image",
        "container": {"format": fmt.lower(), "label": "RAW" if is_raw else fmt, "brand": "", "duration": None,
                      "bit_rate": None, "size": size},
        "video": None, "audio": [], "data_tracks": [], "camera": cam, "shot": None, "place": None,
        "detect": {}, "unavailable": list(UNAVAILABLE),
    }
    exp = _ratio(exi.get(0x829A))
    out["photo"] = {
        "format": "RAW" if is_raw else fmt, "width": w, "height": h, "display_width": dw, "display_height": dh,
        "exposure": (f"1/{round(1 / exp)}" if exp and exp < 1 else f"{exp:g}") if exp else None,
        "f_number": round(_ratio(exi.get(0x829D)) or 0, 1) or None, "iso": _int(exi.get(0x8827)),
        "focal_mm": round(_ratio(exi.get(0x920A)) or 0, 1) or None, "focal_35mm": _int(exi.get(0xA405)),
        "lens": _clean(exi.get(0xA434), 80), "raw": is_raw, "animated": frames > 1, "orientation": orient,
        "bit_depth": 16 if mode.startswith("I;16") else 32 if mode in ("I", "F") else 8 if mode else None,
    }
    when = str(exi.get(0x9003) or get(0x0132) or "")
    off = str(exi.get(0x9011) or "")
    if when:
        out["shot"] = parse_when(when + (off if re.match(r"^[+-]\d{2}:\d{2}$", off) else ""), "EXIF")
    ll = _gps_from_exif(gps) if gps else None
    if ll:
        out["place"] = coarse_gps(ll[0], ll[1], "EXIF")
    det = out["detect"]
    if cam["brand"]:
        det["camera"] = _det(cam["brand"], "high", "R1", f"EXIF Make={cam['make']} Model={cam['model']}")
    else:
        det["camera"] = _det("", "low", "R1", "没有机型字段")
    if dw and dh:
        ori = "portrait" if dh > dw * 1.05 else "landscape" if dw > dh * 1.05 else "square"
        det["orientation"] = _det(ori, "high", "R3", f"{dw}x{dh} orientation={orient}")
    det["raw"] = _det("photo_raw" if is_raw else "none", "high" if is_raw else "medium", "R27",
                      ext or fmt or "")
    out["needs_confirm"] = []
    _sign(out)
    return out


def failed(error: str, kind: str = "unknown") -> dict[str, Any]:
    return {"v": PROBE_VERSION, "ok": False, "error": error, "kind": kind, "container": {}, "video": None,
            "audio": [], "data_tracks": [], "camera": camera_block("", ""), "shot": None, "place": None,
            "photo": None, "detect": {}, "needs_confirm": [], "signature": "", "signature_text": "",
            "unavailable": list(UNAVAILABLE)}


# ── 跑 ffprobe（不经 shell·只许读本地文件·超时杀进程·低优先级）──────────────────
def _nice() -> list[str]:
    n = (os.getenv("MEDIA_PROBE_NICE") or "10").strip()
    return ["nice", "-n", n] if n.isdigit() and int(n) > 0 and shutil.which("nice") else []


def ffprobe_cmd(path: Path) -> list[str]:
    return [*_nice(), "ffprobe", "-v", "error", "-hide_banner", "-protocol_whitelist", "file",
            "-show_format", "-show_streams", "-of", "json", f"file:{path}"]


def packets_cmd(path: Path) -> list[str]:
    return [*_nice(), "ffprobe", "-v", "error", "-protocol_whitelist", "file", "-select_streams", "v:0",
            "-read_intervals", f"%+#{PACKET_SAMPLE}", "-show_entries", "packet=pts_time", "-of", "csv=p=0",
            f"file:{path}"]


async def run_render(cmd: list[str], timeout: float, limit: int = 8 * 1024 * 1024) -> tuple[int, bytes]:
    """同 run_capped，但在渲染容器里跑（命令不带 nice·代理只认 ffmpeg / ffprobe）。不在 / 被拒 → (-1, b"")。"""
    from poc_pharma.shared import render_remote as rr
    args = list(cmd)
    while args and args[0] not in ("ffmpeg", "ffprobe"):
        args.pop(0)                 # 去掉本机的 nice 前缀
    if not args or not rr.available():
        return -1, b""
    try:
        p = await asyncio.to_thread(rr.run, args, timeout=timeout)
    except (rr.RemoteError, subprocess.TimeoutExpired, OSError):
        return -1, b""
    return int(p.returncode), (p.stdout or b"")[:limit]


async def run_capped(cmd: list[str], timeout: float, limit: int = 8 * 1024 * 1024) -> tuple[int, bytes]:
    """跑子进程（参数数组·经 media_subprocess 的笼子：环境清洗 / seccomp / 资源上限 / 协议白名单）：
    超时 / 被取消一律杀掉并收尸，不留孤儿；输出超过 limit 截断。"""
    from poc_pharma.shared import media_subprocess as msp
    proc = await msp.create_subprocess_exec(*cmd, timeout=timeout, stdin=asyncio.subprocess.DEVNULL,
                                            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    finally:
        if proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            with contextlib.suppress(BaseException):
                await asyncio.wait_for(proc.wait(), timeout=5)
    return int(proc.returncode or 0), (out or b"")[:limit]


async def probe_path(path: Path, *, kind: str | None = None, label: str = "", timeout: float | None = None,
                     fmt: str = "", transcode: str = "", engine: str = "") -> dict[str, Any]:
    """识别一个本地文件 → probe（契约见文件头）。kind=image 走 Pillow；其余走 ffprobe。从不抛异常。
    fmt=上传组存盘的扩展名（条目 fmt）；transcode=上传组判的「需要转码」做法键（条目 transcode.key）——
    视频 RAW / 全景原片 ffprobe 读不出来时，靠它们和文件头给出 R28 / R23·R24 与 R1c（低置信）的部分结论（partial）。"""
    t = TIMEOUT_S if timeout is None else float(timeout)
    p = Path(path)
    if not p.is_file() or p.is_symlink():
        out = failed("file_missing", kind or "unknown")
    elif kind == "image":
        try:
            out = await asyncio.wait_for(asyncio.to_thread(probe_image_sync, p, label, fmt), timeout=t)
        except TimeoutError:
            out = failed("timeout", "image")
        except Exception:  # noqa: BLE001
            out = failed("unreadable", "image")
        out["tool"] = "pillow"
    else:
        # analyze（畸形 ffprobe JSON）/ partial_raw 原来不在 try 里——一个素材抛出来，识别循环整轮中断、这条又永远排第一 → 全企
        # 业停摆。这里兜住：读不出来就是「unreadable」失败结论（按退避重试·到上限就停），绝不抛。
        try:
            out = await _probe_av(p, label, t, fmt, transcode, engine)
            if not out.get("ok") and (transcode or _raw_or_pano(label, fmt)):
                out = partial_raw(p, out.get("error") or "unreadable", label, fmt, transcode)
        except Exception:  # noqa: BLE001
            out = failed("unreadable", kind or "unknown")
        out["tool"] = "ffprobe"
        if out.get("ok") or out.get("partial"):
            await _apply_vendor_async(p, out)
    out["at"] = _now()
    return out


def _raw_or_pano(label: str, fmt: str) -> bool:
    ext = Path(label or "").suffix.lower()
    f = f".{fmt}".lower() if fmt else ""
    return bool({ext, f} & (set(_VIDEO_RAW_EXTS) | {k for k in _PANO if k.startswith(".")}))


def partial_raw(path: Path, error: str, label: str = "", fmt: str = "", transcode: str = "") -> dict[str, Any]:
    """视频 RAW / 全景原片 ffprobe 读不出来：照样给出能确定的部分（ok=False·partial=True·按退避重试，到上限就停）——
    R28 视频 RAW（文件头 / 扩展名 / 上传组的转码键）、R23·R24 全景原片、R1c 文件名或格式推的机型（低置信）。"""
    out = failed(error, "video")
    out["partial"] = True
    head = b""
    with contextlib.suppress(OSError):
        with path.open("rb") as fh:
            head = fh.read(32)
        out["container"] = {"format": "", "label": (fmt or Path(label or "").suffix.lstrip(".")).upper()[:12],
                            "brand": "", "duration": None, "bit_rate": None, "size": path.stat().st_size}
    ext = Path(label or "").suffix.lower()
    vraw = (_VIDEO_RAW_EXTS.get(ext) or _VIDEO_RAW_EXTS.get(f".{fmt}".lower()) or _RAW_TKEYS.get(transcode)
            or ("RED R3D" if head[4:8] in (b"RED1", b"RED2") else ""))
    cam, cam_det = name_hint(label, (fmt, transcode))
    out["camera"] = cam
    det: dict[str, Any] = {"camera": cam_det}
    pano = _PANO.get(ext) or _PANO.get(f".{fmt}".lower()) or _PANO.get(transcode)
    if vraw:
        det["raw"] = _det("video_raw", "high" if ext in _VIDEO_RAW_EXTS or head[4:8] in (b"RED1", b"RED2")
                          else "medium", "R28", vraw)
    if pano:
        det["spherical"] = _det("unstitched", "high", pano[0], pano[1])
    out["detect"] = det
    return out


async def _probe_av(p: Path, label: str, t: float, fmt: str = "", transcode: str = "", engine: str = "") -> dict[str, Any]:
    remote = engine == "render"
    if remote:
        from poc_pharma.shared import render_remote as rr
        if not rr.available():
            return failed("no_engine", "video")
    elif not shutil.which("ffprobe"):
        return failed("no_tool")
    runner = run_render if remote else run_capped
    try:
        code, raw = await runner(ffprobe_cmd(p), t)
    except TimeoutError:
        return failed("timeout")
    except Exception:  # noqa: BLE001
        return failed("unreadable")
    try:
        ff = json.loads(raw or b"{}")
    except ValueError:
        ff = {}
    if code != 0 or not isinstance(ff, dict) or not (ff.get("streams") or ff.get("format")):
        return failed("unreadable")
    pts: list[float] | None = None
    if any(isinstance(s, dict) and s.get("codec_type") == "video" for s in ff.get("streams") or []):
        try:
            c2, raw2 = await runner(packets_cmd(p), t, limit=256 * 1024)
            if c2 == 0:
                pts = [x for x in (_float(ln.split(",")[0]) for ln in raw2.decode("ascii", "ignore").splitlines())
                       if x is not None]
        except (TimeoutError, Exception):  # noqa: BLE001 时间戳取不到 = 只按帧率字段判
            pts = None
    try:
        with p.open("rb") as fh:
            head = fh.read(32)
        size = p.stat().st_size
    except OSError:
        head, size = b"", None
    out = analyze(ff, pts=pts, label=label, size=size, head=head, ext_fmt=fmt, transcode=transcode)
    if remote:
        out["engine"] = "render"
    return out


# ── 人工选择 / 同机型记忆 → 合并后的结果（成片组用这个）────────────────────────────
def norm_choice(raw: dict[str, Any] | None) -> tuple[dict[str, Any], list[str]]:
    """界面提交的点选 → (要设的轴, 要恢复自动识别的轴)。值不认识 → ValueError（端点回 400）。"""
    sets: dict[str, Any] = {}
    resets: list[str] = []
    for axis in AXES:
        if not raw or axis not in raw or raw[axis] is None:
            continue
        val = raw[axis]
        if val == "auto":
            resets.append(axis)
            continue
        if axis == "camera":
            if not isinstance(val, dict):
                raise ValueError("camera")
            b = str(val.get("brand") or "").strip().lower()
            if b not in BRAND_LABEL:
                raise ValueError("brand")
            sets["camera"] = {"brand": b, "model": _clean(val.get("model"), 60)}
        elif axis == "color":
            if str(val) not in COLOR_OPTS or not COLOR_OPTS[str(val)][3]:
                raise ValueError("color")
            sets["color"] = str(val)
        elif axis == "speed":
            if str(val) not in SPEED_OPTS:
                raise ValueError("speed")
            sets["speed"] = str(val)
        elif axis == "lens":
            f = _float(val)
            hit = next((x for x in LENS_OPTS if f is not None and abs(x - f) < 0.006), None)
            if hit is None:
                raise ValueError("lens")
            sets["lens"] = hit
    return sets, resets


def _src_choice(axis: str, file_c: dict[str, Any] | None, preset_c: dict[str, Any] | None) -> tuple[Any, str]:
    if file_c and axis in file_c:
        return file_c[axis], "manual"
    if preset_c and axis in preset_c:
        return preset_c[axis], "remembered"
    return None, "auto"


def resolve(probe: dict[str, Any] | None, file_choice: dict[str, Any] | None = None,
            preset_choice: dict[str, Any] | None = None) -> dict[str, Any]:
    """人工选择 > 同机型同设置的记忆 > 自动识别。返回每轴 {value, source, conf, …} + label + needs_confirm。"""
    p = probe or {}
    det = p.get("detect") or {}
    v = p.get("video") or {}
    cam0 = p.get("camera") or {}
    out: dict[str, Any] = {"kind": p.get("kind") or "unknown", "ok": bool(p.get("ok"))}
    if p.get("partial"):
        out["partial"] = True     # ffprobe 读不出来的视频 RAW / 全景原片：只有机型（低置信）与 RAW / 全景标识
    c, src = _src_choice("camera", file_choice, preset_choice)
    if c:
        b = str(c.get("brand") or "")
        model = str(c.get("model") or "")
        out["camera"] = {"brand": b, "brand_label": BRAND_LABEL.get(b, b), "model": model,
                         "model_label": model_label(model) or model, "source": src, "conf": "high"}
    else:
        out["camera"] = {"brand": cam0.get("brand") or "", "brand_label": cam0.get("brand_label") or "",
                         "model": cam0.get("model") or "", "model_label": cam0.get("model_label") or "",
                         "source": "auto", "conf": (det.get("camera") or {}).get("conf") or "low"}
    if out["kind"] == "video" and not p.get("partial"):
        c, src = _src_choice("color", file_choice, preset_choice)
        if c:
            out["color"] = {"value": c, "family": color_family(str(c)), "source": src, "conf": "high"}
        else:
            d = det.get("color") or {"value": "unknown", "conf": "low"}
            out["color"] = {"value": d.get("value"), "family": color_family(str(d.get("value"))),
                            "source": "auto", "conf": d.get("conf"), "suspect": d.get("suspect")}
        out["color"]["label"] = color_label(str(out["color"]["value"]))
        fps = v.get("fps") or None
        c, src = _src_choice("speed", file_choice, preset_choice)
        if c:
            sp: dict[str, Any] = {"value": c, "source": src, "conf": "high"}
        else:
            d = det.get("speed") or {"value": "normal", "conf": "low"}
            sp = {"value": d.get("value"), "source": "auto", "conf": d.get("conf")}
        if sp["value"] == "slowmo" and fps:
            sp.update(_conform_target(fps))
        out["speed"] = sp
        c, src = _src_choice("lens", file_choice, preset_choice)
        if c is not None:
            out["lens"] = {"value": float(c), "source": src, "conf": "high"}
        else:
            d = det.get("lens") or {"value": 1.0, "conf": "medium"}
            out["lens"] = {"value": float(d.get("value") or 1.0), "source": "auto", "conf": d.get("conf")}
    for axis in ("orientation", "spherical", "audio_float", "timecode", "vfr", "raw"):
        if axis in det:
            out[axis] = {"value": det[axis].get("value"), "conf": det[axis].get("conf")}
    if out["kind"] == "image":
        ph = p.get("photo") or {}
        out["res"] = res_label(ph.get("display_width"), ph.get("display_height"))
    else:
        out["res"] = res_label(v.get("display_width"), v.get("display_height"))
    out["fps_label"] = (v.get("fps") or {}).get("label") or ""
    nc = [a for a in (p.get("needs_confirm") or []) if a in AXES]
    out["needs_confirm"] = [a for a in nc if (out.get(a) or {}).get("source") == "auto"]
    out["label"] = summary_label(out)
    return out


def color_label(key: str) -> str:
    return COLOR_OPTS[key][0] if key in COLOR_OPTS else COLOR_OPTS["unknown"][0]


def color_family(key: str) -> str:
    return COLOR_OPTS[key][1] if key in COLOR_OPTS else "unknown"


def summary_label(eff: dict[str, Any]) -> str:
    """「Sony FX3 · S-Log3 · 4K 120fps → 需要慢放」（中文·给 AI 同事与日志用；界面按结构化字段自己拼三语）。"""
    cam = eff.get("camera") or {}
    who = " ".join(x for x in (cam.get("brand_label"), cam.get("model_label") or cam.get("model")) if x)
    parts = [who or "未识别机型"]
    col = eff.get("color") or {}
    if col and col.get("value") not in (None, "sdr"):
        lb = str(col.get("label") or "")
        parts.append(lb.split(" · ")[0] if str(col.get("value")).startswith("slog") else lb)
    res = " ".join(x for x in (eff.get("res"), f"{eff['fps_label']}fps" if eff.get("fps_label") else "") if x)
    if res:
        parts.append(res)
    lens = (eff.get("lens") or {}).get("value")
    if lens and abs(float(lens) - 1.0) > 0.01:
        parts.append(f"变形 ×{float(lens):g}")
    if (eff.get("orientation") or {}).get("value") == "portrait":
        parts.append("竖拍")
    if (eff.get("spherical") or {}).get("value") in ("equirect", "cubemap"):
        parts.append("360°")
    if (eff.get("spherical") or {}).get("value") == "unstitched":
        parts.append("全景原片（需拼接）")
    raw = (eff.get("raw") or {}).get("value")
    if raw in ("video_raw", "photo_raw"):
        parts.append("视频 RAW" if raw == "video_raw" else "照片 RAW")
    if (eff.get("audio_float") or {}).get("value"):
        parts.append("32bit 浮点录音")
    s = " · ".join(parts)
    sp = (eff.get("speed") or {}).get("value")
    if sp == "slowmo":
        s += " → 需要慢放"
    elif sp == "already":
        s += " · 机内已变速"
    elif sp == "timelapse":
        s += " · 延时"
    return s


def choice_meta() -> dict[str, Any]:
    """界面点选要的取值表（中文原文·前端 t() 译）。"""
    return {
        "brands": [{"key": k, "label": lb, "models": list(ms)} for k, lb, ms in BRANDS],
        "colors": [{"key": k, "label": lb, "family": fam, "brands": list(bs)}
                   for k, (lb, fam, bs, pick) in COLOR_OPTS.items() if pick],
        "speeds": [{"key": k, "label": lb} for k, lb in SPEED_OPTS.items()],
        "lenses": [{"value": x, "label": "不是变形镜头" if x == 1.0 else f"×{x:g}"} for x in LENS_OPTS],
        "rules": dict(RULES),
        "unavailable": list(UNAVAILABLE),
        "gps": gps_mode(),
    }


__all__ = ["PROBE_VERSION", "SCHEMA", "analyze", "probe_path", "probe_image_sync", "resolve", "norm_choice",
           "summary_label", "settings_label", "choice_meta", "register_vendor_reader", "apply_flat_hint",
           "coarse_gps", "parse_iso6709", "failed"]
