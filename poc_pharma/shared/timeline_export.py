"""剪辑工程包导出。

入口：`build_package(timeline, media_files, out_dir) -> zip 路径(str)`。timeline 是 `short_video.render`
返回的那份（形状见 short_video._build_timeline 文档）。只用标准库。

包内容（全部相对路径，包里任何文本文件都不出现服务器绝对路径）：
    media/               成片用到的全部素材（按成片顺序编号的 ASCII 文件名）+ 配乐 music.wav + 片尾卡 PNG
    timeline.otio        OpenTimelineIO JSON（手写，schema 名照官方：Timeline.1/Stack.1/Track.1/Clip.2/
                         ExternalReference.1/Gap.1/Transition.1/RationalTime.1/TimeRange.1；target_url 相对路径）
    timeline_fcp7.xml    Final Cut Pro 7 XML（xmeml version 5）——达芬奇 File → Import → Timeline 可读，Premiere 也认
    timeline.fcpxml      FCPXML 1.9（Final Cut Pro / 达芬奇）
    timeline.edl         CMX3600 单视频轨（带 FROM CLIP NAME 注释，溶解写成标准 D 事件）
    subtitles.srt        字幕（UTF-8；剪映/CapCut/达芬奇都官方支持导入）
    reference.mp4        粗剪参考片（= 成片）
    README.txt           中英马三语（与手机素材包同样三语）：规格 + 各软件怎么导入

为什么这样做：剪映/CapCut 没有官方的外部工程导入、草稿还加密——不做逆向，只给「素材 + SRT + 参考片」；达芬奇
/FCP/Premiere 走公开交换格式。时间码统一从 00:00:00:00 起（SRT 天生从 0 起，三者不用换算对齐）。有理数帧率：时间线带
"rate": [分子, 分母] 时按它写——OTIO 的 rate = 30000/1001（29.97002997…），FCP7 XML = timebase 30 + ntsc TRUE，FCPXML
frameDuration = 1001/30000s、所有时间是它的整数倍，EDL 按 30 帧计时码；时间码一律非丢帧（NDF）。没有 rate 的老时间线按
整数 fps 原样导（与以前逐字节相同）。各种帧率：1～240 帧的整数或 1001 制式都收——47.952 = timebase 48 + ntsc TRUE、
frameDuration 1001/48000s；119.88 = timebase 120 + ntsc TRUE、1001/120000s；12 = timebase 12 + ntsc FALSE、1/12s。丢帧
时间码只适用于 29.97 / 59.94（rate_tc 的 drop=True 别的帧率一律拒）；超过 100 帧的工程不放 EDL（CMX3600 帧号只有两位）。
照片的缓推、烧录字幕样式、片尾文字已经在 reference.mp4 里；交换格式里照片是静止片段（各家软件对运动关键帧的读法不一致，
写进去反而容易错位），README 里写明怎么在软件里加回。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr

START_TIMECODE = "00:00:00:00"
PACKAGE_NAME = "edit_package.zip"
_ALLOWED_FPS = (24, 25, 30, 50, 60)
# 有理数帧率（与 video_presets 同口径·这里不 import 免得工程包模块多一个依赖）：收 1～240 帧的整数或 1001 制式（
# 12/15/20、23.976、47.952、95.904、119.88、自定义 18 / 18000/1001 …）——时间码只能按整数帧计，别的写不成标准时间码
_FPS_MAX = 240
_DF_RATES: frozenset[tuple[int, int]] = frozenset({(30000, 1001), (60000, 1001)})   # 丢帧只适用于 29.97 / 59.94
_EDL_MAX_NOMINAL = 100      # CMX3600 的帧号只有两位（00～99）：超过 100 帧（119.88 / 120 …）写不成 EDL


def _canon_rate(num: int, den: int) -> tuple[int, int] | None:
    """[分子, 分母] → 规范写法：整数 (n, 1)、1001 制式 (m×1000, 1001)（约过分的 2000/143 也还原成 14000/1001）；
    不是这两种、或不在 1～240 帧 → None。"""
    if num <= 0 or den <= 0:
        return None
    f = Fraction(num, den)
    if not (1 <= f <= _FPS_MAX):
        return None
    if f.denominator == 1:
        return f.numerator, 1
    m = f * Fraction(1001, 1000)
    return (int(m) * 1000, 1001) if m.denominator == 1 else None


@dataclass(frozen=True)
class _Rate:
    num: int
    den: int

    @property
    def frac(self) -> Fraction:
        return Fraction(self.num, self.den)

    @property
    def nominal(self) -> int:
        """时间码计数用的整数帧率（29.97 → 30）。"""
        return int(round(self.num / self.den))

    @property
    def ntsc(self) -> bool:
        return self.den == 1001

    @property
    def label(self) -> str:
        """29.97 / 30 / 23.976。"""
        return str(self.num) if self.den == 1 else f"{self.num / self.den:.3f}".rstrip("0").rstrip(".")

    @property
    def fcp_tag(self) -> str:
        """FCPXML 格式名里的帧率（2997 / 30 / 23.976→2398 / 47.952→4795 / 119.88→11988：1001 制式取两位小数去点）。"""
        if self.den == 1:
            return str(self.num)
        return f"{self.num / self.den:.2f}".replace(".", "")

    @property
    def drop_frame_ok(self) -> bool:
        """这个帧率能不能用丢帧时间码（SMPTE 12M：只有 29.97 / 59.94）。工程包里一律写非丢帧（逐帧对得上）。"""
        return (self.num, self.den) in _DF_RATES

    @property
    def edl_ok(self) -> bool:
        return self.nominal <= _EDL_MAX_NOMINAL


def rate_of(tl: dict[str, Any]) -> _Rate:
    """时间线 → 帧率（有 rate=[分子,分母] 用它，否则用整数 fps）。不支持 → PackageError。"""
    r = tl.get("rate")
    if isinstance(r, (list, tuple)) and len(r) == 2 and all(isinstance(x, int) and not isinstance(x, bool) for x in r):
        c = _canon_rate(r[0], r[1])
        if c is not None:
            return _Rate(*c)
        raise PackageError("时间线帧率不支持")
    fps = tl.get("fps")
    # 没有 rate 的老时间线（之前）：只认当时的整数帧率
    if fps in _ALLOWED_FPS or (isinstance(fps, int) and not isinstance(fps, bool) and fps == 48):
        return _Rate(int(fps), 1)
    raise PackageError("时间线帧率不支持")

_STORE_EXT = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".jpg", ".jpeg", ".png", ".webp",
              ".heic", ".heif", ".gif", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".zip",
              ".mxf", ".mts", ".m2ts", ".ts", ".mpg", ".vob", ".mod", ".wmv", ".flv",       # 上传放开的容器
              ".wma", ".ac3", ".dts", ".amr", ".caf"}
_DISSOLVE_UID = "FxPlug:4731E73A-8DAC-4113-9A30-AE85B1761265"   # FCP 自带 Cross Dissolve


class PackageError(ValueError):
    """时间线/素材不合法，导不出工程包（message 是人话，不含服务器路径）。"""


# ---------------------------------------------------------------- 时间格式
def srt_time(sec: float) -> str:
    ms = int(round(max(0.0, float(sec)) * 1000))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def format_srt(captions: Iterable[dict[str, Any]]) -> str:
    """[{start, end, text}]（秒）→ SRT 文本。空字幕跳过、序号连续；字幕内的空行会被压掉（空行在 SRT 里是分隔符）。"""
    out: list[str] = []
    n = 0
    for c in captions:
        text = str(c.get("text") or "").replace("\r\n", "\n").replace("\r", "\n")
        text = "\n".join(line.strip() for line in text.split("\n") if line.strip())
        if not text:
            continue
        start, end = float(c.get("start") or 0), float(c.get("end") or 0)
        if end <= start:
            continue
        n += 1
        out.append(f"{n}\n{srt_time(start)} --> {srt_time(end)}\n{text}\n")
    return "\n".join(out)


def frames_to_tc(frames: int, fps: int) -> str:
    """整数帧 → 非丢帧时间码 HH:MM:SS:FF（fps = 计时码用的整数帧率：29.97 时传 30）。"""
    frames = max(0, int(frames))
    ff = frames % fps
    s = frames // fps
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d}:{ff:02d}"


def rate_tc(frames: int, rate: _Rate, *, drop: bool = False) -> str:
    """整数帧 → 时间码。drop=True = 丢帧时间码 HH:MM:SS;FF（SMPTE 12M：每分钟开头跳过 2 个帧号〔59.94 跳 4 个〕、
    逢 10 分钟不跳）——只有 29.97 / 59.94 能用，其它帧率（23.976、47.952、119.88 …）要丢帧 → ValueError。
    工程包一律写非丢帧（drop=False）：逐帧对得上、各家软件都认。"""
    if not drop:
        return frames_to_tc(frames, rate.nominal)
    if not rate.drop_frame_ok:
        raise ValueError("drop-frame timecode only applies to 29.97 / 59.94")
    nom = rate.nominal
    skip = 2 * nom // 30                          # 29.97 → 2、59.94 → 4
    per10 = nom * 600 - skip * 9                  # 每 10 分钟实际帧数
    per1 = nom * 60 - skip                        # 每分钟（不逢 10）实际帧数
    frames = max(0, int(frames))
    d, m = divmod(frames, per10)
    frames += skip * 9 * d + (skip * ((m - skip) // per1) if m > skip else 0)
    ff = frames % nom
    s = frames // nom
    return f"{s // 3600:02d}:{s // 60 % 60:02d}:{s % 60:02d};{ff:02d}"


def _rt(v: int, fps: _Rate) -> dict[str, Any]:
    return {"OTIO_SCHEMA": "RationalTime.1", "rate": float(fps.frac), "value": float(v)}


def _tr(start: int, dur: int, fps: _Rate) -> dict[str, Any]:
    return {"OTIO_SCHEMA": "TimeRange.1", "duration": _rt(dur, fps), "start_time": _rt(start, fps)}


def _fx(frames: int, fps: _Rate) -> str:
    """FCPXML 有理时间（帧数 × 每帧时长：30 帧 = n/30s，29.97 = n×1001/30000s）。"""
    if frames == 0:
        return "0s"
    if fps.den == 1:
        return f"{int(frames)}/{fps.num}s"
    return f"{int(frames) * fps.den}/{fps.num}s"


# ---------------------------------------------------------------- 校验与素材收集
def _int(v: Any, what: str, lo: int = 0) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < lo:
        raise PackageError(f"时间线字段不合法：{what}")
    return v


def _check(tl: dict[str, Any]) -> None:
    if not isinstance(tl, dict):
        raise PackageError("时间线必须是对象")
    rate_of(tl)
    _int(tl.get("width"), "width", 2)
    _int(tl.get("height"), "height", 2)
    n = _int(tl.get("duration_frames"), "duration_frames", 1)
    clips = tl.get("clips")
    if not isinstance(clips, list) or not clips:
        raise PackageError("时间线里没有片段")
    prev_out = 0
    for i, c in enumerate(clips):
        if not isinstance(c, dict):
            raise PackageError(f"第 {i + 1} 个片段格式不对")
        ri = _int(c.get("record_in_frame"), "record_in_frame")
        ro = _int(c.get("record_out_frame"), "record_out_frame", 1)
        si = _int(c.get("source_in_frame"), "source_in_frame")
        so = _int(c.get("source_out_frame"), "source_out_frame", 1)
        _int(c.get("handle_head_frames", 0), "handle_head_frames")
        _int(c.get("handle_tail_frames", 0), "handle_tail_frames")
        if ro <= ri or so - si != ro - ri:
            raise PackageError(f"第 {i + 1} 个片段的入出点对不上")
        if ri < prev_out:
            raise PackageError(f"第 {i + 1} 个片段和前一段重叠")
        prev_out = ro
        if c.get("kind") not in ("image", "video", "end_card"):
            raise PackageError(f"第 {i + 1} 个片段类型不对")
    if prev_out > n:
        raise PackageError("片段超出时间线总长")


def _abs_existing(p: Any, what: str) -> Path:
    if not isinstance(p, str | os.PathLike):
        raise PackageError(f"{what}路径不对")
    s = os.fspath(p)
    if not isinstance(s, str) or "\x00" in s or not os.path.isabs(s):
        raise PackageError(f"{what}必须是绝对路径")
    path = Path(s)
    if not path.is_file():
        raise PackageError(f"{what}不存在：{path.name}")
    return path


def _ascii_stem(stem: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", stem).strip("._-")
    s = re.sub(r"_{2,}", "_", s)
    return s[:40]


class _Media:
    """素材 → 包内相对路径（media/NN_名字.ext·纯 ASCII：EDL/XML 路径在各家软件里都不出编码问题）。"""

    def __init__(self) -> None:
        self.rel: dict[str, str] = {}
        self.files: list[tuple[Path, str]] = []
        self._used: set[str] = set()
        self._seq = 0                       # 只给编号文件计数（片尾卡/配乐用固定名）

    def add(self, p: Any, what: str, fixed: str | None = None, kind: str = "file") -> str:
        path = _abs_existing(p, what)
        key = str(path.resolve())
        if key in self.rel:
            return self.rel[key]
        ext = path.suffix.lower()[:8]
        if not re.fullmatch(r"\.[a-z0-9]{1,7}", ext or ""):
            ext = ""
        if fixed:
            base = fixed
        else:
            stem = _ascii_stem(path.stem)
            if not stem:                      # 全是中文等非 ASCII 字符 → 用类型名
                stem = kind
            self._seq += 1
            base = f"{self._seq:02d}_{stem}{ext}"
        name = base
        k = 2
        while name.lower() in self._used:
            root, dot, e = base.rpartition(".")
            name = f"{root}_{k}.{e}" if dot else f"{base}_{k}"
            k += 1
        self._used.add(name.lower())
        rel = f"media/{name}"
        self.rel[key] = rel
        self.files.append((path, rel))
        return rel

    def get(self, p: Any) -> str:
        return self.rel[str(Path(os.fspath(p)).resolve())]


def _collect(tl: dict[str, Any], media_files: Iterable[Any]) -> _Media:
    m = _Media()
    for i, c in enumerate(tl["clips"]):
        what = f"第 {i + 1} 个片段的素材"
        if c.get("kind") == "end_card":
            m.add(c.get("source"), what, fixed="end_card.png", kind="end_card")
        else:
            m.add(c.get("source"), what, kind=str(c.get("kind")))
    if _audio(tl):
        m.add(tl["audio"]["path"], "配乐", fixed="music.wav")
    for p in media_files or []:
        m.add(p, "附带素材")
    return m


def _audio(tl: dict[str, Any]) -> dict[str, Any] | None:
    a = tl.get("audio")
    if isinstance(a, dict) and a.get("kind") in ("soft_keys", "file") and a.get("path"):
        return a
    return None


# ---------------------------------------------------------------- 轨道模型（四种格式共用）
def _items(tl: dict[str, Any]) -> list[dict[str, Any]]:
    """V1 轨上的条目：clip / gap / transition（溶解只出现在首尾相接且两边都标 cross_dissolve 的切点上）。"""
    out: list[dict[str, Any]] = []
    clips = tl["clips"]
    pos = 0
    for i, c in enumerate(clips):
        ri = c["record_in_frame"]
        if ri > pos:
            out.append({"type": "gap", "rec_in": pos, "dur": ri - pos})
        elif i > 0 and _dissolve(clips[i - 1], c):
            out.append({"type": "transition", "cut": ri, "in_off": int(c.get("handle_head_frames", 0)),
                        "out_off": int(clips[i - 1].get("handle_tail_frames", 0))})
        out.append({"type": "clip", "i": i, "c": c})
        pos = c["record_out_frame"]
    return out


def _dissolve(a: dict[str, Any], b: dict[str, Any]) -> bool:
    ta, tb = a.get("transition_out") or {}, b.get("transition_in") or {}
    return (a["record_out_frame"] == b["record_in_frame"]
            and ta.get("type") == "cross_dissolve" and tb.get("type") == "cross_dissolve"
            and int(b.get("handle_head_frames", 0)) + int(a.get("handle_tail_frames", 0)) > 0)


def _avail(c: dict[str, Any]) -> int:
    """媒体可用长度（帧）：视频=素材总帧数（未知就按用到的最远处）；静帧=入点前后各带上溶解要用的余量。"""
    need = c["source_out_frame"] + int(c.get("handle_tail_frames", 0))
    if c["kind"] == "video" and isinstance(c.get("source_frames"), int) and c["source_frames"] > 0:
        return max(int(c["source_frames"]), need)
    return need


def _clip_name(c: dict[str, Any], media: _Media) -> str:
    return media.get(c["source"]).rsplit("/", 1)[-1]


# ---------------------------------------------------------------- OTIO
def _otio(tl: dict[str, Any], media: _Media) -> str:
    fps = rate_of(tl)
    children: list[dict[str, Any]] = []
    for it in _items(tl):
        if it["type"] == "gap":
            children.append({"OTIO_SCHEMA": "Gap.1", "metadata": {}, "name": "",
                             "source_range": _tr(0, it["dur"], fps), "effects": [], "markers": [],
                             "enabled": True})
        elif it["type"] == "transition":
            children.append({"OTIO_SCHEMA": "Transition.1", "metadata": {}, "name": "Cross Dissolve",
                             "in_offset": _rt(it["in_off"], fps), "out_offset": _rt(it["out_off"], fps),
                             "transition_type": "SMPTE_Dissolve"})
        else:
            c = it["c"]
            meta = {"content_center": {"kind": c["kind"], "caption": c.get("caption"),
                                       "focus": c.get("focus"), "motion": c.get("motion")}}
            if c.get("speed"):      # 慢放镜头：素材已按时间线帧率重排（与成片逐帧对齐），这里只记倍率
                meta["content_center"]["speed"] = c["speed"]
            children.append(_otio_clip(_clip_name(c, media), media.get(c["source"]),
                                       c["source_in_frame"], c["record_out_frame"] - c["record_in_frame"],
                                       _avail(c), fps, meta))
    tracks = [{"OTIO_SCHEMA": "Track.1", "metadata": {}, "name": "V1", "source_range": None,
               "effects": [], "markers": [], "enabled": True, "children": children, "kind": "Video"}]
    a = _audio(tl)
    if a:
        n = tl["duration_frames"]
        tracks.append({"OTIO_SCHEMA": "Track.1", "metadata": {}, "name": "A1", "source_range": None,
                       "effects": [], "markers": [], "enabled": True, "kind": "Audio",
                       "children": [_otio_clip("music.wav", media.get(a["path"]), 0, n, n, fps,
                                               {"content_center": {"kind": "music",
                                                                   "music": a.get("kind")}})]})
    doc = {
        "OTIO_SCHEMA": "Timeline.1",
        "metadata": {"content_center": {"width": tl["width"], "height": tl["height"],
                                        "fps": tl["fps"], "rate": [fps.num, fps.den], "aspect": tl.get("aspect"),
                                        "start_timecode": START_TIMECODE,
                                        "subtitles": "subtitles.srt"}},
        "name": str(tl.get("name") or "short_video"),
        "global_start_time": _rt(0, fps),
        "tracks": {"OTIO_SCHEMA": "Stack.1", "metadata": {}, "name": "tracks", "source_range": None,
                   "effects": [], "markers": [], "enabled": True, "children": tracks},
    }
    return json.dumps(doc, ensure_ascii=False, indent=4)


def _otio_clip(name: str, rel: str, start: int, dur: int, avail: int, fps: _Rate,
               meta: dict[str, Any]) -> dict[str, Any]:
    return {"OTIO_SCHEMA": "Clip.2", "metadata": meta, "name": name,
            "source_range": _tr(start, dur, fps), "effects": [], "markers": [], "enabled": True,
            "media_references": {"DEFAULT_MEDIA": {
                "OTIO_SCHEMA": "ExternalReference.1", "metadata": {}, "name": name,
                "available_range": _tr(0, avail, fps), "available_image_bounds": None,
                "target_url": rel}},
            "active_media_reference_key": "DEFAULT_MEDIA"}


# ---------------------------------------------------------------- FCP7 XML（xmeml v5）
def _x(tag: str, text: Any) -> str:
    return f"<{tag}>{escape(str(text))}</{tag}>"


def _rate(fps: _Rate) -> str:
    return f"<rate><timebase>{fps.nominal}</timebase><ntsc>{'TRUE' if fps.ntsc else 'FALSE'}</ntsc></rate>"


def _tc(fps: _Rate) -> str:
    return (f"<timecode>{_rate(fps)}<string>{START_TIMECODE}</string><frame>0</frame>"
            f"<displayformat>NDF</displayformat></timecode>")


def _fcp7(tl: dict[str, Any], media: _Media) -> str:
    fps, fw, fh, nfr = rate_of(tl), tl["width"], tl["height"], tl["duration_frames"]
    items = _items(tl)
    parts: list[str] = []
    for j, it in enumerate(items):
        if it["type"] == "gap":
            continue                              # FCP7 轨道靠 start/end 定位，空档不用写
        if it["type"] == "transition":
            s, e = it["cut"] - it["in_off"], it["cut"] + it["out_off"]
            align = ("center" if it["in_off"] == it["out_off"] else
                     "start" if it["in_off"] == 0 else "end" if it["out_off"] == 0 else "center")
            parts.append(
                "<transitionitem>" + _x("start", s) + _x("end", e) + _x("alignment", align)
                + _rate(fps) + "<effect><name>Cross Dissolve</name><effectid>Cross Dissolve</effectid>"
                "<effectcategory>Dissolve</effectcategory><effecttype>transition</effecttype>"
                "<mediatype>video</mediatype><wipecode>0</wipecode><wipeaccuracy>100</wipeaccuracy>"
                "<startratio>0</startratio><endratio>1</endratio><reverse>FALSE</reverse></effect>"
                "</transitionitem>")
            continue
        c = it["c"]
        t_in = j > 0 and items[j - 1]["type"] == "transition"
        t_out = j + 1 < len(items) and items[j + 1]["type"] == "transition"
        head = items[j - 1]["in_off"] if t_in else 0
        tail = items[j + 1]["out_off"] if t_out else 0
        n = c["index"] + 1 if isinstance(c.get("index"), int) else j + 1
        name = _clip_name(c, media)
        avail = _avail(c)
        sw, sh = c.get("source_width") or fw, c.get("source_height") or fh
        still = "TRUE" if c["kind"] != "video" else "FALSE"
        parts.append(
            f'<clipitem id="clipitem-{n}">' + _x("masterclipid", f"masterclip-{n}") + _x("name", name)
            + "<enabled>TRUE</enabled>" + _x("duration", avail) + _rate(fps)
            + _x("start", -1 if t_in else c["record_in_frame"])
            + _x("end", -1 if t_out else c["record_out_frame"])
            + _x("in", c["source_in_frame"] - head) + _x("out", c["source_out_frame"] + tail)
            + f'<file id="file-{n}">' + _x("name", name) + _x("pathurl", media.get(c["source"]))
            + _rate(fps) + _x("duration", avail) + _tc(fps)
            + "<media><video>" + _x("duration", avail) + _x("stillframe", still)
            + "<samplecharacteristics>" + _rate(fps) + _x("width", sw) + _x("height", sh)
            + "<anamorphic>FALSE</anamorphic><pixelaspectratio>square</pixelaspectratio>"
              "<fielddominance>none</fielddominance></samplecharacteristics></video></media></file>"
            + "<sourcetrack><mediatype>video</mediatype><trackindex>1</trackindex></sourcetrack>"
            + "</clipitem>")
    audio = ""
    a = _audio(tl)
    if a:
        rel = media.get(a["path"])
        audio = (
            "<audio><numOutputChannels>2</numOutputChannels><format><samplecharacteristics>"
            "<depth>16</depth><samplerate>48000</samplerate></samplecharacteristics></format>"
            '<track><clipitem id="clipitem-music">' + _x("masterclipid", "masterclip-music")
            + _x("name", "music.wav") + "<enabled>TRUE</enabled>" + _x("duration", nfr) + _rate(fps)
            + _x("start", 0) + _x("end", nfr) + _x("in", 0) + _x("out", nfr)
            + '<file id="file-music">' + _x("name", "music.wav") + _x("pathurl", rel) + _rate(fps)
            + _x("duration", nfr) + _tc(fps)
            + "<media><audio><samplecharacteristics><depth>16</depth><samplerate>48000</samplerate>"
              "</samplecharacteristics><channelcount>2</channelcount></audio></media></file>"
            + "<sourcetrack><mediatype>audio</mediatype><trackindex>1</trackindex></sourcetrack>"
            + "</clipitem><enabled>TRUE</enabled><locked>FALSE</locked></track></audio>")
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="5">'
        '<sequence id="sequence-1">' + _x("name", tl.get("name") or "short_video")
        + _x("duration", nfr) + _rate(fps) + _tc(fps) + "<in>-1</in><out>-1</out>"
        + "<media><video><format><samplecharacteristics>" + _rate(fps)
        + _x("width", fw) + _x("height", fh)
        + "<anamorphic>FALSE</anamorphic><pixelaspectratio>square</pixelaspectratio>"
          "<fielddominance>none</fielddominance><colordepth>24</colordepth>"
          "</samplecharacteristics></format>"
        + "<track>" + "".join(parts) + "<enabled>TRUE</enabled><locked>FALSE</locked></track>"
        + "</video>" + audio + "</media></sequence></xmeml>\n")
    return _pretty(body)


def _pretty(xml_text: str) -> str:
    """缩进排版（只为人看着舒服；解析失败就原样返回）。"""
    try:
        from xml.dom import minidom
        head, _, rest = xml_text.partition("<!DOCTYPE")
        doctype, _, root = rest.partition(">")
        pretty = minidom.parseString(root.strip().encode("utf-8")).toprettyxml(indent="  ",
                                                                             encoding="UTF-8")
        lines = pretty.decode("utf-8").split("\n", 1)
        return lines[0] + f"\n<!DOCTYPE{doctype}>\n" + (lines[1] if len(lines) > 1 else "")
    except Exception:  # noqa: BLE001
        return xml_text


# ---------------------------------------------------------------- FCPXML 1.9
def _fcpxml(tl: dict[str, Any], media: _Media) -> str:
    fps, fw, fh, nfr = rate_of(tl), tl["width"], tl["height"], tl["duration_frames"]
    fd = f"{fps.den}/{fps.num}s"
    res: list[str] = [
        f'<format id="r1" name="FFVideoFormat{fw}x{fh}p{fps.fcp_tag}" frameDuration="{fd}" '
        f'width="{fw}" height="{fh}" colorSpace="1-1-1 (Rec. 709)"/>',
        f'<effect id="r2" name="Cross Dissolve" uid="{_DISSOLVE_UID}"/>',
    ]
    nid = 3
    asset_of: dict[str, str] = {}
    for c in tl["clips"]:
        rel = media.get(c["source"])
        if rel in asset_of:
            continue
        sw, sh = c.get("source_width") or fw, c.get("source_height") or fh
        fid, aid = f"r{nid}", f"r{nid + 1}"
        nid += 2
        name = quoteattr(rel.rsplit("/", 1)[-1])
        if c["kind"] == "video":
            res.append(f'<format id="{fid}" frameDuration="{fd}" width="{sw}" height="{sh}"/>')
            res.append(f'<asset id="{aid}" name={name} start="0s" duration="{_fx(_avail(c), fps)}" '
                       f'hasVideo="1" format="{fid}" videoSources="1">'
                       f'<media-rep kind="original-media" src={quoteattr(rel)}/></asset>')
        else:
            # 静帧格式也写 frameDuration（FCP 自己导出的静帧格式不写；OTIO 的 fcpx 读取器缺它会报错）
            res.append(f'<format id="{fid}" frameDuration="{fd}" width="{sw}" height="{sh}"/>')
            res.append(f'<asset id="{aid}" name={name} start="0s" duration="0s" hasVideo="1" '
                       f'format="{fid}" videoSources="1">'
                       f'<media-rep kind="original-media" src={quoteattr(rel)}/></asset>')
        asset_of[rel] = aid
    a = _audio(tl)
    music_ref = None
    if a:
        music_ref = f"r{nid}"
        rel = media.get(a["path"])
        res.append(f'<asset id="{music_ref}" name="music.wav" start="0s" duration="{_fx(nfr, fps)}" '
                   f'hasAudio="1" audioSources="1" audioChannels="2" audioRate="48000">'
                   f'<media-rep kind="original-media" src={quoteattr(rel)}/></asset>')
    spine: list[str] = []
    first_clip_done = False
    for it in _items(tl):
        if it["type"] == "gap":
            spine.append(f'<gap name="Gap" offset="{_fx(it["rec_in"], fps)}" '
                         f'duration="{_fx(it["dur"], fps)}"/>')
            continue
        if it["type"] == "transition":
            spine.append(f'<transition name="Cross Dissolve" '
                         f'offset="{_fx(it["cut"] - it["in_off"], fps)}" '
                         f'duration="{_fx(it["in_off"] + it["out_off"], fps)}">'
                         f'<filter-video ref="r2" name="Cross Dissolve"/></transition>')
            continue
        c = it["c"]
        rel = media.get(c["source"])
        name = quoteattr(rel.rsplit("/", 1)[-1])
        dur = c["record_out_frame"] - c["record_in_frame"]
        off = _fx(c["record_in_frame"], fps)
        start = _fx(c["source_in_frame"], fps)
        inner = ""
        if music_ref and not first_clip_done:
            # 连接片段的 offset 用父片段的本地时间：成片第 0 帧 = 父片段的 start
            inner = (f'<asset-clip ref="{music_ref}" lane="-1" name="music.wav" '
                     f'offset="{start}" duration="{_fx(nfr, fps)}"/>')
        first_clip_done = True
        if c["kind"] == "video":
            spine.append(f'<asset-clip ref="{asset_of[rel]}" name={name} offset="{off}" '
                         f'start="{start}" duration="{_fx(dur, fps)}" '
                         f'tcFormat="NDF">{inner}</asset-clip>')
        else:
            # 静帧：clip 包一层 video（本地 0 起、长度含溶解要用的前后余量），clip 的 start 跳过前余量
            spine.append(f'<clip name={name} offset="{off}" start="{start}" duration="{_fx(dur, fps)}">'
                         f'<video ref="{asset_of[rel]}" offset="0s" duration="{_fx(_avail(c), fps)}"/>'
                         f'{inner}</clip>')
    nm = quoteattr(str(tl.get("name") or "short_video"))
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n<fcpxml version="1.9">'
        "<resources>" + "".join(res) + "</resources>"
        f"<library><event name={nm}><project name={nm}>"
        f'<sequence format="r1" duration="{_fx(nfr, fps)}" tcStart="0s" tcFormat="NDF" '
        'audioLayout="stereo" audioRate="48k"><spine>' + "".join(spine)
        + "</spine></sequence></project></event></library></fcpxml>\n")
    return _pretty(body)


# ---------------------------------------------------------------- CMX3600 EDL
def _edl_title(name: str) -> str:
    t = re.sub(r"[^A-Za-z0-9 _.-]+", "", name).strip()
    return (t or "SHORT VIDEO")[:60]


def _edl(tl: dict[str, Any], media: _Media) -> str:
    fps = rate_of(tl).nominal          # CMX3600 计时码按整数帧数（29.97 → 30·非丢帧）
    items = _items(tl)
    lines = [f"TITLE: {_edl_title(str(tl.get('name') or ''))}", "FCM: NON-DROP FRAME", ""]
    reel, kind = "AX", "V"

    def ev(num: int, t: str, si: int, so: int, ri: int, ro: int) -> str:
        tc = f"{frames_to_tc(si, fps)} {frames_to_tc(so, fps)} {frames_to_tc(ri, fps)} {frames_to_tc(ro, fps)}"
        return f"{num:03d}  {reel:8} {kind:5} {t}    {tc}" if t.startswith("D") else \
            f"{num:03d}  {reel:8} {kind:5} C        {tc}"

    num = 0
    prev_end: tuple[int, int] | None = None     # 上一条事件结束处：(源帧, 记录帧)
    prev_name = ""
    prev_src: Any = None
    for j, it in enumerate(items):
        if it["type"] != "clip":
            continue
        c = it["c"]
        name = _clip_name(c, media)
        rel = media.get(c["source"])
        t_in = items[j - 1] if j > 0 and items[j - 1]["type"] == "transition" else None
        t_out = items[j + 1] if j + 1 < len(items) and items[j + 1]["type"] == "transition" else None
        head = t_in["in_off"] if t_in else 0
        nxt = t_out["in_off"] if t_out else 0
        si, so = c["source_in_frame"] - head, c["source_out_frame"] - nxt
        ri, ro = c["record_in_frame"] - head, c["record_out_frame"] - nxt
        num += 1
        if t_in and prev_end is not None:
            dur = t_in["in_off"] + t_in["out_off"]
            lines.append(ev(num, "C", prev_end[0], prev_end[0], ri, ri))
            lines.append(ev(num, f"D {dur:03d}", si, so, ri, ro))
            lines.append(f"* FROM CLIP NAME:  {prev_name}")
            lines.append(f"* FROM CLIP: {media.get(prev_src)}")
            lines.append(f"* TO CLIP NAME:  {name}")
            lines.append(f"* TO CLIP: {rel}")
        else:
            lines.append(ev(num, "C", si, so, ri, ro))
            lines.append(f"* FROM CLIP NAME:  {name}")
            lines.append(f"* FROM CLIP: {rel}")
        prev_end = (so, ro)
        prev_name = name
        prev_src = c["source"]
    return "\r\n".join(lines) + "\r\n"


# ---------------------------------------------------------------- README
def _readme(tl: dict[str, Any], media: _Media, has_ref: bool) -> str:
    rate = rate_of(tl)
    fw, fh, nfr = tl["width"], tl["height"], tl["duration_frames"]
    fps = rate.label
    frac_zh = "" if rate.den == 1 else f"{rate.num}/{rate.den}，"       # 29.97 fps（30000/1001，逐行、非丢帧时间码）
    frac_en = "" if rate.den == 1 else f"{rate.num}/{rate.den}, "
    secs = float(nfr / rate.frac)
    slow = [c for c in tl["clips"] if c.get("speed")]
    n_clips = len(tl["clips"])
    files = "\n".join(f"    {rel}" for _, rel in media.files)
    zh = f"""【剪辑工程包 · 说明】

