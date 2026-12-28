"""素材整理 P1：镜头切分 + 废片标记 + 近似重复指纹（专业视频·「第二阶段、第三阶段」）。

只用现有 ffmpeg 的 LGPL 部件（fps / scale / format 滤镜·**不用** GPL 的 signature / mpdecimate / vidstab·调研报告 2.10）
+ numpy + Pillow；纯 CPU、只读本机文件（`-protocol_whitelist file` + `file:` 前缀）、不出网、低优先级（nice）、超时杀进程收尸。
**只标记不删除**：这里只给结论（带规则号 + 依据 + 置信度·与 media_probe 的 detect 同一风格），人可以一键改回。

一遍解码出全部结论：视频按 `fps=F` 抽样、长边缩到 320 像素（`scale` 显式给显示宽高=已按旋转转正、按 SAR 去挤压）→ 每帧算
内容差（HSV 三通道平均绝对差）、亮度、黑/白像素占比、边缘密度、模糊度、偏色、感知哈希。抽样率：≤10 分钟 6 帧/秒、
≤1 小时 4 帧/秒、更长 2 帧/秒（`MEDIA_SIFT_FPS` 可改）。镜头的代表帧在解码时就留下（每段最多留 32 帧候选·挑最清楚的一张
直接存 JPEG），不用为缩略图再解一遍。切点再在原帧率下局部解一小段找准到帧（有时间预算·超了就用保守入出点、标 exact=False）。

══ 规则与阈值（规则号进结论的 rule 字段·界面按规则号出说明）══
切点：
- C1 自适应内容差（= PySceneDetect AdaptiveDetector 的算法·默认参数）：帧间 HSV 平均差 ≥ 15（min_content_val）且
     ≥ 前后各 2 帧（window_width）均值的 3 倍（adaptive_threshold）。依据：PySceneDetect 官方基准里默认参数下 Adaptive
     表现最好（BBC F1 91.59·调研报告附录 P10 §2.1 [43]）；本机合成样本（硬切 / 平摇 / 动态纹理）实测：硬切处差值 98～117、
     平摇 3～5、动态纹理 30～70 但前后一样高=比值 <3 不切。片头片尾凑不满窗口的帧用绝对阈值 27（ContentDetector 默认）。
- C2 黑场边界：连续黑帧自成一段（黑场转场 / 镜头盖没开）。
- 镜头最短 0.5 秒（PySceneDetect min_scene_len 默认 15 帧≈0.5 秒），短于它的并进相邻镜头；一个素材最多记 99 段。
- 已知局限（报告原话）：淡入淡出 / 溶解这类渐变转场召回低（Adaptive 在 ClipShots 渐变上召回只有 13.65%）——渐变处不切。
废片（只标不删·人可改回）：
- W1 黑场：一段里 ≥90% 抽样帧是黑帧（≥98% 像素亮度 ≤ 满幅 10%）。依据：FFmpeg blackdetect 默认 pix_th=0.10、
     picture_black_ratio_th=0.98。置信度 high。
- W2 全白 / 过曝：一段里 ≥90% 帧是白帧（≥98% 像素亮度 ≥ 满幅 90%，且几乎没有边缘——白底文字卡不算）。依据：blackdetect 的
     对称推断 + 本机实测白底字幕卡边缘密度 1%～6%、纯白 0。置信度 high。
- W3 严重模糊：一段里能判断的帧（不是黑 / 白、亮度跨度 ≥ 24）≥80% 判为模糊——再模糊法模糊度 ≥ 0.60（Crété-Roffet 2007
     「The blur effect」·0=清晰 1=全糊）且最强边缘斜率 ≤ 亮度跨度 × 0.15。标定（320 像素分析图·本机合成）：清晰测试图 0.18、
     重压缩 0.31、分形图 0.38、高斯 σ=3（原图 640 宽）0.56、σ=6 0.71、σ=10 0.77 → 0.60 只抓「严重」。大片纯色 / 平滑渐变
     画面可能误判 → 置信度 medium。
- W4 过短：视频总长 < 1 秒。置信度 high。
- W5 开头 / 结尾被遮挡：多段素材的第一段或最后一段（≤5 秒），≥70% 帧几乎没有细节（亮度标准差 < 18、边缘密度 < 0.2%）
     且偏暗（均值 < 40）或偏红（R/G、R/B ≥ 1.25·手指挡镜头透光偏红）。推断规则 → 置信度 low。只有一段且整段如此 = 整段遮挡。
- W6 疑似误触录像：总长 < 3 秒且每一段都被标了废片。置信度 medium。
- W7 整段都是废镜头：每一段都被标了（≥3 秒）。置信度取各段里最弱的。
近似重复（只标不删·见 media_organize 分组）：64 位 pHash（DCT 低频 8×8 与中位数比较·imagehash 同算法）——照片一张、
视频每段取 25% / 50% / 75% 处三张。黑 / 白 / 没有细节的帧不参与（全黑画面彼此「相同」毫无意义）。

隐私：只算统计量与指纹，不识别人脸、不存原帧（代表帧缩略图除外·与素材同目录同权限）。
"""
from __future__ import annotations

