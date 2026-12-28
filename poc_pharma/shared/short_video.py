"""短视频成片。

客户自己的产品图/视频 + 文案 → 可直接发抖音/TikTok/小红书的成片（竖版为主）。只用 ffmpeg + Pillow + numpy。

入口：`render(spec, workdir, *, progress=None, stop=None) -> dict`（阻塞·CPU 重活；异步代码请丢线程池跑）。
stop=threading.Event：调用方超时/放弃时置位 → 编码循环下一帧就停、杀掉所有 ffmpeg 子进程、抛 RenderError（原来超时后线
程停不下来，占着「一次一条」的名额，后面排队的成片连锁超时）。返回 `{"mp4", "srt", "cover", "timeline", "duration",
"encodes": {name: {"mp4", "info"}}}`；timeline 形状见 `_build_timeline` 的文档，`shared/timeline_export.build_package`
吃它导出达芬奇/剪映/CapCut 通用工程包。

spec（未知键忽略）：
    aspect     "9:16"（默认）| 预设比例（video_presets.ASPECTS：9:16/4:5/3:4/1:1/16:9/17:9/2.39:1/3:2/4:3/6:5）
               | "W:H"（宽高比 1:4～4:1）| "source"（跟随原片：第一个视频镜头的显示比例·去挤压后·贴近预设就取预设）
    fps        30（默认）| "auto"（跟原片同一制式的基础帧率·没视频=30）| "source"（跟原片·≤120）
               | 预设：12/15/20/23.976/24/25/29.97/30/47.952/48/50/59.94/60/95.904/100/119.88/120
               | 自定义：1～240 的整数或 1001 制式（也收 "30000/1001"、[30000, 1001]、"23.98"）fps_min 平台最低帧率（
    Facebook 24）：auto/source 算出来低于它就升到 24（内容中心不靠它：成片前先定帧率，再按各平台范围给每一路自己的 fps）
    short_side 档位短边（盒子按 16:9 展开·见 video_presets.frame_size），默认 1080；测试可用 120~360；必须偶数quality
    "final"（默认·crf18 medium）| "draft"（crf23 veryfast·预览用）anamorphic 变形镜头去挤压倍率（
    1.25/1.33/1.5/1.6/1.8/2.0）：作用于没有像素比例（SAR）的视频镜头；文件自带 SAR 的按 SAR source_desqueeze
    aspect="source" 时按去挤压后的比例取画幅（默认 False=原比例）matte {"container": "16:9"|"9:16"}：画面按 aspect（通
    常 2.39:1）合成后加黑边放进这个外框conform "auto"（默认·只对标了 conform 的镜头）| "all"（所有高帧率视频按时间线帧
    率慢放）| "off"encoder "cpu"（默认）| "auto"（video_encoders 探测到试编通过的硬件编码器就用，失败回落 CPU）encodes
    [{name, short_side?, codec: h264|hevc, bit_depth: 8|10, hdr: sdr|hlg|pq, rate?: {mode: crf|vbr, quality?, crf?,
    target_mbps?, max_mbps?, buf_mbps?}, audio_kbps?, fps?}]——同一次合成编出几路（缩放/编码/码率/帧率不同；位深与 HDR
    必须一致=同一个合成域）；fps = 这一路的帧率（平台上限换算：合成帧率的整除或整倍·不给 = 成片帧率）；不给 encodes =
    一路 H.264 8bit（与以前逐字节同参数）shots [{path, kind: "image"|"video", dur 秒, focus?: [x,y](0~1·画面重点),
    caption?: str, start?: 秒(视频从素材第几秒开始用·含转场重叠部分), motion?: "in"(默认缓推)|"out"|"none", speed?:
    0.1~4（慢放/快放）, conform?: bool（高帧率素材按时间线帧率慢放）, rotate?: 90|180|270（在文件自带的旋转之外再转）,
    desqueeze?: 去挤压倍率（覆盖 anamorphic 与 SAR）, lut?: .cube 绝对路径, color?: hlg|pq|sdr（素材识别 / 人工选择）,
    demuxer?: 上传时判好的解复用器（只认 VIDEO_DEMUXERS）, lines?: [str]（这个镜头的几行字幕·按镜头时长平分依次出现·盖
    过 caption）, transition?: dissolve|cut|fade_black（进这个镜头的转场·默认 dissolve 与以前逐帧相同）, log?: Log 色
    彩键（video_log.OCIO_SPACES 里的·渲染容器在时用 OCIO 内置变换转 Rec.709·同时给了 lut 的以 lut 为准）, engine?:
    "render"（这段素材只有渲染容器能解：本机成片直接说人话）}]log_look Log 还原观感（video_log.LOOKS·不给 = LOG_LOOK
    环境变量 / 默认）music_demuxer 用户音乐上传时判好的解复用器（只认 AUDIO_DEMUXERS·没给就按文件头认）captions
    [{start, end, text}]（秒）——给了就以它为准；没给则用各镜的 caption 自动排时间music "soft_keys"（默认·程序合成柔和
    琴音·零授权风险）| None（静音轨）| 音频文件绝对路径end_card {title, subtitle?, dur?(秒·默认 2.5)} | None title 封
    面标题（可选；不给依次取 end_card.title / 第一条字幕）lang "zh" | "en" | "ms"（断行规则：中文按字、英/马按词——同一
    套分词按文字种类自动处理）

做法（为什么这么做）：
- 照片：Pillow `resize(box=浮点窗口)` 逐帧取景——窗口坐标是浮点、按「绕不动点等比缩放」走（纯推近、无横向漂移），
  源图先预缩到成片 2 倍（2× 超采样：每个输出像素都是带抗锯齿卷积的 2×2 采样）→ 缓推不抖、不闪边。
  ffmpeg zoompan 只能按整数像素取景，慢推时一格一格跳，所以不用它。
- 视频：ffmpeg 解码时就做「慢放(conform) → Log 套 LUT / HDR 色调映射 → 去挤压 → 旋转 → 统一恒定帧率（可变帧率也在这里转恒定）
  → 按目标画幅放大填满 → 按 focus 裁切」；输出 SDR 时 HDR（iPhone HLG/杜比/PQ）先色调映射，输出 HDR 时保留 HDR。
- 10bit / HDR 输出：合成改用 16 位（video_color：SDR 素材按 BT.2408 放进 HLG/PQ·SDR 白 = 203 cd/m²）。
- 编码：video_encoders 选编码器（硬件试编通过才用·中途失败整段改 CPU 重做）；统一 moov 在前、无 edit list、closed GOP、
  峰值码率封顶；有理数帧率（30000/1001 等）原样写进文件。
- 合成：逐帧在 numpy 里做 0.4 秒居中交叉溶解、字幕叠加、首尾淡入淡出，再管道喂 x264；照片帧在线程池里预取
  （Pillow 缩放会放 GIL），全程只在内存里留十几帧（WSL 11GB 也不怕长片）。
- 字幕：Pillow 3 倍大小渲染再缩回（抗锯齿干净）+ 柔和阴影 + 半透明底；竖版落在底部 18% 平台按钮区以上。
  中文字体用镜像里的 Droid Sans Fallback（它没有拉丁字母）→ 拉丁字母走 DejaVu Sans，逐字选字体、同一基线排。
- 配乐 soft_keys：numpy 加法合成（多次谐波 + 指数衰减 + 轻混响），每个切点落一个音（采样级对齐=零帧偏差），
  大调 I–V–vi–IV；最后 ffmpeg loudnorm 两遍法到 -16 LUFS。用户给的音频则淡入淡出后同样响度标准化。
- 安全：输入只认调用方给的绝对路径且必须是存在的普通文件；视频/音频按文件头识别后用 `-f` 指定解复用器
  （防止伪装成视频的播放列表让 ffmpeg 去读别的文件/联网）；subprocess 一律列表参数、从不拼 shell 字符串。
"""
from __future__ import annotations

import json
import logging
import math
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Any, cast

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

from poc_pharma.shared import render_remote as rr
from poc_pharma.shared import video_color as vc
from poc_pharma.shared import video_encoders as venc
from poc_pharma.shared import video_log as vlog
from poc_pharma.shared import video_presets as vp
from poc_pharma.shared.timeline_export import format_srt

log = logging.getLogger(__name__)

# ---------------------------------------------------------------- 常量
ASPECTS: dict[str, tuple[int, int]] = dict(vp.ASPECTS)
ALLOWED_FPS: tuple[str, ...] = tuple(vp.FPS)
DEFAULT_SHORT_SIDE = 1080
XFADE_SEC = 0.4                 # 镜头间交叉溶解（居中在切点上）
FADE_IN_SEC = 0.5               # 第一镜从黑场淡入
FADE_OUT_SEC = 0.6              # 结尾淡出到黑
CAPTION_FADE_SEC = 0.2
END_CARD_SEC = 2.5
# 对话剪辑路 A v1：镜头之间的转场可逐个切点选——dissolve 溶解（默认·与以前逐字节相同）/ cut 硬切 /fade_black 黑场过渡（
# 前一镜淡到黑、后一镜从黑淡入·各 FADE_BLACK_SEC）
TRANSITIONS = ("dissolve", "cut", "fade_black")
FADE_BLACK_SEC = 0.3
CAPTION_LINE_GAP_SEC = 0.04    # 同一镜头几行字幕依次出现时，行与行之间空一点（每行各自淡入淡出）
SAFE_BOTTOM = {"9:16": 0.18, "16:9": 0.08, "1:1": 0.10}   # 底部平台 UI 区（竖版抖音/TikTok 约 18%）
CAPTION_MAX_W = {"9:16": 0.74, "16:9": 0.80, "1:1": 0.80}  # 竖版右侧有点赞/评论按钮列，两边各留 13%
MAX_SPEED, MIN_SPEED = 4.0, 0.1
MAX_SHOTS = 30
MAX_ENCODES = 8                 # 一次合成最多几路编码（各平台各出一版 + 成片原版）
MAX_TOTAL_SEC = 180.0
MIN_SHOT_SEC = 1.0
MAX_SHOT_SEC = 20.0
MAX_CAPTIONS = 80
MAX_CAPTION_CHARS = 160
SR = 48000
LOUDNESS_TARGET = -16.0
TRUE_PEAK = -1.5
SUPERSAMPLE = 2.0
START_TIMECODE = "00:00:00:00"
OUTPUT_NAMES = {"mp4": "video.mp4", "srt": "subtitles.srt", "cover": "cover.jpg",
                "music": "music.wav", "end_card": "end_card.png", "timeline": "timeline.json"}

_HDR_CHAIN = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,"
              "tonemap=tonemap=hable:desat=0,zscale=t=bt709:m=bt709:r=tv,format=yuv420p")
_HDR_CHAIN_DEEP = _HDR_CHAIN.replace("format=yuv420p", "format=yuv444p16le")   # 10bit 输出：色调映射后不降到 8 位
_HDR_TRC = {"smpte2084": "pq", "arib-std-b67": "hlg"}
_SAFE_PATH = re.compile(r"^/[A-Za-z0-9_./-]+$")
_EXTRA_OUT = re.compile(r"(?:video_[a-z0-9_]{1,16}|conform_[0-9]{2})[.]mp4")   # 起的成片 / 慢放素材的文件名 # 写进 ffmpeg 滤镜字符串的路径只许这些字符（不用转义）
# 不写 "MPO"：多图 JPEG 由 JPEG 读取器打开（打开后 format 才是 MPO）；Pillow 12 没有名为 MPO 的读取器，列表里写了它，排
# 在后面的 HEIF 永远轮不到（查出 HEIC 照片进成片一直报「图片打不开」）
_IMAGE_FORMATS = ["JPEG", "PNG", "WEBP", "GIF", "BMP", "TIFF", "HEIF"]
_RENDER_SLOT = threading.BoundedSemaphore(1)   # 一个进程同时只渲一条（CPU/内存都吃满，排队比并发稳）
_TL = threading.local()                         # 本线程这次成片的 stop 事件（_run / 视频解码等待里看它）
_POLL_S = 0.5                                   # 等子进程/等帧时多久看一次 stop


def _threads() -> int:
    """ffmpeg 编解码线程数（env CONTENT_RENDER_THREADS·默认 2）。x264 默认按核数×1.5 开线程、每个线程都带前瞻帧缓冲：客户
    main 容器内存上限 3500m，与本机语音转写（约 2GB）同时跑会被 OOM 杀。"""
    try:
        n = int(os.getenv("CONTENT_RENDER_THREADS", "2"))
    except ValueError:
        n = 2
    return max(1, min(16, n))


_LATIN_FONTS = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
)
_CJK_FONTS = (
    "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",   # agents 镜像（Dockerfile cjkfont 阶段）
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",              # 开发机常见回落
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
)


class SpecError(ValueError):
    """规格不合法（message 是给人看的话，不含服务器路径）。"""


class RenderError(RuntimeError):
    """渲染过程失败。message 是人话；detail 是给日志/排障看的技术细节（不要原样给客户看）。"""

    def __init__(self, message: str, detail: str = "") -> None:
        super().__init__(message)
        self.detail = detail


# ---------------------------------------------------------------- 小工具
def _stop_event() -> threading.Event | None:
    ev = getattr(_TL, "stop", None)
    return ev if isinstance(ev, threading.Event) else None


def _check_stop(stop: threading.Event | None = None) -> None:
    ev = stop if stop is not None else _stop_event()
    if ev is not None and ev.is_set():
        raise RenderError("成片已取消", "stopped")


def _kill(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is None:
        proc.kill()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def _engine() -> str:
    return "remote" if getattr(_TL, "engine", "local") == "remote" else "local"


def _pick_engine() -> str:
    """这次成片在哪跑 ffmpeg：渲染容器在（配了 LUCIA_RENDER_SOCK 且代理应答）→ remote；否则 local（main 自带 ffmpeg）。
    没配时 render_remote.available() 立刻 False、不碰文件系统——成片逐字节照旧。"""
    try:
        return "remote" if rr.available() else "local"
    except Exception:  # noqa: BLE001 判断本身出错 = 本机
        return "local"


def _popen(cmd: list[str], **kw: Any) -> subprocess.Popen[bytes]:
    """起一个 ffmpeg / ffprobe 进程（第一步）：本次成片走渲染容器时交给它（进程在容器里跑，管道 / 日志文件的描述符原样交过去，
    用法与 Popen 相同）；渲染容器连不上 / 中途断过 → 本机起（断开记 60 秒，之后的进程都本机起）。"""
    if _engine() == "remote" and cmd and cmd[0] in ("ffmpeg", "ffprobe") and not rr.down():
        try:
            return cast("subprocess.Popen[bytes]", rr.popen(cmd, **kw))
        except rr.RemoteError as e:
            rr.mark_lost(str(e))
            log.warning("render container unavailable, falling back to local ffmpeg: %s", e)
    # 本机 ffmpeg 一律经 media_subprocess 的笼子起（环境清洗 / seccomp / 资源上限 / 协议白名单·S-A-07）
    from poc_pharma.shared import media_subprocess as msp
    return msp.popen(cmd, **kw)


def _run(cmd: list[str], timeout: float, what: str) -> subprocess.CompletedProcess[bytes]:
    """跑一个 ffmpeg/ffprobe 小活：超时或本次成片被叫停（stop）→ 杀掉子进程再抛错，绝不留孤儿进程。"""
    stop = _stop_event()
    proc = _popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                out, err = proc.communicate(timeout=_POLL_S)
                break
            except subprocess.TimeoutExpired:
                _check_stop(stop)
                if time.monotonic() > deadline:
                    raise RenderError(f"{what}超时", " ".join(cmd[:3])) from None
    finally:
        if proc.returncode is None:
            _kill(proc)
            try:
                proc.communicate(timeout=5)
            except Exception:  # noqa: BLE001
                pass
    p = subprocess.CompletedProcess(cmd, proc.returncode, out, err)
    if p.returncode != 0:
        tail = (p.stderr or b"").decode("utf-8", "replace")[-800:]
        raise RenderError(f"{what}失败", tail)
    return p


def _need_tools() -> None:
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise RenderError("服务器缺少视频处理组件，暂时不能生成视频", f"{tool} not found")


@lru_cache(maxsize=1)
def _ffmpeg_filters() -> frozenset[str]:
    try:
        from poc_pharma.shared import media_subprocess as msp
        out = msp.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True,
                      timeout=20, check=False).stdout.decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return frozenset()
    names = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 3 and len(parts[0]) == 3:
            names.add(parts[1])
    return frozenset(names)


def _abs_file(p: Any, what: str) -> Path:
    if not isinstance(p, str | os.PathLike):
        raise SpecError(f"{what}的路径格式不对")
    s = os.fspath(p)
    if not isinstance(s, str) or "\x00" in s or not os.path.isabs(s):
        raise SpecError(f"{what}必须是绝对路径")
    path = Path(s)
    if not path.is_file():
        raise SpecError(f"{what}不存在：{path.name}")
    return path


def _head(path: Path, n: int = 256) -> bytes:
    with open(path, "rb") as f:
        return f.read(n)


# 解复用器白名单（上传那一组 G1 放开了 MXF / MTS·M2TS / MPEG-PS / WMV / FLV 与 RF64·AIFF·CAF·AC-3·DTS·AMR·WMA）：素材条
# 目带 demuxer（上传时按文件头判出来的）就直接用，但只认这张表里的；没有就照旧按文件头认。播放列表 / concat / hls 永不
# 收。
VIDEO_DEMUXERS = frozenset({"mov", "matroska", "avi", "mpegts", "mxf", "mpeg", "asf", "flv"})
AUDIO_DEMUXERS = frozenset({"wav", "w64", "flac", "ogg", "mov", "matroska", "mp3", "aac", "aiff", "caf", "ac3", "eac3",
                            "dts", "amr", "asf"})
_DEMUX_ALIAS = {"mp4": "mov", "m4a": "mov", "m4v": "mov", "quicktime": "mov", "mkv": "matroska", "webm": "matroska",
                "ts": "mpegts", "mts": "mpegts", "m2ts": "mpegts", "vob": "mpeg", "mpg": "mpeg", "mpegps": "mpeg",
                "mod": "mpeg", "wmv": "asf", "wma": "asf", "rf64": "wav", "bw64": "wav", "aif": "aiff", "aifc": "aiff"}
