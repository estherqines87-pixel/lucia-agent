"""Log 素材自动还原 v2（专业视频）。

成片时把相机 Log 素材（S-Log3 / V-Log / D-Log / Canon Log 2·3 / Apple Log·Log 2 / Blackmagic Film Gen5）转成 Rec.709：
用渲染容器里自编 FFmpeg 9.0.2 的 `ocio` 滤镜 + OpenColorIO 2.6 **内置** studio 配置的数学变换——**不分发任何 LUT 文件**
（厂商 LUT 多数协议禁止分发·调研报告 I-13）。主镜像的 ffmpeg 也是同一份自编 9.0.2（带 `ocio`），但还原仍只在渲染容器里
跑（short_video._log_gate 只认远程引擎）——本机路径行为与以前逐字节相同，要不要放开另议。

谁说了算（顺序）：
1. 用户自己上传了 .cube LUT 且套到这段 → 用用户的 LUT（content_jobs 照旧放进 shot["lut"]·成片模块优先走 LUT）；
2. 素材识别合并结果（media_library.effective_for·人工 > 同机型记忆 > 自动）色彩是 Log，且
   **人工点选 / 同机型记忆**，或**自动识别高置信** → 自动还原（shot["log"] = 色彩键）；
   自动识别中 / 低置信（「疑似 Log」）→ 不还原，只在界面提示「确认是 Log 后可自动还原」；
3. OCIO 内置配置里没有的 Log（D-Log M / N-Log / S-Log2 / 初代 Canon Log / F-Log / I-Log / 其他）→ 不还原，提示上传 LUT；
4. 渲染容器不在（或成片中途改本机重做）→ 原样出（与以前一样）+ 成片警告一句。

观感（LOG_LOOK·默认见 DEFAULT_LOOK）：
- camera709 = OCIO「Camera Rec.709」直出：场景线性 → BT.709 相机 OETF。中灰 18% → 码值约 105，颜色最「正」，
  **不做色调映射**：场景线性 1.0 以上（中灰以上约 2.5 档）全部削顶成白。
- soft709  = 同 camera709，但在场景线性里先用 FFmpeg `tonemap=mobius` 加一段高光肩部（param=0.5：中灰以上 1.5 档内
  原样不动；以上压进剩下的码值；peak=16≈中灰以上 6.5 档全保留；超过 2.0 的高光逐渐去饱和防止颜色怪）——
  中间调与 camera709 逐值相同，高光不再一刀切。
- aces_sdr = OCIO 显示变换「Rec.1886 Rec.709 - Display / ACES 2.0 - SDR 100 nits (Rec.709)」：有色调映射、高光细节多，
  但中灰压到约 98、整体偏暗偏淡（黄色最明显）。

输入取值口径：OCIO 内置相机曲线吃「码值 ÷ 最大码值」（如 S-Log3 18% 灰 = 420/1023；Canon Log 的常数也按这个口径换算过·
colour-science 文档：IRE→CV 需 full_to_legal）。相机文件多标「有限范围」，所以 YUV→RGB 这一步按全范围取（不把 64–940 拉开），
否则黑位会被压到更黑、整体对比偏大。矩阵按素材标记（没标 = BT.709；Apple Log 一般标 BT.2020）。

配置固定成 `studio-config-v5.0.0_aces-v2.1_ocio-v2.6`（不写 studio-config-latest：OCIO 升级后 latest 会悄悄换配置、观
感跟着变）。FFmpeg 滤镜参数里 `ocio://` 的冒号在单引号里还要再转义一次（`ocio\\://`）。
"""
from __future__ import annotations

import os
from typing import Any

OCIO_CONFIG = "ocio://studio-config-v5.0.0_aces-v2.1_ocio-v2.6"
_CFG_ARG = OCIO_CONFIG.replace("ocio://", "ocio\\://", 1)     # 写进滤镜参数的形式（冒号转义）

# 色彩键（media_probe.COLOR_OPTS）→ OCIO studio-config v5 里的色彩空间原名
OCIO_SPACES: dict[str, str] = {
    "slog3_sgamut3cine": "S-Log3 S-Gamut3.Cine",
    "slog3_sgamut3": "S-Log3 S-Gamut3",
    "vlog": "V-Log V-Gamut",
    "dlog": "D-Log D-Gamut",
    "clog2": "CanonLog2 CinemaGamut D55",
    "clog3": "CanonLog3 CinemaGamut D55",
    "apple_log": "Apple Log",
    "apple_log2": "Apple Log 2",
    "bmd_film": "BMDFilm WideGamut Gen5",
}
# OCIO 内置配置里没有的 Log：只能用用户自己上传的 LUT（我们不分发）
NEED_LUT: frozenset[str] = frozenset({"slog2", "clog", "nlog", "dlog_m", "flog", "flog2", "ilog", "log_other"})
# 「疑似 Log」（自动识别看出来可能是 Log、但没有可靠标识）：media_probe 的 suspect 取值
SUSPECT_KEYS: frozenset[str] = frozenset({"log", "apple_log", "nlog"})

