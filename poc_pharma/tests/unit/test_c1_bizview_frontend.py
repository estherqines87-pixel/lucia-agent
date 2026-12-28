# ruff: noqa: N802
"""C1-6 业务全景·前端：2.0 外壳新页 + 开关三处对齐。

锁：侧栏 / 以某人视角看 / 页面切换都有「业务全景」（所有人能进·后端按角色过滤）；开关 FF_BIZVIEW 出厂开、进 FLAG_DEFS /
团队管理页两壳 / 对话里改开关的名字；新面板不许用原生 prompt / confirm / alert；读接口失败三态（404 = 需要升级服务端、
其它 = LoadFail、读到才显示）；写规矩 / 改主体汇率走再验身；没有深色、没有发光。
"""
from __future__ import annotations

import re
from pathlib import Path

from poc_pharma import sys_actions_api as sa
from poc_pharma.shared import runtime_flags as rf
from poc_pharma.shared import view_as as va

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"


def _r(name: str) -> str:
    return (SRC / name).read_text(encoding="utf-8")


def test_侧栏_视角表_页面切换() -> None:
    app = _r("LiquidApp.tsx")
    menu = app[app.index("const HOME_MENU"):app.index("];", app.index("const HOME_MENU"))]
    assert '"业务全景"' in menu
    roles = app[app.index("const MENU_ROLES"):app.index("};", app.index("const MENU_ROLES"))]
    assert '"业务全景"' not in roles                       # 所有人能进（员工只看自己负责的客户·后端过滤）
    assert ("业务全景", None, "") in va.PAGES
    assert 'case "业务全景": return <BizView' in app and '"业务全景": "M' in app


def test_开关三处对齐_出厂开() -> None:
    assert "FF_BIZVIEW" in rf.TOGGLEABLE and "FF_BIZVIEW" in rf._DEFAULT_ON
    app = _r("LiquidApp.tsx")
    seg = app[app.index("const FLAG_DEFS"):app.index("]];", app.index("const FLAG_DEFS"))]
    assert re.search(r'\["FF_BIZVIEW", "业务全景", "', seg)
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        assert 'toggleFlag("FF_BIZVIEW")' in _r(f), f
    assert sa.FLAG_NAMES["业务全景"] == "FF_BIZVIEW"
    assert 'FF_BIZVIEW: "业务全景"' in _r("GoalsPanel.tsx")


def test_新面板规矩_无原生弹窗_读不到三态_写要再验身() -> None:
    bv = _r("BizView.tsx")
    assert not re.search(r"(?<![\w.])(window\.)?(prompt|confirm|alert)\(", bv)
    assert "uiConfirm(" in bv and "LoadFail" in bv and "e?.status === 404" in bv
    assert 't("需要升级服务端后才能使用业务全景")' in bv
    assert "dark" not in bv.lower()                               # 只做浅色瓷面卡（不做深色）
    assert "glow" not in bv.lower() and "box-shadow" not in bv.lower()
    assert 'import.meta.glob("./BizConflicts.tsx", { eager: true })' in bv            # C2 的「信息不一致」卡挂载点（文件不在 = 不挂）
    assert "{BizConflicts && <BizConflicts demo={demo} notify={notify} />}" in bv
    api = _r("bizviewApi.ts")
    assert "addRule: (rule: Record<string, any>) => withReauth(" in api
    assert "saveSettings: (settings: Record<string, any>) =>\n    withReauth(" in api
    assert "disableRule: (id: number) => withReauth(" in api
