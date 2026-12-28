"""成片编码器：自动探测 → 试编确认 → 选路 → 不行回落 CPU（专业视频全做·调研「六」八步 / 附录 P8 §H.8、P11 §1.11）。

八步（本模块做 1–4、6、7·5「看素材」在 short_video 里按素材 ffprobe 决定解码链·8「构建矩阵」是 的镜像活）：1 看设备：
  /dev/nvidia0·/dev/nvidiactl（NVIDIA）、/dev/dxg（WSL / Docker Desktop on Windows 的 NVIDIA）、/dev/dri/renderD*（
  Intel / AMD / 部分 ARM 的 VA-API）、sys.platform=darwin（macOS 宿主·Docker on Mac 里用不到 VideoToolbox）。**一个设
  备都没有 → 直接回 CPU，不起任何子进程**（客户 main 容器现在没有 GPU：零开销）。2 看驱动：nvidia-smi（型号 / 驱动 /
  算力代号 → 按代判断能力）。3 看 VA-API：vainfo（有就记下来·只作排障参考）。
  4 看 ffmpeg 自己：主版本、编进来的硬件编码器、hevc_nvenc 支持的像素格式（有没有 p210/nv16 = 这个构建能不能做 4:2:2）。
  6 试编一小段：256×144 的 testsrc2 半秒，按「目标编码 × 位深」各试一次；**退出码 0 还不算，ffprobe 回读编码 / 像素格式 / profile
    必须对得上**（实测：hevc_nvenc 收到 yuv422p 时 ffmpeg 会自动转成别的格式照样「成功」）。结果按「ffmpeg 版本 + GPU 型号 + 驱动 +
    设备节点」缓存（进程内 + 临时目录 JSON），指纹一变就重试。
  7 回落：选路只在试编通过的硬件编码器里挑；成片中途硬件编码失败（会话打满 / 驱动出错）→ 记失败、整段改用 libx264/libx265 重做。

NVIDIA 4:2:2 / H.264 10bit：只有 Blackwell（RTX 50、RTX PRO Blackwell、DGX Spark GB10）有，而且要 FFmpeg ≥8.0 +
nv-codec-headers ≥13.0+ 驱动 ≥570；现镜像是 Debian FFmpeg 7.1.5 → 做不到，如实标「需要 升级」。平台交付本来就只要
4:2:0，这一项只影响相机 4:2:2素材的**硬件解码**。RTX Spark（N1X·Windows on Arm 笔记本）属于客户端 / 桌面侧，本期只在登
记表里写明，不做。

env：CONTENT_HWENC = auto（默认）| off（只用 CPU）| nvenc | qsv | vaapi（只试这一家）；CONTENT_HWENC_CACHE = 缓存文件路径。

第一步：两个「引擎」——local = main 自带的 Debian ffmpeg（以前的全部行为，一字不变）；remote = 渲染容器里的自编 FFmpeg
9.0.2（shared/render_remote）。成片模块用 `using("remote")` 包住一次成片，`select / hw_global_args / mark_failed /
detect` 就按渲染容器的设备与 ffmpeg 来判断；指纹另含「引擎 + buildconf 指纹 +许可档」，两个引擎的探测结果各缓存各的。
渲染容器里的新能力——H.264 10bit 硬编、H.264/HEVC 4:2:2 10bit 硬编、H.264/HEVC 4:2:2 10bit 硬解（`hw_caps`）——**只在真
实试编 / 试解并回读核对通过后才标可用**：硬编用 ffprobe 回读编码 / 像素格式 / profile；硬解强制 GPU 帧（hwdownload）再
与 CPU 解码逐字节比对。
"""
from __future__ import annotations

import contextlib
import glob
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

TARGETS: tuple[tuple[str, int], ...] = (("h264", 8), ("hevc", 8), ("hevc", 10))
SOFTWARE: dict[str, str] = {"h264": "libx264", "hevc": "libx265"}
# 硬件编码器候选（同一目标按这个顺序优先）
HW_ORDER: tuple[str, ...] = ("nvenc", "qsv", "vaapi", "videotoolbox", "amf")
HW_NAMES: dict[str, dict[str, str]] = {
    "nvenc": {"h264": "h264_nvenc", "hevc": "hevc_nvenc"},
    "qsv": {"h264": "h264_qsv", "hevc": "hevc_qsv"},
    "vaapi": {"h264": "h264_vaapi", "hevc": "hevc_vaapi"},
    "videotoolbox": {"h264": "h264_videotoolbox", "hevc": "hevc_videotoolbox"},
    "amf": {"h264": "h264_amf", "hevc": "hevc_amf"},
}
FAMILY_LABELS: dict[str, str] = {"cpu": "CPU 软件编码", "nvenc": "NVIDIA NVENC", "qsv": "Intel Quick Sync",
                                 "vaapi": "VA-API（Intel / AMD 核显）", "videotoolbox": "Apple VideoToolbox",
                                 "amf": "AMD AMF"}
# 全设备适配：系统页按「谁在加速」显示——NVIDIA / Intel / AMD / CPU。编码器家族 → 加速方；VA-API 两家都用，按驱动自报的
# 名字分（vaapi_vendor）；认不出的 VA-API 记 gpu（只说「显卡加速」不点名）。
ACCEL_OF_FAMILY: dict[str, str] = {"nvenc": "nvidia", "qsv": "intel", "vaapi": "gpu", "videotoolbox": "apple",
                                   "amf": "amd", "cpu": "cpu"}
# 专业名词（不含任何中文·界面直接显示）
FAMILY_TECH: dict[str, str] = {"nvenc": "NVENC", "qsv": "Quick Sync Video", "vaapi": "VA-API",
                               "videotoolbox": "VideoToolbox", "amf": "AMF", "cpu": "libx264 / libx265"}
_VA_DRIVER = re.compile(r"VAAPI driver:\s*(.+?)\.?\s*$", re.M)


def vaapi_vendor(driver: str) -> str:
    """VA-API 驱动自报的名字（ffmpeg -v verbose 的「VAAPI driver: …」）→ intel / amd / 空（认不出）。
    实际样子：「Intel iHD driver for Intel(R) Gen Graphics - 24.1.0 ()」「Mesa Gallium driver 25.0.7 for AMD Radeon RX 7600
    (radeonsi, navi33, LLVM 19.1.7, DRM 3.57, …)」。"""
    d = driver or ""
    if re.search(r"\bAMD\b|Radeon|radeonsi", d, re.I):
        return "amd"
    if re.search(r"\bIntel\b|\biHD\b|\bi965\b", d, re.I):
        return "intel"
    return ""


def accel_of(family: str, driver: str = "") -> str:
    """编码器家族（+ VA-API 驱动名）→ 加速方：nvidia / intel / amd / gpu（认不出厂商的 VA-API）/ apple / cpu。"""
    if family == "vaapi":
        return vaapi_vendor(driver) or "gpu"
    return ACCEL_OF_FAMILY.get(family, "cpu")