_SCENE_LINEAR = "Linear Rec.709 (sRGB)"
_DISPLAY = "Rec.1886 Rec.709 - Display"
_ACES_SDR_VIEW = "ACES 2.0 - SDR 100 nits (Rec.709)"
# 观感键 → 显示名（中文原文·界面 t() 译）
LOOKS: dict[str, str] = {
    "soft709": "Rec.709（柔和高光）",
    "camera709": "Rec.709（相机直出）",
    "aces_sdr": "ACES 2.0 SDR（电影感色调映射）",
}
DEFAULT_LOOK = "soft709"
SOFT_PARAM = 0.5     # mobius 起压点（场景线性·中灰 0.18 以上约 1.5 档）
SOFT_PEAK = 16.0     # 压到白的场景线性值（中灰以上约 6.5 档）
SOFT_DESAT = 2.0     # 场景线性超过 2.0 的高光逐渐去饱和（FFmpeg tonemap 默认值）


def look() -> str:
    """当前观感（env LOG_LOOK·不认识的值回默认）。"""
    v = (os.getenv("LOG_LOOK") or "").strip().lower()
    return v if v in LOOKS else DEFAULT_LOOK


def space_of(color_key: str) -> str | None:
    return OCIO_SPACES.get(str(color_key or ""))


def _q(s: str) -> str:
    """滤镜参数里的单引号值（名字里只有字母数字空格 . - ( ) 与 /·不含引号 / 冒号 / 逗号——登记表锁住）。"""
    return f"'{s}'"


def ocio_chain(color_key: str, matrix: str = "bt709", look_key: str | None = None) -> list[str] | None:
    """Log → Rec.709 的滤镜段（解码后、缩放前）；这个色彩键没有内置变换 → None。
    输出是浮点 RGB（gbrpf32le·Rec.709 BT.1886 编码·0~1），后面的缩放 / 裁切 / 转 rgb24·rgb48 照旧。"""
    space = space_of(color_key)
    if space is None:
        return None
    lk = look_key if look_key in LOOKS else look()
    m = "bt2020" if str(matrix).startswith("bt2020") else "bt709"
    cfg = f"config={_q(_CFG_ARG)}"
    head = [f"scale=in_color_matrix={m}:in_range=pc:out_range=pc", "format=gbrpf32le"]
    if lk == "aces_sdr":
        return [*head, f"ocio={cfg}:input={_q(space)}:display={_q(_DISPLAY)}:view={_q(_ACES_SDR_VIEW)}"]
    if lk == "camera709":
        return [*head, f"ocio={cfg}:input={_q(space)}:output={_q('Camera Rec.709')}"]
    # soft709：场景线性里加高光肩部，再按 Camera Rec.709 编码（中间调与 camera709 相同）
    return [*head, f"ocio={cfg}:input={_q(space)}:output={_q(_SCENE_LINEAR)}",
            "setparams=color_trc=linear:colorspace=bt709:color_primaries=bt709",
            f"tonemap=tonemap=mobius:param={SOFT_PARAM}:peak={SOFT_PEAK}:desat={SOFT_DESAT}",
            f"ocio={cfg}:input={_q(_SCENE_LINEAR)}:output={_q('Camera Rec.709')}"]


def decide(color: dict[str, Any] | None) -> dict[str, Any]:
    """一个视频素材的色彩合并结果（media_probe.resolve 的 color 轴）→ 该怎么处理 Log：
    {"state": "auto" | "need_lut" | "confirm" | "suspect" | "none", "key": 色彩键}。
    auto = 渲染容器在时自动还原（人工点选 / 同机型记忆 / 自动识别高置信 且 OCIO 有内置变换）；
    need_lut = 是 Log 但 OCIO 没有内置变换（要用户自己的 LUT）；confirm = 自动识别是 Log 但置信不够高（确认后自动还原）；
    suspect = 自动识别「疑似 Log」（色彩待确认）。"""
    c = color if isinstance(color, dict) else {}
    key = str(c.get("value") or "")
    fam = str(c.get("family") or "")
    if fam == "log":
        if key in NEED_LUT or space_of(key) is None:
            return {"state": "need_lut", "key": key}
        trusted = str(c.get("source") or "auto") in ("manual", "remembered") or str(c.get("conf") or "") == "high"
        return {"state": "auto" if trusted else "confirm", "key": key}
    if fam == "unknown" and str(c.get("source") or "auto") == "auto" and str(c.get("suspect") or "") in SUSPECT_KEYS:
        return {"state": "suspect", "key": str(c.get("suspect"))}
    return {"state": "none", "key": key}


def public() -> dict[str, Any]:
    """给界面 / 系统页：当前观感、可选观感、能自动还原的 Log 种类（显示名由 media_probe.COLOR_OPTS 给）。"""
    return {"look": look(), "looks": [{"key": k, "label": v} for k, v in LOOKS.items()],
            "auto_keys": list(OCIO_SPACES), "need_lut_keys": sorted(NEED_LUT), "config": OCIO_CONFIG}


__all__ = ["DEFAULT_LOOK", "LOOKS", "NEED_LUT", "OCIO_CONFIG", "OCIO_SPACES", "SUSPECT_KEYS", "decide", "look",
           "ocio_chain", "public", "space_of"]
