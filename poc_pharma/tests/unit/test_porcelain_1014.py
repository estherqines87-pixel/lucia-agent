"""发风电看板概念稿录屏「看一下这个视频的质感…整体改一下」+「卡片的质感也要借鉴」→ 预览后 。瓷面质感：中浅灰底色 / 斜向渐
变瓷面卡 + 亮边 / 内容区浅凹槽 / 细体大数字 / 刻度条与带针仪表 / 显影入场。只挂浅色外壳 .qk-calm（深色暖金零影响）。这
里锁住材质与几处关键落点，防止后续改动把它悄悄改回平面白卡。"""
from __future__ import annotations

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"


def _read(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def test_瓷面样式表最后加载且只挂浅色外壳() -> None:
    app = _read("LiquidApp.tsx")
    i_btn, i_por = app.index('import "./buttons.css";'), app.index('import "./porcelain.css";')
    assert i_btn < i_por                                                   # 必须最后：覆盖 calm/buttons 的同名规则
    css = _read("porcelain.css")
    rules = [ln for ln in css.splitlines() if ln.strip().startswith(".") and "{" in ln]
    stray = [ln for ln in rules if not ln.lstrip().startswith((".qk-calm", ".qk-num", ".qk-kpi-tile", ".qk-ticks", ".qk-gauge", ".qk-alert"))]
    assert not stray, stray                                                # 不碰深色外壳与全局元素


def test_卡片材质_斜向渐变_亮边_柔散投影_凹槽() -> None:
    css = _read("porcelain.css")
    assert re.search(r"--por-card: [^;]*linear-gradient\(152deg, #fdfdfe 0%, #f5f5f7 46%, #ebebef 100%\)", css)   # 左上叠一抹 4% 紫光
    assert "inset 0 1px 0 #fff" in css                                     # 上沿亮边（瓷面反光）
    assert "--por-well:" in css and "--por-well-shadow: inset" in css      # 卡里的浅凹槽
    assert "linear-gradient(180deg, #e3e3e9 0%, #d8d8df 100%)" in css      # 底色压到中浅灰，卡才浮得起来
    app = _read("LiquidApp.tsx")
    assert 'card: { background: "var(--por-card)", border: "1px solid var(--por-edge)", boxShadow: "var(--por-shadow)" }' in app
    assert 'background: "var(--por-bg)"' in app


def test_指标格_细体大数字_单位分排() -> None:
    oc = _read("OverviewCharts.tsx")
    assert "export function BigNum(" in oc and 'className="u"' in oc
    app = _read("LiquidApp.tsx")
    assert 'className="qk-kpi-tile"' in app and "<BigNum text={td(String(k.value))} />" in app
    css = _read("porcelain.css")
    assert ".qk-num .n { font-weight: 300;" in css


def test_仪表只画真实比例_进视口才扫() -> None:
    g = _read("Gauge.tsx")
    assert "IntersectionObserver" in g and "prefers-reduced-motion: reduce" in g
    assert "Math.max(0, Math.min(1, Number.isFinite(p) ? p : 0))" in g
    app = _read("LiquidApp.tsx")
    assert "<Gauge p={ls.ok / ls.total} label={t(\"上线检查\")}" in app      # 系统上线：上线检查真实完成度


def test_显影入场_减少动态时静止() -> None:
    css = _read("porcelain.css")
    assert "@keyframes qkPorIn { from { opacity: 0; filter: blur(8px);" in css
    assert css.count("backwards") >= 2                                     # 用 backwards：入场后不锁 transform，悬停上浮照常
    assert "@media (prefers-reduced-motion: reduce)" in css


def test_刻意没借的_不加颗粒光斑与3D() -> None:
    css = _read("porcelain.css")
    body = re.sub(r"/\*.*?\*/", "", css, flags=re.S)                       # 只看规则本身（注释里提到「颗粒」是在说不借）
    for bad in ("noise", "grain", "rotateX", "rotateY", "perspective(", "backdrop-filter"):
        assert bad not in body, bad