规格
  分辨率：{fw} × {fh}（{tl.get("aspect") or ""}，方形像素）
  帧率：{fps} fps（{frac_zh}逐行、非丢帧时间码）
  时长：{secs:.2f} 秒（{nfr} 帧，{n_clips} 段）
  起始时间码：{START_TIMECODE}（所有文件统一从 00:00:00:00 开始，字幕 SRT 也从 0 开始，不用换算）

包里有什么
  timeline.otio       OpenTimelineIO 时间线（达芬奇 18.5 及以上推荐用这个）
  timeline_fcp7.xml   Final Cut Pro 7 XML（达芬奇、Premiere 都能导入）
  timeline.fcpxml     FCPXML 1.9（Final Cut Pro、达芬奇）
  timeline.edl        CMX3600 EDL（单视频轨，备用）
  subtitles.srt       字幕（UTF-8）
  reference.mp4       粗剪参考片（就是成片：照片缓推、字幕、片尾卡、配乐都在里面）
  media/              全部素材，文件名前的序号 = 在成片里的顺序：
{files}

达芬奇（DaVinci Resolve）怎么导入
  1. 把整个包解压到一个文件夹，别把 media 文件夹和时间线文件分开。
  2. 文件 → 导入 → 时间线…（File → Import → Timeline…），选 timeline.otio（或 timeline_fcp7.xml）。
  3. 如果提示找不到素材，把 media 文件夹指给它（重新链接 / 更改源文件夹）。
  4. 再用 文件 → 导入 → 字幕（File → Import → Subtitle）导入 subtitles.srt，拖到时间线的字幕轨上。
  5. 配乐 media/music.wav 已在音频轨上，每个切点都卡了一个音。