# 各家「画质档 → 画质参数」（尺度不同不能互换·映射是经验值【推断·需在样片上用 VMAF 标定=】）
CRF: dict[str, dict[str, int]] = {
    "libx264": {"standard": 20, "high": 18, "max": 16, "draft": 23},
    "libx265": {"standard": 23, "high": 21, "max": 19, "draft": 26},
    "nvenc": {"standard": 26, "high": 23, "max": 20, "draft": 28},
    "qsv": {"standard": 26, "high": 23, "max": 20, "draft": 28},
    "vaapi": {"standard": 26, "high": 23, "max": 20, "draft": 28},
    "videotoolbox": {"standard": 55, "high": 65, "max": 75, "draft": 50},
    "amf": {"standard": 26, "high": 23, "max": 20, "draft": 28},
}

# ── 芯片登记表（调研附录 P8 §H.1–H.7·只登记·判定用）──────────────────────────────────────
# where：container=能在我们的 Linux 容器里用；host_macos=只能在 macOS 宿主原生跑；client=客户端 / 桌面侧（本期不做）
CHIPS: list[dict[str, Any]] = [
    {"id": "cpu", "vendor": "cpu", "name": "CPU（FFmpeg 软件编码）", "where": "container",
     "h264_10": True, "h422": True, "hevc_10": True, "hevc_422": True, "av1_enc": True,
     "note": "镜像 FFmpeg 7.1.5：libx264 / libx265 / SVT-AV1 全格式都能编；慢"},
    {"id": "nv_turing", "vendor": "nvidia", "name": "NVIDIA Turing（RTX 20 / GTX 16 / T4）", "cc": (7.5,),
     "where": "container", "h264_10": False, "h422": False, "hevc_10": True, "hevc_422": False, "av1_enc": False,
     "note": "H.264 8bit、HEVC 8/10bit 4:2:0；没有 4:2:2"},
    {"id": "nv_ampere", "vendor": "nvidia", "name": "NVIDIA Ampere（RTX 30 / A 系列）", "cc": (8.0, 8.6, 8.7),
     "where": "container", "h264_10": False, "h422": False, "hevc_10": True, "hevc_422": False, "av1_enc": False,
     "note": "同 Turing；AV1 只能解码"},
    {"id": "nv_ada", "vendor": "nvidia", "name": "NVIDIA Ada（RTX 40 / L4 / L40）", "cc": (8.9,),
     "where": "container", "h264_10": False, "h422": False, "hevc_10": True, "hevc_422": False, "av1_enc": True,
     "note": "多了 AV1 编码；仍没有 4:2:2、没有 H.264 10bit"},
    {"id": "nv_blackwell", "vendor": "nvidia", "name": "NVIDIA Blackwell（RTX 50 / RTX PRO Blackwell）",
     "cc": (10.0, 10.3, 12.0), "where": "container", "h264_10": True, "h422": True, "hevc_10": True, "hevc_422": True,
     "av1_enc": True, "needs": "FFmpeg≥8.0 + nv-codec-headers≥13.0 + 驱动≥570",
     "note": "H.264 10bit、H.264/HEVC 4:2:2 10bit 硬编硬解；GeForce 每台合计 12 路会话"},
    {"id": "nv_dgx_spark", "vendor": "nvidia", "name": "NVIDIA DGX Spark（GB10 Grace Blackwell·arm64）", "cc": (12.1,),
     "where": "container", "h264_10": True, "h422": True, "hevc_10": True, "hevc_422": True, "av1_enc": True,
     "needs": "FFmpeg≥8.0 + nv-codec-headers 13.0.x（Spark 驱动 580/595，13.1 要求 ≥610）",
     "note": "1 编 1 解·并发不限·DGX OS（Ubuntu 24.04 arm64）预装 Container Toolkit"},
    {"id": "nv_rtx_spark", "vendor": "nvidia", "name": "NVIDIA RTX Spark（N1X·Windows on Arm 笔记本 / 小台式机）",
     "where": "client", "h264_10": True, "h422": True, "hevc_10": True, "hevc_422": True, "av1_enc": True,
     "note": "客户端 / 桌面侧（Windows on Arm），本期只登记不做；会话上限 12"},
    {"id": "intel", "vendor": "intel", "name": "Intel 核显 / Arc（Quick Sync / VA-API）", "where": "container",
     "h264_10": False, "h422": False, "hevc_10": True, "hevc_422": True, "av1_enc": True,
     "note": "H.264 只能 8bit 4:2:0；HEVC 4:2:2 10bit 解码 Ice Lake 起、编码 Tiger Lake 起；AV1 编码 Arc / Meteor Lake 起"},
    {"id": "amd", "vendor": "amd", "name": "AMD Radeon（VA-API）", "where": "container",
     "h264_10": False, "h422": False, "hevc_10": True, "hevc_422": False, "av1_enc": True,
     "note": "官方「All codecs are 4:2:0」；Linux 驱动 25.20 起不带 AMF，走 VA-API"},
    {"id": "apple", "vendor": "apple", "name": "Apple M 系列（VideoToolbox·Mac mini）", "where": "host_macos",
     "h264_10": False, "h422": False, "hevc_10": True, "hevc_422": False, "av1_enc": False,
     "note": "Docker on Mac 的容器里用不到（GPU 直通只支持 Windows + WSL2）→ 只能在 macOS 宿主原生跑（阶段 2「Mac 宿主助手」）"},
    {"id": "arm_soc", "vendor": "arm", "name": "瑞芯微 RK3588 / 骁龙 X Elite", "where": "client",
     "h264_10": False, "h422": False, "hevc_10": True, "hevc_422": False, "av1_enc": False,
     "note": "了解即可：RK3588 要 FFmpeg 8.1 的 rkmpp 编码器；骁龙走 V4L2"},
]
_NV_NAME_GEN: tuple[tuple[str, str], ...] = (
    (r"\bGB10\b|DGX Spark", "nv_dgx_spark"), (r"RTX\s*5\d{2,3}|Blackwell|\bB[12]00\b|RTX PRO \d{4} Blackwell", "nv_blackwell"),
    (r"RTX\s*4\d{2,3}|\bL4\b|\bL40|Ada", "nv_ada"), (r"RTX\s*3\d{2,3}|\bA(?:10|16|30|40|100|2|4000|5000|6000)\b",
                                                     "nv_ampere"),
    (r"RTX\s*2\d{2,3}|GTX\s*16\d{2}|\bT4\b|Quadro RTX", "nv_turing"),
)

