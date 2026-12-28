"""发紫色金融看板录屏「再修改一下。这种质感。然后粒子可以参考这种。」→ 看过紫夜深色预览后定：「还是白色的颜色，但是刚才改
的其他的不要变吧。不要深色系」。保留：营收走势点阵粒子图（可切折线）+ 客户星图像素方块粒子；不做深色面板。这里锁住这两
处与「不造数/减少动效静止」。"""
from __future__ import annotations

from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"


def _read(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def test_点阵粒子图_真实数据_可切折线_减少动效静止() -> None:
    dm = _read("DotMatrix.tsx")
    assert "Math.max(1e-9, ...vals)" in dm                                 # 高度=真实值/最大值，不造数
    assert 'modeRef.current === "line"' in dm and 'aria-pressed={mode === "dots"}' in dm
    assert "if (reduce) morph = want;" in dm and "prefers-reduced-motion: reduce" in dm
    assert "new IntersectionObserver" in dm and "document.hidden" in dm   # 滚到眼前才亮、看不见就停画
    assert 'className="qk-sr"' in dm                                       # 读屏有文字版
    app = _read("LiquidApp.tsx")
    assert "<DotMatrix vals={months} labels={mLabels} />" in app
    for k in ("较上期", "图表样式", "点阵", "折线"):
        assert f'"{k}":' in _read("i18n_en.ts") and f'"{k}":' in _read("i18n_ms.ts"), k


def test_客户星图像素粒子() -> None:
    h = _read("OverviewHero.tsx")
    assert "const sq = (x: number, y: number, d: number, fill: string)" in h
    assert "ctx.fillRect(cx + Math.cos(a) * rr - .8" in h


def test_不做深色面板() -> None:
    # 浅色外壳不出现第二套深色主题
    src = SRC
    assert not (src / "night.css").exists() and not (src / "v2theme.ts").exists()
    app = _read("LiquidApp.tsx")
    assert "data-qk-theme" not in app and "qk_v2_theme" not in app


def test_录屏的其他改动_白色版保留() -> None:
    # 续「其他的改动也留着。只不过是颜色还是那个颜色」：当前项紫渐变胶囊白字 / 卡片左上一抹淡紫光 / 主角卡紫雾
    css = _read("porcelain.css")
    nav = css[css.index(".qk-calm .qk-nav.on {"):]
    nav = nav[:nav.index("}")]
    assert "linear-gradient(180deg, #8b5cf6 0%, #6d28d9 100%)" in nav and "color: #fff !important" in nav
    assert "0 0 0 1px rgba(91, 33, 182, .45)" in nav and "rgba(139, 92, 246" not in nav.split("box-shadow:")[1]   # 阴影中性紧贴，不做紫色发光圈
    assert "radial-gradient(560px 220px at 0% 0%, rgba(139, 92, 246, .04)" in css
    # 主角卡不再是深紫夜色 + 紫雾——改成和旁边一样的浅色瓷面卡（「工作台只用白色瓷面，不做深色」）
    assert ".qk-calm .qk-hero { background: var(--por-card); border: 1px solid var(--por-edge); box-shadow: var(--por-shadow) !important; }" in css
    assert "rgba(139, 92, 246, .16)" not in css
