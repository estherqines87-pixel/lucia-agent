"""厂商私有块读取器：ExifTool（专业视频·接 media_probe.register_vendor_reader）。

ffprobe 读不到相机写在私有块里的东西（机型、Log 曲线、S&Q 慢动作）。这里把 ExifTool 当**独立进程**调用（不 import、
不改它的代码），读它的 JSON 输出，按规则表补上结论；结论只升置信度、不降（并入规则在 media_probe._merge_vendor）。

许可：ExifTool 按「与 Perl 相同的条款（Artistic License 或 GPL）」二选一，我们按 Artistic License 使用、独立进程调用、
未修改；agents 镜像装的是 Debian 包 libimage-exiftool-perl（许可全文在 /usr/share/doc/libimage-exiftool-perl/copyright）。

调用规矩（和 ffprobe 那套一样·见 media_probe.run_capped）：
- 参数数组、不经 shell；只读本地文件（绝对路径·符号链接在 probe_path 里已经拒了）；
- 只用只读参数：`-config ""`（必须第一个·不加载任何配置文件——配置文件里能写 Perl 代码）、`-n -j -G1:4 -q -m`、
  `-api largefilesupport=1`、要读的标签名；**绝不用写文件的参数**（`-TAG=`、`-o`、`-w`、`-tagsFromFile`、
  `-overwrite_original`、`-geotag`、`-@` 参数文件……）也不用能跑 Perl 表达式的参数（`-if`、`-p`、`-api Filter`）；
  静态锁在 test_v1020_exiftool；
- **不用 `-ee`**（ExtractEmbedded）：逐帧定时元数据（Sony rtmd / DJI djmd / Insta360 尾部）要它，读几小时的素材会读出
  几十 MB、很慢，官方 API 也没有「只读前 N 帧」的选项；
- 超时杀进程并收尸、输出截断、nice 降优先级；
- 机器上没有 exiftool（老镜像）→ 静默跳过，识别照旧只用 ffprobe 的结果。

规则（编号对照调研报告附录 P3「R1–R28」·标签名以 ExifTool 官方 TagNames 文档为准，核对·https://exiftool.org/TagNames/·
本机用 Debian 13.25 对合成文件实跑过，真机样片还没有验证）：
- R2 机型（厂商私有块）：
    · Sony：`XML:DeviceManufacturer` / `XML:DeviceModelName`——QuickTime Meta Tags 里 'xml ' → XML（交给 XMP XML Tags），
      Handler 'nrtm' = Non-Real Time Metadata；通用 XML 按元素路径拼标签名，TagNames 文档没写拼法，依据是 ExifTool 源码
      QuickTime.pm（'xml ' 一项 `IgnoreProp => { NonRealTimeMeta => 1 }, # ignore container for Sony 'nrtm'`）+ 本机实跑；
    · Nikon：`Nikon:Make` / `Nikon:Model`——Nikon NCTG Tags 0x0001 Make、0x0002 Model；
    · Canon：`IFD0:Make` / `IFD0:Model`——Canon uuid Tags 'CMT1' IFD0、Canon CNTH Tags 'CNDA' ThumbnailImage（内嵌 EXIF
      作为第一个子文档读出）；另有 QuickTime UserData Tags 'CNMN' Model；
    · Panasonic：`Panasonic:Model`（Panasonic PANA Tags 4 / 12 / 22 Model）与内嵌 EXIF 的 `IFD0:Make/Model`（16 JPEG-likeData）；
    · GoPro：`GoPro:Model`——GoPro GPMF Tags 'MINF' Model（udta 里的 GPMF 盒·不用 -ee）；
    · DJI：`UserData:Model`——QuickTime UserData Tags "©mdl" Model（non-standard-format DJI tag）；DJI Protobuf Tags 的 Model
      在 djmd 定时元数据里（要 -ee·不读）；
    · Insta360：INSV_MakerNotes 0x0012 Model 在文件尾部，要 -ee 才读（13.25 源码 ProcessInsta360：没开 ExtractEmbedded
      直接返回）→ 不读，仍按扩展名低置信（R1c）。
- R7 Sony S-Log：`XML:AcquisitionRecordGroupItemName` = CaptureGammaEquation / CaptureColorPrimaries 与同一拷贝序号的
  `XML:AcquisitionRecordGroupItemValue`（取值 s-log3-cine / s-gamut3-cine 等来自论坛示例·Sony 官方 XML 结构说明未查到）；
  Sony rtmd 的 0x3210（CaptureGammaEquation）在 ExifTool 里是隐藏的未知标签 Sony_rtmd_0x3210（要 -ee -u）→ 不用。
- R8 Canon Log：`Canon:CanonLogVersion`——Canon LogInfo Tags（MakerNotes 0x4026）：0 = OFF、1 = CLogV1、2 = CLogV2、3 =
  CLogV3；`Canon:ColorSpace2` ：0 = BT.709、1 = BT.2020、2 = CinemaGamut（只作依据说明）。
  13.25 源码给 CLogV2 标了「(NC)」（没核实）→ Canon Log 2 只给中置信。
- R9 Panasonic V-Log：`Panasonic:PhotoStyle`——Panasonic Tags 0x0089 PhotoStyle：17 = V-Log；
  12 = Like709、8 = Cinelike D、9 = Cinelike V、18 = Cinelike D2 等普通风格 → 普通（中置信）。
- R10 / R11 DJI D-Log / D-Log M：DJI Protobuf Tags 与 XMP-drone-dji 都**没有** ColorMode / D-Log → 未查到，不识别。
- R13 Nikon：NCTG 读到机型、但没有可靠的 N-Log 标记（Nikon MenuSettingsZ9 的 MovieToneMap? 带问号、要 -u、是照片
  MakerNote 里的）→ 色彩照旧「待确认」，只把依据换成 R13、疑似 N-Log（同为低置信·见 _merge_vendor 的注释例外）。
- R15 / R17 / R18 Sony S&Q：`XML:VideoFormatVideoFrameCaptureFps` 与 `XML:VideoFormatVideoFrameFormatFps`（同上·通用 XML）：
  采集 > 记录 = 机内已变成慢动作（不再变速）；采集 < 记录 = 快动作（延时·不变速）；相等且 ≥ 90fps = 要慢放（高置信）。
  S&Q 不录声音（Sony 帮助指南原话「Sound will not be recorded」）→ 采集≠记录却有音轨 = 对不上，不下结论。Sony rtmd 0x8106 FrameRate 要 -ee、13.25 里还是未命名的
  Sony_rtmd_0x8106 → 不用。
- R20 Canon 变形倍率：只在 Canon cndm 里（telemetry-parser 读法）；ExifTool 的 Canon 页没有 cndm / AnamorphicSqueezeRatio
  → 未查到，不识别。
"""
from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