_LOCK = threading.Lock()
_MEM: dict[str, Any] = {}       # 指纹 → 探测结果（进程内）
_TRIAL_TIMEOUT = 25.0
_TLS = threading.local()        # 本线程这次成片用哪个引擎（local / remote）


# ── 引擎（local = main 自带 ffmpeg·remote = 渲染容器）────────────────────────────────
def current_engine() -> str:
    return "remote" if getattr(_TLS, "engine", "local") == "remote" else "local"


def set_engine(engine: str) -> str:
    """设本线程的引擎，返回原来的。"""
    prev = current_engine()
    _TLS.engine = "remote" if engine == "remote" else "local"
    return prev


@contextlib.contextmanager
def using(engine: str) -> Iterator[str]:
    prev = set_engine(engine)
    try:
        yield current_engine()
    finally:
        set_engine(prev)


def _mode() -> str:
    m = (os.getenv("CONTENT_HWENC") or "auto").strip().lower()
    return m if m in ("auto", "off", *HW_ORDER) else "auto"


def _cache_path() -> Path:
    p = (os.getenv("CONTENT_HWENC_CACHE") or "").strip()
    return Path(p) if p else Path(tempfile.gettempdir()) / "lucia_hwenc_cache.json"


def _nvidia_smi() -> str | None:
    for c in (shutil.which("nvidia-smi"), "/usr/lib/wsl/lib/nvidia-smi", "/usr/bin/nvidia-smi"):
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


# ── 第 1 步：设备节点（只看文件系统·不起子进程）──────────────────────────────────────
def devices() -> dict[str, Any]:
    dri = sorted(glob.glob("/dev/dri/renderD*"))
    nv = os.path.exists("/dev/nvidiactl") or os.path.exists("/dev/nvidia0")
    dxg = os.path.exists("/dev/dxg") and _nvidia_smi() is not None
    return {"nvidia": bool(nv or dxg), "wsl_dxg": bool(dxg), "dri": dri, "darwin": sys.platform == "darwin"}


def _any_device(dev: dict[str, Any]) -> bool:
    return bool(dev.get("nvidia") or dev.get("dri") or dev.get("darwin"))


def _run(cmd: list[str], timeout: float) -> subprocess.CompletedProcess[bytes] | None:
    """本机起 ffmpeg / ffprobe / nvidia-smi / vainfo：一律经 media_subprocess（环境清洗 + 资源上限；媒体工具再加 seccomp）。"""
    from poc_pharma.shared import media_subprocess as msp
    try:
        p: subprocess.CompletedProcess[bytes] = msp.run(cmd, stdin=subprocess.DEVNULL, capture_output=True,
                                                        timeout=timeout, check=False)
        return p
    except (OSError, subprocess.SubprocessError):
        return None


# ── 第 2~4 步 ──────────────────────────────────────────────────────────
def _gpu_nvidia() -> dict[str, Any]:
    smi = _nvidia_smi()
    if not smi:
        return {}
    p = _run([smi, "--query-gpu=name,driver_version,compute_cap", "--format=csv,noheader"], 10)
    if p is None or p.returncode != 0:
        p = _run([smi, "--query-gpu=name,driver_version", "--format=csv,noheader"], 10)
    if p is None or p.returncode != 0:
        return {}
    line = (p.stdout.decode("utf-8", "replace").strip().splitlines() or [""])[0]
    parts = [x.strip() for x in line.split(",")]
    name = parts[0] if parts else ""
    drv = parts[1] if len(parts) > 1 else ""
    cc = None
    if len(parts) > 2:
        try:
            cc = float(parts[2])
        except ValueError:
            cc = None
    return {"vendor": "nvidia", "name": name, "driver": drv, "cc": cc, "chip": nvidia_chip(name, cc)}


def nvidia_chip(name: str, cc: float | None = None) -> str:
    """型号 / 算力 → 登记表里的代（先认型号名，再认算力代号）。"""
    for pat, cid in _NV_NAME_GEN:
        if re.search(pat, name or "", re.I):
            return cid
    if cc is not None:
        for row in CHIPS:
            if row["vendor"] == "nvidia" and cc in row.get("cc", ()):
                return str(row["id"])
        if cc >= 10.0:
            return "nv_blackwell"
    return "nv_unknown"


def _vainfo(node: str) -> list[str]:
    exe = shutil.which("vainfo")
    if not exe:
        return []
    p = _run([exe, "--display", "drm", "--device", node], 10)
    if p is None or p.returncode != 0:
        return []
    return sorted({m.group(0) for m in re.finditer(r"VAProfile\w+\s*:\s*VAEntrypoint\w+",
                                                     p.stdout.decode("utf-8", "replace"))})


_Runner = Callable[[list[str], float], "subprocess.CompletedProcess[bytes] | None"]


def ffmpeg_info() -> dict[str, Any]:
    return _ffmpeg_info_with(lambda cmd, t: _run(cmd, t))


def _ffmpeg_info_with(run: _Runner) -> dict[str, Any]:
    p = run(["ffmpeg", "-hide_banner", "-version"], 15)
    ver = ""
    if p is not None and p.returncode == 0:
        ver = (p.stdout.decode("utf-8", "replace").splitlines() or [""])[0]
    m = re.search(r"ffmpeg version n?(\d+)\.(\d+)", ver)
    major = int(m.group(1)) if m else 0
    minor = int(m.group(2)) if m else 0
    enc: set[str] = set()
    p2 = run(["ffmpeg", "-hide_banner", "-encoders"], 15)
    if p2 is not None and p2.returncode == 0:
        for line in p2.stdout.decode("utf-8", "replace").splitlines():
            parts = line.split()
            if len(parts) >= 2 and len(parts[0]) == 6 and parts[0][0] == "V":
                enc.add(parts[1])
    nv_pix: list[str] = []
    if "hevc_nvenc" in enc:
        p3 = run(["ffmpeg", "-hide_banner", "-h", "encoder=hevc_nvenc"], 15)
        if p3 is not None:
            mm = re.search(r"Supported pixel formats:\s*(.+)", p3.stdout.decode("utf-8", "replace"))
            nv_pix = mm.group(1).split() if mm else []
    return {"version": ver, "major": major, "minor": minor, "encoders": sorted(enc), "nvenc_pix": nv_pix}


def nvidia_422(chip: str, ff: dict[str, Any], driver: str = "") -> str:
    """N 卡 4:2:2 / H.264 10bit 判定：supported（硬件 + 构建都具备·仍以试编为准）/ need_stage1（硬件有、FFmpeg 构建不够）/
    unsupported（这一代硬件就没有）。"""
    row = next((r for r in CHIPS if r["id"] == chip), None)
    if row is None or not row.get("hevc_422"):
        return "unsupported"
    try:
        drv_ok = float((driver or "0").split(".")[0]) >= 570
    except ValueError:
        drv_ok = False
    has_pix = any(x in (ff.get("nvenc_pix") or []) for x in ("p210", "nv16", "p210le"))
    if int(ff.get("major") or 0) >= 8 and has_pix and drv_ok:
        return "supported"
    return "need_stage1"


