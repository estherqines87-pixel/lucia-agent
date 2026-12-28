"""经营概览改滑块翻页。

浅色外壳：经营概览=PageFlip（概览 + 六份报告 + 订单台账 + 召集开会）；报告页只有点「生成」才发请求；
全站快捷排鼠标经过只高亮、绝不弹浮层；浮层「生成中…」只在真在生成时出现；星图隐藏时不画（负半径抛错）。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
APP = (ROOT / "frontend/src/LiquidApp.tsx").read_text(encoding="utf-8")


def test_经营概览浅色是翻页_九页() -> None:
    seg = APP[APP.index('      case "经营概览": {'):APP.index('      case "项目交付": {')]
    assert "if (dark) return ovMain;" in seg
    assert '<PageFlip label={t("经营概览")} index={ovFlip} onIndex={setOvFlip}' in seg
    assert '{ key: "ov", title: t("概览")' in seg and "...OV_REPORTS.map(" in seg
    assert '{ key: "orders", title: t("订单台账")' in seg and '{ key: "meet", title: t("召集开会")' in seg
    names = re.findall(r'\["[^"]+", "([^"]+)", "[^"]+", "[^"]+"\]', APP[APP.index("const OV_REPORTS"):APP.index("const OV_ORDERS_IDX")])
    assert names == ["今日晨报", "周期报表", "财务报表", "本周小结", "市场观察", "库存分析"]
    assert '{dark && <Tools items={[["📋", "今日晨报"' in seg, "快捷排只留给深色外壳"


def test_报告页只在点生成时发请求() -> None:
    seg = APP[APP.index("const ovReport = "):APP.index("const ledgerUrl = ")]
    calls = re.findall(r"genPanel\([^)]*\)", seg)
    assert calls == ["genPanel(label, cmd)", "genPanel(label, cmd, true)"]
    for c in calls:
        assert f"onClick={{() => {c}}}" in seg, f"{c} 必须挂在点击上"
    assert 't("按积分计 · 打开本页不消耗")' in seg


def test_鼠标经过不弹浮层_生成中只在真生成时亮() -> None:
    tools = APP[APP.index("  const Tools = ("):APP.index("  const Badge = (")]
    assert "hoverPanelRef.current(" not in tools, "快捷排鼠标经过绝不弹浮层"
    assert "{pc && !pc.done && <span" in APP and "{!pc?.done && <span" not in APP


def test_订单台账页打开才读数据_离开回第一页() -> None:
    assert 'useEffect(() => { if (page !== "经营概览") setOvFlip(0); }, [page]);' in APP
    assert 'if (page !== "经营概览" || ovFlip !== OV_ORDERS_IDX || demo || (ovOrders && !ovOrders.err)) return;' in APP, "读失败的下次翻到要重试"
    assert "const OV_ORDERS_IDX = OV_REPORTS.length + 1;" in APP


def test_星图隐藏时不画() -> None:
    hero = (ROOT / "frontend/src/OverviewHero.tsx").read_text(encoding="utf-8")
    i = hero.index("if (W < 24 || H < 24) return;")
    assert i < hero.index("ctx.arc(cx, cy, b * R"), "量不到尺寸必须在画圈之前返回"


def test_演示订单不带行业词() -> None:
    seg = APP[APP.index("const OV_DEMO_ORDERS"):APP.index("const ORDER_ST_CN")]
    for w in ("药", "医", "诊所", "处方"):
        assert w not in seg, w


def test_前端演示数据行业中性_无医药字样() -> None:
    """录演示视频时抓到：星图演示客户「华康药房/仁和医疗」、项目交付「示例连锁药店J」、市场观察「社区诊所」、通知「钙尔奇钙片」—
    —产品已行业中性，演示数据也必须中性（视频/截图会直接给客户和投资人看）。"""
    bad = re.compile(r"药房|药店|大药房|医药|处方|药品|诊所|医院|钙片|阿莫西林")
    for f in ("LiquidApp.tsx", "LiquidModules.tsx", "ModuleDetail.tsx", "LiquidChat.tsx", "OverviewHero.tsx"):
        for i, line in enumerate((ROOT / "frontend/src" / f).read_text(encoding="utf-8").splitlines(), 1):
            if line.lstrip().startswith(("//", "*", "{/*")):
                continue
            assert not bad.search(line), f"{f}:{i} {line.strip()[:80]}"