from poc_pharma.shared import media_probe as mp

EXIFTOOL = "exiftool"          # 只认 PATH 里的 exiftool（镜像里是 Debian 包装的 /usr/bin/exiftool）
TIMEOUT_S = float(os.getenv("MEDIA_EXIFTOOL_TIMEOUT_S", "20"))
OUT_LIMIT = 4 * 1024 * 1024    # 只要几十个标签；超过就截断（截断的 JSON 解不开 = 当没读到）

# 只读参数（顺序有讲究：-config 必须是第一个参数）。改这里要同步改 test_v1020_exiftool 的静态锁。
READ_ARGS: tuple[str, ...] = ("-config", "", "-n", "-j", "-G1:4", "-q", "-m", "-api", "largefilesupport=1")
# 要读的标签（只要这些·输出小）：Sony NRT 的通用 XML 全要（几十个），其余按名字点名
WANT_TAGS: tuple[str, ...] = ("-XML:all", "-Make", "-Model", "-Software", "-CanonLogVersion", "-ColorSpace2",
                              "-PhotoStyle", "-ExifToolVersion", "-Error")

# 机型来源（优先顺序）：(组, Make 标签, Model 标签, 默认厂商名)
_CAMERA_SOURCES: tuple[tuple[str, str, str, str], ...] = (
    ("XML", "DeviceManufacturer", "DeviceModelName", "Sony"),
    ("Nikon", "Make", "Model", "NIKON"),
    ("IFD0", "Make", "Model", ""),
    ("Panasonic", "Make", "Model", "Panasonic"),
    ("GoPro", "Make", "Model", "GoPro"),
    ("UserData", "Make", "Model", ""),
)
# Panasonic PhotoStyle（0x0089）：17 = V-Log；这些是普通风格（Panasonic Tags 取值表原文）
_PANA_SDR = {1: "Standard or Custom", 2: "Vivid", 3: "Natural", 4: "Monochrome", 5: "Scenery", 6: "Portrait",
             8: "Cinelike D", 9: "Cinelike V", 11: "L. Monochrome", 12: "Like709", 15: "L. Monochrome D",
             18: "Cinelike D2"}