# ── 第 6 步：试编 ───────────────────────────────────────────────────────
def _hw_global(family: str, dev: dict[str, Any]) -> list[str]:
    if family == "vaapi" and dev.get("dri"):
        return ["-vaapi_device", dev["dri"][0]]
    if family == "qsv":
        return ["-init_hw_device", "qsv=hw", "-filter_hw_device", "hw"]
    return []


def _pix(family: str, bit_depth: int) -> str:
    if family in ("nvenc", "qsv"):
        return "p010le" if bit_depth == 10 else "yuv420p" if family == "nvenc" else "nv12"
    if family == "vaapi":
        return "p010" if bit_depth == 10 else "nv12"
    if family == "videotoolbox":
        return "p010le" if bit_depth == 10 else "nv12"
    return "yuv420p10le" if bit_depth == 10 else "yuv420p"


def _expect_profile(codec: str, bit_depth: int, profile: str) -> bool:
    p = (profile or "").lower()
    if codec == "hevc":
        return ("main 10" in p) if bit_depth == 10 else (p == "main" or p.startswith("main") and "10" not in p)
    return "high" in p or "main" in p or "baseline" in p


def _trial(family: str, codec: str, bit_depth: int, dev: dict[str, Any], tmp: Path) -> tuple[bool, str]:
    name = HW_NAMES[family][codec]
    out = tmp / f"t_{name}_{bit_depth}.mp4"
    vf = f"format={_pix(family, bit_depth)}" + (",hwupload" if family in ("vaapi", "qsv") else "")
    rate = {"mode": "vbr", "target_mbps": 1.0, "max_mbps": 1.5, "buf_mbps": 3.0}
    args = codec_args(name, codec, bit_depth, "sdr", rate, gop=30, quality="high")
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *_hw_global(family, dev),
           "-f", "lavfi", "-i", "testsrc2=s=256x144:r=30:d=0.5", "-vf", vf, *args, "-frames:v", "15",
           "-an", str(out)]
    p = _run(cmd, _TRIAL_TIMEOUT)
    if p is None:
        return False, "trial timeout"
    if p.returncode != 0 or not out.is_file():
        return False, p.stderr.decode("utf-8", "replace")[-300:]
    q = _run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
              "stream=codec_name,pix_fmt,profile", "-of", "json", str(out)], 15)
    try:
        st = (json.loads(q.stdout or b"{}").get("streams") or [{}])[0] if q is not None else {}
    except ValueError:
        st = {}
    want_pix = ("yuv420p10le", "p010le") if bit_depth == 10 else ("yuv420p", "nv12", "yuvj420p")
    ok = (st.get("codec_name") == codec and st.get("pix_fmt") in want_pix
          and _expect_profile(codec, bit_depth, str(st.get("profile") or "")))
    return ok, "" if ok else f"output mismatch {st}"


def _fingerprint(dev: dict[str, Any], gpu: dict[str, Any], ff: dict[str, Any], mode: str,
                 extra: dict[str, Any] | None = None) -> str:
    d: dict[str, Any] = {"dev": dev, "gpu": {k: gpu.get(k) for k in ("name", "driver", "cc")},
                         "ff": ff.get("version"), "enc": [e for e in ff.get("encoders") or [] if not e.startswith("lib")],
                         "mode": mode}
    if extra:          # 渲染容器：引擎 + buildconf 指纹 + 许可档（本机引擎不带这项 → 指纹与以前逐字节相同）
        d["extra"] = extra
    raw = json.dumps(d, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:24]