import asyncio
import contextlib
import io
import math
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np

from poc_pharma.shared import media_probe as mp

P1_VERSION = 1
LONG_SIDE = 320                    # 分析图长边（像素）
THUMB_Q = 80                       # 代表帧 JPEG 质量
# 切点（PySceneDetect AdaptiveDetector / ContentDetector 默认参数）
ADAPTIVE_T = 3.0
MIN_CONTENT = 15.0
EDGE_ABS = 27.0
WINDOW = 2
MIN_SHOT_S = 0.5
MAX_SHOTS = 99
# 黑 / 白 / 细节（FFmpeg blackdetect 默认 + 推断）
BLACK_PX = 0.10 * 255
WHITE_PX = 0.90 * 255
PIC_RATIO = 0.98
EDGE_PX = 12.0                     # 相邻像素亮度差超过它算一处边缘
EDGE_FLAT = 0.002                  # 边缘密度低于 0.2% = 几乎没有细节
SEG_RATIO = 0.9                    # 一段里多少帧是黑 / 白才算黑场 / 全白
# 模糊（Crété-Roffet 再模糊法）
BLUR_CR = 0.60
BLUR_EDGE = 0.15
BLUR_RATIO = 0.8
MIN_SPAN = 24.0                    # 亮度跨度（p98-p2）低于它的帧看不出清不清楚
# 遮挡 / 误触
COVER_STD = 18.0
COVER_DARK = 40.0
COVER_MAX_LUMA = 110.0
COVER_WARM = 1.25
COVER_RATIO = 0.7
COVER_SEG_S = 5.0
SHORT_S = 1.0
POCKET_S = 3.0
# 预算
RESERVOIR = 32                     # 每段最多留多少帧候选（挑代表帧）
REFINE_BUDGET_S = float(os.getenv("MEDIA_SIFT_REFINE_S", "25"))
REFINE_MAX = 60
_IMG_MAX = 64 * 1024 * 1024

# 界面固定文字（中文原文·英/马译文在前端词典·给 AI 同事的简报也用它）
WASTE_LABELS: dict[str, str] = {
    "black": "黑场", "white": "全白或过曝", "blur": "严重模糊", "short": "过短",
    "covered_head": "开头被遮挡", "covered_tail": "结尾被遮挡", "covered": "整段被遮挡",
    "pocket": "疑似误触录像", "all_bad": "整段都是废镜头",
}
RULES: dict[str, str] = {
    "C1": "画面内容突变（自适应内容差）", "C2": "黑场边界",
    "W1": "黑画面占比高", "W2": "白画面占比高且几乎没有内容", "W3": "画面严重模糊", "W4": "视频不到 1 秒",
    "W5": "开头或结尾几乎没有细节、偏暗或偏红（像手指挡住镜头）", "W6": "很短且每一段都是废镜头",
    "W7": "每一段都是废镜头",
}