_CANON_LOG = {1: ("clog", "high", "CLogV1"), 2: ("clog2", "medium", "CLogV2"), 3: ("clog3", "high", "CLogV3")}
_CANON_SPACE = {0: "BT.709", 1: "BT.2020", 2: "CinemaGamut"}
# Sony CaptureGammaEquation 里的普通曲线（论坛示例里的写法·见文件头）
_SONY_SDR = ("rec709", "s-cinetone", "itu709", "cine1", "cine2", "cine3", "cine4", "still")
_FPS = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([pi])?", re.I)


def available() -> bool:
    return shutil.which(EXIFTOOL) is not None


def command(path: Path, exe: str = EXIFTOOL) -> list[str]:
    """完整命令（参数数组）：nice + exiftool + 只读参数 + 要读的标签 + 绝对路径（以 / 开头·不会被当成参数）。"""
    p = os.path.abspath(str(path))
    return [*mp._nice(), exe, *READ_ARGS, *WANT_TAGS, p]


# ── 解析 ExifTool -j -G1:4 输出 ─────────────────────────────────────────────
def flatten(doc: dict[str, Any]) -> list[tuple[str, int, str, Any]]:
    """{"XML:Copy1:Tag": v, "Nikon:Model": v} → [(组, 拷贝序号, 标签, 值)]（序号 0 = 第一份）。"""
    out: list[tuple[str, int, str, Any]] = []
    for k, v in (doc or {}).items():
        parts = str(k).split(":")
        if len(parts) == 2:
            grp, copy, tag = parts[0], 0, parts[1]
        elif len(parts) == 3 and re.fullmatch(r"Copy\d+", parts[1]):
            grp, copy, tag = parts[0], int(parts[1][4:]), parts[2]
        else:
            continue
        out.append((grp, copy, tag, v))
    return out


def _first(rows: list[tuple[str, int, str, Any]], grp: str, tag: str) -> Any:
    hits = sorted(((c, v) for g, c, t, v in rows if g == grp and t == tag and v not in (None, "")),
                  key=lambda x: x[0])         # 只按拷贝序号排（值可能是数字也可能是字符串）
    return hits[0][1] if hits else None


def _sony_items(rows: list[tuple[str, int, str, Any]]) -> dict[str, str]:
    """XML 的 AcquisitionRecord/Group/Item：同一拷贝序号的 ItemName 与 ItemValue 是一对。"""
    names = {c: str(v) for g, c, t, v in rows if g == "XML" and t == "AcquisitionRecordGroupItemName"}
    vals = {c: str(v) for g, c, t, v in rows if g == "XML" and t == "AcquisitionRecordGroupItemValue"}
    return {names[c].strip().lower(): vals[c].strip().lower() for c in names if c in vals}


