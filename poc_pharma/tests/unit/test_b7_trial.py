"""试用到付费：自助开通只在中央开关打开 + 凭厂商邀请码时生效 / 体验积分一企业一次 / 阶段判定 / 漏斗与卡住名单 /注册接口接
线 / 迁移中央专用 / 邀请制开关不改。"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"


def test_邀请制开关不改_前端两处都显示自助开通的话() -> None:
    src = (PKG / "dashboard_api.py").read_text(encoding="utf-8")
    assert 'return os.getenv("FF_SIGNUP_INVITE", "0") == "1"' in src
    for f in ("AuthPanel.tsx", "LiquidApp.tsx"):
        s = (ROOT / "frontend" / "src" / f).read_text(encoding="utf-8")
        assert 'r?.trial_note ? ` · ${td(String(r.trial_note))}` : ""' in s, f