class YieldedError(Exception):
    """成片 / 对话剪辑出预览在跑：分析中途让路（不算失败·下一轮重来）。"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def sample_fps(dur: float | None) -> float:
    env = (os.getenv("MEDIA_SIFT_FPS") or "").strip()
    try:
        if env and 0.5 <= float(env) <= 30:
            return float(env)
    except ValueError:
        pass
    d = float(dur or 0)
    return 6.0 if d <= 600 else 4.0 if d <= 3600 else 2.0


# ── 单帧统计 ────────────────────────────────────────────────────────────
@dataclass(slots=True)
class FrameStat:
    idx: int
    score: float          # 与上一抽样帧的 HSV 平均绝对差（第 0 帧为 0）
    luma: float
    std: float
    black: bool
    white: bool
    flat: bool            # 几乎没有细节
    judge: bool           # 能判断清不清楚
    blur: float           # Crété-Roffet 模糊度（0 清晰 ~ 1 全糊）
    blurry: bool
    covered: bool
    ph: int               # 64 位 pHash


_DCT: np.ndarray | None = None


def _dct_mat() -> np.ndarray:
    global _DCT
    if _DCT is None:
        n = 32
        k = np.arange(n, dtype=np.float64)
        _DCT = np.cos(np.pi * (2 * k[None, :] + 1) * k[:, None] / (2 * n))
    return _DCT


def phash_of(y: np.ndarray) -> int:
    """64 位感知哈希（imagehash.phash 同算法：灰度缩到 32×32 → 二维 DCT → 左上 8×8 与中位数比较）。"""
    from PIL import Image
    im = Image.fromarray(np.clip(y, 0, 255).astype(np.uint8), "L").resize((32, 32), Image.Resampling.LANCZOS)
    a = np.asarray(im, dtype=np.float64)
    m = _dct_mat()
    low = (m @ a @ m.T)[:8, :8]
    bits = (low > np.median(low)).flatten()
    v = 0
    for b in bits:
        v = (v << 1) | int(b)
    return v


def hamming(a: int, b: int) -> int:
    return int(bin(int(a) ^ int(b)).count("1"))


def hex16(v: int) -> str:
    return f"{int(v) & 0xFFFFFFFFFFFFFFFF:016x}"


def blur_effect(y: np.ndarray) -> float:
    """Crété-Roffet 2007 再模糊法：图本身越糊，再糊一次损失的梯度越少 → 越接近 1。横竖两个方向取大。"""
    out: list[float] = []
    for ax in (0, 1):
        pad = [(4, 5), (0, 0)] if ax == 0 else [(0, 0), (4, 5)]
        c = np.cumsum(np.pad(y, pad, mode="edge"), axis=ax, dtype=np.float64)
        b = (c[9:, :] - c[:-9, :]) / 9.0 if ax == 0 else (c[:, 9:] - c[:, :-9]) / 9.0
        df = np.abs(np.diff(y, axis=ax))
        db = np.abs(np.diff(b, axis=ax))
        sf = float(df.sum())
        sv = float(np.maximum(0.0, df - db).sum())
        out.append(1.0 if sf <= 0 else (sf - sv) / sf)
    return max(out)


def frame_stat(rgb: np.ndarray, prev_hsv: np.ndarray | None, idx: int = 0) -> tuple[FrameStat, np.ndarray]:
    """一帧（H×W×3 uint8 RGB）→ 统计量 + 本帧 HSV（给下一帧算内容差）。"""
    from PIL import Image
    f = rgb.astype(np.float32)
    y = 0.299 * f[..., 0] + 0.587 * f[..., 1] + 0.114 * f[..., 2]
    hsv = np.asarray(Image.fromarray(np.ascontiguousarray(rgb), "RGB").convert("HSV"), dtype=np.int16)
    score = 0.0 if prev_hsv is None or prev_hsv.shape != hsv.shape else float(np.abs(hsv - prev_hsv).mean())
    luma, std = float(y.mean()), float(y.std())
    gx = np.abs(np.diff(y, axis=1))[:-1, :] if y.shape[0] > 1 and y.shape[1] > 1 else np.zeros((1, 1), np.float32)
    gy = np.abs(np.diff(y, axis=0))[:, :-1] if y.shape[0] > 1 and y.shape[1] > 1 else np.zeros((1, 1), np.float32)
    g = np.maximum(gx, gy)
    dens = float((g > EDGE_PX).mean())
    black = float((y <= BLACK_PX).mean()) >= PIC_RATIO
    white = float((y >= WHITE_PX).mean()) >= PIC_RATIO and dens < EDGE_FLAT
    flat = dens < EDGE_FLAT
    p2, p98 = (float(v) for v in np.percentile(y, [2, 98]))
    span = p98 - p2
    judge = not black and not white and span >= MIN_SPAN
    blur = blur_effect(y) if judge else 0.0
    blurry = False
    if judge and blur >= BLUR_CR:
        steep = float(np.percentile(g, 99.5))
        blurry = steep <= span * BLUR_EDGE
    r, gg, bb = float(f[..., 0].mean()), float(f[..., 1].mean()), float(f[..., 2].mean())
    warm = r >= COVER_WARM * max(gg, 1.0) and r >= COVER_WARM * max(bb, 1.0)
    covered = (not black and std < COVER_STD and flat and luma < COVER_MAX_LUMA and (luma < COVER_DARK or warm))
    return FrameStat(idx, score, luma, std, black, white, flat, judge, blur, blurry, covered, phash_of(y)), hsv


# ── 切点（流式·向后看 WINDOW 帧）──────────────────────────────────────────
def is_cut(scores: list[float], j: int, n_known: int) -> bool:
    """第 j 帧是不是新镜头的第一帧（C1）。scores[j] = 第 j 帧与第 j-1 帧的差；n_known = 已知帧数（片尾凑不满窗口）。"""
    if j <= 0 or j >= n_known:
        return False
    s = scores[j]
    if s < MIN_CONTENT:
        return False
    nb = [scores[k] for k in range(max(1, j - WINDOW), min(n_known, j + WINDOW + 1)) if k != j]
    full = j - WINDOW >= 1 and j + WINDOW < n_known
    avg = sum(nb) / len(nb) if nb else 0.0
    ratio = s / avg if avg > 1e-6 else math.inf
    if full:
        return ratio >= ADAPTIVE_T
    return s >= EDGE_ABS and ratio >= ADAPTIVE_T


@dataclass(slots=True)
class Seg:
    start: int
    end: int                      # 不含
    thumb: bytes | None
    rep: int                      # 代表帧的抽样序号
    rep_q: float                  # 代表帧的好坏分（挑代表帧用）
    black_run: bool = False


def _quality(s: FrameStat, pos: float) -> float:
    """挑代表帧：不黑不白、越清楚越好、越靠中间越好。"""
    if s.black or s.white:
        return -2.0
    sharp = 1.0 - s.blur if s.judge else 0.3
    return sharp - 0.4 * abs(pos - 0.5) - (0.5 if s.covered else 0.0)


def _jpeg(rgb: np.ndarray) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.fromarray(np.ascontiguousarray(rgb), "RGB").save(buf, format="JPEG", quality=THUMB_Q, optimize=True)
    return buf.getvalue()


class Accumulator:
    """一帧一帧喂进来 → 切段（C1 + C2）+ 每段挑一张代表帧（只留 RESERVOIR 帧候选·内存有上限）。"""

    def __init__(self, fps: float) -> None:
        self.fps = float(fps)
        self.stats: list[FrameStat] = []
        self.scores: list[float] = []
        self._prev: np.ndarray | None = None
        self._res: list[tuple[int, np.ndarray]] = []     # (抽样序号, RGB)
        self._stride = 1
        self._start = 0
        self._decided = 0                                 # 已判过「是不是切点」的帧（不含）
        self.segs: list[Seg] = []

    def feed(self, rgb: np.ndarray) -> None:
        i = len(self.stats)
        st, self._prev = frame_stat(rgb, self._prev, i)
        self.stats.append(st)
        self.scores.append(st.score)
        if (i - self._start) % self._stride == 0:
            self._res.append((i, rgb.copy()))
            if sum(1 for k, _ in self._res if k >= self._start) > RESERVOIR:
                self._stride *= 2
                self._res = [(k, f) for k, f in self._res if k < self._start or (k - self._start) % self._stride == 0]
        self._decide(len(self.stats) - WINDOW)

    def _boundary(self, j: int) -> bool:
        if is_cut(self.scores, j, len(self.stats)):
            return True
        return j > 0 and self.stats[j].black != self.stats[j - 1].black      # C2：进 / 出黑场

    def _decide(self, upto: int) -> None:
        while self._decided < upto:
            j = self._decided
            self._decided += 1
            if j > self._start and self._boundary(j):
                self._close(j)

    def _close(self, end: int) -> None:
        start = self._start
        n = max(1, end - start)
        best: tuple[float, int, np.ndarray | None] = (-9.0, start, None)
        for k, fr in self._res:
            if start <= k < end:
                q = _quality(self.stats[k], (k - start + 0.5) / n)
                if q > best[0]:
                    best = (q, k, fr)
        thumb = _jpeg(best[2]) if best[2] is not None else None
        blk = all(s.black for s in self.stats[start:end])
        self.segs.append(Seg(start, end, thumb, best[1], best[0], blk))
        self._start = end
        self._res = [(k, f) for k, f in self._res if k >= end]
        self._stride = 1

    def finish(self) -> list[Seg]:
        self._decide(len(self.stats))
        if len(self.stats) > self._start:
            self._close(len(self.stats))
        self._merge_short()
        return self.segs

    def _merge_short(self) -> None:
        """短于 0.5 秒的段并进相邻段（先并进前一段；第一段并进后一段）；超过 99 段把最短的相邻两段并起来。"""
        min_n = max(1, int(round(MIN_SHOT_S * self.fps)))
        segs = self.segs
        changed = True
        while changed and len(segs) > 1:
            changed = False
            for i, s in enumerate(segs):
                if s.end - s.start < min_n:
                    j = i - 1 if i > 0 else i + 1
                    segs[min(i, j)] = _join(segs[min(i, j)], segs[max(i, j)])
                    del segs[max(i, j)]
                    changed = True
                    break
        while len(segs) > MAX_SHOTS:
            k = min(range(len(segs) - 1), key=lambda x: (segs[x].end - segs[x].start) + (segs[x + 1].end - segs[x + 1].start))
            segs[k] = _join(segs[k], segs[k + 1])
            del segs[k + 1]
        self.segs = segs


def _join(a: Seg, b: Seg) -> Seg:
    keep = a if (a.rep_q, a.end - a.start) >= (b.rep_q, b.end - b.start) else b
    return Seg(a.start, b.end, keep.thumb, keep.rep, keep.rep_q, a.black_run and b.black_run)


# ── 结论（带规则号 + 依据 + 置信度）────────────────────────────────────────
def _det(value: str, conf: str, rule: str, evidence: str, **extra: Any) -> dict[str, Any]:
    return mp._det(value, conf, rule, evidence, **extra)


def _pct(x: float) -> int:
    return int(round(x * 100))


def seg_flags(st: list[FrameStat], *, dur_s: float, head: bool, tail: bool, single: bool) -> list[dict[str, Any]]:
    """一段的废片结论（只标不删）。"""
    n = len(st)
    if not n:
        return []
    out: list[dict[str, Any]] = []
    b = sum(1 for s in st if s.black) / n
    w = sum(1 for s in st if s.white) / n
    if b >= SEG_RATIO:
        out.append(_det("black", "high", "W1", f"black_frames={_pct(b)}%", pct=_pct(b)))
    elif w >= SEG_RATIO:
        out.append(_det("white", "high", "W2", f"white_frames={_pct(w)}%", pct=_pct(w)))
    judge = [s for s in st if s.judge]
    if not out and judge and len(judge) >= max(1, n // 2):
        bl = sum(1 for s in judge if s.blurry) / len(judge)
        if bl >= BLUR_RATIO:
            med = float(np.median([s.blur for s in judge]))
            out.append(_det("blur", "medium", "W3", f"blurry_frames={_pct(bl)}% blur={med:.2f}", pct=_pct(bl),
                            score=round(med, 2)))
    if not out and (head or tail or single) and (single or dur_s <= COVER_SEG_S):
        c = sum(1 for s in st if s.covered) / n
        if c >= COVER_RATIO:
            v = "covered" if single else "covered_head" if head else "covered_tail"
            out.append(_det(v, "low", "W5", f"covered_frames={_pct(c)}%", pct=_pct(c)))
    return out


def asset_waste(dur: float | None, shots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """整个素材算不算废片：过短（W4）/ 每一段都被标了（W6 很短 · W7 整段·单段素材直接用那一段的结论）。"""
    out: list[dict[str, Any]] = []
    d = float(dur or 0)
    if 0 < d < SHORT_S:
        out.append(_det("short", "high", "W4", f"duration={d:.2f}s", sec=round(d, 2)))
    if shots and all(s.get("flags") for s in shots):
        vals0 = {str(f.get("value")) for s in shots for f in s["flags"]}
        if 0 < d < POCKET_S and not out and vals0 & {"black", "covered", "covered_head", "covered_tail"}:
            out.append(_det("pocket", "medium", "W6", f"duration={d:.2f}s bad_shots={len(shots)}/{len(shots)}",
                            sec=round(d, 2)))
        elif len(shots) == 1:
            out.extend(dict(f) for f in shots[0]["flags"])
        else:
            vals = {str(f.get("value")) for s in shots for f in s["flags"]}
            confs = [str(f.get("conf")) for s in shots for f in s["flags"]]
            conf = min(confs, key=lambda c: mp.CONF_ORDER.get(c, 0)) if confs else "low"
            out.append(_det("all_bad", conf, "W7", f"bad_shots={len(shots)}/{len(shots)} reasons={'+'.join(sorted(vals))}",
                            reasons=sorted(vals)))
    return out


def hashes_of(st: list[FrameStat]) -> list[str]:
    """这一段 25% / 50% / 75% 处的指纹（跳过黑 / 白 / 没细节的帧·都不行就空=不参与去重）。"""
    good = [s for s in st if not (s.black or s.white or s.flat or s.covered)]
    if not good:
        return []
    picks = sorted({good[min(len(good) - 1, int(len(good) * p))].idx for p in (0.25, 0.5, 0.75)})
    by = {s.idx: s for s in good}
    return [hex16(by[i].ph) for i in picks]


# ── 跑 ffmpeg ──────────────────────────────────────────────────────────
def analysis_size(probe: dict[str, Any]) -> tuple[int, int]:
    v = probe.get("video") or {}
    w = int(v.get("display_width") or v.get("width") or 0)
    h = int(v.get("display_height") or v.get("height") or 0)
    if w <= 0 or h <= 0:
        return LONG_SIDE, 180
    if w >= h:
        return LONG_SIDE, max(2, int(round(LONG_SIDE * h / w / 2)) * 2)
    return max(2, int(round(LONG_SIDE * w / h / 2)) * 2), LONG_SIDE


def _threads() -> str:
    t = (os.getenv("MEDIA_SIFT_THREADS") or "2").strip()
    return t if t.isdigit() and 0 < int(t) <= 8 else "2"


def decode_cmd(path: Path, fps: float, w: int, h: int) -> list[str]:
    """抽样解码：只许读本地文件、只要第一条视频流、低优先级、线程有上限；输出原始 RGB 到管道。"""
    return [*mp._nice(), "ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file", "-threads", _threads(),
            "-i", f"file:{path}", "-map", "0:v:0", "-an", "-sn", "-dn",
            "-vf", f"fps={fps:g},scale={w}:{h}:flags=area,setsar=1,format=rgb24",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"]


def refine_cmd(path: Path, ss: float, dur: float, rate: float) -> list[str]:
    return [*mp._nice(), "ffmpeg", "-nostdin", "-v", "error", "-protocol_whitelist", "file", "-threads", "1",
            "-ss", f"{max(0.0, ss):.3f}", "-i", f"file:{path}", "-t", f"{dur:.3f}", "-map", "0:v:0", "-an", "-sn", "-dn",
            "-vf", f"fps={rate:g},scale=64:36:flags=area,format=gray", "-f", "rawvideo", "-pix_fmt", "gray", "pipe:1"]


async def _kill(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        with contextlib.suppress(BaseException):
            await asyncio.wait_for(proc.wait(), timeout=5)


async def _refine(path: Path, seg_start_idx: int, fps: float, rate: float) -> float | None:
    """抽样序号 k 处的切点 → 原帧率下的准确时间（新镜头第一帧）。不确定 / 失败 → None。"""
    # fps 滤镜按「最近」取帧：抽样帧 k 实际可能来自 k/fps ± 半个抽样间隔 → 窗口两头各放宽半个间隔
    t0, t1 = (seg_start_idx - 1) / fps - 0.5 / fps, seg_start_idx / fps + 0.5 / fps
    ss = max(0.0, t0 - 0.02)
    win = (t1 - t0) + 0.06
    code, raw = await mp.run_capped(refine_cmd(path, ss, win, rate), 15.0, limit=64 * 36 * 400)
    n = len(raw) // (64 * 36)
    if code != 0 or n < 3:
        return None
    a = np.frombuffer(raw[: n * 64 * 36], dtype=np.uint8).reshape(n, 36, 64).astype(np.float32)
    d = np.abs(np.diff(a, axis=0)).mean(axis=(1, 2))
    k = int(np.argmax(d))
    rest = np.delete(d, k)
    if rest.size and float(d[k]) < 2.0 * float(np.median(rest)) + 1.0:
        return None
    first = math.ceil(ss * rate - 1e-6) / rate
    t = first + (k + 1) / rate
    return t if t0 - 0.05 <= t <= t1 + 0.05 else None


async def analyze_video(path: Path, probe: dict[str, Any], *, should_stop: Callable[[], bool] | None = None,
                        timeout: float | None = None) -> tuple[dict[str, Any], list[bytes | None]]:
    """一个视频文件 → (p1 结论, 每段代表帧 JPEG)。从不抛异常（除 YieldedError：让路）。失败 → ok=False + error。"""
    dur = float(((probe.get("container") or {}).get("duration")) or ((probe.get("video") or {}).get("duration")) or 0)
    fps = sample_fps(dur)
    w, h = analysis_size(probe)
    tmo = float(timeout) if timeout is not None else min(4 * 3600.0, 300.0 + dur * 3.0)
    acc = Accumulator(fps)
    frame_bytes = w * h * 3
    # 经 media_subprocess 的笼子（环境清洗 / seccomp / 资源上限）起 ffmpeg，用法同 asyncio.create_subprocess_exec
    from poc_pharma.shared import media_subprocess as msp
    proc = await msp.create_subprocess_exec(*decode_cmd(path, fps, w, h), timeout=tmo, stdin=asyncio.subprocess.DEVNULL,
                                            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    t_start = asyncio.get_running_loop().time()
    err = ""
    try:
        while proc.stdout is not None:
            if asyncio.get_running_loop().time() - t_start > tmo:
                err = "timeout"
                break
            try:
                buf = await asyncio.wait_for(proc.stdout.readexactly(frame_bytes), timeout=120)
            except asyncio.IncompleteReadError:
                break
            except TimeoutError:
                err = "timeout"
                break
            acc.feed(np.frombuffer(buf, dtype=np.uint8).reshape(h, w, 3))
            if len(acc.stats) % 12 == 0:
                await asyncio.sleep(0)                      # 让出事件循环（main 进程里还有别的活）
                if should_stop is not None and should_stop():
                    raise YieldedError()
    finally:
        await _kill(proc)
    if err:
        return {"v": P1_VERSION, "ok": False, "error": err, "at": _now(), "kind": "video"}, []
    if not acc.stats:
        return {"v": P1_VERSION, "ok": False, "error": "unreadable", "at": _now(), "kind": "video"}, []
    segs = await asyncio.to_thread(acc.finish)
    real_dur = dur if dur > 0 else len(acc.stats) / fps
    rate = float(((probe.get("video") or {}).get("fps") or {}).get("value") or 0)
    rate = min(rate, 60.0) if rate > 0 else 0.0
    bounds: dict[int, float] = {}
    exact: dict[int, bool] = {}
    if rate > 0:
        deadline = asyncio.get_running_loop().time() + REFINE_BUDGET_S
        for s in segs[1:][:REFINE_MAX]:
            if asyncio.get_running_loop().time() > deadline:
                break
            if should_stop is not None and should_stop():
                raise YieldedError()
            t = await _refine(path, s.start, fps, rate)
            if t is not None:
                bounds[s.start], exact[s.start] = t, True
    shots: list[dict[str, Any]] = []
    thumbs: list[bytes | None] = []
    for i, s in enumerate(segs):
        st = acc.stats[s.start:s.end]
        # 没找准的切点用保守入出点：抽样帧 k 可能来自 k/fps ± 半个抽样间隔 → 入点往后、出点往前各让半个间隔
        #（宁可每段短一点，也不把上一镜头 / 下一镜头的闪帧带进来）
        t_in = 0.0 if i == 0 else bounds.get(s.start, (s.start + 0.5) / fps)
        if i + 1 < len(segs):
            nxt = segs[i + 1].start
            t_out = bounds.get(nxt, (nxt - 1.5) / fps)
        else:
            t_out = real_dur
        t_out = max(t_in, min(real_dur, t_out))
        ex = (i == 0 or s.start in exact) and (i + 1 == len(segs) or segs[i + 1].start in exact)
        flags = seg_flags(st, dur_s=t_out - t_in, head=i == 0 and len(segs) > 1, tail=i == len(segs) - 1 and len(segs) > 1,
                          single=len(segs) == 1)
        rule = "C2" if (s.black_run or (i > 0 and segs[i - 1].black_run)) else "C1"
        # 切点结论的置信度：原帧率下找准到帧 = high；只按抽样估计（入出点已各让半个抽样间隔）= medium
        shots.append({"n": i + 1, "in": round(t_in, 3), "out": round(t_out, 3), "exact": bool(ex),
                      "conf": "high" if ex else "medium",
                      "rep": round(s.rep / fps, 3), "cut": rule if i else "",
                      "h": hashes_of(st), "flags": flags,
                      "q": {"sharp": round(1.0 - float(np.median([x.blur for x in st if x.judge] or [0.7])), 2),
                            "luma": int(round(float(np.mean([x.luma for x in st]))))}})
        thumbs.append(s.thumb)
    res = {"v": P1_VERSION, "ok": True, "error": "", "at": _now(), "kind": "video", "fps": fps,
           "frames": len(acc.stats), "dur": round(real_dur, 3), "size": [w, h],
           "cut": {"rule": "C1", "adaptive": ADAPTIVE_T, "min": MIN_CONTENT, "window": WINDOW, "min_len": MIN_SHOT_S},
           "shots": shots, "waste": asset_waste(real_dur, shots)}
    return res, thumbs


def analyze_image_sync(path: Path, label: str = "") -> dict[str, Any]:
    """一张照片 → p1 结论（黑 / 白 / 模糊 + 指纹）。HEIC / RAW 等走 media_reader 统一解码（已按 EXIF 转正）。"""
    from PIL import Image

    from poc_pharma.shared import media_reader
    if not path.is_file() or path.is_symlink():
        return {"v": P1_VERSION, "ok": False, "error": "file_missing", "at": _now(), "kind": "image"}
    if path.stat().st_size > _IMG_MAX:
        return {"v": P1_VERSION, "ok": False, "error": "too_large", "at": _now(), "kind": "image"}
    try:
        jpg = media_reader.to_jpeg(label or path.name, path.read_bytes(), max_side=LONG_SIDE)
        with Image.open(io.BytesIO(jpg)) as im:
            rgb = np.asarray(im.convert("RGB"), dtype=np.uint8)
    except Exception:  # noqa: BLE001
        return {"v": P1_VERSION, "ok": False, "error": "unreadable", "at": _now(), "kind": "image"}
    st, _ = frame_stat(rgb, None, 0)
    flags = seg_flags([st], dur_s=0.0, head=False, tail=False, single=True)
    flags = [f for f in flags if f.get("value") != "covered"]     # 照片「整片没细节」不当遮挡（可能就是纯色背景图）
    usable = not (st.black or st.white or st.flat)
    return {"v": P1_VERSION, "ok": True, "error": "", "at": _now(), "kind": "image", "size": [int(rgb.shape[1]), int(rgb.shape[0])],
            "h": [hex16(st.ph)] if usable else [], "waste": flags,
            "q": {"sharp": round(1.0 - st.blur, 2) if st.judge else None, "luma": int(round(st.luma))}}


async def analyze_image(path: Path, label: str = "", timeout: float = 60.0) -> dict[str, Any]:
    try:
        return await asyncio.wait_for(asyncio.to_thread(analyze_image_sync, path, label), timeout=timeout)
    except TimeoutError:
        return {"v": P1_VERSION, "ok": False, "error": "timeout", "at": _now(), "kind": "image"}
