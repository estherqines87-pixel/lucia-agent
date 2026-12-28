"""第二轮像素化：「积分的位置也可以改成像素的，你看看 Claude 的就是像素的一些地方。你看看哪里还可以改动？统一风格一下。然
后审美也得上去。
锁住：积分像素格只用真实数据（算不出就不显示）；成本面板两份逐字一致且像素格只在浅色外壳出现；
全站一套格子（空格同色、整格点亮、条尾不露半格）；加载转圈统一成 3×3 像素；团队活跃读对字段。"""
from __future__ import annotations

from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"


def _read(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def test_积分可用天数只用真实数据_算不出不显示() -> None:
    kit = _read("PixelKit.tsx")
    assert "if (!Number.isFinite(balance) || balance < 0 || !(used > 0) || !(daysCounted > 0)) return null;" in kit
    assert "const daily = used / daysCounted;" in kit and "frac: balance / (balance + used)" in kit
    app = _read("LiquidApp.tsx")
    # 只有老板拉成本接口（接口本身 _boss_only）；余额用订阅里的真实余额，用量用成本接口近 30 天真实用量
    assert '(myRole === "boss" ? api.costOverview(30) : Promise.resolve(null as any))' in app
    assert "creditFuel(Number(sub.points_balance), Number(costOv.usage.total_points) || 0, Number(costOv.usage.days_counted) || 0)" in app
    # 计费只按积分：侧栏卡不再带月费（feeTxt 随服务费取消·锁 test_points_only_ui_1112），其余照旧
    assert "<WalletCard pointsTxt={pointsTxt} fuel={fuel}" in app
    wc = _read("WalletCard.tsx")
    assert "{fuel && <div className={`qk-fuel" in wc and "<PxMeter frac={fuel.frac}" in wc


def test_全站一套格子_整格点亮_条尾不露半格() -> None:
    css = _read("pixel.css")
    assert "--px-off: #dfdde6" in css and "#dcdbe3" not in css and "#e6e3ee" not in css   # 空格只有一种颜色
    assert "@supports (width: round(up, 10%, 6px))" in css
    assert "calc(round(down, 100% + 2px, 6px) - 2px) 100%" in css                         # 条尾放不下一整格的那截不画
    assert ".qk-calm .qk-pxbar > [style*=\"--pw\"] { width: round(up, var(--pw), 6px) !important; }" in css
    assert ".qk-calm .qk-px { max-width: 46px; }" in css
    kit = _read("PixelKit.tsx")
    assert "const on = f > 0 ? Math.max(1, Math.round(f * cols)) : 0;" in kit             # 量表整格点亮
    assert "const N = 10, C = 8, G = 4" in kit                                             # 占比方格 10×10、一格 = 1%


def test_加载转圈统一像素_进度环像素() -> None:
    css = _read("pixel.css")
    assert "animation: qkPxSpin .9s steps(8) infinite" in css and "mask-composite: exclude, intersect, add" in css
    assert '<span aria-hidden className="qk-pxspin" style={{ color }} />' in _read("ProfilePage.tsx")
    assert 'return <span className="qk-spin-px" style={{' in _read("LiquidModules.tsx")
    assert 'return <span className="qk-spin-px" style={{' in _read("MemoryCompactModal.tsx")
    app = _read("LiquidApp.tsx")
    assert '<span className="qk-pxspin lg" style={{ color: "#fff" }} aria-hidden="true" />' in app
    assert "<PxRing frac={pct} done={done}>" in app
    assert "<PxSpin />" in _read("WalletCard.tsx")


def test_团队活跃读对字段() -> None:
    app = _read("LiquidApp.tsx")
    assert "(x.calls ?? x.points ?? x.value)" in app   # 后端逐日字段是 calls（原读 points → 真实数据恒 0）
