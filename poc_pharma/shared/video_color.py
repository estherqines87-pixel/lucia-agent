"""成片合成用的色彩换算（numpy·专业视频全做）。

成片画面在 numpy 里逐帧合成（照片缓推 / 溶解 / 字幕叠加）。输出 10bit 或 HDR 时合成改用 16 位：
- 「sdr16」= BT.709 SDR、16 位（只是精度高，颜色与 8 位一致：8 位值 × 257）；
- 「hlg」/「pq」= BT.2020 + HLG / PQ 信号、16 位（0~65535 对应信号 0~1）。

SDR 素材（照片、普通视频、字幕、片尾卡）放进 HDR 成片的映射按 ITU-R BT.2408：SDR 白 = 203 cd/m²（HLG 约 75% 信号），
做法 = BT.1886 解码到显示光 → BT.709→BT.2020 原色矩阵（线性光）→ 按 203/1000（HLG·含系统伽马 1.2 的逆 OOTF）
或 203 cd/m²（PQ）→ 编码成信号。只是把 SDR 内容「原样」放进 HDR 容器（不做反向色调映射去拉亮）。
HDR 素材之间（HLG↔PQ）按显示光换算（HLG 标称峰值 1000 cd/m²）。封面图要 SDR：HDR 合成帧按同一套公式反算回 BT.709（高光截断）。
"""
from __future__ import annotations

import numpy as np

SDR_WHITE_NITS = 203.0
HLG_PEAK_NITS = 1000.0
HLG_GAMMA = 1.2
_A, _B, _C = 0.17883277, 0.28466892, 0.55991073
_M1, _M2 = 2610 / 16384, 2523 / 4096 * 128
_C1, _C2, _C3 = 3424 / 4096, 2413 / 4096 * 32, 2392 / 4096 * 32
# BT.709 → BT.2020 原色（线性光·ITU-R BT.2087）
M709_2020 = np.array([[0.6274, 0.3293, 0.0433], [0.0691, 0.9195, 0.0114], [0.0164, 0.0880, 0.8956]], np.float32)
M2020_709 = np.linalg.inv(M709_2020).astype(np.float32)
_LUMA2020 = np.array([0.2627, 0.6780, 0.0593], np.float32)

DOMAINS = ("sdr8", "sdr16", "hlg", "pq")


def domain_of(bit_depth: int, hdr: str) -> str:
    if hdr in ("hlg", "pq"):
        return hdr
    return "sdr16" if int(bit_depth) > 8 else "sdr8"


def is_deep(domain: str) -> bool:
    return domain != "sdr8"


def max_value(domain: str) -> int:
    return 255 if domain == "sdr8" else 65535


_LIN8 = ((np.arange(256, dtype=np.float32) / 255.0) ** 2.4).astype(np.float32)
_LIN16: np.ndarray | None = None


def _lin16() -> np.ndarray:
    global _LIN16
    if _LIN16 is None:
        _LIN16 = ((np.arange(65536, dtype=np.float32) / 65535.0) ** 2.4).astype(np.float32)
    return _LIN16


def hlg_oetf(e: np.ndarray) -> np.ndarray:
    e = np.clip(e, 0.0, 1.0)
    lo = np.sqrt(3.0 * e)
    hi = _A * np.log(np.maximum(12.0 * e - _B, 1e-6)) + _C
    return np.where(e <= 1.0 / 12.0, lo, hi).astype(np.float32)


def hlg_oetf_inv(v: np.ndarray) -> np.ndarray:
    v = np.clip(v, 0.0, 1.0)
    lo = (v * v) / 3.0
    hi = (np.exp((v - _C) / _A) + _B) / 12.0
    return np.where(v <= 0.5, lo, hi).astype(np.float32)


def pq_inv_eotf(y: np.ndarray) -> np.ndarray:
    """显示光（/10000 cd/m²）→ PQ 信号。"""
    y = np.clip(y, 0.0, 1.0)
    p = np.power(y, _M1)
    out: np.ndarray = np.power((_C1 + _C2 * p) / (1.0 + _C3 * p), _M2).astype(np.float32)
    return out


def pq_eotf(v: np.ndarray) -> np.ndarray:
    v = np.clip(v, 0.0, 1.0)
    p = np.power(v, 1.0 / _M2)
    out: np.ndarray = np.power(np.maximum(p - _C1, 0.0) / (_C2 - _C3 * p), 1.0 / _M1).astype(np.float32)
    return out


def _display2020_to_signal(fd: np.ndarray, hdr: str) -> np.ndarray:
    """BT.2020 线性显示光（1.0 = HLG 标称峰值 1000 cd/m²）→ HLG / PQ 信号 0~1。"""
    if hdr == "pq":
        return pq_inv_eotf(fd * (HLG_PEAK_NITS / 10000.0))
    yd = np.maximum(fd @ _LUMA2020, 0.0)[..., None]
    ys = np.power(yd, 1.0 / HLG_GAMMA)
    with np.errstate(divide="ignore", invalid="ignore"):
        es = np.where(ys > 0, fd / np.power(np.maximum(ys, 1e-9), HLG_GAMMA - 1.0), 0.0)
    return hlg_oetf(es)


def _signal_to_display2020(sig: np.ndarray, hdr: str) -> np.ndarray:
    if hdr == "pq":
        return pq_eotf(sig) * (10000.0 / HLG_PEAK_NITS)
    es = hlg_oetf_inv(sig)
    ys = np.maximum(es @ _LUMA2020, 0.0)[..., None]
    return (es * np.power(ys, HLG_GAMMA - 1.0)).astype(np.float32)