def _load_file_cache() -> dict[str, Any]:
    try:
        d = json.loads(_cache_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_file_cache(fp: str, rep: dict[str, Any]) -> None:
    try:
        d = _load_file_cache()
        d = {k: v for k, v in d.items() if isinstance(v, dict)}
        d[fp] = rep
        if len(d) > 8:
            for k in sorted(d, key=lambda k: float(d[k].get("at") or 0))[: len(d) - 8]:
                d.pop(k, None)
        path = _cache_path()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _cpu_report(mode: str, dev: dict[str, Any], note: str) -> dict[str, Any]:
    return {"mode": mode, "hw": False, "devices": dev, "gpu": {}, "ffmpeg": {}, "family": "cpu",
            "label": FAMILY_LABELS["cpu"], "pick": {f"{c}_{b}": SOFTWARE[c] for c, b in TARGETS},
            "trials": {}, "nv_422": "", "notes": [note] if note else [], "at": time.time()}


def detect(force: bool = False) -> dict[str, Any]:
    """探测结果（带缓存）。没有任何 GPU 设备 / CONTENT_HWENC=off → 立刻回 CPU（不起子进程）。
    当前引擎是渲染容器（using("remote")）→ 按渲染容器的设备与 ffmpeg 探测（_detect_remote）。"""
    if current_engine() == "remote":
        return _detect_remote(force)
    mode = _mode()
    dev = devices()
    if mode == "off":
        return _cpu_report(mode, dev, "已按设置只用 CPU 编码")
    if not _any_device(dev):
        return _cpu_report(mode, dev, "")
    with _LOCK:
        gpu = _gpu_nvidia() if dev.get("nvidia") else {}
        ff = ffmpeg_info()
        fp = _fingerprint(dev, gpu, ff, mode)
        if not force:
            hit = _MEM.get(fp) or _load_file_cache().get(fp)
            if isinstance(hit, dict) and hit.get("pick"):
                _MEM[fp] = hit
                return hit
        fams = [f for f in HW_ORDER if mode in ("auto", f)]
        if not dev.get("nvidia"):
            fams = [f for f in fams if f != "nvenc"]
        if not dev.get("dri"):
            fams = [f for f in fams if f not in ("vaapi", "qsv")]
        if not dev.get("darwin"):
            fams = [f for f in fams if f != "videotoolbox"]
        fams = [f for f in fams if f != "amf" or sys.platform == "win32"]
        trials: dict[str, dict[str, Any]] = {}
        pick: dict[str, str] = {}
        tmp = Path(tempfile.mkdtemp(prefix="hwtrial_"))
        try:
            for codec, bd in TARGETS:
                key = f"{codec}_{bd}"
                pick[key] = SOFTWARE[codec]
                for fam in fams:
                    name = HW_NAMES[fam][codec]
                    if name not in ff.get("encoders", []):
                        continue
                    if fam == "nvenc" and gpu:
                        row = next((r for r in CHIPS if r["id"] == gpu.get("chip")), None)
                        if bd == 10 and codec == "h264" and not (row and row.get("h264_10")):
                            continue
                    ok, why = _trial(fam, codec, bd, dev, tmp)
                    trials.setdefault(key, {})[name] = {"ok": ok, "why": why[:200]}
                    if ok:
                        pick[key] = name
                        break
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        fam_used = next((f for f in HW_ORDER for v in pick.values() if v in HW_NAMES[f].values()), "cpu")
        notes: list[str] = []
        nv422 = ""
        if gpu:
            nv422 = nvidia_422(str(gpu.get("chip") or ""), ff, str(gpu.get("driver") or ""))
            if nv422 == "need_stage1":
                notes.append("这块 NVIDIA 卡支持 4:2:2 / H.264 10bit 硬件编解码，但镜像里的 FFmpeg "
                             f"{ff.get('major')}.{ff.get('minor')} 还用不上（需要阶段 1 升级：FFmpeg≥8.0 + nv-codec-headers≥13.0）")
        if dev.get("dri") and not any(v.endswith(("_vaapi", "_qsv")) for v in pick.values()):
            notes.append("有 /dev/dri 设备但 VA-API / Quick Sync 试编没通过，按 CPU 编码")
        rep = {"mode": mode, "hw": fam_used != "cpu", "devices": dev, "gpu": gpu,
               "ffmpeg": {k: ff.get(k) for k in ("version", "major", "minor")},
               "family": fam_used, "label": FAMILY_LABELS.get(fam_used, fam_used), "pick": pick, "trials": trials,
               "nv_422": nv422, "vaapi": _vainfo(dev["dri"][0]) if dev.get("dri") else [],
               "notes": notes, "at": time.time(), "fp": fp}
        _MEM[fp] = rep
        _save_file_cache(fp, rep)
        return rep


def select(codec: str, bit_depth: int, *, prefer: str = "auto") -> str:
    """目标编码 → 本机该用的编码器名（试编通过的硬件优先；prefer=cpu 只用软件）。"""
    sw = SOFTWARE.get(codec, "libx264")
    if prefer == "cpu":
        return sw
    try:
        rep = detect()
    except Exception:  # noqa: BLE001 探测本身出错 = 按 CPU
        log.exception("hw encoder detect failed")
        return sw
    return str((rep.get("pick") or {}).get(f"{codec}_{int(bit_depth)}") or sw)


def mark_failed(encoder: str, detail: str = "") -> None:
    """成片中途这个硬件编码器失败了：本进程与缓存里都把它判为不可用（下次直接走 CPU，指纹变了才会重试）。
    只记当前引擎的探测结果（渲染容器里 NVENC 失败不连带本机，反之亦然）。"""
    eng = current_engine()
    with _LOCK:
        for fp, rep in list(_MEM.items()):
            if str(rep.get("engine") or "local") != eng:
                continue
            pick = rep.get("pick") or {}
            changed = False
            for k, v in list(pick.items()):
                if v == encoder:
                    pick[k] = SOFTWARE[k.split("_")[0]]
                    rep.setdefault("trials", {}).setdefault(k, {})[encoder] = {"ok": False, "why": f"runtime: {detail[:160]}"}
                    changed = True
            if changed:
                rep["family"] = next((f for f in HW_ORDER for v in pick.values() if v in HW_NAMES[f].values()), "cpu")
                rep["hw"] = rep["family"] != "cpu"
                rep["label"] = FAMILY_LABELS.get(rep["family"], rep["family"])
                rep["accel"] = accel_of(rep["family"], str(rep.get("vaapi_driver") or ""))
                _save_file_cache(fp, rep)


def engine_supports(encoder: str) -> bool:
    """当前引擎的 ffmpeg 里有没有这个编码器。本机引擎恒 True（以前的行为）；渲染容器按探测到的编码器清单——
    lgpl 档没有 libx264/libx265，这台机器又没有试编通过的硬件编码时，成片模块据此把整条成片改回本机。"""
    if current_engine() != "remote":
        return True
    encs = detect().get("encoders")
    return not isinstance(encs, list) or encoder in encs


def family_of(encoder: str) -> str:
    for fam, names in HW_NAMES.items():
        if encoder in names.values():
            return fam
    return "cpu"


def is_hw(encoder: str) -> bool:
    return family_of(encoder) != "cpu"


def hw_global_args(encoder: str) -> list[str]:
    """硬件编码器要在输入前加的全局参数（VA-API 设备 / QSV 设备·渲染容器引擎用容器里的设备节点）。"""
    fam = family_of(encoder)
    if fam not in ("vaapi", "qsv"):
        return []
    return _hw_global(fam, devices() if current_engine() == "local" else _remote_devices())


def pix_fmt_for(encoder: str, bit_depth: int) -> str:
    return _pix(family_of(encoder), bit_depth)


def needs_upload(encoder: str) -> bool:
    return family_of(encoder) in ("vaapi", "qsv")


# ── 码率控制 × 编码器（附录 P11 §1.11·默认「画质优先 + 峰值封顶」）──────────────────────────
def _k(mbps: float) -> str:
    return f"{max(1, int(round(float(mbps) * 1000)))}k"


def x265_color(hdr: str) -> str:
    if hdr == "hlg":
        return "colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc:range=limited"
    if hdr == "pq":
        return ("colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:range=limited:hdr10=1:repeat-headers=1:"
                "master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1):max-cll=1000,400")
    return "colorprim=bt709:transfer=bt709:colormatrix=bt709:range=limited"


def codec_args(encoder: str, codec: str, bit_depth: int, hdr: str, rate: dict[str, Any], *, gop: int,
               quality: str = "high", draft: bool = False, threads: int = 2, preset: str = "") -> list[str]:
    """编码参数（-c:v 起）。rate = {mode: crf|vbr, quality?, target_mbps, max_mbps, buf_mbps}。CRF 模式=恒定画质 +
    maxrate/bufsize 封顶（x264/x265 两项都给才生效；NVENC 的 CQ 模式只认 maxrate）；vbr = 单遍平均码率 + 封顶（两遍需
    要把合成先落成中间文件）。"""
    fam = family_of(encoder)
    qkey = "draft" if draft else (rate.get("quality") or quality or "high")
    table = CRF.get(encoder) or CRF.get(fam) or CRF["libx264"]
    q = int(rate.get("crf") or table.get(str(qkey), table["high"]))
    mx, buf = float(rate.get("max_mbps") or 0), float(rate.get("buf_mbps") or 0)
    tgt = float(rate.get("target_mbps") or 0)
    vbr = rate.get("mode") == "vbr"
    cap = (["-maxrate", _k(mx), "-bufsize", _k(buf or mx * 2)] if mx > 0 else [])
    if encoder == "libx264":
        pr = preset or ("veryfast" if draft else "medium")
        out = ["-c:v", "libx264", "-preset", pr, "-profile:v", "high", "-threads", str(threads),
               "-g", str(gop), "-bf", "2", "-x264-params", "aq-mode=3"]
        out += (["-b:v", _k(tgt)] if vbr and tgt > 0 else ["-crf", str(q)]) + cap
        return out
    if encoder == "libx265":
        pr = preset or ("ultrafast" if draft else "fast")
        params = f"log-level=error:aq-mode=3:open-gop=0:bframes=2:pools={threads}:{x265_color(hdr)}"
        out = ["-c:v", "libx265", "-preset", pr, "-profile:v", "main10" if bit_depth == 10 else "main",
               "-g", str(gop), "-x265-params", params, "-tag:v", "hvc1"]
        out += (["-b:v", _k(tgt)] if vbr and tgt > 0 else ["-crf", str(q)]) + cap
        return out
    if fam == "nvenc":
        # H.264 10bit 只有渲染容器在 Blackwell 上试编通过才会选到 h264_nvenc（本机引擎永远不会）
        prof = ("main10" if bit_depth == 10 else "main") if codec == "hevc" else ("high10" if bit_depth == 10 else "high")
        out = ["-c:v", encoder, "-preset", "p5", "-tune", "hq", "-profile:v", prof, "-g", str(gop), "-bf", "2",
               "-spatial-aq", "1"]
        if vbr and tgt > 0:
            out += ["-rc", "vbr", "-b:v", _k(tgt)] + cap
        else:
            out += ["-rc", "vbr", "-cq", str(q), "-b:v", "0"] + (["-maxrate", _k(mx)] if mx > 0 else [])
        if codec == "hevc":
            out += ["-tag:v", "hvc1"]
        return out
    if fam == "qsv":
        prof = ("main10" if bit_depth == 10 else "main") if codec == "hevc" else "high"
        out = ["-c:v", encoder, "-preset", "medium", "-profile:v", prof, "-g", str(gop), "-bf", "2",
               "-b:v", _k(tgt or mx / 1.5 or 8)] + cap
        return out + (["-tag:v", "hvc1"] if codec == "hevc" else [])
    if fam == "vaapi":
        prof = ("main10" if bit_depth == 10 else "main") if codec == "hevc" else "high"
        out = ["-c:v", encoder, "-profile:v", prof, "-g", str(gop), "-bf", "2", "-rc_mode", "VBR",
               "-b:v", _k(tgt or mx / 1.5 or 8)] + cap
        return out + (["-tag:v", "hvc1"] if codec == "hevc" else [])
    if fam == "videotoolbox":
        out = ["-c:v", encoder, "-allow_sw", "0", "-g", str(gop), "-b:v", _k(tgt or mx / 1.5 or 8)]
        if mx > 0:
            out += ["-maxrate", _k(mx)]
        if codec == "hevc":
            out += ["-profile:v", "main10" if bit_depth == 10 else "main", "-tag:v", "hvc1"]
        return out
    if fam == "amf":
        out = ["-c:v", encoder, "-rc", "qvbr", "-qvbr_quality_level", str(q), "-g", str(gop)] + cap
        return out
    raise ValueError(f"unknown encoder {encoder}")


def status() -> dict[str, Any]:
    """给界面 / 厂商排障看的摘要（不含路径以外的敏感信息·没有 GPU 时不起子进程）。"""
    rep = detect()
    gpu = rep.get("gpu") or {}
    chip = next((r for r in CHIPS if r["id"] == gpu.get("chip")), None)
    fam = str(rep.get("family") or "cpu")
    return {"family": rep.get("family"), "label": rep.get("label"), "hw": bool(rep.get("hw")),
            "accel": str(rep.get("accel") or accel_of(fam, str(rep.get("vaapi_driver") or ""))),
            "tech": FAMILY_TECH.get(fam, ""),
            "gpu": gpu.get("name") or "", "chip": chip["name"] if chip else "", "pick": rep.get("pick") or {},
            "nv_422": rep.get("nv_422") or "", "notes": list(rep.get("notes") or []), "mode": rep.get("mode"),
            "engine": rep.get("engine") or "local",
            "hw_caps": {k: bool(v.get("ok")) for k, v in (rep.get("hw_caps") or {}).items()}}


# ── 渲染容器引擎（第一步）────────────────────────────────────────────────
# 新能力（只在渲染容器引擎下试·本机 Debian 7.1.5 没有 nv-codec-headers 13 根本编不出）：
#   键、编码器、编码、输入像素格式、-profile:v、回读应得的像素格式、回读 profile 应含（小写）
HW_CAPS_ENC: tuple[tuple[str, str, str, str, str, tuple[str, ...], str], ...] = (
    ("h264_10_enc", "h264_nvenc", "h264", "p010le", "high10", ("yuv420p10le",), "high 10"),
    ("h264_422_10_enc", "h264_nvenc", "h264", "p210le", "high422", ("yuv422p10le",), "4:2:2"),
    ("hevc_422_10_enc", "hevc_nvenc", "hevc", "p210le", "rext", ("yuv422p10le",), "rext"),
)
# 硬解：键、编码、样片像素格式、样片用的 CPU 编码器与 profile、GPU 帧下载格式
HW_CAPS_DEC: tuple[tuple[str, str, str, str, str, str], ...] = (
    ("hevc_10_dec", "hevc", "yuv420p10le", "libx265", "main10", "p010le"),        # 对照：Ada/Ampere 也有
    ("hevc_422_10_dec", "hevc", "yuv422p10le", "libx265", "main422-10", "p210le"),
    ("h264_422_10_dec", "h264", "yuv422p10le", "libx264", "high422", "p210le"),
)
# 样片没有 CPU 编码器时（lgpl 档没有 x264/x265）改用刚试编通过的硬件编码器出样片
_DEC_SAMPLE_HW: dict[str, tuple[str, str, str, str]] = {
    "hevc_10_dec": ("hevc_nvenc", "main10", "p010le", ""),
    "hevc_422_10_dec": ("hevc_nvenc", "rext", "p210le", "hevc_422_10_enc"),
    "h264_422_10_dec": ("h264_nvenc", "high422", "p210le", "h264_422_10_enc"),
}


_WHY = re.compile(r"not supported|lacking required|No capable devices|Cannot load|minimum required|"
                  r"Invalid argument|Function not implemented|Impossible to convert", re.I)


def _why(stderr: bytes) -> str:
    """失败原因：先找驱动 / 硬件说的那一句（「YUV422P not supported」「Hardware is lacking…」），找不到取最后一行。"""
    lines = [ln.strip() for ln in stderr.decode("utf-8", "replace").splitlines() if ln.strip()]
    hit = next((ln for ln in lines if _WHY.search(ln)), lines[-1] if lines else "")
    return re.sub(r"^\[[^\]]*\]\s*", "", hit)[:200]


def _rrun(cmd: list[str], timeout: float, input: bytes | None = None) -> subprocess.CompletedProcess[bytes] | None:
    from poc_pharma.shared import render_remote as rr
    try:
        return rr.run(cmd, timeout=timeout, input=input)
    except (rr.RemoteError, subprocess.TimeoutExpired, OSError):
        return None


def _norm_dev(raw: Any) -> dict[str, Any]:
    d = raw if isinstance(raw, dict) else {}
    dri = [str(x) for x in (d.get("dri") or []) if isinstance(x, str) and x.startswith("/dev/dri/")]
    return {"nvidia": bool(d.get("nvidia")), "wsl_dxg": bool(d.get("wsl_dxg")), "dri": dri, "darwin": False}


def _remote_devices() -> dict[str, Any]:
    from poc_pharma.shared import render_remote as rr
    return _norm_dev((rr.info() or {}).get("devices"))


def _vaapi_driver_remote(dev: dict[str, Any]) -> str:
    """渲染容器里 VA-API 驱动自报的名字（初始化一次 VA-API 设备·-v verbose 会打出「VAAPI driver: …」）。拿不到 = 空。"""
    if not dev.get("dri"):
        return ""
    p = _rrun(["ffmpeg", "-hide_banner", "-v", "verbose", *_hw_global("vaapi", dev), "-f", "lavfi",
               "-i", "nullsrc=s=64x64:d=0.04", "-frames:v", "1", "-f", "null", "-"], 15)
    if p is None:
        return ""
    m = _VA_DRIVER.search(p.stderr.decode("utf-8", "replace"))
    return m.group(1).strip()[:160] if m else ""


def _probe_stream(data: bytes, demuxer: str) -> dict[str, Any]:
    q = _rrun(["ffprobe", "-v", "error", "-f", demuxer, "-i", "pipe:0", "-select_streams", "v:0", "-show_entries",
               "stream=codec_name,pix_fmt,profile", "-of", "json"], 15, input=data)
    try:
        st = (json.loads(q.stdout or b"{}").get("streams") or [{}])[0] if q is not None and q.returncode == 0 else {}
    except ValueError:
        st = {}
    return st if isinstance(st, dict) else {}


def _trial_remote(family: str, codec: str, bit_depth: int, dev: dict[str, Any]) -> tuple[bool, str]:
    """与 _trial 同一套规格（256×144·半秒·同一组编码参数），只是在渲染容器里跑：输出走管道（分片 MP4），
    ffprobe 从管道回读编码 / 像素格式 / profile。"""
    name = HW_NAMES[family][codec]
    vf = f"format={_pix(family, bit_depth)}" + (",hwupload" if family in ("vaapi", "qsv") else "")
    rate = {"mode": "vbr", "target_mbps": 1.0, "max_mbps": 1.5, "buf_mbps": 3.0}
    args = codec_args(name, codec, bit_depth, "sdr", rate, gop=30, quality="high")
    p = _rrun(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *_hw_global(family, dev),
               "-f", "lavfi", "-i", "testsrc2=s=256x144:r=30:d=0.5", "-vf", vf, *args, "-frames:v", "15", "-an",
               "-f", "mp4", "-movflags", "frag_keyframe+empty_moov", "pipe:1"], _TRIAL_TIMEOUT)
    if p is None:
        return False, "trial timeout / render container unavailable"
    if p.returncode != 0 or not p.stdout:
        return False, _why(p.stderr)
    st = _probe_stream(p.stdout, "mov")
    want_pix = ("yuv420p10le", "p010le") if bit_depth == 10 else ("yuv420p", "nv12", "yuvj420p")
    ok = (st.get("codec_name") == codec and st.get("pix_fmt") in want_pix
          and _expect_profile(codec, bit_depth, str(st.get("profile") or "")))
    return ok, "" if ok else f"output mismatch {st}"


