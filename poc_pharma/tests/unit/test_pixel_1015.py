"""「我觉得很多位置可以做成像素的样子。你可以看看。承接营收点阵与像素星图：实心的条/柱/刻度/小图/仪表改成同一种像素格（
4px 方块 + 2px 缝）。只换外形，不改数据、不改颜色。锁住：样式表最后加载且只挂浅色外壳；各落点确实挂上了像素类；小图只
画真实点；仪表按真实比例点亮段。"""
from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"


def _read(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def test_像素样式表最后加载_只挂浅色外壳() -> None:
    app = _read("LiquidApp.tsx")
    assert app.index('import "./porcelain.css";') < app.index('import "./pixel.css";')
    css = _read("pixel.css")
    rules = [ln.split("{")[0].strip() for ln in css.splitlines() if "{" in ln and not ln.lstrip().startswith(("@", "/*", "from", "to"))]
    # 例外只有组件自带的类：像素小图 .qk-pxs、仪表段 .qk-gauge、加载转圈 .qk-pxspin（登录卡在 .qk-calm 外面也要用）
    rules = [r for r in rules if not re.fullmatch(r"[\d.%, ]+", r)]   # 关键帧里的「25.1%」等时间点不是选择器
    stray = [r for r in rules if r and not r.startswith((".qk-calm", ".qk-pxs", ".qk-gauge", ".qk-pxspin"))]
    assert not stray, stray
    assert "mask-size: 6px 6px" in css and "linear-gradient(90deg, #000 4px, transparent 4px)" in css   # 4px 方块 + 2px 缝


def test_各落点挂上像素() -> None:
    app = _read("LiquidApp.tsx")
    assert "<PixelSpark pts={k.pts} up={!!k.up} />" in app                                   # 指标格小图
    assert app.count('className={dark ? undefined : "qk-pxbar"}') == 3                       # 团队效能 / AI 同事用量 / 更新下载（第二轮）
    lm = _read("LiquidModules.tsx")
    assert lm.count('className="qk-pxbar"') == 3                                            # 成本与用量 / 简历维度 / 知识库自测（第二轮）
    assert lm.count('className="qk-px"') == 2                                               # 月度营收趋势 / 团队活跃柱
    assert "Math.round((Math.max(0, v) * 0.9) / 6) * 6" in lm                                # 柱高取整到一格，柱顶不切半格
    css = _read("pixel.css")
    for k in (".qk-calm .qk-rk-nm .trk", ".qk-calm .qk-ticks", ".qk-calm .qk-tier .bar", ".qk-calm .fx-progress", ".qk-calm .fx-think i"):
        assert k in css, k


def test_小图只画真实点_仪表按真实比例点亮() -> None:
    oc = _read("OverviewCharts.tsx")
    assert "export function PixelSpark(" in oc and "const mx = Math.max(...pts), mn = Math.min(...pts);" in oc
    g = _read("Gauge.tsx")
    assert "const f = (i + .5) / N, on = f <= k + 1e-6;" in g and 'className={`seg${on ? ` on${tw.cls}` : ""}`}' in g
    assert "const target = Math.max(0, Math.min(1, Number.isFinite(p) ? p : 0));" in g      # 不编数
