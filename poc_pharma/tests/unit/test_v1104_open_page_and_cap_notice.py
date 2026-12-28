"""审查报告两条 的核实锁。

①对话里「打开」按钮（lucia_action 的 open_page）：后端已按角色拦（非老板拿不到老板页的按钮）；前端 openTarget
  也有兜底——页面名一律走 setPage，进的是同一个页体守卫（MENU_ROLES 不含本人角色 → 只出「这一页需要老板权限」），
  浅色下「价格管理」并进台账页时价格那一页同样按角色隐藏。两处角色表要一致。
②能力权限面板：权限管控（FF_RBAC）关着时，面板顶上明说「这里的设置要打开它才生效」（已有·锁住别丢）。
"""
from __future__ import annotations

import json
import pathlib
import re

from poc_pharma import sys_actions_api as sa

ROOT = pathlib.Path(__file__).resolve().parents[3]
APP = (ROOT / "frontend/src/LiquidApp.tsx").read_text(encoding="utf-8")


def _menu_roles() -> dict[str, list[str]]:
    i = APP.index("const MENU_ROLES: Record<string, string[]> = {")
    body = APP[i:APP.index("};", i)]
    return {k: json.loads("[" + v + "]") for k, v in re.findall(r'"([^"]+)":\s*\[([^\]]*)\]', body)}


def test_open_target_goes_through_page_guard() -> None:
    i = APP.index("openTarget={(tg) => {")
    seg = APP[i:APP.index("}}", i) + 2]
    # @ 开头的只开本人自己的弹窗（改密码 / 个人资料）；其余页面名一律 setPage——进同一个页体守卫
    assert 'if (tg === "@pw")' in seg and 'tg.startsWith("@profile:")' in seg and "setPage(tg);" in seg
    assert "if (!demo && MENU_ROLES[pageKey] && !MENU_ROLES[pageKey].includes(myRole)) {" in APP
    assert 't("这一页需要老板权限 · 请用老板账号查看")' in APP
    # 浅色下「价格管理」并进台账页：价格那一页只给 priceOk（同一张 MENU_ROLES）
    assert 'const priceOk = MENU_ROLES["价格管理"].includes(myRole);' in APP
    assert "if (dark || !priceOk) return ledgerBody;" in APP


def test_open_page_roles_match_frontend_menu_roles() -> None:
    """后端「本人办」按钮能去的老板/经理页，角色口径必须和前端 MENU_ROLES 一致（不能后端放、前端拦或反过来）。"""
    menu = _menu_roles()
    for key, (page, _label) in sa.OPEN_TARGETS.items():
        if page in menu:
            need = sa.OPEN_TARGET_ROLES.get(key)
            assert need is not None, f"{key}→{page} 是限角色页面，后端也必须限"
            assert set(need) <= set(menu[page]), f"{key}：后端放行的角色 {set(need)} 超出前端 {menu[page]}"
    for key, roles in sa.OPEN_TARGET_ROLES.items():
        assert key in sa.OPEN_TARGETS


def test_capability_panel_states_rbac_off() -> None:
    panel = (ROOT / "frontend/src/CapabilityPanel.tsx").read_text(encoding="utf-8")
    msg = "「权限管控」现在关着——这里的设置要打开它才生效（在「权限开关」里）"
    assert "cap && cap.rbac_on === false" in panel and f't("{msg}")' in panel
    for f in ("i18n_en.ts", "i18n_ms.ts"):
        assert f'"{msg}":' in (ROOT / "frontend/src" / f).read_text(encoding="utf-8")
    api = (ROOT / "poc_pharma/capability_api.py").read_text(encoding="utf-8")
    assert 'out["rbac_on"] = runtime_flags.is_on_for(_eid(user), "FF_RBAC")' in api