_ASF_GUID = bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")


def _hinted(hint: Any, allowed: frozenset[str]) -> str | None:
    if not isinstance(hint, str) or not hint:
        return None
    d = _DEMUX_ALIAS.get(hint.strip().lower(), hint.strip().lower())
    return d if d in allowed else None


def _sniff_video(path: Path, hint: Any = None) -> str:
    """按文件头认容器 → ffmpeg 解复用器名。认不出就拒（不让 ffmpeg 自己猜：播放列表/concat 文件会被它当视频打开）。
    hint = 素材条目里上传时判好的 demuxer（只认白名单）。"""
    d = _hinted(hint, VIDEO_DEMUXERS)
    if d:
        return d
    h = _head(path, 600)
    if len(h) >= 12 and h[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip", b"pnot"):
        return "mov"
    if h[:4] == b"\x1a\x45\xdf\xa3":
        return "matroska"
    if h[:4] == b"RIFF" and h[8:12] == b"AVI ":
        return "avi"
    if len(h) >= 377 and h[0] == 0x47 and h[188] == 0x47 and h[376] == 0x47:
        return "mpegts"
    if len(h) >= 393 and h[4] == 0x47 and h[196] == 0x47 and h[388] == 0x47:
        return "mpegts"           # AVCHD .MTS / .M2TS（192 字节包：4 字节时间戳 + 188 字节 TS 包）
    if h[:4] == b"\x06\x0e\x2b\x34":
        return "mxf"              # SMPTE MXF（Sony XAVC-I / Canon XF-AVC）
    if h[:4] == b"\x00\x00\x01\xba":
        return "mpeg"             # MPEG-PS（VOB / MPG / MOD）
    if h[:16] == _ASF_GUID:
        return "asf"              # WMV
    if h[:3] == b"FLV" and len(h) > 3 and h[3] == 1:
        return "flv"
    raise SpecError(f"视频格式不支持（请用 MP4/MOV/MXF/MTS/MKV/WebM/AVI 等常见格式）：{path.name}")


def _sniff_audio(path: Path, hint: Any = None) -> str:
    d = _hinted(hint, AUDIO_DEMUXERS)
    if d:
        return d
    h = _head(path, 64)
    if h[:4] in (b"RIFF", b"RF64", b"BW64") and h[8:12] == b"WAVE":
        return "wav"
    if h[:4] == b"FORM" and h[8:12] in (b"AIFF", b"AIFC"):
        return "aiff"
    if h[:4] == b"caff":
        return "caf"
    if h[:6] == b"#!AMR\n" or h[:9] == b"#!AMR-WB\n":
        return "amr"
    if h[:4] == b"\x7f\xfe\x80\x01":
        return "dts"
    if len(h) >= 6 and h[:2] == b"\x0b\x77":
        return "eac3" if (h[5] >> 3) > 10 else "ac3"
    if h[:16] == _ASF_GUID:
        return "asf"              # WMA
    if h[:4] == b"fLaC":
        return "flac"
    if h[:4] == b"OggS":
        return "ogg"
    if len(h) >= 12 and h[4:8] in (b"ftyp", b"moov", b"mdat", b"free", b"wide"):
        return "mov"
    if h[:4] == b"\x1a\x45\xdf\xa3":
        return "matroska"
    if h[:3] == b"ID3":
        return "mp3"
    if len(h) >= 2 and h[0] == 0xFF and (h[1] & 0xF6) == 0xF0:
        return "aac"          # ADTS
    if len(h) >= 2 and h[0] == 0xFF and (h[1] & 0xE0) == 0xE0:
        return "mp3"
    raise SpecError(f"音乐文件格式不支持（请用 MP3/M4A/WAV/AIFF/FLAC/OGG 等常见格式）：{path.name}")


def _ease(t: float) -> float:
    """缓动：一半匀速 + 一半正弦缓入缓出——两头放慢但不停住（溶解时画面仍在动，接得顺）。"""
    t = min(1.0, max(0.0, t))
    return 0.5 * t + 0.5 * (0.5 - 0.5 * math.cos(math.pi * t))


def _smooth(t: float) -> float:
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


# ---------------------------------------------------------------- 字体与文字排版
@dataclass
class _FontChain:
    """逐字选字体：先拉丁字体（DejaVu），它没有的字再用中文字体（Droid Sans Fallback 没有拉丁字母）。"""

    paths: list[str]
    cmaps: list[set[int] | None]
    cjk_index: int | None
    _cache: dict[tuple[int, int], ImageFont.FreeTypeFont] = field(default_factory=dict)
    _pick: dict[str, int] = field(default_factory=dict)

    def font(self, idx: int, px: int) -> ImageFont.FreeTypeFont:
        key = (idx, px)
        f = self._cache.get(key)
        if f is None:
            path = self.paths[idx]
            if path == "<pillow-default>":
                f = ImageFont.load_default(size=px)  # type: ignore[assignment]
            else:
                f = ImageFont.truetype(path, px, index=0)
            self._cache[key] = f
        return f

    def covers(self, idx: int, ch: str) -> bool:
        cm = self.cmaps[idx]
        if cm is None:
            return True
        return ord(ch) in cm

    def pick(self, ch: str, prefer_cjk: bool) -> int | None:
        k = ch + ("1" if prefer_cjk else "0")
        if k in self._pick:
            return self._pick[k]
        order = list(range(len(self.paths)))
        if prefer_cjk and self.cjk_index is not None:
            order.remove(self.cjk_index)
            order.insert(0, self.cjk_index)
        res = None
        if ch.isspace():
            res = order[0]
        else:
            for i in order:
                if self.covers(i, ch):
                    res = i
                    break
        self._pick[k] = res  # type: ignore[assignment]
        return res

    def has_cjk(self) -> bool:
        return self.cjk_index is not None


def _cmap_of(path: str) -> set[int] | None:
    try:
        from fontTools.ttLib import TTFont  # 镜像里随 weasyprint 带着；没有就退回「当它全覆盖」
    except Exception:  # noqa: BLE001
        return None
    try:
        kw: dict[str, Any] = {"lazy": True}
        if path.lower().endswith((".ttc", ".otc")):
            kw["fontNumber"] = 0
        tt = TTFont(path, **kw)
        cm = tt.getBestCmap() or {}
        tt.close()
        return set(cm.keys())
    except Exception:  # noqa: BLE001
        return None


@lru_cache(maxsize=1)
def _font_chain() -> _FontChain:
    paths: list[str] = []
    cmaps: list[set[int] | None] = []
    for p in _LATIN_FONTS:
        if os.path.isfile(p):
            paths.append(p)
            cmaps.append(_cmap_of(p))
            break
    cjk_index = None
    for p in _CJK_FONTS:
        if os.path.isfile(p):
            cm = _cmap_of(p)
            if cm is not None and 0x4E2D not in cm:     # 「中」都没有就不算中文字体
                continue
            cjk_index = len(paths)
            paths.append(p)
            cmaps.append(cm)
            break
    if not paths:
        paths.append("<pillow-default>")
        cmaps.append(set(range(0x20, 0x250)))
    return _FontChain(paths=paths, cmaps=cmaps, cjk_index=cjk_index)


_CJK_RANGES = ((0x2E80, 0x2FDF), (0x3000, 0x303F), (0x3040, 0x30FF), (0x3100, 0x312F),
               (0x3190, 0x31FF), (0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xAC00, 0xD7AF),
               (0xF900, 0xFAFF), (0xFE30, 0xFE4F), (0xFF00, 0xFFEF), (0x20000, 0x2FA1F))
_NO_LINE_START = set("，。、；：？！）」』】》〉”’…·,.;:!?)]}%‰—～~」")
_SPACES_RE = "[ \t" + chr(0x3000) + "]+"
_LEFT_PUNCT = set("，。、．")
_NO_LINE_END = set("（「『【《〈“‘([{")
_CTRL_RE = re.compile("[" + "".join(f"{chr(a)}-{chr(b)}" for a, b in (
    (0x00, 0x08), (0x0B, 0x1F), (0x7F, 0x7F), (0x200B, 0x200F), (0x2028, 0x202E),
    (0x2060, 0x2064), (0xFEFF, 0xFEFF))) + "]")   # 控制符/零宽/方向控制（码点写法·源码里不放不可见字符）


def _is_cjk(ch: str) -> bool:
    cp = ord(ch)
    return any(lo <= cp <= hi for lo, hi in _CJK_RANGES)


def _clean_text(s: Any, limit: int) -> str:
    if not isinstance(s, str):
        return ""
    s = _CTRL_RE.sub("", s.replace("\r\n", "\n").replace("\r", "\n"))
    s = "\n".join(re.sub(_SPACES_RE, " ", line).strip() for line in s.split("\n"))
    s = re.sub(r"\n{2,}", "\n", s).strip()
    return s[:limit]


def _units(text: str) -> list[str]:
    """可断行单元：中文/日文/韩文一字一单元，拉丁字母按词；标点按避头尾规则粘到前/后单元上。"""
    raw: list[str] = []
    buf = ""
    for ch in text:
        if ch.isspace():
            if buf:
                raw.append(buf)
                buf = ""
            if raw and raw[-1] != " ":
                raw.append(" ")
        elif _is_cjk(ch) or ch in _NO_LINE_START or ch in _NO_LINE_END:
            if buf and ch in _NO_LINE_START and not _is_cjk(ch):
                buf += ch      # 英文词尾的逗号句号跟着词走
                continue
            if buf:
                raw.append(buf)
                buf = ""
            raw.append(ch)
        else:
            buf += ch
    if buf:
        raw.append(buf)
    out: list[str] = []
    for u in raw:
        if out and u != " " and out[-1] != " " and u[0] in _NO_LINE_START:
            out[-1] += u
        elif out and out[-1] != " " and u != " " and out[-1][-1] in _NO_LINE_END:
            out[-1] += u
        else:
            out.append(u)
    return out


def _wrap_greedy(units: list[str], maxw: float, width: Callable[[str], float]) -> list[str]:
    lines: list[str] = []
    cur = ""
    for u in units:
        if u == " ":
            if cur and not cur.endswith(" "):
                cur += " "
            continue
        cand = cur + u
        if not cur.strip() or width(cand.rstrip()) <= maxw:
            cur = cand
        else:
            lines.append(cur.rstrip())
            cur = u
    if cur.strip():
        lines.append(cur.rstrip())
    # 单个超长词（网址/长英文）硬拆
    out: list[str] = []
    for line in lines:
        while width(line) > maxw and len(line) > 1:
            cut = len(line) - 1
            while cut > 1 and width(line[:cut]) > maxw:
                cut -= 1
            out.append(line[:cut])
            line = line[cut:].lstrip()
        if line:
            out.append(line)
    return out


_SEPS = (" · ", " | ", " / ", " — ")


def _split_at_sep(para: str, maxw: float, width: Callable[[str], float]) -> list[str] | None:
    """「English · 中文」这类双语/分隔写法：两行放得下就从分隔符处断开（分隔符本身不再显示）。"""
    best: tuple[float, list[str]] | None = None
    for sep in _SEPS:
        start = 0
        while (i := para.find(sep, start)) >= 0:
            a, b = para[:i].strip(), para[i + len(sep):].strip()
            start = i + 1
            if not a or not b:
                continue
            wa, wb = width(a), width(b)
            if wa <= maxw and wb <= maxw and (best is None or max(wa, wb) < best[0]):
                best = (max(wa, wb), [a, b])
    return best[1] if best else None


def _wrap(text: str, maxw: float, width: Callable[[str], float]) -> list[str]:
    """先贪心求最少行数，再二分找「同样行数下最窄的宽度」→ 各行长短匀称（不出现一长一短的孤字行）。"""
    lines: list[str] = []
    for para in text.split("\n"):
        units = _units(para)
        if not units:
            continue
        got = _wrap_greedy(units, maxw, width)
        n = len(got)
        if n == 2 and (sep_lines := _split_at_sep(para, maxw, width)):
            lines.extend(sep_lines)
            continue
        if n > 1:
            lo, hi = maxw * 0.35, maxw
            for _ in range(14):
                mid = (lo + hi) / 2
                if len(_wrap_greedy(units, mid, width)) <= n:
                    hi = mid
                else:
                    lo = mid
            got = _wrap_greedy(units, hi, width)
        lines.extend(got)
    return lines


_INK_CACHE: dict[tuple[str, int, str], tuple[float, float] | None] = {}


def _ink_lr(f: ImageFont.FreeTypeFont, ch: str) -> tuple[float, float] | None:
    """单字墨迹的左右边界（相对落笔点·像素）。"""
    key = (str(getattr(f, "path", "")), int(getattr(f, "size", 0)), ch)
    if key not in _INK_CACHE:
        size = max(8, int(getattr(f, "size", 32)))
        im = Image.new("L", (size * 3, size * 3), 0)
        ImageDraw.Draw(im).text((size, size * 2), ch, font=f, fill=255, anchor="ls")
        bb = im.getbbox()
        _INK_CACHE[key] = None if bb is None else (float(bb[0] - size), float(bb[2] - size))
    return _INK_CACHE[key]


class _TextSetter:
    """把一段文字按字体链排成 L 通道蒙版（3 倍大小画、腐蚀/膨胀调字重、再缩回 = 干净的抗锯齿）。"""

    SS = 3

    def __init__(self, chain: _FontChain, lang: str) -> None:
        self.chain = chain
        self.prefer_cjk = lang == "zh"
        self._wcache: dict[tuple[str, int, float], float] = {}

    def runs(self, text: str) -> list[tuple[int, str]]:
        runs: list[tuple[int, str]] = []
        for ch in text:
            idx = self.chain.pick(ch, self.prefer_cjk and (_is_cjk(ch) or ord(ch) in range(0x2000, 0x2070)))
            if idx is None:
                continue          # 没有任何字体有这个字（如彩色 emoji）→ 烧录字幕里略过，SRT 里保留原文
            if runs and runs[-1][0] == idx:
                runs[-1] = (idx, runs[-1][1] + ch)
            else:
                runs.append((idx, ch))
        return runs

    def width(self, text: str, px: int, tracking: float = 0.0) -> float:
        key = (text, px, tracking)
        w = self._wcache.get(key)
        if w is None:
            w = 0.0
            n = 0
            for idx, run in self.runs(text):
                f = self.chain.font(idx, px)
                w += f.getlength(run)
                n += len(run)
            w += max(0, n - 1) * tracking * px
            self._wcache[key] = w
        return w

    def metrics(self, px: int) -> tuple[int, int]:
        asc = desc = 0
        for i in range(len(self.chain.paths)):
            a, d = self.chain.font(i, px).getmetrics()
            asc, desc = max(asc, a), max(desc, d)
        return asc, desc

    @staticmethod
    def _punct_shift(f: ImageFont.FreeTypeFont, ch: str, adv: float) -> float:
        """Droid Sans Fallback 的全角逗号/句号/顿号画在字框正中（港台写法），大陆排版习惯靠左下——
        字形中心明显偏右时往左挪到字框左侧（只挪字形，不改字宽，行宽计算不受影响）。"""
        if ch not in _LEFT_PUNCT or adv <= 0:
            return 0.0
        ink = _ink_lr(f, ch)               # getbbox 横向给的是字宽框，不是墨迹范围 → 画出来量
        if ink is None or (ink[0] + ink[1]) / 2 <= adv * 0.36:
            return 0.0
        return max(0.0, ink[0] - adv * 0.10)

    def has_drawable(self, text: str) -> bool:
        return any(not r.isspace() for _, r in self.runs(text))

    def mask(self, lines: list[str], px: int, *, weight: str = "regular", tracking: float = 0.0,
             line_gap: float = 1.36, align: str = "center") -> Image.Image:
        ss = self.SS
        sp = px * ss
        asc, desc = self.metrics(sp)
        line_h = round(sp * line_gap)
        widths = [self.width(line, sp, tracking) for line in lines]
        pad = ss * 2
        w = int(math.ceil(max(widths or [1]))) + 2 * pad
        h = line_h * len(lines) + 2 * pad
        img = Image.new("L", (w, h), 0)
        d = ImageDraw.Draw(img)
        for i, line in enumerate(lines):
            x = pad + ((w - 2 * pad - widths[i]) / 2 if align == "center" else 0)
            base = pad + i * line_h + (line_h - (asc + desc)) / 2 + asc
            for idx, run in self.runs(line):
                f = self.chain.font(idx, sp)
                if tracking or any(ch in _LEFT_PUNCT for ch in run):
                    for ch in run:
                        adv = f.getlength(ch)
                        d.text((x - self._punct_shift(f, ch, adv), base), ch, font=f, fill=255,
                               anchor="ls")
                        x += adv + tracking * sp
                else:
                    d.text((x, base), run, font=f, fill=255, anchor="ls")
                    x += f.getlength(run)
        if weight == "light":
            img = img.filter(ImageFilter.MinFilter(3))
        elif weight == "medium":
            img = img.filter(ImageFilter.MaxFilter(3))
        elif weight == "bold":
            img = img.filter(ImageFilter.MaxFilter(5))
        rw, rh = max(1, w // ss), max(1, h // ss)
        return img.crop((0, 0, rw * ss, rh * ss)).reduce(ss)


@dataclass
class _Overlay:
    """预乘好的 RGBA 叠加层（numpy float32），逐帧只做一次区域混合。"""

    x: int
    y: int
    rgbp: np.ndarray        # h×w×3，已乘 alpha，0~maxv（合成域里的值）
    alpha: np.ndarray       # h×w×1，0~1
    maxv: int = 255         # 合成域最大值（8 位 255 / 16 位 65535）

    @classmethod
    def from_rgba(cls, im: Image.Image, x: int, y: int, fw: int, fh: int, domain: str = "sdr8") -> _Overlay:
        # 裁到画面内（理论上不会出界，这里兜底）
        x0, y0 = max(0, x), max(0, y)
        x1, y1 = min(fw, x + im.width), min(fh, y + im.height)
        im = im.crop((x0 - x, y0 - y, x1 - x, y1 - y))
        raw = np.asarray(im)
        a = raw[..., 3:4].astype(np.float32) / 255.0
        rgb = vc.sdr8_to(np.ascontiguousarray(raw[..., :3]), domain).astype(np.float32)   # 字幕白 → HLG 约 75%
        return cls(x=x0, y=y0, rgbp=rgb * a, alpha=a, maxv=vc.max_value(domain))

    @property
    def box(self) -> tuple[int, int, int, int]:
        h, w = self.alpha.shape[:2]
        return self.x, self.y, self.x + w, self.y + h

    def apply(self, frame: np.ndarray, t: float) -> None:
        if t <= 0:
            return
        x0, y0, x1, y1 = self.box
        reg = frame[y0:y1, x0:x1].astype(np.float32)
        reg *= 1.0 - self.alpha * t
        reg += self.rgbp * t
        np.clip(reg + 0.5, 0, self.maxv, out=reg)
        frame[y0:y1, x0:x1] = reg.astype(frame.dtype)


def _layout(aspect: str) -> str:
    """任意画幅 → 字幕 / 封面排版用的三档（竖版 / 方形 / 横版）。"""
    if aspect in SAFE_BOTTOM:
        return aspect
    r = vp.ratio_of(aspect)
    if r is None:
        return "9:16"
    return "9:16" if r < Fraction(7, 10) else "1:1" if r <= Fraction(13, 10) else "16:9"


def _caption_image(text: str, ts: _TextSetter, fw: int, fh: int, aspect: str,
                   warnings: list[str]) -> tuple[Image.Image, int, int] | None:
    """一条字幕 → (RGBA 图, x, y)。白字 + 柔和阴影 + 半透明圆角底，位于底部安全区以上、水平居中。"""
    aspect = _layout(aspect)
    base = min(fw, fh)
    px0 = max(8, round(base * 0.050))
    maxw = fw * CAPTION_MAX_W.get(aspect, 0.8)
    lines: list[str] = []
    px = px0
    for scale in (1.0, 0.92, 0.84):
        px = max(8, round(px0 * scale))
        lines = _wrap(text, maxw, lambda s, _p=px: ts.width(s, _p))
        if len(lines) <= 2:
            break
    if len(lines) > 4:
        warnings.append(f"字幕过长已截断显示：{text[:12]}…")
        lines = lines[:4]
        lines[-1] = lines[-1][: max(1, len(lines[-1]) - 1)] + "…"
    if not lines or not any(ts.has_drawable(line) for line in lines):
        return None
    mask = ts.mask(lines, px, weight="medium", line_gap=1.34)
    pad_x, pad_y = round(px * 0.62), round(px * 0.30)
    bw, bh = mask.width + 2 * pad_x, mask.height + 2 * pad_y
    m = max(2, round(px * 0.35))                # 阴影外扩边
    layer = Image.new("RGBA", (bw + 2 * m, bh + 2 * m), (0, 0, 0, 0))
    q = 4                                        # 圆角底 4 倍画再缩回（ImageDraw 本身不抗锯齿）
    radius = min(bh / 2, px * 0.62) * q
    pill = Image.new("L", (layer.width * q, layer.height * q), 0)
    ImageDraw.Draw(pill).rounded_rectangle((m * q, m * q, (m + bw) * q - 1, (m + bh) * q - 1),
                                           radius=radius, fill=round(255 * 0.34))
    layer.paste((0, 0, 0, 255), (0, 0), pill.reduce(q))
    sh = Image.new("L", layer.size, 0)
    sh.paste(mask, (m + pad_x, m + pad_y + max(1, round(px * 0.05))))
    sh = sh.filter(ImageFilter.GaussianBlur(max(0.6, px * 0.09)))
    shadow = Image.new("RGBA", layer.size, (0, 0, 0, 0))
    shadow.putalpha(sh.point(lambda v: round(v * 0.55)))
    layer = Image.alpha_composite(layer, shadow)
    txt = Image.new("RGBA", layer.size, (255, 255, 255, 0))
    a = Image.new("L", layer.size, 0)
    a.paste(mask, (m + pad_x, m + pad_y))
    txt.putalpha(a)
    layer = Image.alpha_composite(layer, txt)
    x = (fw - layer.width) // 2
    bottom = round(fh * (1 - SAFE_BOTTOM.get(aspect, 0.1)) - fh * 0.015)
    y = bottom - layer.height + m
    y = max(round(fh * 0.06), y)
    return layer, x, y


# ---------------------------------------------------------------- 规格 → 计划
@dataclass
class _Seg:
    index: int
    kind: str                          # image | video | end_card
    path: Path | None
    dur: int                           # 切点到切点的帧数
    rec_in: int = 0
    rec_out: int = 0
    head: int = 0                      # 切点前与上一镜重叠的帧数（溶解用）
    tail: int = 0                      # 切点后与下一镜重叠的帧数
    focus: tuple[float, float] = (0.5, 0.5)
    motion: str = "in"
    caption: str | None = None
    lines: list[str] | None = None     # 本镜头的几行字幕（按镜头时长依次出现·对话剪辑的剪辑描述用它）
    trans: str = "dissolve"            # 进这个镜头的转场（dissolve / cut / fade_black）
    start_frame: int = 0               # 视频：本段（含 head）从素材第几帧开始（慢放镜头 = 慢放后的帧）
    demuxer: str | None = None
    src_w: int = 0                     # 显示宽高（已按文件自带旋转 + rotate 换算；未去挤压）
    src_h: int = 0
    src_dur: float | None = None
    src_frames: int | None = None      # 慢放后可用的帧数（成片帧率下）
    sar: tuple[int, int] | None = None
    transfer: str = ""
    color_space: str = ""
    motion_info: dict[str, Any] | None = None
    speed: float = 1.0                 # <1 = 慢放（conform：120 帧素材在 30 帧时间线上 = 0.25）
    squeeze: float = 1.0               # 变形镜头去挤压倍率（没有 SAR 时才用）
    rotate: int = 0                    # 在文件自带旋转之外再转的角度
    lut: Path | None = None            # Log 素材要套的 .cube
    src_fps: float | None = None
    src_bits: int = 8
    primaries: str = ""
    color_range: str = ""
    conformed: Path | None = None      # 慢放镜头另存的「已按时间线帧率重排」的素材（工程包里引用它·与成片逐帧对齐）
    log: str | None = None             # Log 色彩键（OCIO 内置变换还原·没有 lut 时才用）
    log_on: bool = False               # 这次成片真的还原（渲染容器在且有 ocio 滤镜·_log_gate 定）
    log_look: str = ""                 # 还原观感（video_log.LOOKS）
    needs_render: bool = False         # 只有渲染容器能解的素材（APV / ProRes RAW 等）

    @property
    def s(self) -> int:
        return self.rec_in - self.head

    @property
    def e(self) -> int:
        return self.rec_out + self.tail

    @property
    def length(self) -> int:
        return self.e - self.s


@dataclass
class _Cap:
    start: int
    end: int
    text: str


@dataclass
class _Plan:
    fw: int
    fh: int
    fps: Fraction                      # 有理数帧率（30000/1001 等）
    aspect: str
    lang: str
    quality: str
    xf: int
    segs: list[_Seg]
    nfr: int
    caps: list[_Cap]
    music_kind: str
    music_path: Path | None
    music_demuxer: str | None
    end_card: dict[str, Any] | None
    title: str
    warnings: list[str]
    fps_key: str = "30"
    domain: str = "sdr8"               # 合成域：sdr8 | sdr16 | hlg | pq（video_color）
    encodes: list[dict[str, Any]] = field(default_factory=list)
    matte: dict[str, Any] | None = None   # {"container": "16:9", "w", "h"}：画面合成后加黑边放进外框
    encoder_pref: str = "cpu"
    dips: list[tuple[int, int]] = field(default_factory=list)   # 黑场过渡：[(切点帧, 单边淡入淡出帧数)]

    @property
    def cuts(self) -> list[int]:
        return [s.rec_in for s in self.segs[1:]]

    @property
    def onsets(self) -> list[int]:
        return [0, *self.cuts]

    @property
    def deep(self) -> bool:
        return vc.is_deep(self.domain)

    @property
    def hdr(self) -> str:
        return self.domain if self.domain in ("hlg", "pq") else "sdr"

    def secs(self, frames: int | Fraction) -> float:
        return float(Fraction(frames) / self.fps)


def _num(v: Any, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, int | float) or not math.isfinite(float(v)):
        raise SpecError(f"{what}必须是数字")
    return float(v)


def _probe_video(path: Path, demuxer: str) -> dict[str, Any]:
    p = _run(["ffprobe", "-v", "error", "-f", demuxer, "-select_streams", "v:0", "-show_streams",
              "-show_format", "-of", "json", str(path)], 60, "读取视频信息")
    try:
        d = json.loads(p.stdout.decode("utf-8", "replace") or "{}")
    except ValueError as e:
        raise SpecError(f"视频读不出来：{path.name}") from e
    st = (d.get("streams") or [None])[0]
    if not st:
        raise SpecError(f"视频里没有画面：{path.name}")
    w, h = int(st.get("width") or 0), int(st.get("height") or 0)
    rot = 0
    for sd in st.get("side_data_list") or []:
        if "rotation" in sd:
            try:
                rot = int(float(sd["rotation"]))
            except (TypeError, ValueError):
                rot = 0
    if not rot:
        try:
            rot = int(float((st.get("tags") or {}).get("rotate", 0)))
        except (TypeError, ValueError):
            rot = 0
    if abs(rot) % 180 == 90:
        w, h = h, w
    dur = None
    for v in (st.get("duration"), (d.get("format") or {}).get("duration")):
        try:
            if v is not None and float(v) > 0:
                dur = float(v)
                break
        except (TypeError, ValueError):
            continue
    sar = None
    m = re.fullmatch(r"(\d+):(\d+)", str(st.get("sample_aspect_ratio") or ""))
    if m and int(m.group(1)) > 0 and int(m.group(2)) > 0 and m.group(1) != m.group(2):
        sar = (int(m.group(1)), int(m.group(2)))
    if w <= 0 or h <= 0:
        raise SpecError(f"视频画面尺寸读不出来：{path.name}")
    rates: dict[str, float] = {}
    for key in ("r_frame_rate", "avg_frame_rate"):
        mm = re.fullmatch(r"(\d+)/(\d+)", str(st.get(key) or ""))
        if mm and int(mm.group(2)) > 0 and int(mm.group(1)) > 0:
            rates[key] = int(mm.group(1)) / int(mm.group(2))
    r_fps, a_fps = rates.get("r_frame_rate"), rates.get("avg_frame_rate")
    # 可变帧率素材的 r_frame_rate 偶尔是 90000/1 这种时基值 → 那时用平均帧率
    fps = r_fps if (r_fps and r_fps <= 250) else (a_fps if (a_fps and a_fps <= 1000) else None)
    bits = 8
    try:
        bits = int(st.get("bits_per_raw_sample") or 0) or 8
    except (TypeError, ValueError):
        bits = 8
    pf = str(st.get("pix_fmt") or "")
    if re.search(r"p1[0-6]|p010|p210|p016|y210|10le|12le|16le", pf):
        bits = max(bits, 10)
    return {"w": w, "h": h, "dur": dur, "sar": sar, "rot": rot, "fps": fps, "bits": bits, "pix_fmt": pf,
            "transfer": str(st.get("color_transfer") or ""),
            "color_space": str(st.get("color_space") or ""),
            "primaries": str(st.get("color_primaries") or ""), "range": str(st.get("color_range") or "")}


@lru_cache(maxsize=1)
def _heif_ready() -> bool:
    """登记 HEIC 读取插件（解码在独立的媒体解码助手进程·本进程不加载 pillow_heif）。"""
    try:
        from poc_pharma.media_worker import heif
        heif.register_heif_opener()
        return True
    except Exception:  # noqa: BLE001
        return False


def _image_size(path: Path) -> tuple[int, int]:
    """只读文件头拿尺寸（Pillow 懒加载不解码像素）；按 EXIF 方向换算成转正后的宽高。"""
    _heif_ready()
    try:
        with Image.open(path, formats=_IMAGE_FORMATS) as im:
            w, h = im.size
            try:
                if im.getexif().get(0x0112, 1) in (5, 6, 7, 8):
                    w, h = h, w
            except Exception:  # noqa: BLE001
                pass
    except Exception as e:  # noqa: BLE001
        raise SpecError(f"图片打不开（请用 JPG/PNG/WebP/HEIC）：{path.name}") from e
    if w <= 0 or h <= 0 or w * h > Image.MAX_IMAGE_PIXELS * 2:
        raise SpecError(f"图片像素太多，请压缩后再传：{path.name}")
    return w, h


def _open_image(path: Path, need: tuple[int, int] | None = None) -> Image.Image:
    """打开图片：只认常见图片格式；JPEG 用 draft 先按需降采样解码（大图省时省内存）；按 EXIF 转正；转 RGB。"""
    _heif_ready()
    try:
        im = Image.open(path, formats=_IMAGE_FORMATS)
        if need and im.format in ("JPEG", "MPO"):
            orient = im.getexif().get(0x0112, 1)
            nw, nh = need
            if orient in (5, 6, 7, 8):
                nw, nh = nh, nw
            im.draft("RGB", (nw, nh))
        im.load()
    except Image.DecompressionBombError as e:
        raise SpecError(f"图片像素太多，请压缩后再传：{path.name}") from e
    except SpecError:
        raise
    except Exception as e:  # noqa: BLE001
        raise SpecError(f"图片打不开：{path.name}") from e
    im = ImageOps.exif_transpose(im) or im
    if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
        im = im.convert("RGBA")
        bg = Image.new("RGB", im.size, (245, 245, 243))   # 透明底产品图垫浅灰白
        bg.paste(im, mask=im.getchannel("A"))
        im = bg
    elif im.mode.startswith("I;16") or im.mode == "I":
        # 16 位灰度（扫描件/医疗影像常见）：直接 convert 会把 >255 的值全削成白 → 先按 1/256 缩回 8 位
        im = im.convert("I").point(lambda v: v * (1 / 256)).convert("L").convert("RGB")
    elif im.mode != "RGB":
        im = im.convert("RGB")
    return im


_ENC_NAME = re.compile(r"^[a-z0-9_]{1,16}$")


def _opt_num(v: Any, what: str, lo: float, hi: float) -> float | None:
    if v is None or v == "":
        return None
    x = _num(v, what)
    if not (lo <= x <= hi):
        raise SpecError(f"{what}超出范围")
    return x


def _parse_encodes(raw: Any) -> tuple[list[dict[str, Any]], str]:
    """encodes → [编码描述…], 合成域。不给 = 一路 H.264 8bit SDR（参数与以前逐字节相同）。"""
    if raw in (None, [], ()):
        return [{"name": "e0", "short_side": None, "codec": "h264", "bit_depth": 8, "hdr": "sdr", "rate": None,
                 "audio_kbps": 192}], "sdr8"
    if not isinstance(raw, list) or len(raw) > MAX_ENCODES:
        raise SpecError("成片输出规格不对")
    out: list[dict[str, Any]] = []
    domains: set[str] = set()
    for i, e in enumerate(raw):
        if not isinstance(e, dict):
            raise SpecError("成片输出规格不对")
        name = str(e.get("name") or f"e{i}")
        if not _ENC_NAME.match(name) or any(x["name"] == name for x in out):
            raise SpecError("成片输出规格不对")
        codec = e.get("codec") or "h264"
        bd = int(e.get("bit_depth") or 8) if not isinstance(e.get("bit_depth"), bool) else 8
        hdr = e.get("hdr") or "sdr"
        if codec not in vp.CODECS or bd not in (8, 10) or hdr not in vp.HDR_MODES:
            raise SpecError("成片输出规格不对")
        if codec == "h264" and bd == 10:
            raise SpecError("H.264 只出 8bit，10bit 请选 HEVC")
        if hdr != "sdr" and (codec != "hevc" or bd != 10):
            raise SpecError("HDR 成片只能是 HEVC 10bit")
        short = e.get("short_side")
        if short is not None and (isinstance(short, bool) or not isinstance(short, int) or not (120 <= short <= 2160)
                                  or short % 2):
            raise SpecError("short_side 必须是 120~2160 之间的偶数")
        rate = e.get("rate")
        r: dict[str, Any] | None = None
        if isinstance(rate, dict):
            mode = rate.get("mode") or "crf"
            if mode not in ("crf", "vbr"):
                raise SpecError("成片输出规格不对")
            r = {"mode": mode}
            q = rate.get("quality")
            if q is not None:
                if q not in vp.QUALITY:
                    raise SpecError("成片输出规格不对")
                r["quality"] = q
            crf = _opt_num(rate.get("crf"), "画质参数", 0, 51)
            if crf is not None:
                r["crf"] = int(round(crf))
            for k in ("target_mbps", "max_mbps", "buf_mbps"):
                x = _opt_num(rate.get(k), "码率", 0.05, 1000)   # 4K 120 帧 HDR：峰值约 255、缓冲约 510 Mbps
                if x is not None:
                    r[k] = x
            if mode == "vbr" and not r.get("target_mbps"):
                raise SpecError("指定码率时要给目标码率")
        elif rate is not None:
            raise SpecError("成片输出规格不对")
        ak = e.get("audio_kbps", 192)
        if isinstance(ak, bool) or not isinstance(ak, int) or not (64 <= ak <= 512):
            raise SpecError("成片输出规格不对")
        efps = e.get("fps")
        if efps not in (None, ""):
            try:
                efps = vp.parse_fps(efps)
            except vp.PresetError:
                raise SpecError("成片输出规格不对") from None
        out.append({"name": name, "short_side": short, "codec": codec, "bit_depth": bd, "hdr": hdr, "rate": r,
                    "audio_kbps": ak, "fps": efps or None})
        domains.add(vc.domain_of(bd, hdr))
    if len(domains) != 1:
        raise SpecError("同一次成片的几路输出，位深和 HDR 要一致")
    return out, domains.pop()


def _even(x: float) -> int:
    return max(2, int(round(x / 2)) * 2)


def _fit_in(ratio: Fraction, cw: int, ch: int) -> tuple[int, int]:
    """画面比例放进外框（加黑边用）：比外框宽 → 左右顶满；比外框窄 → 上下顶满。"""
    if ratio >= Fraction(cw, ch):
        return cw, min(ch, _even(cw / float(ratio)))
    return min(cw, _even(ch * float(ratio))), ch


def _sizes(ratio: Fraction, short: int, matte: dict[str, Any] | None) -> tuple[int, int, int, int]:
    """档位短边 → (画面宽, 画面高, 外框宽, 外框高)。不加黑边时外框 = 画面。"""
    if matte:
        cw, ch = vp.frame_size(vp.ratio_of(matte["container"]) or Fraction(16, 9), short)
        w, h = _fit_in(ratio, cw, ch)
        return w, h, cw, ch
    w, h = vp.frame_size(ratio, short)
    return w, h, w, h


def resolve_fps(shots: Any) -> str:
    """「跟随原片」成片前先按素材算出帧率键（内容中心据此给每个平台按自己的帧率范围各出一版、另出成片原版）。
    与 render 里「跟随原片」同一口径：每段视频按实测帧率贴预设 / 整数 / 1001 制式、按镜头时长加权取多数（不套平台下限）。"""
    rates: list[tuple[float, float]] = []
    for i, sh in enumerate(shots if isinstance(shots, list) else []):
        if not isinstance(sh, dict) or sh.get("kind") != "video":
            continue
        path = _abs_file(sh.get("path"), f"第 {i + 1} 个镜头的素材")
        info = _probe_video(path, _sniff_video(path, sh.get("demuxer")))
        if info.get("fps"):
            dur = min(MAX_SHOT_SEC, max(MIN_SHOT_SEC, _num(sh.get("dur", 3.0), f"第 {i + 1} 个镜头的时长")))
            rates.append((float(info["fps"]), dur))
    return vp.auto_fps(rates, mode="source")


def _plan(spec: dict[str, Any]) -> _Plan:
    if not isinstance(spec, dict):
        raise SpecError("规格必须是对象")
    warnings: list[str] = []
    short = spec.get("short_side") or DEFAULT_SHORT_SIDE
    if isinstance(short, bool) or not isinstance(short, int) or not (120 <= short <= 2160) or short % 2:
        raise SpecError("short_side 必须是 120~2160 之间的偶数")
    lang = spec.get("lang") or "zh"
    if lang not in ("zh", "en", "ms"):
        lang = "zh"
    quality = "draft" if spec.get("quality") == "draft" else "final"
    encoder_pref = "auto" if spec.get("encoder") == "auto" else "cpu"
    encodes, domain = _parse_encodes(spec.get("encodes"))

    an_raw = spec.get("anamorphic")
    anam = 1.0
    if an_raw not in (None, "", 1, 1.0):
        f = _num(an_raw, "变形倍率")
        hit = next((k for k in vp.ANAMORPHIC if abs(k - f) < 0.005), None)
        if hit is None:
            raise SpecError("变形倍率不在可选范围内")
        anam = hit
    conform_mode = spec.get("conform") if spec.get("conform") in vp.CONFORM else "auto"

    shots = spec.get("shots")
    if not isinstance(shots, list) or not shots:
        raise SpecError("至少要有一个镜头")
    if len(shots) > MAX_SHOTS:
        raise SpecError(f"镜头最多 {MAX_SHOTS} 个")

    # 第一遍：逐镜头读规格 + 看素材（成片帧率 / 跟随原片的画幅都要先知道素材）
    raws: list[dict[str, Any]] = []
    for i, sh in enumerate(shots):
        if not isinstance(sh, dict):
            raise SpecError(f"第 {i + 1} 个镜头格式不对")
        kind = sh.get("kind")
        if kind not in ("image", "video"):
            raise SpecError(f"第 {i + 1} 个镜头的类型只能是 image 或 video")
        path = _abs_file(sh.get("path"), f"第 {i + 1} 个镜头的素材")
        dur = _num(sh.get("dur", 3.0), f"第 {i + 1} 个镜头的时长")
        dur = min(MAX_SHOT_SEC, max(MIN_SHOT_SEC, dur))
        focus = sh.get("focus") or [0.5, 0.5]
        if (not isinstance(focus, list | tuple) or len(focus) != 2
                or any(isinstance(v, bool) or not isinstance(v, int | float) for v in focus)):
            raise SpecError(f"第 {i + 1} 个镜头的 focus 必须是 [x, y]")
        motion = sh.get("motion") or "in"
        if motion not in ("in", "out", "none"):
            motion = "in"
        r: dict[str, Any] = {"i": i, "kind": kind, "path": path, "dur": dur, "motion": motion,
                             "focus": (min(1.0, max(0.0, float(focus[0]))), min(1.0, max(0.0, float(focus[1])))),
                             "cap": _clean_text(sh.get("caption"), MAX_CAPTION_CHARS) or None}
        raw_lines = sh.get("lines")
        if raw_lines is not None and not isinstance(raw_lines, list):
            raise SpecError(f"第 {i + 1} 个镜头格式不对")
        r["lines"] = [x for x in (_clean_text(v, MAX_CAPTION_CHARS) for v in raw_lines or []) if x] or None
        tr = sh.get("transition") or "dissolve"
        if tr not in TRANSITIONS:
            raise SpecError(f"第 {i + 1} 个镜头格式不对")
        r["trans"] = tr
        rot = sh.get("rotate") or 0
        if isinstance(rot, bool) or rot not in (0, 90, 180, 270):
            raise SpecError(f"第 {i + 1} 个镜头的旋转只能是 90/180/270 度")
        r["rotate"] = int(rot)
        sp = sh.get("speed")
        r["speed"] = None if sp in (None, "") else min(MAX_SPEED, max(MIN_SPEED, _num(sp, f"第 {i + 1} 个镜头的速度")))
        dq = sh.get("desqueeze")
        r["desq"] = None if dq in (None, "", 1, 1.0) else _opt_num(dq, f"第 {i + 1} 个镜头的去挤压倍率", 1.0, 4.0)
        r["conform"] = bool(sh.get("conform"))
        col = sh.get("color")                     # 素材识别 / 人工选择：hlg / pq = HDR 素材；sdr = 不做色调映射
        r["color"] = col if col in ("hlg", "pq", "sdr") else None
        lut = sh.get("lut")
        r["lut"] = None
        if lut:
            lp = _abs_file(lut, f"第 {i + 1} 个镜头的 LUT")
            if lp.suffix.lower() != ".cube" or not _SAFE_PATH.match(str(lp)):
                raise SpecError("LUT 文件不对，请重新上传 .cube 文件")
            r["lut"] = lp
        lg = sh.get("log")
        r["log"] = str(lg) if isinstance(lg, str) and vlog.space_of(lg) else None
        r["needs_render"] = sh.get("engine") == "render"
        if kind == "video":
            r["demuxer"] = _sniff_video(path, sh.get("demuxer"))
            r["info"] = _probe_video(path, r["demuxer"])
            r["start"] = _num(sh.get("start", sh.get("in", 0)) or 0, f"第 {i + 1} 个镜头的入点")
            w, h = r["info"]["w"], r["info"]["h"]
        else:
            w, h = _image_size(path)
        if r["rotate"] in (90, 270):
            w, h = h, w
        r["w"], r["h"] = w, h
        raws.append(r)

    # 帧率
    fraw = spec.get("fps")
    fraw = 30 if fraw in (None, "", 0) else fraw
    try:
        fmin = float(_opt_num(spec.get("fps_min"), "最低帧率", 0, 60) or 0)
        if fraw in vp.FPS_MODES:
            rates = [(float(r["info"]["fps"]), r["dur"]) for r in raws if r["kind"] == "video" and r["info"].get("fps")]
            fps_key = vp.auto_fps(rates, mode=str(fraw), fps_min=fmin)
        else:
            fps_key = vp.parse_fps(fraw)
    except vp.PresetError:   # 内容中心存规格时已按同一规则说过人话（自定义帧率的写法 / 范围）；这里兜底一句
        raise SpecError("帧率不在可选范围内") from None
    fps = vp.fps_fraction(fps_key)
    for e in encodes:        # 每一路自己的帧率（平台上限 / 下限：整除降帧或每帧重复·见 video_presets.fit_fps）；没给 = 成片帧率
        e["fps_f"] = vp.fps_fraction(e["fps"]) if e.get("fps") else fps

    def squeeze_of(r: dict[str, Any]) -> float:
        if r["kind"] != "video":
            return 1.0
        if r["desq"]:
            return float(r["desq"])
        sar = r["info"].get("sar")
        if sar:
            return sar[0] / sar[1]
        return anam

    # 画幅
    aspect = spec.get("aspect") or "9:16"
    if aspect == "source":
        first = next((r for r in raws if r["kind"] == "video"), raws[0])
        k = squeeze_of(first) if spec.get("source_desqueeze") else (
            (first["info"]["sar"][0] / first["info"]["sar"][1]) if first["kind"] == "video" and first["info"].get("sar")
            else 1.0)
        aspect = vp.snap_aspect(first["w"] * k / first["h"])
    ratio = vp.ratio_of(aspect)
    if ratio is None:
        raise SpecError("画幅不在可选范围内")
    matte = None
    m = spec.get("matte")
    if isinstance(m, dict) and m.get("container"):
        if m["container"] not in vp.MATTE_CONTAINERS:
            raise SpecError("加黑边的外框只能是 16:9 或 9:16")
        matte = {"container": str(m["container"])}
    fw, fh, cw, ch = _sizes(ratio, short, matte)
    if matte:
        matte.update({"w": cw, "h": ch})
    for e in encodes:      # 每一路：画面 / 外框尺寸（不超过合成尺寸·只缩不放）
        s = min(int(e["short_side"] or short), short)
        e["w"], e["h"], e["cw"], e["ch"] = _sizes(ratio, s, matte) if s < short else (fw, fh, cw, ch)

    if any(r["needs_render"] for r in raws if r["kind"] == "video") and _engine() != "remote":
        raise SpecError(MSG_NEEDS_RENDER)
    lk = spec.get("log_look")
    log_look = str(lk) if lk in vlog.LOOKS else vlog.look()

    xf = 2 * round(XFADE_SEC * fps / 2)
    half = xf // 2
    segs: list[_Seg] = []
    for r in raws:
        seg = _Seg(index=r["i"], kind=r["kind"], path=r["path"], dur=max(1, round(r["dur"] * fps)),
                   focus=r["focus"], motion=r["motion"], caption=r["cap"], rotate=r["rotate"], lut=r["lut"],
                   lines=r["lines"], trans=r["trans"])
        seg.src_w, seg.src_h = r["w"], r["h"]
        if r["kind"] == "video":
            info = r["info"]
            seg.demuxer = r["demuxer"]
            seg.src_dur = info["dur"]
            seg.sar, seg.transfer, seg.color_space = info["sar"], info["transfer"], info["color_space"]
            seg.src_fps, seg.src_bits = info.get("fps"), int(info.get("bits") or 8)
            seg.primaries, seg.color_range = str(info.get("primaries") or ""), str(info.get("range") or "")
            if r["color"] == "sdr":
                seg.transfer = ""                  # 人工选了「普通 / 不调色」：即使文件标了 HDR 也不做色调映射
            elif r["color"] in ("hlg", "pq"):
                seg.transfer = {"hlg": "arib-std-b67", "pq": "smpte2084"}[r["color"]]   # 文件没标但识别 / 人工说是 HDR
            if r["desq"]:
                seg.sar, seg.squeeze = None, float(r["desq"])
            elif not seg.sar:
                seg.squeeze = anam
            sp = r["speed"]
            if sp is None:
                sp = 1.0
                src_fps = float(seg.src_fps or 0)
                if conform_mode != "off" and (r["conform"] or conform_mode == "all") and src_fps >= 1.9 * float(fps):
                    sp = max(MIN_SPEED, float(fps) / src_fps)
            seg.speed = float(sp)
            seg.src_frames = int(info["dur"] * fps / seg.speed) if info["dur"] else None
            seg.start_frame = max(0, round(r["start"] * fps / seg.speed))
            seg.log, seg.log_look, seg.needs_render = r["log"], log_look, bool(r["needs_render"])
        segs.append(seg)

    ec = spec.get("end_card")
    end_card = None
    if isinstance(ec, dict):
        title = _clean_text(ec.get("title"), 40)
        sub = _clean_text(ec.get("subtitle"), 80)
        if title or sub:
            ed = _num(ec.get("dur", END_CARD_SEC), "片尾时长")
            ed = min(6.0, max(1.5, ed))
            end_card = {"title": title, "subtitle": sub, "dur": ed}
            segs.append(_Seg(index=len(segs), kind="end_card", path=None, dur=round(ed * fps),
                             motion="none"))

    cur = 0
    for seg in segs:
        seg.rec_in, seg.rec_out = cur, cur + seg.dur
        cur += seg.dur
    dips: list[tuple[int, int]] = []
    fb = max(1, round(FADE_BLACK_SEC * fps))
    for a, b in zip(segs, segs[1:], strict=False):
        if b.trans == "dissolve":             # 默认：居中在切点上的交叉溶解（两边各多用半个溶解长度的素材）
            a.tail = xf - half
            b.head = half
        elif b.trans == "fade_black":         # 黑场过渡：不重叠，切点前后各淡一次（不超过两边镜头的一半）
            dips.append((b.rec_in, max(1, min(fb, a.dur // 2, b.dur // 2))))
        # cut 硬切：不重叠、不淡
    nfr = cur
    if nfr / fps > MAX_TOTAL_SEC:
        raise SpecError(f"成片总长不能超过 {int(MAX_TOTAL_SEC)} 秒")

    for seg in segs:
        if seg.kind != "video":
            continue
        seg_len = seg.length
        if seg.src_frames is not None:
            if seg.src_frames >= seg_len:
                seg.start_frame = min(seg.start_frame, seg.src_frames - seg_len)
            else:
                seg.start_frame = 0
                warnings.append(f"第 {seg.index + 1} 个镜头的视频比镜头短，末尾用最后一帧定格补齐")

    caps: list[_Cap] = []
    raw_caps = spec.get("captions")
    if isinstance(raw_caps, list) and raw_caps:
        for c in raw_caps[:MAX_CAPTIONS]:
            if not isinstance(c, dict):
                continue
            text = _clean_text(c.get("text"), MAX_CAPTION_CHARS)
            if not text:
                continue
            s = round(_num(c.get("start", 0), "字幕开始时间") * fps)
            e = round(_num(c.get("end", 0), "字幕结束时间") * fps)
            s, e = max(0, s), min(nfr, e)
            if e - s >= max(3, round(0.3 * fps)):
                caps.append(_Cap(s, e, text))
    else:
        lead_first, lead, trail = round(0.35 * fps), round(0.12 * fps), round(0.12 * fps)
        gap = max(1, round(CAPTION_LINE_GAP_SEC * fps))
        for seg in segs:
            texts = seg.lines or ([seg.caption] if seg.caption else [])
            if seg.kind == "end_card" or not texts:
                continue
            s = seg.rec_in + (lead_first if seg.rec_in == 0 else lead)
            e = seg.rec_out - trail
            k = len(texts)        # 一行 = 整个镜头（与以前逐帧相同）；几行 = 按镜头时长平分、依次出现
            for j, tx in enumerate(texts):
                a = s + (e - s) * j // k
                b = s + (e - s) * (j + 1) // k - (gap if j < k - 1 else 0)
                if b - a >= max(3, round(0.3 * fps)):
                    caps.append(_Cap(a, b, tx))
    caps.sort(key=lambda c: c.start)
    for a, b in zip(caps, caps[1:], strict=False):
        if a.end > b.start:
            a.end = b.start
    caps = [c for c in caps if c.end - c.start >= 2]

    music = spec.get("music", "soft_keys")
    music_path = None
    music_demuxer = None
    if music is None or music == "none" or music is False:
        music_kind = "none"
    elif music == "soft_keys":
        music_kind = "soft_keys"
    else:
        music_kind = "file"
        music_path = _abs_file(music, "音乐文件")
        music_demuxer = _sniff_audio(music_path, spec.get("music_demuxer"))

    title = _clean_text(spec.get("title"), 60)
    if not title and end_card:
        title = end_card["title"]
    if not title and caps:
        title = caps[0].text
    return _Plan(fw=fw, fh=fh, fps=fps, aspect=aspect, lang=lang, quality=quality, xf=xf, segs=segs,
                 nfr=nfr, caps=caps, music_kind=music_kind, music_path=music_path,
                 music_demuxer=music_demuxer, end_card=end_card, title=title, warnings=warnings,
                 fps_key=fps_key, domain=domain, encodes=encodes, matte=matte, encoder_pref=encoder_pref,
                 dips=dips)


# ---------------------------------------------------------------- 画面来源
class _PhotoSource:
    """照片缓推：浮点取景窗 + 2× 超采样。frame(k) 线程安全（纯函数），可以并行算。"""

    def __init__(self, seg: _Seg, fw: int, fh: int, fps: int | Fraction = 30, domain: str = "sdr8") -> None:
        self.seg, self.fw, self.fh, self.fps, self.domain = seg, fw, fh, fps, domain
        self._im: Image.Image | None = None
        self._lock = threading.Lock()
        self._geo: tuple[float, float, float, float, float, float, float, float] | None = None
        # 先按原图尺寸算出运动参数（写进时间线），真正加载在 load() 里做
        self.motion_info = self._geometry(seg.src_w, seg.src_h, store=False)

    def _geometry(self, iw: int, ih: int, store: bool) -> dict[str, Any]:
        fw, fh = self.fw, self.fh
        r = fw / fh
        if iw / ih > r:
            h0, w0 = float(ih), ih * r
        else:
            w0, h0 = float(iw), iw / r
        fx, fy = self.seg.focus[0] * iw, self.seg.focus[1] * ih
        seg_len = max(1, self.seg.length)
        # 每秒约推近 2.8%、最多 12%：慢而看得出在动
        zoom = 1.0 + min(0.12, 0.028 * (seg_len / self.fps)) if self.seg.motion != "none" else 1.0

        def clamp_c(cx: float, cy: float, w: float, h: float) -> tuple[float, float]:
            return (min(max(cx, w / 2), iw - w / 2), min(max(cy, h / 2), ih - h / 2))

        wide_c = clamp_c(iw / 2 + (fx - iw / 2) * 0.55, ih / 2 + (fy - ih / 2) * 0.55, w0, h0)
        tight_w, tight_h = w0 / zoom, h0 / zoom
        tight_c = clamp_c(fx, fy, tight_w, tight_h)
        if self.seg.motion == "none":
            a = b = (clamp_c(fx, fy, w0, h0), w0)
        elif self.seg.motion == "out":
            a, b = (tight_c, tight_w), (wide_c, w0)
        else:
            a, b = (wide_c, w0), (tight_c, tight_w)
        (cax, cay), wa = a
        (cbx, cby), wb = b
        if store:
            self._geo = (cax, cay, wa, cbx, cby, wb, iw, ih)

        def nbox(cx: float, cy: float, w: float) -> list[float]:
            h = w / r
            return [round((cx - w / 2) / iw, 5), round((cy - h / 2) / ih, 5),
                    round((cx + w / 2) / iw, 5), round((cy + h / 2) / ih, 5)]

        typ = {"in": "push_in", "out": "pull_out", "none": "static"}[self.seg.motion]
        return {"type": typ, "zoom_from": round(w0 / wa, 4), "zoom_to": round(w0 / wb, 4),
                "box_from": nbox(cax, cay, wa), "box_to": nbox(cbx, cby, wb),
                "easing": "half_linear_half_sine", "supersample": SUPERSAMPLE}

    def load(self) -> None:
        with self._lock:
            if self._im is not None:
                return
            seg = self.seg
            ow, oh = seg.src_w, seg.src_h
            r = self.fw / self.fh
            w0 = oh * r if ow / oh > r else float(ow)
            scale = min(1.0, SUPERSAMPLE * self.fw / w0)
            need = (max(1, math.ceil(ow * scale)), max(1, math.ceil(oh * scale)))
            assert seg.path is not None
            im = _open_image(seg.path, need)
            if scale < 1.0 and (im.width > need[0] * 1.02 or im.height > need[1] * 1.02):
                im = im.resize(need, Image.LANCZOS, reducing_gap=3.0)
            self._geometry(im.width, im.height, store=True)
            self._im = im

    def frame(self, k: int) -> np.ndarray:
        if self._im is None:
            self.load()
        assert self._im is not None
        out = self._im.resize((self.fw, self.fh), Image.BICUBIC, box=self.box(k))
        return vc.sdr8_to(np.asarray(out), self.domain)

    def box(self, k: int) -> tuple[float, float, float, float]:
        """第 k 帧的取景窗（预缩后源图坐标·浮点）。"""
        if self._geo is None:
            self.load()
        assert self._geo is not None
        cax, cay, wa, cbx, cby, wb, iw, ih = self._geo
        seg_len = max(1, self.seg.length)
        p = _ease(k / (seg_len - 1)) if seg_len > 1 else 0.0
        r = self.fw / self.fh
        if abs(wa - wb) < 1e-6:
            w = wa
            cx, cy = cax + (cbx - cax) * p, cay + (cby - cay) * p
        else:
            w = wa * (wb / wa) ** p             # 等比缩放：每帧放大的比例一样（匀速感）
            ax = (cbx * wa - cax * wb) / (wa - wb)   # 不动点（两个取景窗的位似中心）
            ay = (cby * wa - cay * wb) / (wa - wb)
            cx, cy = ax + (cax - ax) * (w / wa), ay + (cay - ay) * (w / wa)
        w = min(w, float(iw), ih * r)        # 预缩后的图可能比取景窗小一两个像素（取整）→ 取景窗不许超出图
        h = w / r
        x0 = max(0.0, min(max(cx - w / 2, 0.0), iw - w))
        y0 = max(0.0, min(max(cy - h / 2, 0.0), ih - h))
        return (x0, y0, x0 + w, y0 + h)

    def close(self) -> None:
        with self._lock:
            self._im = None


class _VideoSource:
    """视频：ffmpeg 解码时完成统一帧率/放大填满/按 focus 裁切；读线程按顺序把帧放进小队列。"""

    def __init__(self, seg: _Seg, fw: int, fh: int, fps: int | Fraction, tmp: Path, domain: str = "sdr8") -> None:
        self.seg, self.fw, self.fh, self.fps, self.tmp, self.domain = seg, fw, fh, fps, tmp, domain
        self.q: queue.Queue[Any] = queue.Queue(maxsize=8)
        self.proc: subprocess.Popen[bytes] | None = None
        self.thread: threading.Thread | None = None
        self._next = 0
        self._last: np.ndarray | None = None
        self._stop = threading.Event()
        self._err_path = tmp / f"dec_{seg.index:02d}.log"

    @property
    def _src_hdr(self) -> str | None:
        """素材本身的 HDR 传递特性（hlg / pq）；套了 LUT / 已用 OCIO 还原的 Log 素材按 SDR 处理。"""
        if self.seg.lut is not None or (self.seg.log and self.seg.log_on):
            return None
        return _HDR_TRC.get(self.seg.transfer)

    def pre_chain(self, deep: bool, out_hdr: bool) -> list[str]:
        """解码后、缩放前的处理：慢放 → Log 套 LUT / HDR 转 SDR → 去挤压 → 旋转（工程包的慢放素材也用这一段）。"""
        seg = self.seg
        chain: list[str] = []
        if abs(seg.speed - 1.0) > 1e-6:
            chain.append(f"setpts=(PTS-STARTPTS)/{seg.speed:.6f}")
        if seg.lut is not None:
            # Log 素材套用户自己的 .cube（在 RGB 里套；矩阵按素材标记，没标记按 BT.709）
            m = "bt2020" if seg.color_space.startswith("bt2020") else "bt709"
            rng = ":in_range=full" if seg.color_range in ("pc", "jpeg") else ""
            chain += [f"scale=in_color_matrix={m}{rng}", "format=gbrp16le",
                      f"lut3d=file={seg.lut}:interp=tetrahedral"]
        elif seg.log and seg.log_on:
            # Log → Rec.709 用渲染容器里 OCIO 2.6 内置变换（不分发 LUT·观感见 video_log）
            chain += vlog.ocio_chain(seg.log, seg.color_space or "bt709", seg.log_look) or []
        elif self._src_hdr and not out_hdr and "zscale" in _ffmpeg_filters() and "tonemap" in _ffmpeg_filters():
            base = _HDR_CHAIN_DEEP if deep else _HDR_CHAIN
            tin = seg.transfer
            # 输入输出都写明（文件没标 HDR 但识别 / 人工说是 HDR 时，zscale 不写全会报 no path between colorspaces）
            src = f"zscale=tin={tin}:pin=bt2020:min=bt2020nc:rin=tv:t=linear:p=bt2020:m=gbr:npl=100"
            chain.append(base.replace("zscale=t=linear:npl=100", src, 1))
        if seg.sar:
            chain.append("scale=trunc(iw*sar/2)*2:ih,setsar=1")
        elif seg.squeeze > 1.001:
            chain.append(f"scale=trunc(iw*{seg.squeeze:.4f}/2)*2:ih,setsar=1")
        chain += {90: ["transpose=1"], 180: ["hflip", "vflip"], 270: ["transpose=2"]}.get(seg.rotate, [])
        return chain

    def _filters(self) -> str:
        seg, fw, fh = self.seg, self.fw, self.fh
        deep, out_hdr = vc.is_deep(self.domain), self.domain in ("hlg", "pq")
        chain = self.pre_chain(deep, out_hdr)
        chain.append(f"fps={self.fps}")         # 可变帧率素材在这里转成恒定帧率（有理数帧率原样：30000/1001）
        if out_hdr and self._src_hdr:
            cm = ":in_color_matrix=bt2020"       # HDR 进 HDR：只做 YUV→RGB，传递特性不动（换 HLG/PQ 在 numpy 里做）
        else:
            cm = ":in_color_matrix=bt709" if (not seg.color_space or seg.color_space == "unknown") \
                and min(seg.src_w, seg.src_h) >= 720 else ""
        chain.append(f"scale={fw}:{fh}:force_original_aspect_ratio=increase:flags=lanczos{cm}")
        fx, fy = seg.focus
        chain.append(f"crop={fw}:{fh}:(iw-{fw})*{fx:.4f}:(ih-{fh})*{fy:.4f}")
        chain.append("setsar=1")
        chain.append("format=rgb48le" if deep else "format=rgb24")
        pad = float(seg.length / Fraction(self.fps)) + 1
        chain.append(f"tpad=stop_mode=clone:stop_duration={pad:.3f}")
        return ",".join(chain)

    def _convert(self, arr: np.ndarray) -> np.ndarray:
        """解码出来的 16 位 RGB → 合成域（HDR 输出时：SDR 素材按 BT.2408 放进去 / HLG↔PQ 互换）。"""
        if self.domain in ("sdr8", "sdr16"):
            return arr
        src = self._src_hdr
        return vc.hdr16_convert(arr, src, self.domain) if src else vc.sdr16_to(arr, self.domain)

    def start(self) -> None:
        if self.proc is not None:
            return
        seg = self.seg
        ss = seg.start_frame * seg.speed / float(self.fps)      # 素材里的秒（慢放镜头：慢放前的秒）
        cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
               "-threads", str(_threads()), "-filter_threads", str(_threads())]
        if ss > 0:
            cmd += ["-ss", f"{ss:.4f}"]
        assert seg.path is not None and seg.demuxer is not None
        cmd += ["-f", seg.demuxer, "-i", str(seg.path), "-map", "0:v:0", "-an", "-sn", "-dn",
                "-vf", self._filters(), "-frames:v", str(seg.length),
                "-f", "rawvideo", "-pix_fmt", "rgb48le" if vc.is_deep(self.domain) else "rgb24", "pipe:1"]
        self._errf = open(self._err_path, "wb")  # noqa: SIM115
        self.proc = _popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=self._errf)
        self.thread = threading.Thread(target=self._reader, name=f"vdec{seg.index}", daemon=True)
        self.thread.start()

    def _reader(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        deep = vc.is_deep(self.domain)
        n = self.fw * self.fh * 3 * (2 if deep else 1)
        got = 0
        try:
            while got < self.seg.length and not self._stop.is_set():
                buf = bytearray(n)
                view = memoryview(buf)
                filled = 0
                while filled < n:
                    r = self.proc.stdout.readinto(view[filled:])
                    if not r:
                        break
                    filled += r
                if filled < n:
                    break
                if deep:
                    self._put(self._convert(np.frombuffer(buf, dtype="<u2").reshape(self.fh, self.fw, 3)))
                else:
                    self._put(np.frombuffer(buf, dtype=np.uint8).reshape(self.fh, self.fw, 3))
                got += 1
            self._put(None if got else RenderError("视频素材解码失败", self._stderr_tail()))
        except Exception as e:  # noqa: BLE001
            self._put(RenderError("视频素材解码失败", repr(e)))

    def _put(self, item: Any) -> None:
        while not self._stop.is_set():
            try:
                self.q.put(item, timeout=0.5)
                return
            except queue.Full:
                continue

    def _stderr_tail(self) -> str:
        try:
            return self._err_path.read_bytes().decode("utf-8", "replace")[-600:]
        except OSError:
            return ""

    def frame(self, k: int) -> np.ndarray:
        if self.proc is None:
            self.start()
        if k != self._next:
            raise RenderError("内部错误：视频帧顺序错乱", f"want {self._next} got {k}")
        self._next += 1
        waited = 0.0
        while True:      # 分段等：每 0.5 秒看一次 stop（被叫停时不在这里干等两分钟）
            try:
                item = self.q.get(timeout=_POLL_S)
                break
            except queue.Empty as e:
                _check_stop()
                waited += _POLL_S
                if waited >= 120:
                    raise RenderError("视频素材解码超时", self._stderr_tail()) from e
        if isinstance(item, Exception):
            raise item
        if item is None:                 # 素材比预期短（tpad 理论上兜住了）→ 定格最后一帧
            if self._last is None:
                raise RenderError("视频素材解码失败", self._stderr_tail())
            self.q.put(None)
            return self._last
        self._last = item
        return item

    def close(self) -> None:
        self._stop.set()
        if self.proc is not None:
            try:
                if self.proc.stdout:
                    self.proc.stdout.close()
            except OSError:
                pass
            if self.proc.poll() is None:
                self.proc.kill()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
            try:
                self._errf.close()
            except Exception:  # noqa: BLE001
                pass
        while True:
            try:
                self.q.get_nowait()
            except queue.Empty:
                break


class _EndCardSource:
    """片尾卡：深色渐变底 + 细字品牌名 + 一道细线 + 一句标语，居中；文字晚 0.1 秒淡入。"""

    def __init__(self, seg: _Seg, plan: _Plan, ts: _TextSetter) -> None:
        self.seg = seg
        fw, fh, base = plan.fw, plan.fh, min(plan.fw, plan.fh)
        y = np.linspace(0, 1, fh, dtype=np.float32)[:, None]
        x = np.linspace(-1, 1, fw, dtype=np.float32)[None, :]
        yy = np.linspace(-1, 1, fh, dtype=np.float32)[:, None] * (fh / max(fw, fh))
        glow = np.exp(-(x * x * (fw / max(fw, fh)) ** 2 + yy * yy) * 2.2) * 7.0
        lum = 17.0 - 7.0 * y + glow
        bg = np.stack([lum, lum, lum * 1.06 + 1.0], axis=-1)
        # 暗部渐变只跨几个色阶，直接取整会出一圈圈色带 → 加一层静态的细微抖动（不随帧变，不是颗粒感）
        rng = np.random.default_rng(1018)
        bg += (rng.random(bg.shape[:2], dtype=np.float32) - rng.random(bg.shape[:2], dtype=np.float32)
               )[..., None] * 0.6
        dom = getattr(plan, "domain", "sdr8")
        bg8 = np.clip(bg + 0.5, 0, 255).astype(np.uint8)
        self.bg = (np.clip(bg / 255.0 * 65535.0 + 0.5, 0, 65535).astype(np.uint16) if dom == "sdr16"
                   else vc.sdr8_to(bg8, dom))
        ec = plan.end_card or {}
        title, sub = ec.get("title") or "", ec.get("subtitle") or ""
        layer = Image.new("RGBA", (fw, fh), (0, 0, 0, 0))
        blocks: list[tuple[Image.Image, tuple[int, int, int], float]] = []
        cjk_title = any(_is_cjk(c) for c in title)
        if title:
            px = max(8, round(base * 0.066))
            maxw = fw * 0.80
            lines = _wrap(title, maxw, lambda s, _p=px: ts.width(s, _p, 0.10 if cjk_title else 0.06))
            blocks.append((ts.mask(lines[:2], px, weight="light",
                                   tracking=0.10 if cjk_title else 0.06, line_gap=1.25),
                           (246, 246, 248), 1.0))
        if sub:
            px2 = max(7, round(base * 0.031))
            lines2 = _wrap(sub, fw * 0.78, lambda s, _p=px2: ts.width(s, _p, 0.04))
            blocks.append((ts.mask(lines2[:3], px2, weight="regular", tracking=0.04, line_gap=1.45),
                           (178, 178, 186), 1.0))
        gap = round(base * 0.045)
        rule_h = max(1, round(base * 0.0016))
        rule_w = round(base * 0.075)
        total_h = sum(b[0].height for b in blocks) + (2 * gap + rule_h if len(blocks) == 2 else 0)
        cy = round(fh * 0.47 - total_h / 2)
        for i, (mask, color, _) in enumerate(blocks):
            solid = Image.new("RGBA", mask.size, (*color, 255))
            solid.putalpha(mask)
            layer.alpha_composite(solid, ((fw - mask.width) // 2, cy))
            cy += mask.height
            if i == 0 and len(blocks) == 2:
                cy += gap
                ImageDraw.Draw(layer).rectangle(
                    ((fw - rule_w) // 2, cy, (fw - rule_w) // 2 + rule_w - 1, cy + rule_h - 1),
                    fill=(255, 255, 255, 70))
                cy += rule_h + gap
        bbox = layer.getbbox()
        self.overlay = None
        if bbox:
            pad = 2
            bx0, by0 = max(0, bbox[0] - pad), max(0, bbox[1] - pad)
            bx1, by1 = min(fw, bbox[2] + pad), min(fh, bbox[3] + pad)
            crop = layer.crop((bx0, by0, bx1, by1))
            self.overlay = _Overlay.from_rgba(crop, bx0, by0, fw, fh, dom)
            ov8 = _Overlay.from_rgba(crop, bx0, by0, fw, fh)
            ov8.apply(bg8, 1.0)
        self.full8 = bg8                       # 8 位 SDR 版（片尾卡 PNG / 工程包用）
        full = self.bg.copy()
        if self.overlay:
            self.overlay.apply(full, 1.0)
        self.full = full
        self.fps = plan.fps

    def image(self) -> Image.Image:
        return Image.fromarray(self.full8)

    def frame(self, k: int) -> np.ndarray:
        # 片尾段内 k=0 是溶解开始；文字在切点后 0.1 秒开始、0.6 秒内淡入
        t_rel = float((k - self.seg.head) / Fraction(self.fps)) - 0.10
        a = _smooth(t_rel / 0.6)
        if a >= 1.0 or self.overlay is None:
            return self.full
        if a <= 0:
            return self.bg
        out = self.bg.copy()
        self.overlay.apply(out, a)
        return out

    def close(self) -> None:
        pass


# ---------------------------------------------------------------- 配乐：soft_keys 程序合成
_PROG = ((0, (0, 4, 7)), (7, (0, 4, 7)), (9, (0, 3, 7)), (5, (0, 4, 7)))   # I V vi IV（大调）
_KEY_PC = 2                                                               # D 大调


def _chord(deg: int) -> tuple[int, list[int]]:
    off, ints = _PROG[deg % len(_PROG)]
    root = (_KEY_PC + off) % 12
    return root, [(root + i) % 12 for i in ints]


def _near(pc: int, target: float, lo: int, hi: int) -> int:
    cands = [m for m in range(lo, hi + 1) if m % 12 == pc]
    return min(cands, key=lambda m: (abs(m - target), m))


def _arrange(onsets: list[float], total: float) -> list[tuple[float, int, float, float]]:
    """编排：每个切点一个和弦（低音 + 主旋律音 + 内声部轻轻琶音），段内再落几个更轻的分解和弦音。
    返回 (时间秒, MIDI 音高, 力度 0~1, 起音秒)。切点上的主音与低音严格落在切点采样上。"""
    ev: list[tuple[float, int, float, float]] = []
    mel_prev: int | None = None
    n = len(onsets)
    for j, t in enumerate(onsets):
        last = j == n - 1 and n > 1
        deg = 0 if last else j % 4
        root, pcs = _chord(deg)
        bass = _near(root, 47, 40, 52)          # 低音落在 E2~E3：手机外放也听得到、不发闷
        inner = sorted(_near(pc, 62, 55, 69) for pc in pcs)
        cands = [m for m in range(69, 84) if m % 12 in pcs]
        if mel_prev is None:
            mel = min(cands, key=lambda m: abs(m - 76))
        else:
            others = [m for m in cands if m != mel_prev] or cands
            mel = min(others, key=lambda m: (abs(m - mel_prev), -m))
        mel_prev = mel
        ev.append((t, bass, 0.24, 0.010))
        ev.append((t, mel, 0.52, 0.004))
        for q, m in enumerate(inner):
            ev.append((t + 0.024 * q, m, 0.16 - 0.01 * q, 0.012))
        seg_end = onsets[j + 1] if j + 1 < n else total
        seg_sec = seg_end - t
        if j + 1 < n:
            arp = sorted({_near(pc, 71, 64, 79) for pc in pcs})
            pattern = (1, 2, 0, 2, 1, 0)
            m_cnt = int(seg_sec / 0.95) if seg_sec >= 1.9 else 0
            for q in range(1, m_cnt + 1):
                tq = t + seg_sec * q / (m_cnt + 1)
                if seg_end - tq < 0.35:
                    continue
                ev.append((tq, arp[pattern[(q - 1) % len(pattern)] % len(arp)],
                           0.19 - 0.025 * ((q - 1) % 2), 0.010))
        elif seg_sec > 1.6:
            ev.append((t + 0.9, _near(pcs[2], 86, 79, 91), 0.10, 0.008))
    return ev


@lru_cache(maxsize=96)
def _note(midi: int, vel: float, attack: float) -> np.ndarray:
    """一个柔和琴音（加法合成）：10 个以内的谐波（略带钢琴弦的非谐性）、高次谐波衰减更快、
    开头有一点「绽放」再转入长衰减，另叠一组微失谐的同音增加温暖感，音头带一点极短的钟感泛音；
    力度越小越暗。全部是数学公式算出来的波形，不读任何采样/音色文件。"""
    f0 = 440.0 * 2 ** ((midi - 69) / 12)
    t0 = float(np.clip(2.4 * (220.0 / f0) ** 0.5, 0.6, 4.0))
    dur = min(6.0, 3.2 * t0 + 0.3)
    n = int(dur * SR)
    t = np.arange(n, dtype=np.float64) / SR
    rng = np.random.default_rng(midi * 7919 + 1018)
    y = np.zeros(n, dtype=np.float64)
    bright = 0.50 + 0.35 * vel
    bloom = 0.6 + 0.4 * np.exp(-t / 0.12)
    for k in range(1, 11):
        fk = k * f0 * math.sqrt(1 + 0.0002 * k * k)
        ak = k ** -1.2 * bright ** (k - 1)
        if fk > 8000 or ak < 1e-3:
            break
        env = np.exp(-t / (t0 / (1 + 0.6 * (k - 1)))) * bloom
        w = 2 * math.pi * fk
        y += ak * env * (np.sin(w * t + rng.uniform(0, 2 * math.pi))
                         + 0.28 * np.sin(w * 1.0011 * t + rng.uniform(0, 2 * math.pi)))
    if 7 * f0 < 8000:   # 起音时一点很短的「钟感」高泛音（电钢琴音色的特征），几十毫秒就散，让音头清楚不发闷
        y += (0.03 + 0.06 * vel) * np.exp(-t / 0.05) * np.sin(2 * math.pi * 7.0 * f0 * t
                                                             + rng.uniform(0, 2 * math.pi))
    na = max(1, int(attack * SR))
    y[:na] *= 0.5 - 0.5 * np.cos(np.pi * np.arange(na) / na)
    nr = int(0.03 * SR)
    y[-nr:] *= np.linspace(1.0, 0.0, nr)
    peak = float(np.max(np.abs(y))) or 1.0
    out = (y * (vel / peak)).astype(np.float32)
    out.setflags(write=False)
    return out


def _reverb_ir() -> np.ndarray:
    rt60 = 1.9
    seg_len = int(SR * rt60 * 1.1)
    t = np.arange(seg_len) / SR
    rng = np.random.default_rng(20261018)
    ir = rng.standard_normal((seg_len, 2)) * np.exp(-6.9078 * t / rt60)[:, None]
    nfft = 1 << (seg_len - 1).bit_length()
    f = np.fft.rfftfreq(nfft, 1 / SR)
    lp = 1 / np.sqrt(1 + (f / 4200.0) ** 4)
    ir = np.fft.irfft(np.fft.rfft(ir, nfft, axis=0) * lp[:, None], nfft, axis=0)[:seg_len]
    pre = int(0.014 * SR)
    ir = np.concatenate([np.zeros((pre, 2)), ir])
    for d, g, c in ((0.007, 0.45, 0), (0.011, 0.40, 1), (0.019, 0.30, 0), (0.026, 0.28, 1),
                    (0.037, 0.20, 0), (0.044, 0.18, 1)):
        ir[int(d * SR), c] += g * float(np.max(np.abs(ir)))
    ir /= np.sqrt(np.sum(ir ** 2, axis=0, keepdims=True))
    return ir


def _compress(y: np.ndarray, thr_db: float = -18.0, ratio: float = 2.2,
              att: float = 0.004, rel: float = 0.25) -> np.ndarray:
    """轻压缩：把稀疏琴音的峰均比压到 loudnorm 线性模式够得着的范围（不改起音时刻）。"""
    blk = 64
    n = len(y)
    nb = (n + blk - 1) // blk
    pk = np.zeros(nb * blk, dtype=np.float32)
    pk[:n] = np.max(np.abs(y), axis=1)
    lvl = 20 * np.log10(pk.reshape(nb, blk).max(axis=1) + 1e-9)
    a_att, a_rel = math.exp(-blk / (att * SR)), math.exp(-blk / (rel * SR))
    env = np.empty(nb, dtype=np.float64)
    e = -120.0
    for i in range(nb):
        x = float(lvl[i])
        c = a_att if x > e else a_rel
        e = c * e + (1 - c) * x
        env[i] = e
    gdb = -np.maximum(env - thr_db, 0) * (1 - 1 / ratio)
    g = np.interp(np.arange(n), np.arange(nb) * blk + blk / 2, 10 ** (gdb / 20))
    return y * g[:, None].astype(np.float32)


def _synth_soft_keys(onsets: list[float], total: float) -> np.ndarray:
    n = int(round(total * SR))
    out = np.zeros((n, 2), dtype=np.float32)
    for t, midi, vel, att in _arrange(onsets, total):
        i0 = int(round(t * SR))
        if i0 >= n:
            continue
        note = _note(midi, round(vel, 3), att)
        seg = note[: n - i0]
        pan = float(np.clip((midi - 64) / 40.0, -0.45, 0.45))
        gl, gr = math.cos((pan + 1) * math.pi / 4), math.sin((pan + 1) * math.pi / 4)
        out[i0:i0 + len(seg), 0] += seg * gl
        out[i0:i0 + len(seg), 1] += seg * gr
    # 柔化高频 + 轻混响（一次 FFT 往返同时做）
    ir = _reverb_ir()
    nfft = 1 << (n + len(ir) - 1).bit_length()
    f = np.fft.rfftfreq(nfft, 1 / SR)
    # 柔化高频（9kHz 起缓降）+ 切掉 60Hz 以下的闷响（手机外放本就放不出，只会吃掉响度余量）
    lp = 1 / np.sqrt(1 + (f / 9000.0) ** 4) / np.sqrt(1 + (60.0 / np.maximum(f, 1.0)) ** 4)
    y = np.empty_like(out)
    for c in (0, 1):
        sig_f = np.fft.rfft(out[:, c].astype(np.float64), nfft)
        ir_f = np.fft.rfft(ir[:, c], nfft)
        y[:, c] = np.fft.irfft(sig_f * lp * (1.0 + 0.24 * ir_f), nfft)[:n].astype(np.float32)
    peak = float(np.max(np.abs(y))) or 1.0
    y = _compress(y / peak)
    nf = min(n, int(1.2 * SR))
    if nf > 0:
        y[-nf:] *= (0.5 + 0.5 * np.cos(np.linspace(0, np.pi, nf, dtype=np.float32)))[:, None]
    peak = float(np.max(np.abs(y))) or 1.0
    return y * (10 ** (-3 / 20) / peak)


def _wav_write(path: Path, y: np.ndarray) -> None:
    pcm = np.clip(np.round(y * 32767.0), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(pcm.tobytes())


def _wav_read(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        ch, sw = w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if sw != 2:
        raise RenderError("音频处理失败", f"unexpected sample width {sw}")
    a = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    return a.reshape(-1, ch)


def _loudnorm(src: Path, dst: Path, n_samples: int) -> float | None:
    """ffmpeg loudnorm 两遍法：先量、再按实测值线性增益到 -16 LUFS（够不着线性才会自动转动态）。
    返回成品的综合响度（LUFS）。结果长度按采样数精确对齐成片。"""
    flt = f"loudnorm=I={LOUDNESS_TARGET}:TP={TRUE_PEAK}:LRA=11"
    p1 = _run(["ffmpeg", "-nostdin", "-hide_banner", "-i", str(src), "-af",
               flt + ":print_format=json", "-f", "null", "-"], 300, "配乐响度测量")
    m = _last_json(p1.stderr.decode("utf-8", "replace"))
    out_i: float | None = None
    if not m or not _finite(m.get("input_i")):
        _wav_write(dst, np.zeros((n_samples, 2), dtype=np.float32))   # 全静音：量不出来 → 静音轨（16 位）
        return None
    flt2 = (f"{flt}:measured_I={m['input_i']}:measured_TP={m['input_tp']}"
            f":measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}"
            f":offset={m['target_offset']}:linear=true:print_format=json")
    tmp = dst.with_suffix(".ln.wav")
    p2 = _run(["ffmpeg", "-nostdin", "-hide_banner", "-y", "-i", str(src), "-af",
               flt2 + f",aresample={SR}", "-ar", str(SR), "-ac", "2", "-c:a", "pcm_s16le",
               str(tmp)], 300, "配乐响度标准化")
    m2 = _last_json(p2.stderr.decode("utf-8", "replace"))
    if m2 and _finite(m2.get("output_i")):
        out_i = round(float(m2["output_i"]), 2)
    y = _wav_read(tmp)
    if len(y) >= n_samples:
        y = y[:n_samples]
    else:
        y = np.concatenate([y, np.zeros((n_samples - len(y), y.shape[1]), dtype=np.float32)])
    _wav_write(dst, y)
    tmp.unlink(missing_ok=True)
    return out_i


def _peak_normalize_f32(path: Path) -> None:
    """32 位浮点 WAV（_prepare_audio 自己写的）峰值超过 -0.2 dBFS → 整体线性降到 -0.2 dBFS。非有限值（NaN/Inf）按 0。
    loudnorm 的 measured_I 只收 -99～0：超 0 dBFS 的素材直接进去会报错。"""
    data = path.read_bytes()
    pos = 12
    while pos + 8 <= len(data):
        cid, size = data[pos:pos + 4], int.from_bytes(data[pos + 4:pos + 8], "little")
        if cid == b"data":
            start, end = pos + 8, min(len(data), pos + 8 + size)
            a = np.nan_to_num(np.frombuffer(data[start:end], dtype="<f4"), nan=0.0, posinf=0.0, neginf=0.0)
            peak = float(np.max(np.abs(a))) if a.size else 0.0
            lim = 10 ** (-0.2 / 20)
            if peak > lim:
                path.write_bytes(data[:start] + (a * (lim / peak)).astype("<f4").tobytes() + data[end:])
            return
        pos += 8 + size + (size & 1)


def _finite(v: Any) -> bool:
    try:
        return math.isfinite(float(v))
    except (TypeError, ValueError):
        return False


def _last_json(text: str) -> dict[str, Any] | None:
    found = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", text)
    if not found:
        return None
    try:
        return json.loads(found[-1])
    except ValueError:
        return None


def _prepare_audio(plan: _Plan, tmp: Path) -> tuple[Path, float | None]:
    fr = Fraction(plan.fps)
    total = float(plan.nfr / fr)
    n = int(plan.nfr * SR / fr)                 # 有理数帧率（29.97）下每帧不是整数个采样：向下取整
    dst = tmp / OUTPUT_NAMES["music"]
    if plan.music_kind == "none":
        _wav_write(dst, np.zeros((n, 2), dtype=np.float32))
        return dst, None
    raw = tmp / "music_raw.wav"
    if plan.music_kind == "soft_keys":
        _wav_write(raw, _synth_soft_keys([float(f / fr) for f in plan.onsets], total))
    else:
        assert plan.music_path is not None and plan.music_demuxer is not None
        fo = min(1.5, total / 3)
        _run(["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
              "-f", plan.music_demuxer, "-i", str(plan.music_path), "-map", "0:a:0", "-vn",
              "-t", f"{total:.4f}",
              "-af", f"aresample={SR},afade=t=in:st=0:d=0.3,apad=whole_dur={total:.4f},"
                     f"afade=t=out:st={max(0.0, total - fo):.4f}:d={fo:.4f}",
              # 先存 32 位浮点（32bit 浮点录音 / 超过 0 dBFS 的素材不在这里削波），响度标准化之后才转 16 位定点
              "-ar", str(SR), "-ac", "2", "-c:a", "pcm_f32le", str(raw)], 300, "读取音乐文件")
    if plan.music_kind == "file":
        _peak_normalize_f32(raw)      # 32bit 浮点录音峰值可以超过 0 dBFS：先整体降到 -0.2 dBFS（不削波），再做响度标准化
    lufs = _loudnorm(raw, dst, n)
    raw.unlink(missing_ok=True)
    return dst, lufs


# ---------------------------------------------------------------- 封面
def _score_frame(fr: np.ndarray) -> float:
    """信息量打分：亮度熵 + 边缘密度 + 色彩丰富度 − 过暗过亮惩罚。"""
    s = fr[::4, ::4].astype(np.float32)
    y = 0.299 * s[..., 0] + 0.587 * s[..., 1] + 0.114 * s[..., 2]
    hist = np.histogram(y, bins=64, range=(0, 255))[0].astype(np.float64)
    p = hist / max(1.0, hist.sum())
    ent = float(-(p[p > 0] * np.log2(p[p > 0])).sum())            # 0~6
    edge = float(np.abs(np.diff(y, axis=0)).mean() + np.abs(np.diff(y, axis=1)).mean()) / 255
    rg, yb = s[..., 0] - s[..., 1], 0.5 * (s[..., 0] + s[..., 1]) - s[..., 2]
    color = float(np.sqrt(rg.std() ** 2 + yb.std() ** 2) + 0.3 * np.sqrt(rg.mean() ** 2 + yb.mean() ** 2))
    expo = abs(float(y.mean()) / 255 - 0.48)
    return ent + 18 * edge + color / 40 - 4 * expo


def _make_cover(cands: list[tuple[int, np.ndarray]], plan: _Plan, ts: _TextSetter) -> Image.Image:
    fw, fh = plan.fw, plan.fh
    if not cands:
        return Image.new("RGB", (fw, fh), (16, 16, 18))
    scores = [(_score_frame(fr) + (0.25 if i == 0 else 0.0), i, fr) for i, (_, fr) in enumerate(cands)]
    best = max(scores, key=lambda s: (s[0], -s[1]))[2]
    im = Image.fromarray(best).convert("RGBA")
    title = plan.title
    if title:
        base = min(fw, fh)
        px0 = max(10, round(base * 0.076))
        lines: list[str] = []
        px = px0
        for scale in (1.0, 0.9, 0.8, 0.7):
            px = max(10, round(px0 * scale))
            lines = _wrap(title, fw * 0.82, lambda s, _p=px: ts.width(s, _p))
            if len(lines) <= 3:
                break
        lines = lines[:3]
        if any(ts.has_drawable(line) for line in lines):
            # 下半部柔和压暗，标题落在平台 UI 区以上
            ramp = np.clip((np.linspace(0, 1, fh, dtype=np.float32) - 0.40) / 0.60, 0, 1) ** 1.4 * 0.62
            scrim = Image.fromarray((np.repeat(ramp[:, None], fw, axis=1) * 255).astype(np.uint8), "L")
            dark = Image.new("RGBA", (fw, fh), (0, 0, 0, 255))
            dark.putalpha(scrim)
            im = Image.alpha_composite(im, dark)
            mask = ts.mask(lines, px, weight="bold", line_gap=1.22)
            x = (fw - mask.width) // 2
            bottom = round(fh * (1 - SAFE_BOTTOM.get(_layout(plan.aspect), 0.1)) - fh * 0.03)
            y = max(round(fh * 0.05), bottom - mask.height)
            sh = Image.new("L", (fw, fh), 0)
            sh.paste(mask, (x, y + max(1, round(px * 0.05))))
            sh = sh.filter(ImageFilter.GaussianBlur(max(0.8, px * 0.10)))
            shadow = Image.new("RGBA", (fw, fh), (0, 0, 0, 0))
            shadow.putalpha(sh.point(lambda v: round(v * 0.6)))
            im = Image.alpha_composite(im, shadow)
            txt = Image.new("RGBA", (fw, fh), (255, 255, 255, 0))
            a = Image.new("L", (fw, fh), 0)
            a.paste(mask, (x, y))
            txt.putalpha(a)
            im = Image.alpha_composite(im, txt)
    return im.convert("RGB")


# ---------------------------------------------------------------- 合成主循环
_LEGACY_ENC: dict[str, Any] = {"name": "e0", "short_side": None, "codec": "h264", "bit_depth": 8, "hdr": "sdr",
                               "rate": None, "audio_kbps": 192}
_AAC_PRIMING = 1024       # ffmpeg 自带 AAC 编码器的预滚样本：不写 edit list 时要先裁掉，否则声音整体晚 21ms（切点卡音会偏）
_TRC_NAME = {"hlg": "arib-std-b67", "pq": "smpte2084"}


class _EncodeFailedError(RenderError):
    """某一路编码器中途失败（硬件编码器会话打满 / 驱动出错等）——硬件的整段改用 CPU 重做。"""

    def __init__(self, encoder: str, detail: str) -> None:
        super().__init__("视频编码失败", detail)
        self.encoder = encoder


def _encoder_cmd(plan: _Plan, audio: Path, out: Path, enc: dict[str, Any] | None = None,
                 encoder: str | None = None) -> list[str]:
    """一路编码的 ffmpeg 命令（合成好的 RGB 帧从管道进）。统一：BT.709 SDR（HDR 时 BT.2020 + HLG/PQ）、4:2:0、
    moov 在前、不写 edit list（Meta / YouTube 官方要求·负的合成时间偏移让首帧仍在 0）、closed GOP（2 秒）。"""
    e = {**_LEGACY_ENC, "w": plan.fw, "h": plan.fh, "cw": plan.fw, "ch": plan.fh, **(enc or {})}
    codec, bd, hdr = str(e["codec"]), int(e["bit_depth"]), str(e["hdr"])
    name = encoder or venc.SOFTWARE[codec]
    fps = Fraction(plan.fps)
    efps = Fraction(e.get("fps_f") or fps)       # 这一路的帧率（平台上限 / 下限换算过的）
    domain = getattr(plan, "domain", "sdr8")
    if hdr == "sdr":
        prim, trc, space, mtx = "bt709", "bt709", "bt709", "bt709"
    else:
        prim, trc, space, mtx = "bt2020", _TRC_NAME[hdr], "bt2020nc", "bt2020"
    vf: list[str] = []
    if efps != fps:
        # 合成按成片帧率逐帧做一次；这一路在编码前换帧率：整除 = 每 k 帧留 1 帧（119.88→59.94），整倍 = 每帧重复 k 次
        # （12→24）——都是逐帧对齐、不插帧，画面与时长不变；先换帧率再缩放（丢掉的帧不白缩放）。
        # round=up：fps 滤镜默认 round=near 在 4 倍降帧时留的是第 1/5/9… 帧（实测），up 才是第 0/4/8… 帧（与原版逐帧对齐）
        vf.append(f"fps={efps.numerator}/{efps.denominator}:round=up")
    if (e["w"], e["h"]) != (plan.fw, plan.fh):
        vf.append(f"scale={e['w']}:{e['h']}:flags=lanczos")
    if (e["cw"], e["ch"]) != (e["w"], e["h"]):
        vf.append(f"pad={e['cw']}:{e['ch']}:(ow-iw)/2:(oh-ih)/2:color=black")      # 宽银幕加黑边进外框
    vf.append(f"scale=out_color_matrix={mtx}:out_range=tv:flags=bicubic+accurate_rnd+full_chroma_int")
    vf.append(f"format={venc.pix_fmt_for(name, bd)}")
    vf.append(f"setparams=range=tv:color_primaries={prim}:color_trc={trc}:colorspace={space}")
    if venc.needs_upload(name):
        vf.append("hwupload")
    return ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
            "-filter_threads", str(_threads()), *venc.hw_global_args(name),
            "-f", "rawvideo", "-pix_fmt", "rgb48le" if vc.is_deep(domain) else "rgb24",
            "-s", f"{plan.fw}x{plan.fh}", "-r", str(fps),
            "-i", "pipe:0", "-f", "wav", "-i", str(audio),
            "-map", "0:v:0", "-map", "1:a:0",
            "-vf", ",".join(vf),
            # 编码线程封顶（内存护栏·见 _threads）；画质优先 + 峰值封顶（video_encoders.codec_args）
            *venc.codec_args(name, codec, bd, hdr, e["rate"] or {"mode": "crf"}, gop=max(1, round(efps * 2)),
                             draft=plan.quality == "draft", threads=_threads()),
            "-colorspace", space, "-color_primaries", prim, "-color_trc", trc, "-color_range", "tv",
            "-af", f"atrim=start_sample={_AAC_PRIMING},asetpts=PTS-STARTPTS",
            "-c:a", "aac", "-b:a", f"{int(e['audio_kbps'])}k", "-ar", str(SR), "-ac", "2",
            "-t", f"{float(plan.nfr / fps):.6f}",
            "-map_metadata", "-1", "-use_editlist", "0", "-movflags", "+faststart+negative_cts_offsets", str(out)]


def _compose(plan: _Plan, ts: _TextSetter, audio: Path, targets: list[tuple[dict[str, Any], Path, str]],
             tmp: Path, progress: Callable[[float], None] | None,
             stop: threading.Event | None = None) -> list[tuple[int, np.ndarray]]:
    """逐帧合成一次，同时喂给 targets 里的每一路编码器（(编码描述, 输出路径, 编码器名)）。返回封面候选帧（8 位 SDR）。"""
    fw, fh, nfr, fps, xf = plan.fw, plan.fh, plan.nfr, plan.fps, plan.xf
    dom = plan.domain
    wide = np.uint32 if plan.deep else np.uint16
    srcs: list[Any] = []
    for seg in plan.segs:
        if seg.kind == "image":
            srcs.append(_PhotoSource(seg, fw, fh, fps, dom))
        elif seg.kind == "video":
            srcs.append(_VideoSource(seg, fw, fh, fps, tmp, dom))
        else:
            srcs.append(_EndCardSource(seg, plan, ts))
    for seg, src in zip(plan.segs, srcs, strict=True):
        if isinstance(src, _PhotoSource):
            seg.motion_info = src.motion_info
        elif seg.kind == "video":
            seg.motion_info = {"type": "crop_fill", "focus": list(seg.focus)}

    overlays: list[tuple[_Cap, _Overlay]] = []
    for cap in plan.caps:
        got = _caption_image(cap.text, ts, fw, fh, plan.aspect, plan.warnings)
        if got:
            img, x, y = got
            overlays.append((cap, _Overlay.from_rgba(img, x, y, fw, fh, dom)))

    def active(f: int) -> list[tuple[int, int, float]]:
        res = []
        for i, seg in enumerate(plan.segs):
            if seg.s <= f < seg.e:
                res.append((i, f - seg.s))
        if len(res) == 1:
            return [(res[0][0], res[0][1], 1.0)]
        (ia, ka), (ib, kb) = res[0], res[1]
        start = plan.segs[ib].s
        w = _smooth((f - start + 0.5) / xf)
        return [(ia, ka, 1.0 - w), (ib, kb, w)]

    plan_frames = [active(f) for f in range(nfr)]
    cand_at: dict[int, int] = {}
    for i, seg in enumerate(plan.segs):
        if seg.kind != "end_card":
            mid = seg.rec_in + seg.dur // 2
            cand_at[mid] = i
    cands: list[tuple[int, np.ndarray]] = []

    workers = max(2, min(6, (os.cpu_count() or 2) - 1))
    pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="kb")
    pending: dict[tuple[int, int], Future[np.ndarray]] = {}
    look = max(8, workers * 2)
    sub_f = 0
    last_frame_of = {i: seg.e - 1 for i, seg in enumerate(plan.segs)}
    encs: list[tuple[subprocess.Popen[bytes], Any, Path, str]] = []
    try:
        for k, (e, out, name) in enumerate(targets):
            err_log = tmp / f"encode_{k}.log"
            errf = open(err_log, "wb")  # noqa: SIM115
            encs.append((_popen(_encoder_cmd(plan, audio, out, e, name), stdin=subprocess.PIPE,
                                stdout=subprocess.DEVNULL, stderr=errf), errf, err_log, name))
    except Exception:
        for proc, errf, _l, _n in encs:
            _kill(proc)
            errf.close()
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    fi_n, fo_n = max(1, round(FADE_IN_SEC * fps)), max(1, round(FADE_OUT_SEC * fps))
    ok = False
    try:
        for f in range(nfr):
            _check_stop(stop)      # 被叫停：下一帧就停，finally 里杀编码器与解码器
            while sub_f < nfr and sub_f <= f + look:
                for i, k, _w in plan_frames[sub_f]:
                    src = srcs[i]
                    if isinstance(src, _PhotoSource) and (i, k) not in pending:
                        pending[(i, k)] = pool.submit(src.frame, k)
                    elif isinstance(src, _VideoSource) and src.proc is None:
                        src.start()
                sub_f += 1
            layers = []
            for i, k, w in plan_frames[f]:
                src = srcs[i]
                fut = pending.pop((i, k), None)
                img = _result(fut, stop) if fut is not None else src.frame(k)
                layers.append((img, w))
            if len(layers) == 1:
                frame = np.array(layers[0][0], copy=True)
            else:
                (a, wa), (b, wb) = layers
                w8 = int(round(wb * 256))
                frame = ((a.astype(wide) * (256 - w8) + b.astype(wide) * w8 + 128) >> 8).astype(a.dtype)
            if f in cand_at:
                cands.append((cand_at[f], vc.to_sdr8(frame, dom) if plan.deep else frame.copy()))
            for cap, ov in overlays:
                if cap.start <= f < cap.end:
                    fn = max(1, min(round(CAPTION_FADE_SEC * fps), (cap.end - cap.start) // 3))
                    t = _smooth(min((f - cap.start + 1) / fn, (cap.end - f) / fn, 1.0))
                    ov.apply(frame, t)
            g = 1.0
            if f < fi_n:
                g = _smooth((f + 1) / (fi_n + 1))
            if f >= nfr - fo_n:
                g = min(g, _smooth((nfr - f - 0.5) / fo_n))
            for c, dn in plan.dips:             # 黑场过渡：切点前淡到黑、切点后从黑淡入
                if c - dn <= f < c:
                    g = min(g, _smooth((c - f - 0.5) / dn))
                elif c <= f < c + dn:
                    g = min(g, _smooth((f - c + 0.5) / dn))
            if g < 1.0:
                frame = ((frame.astype(wide) * int(round(g * 256)) + 128) >> 8).astype(frame.dtype)
            mv = memoryview(np.ascontiguousarray(frame)).cast("B")
            for proc, _errf, err_log, name in encs:
                assert proc.stdin is not None
                try:
                    proc.stdin.write(mv)
                except BrokenPipeError as exc:
                    raise _EncodeFailedError(name, _tail(err_log)) from exc
            for i, k, _w in plan_frames[f]:
                if f == last_frame_of[i]:
                    srcs[i].close()
            if progress and f % 15 == 0:
                try:
                    progress(0.08 + 0.85 * f / nfr)
                except Exception:  # noqa: BLE001
                    pass
        for proc, _errf, _l, _n in encs:
            assert proc.stdin is not None
            proc.stdin.close()
        for proc, _errf, err_log, name in encs:
            waited = 0.0
            while True:
                try:
                    rc = proc.wait(timeout=_POLL_S)
                    break
                except subprocess.TimeoutExpired:
                    _check_stop(stop)
                    waited += _POLL_S
                    if waited >= 600:
                        raise RenderError("视频编码失败", "encoder wait timeout") from None
            if rc != 0:
                raise _EncodeFailedError(name, _tail(err_log))
        ok = True
    finally:
        for fut in pending.values():
            fut.cancel()
        pool.shutdown(wait=True, cancel_futures=True)
        for src in srcs:
            try:
                src.close()
            except Exception:  # noqa: BLE001
                pass
        for proc, errf, _l, _n in encs:
            if not ok and proc.poll() is None:
                proc.kill()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
            errf.close()
    cands.sort(key=lambda c: c[0])
    return cands


def _conform_media(plan: _Plan, seg: _Seg, tmp: Path) -> Path | None:
    """慢放镜头另存一份「已按时间线帧率重排」的素材（整幅不裁·SDR·H.264）：工程包里引用它，剪辑软件里逐帧对得上成片。
    只截这一段（含溶解余量）；失败不影响成片（工程包里退回原素材 + 说明）。"""
    if seg.kind != "video" or abs(seg.speed - 1.0) < 1e-6 or seg.path is None or seg.demuxer is None:
        return None
    vs = _VideoSource(seg, plan.fw, plan.fh, plan.fps, tmp)
    box = max(plan.fw, plan.fh)
    chain = [*vs.pre_chain(False, False), f"fps={plan.fps}",
             f"scale={box}:{box}:force_original_aspect_ratio=decrease:flags=lanczos", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
             "setsar=1", "format=yuv420p",
             f"tpad=stop_mode=clone:stop_duration={float(seg.length / Fraction(plan.fps)) + 1:.3f}"]
    out = tmp / f"conform_{seg.index:02d}.mp4"
    ss = seg.start_frame * seg.speed / float(plan.fps)
    cmd = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-threads", str(_threads())]
    if ss > 0:
        cmd += ["-ss", f"{ss:.4f}"]
    cmd += ["-f", seg.demuxer, "-i", str(seg.path), "-map", "0:v:0", "-an", "-sn", "-dn", "-vf", ",".join(chain),
            "-frames:v", str(seg.length), "-r", str(plan.fps), "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
            "-threads", str(_threads()), "-movflags", "+faststart", str(out)]
    try:
        _run(cmd, 300, "整理慢放素材")
    except RenderError as e:
        if e.detail == "stopped":
            raise
        log.warning("conform media failed: %s", e.detail[:200])
        return None
    return out if out.is_file() else None


def _result(fut: Future[np.ndarray], stop: threading.Event | None) -> np.ndarray:
    """等照片帧（线程池里算）：分段等，被叫停就不等了。"""
    waited = 0.0
    while True:
        try:
            return fut.result(timeout=_POLL_S)
        except TimeoutError:
            _check_stop(stop)
            waited += _POLL_S
            if waited >= 300:
                raise RenderError("视频生成失败，请稍后重试", "photo frame timeout") from None


def _tail(p: Path) -> str:
    try:
        return p.read_bytes().decode("utf-8", "replace")[-800:]
    except OSError:
        return ""


def _probe_output(path: Path) -> dict[str, Any]:
    p = _run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
             60, "检查成片")
    return json.loads(p.stdout.decode("utf-8", "replace") or "{}")


def _out_info(info: dict[str, Any], path: Path, encoder: str) -> dict[str, Any]:
    """成片文件的实际规格（ffprobe 回读·写进成片记录给界面和发布适配器看）。"""
    v = next((s for s in info.get("streams") or [] if s.get("codec_type") == "video"), {})
    fmt = info.get("format") or {}
    pf = str(v.get("pix_fmt") or "")
    try:
        br = int(fmt.get("bit_rate") or 0)
    except (TypeError, ValueError):
        br = 0
    out = {"w": int(v.get("width") or 0), "h": int(v.get("height") or 0), "fps": str(v.get("r_frame_rate") or ""),
           "codec": str(v.get("codec_name") or ""), "profile": str(v.get("profile") or ""), "pix_fmt": pf,
           "bit_depth": 10 if "10" in pf else 8, "color_transfer": str(v.get("color_transfer") or ""),
           "color_primaries": str(v.get("color_primaries") or ""), "bit_rate": br,
           "size": path.stat().st_size if path.is_file() else 0, "encoder": encoder,
           "encoder_family": venc.family_of(encoder)}
    if _engine() == "remote":
        out["engine"] = "render"      # 渲染容器出的片（本机引擎不加这一项：成片记录与以前逐字节相同）
    return out


# ---------------------------------------------------------------- 时间线
def _build_timeline(plan: _Plan, outputs: dict[str, Path], audio_lufs: float | None,
                    end_card_png: Path | None) -> dict[str, Any]:
    """时间线（给工程包导出 + 存档）。帧号一律是成片帧率下的整数帧；区间都是左闭右开。

    {
      "schema": "content_center.timeline/1", "name", "fps", "width", "height", "aspect", "lang",
      "duration_frames", "duration", "start_timecode": "00:00:00:00",
      "transition": {"type": "cross_dissolve", "frames": T, "align": "center"},
      "fade_in_frames", "fade_out_frames",
      "clips": [   # 视频轨 V1，按成片顺序；最后一段可能是片尾卡（kind=end_card，源=片尾卡 PNG）
        {"index", "name", "kind": "image"|"video"|"end_card", "source": 绝对路径,
         "source_width", "source_height", "source_duration"(视频秒/否则 None), "source_frames"(视频/None),
         "source_in_frame", "source_out_frame",      # 切点到切点这段在源里的帧区间（静帧从 head 起算）
         "handle_head_frames", "handle_tail_frames",  # 溶解向切点前/后多用的源帧
         "record_in_frame", "record_out_frame", "record_in", "record_out",   # 成片里切点到切点
         "transition_in": {"type": "fade_from_black"|"cross_dissolve", "frames"} | None,
         "transition_out": {"type": "cross_dissolve"|"fade_to_black", "frames"} | None,
         "focus": [x, y], "motion": {...} | None, "caption": str | None}
      ],
      "captions": [{"index", "start_frame", "end_frame", "start", "end", "text"}],   # 与 SRT/烧录一致
      "audio": {"kind": "soft_keys"|"file"|"none", "path": 成品 WAV 绝对路径, "source": 用户音频|None,
                "onset_frames": [...], "onsets": [...], "loudness_lufs": float|None},
      "end_card": {"title", "subtitle", "image": PNG 绝对路径} | None,
      "outputs": {"mp4", "srt", "cover"}, "warnings": [...]
    }
    fps 是整数（30）或三位小数（29.97），精确值看 "rate": [分子, 分母]（[30000, 1001]）；慢放镜头带 "speed"（0.25 = 4
    倍慢放）且 source 指向另存的已重排素材（与成片逐帧对齐·"original_source" = 原素材）；加黑边进外框的带 "matte":
    {"container", "width", "height"}；"color": {"domain", "hdr"}。
    """
    fps, xf = plan.fps, plan.xf
    fr = Fraction(fps)

    def sec(frames: int) -> float:
        return round(float(frames / fr), 6)

    clips = []
    dip_at = dict(plan.dips)

    def _t_in(i: int) -> dict[str, Any]:
        """进第 i 段的转场（逐切点可选·溶解以外的不产生重叠·工程包里按硬切导出）。"""
        tr = plan.segs[i].trans
        if tr == "cut":
            return {"type": "cut", "frames": 0}
        if tr == "fade_black":
            return {"type": "fade_from_black", "frames": dip_at.get(plan.segs[i].rec_in, 0)}
        return {"type": "cross_dissolve", "frames": xf}

    def _t_out(i: int) -> dict[str, Any]:
        nxt = _t_in(i + 1)
        return {"type": "fade_to_black", "frames": nxt["frames"]} if nxt["type"] == "fade_from_black" else nxt

    for idx, seg in enumerate(plan.segs):
        first, last = idx == 0, idx == len(plan.segs) - 1
        if seg.kind == "video":
            src_in = seg.start_frame + seg.head
        else:
            src_in = seg.head
        extra: dict[str, Any] = {}
        if seg.kind == "end_card":
            source = str(end_card_png) if end_card_png else None
            name = OUTPUT_NAMES["end_card"]
            sw, sh = plan.fw, plan.fh
        else:
            assert seg.path is not None
            source, name, sw, sh = str(seg.path), seg.path.name, seg.src_w, seg.src_h
        src_dur, src_frames = (seg.src_dur, seg.src_frames) if seg.kind == "video" else (None, None)
        if seg.kind == "video" and abs(seg.speed - 1.0) > 1e-6:
            extra["speed"] = round(seg.speed, 6)
            if seg.conformed is not None:
                extra["original_source"] = source
                source, src_in = str(seg.conformed), seg.head
                src_frames, src_dur = seg.length, sec(seg.length)
        if seg.kind == "video" and seg.lut is None and seg.log and seg.log_on:
            # 这段在成片里用 OCIO 做过 Log 还原（工程包里原素材仍是 Log·剪辑软件里要自己套同样的变换）；没还原的镜头不加这一项（时
            # 间线与以前逐字节相同）
            extra["log_restore"] = {"via": "ocio", "from": vlog.space_of(seg.log), "look": seg.log_look,
                                    "config": vlog.OCIO_CONFIG}
        clips.append({
            "index": idx, "name": name, "kind": seg.kind, "source": source,
            "source_width": sw, "source_height": sh,
            "source_duration": src_dur,
            "source_frames": src_frames,
            "source_in_frame": src_in, "source_out_frame": src_in + seg.dur,
            "handle_head_frames": seg.head, "handle_tail_frames": seg.tail,
            "record_in_frame": seg.rec_in, "record_out_frame": seg.rec_out,
            "record_in": sec(seg.rec_in), "record_out": sec(seg.rec_out),
            "transition_in": ({"type": "fade_from_black", "frames": round(FADE_IN_SEC * fps)} if first
                              else _t_in(idx)),
            "transition_out": ({"type": "fade_to_black", "frames": round(FADE_OUT_SEC * fps)} if last
                               else _t_out(idx)),
            "focus": list(seg.focus), "motion": seg.motion_info,
            "caption": "\n".join(seg.lines) if seg.lines else seg.caption, **extra,
        })
    caps = [{"index": i + 1, "start_frame": c.start, "end_frame": c.end,
             "start": sec(c.start), "end": sec(c.end), "text": c.text}
            for i, c in enumerate(plan.caps)]
    out: dict[str, Any] = {
        "schema": "content_center.timeline/1",
        "name": plan.title or "short_video",
        "fps": fr.numerator if fr.denominator == 1 else round(float(fr), 3),
        "rate": list(vp.fps_parts(fr)), "fps_label": getattr(plan, "fps_key", str(fps)),
        "width": plan.fw, "height": plan.fh, "aspect": plan.aspect, "lang": plan.lang,
        "duration_frames": plan.nfr, "duration": sec(plan.nfr),
        "start_timecode": START_TIMECODE,
        "transition": {"type": "cross_dissolve", "frames": xf, "align": "center"},
        "fade_in_frames": round(FADE_IN_SEC * fps), "fade_out_frames": round(FADE_OUT_SEC * fps),
        "clips": clips,
        "captions": caps,
        "audio": {"kind": plan.music_kind, "path": str(outputs["music"]),
                  "source": str(plan.music_path) if plan.music_path else None,
                  "onset_frames": plan.onsets if plan.music_kind == "soft_keys" else [],
                  "onsets": ([sec(f) for f in plan.onsets]
                             if plan.music_kind == "soft_keys" else []),
                  "loudness_lufs": audio_lufs, "sample_rate": SR},
        "end_card": ({"title": plan.end_card["title"], "subtitle": plan.end_card["subtitle"],
                      "image": str(end_card_png) if end_card_png else None}
                     if plan.end_card else None),
        "outputs": {k: str(outputs[k]) for k in ("mp4", "srt", "cover")},
        "warnings": list(plan.warnings),
        "color": {"domain": plan.domain, "hdr": plan.hdr},
    }
    if plan.matte:
        out["matte"] = {"container": plan.matte["container"], "width": plan.matte["w"], "height": plan.matte["h"]}
    return out


# ---------------------------------------------------------------- 入口
def render(spec: dict[str, Any], workdir: str | os.PathLike[str], *,
           progress: Callable[[float], None] | None = None,
           stop: threading.Event | None = None) -> dict[str, Any]:
    """成片。阻塞执行（30 秒竖版 1080×1920 在 CPU 上约几十秒）；同进程串行排队。

    产物写进 workdir（不存在会建）：video.mp4 / subtitles.srt / cover.jpg / music.wav /
    end_card.png（有片尾卡时）/ timeline.json。先写临时目录、全部成功才替换旧产物（重渲失败不毁旧成片）。
    规格问题抛 SpecError（人话），处理失败抛 RenderError（.detail 有技术细节）。
    stop 置位 → 尽快停下（排队等名额时、逐帧编码时、等 ffmpeg 小活时都看它），杀掉子进程，抛 RenderError。
    """
    while not _RENDER_SLOT.acquire(timeout=_POLL_S):   # 排队等名额时被叫停也立刻退出
        _check_stop(stop)
    prev = getattr(_TL, "stop", None)
    prev_engine = _engine()
    _TL.stop = stop
    try:
        _check_stop(stop)
        # 第一步：渲染容器在就整条成片的 ffmpeg 都在容器里跑（编码器探测 / 选路也按容器）；不在 = 本机（以前的路）
        _TL.engine = _pick_engine()
        with venc.using(_TL.engine):
            return _render(spec, workdir, progress, stop)
    except (SpecError, RenderError):
        raise
    except Exception as e:  # noqa: BLE001 其余意外统一成 RenderError（人话 + 技术细节分开）
        log.exception("short_video render failed")
        raise RenderError("视频生成失败，请稍后重试", repr(e)) from e
    finally:
        _TL.stop = prev
        _TL.engine = prev_engine
        _RENDER_SLOT.release()


_W_REMOTE_LOST = "渲染服务中途断开，已自动改用本机重做"
# 后半：Log 自动还原 / 只有渲染容器能解的素材
MSG_NEEDS_RENDER = "有素材要用视频引擎增强版才能处理，增强版现在不在，请稍后再试或请管理员检查"
MSG_RENDER_LOST_NEEDED = "视频引擎增强版中途断开，这条视频里有只有增强版能处理的素材，请稍后重新成片"
MSG_RENDER_NO_ENCODER = "视频引擎增强版缺少这一路需要的编码器，这条视频里有只有增强版能处理的素材，请联系服务商"
_W_LOG_LOCAL = "有 Log 素材这次没有自动还原（视频引擎增强版不在），颜色会偏灰；可以上传相机厂商的 LUT"


def _log_gate(plan: _Plan) -> None:
    """这次成片要还原的 Log 镜头（有色彩键、没套用户 LUT）真还原不还原：渲染容器在且它的 ffmpeg 有 ocio 滤镜 → 还原；
    否则原样出（与以前一样）+ 一句警告。成片中途改本机（_go_local）时再判一次。"""
    want = [s for s in plan.segs if s.kind == "video" and s.log and s.lut is None]
    if not want:
        return
    ok = False
    if _engine() == "remote":
        try:
            ok = rr.has_filter("ocio")
        except Exception:  # noqa: BLE001 问不到 = 按没有
            ok = False
    for s in want:
        s.log_on = ok
    if not ok and _W_LOG_LOCAL not in plan.warnings:
        plan.warnings.append(_W_LOG_LOCAL)


def _compose_rr(plan: _Plan, ts: _TextSetter, audio: Path, targets: list[tuple[dict[str, Any], Path, str]],
                tmp: Path, progress: Callable[[float], None] | None, stop: threading.Event | None,
                t0: float) -> list[tuple[int, np.ndarray]]:
    """_compose + 渲染容器中途断开的兜底：这次成片开始（t0）之后连接断过 → 切回本机、按本机重新选编码器、整段重做一次。
    本机引擎下与直接调 _compose 完全相同。targets 原地改成本机实际用的编码器（后面回读 / 记录用）。"""
    try:
        return _compose(plan, ts, audio, targets, tmp, progress, stop)
    except (_EncodeFailedError, RenderError):
        if _engine() != "remote" or (stop is not None and stop.is_set()) or not rr.check_lost(t0):
            raise           # 本机引擎 / 被叫停 / 代理还在（真失败）→ 原样抛
    log.warning("render container lost mid-render, redoing locally")
    if any(s.needs_render for s in plan.segs):
        raise RenderError(MSG_RENDER_LOST_NEEDED, "render container lost; segment needs render engine")
    _go_local(plan, targets)
    if _W_REMOTE_LOST not in plan.warnings:
        plan.warnings.append(_W_REMOTE_LOST)
    return _compose(plan, ts, audio, targets, tmp, progress, stop)


def _go_local(plan: _Plan, targets: list[tuple[dict[str, Any], Path, str]]) -> None:
    """这次成片改回本机：之后的进程本机起、编码器按本机重新选（与 _render 里第一次选路同一条规则），targets 原地改。"""
    _TL.engine = "local"
    venc.set_engine("local")
    _log_gate(plan)
    targets[:] = [(e, p, venc.select(e["codec"], e["bit_depth"],
                                     prefer=plan.encoder_pref if min(int(e["w"]), int(e["h"])) >= 160 else "cpu"))
                  for e, p, _n in targets]


def _render(spec: dict[str, Any], workdir: str | os.PathLike[str],
            progress: Callable[[float], None] | None,
            stop: threading.Event | None = None) -> dict[str, Any]:
    t_start = time.monotonic()
    _need_tools()
    wd = Path(workdir).resolve()
    wd.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".render_", dir=wd))

    def tick(v: float) -> None:
        if progress:
            try:
                progress(min(1.0, max(0.0, v)))
            except Exception:  # noqa: BLE001
                pass

    try:
        tick(0.0)
        plan = _plan(spec)
        _log_gate(plan)
        chain = _font_chain()
        texts = [c.text for c in plan.caps] + [plan.title]
        if plan.end_card:
            texts += [plan.end_card["title"], plan.end_card["subtitle"]]
        if any(_is_cjk(ch) for s in texts for ch in s) and not chain.has_cjk():
            raise RenderError("服务器缺少中文字体，暂时不能生成带中文字幕的视频", "no CJK font")
        ts = _TextSetter(chain, plan.lang)
        tick(0.03)
        audio, lufs = _prepare_audio(plan, tmp)
        tick(0.08)
        mp4_tmp = tmp / OUTPUT_NAMES["mp4"]
        _check_stop(stop)
        targets = []
        for i, e in enumerate(plan.encodes):
            # 硬件编码器有最小画面（NVENC H.264 宽 ≥145）：小于 160 的测试档 / 缩略档直接 CPU，省一次失败重来
            pref = plan.encoder_pref if min(int(e["w"]), int(e["h"])) >= 160 else "cpu"
            enc_name = venc.select(e["codec"], e["bit_depth"], prefer=pref)
            targets.append((e, mp4_tmp if i == 0 else tmp / f"video_{e['name']}.mp4", enc_name))
        if _engine() == "remote" and not all(venc.engine_supports(n) for _e, _p, n in targets):
            # 渲染容器里没有这一路要的编码器（lgpl 档没有 x264/x265、这台机器又没有试编通过的硬件编码）→ 整条改本机
            log.info("render container lacks a chosen encoder, rendering locally")
            if any(s.needs_render for s in plan.segs):      # 素材只有渲染容器能解、编码又只能本机做 → 说人话
                raise RenderError(MSG_RENDER_NO_ENCODER, "render container lacks encoder; segment needs render engine")
            _go_local(plan, targets)
        try:
            cands = _compose_rr(plan, ts, audio, targets, tmp, progress, stop, t_start)
        except _EncodeFailedError as ef:
            hw = [n for _e, _p, n in targets if venc.is_hw(n)]
            if not hw:
                raise
            for n in hw:                     # 硬件编码中途失败：记下、整段改用 CPU 重做（会话打满 / 驱动出错都走这里）
                venc.mark_failed(n, ef.detail)
            log.warning("hw encode failed (%s), retry on CPU: %s", ",".join(hw), ef.detail[:200])
            targets = [(e, p, venc.SOFTWARE[e["codec"]]) for e, p, _n in targets]
            if _engine() == "remote" and not all(venc.engine_supports(n) for _e, _p, n in targets):
                if any(s.needs_render for s in plan.segs):
                    raise RenderError(MSG_RENDER_NO_ENCODER, "render container lacks encoder; segment needs render engine")
                _TL.engine = "local"         # 渲染容器（lgpl 档）没有 CPU 的 H.264/HEVC 编码器 → CPU 重做放本机
                venc.set_engine("local")
                _log_gate(plan)              # 改本机 = 没有 ocio 滤镜 → Log 原样出 + 警告
            plan.warnings.append("硬件编码没有成功，已自动改用 CPU 编码")
            cands = _compose_rr(plan, ts, audio, targets, tmp, progress, stop, t_start)
        for seg in plan.segs:                # 慢放镜头另存已重排的素材（工程包用·失败不影响成片）
            _check_stop(stop)
            seg.conformed = _conform_media(plan, seg, tmp)
        end_card_tmp = None
        for seg in plan.segs:
            if seg.kind == "end_card":
                end_card_tmp = tmp / OUTPUT_NAMES["end_card"]
                _EndCardSource(seg, plan, ts).image().save(end_card_tmp, "PNG", optimize=True)
        cover_tmp = tmp / OUTPUT_NAMES["cover"]
        cover_im = _make_cover(cands, plan, ts)
        try:
            cover_im.save(cover_tmp, "JPEG", quality=92, optimize=True, subsampling=0)
        except OSError:     # 高熵画面（噪点 / 细纹理）时 Pillow 的 optimize 缓冲不够 →「broken data stream」：不优化再存一次
            cover_im.save(cover_tmp, "JPEG", quality=92, subsampling=0)
        srt_tmp = tmp / OUTPUT_NAMES["srt"]
        srt_tmp.write_text(format_srt([{"start": plan.secs(c.start), "end": plan.secs(c.end),
                                        "text": c.text} for c in plan.caps]), encoding="utf-8")
        infos: dict[str, dict[str, Any]] = {}
        total = plan.secs(plan.nfr)
        for e, path, enc_name in targets:
            info = _probe_output(path)
            dur = float((info.get("format") or {}).get("duration") or 0)
            if abs(dur - total) > 2.5 / float(plan.fps):
                plan.warnings.append(f"成片时长 {dur:.2f}s 与计划 {total:.2f}s 有出入")
            infos[e["name"]] = _out_info(info, path, enc_name)
        tick(0.97)
        # 全部成功 → 替换到 workdir
        final: dict[str, Path] = {}
        for key in ("mp4", "srt", "cover", "music"):
            dst = wd / OUTPUT_NAMES[key]
            os.replace(tmp / OUTPUT_NAMES[key], dst)
            final[key] = dst
        enc_out: dict[str, dict[str, Any]] = {}
        keep: set[str] = set()
        for i, (e, path, _n) in enumerate(targets):
            dst = final["mp4"] if i == 0 else wd / path.name
            if i:
                os.replace(path, dst)
            keep.add(dst.name)
            enc_out[e["name"]] = {"mp4": str(dst), "info": {**infos[e["name"]], "size": dst.stat().st_size}}
        for seg in plan.segs:
            if seg.conformed is not None:
                dst = wd / seg.conformed.name
                os.replace(seg.conformed, dst)
                seg.conformed = dst
                keep.add(dst.name)
        for stale in wd.iterdir():            # 上一次留下的其它路 / 慢放素材（这次没有的）清掉
            if _EXTRA_OUT.fullmatch(stale.name) and stale.name not in keep:
                stale.unlink(missing_ok=True)
        end_card_png = None
        old_ec = wd / OUTPUT_NAMES["end_card"]
        if end_card_tmp is not None:
            os.replace(end_card_tmp, old_ec)
            end_card_png = old_ec
        elif old_ec.exists():
            old_ec.unlink()
        timeline = _build_timeline(plan, final, lufs, end_card_png)
        timeline["render_seconds"] = round(time.monotonic() - t_start, 2)
        (wd / OUTPUT_NAMES["timeline"]).write_text(
            json.dumps(timeline, ensure_ascii=False, indent=1), encoding="utf-8")
        tick(1.0)
        return {"mp4": str(final["mp4"]), "srt": str(final["srt"]), "cover": str(final["cover"]),
                "timeline": timeline, "duration": round(plan.secs(plan.nfr), 6), "encodes": enc_out,
                "fps": timeline["fps"], "rate": timeline["rate"], "aspect": plan.aspect}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