def _sdr_linear_to_domain(lin709: np.ndarray, hdr: str) -> np.ndarray:
    fd = (lin709 @ M709_2020.T) * (SDR_WHITE_NITS / HLG_PEAK_NITS)
    return _display2020_to_signal(fd.astype(np.float32), hdr)


def _to_u16(sig: np.ndarray) -> np.ndarray:
    return np.clip(sig * 65535.0 + 0.5, 0, 65535).astype(np.uint16)


# ── 快速路径：逐帧用查表代替浮点公式（1080×1920 一帧从约 270ms 降到几十 ms）──────────────────────
# 显示光 fd = M709_2020 · lin709 × 0.203：每个输出通道 = 三个输入通道各查一张表再相加（9 次查表）；
# HLG 再按亮度查一张「逆 OOTF 系数」表、乘上后查 OETF 表；PQ 直接查逆 EOTF 表。查表的量化步长远小于 16 位输出的 1 个码值。
_Q = 65535
_TAB: dict[tuple[int, str], tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]] = {}


def _tables(bits: int, hdr: str) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    key = (bits, hdr)
    if key not in _TAB:
        lin = _LIN8 if bits == 8 else _lin16()
        k = SDR_WHITE_NITS / HLG_PEAK_NITS
        mat = (M709_2020 * k)[:, :, None] * lin[None, None, :]          # [out][in][code]
        luma = (_LUMA2020 @ (M709_2020 * k))[:, None] * lin[None, :]      # [in][code]
        # 表的下标按 sqrt 域取（u = sqrt(x)）：近黑处 HLG / PQ 曲线很陡，均匀量化会把暗部压坏
        us = np.linspace(0.0, 1.0, _Q + 1, dtype=np.float64)
        xs = (us * us).astype(np.float32)
        if hdr == "pq":
            out_lut = pq_inv_eotf(xs * (HLG_PEAK_NITS / 10000.0))
            fac = np.ones(_Q + 1, np.float32)
        else:
            out_lut = hlg_oetf(xs)
            with np.errstate(divide="ignore"):
                fac = np.where(xs > 0, np.power(np.maximum(xs, 1e-12), -(HLG_GAMMA - 1.0) / HLG_GAMMA), 0.0)
            fac = fac.astype(np.float32)
        _TAB[key] = (mat.astype(np.float32), luma.astype(np.float32), fac, _to_u16(out_lut))
    return _TAB[key]


def _fast_sdr_to_hdr(arr: np.ndarray, bits: int, hdr: str) -> np.ndarray:
    mat, luma, fac, out_lut = _tables(bits, hdr)
    r_i, g_i, b_i = arr[..., 0], arr[..., 1], arr[..., 2]
    out = np.empty(arr.shape, np.uint16)
    if hdr == "hlg":
        yd = luma[0][r_i] + luma[1][g_i] + luma[2][b_i]
        f = fac[np.minimum((np.sqrt(yd) * _Q + 0.5).astype(np.int32), _Q)]
    for c in range(3):
        fd = mat[c][0][r_i] + mat[c][1][g_i] + mat[c][2][b_i]
        if hdr == "hlg":
            fd *= f
        np.sqrt(fd, out=fd)
        out[..., c] = out_lut[np.clip((fd * _Q + 0.5).astype(np.int32), 0, _Q)]
    return out


def sdr8_to(arr: np.ndarray, domain: str) -> np.ndarray:
    """8 位 SDR RGB（照片 / 字幕 / 片尾卡）→ 合成域。"""
    if domain == "sdr8":
        return arr
    if domain == "sdr16":
        return arr.astype(np.uint16) * np.uint16(257)
    return _fast_sdr_to_hdr(arr, 8, domain)


def sdr16_to(arr: np.ndarray, domain: str) -> np.ndarray:
    """16 位 SDR RGB（10bit 以上的普通视频解码出来的）→ 合成域。"""
    if domain == "sdr16":
        return arr
    if domain == "sdr8":
        return (arr >> 8).astype(np.uint8)
    return _fast_sdr_to_hdr(arr, 16, domain)


def sdr8_to_exact(arr: np.ndarray, domain: str) -> np.ndarray:
    """同 sdr8_to 的浮点公式版（锁测试对拍查表版用）。"""
    if domain in ("sdr8", "sdr16"):
        return sdr8_to(arr, domain)
    return _to_u16(_sdr_linear_to_domain(_LIN8[arr], domain))


def hdr16_convert(arr: np.ndarray, src: str, dst: str) -> np.ndarray:
    """16 位 HDR 信号 RGB 在 HLG / PQ 之间换（同一种直接返回）。"""
    if src == dst:
        return arr
    sig = arr.astype(np.float32) / 65535.0
    return _to_u16(_display2020_to_signal(_signal_to_display2020(sig, src), dst))


def to_sdr8(arr: np.ndarray, domain: str) -> np.ndarray:
    """合成域 → 8 位 SDR（封面 / 片尾卡 PNG 用；HDR 高光直接截断）。"""
    if domain == "sdr8":
        return arr
    if domain == "sdr16":
        return (arr >> 8).astype(np.uint8)
    fd = _signal_to_display2020(arr.astype(np.float32) / 65535.0, domain)
    lin709 = np.clip((fd * (HLG_PEAK_NITS / SDR_WHITE_NITS)) @ M2020_709.T, 0.0, 1.0)
    return np.clip(np.power(lin709, 1 / 2.4) * 255.0 + 0.5, 0, 255).astype(np.uint8)


def sdr_white_signal(domain: str) -> float:
    """SDR 白在这个域里的信号值（0~1）：HLG≈0.75、PQ≈0.58。测试与排障用。"""
    one = np.ones((1, 1, 3), np.uint8) * 255
    return float(sdr8_to(one, domain)[0, 0, 0]) / max_value(domain)