def _cap_encode(key: str, dev: dict[str, Any]) -> dict[str, Any]:
    row = next(r for r in HW_CAPS_ENC if r[0] == key)
    _k, enc, codec, in_pix, prof, want_pix, want_prof = row
    p = _rrun(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
               "-i", "testsrc2=s=256x144:r=30:d=0.5", "-vf", f"format={in_pix}", "-c:v", enc, "-preset", "p5",
               "-profile:v", prof, "-b:v", "1M", "-frames:v", "15", "-an",
               "-f", "mp4", "-movflags", "frag_keyframe+empty_moov", "pipe:1"], _TRIAL_TIMEOUT)
    if p is None:
        return {"ok": False, "encoder": enc, "why": "trial timeout / render container unavailable"}
    if p.returncode != 0 or not p.stdout:
        return {"ok": False, "encoder": enc, "why": _why(p.stderr)}
    st = _probe_stream(p.stdout, "mov")
    ok = (st.get("codec_name") == codec and st.get("pix_fmt") in want_pix
          and want_prof in str(st.get("profile") or "").lower())
    return {"ok": ok, "encoder": enc, "why": "" if ok else f"output mismatch {st}"[:200]}


def _cap_decode(key: str, ff: dict[str, Any], caps: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """硬解：先出一段样片（CPU 编码器；lgpl 档没有就用试编通过的 NVENC），再 CPU 解一遍、GPU 强制解一遍（hwdownload：
    回落成软件解码时这一步必然报错），两份原始帧逐字节相同才算可用。"""
    row = next(r for r in HW_CAPS_DEC if r[0] == key)
    _k, codec, src_pix, sw_enc, sw_prof, dl_pix = row
    encs = set(ff.get("encoders") or [])
    if sw_enc in encs:
        enc_args = ["-pix_fmt", src_pix, "-c:v", sw_enc, "-profile:v", sw_prof]
        if sw_enc == "libx265":
            enc_args += ["-x265-params", "log-level=error"]
    else:
        hw_enc, hw_prof, hw_pix, need = _DEC_SAMPLE_HW[key]
        if hw_enc not in encs or (need and not (caps.get(need) or {}).get("ok")):
            return {"ok": False, "why": "no encoder for the test sample"}
        enc_args = ["-vf", f"format={hw_pix}", "-c:v", hw_enc, "-profile:v", hw_prof, "-b:v", "1M"]
    sample = _rrun(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                    "-i", "testsrc2=s=256x144:r=30:d=0.4", *enc_args, "-frames:v", "12", "-an", "-f", codec,
                    "pipe:1"], _TRIAL_TIMEOUT)
    if sample is None or sample.returncode != 0 or not sample.stdout:
        return {"ok": False, "why": "sample encode failed"}
    ref = _rrun(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", codec, "-i", "pipe:0",
                 "-f", "rawvideo", "-pix_fmt", dl_pix, "pipe:1"], _TRIAL_TIMEOUT, input=sample.stdout)
    hw = _rrun(["ffmpeg", "-hide_banner", "-loglevel", "error", "-hwaccel", "cuda", "-hwaccel_output_format", "cuda",
                "-f", codec, "-i", "pipe:0", "-vf", f"hwdownload,format={dl_pix}", "-f", "rawvideo", "pipe:1"],
               _TRIAL_TIMEOUT, input=sample.stdout)
    if ref is None or ref.returncode != 0 or not ref.stdout:
        return {"ok": False, "why": "software reference decode failed"}
    if hw is None or hw.returncode != 0:
        why = "" if hw is None else _why(hw.stderr)
        return {"ok": False, "why": why or "hardware decode failed"}
    ok = hw.stdout == ref.stdout
    return {"ok": ok, "why": "" if ok else f"decoded frames differ ({len(hw.stdout)} vs {len(ref.stdout)} bytes)"}