def _fps_of(v: Any) -> float | None:
    """「119.88p」「23.98p」「59.94i」→ 帧率（隔行按场率 ÷ 2）。"""
    m = _FPS.match(str(v or ""))
    if not m:
        return None
    f = float(m.group(1))
    if (m.group(2) or "").lower() == "i":
        f /= 2
    return f if 0 < f < 10000 else None


def _int(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


# ── 规则 ──────────────────────────────────────────────────────────────
def _camera(rows: list[tuple[str, int, str, Any]], probe: dict[str, Any]) -> dict[str, Any] | None:
    cur = probe.get("camera") or {}
    for grp, mk_tag, md_tag, default_make in _CAMERA_SOURCES:
        model = mp._clean(_first(rows, grp, md_tag), 60)
        if not model:
            continue
        make = mp._clean(_first(rows, grp, mk_tag), 60) or default_make
        if not make and grp == "IFD0":
            continue
        if not make:
            # UserData 只有型号、没有厂商：官方表里只写型号的是 Canon 'CNMN' 与 DJI '©mdl'（non-standard-format DJI tag）
            # → 只有文件本身已推出是这两家（R1b 私有轨 / R1c 文件名）才沿用；推不出或是别家 = 不下结论
            if str(cur.get("brand") or "") not in ("canon", "dji"):
                continue
            make = str(cur.get("make") or cur.get("brand_label") or "")
        brand = mp.brand_of(make)
        if not brand or brand == "other":
            continue
        return mp._det(brand, "high", "R2", f"ExifTool {grp}:{md_tag}={model}", make=make, model=model)
    return None


def _sony_color(items: dict[str, str]) -> dict[str, Any] | None:
    gamma = items.get("capturegammaequation", "")
    prim = items.get("capturecolorprimaries", "")
    if not gamma:
        return None
    ev = f"ExifTool XML CaptureGammaEquation={gamma}" + (f" CaptureColorPrimaries={prim}" if prim else "")
    if gamma.startswith("s-log3"):
        if "cine" in gamma or prim == "s-gamut3-cine":
            return mp._det("slog3_sgamut3cine", "high" if prim else "medium", "R7", ev, family="log")
        if prim == "s-gamut3":
            return mp._det("slog3_sgamut3", "high", "R7", ev, family="log")
        return mp._det("slog3_sgamut3", "medium", "R7", ev, family="log")
    if gamma.startswith("s-log2"):
        return mp._det("slog2", "high", "R7", ev, family="log")
    if gamma.startswith("s-log"):
        return mp._det("log_other", "medium", "R7", ev, family="log")
    if gamma.startswith("hlg"):
        return mp._det("hlg", "high", "R7", ev, family="hdr")
    if gamma.startswith(_SONY_SDR):
        return mp._det("sdr", "medium", "R7", ev, family="sdr")
    return None


def _sony_speed(rows: list[tuple[str, int, str, Any]], probe: dict[str, Any]) -> dict[str, Any] | None:
    cap = _fps_of(_first(rows, "XML", "VideoFormatVideoFrameCaptureFps"))
    rec_raw = _first(rows, "XML", "VideoFormatVideoFrameFormatFps")
    fps = (probe.get("video") or {}).get("fps") or None
    rec = _fps_of(rec_raw) or (float(fps["value"]) if fps else None)
    if not cap or not rec:
        return None
    ev = f"ExifTool XML captureFps={_first(rows, 'XML', 'VideoFormatVideoFrameCaptureFps')} formatFps={rec_raw or rec}"
    if abs(cap - rec) > rec * 0.05:
        if probe.get("audio"):
            return None             # S&Q 不录声音：采集≠记录却有音轨 = 两个信号对不上，不下结论
        if cap > rec:
            return mp._det("already", "high", "R17", ev)
        return mp._det("timelapse", "high", "R18", ev)
    if fps and float(fps["value"]) >= mp.HIGH_FPS:
        return mp._det("slowmo", "high", "R15", ev, **mp._conform_target(fps))
    return None


def _canon_color(rows: list[tuple[str, int, str, Any]]) -> dict[str, Any] | None:
    ver = _int(_first(rows, "Canon", "CanonLogVersion"))
    if ver is None:
        return None
    sp = _int(_first(rows, "Canon", "ColorSpace2"))
    ev = f"ExifTool Canon:CanonLogVersion={ver}" + (f" ColorSpace2={_CANON_SPACE.get(sp, sp)}" if sp is not None else "")
    if ver in _CANON_LOG:
        val, conf, _lb = _CANON_LOG[ver]
        return mp._det(val, conf, "R8", ev, family="log")
    if ver == 0:
        return mp._det("sdr", "medium", "R8", ev, family="sdr")
    return None


def _pana_color(rows: list[tuple[str, int, str, Any]]) -> dict[str, Any] | None:
    st = _int(_first(rows, "Panasonic", "PhotoStyle"))
    if st is None:
        return None
    if st == 17:
        return mp._det("vlog", "high", "R9", "ExifTool Panasonic:PhotoStyle=17 (V-Log)", family="log")
    if st in _PANA_SDR:
        return mp._det("sdr", "medium", "R9", f"ExifTool Panasonic:PhotoStyle={st} ({_PANA_SDR[st]})", family="sdr")
    return None


def interpret(doc: dict[str, Any], probe: dict[str, Any]) -> dict[str, Any]:
    """ExifTool 一个文件的 JSON 对象 + 现有 probe → 要并入 detect 的轴（纯函数·可直接喂 JSON 夹具测）。"""
    rows = flatten(doc)
    out: dict[str, Any] = {}
    cam = _camera(rows, probe)
    if cam:
        out["camera"] = cam
    if probe.get("kind") != "video" or probe.get("partial"):
        return out                  # 读不出画面的视频 RAW / 全景原片：只补机型
    items = _sony_items(rows)
    color = _sony_color(items) or _canon_color(rows) or _pana_color(rows)
    brand = (cam or {}).get("value") or (probe.get("camera") or {}).get("brand") or ""
    cur = (probe.get("detect") or {}).get("color") or {}
    if color is None and brand == "nikon" and cur.get("value") == "unknown":
        src = "Nikon NCTG 读到机型" if cam and str(cam.get("evidence", "")).startswith("ExifTool Nikon:") else "Nikon 机型"
        color = mp._det("unknown", cur.get("conf") or "low", "R13", f"{src}，文件里没有可靠的 N-Log 标记",
                        family="unknown", suspect="nlog")
    if color:
        out["color"] = color
    speed = _sony_speed(rows, probe)
    if speed:
        out["speed"] = speed
    return out


async def read(path: Path, probe: dict[str, Any]) -> dict[str, Any] | None:
    """media_probe 的厂商读取器（异步）：只看视频；没有 exiftool / 超时 / 输出解不开 → None（当没读到）。"""
    if probe.get("kind") != "video":
        return None
    exe = shutil.which(EXIFTOOL)
    if not exe:
        return None
    try:
        _code, raw = await mp.run_capped(command(path, exe), TIMEOUT_S, limit=OUT_LIMIT)
    except (TimeoutError, OSError):
        return None
    try:
        data = json.loads(raw or b"[]")
    except ValueError:
        return None
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        return None
    doc = data[0]
    if doc.get("ExifTool:Error"):
        return None
    probe["vendor"] = {"tool": "exiftool", "version": str(doc.get("ExifTool:ExifToolVersion") or "")[:12]}
    return interpret(doc, probe) or None


__all__ = ["EXIFTOOL", "READ_ARGS", "WANT_TAGS", "available", "command", "flatten", "interpret", "read"]