剪映 / CapCut 怎么用
  剪映和 CapCut 官方都不支持导入外部工程文件（这是官方限制，我们也不去破解它的加密草稿），所以这样做：
  1. 新建项目，导入 media 文件夹里的素材，按文件名序号依次放到轨道上（每段时长参考 reference.mp4）；
  2. 文本 → 本地字幕/导入字幕，选 subtitles.srt；
  3. 配乐用 media/music.wav；也可以把 reference.mp4 放到轨道上对照着剪。

说明
  照片的缓推、字幕样式和片尾文字已经烧在 reference.mp4 里；时间线里的照片是静止片段，
  需要的话在软件里加动态缩放（达芬奇：检查器里的「动态缩放」；剪映：动画 / 关键帧）。
  镜头之间是 {tl.get("transition", {}).get("frames", 0)} 帧的交叉溶解，居中在切点上。
"""
    en = f"""[Edit Package - Read Me]

Specs
  Resolution: {fw} x {fh} ({tl.get("aspect") or ""}, square pixels)
  Frame rate: {fps} fps ({frac_en}progressive, non-drop-frame timecode)
  Duration: {secs:.2f} s ({nfr} frames, {n_clips} clips)
  Start timecode: {START_TIMECODE} (every file starts at 00:00:00:00; the SRT starts at 0 too)