def hw_caps_remote(dev: dict[str, Any], gpu: dict[str, Any], ff: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """渲染容器里的 NVIDIA 新能力，逐项真试（不看登记表下结论：登记表只用来写说明）。"""
    if not dev.get("nvidia") or "hevc_nvenc" not in (ff.get("encoders") or []):
        return {}
    caps: dict[str, dict[str, Any]] = {}
    if int(ff.get("major") or 0) < 8 or not any(x in (ff.get("nvenc_pix") or []) for x in ("p210", "p210le")):
        why = "ffmpeg build lacks nv-codec-headers 13 (4:2:2 / H.264 10bit)"
        return {k: {"ok": False, "why": why} for k in hw_cap_keys()}
    for enc_row in HW_CAPS_ENC:
        caps[enc_row[0]] = _cap_encode(enc_row[0], dev)
    for dec_row in HW_CAPS_DEC:
        caps[dec_row[0]] = _cap_decode(dec_row[0], ff, caps)
    return caps


def hw_cap_keys() -> list[str]:
    return [r[0] for r in HW_CAPS_ENC] + [r[0] for r in HW_CAPS_DEC]


def _detect_remote(force: bool = False) -> dict[str, Any]:
    from poc_pharma.shared import render_remote as rr
    mode = _mode()
    inf = rr.info() or {}
    dev = _norm_dev(inf.get("devices"))
    if not inf:
        rep = _cpu_report(mode, dev, "渲染容器不可用，按 CPU 编码")
        rep["engine"] = "remote"
        return rep
    raw_ff, raw_gpu = inf.get("ffmpeg"), inf.get("gpu")
    rff: dict[str, Any] = raw_ff if isinstance(raw_ff, dict) else {}
    g: dict[str, Any] = raw_gpu if isinstance(raw_gpu, dict) else {}
    gpu: dict[str, Any] = {}
    if dev.get("nvidia") and isinstance(g.get("name"), str) and g.get("name"):
        cc = g.get("cc") if isinstance(g.get("cc"), (int, float)) else None
        gpu = {"vendor": "nvidia", "name": g["name"], "driver": str(g.get("driver") or ""), "cc": cc,
               "chip": nvidia_chip(g["name"], cc)}
    with _LOCK:
        # 指纹只用代理报的「版本 + buildconf 指纹 + 许可档」（编码器清单由构建决定）：命中缓存时一个进程都不起
        extra = {"engine": "remote", "build": str(rff.get("buildconf_sha256") or ""), "license": rff.get("license")}
        fp = _fingerprint(dev, gpu, {"version": rff.get("version"), "encoders": []}, mode, extra)
        if not force:
            hit = _MEM.get(fp) or _load_file_cache().get(fp)
            if isinstance(hit, dict) and hit.get("pick"):
                _MEM[fp] = hit
                return hit
        ff = _ffmpeg_info_with(lambda cmd, t: _rrun(cmd, t))
        if mode == "off":
            rep = _cpu_report(mode, dev, "已按设置只用 CPU 编码")
            rep.update(engine="remote", encoders=list(ff.get("encoders") or []), fp=fp)
            _MEM[fp] = rep
            return rep
        fams = [f for f in HW_ORDER if mode in ("auto", f) and f not in ("videotoolbox", "amf")]
        if not dev.get("nvidia"):
            fams = [f for f in fams if f != "nvenc"]
        if not dev.get("dri"):
            fams = [f for f in fams if f not in ("vaapi", "qsv")]
        trials: dict[str, dict[str, Any]] = {}
        pick: dict[str, str] = {}
        for codec, bd in TARGETS:
            key = f"{codec}_{bd}"
            pick[key] = SOFTWARE[codec]
            for fam in fams:
                name = HW_NAMES[fam][codec]
                if name not in ff.get("encoders", []):
                    continue
                ok, why = _trial_remote(fam, codec, bd, dev)
                trials.setdefault(key, {})[name] = {"ok": ok, "why": why[:200]}
                if ok:
                    pick[key] = name
                    break
        caps = hw_caps_remote(dev, gpu, ff) if "nvenc" in fams else {}
        if (caps.get("h264_10_enc") or {}).get("ok"):
            pick["h264_10"] = "h264_nvenc"
        fam_used = next((f for f in HW_ORDER for v in pick.values() if v in HW_NAMES[f].values()), "cpu")
        # VA-API 是 Intel 还是 AMD：问驱动自己（只有 VA-API 试编通过、真的会用到它时才问）
        va_drv = _vaapi_driver_remote(dev) if fam_used == "vaapi" else ""
        notes: list[str] = []
        nv422 = ""
        if gpu:
            nv422 = nvidia_422(str(gpu.get("chip") or ""), ff, str(gpu.get("driver") or ""))
            if nv422 == "supported" and not all((caps.get(k) or {}).get("ok")
                                                for k in ("hevc_422_10_enc", "hevc_422_10_dec")):
                notes.append("这块 NVIDIA 卡按登记表支持 4:2:2，但渲染容器里试编 / 试解没有通过，4:2:2 素材按 CPU 处理")
        if dev.get("dri") and not any(v.endswith(("_vaapi", "_qsv")) for v in pick.values()):
            notes.append("有 /dev/dri 设备但 VA-API / Quick Sync 试编没通过，按 CPU 编码")
        rep = {"mode": mode, "hw": fam_used != "cpu", "devices": dev, "gpu": gpu,
               "ffmpeg": {**{k: ff.get(k) for k in ("version", "major", "minor")}, "license": rff.get("license"),
                          "build": rff.get("buildconf_sha256")},
               "encoders": list(ff.get("encoders") or []),
               "family": fam_used, "label": FAMILY_LABELS.get(fam_used, fam_used), "pick": pick, "trials": trials,
               "hw_caps": caps, "nv_422": nv422, "vaapi": [], "notes": notes, "at": time.time(), "fp": fp,
               "engine": "remote", "accel": accel_of(fam_used, va_drv), "vaapi_driver": va_drv}
        _MEM[fp] = rep
        _save_file_cache(fp, rep)
        return rep
