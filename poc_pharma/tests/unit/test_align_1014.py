"""选「页面元素排整齐」。浅色外壳卡片几何全站一套：圆角 20 / 左右内边距 22（标题与内容左缘同一条竖线）/ 标题行定高 32 /
卡片与两栏间距 18 / 两栏同比例 1.6:1（各页分栏线同位）/两栏等高、每栏最后一张卡撑到底（左右底边齐平）。这里锁住这些落
点，防止后续改动又把边对乱。"""
from __future__ import annotations

from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"


def _read(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def test_卡片几何_圆角20_内边距22_标题行定高() -> None:
    app = _read("LiquidApp.tsx")
    assert 'borderRadius: dark ? 22 : 20, padding: dark ? "18px 20px" : "18px 22px 12px"' in app        # Section
    assert "minHeight: dark ? undefined : 32, ...(hdWrap ? " in app                                    # 标题行定高（外文界面放不下时换行·中文照旧）
    assert 'borderRadius: dark ? 22 : 20, padding: dark ? "22px 26px" : "18px 22px" }}>' in app         # 整页面板
    assert 'padding: dark ? "11px 6px" : "11px 0"' in app                                              # 行内容左缘=标题左缘
    assert '...(inExtra ? { height: 30, boxSizing: "border-box"' in app                                 # 角上主按钮与次按钮同高
    por = _read("porcelain.css")
    assert "padding: 18px 22px 16px;" in por                                                           # 指标格
    assert ".qk-calm .qs-card { padding: 18px 22px 12px; }" in por and ".qk-calm .qs-card-hd { min-height: 32px; }" in por
    assert "border-radius: 16px;\n  display: flex; gap: 10px; align-items: center; padding: 12px 22px;" in por   # 提示条


def test_两栏_同比例_等高_最后一张卡撑到底() -> None:
    app = _read("LiquidApp.tsx")
    assert 'display: "grid", gap: 18, alignItems: "stretch",' in app
    assert app.count('<div className="qk-col" style={{ display: "flex", flexDirection: "column", gap: 18, minWidth: 0 }}>') == 2
    assert 'flex: grow && dark ? 1 : undefined' in app                                                 # 浅色 grow 不抢高度（否则被压扁）
    por = _read("porcelain.css")
    for k in (".qk-calm .qk-col > * { flex-shrink: 0; }", ".qk-calm .qk-col > :last-child { flex: 1 0 auto; }",
              ".qk-calm .qs-cols { grid-template-columns: minmax(0, 1.6fr) minmax(320px, 1fr); gap: 18px; align-items: stretch; }",
              ".qk-calm .qs-cols > .qs-stack > :last-child { flex: 1 0 auto; }",
              ".qk-calm .qs-one .qs-cols { grid-template-columns: minmax(0, 1fr); }",
              ".qk-calm .qs-one .qs-cols2 { grid-template-columns: minmax(0, 1fr); }"):
        assert k in por, k


def test_顶排小卡对齐分栏线_间距18() -> None:
    app = _read("LiquidApp.tsx")
    assert 'className="qk-kpis" style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))", gap: 18 }}' in app
    assert "{tiles.slice(0, 2)}</div>{tiles.slice(2)}</div>)(" in app                                   # 订阅三格：前两格平分左栏、第三格占右栏
    assert '<div id="qk-flows-sec" style={{ scrollMarginTop: 12, ...(dark ? {} : { marginBottom: -18 }) }} />' in app   # 空锚点不顶低左栏


def test_侧栏当前项滚到可视区() -> None:
    app = _read("LiquidApp.tsx")
    assert 'box.querySelector<HTMLElement>(".qk-nav.on")' in app and "}, [pageKey, dark]);" in app