Contents
  timeline.otio       OpenTimelineIO timeline (recommended for DaVinci Resolve 18.5+)
  timeline_fcp7.xml   Final Cut Pro 7 XML (DaVinci Resolve, Premiere Pro)
  timeline.fcpxml     FCPXML 1.9 (Final Cut Pro, DaVinci Resolve)
  timeline.edl        CMX3600 EDL (single video track, fallback)
  subtitles.srt       Subtitles (UTF-8)
  reference.mp4       Rough-cut reference (the finished video: photo push-ins, captions, end card, music)
  media/              All source media; the number prefix is the order in the video

DaVinci Resolve
  1. Unzip everything into one folder; keep the media folder next to the timeline files.
  2. File -> Import -> Timeline..., choose timeline.otio (or timeline_fcp7.xml).
  3. If media is reported offline, point Resolve to the media folder (Relink / Change Source Folder).
  4. File -> Import -> Subtitle, choose subtitles.srt and drop it on a subtitle track.
  5. The music (media/music.wav) is already on the audio track, with a note on every cut.

CapCut / JianYing (剪映)
  CapCut and JianYing do not support importing external project files (an official limitation; we do not
  reverse-engineer their encrypted drafts). Instead:
  1. Create a new project, import the files in the media folder and place them in numeric order
     (use reference.mp4 for each clip's length);
  2. Text -> Captions -> Import captions, choose subtitles.srt;
  3. Use media/music.wav as the music, or put reference.mp4 on the timeline as a guide.

Notes
  Photo push-ins, caption styling and the end-card text are baked into reference.mp4. In the timelines the
  photos are still clips; add a zoom in your editor if needed (Resolve: Inspector -> Dynamic Zoom;
  CapCut: Animation / Keyframes). Cuts use a {tl.get("transition", {}).get("frames", 0)}-frame cross dissolve
  centred on the edit point.
"""
    ms = f"""[Pakej Suntingan - Baca Saya]

Spesifikasi
  Resolusi: {fw} x {fh} ({tl.get("aspect") or ""}, piksel segi empat sama)
  Kadar bingkai: {fps} fps ({frac_en}progresif, kod masa bukan drop-frame)
  Tempoh: {secs:.2f} s ({nfr} bingkai, {n_clips} klip)
  Kod masa mula: {START_TIMECODE} (semua fail bermula pada 00:00:00:00; SRT juga bermula pada 0)

Kandungan
  timeline.otio       Garis masa OpenTimelineIO (disyorkan untuk DaVinci Resolve 18.5 ke atas)
  timeline_fcp7.xml   Final Cut Pro 7 XML (DaVinci Resolve, Premiere Pro)
  timeline.fcpxml     FCPXML 1.9 (Final Cut Pro, DaVinci Resolve)
  timeline.edl        CMX3600 EDL (satu trek video, sandaran)
  subtitles.srt       Sari kata (UTF-8)
  reference.mp4       Rujukan suntingan kasar (video siap: zum perlahan foto, sari kata, kad penutup, muzik)
  media/              Semua media sumber; nombor di hadapan nama fail ialah urutan dalam video

DaVinci Resolve
  1. Nyahzip semuanya ke dalam satu folder; simpan folder media bersama fail garis masa.
  2. File -> Import -> Timeline..., pilih timeline.otio (atau timeline_fcp7.xml).
  3. Jika media dilaporkan offline, tunjukkan folder media kepada Resolve (Relink / Change Source Folder).
  4. File -> Import -> Subtitle, pilih subtitles.srt dan letakkan pada trek sari kata.
  5. Muzik (media/music.wav) sudah ada pada trek audio, dengan satu not pada setiap potongan.

CapCut / JianYing (剪映)
  CapCut dan JianYing tidak menyokong import fail projek luaran (had rasmi; kami tidak menggodam draf
  mereka yang disulitkan). Sebaliknya:
  1. Cipta projek baharu, import fail dalam folder media dan susun mengikut urutan nombor
     (rujuk reference.mp4 untuk panjang setiap klip);
  2. Text -> Captions -> Import captions (Teks -> Kapsyen -> Import kapsyen), pilih subtitles.srt;
  3. Gunakan media/music.wav sebagai muzik, atau letakkan reference.mp4 pada garis masa sebagai panduan.

Nota
  Zum perlahan foto, gaya sari kata dan teks kad penutup sudah dibakar ke dalam reference.mp4. Dalam garis
  masa, foto ialah klip pegun; tambah zum dalam editor anda jika perlu (Resolve: Inspector -> Dynamic Zoom;
  CapCut: Animasi / Bingkai utama). Potongan menggunakan pudar silang {tl.get("transition", {}).get("frames", 0)}
  bingkai yang berpusat pada titik potongan.
"""
    if slow:
        nums = ", ".join(str(int(c.get("index", 0)) + 1) for c in slow)
        zh += (f"  慢动作：第 {nums} 段是慢放镜头，media 里放的是已按 {rate.label} fps 重新排好帧的素材"
               f"（与成片逐帧对齐，直接用即可）。\n")
        en += (f"  Slow motion: clip(s) {nums} are slowed down; the media folder holds versions already conformed to "
               f"{rate.label} fps (frame-accurate with the finished video).\n")
        ms += (f"  Gerak perlahan: klip {nums} diperlahankan; folder media mengandungi versi yang sudah diselaraskan "
               f"ke {rate.label} fps (tepat sebingkai dengan video siap).\n")
    if not rate.edl_ok:     # CMX3600 帧号只有两位：超过 100 帧的工程不放 EDL（照实说，不写一份软件读错的文件）
        zh = zh.replace("  timeline.edl        CMX3600 EDL（单视频轨，备用）\n",
                        f"  （没有 EDL：CMX3600 的帧号只有两位，最多 100 帧/秒；{fps} fps 请用上面三种）\n")
        en = en.replace("  timeline.edl        CMX3600 EDL (single video track, fallback)\n",
                        f"  (No EDL: CMX3600 frame numbers have only two digits, up to 100 fps; use one of the "
                        f"three above for {fps} fps)\n")
        ms = ms.replace("  timeline.edl        CMX3600 EDL (satu trek video, sandaran)\n",
                        f"  (Tiada EDL: nombor bingkai CMX3600 hanya dua digit, sehingga 100 fps; gunakan salah satu "
                        f"daripada tiga di atas untuk {fps} fps)\n")
    if not has_ref:
        zh = zh.replace("  reference.mp4       粗剪参考片（就是成片：照片缓推、字幕、片尾卡、配乐都在里面）\n", "")
        en = en.replace("  reference.mp4       Rough-cut reference (the finished video: photo push-ins, "
                        "captions, end card, music)\n", "")
        ms = ms.replace("  reference.mp4       Rujukan suntingan kasar (video siap: zum perlahan foto, "
                        "sari kata, kad penutup, muzik)\n", "")
    sep = "\n" + "=" * 60 + "\n\n"
    return (zh + sep + en + sep + ms).replace("\n", "\r\n")


# ---------------------------------------------------------------- 入口
def build_package(timeline: dict[str, Any], media_files: Iterable[str | os.PathLike[str]] | None,
                  out_dir: str | os.PathLike[str]) -> str:
    """导出剪辑工程包 zip，返回 zip 绝对路径。

    timeline 里引用到的素材（各片段源文件、配乐 WAV、片尾卡 PNG）会自动收进 media/；media_files 是
    额外要一起打包的文件（比如草稿里没用上的原始素材），不需要重复给。先写临时文件、成功后原子替换。
    """
    _check(timeline)
    media = _collect(timeline, media_files or [])
    outs = timeline.get("outputs") if isinstance(timeline.get("outputs"), dict) else {}
    ref = None
    if outs and outs.get("mp4"):
        ref = _abs_existing(outs["mp4"], "成片")
    fps = rate_of(timeline).frac
    caps = []
    for c in timeline.get("captions") or []:
        if not isinstance(c, dict):
            continue
        if isinstance(c.get("start_frame"), int) and isinstance(c.get("end_frame"), int):
            caps.append({"start": float(c["start_frame"] / fps), "end": float(c["end_frame"] / fps),
                         "text": c.get("text")})
        else:
            caps.append({"start": c.get("start"), "end": c.get("end"), "text": c.get("text")})
    texts = {
        "timeline.otio": _otio(timeline, media),
        "timeline_fcp7.xml": _fcp7(timeline, media),
        "timeline.fcpxml": _fcpxml(timeline, media),
        # 119.88 / 120 帧等：CMX3600 帧号写不下 → 不放 EDL（README 里说明了）
        **({"timeline.edl": _edl(timeline, media)} if rate_of(timeline).edl_ok else {}),
        "subtitles.srt": format_srt(caps),
        "README.txt": chr(0xFEFF) + _readme(timeline, media, ref is not None),
    }
    od = Path(out_dir).resolve()
    od.mkdir(parents=True, exist_ok=True)
    dst = od / PACKAGE_NAME
    fd, tmp_name = tempfile.mkstemp(prefix=".pkg_", suffix=".zip", dir=od)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for name, text in texts.items():
                zf.writestr(name, text.encode("utf-8"))
            if ref is not None:
                zf.write(ref, "reference.mp4", compress_type=zipfile.ZIP_STORED)
            for path, rel in media.files:
                ct = zipfile.ZIP_STORED if path.suffix.lower() in _STORE_EXT else zipfile.ZIP_DEFLATED
                zf.write(path, rel, compress_type=ct)
        os.chmod(tmp, 0o644)               # mkstemp 默认 0600，与成片等其它产物保持一致
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)
    return str(dst)
