"""全站按钮统一：样式只挂 2.0 浅色外壳、阴影不带紫色发光、果冻弹簧装在外壳入口且尊重减少动态效果。"""
from __future__ import annotations

import pathlib
import re

SRC = pathlib.Path(__file__).resolve().parents[3] / "frontend" / "src"
CSS = (SRC / "buttons.css").read_text(encoding="utf-8")
JELLY = (SRC / "jelly.ts").read_text(encoding="utf-8")
APP = (SRC / "LiquidApp.tsx").read_text(encoding="utf-8")


BTN = (".qk-pri", ".qk-obtn", ".qs-btn", ".qk-tg", ".qs-sw")


def _button_rules() -> list[tuple[str, str]]:
    out = []
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", CSS):
        sel, body = m.group(1).strip(), m.group(2)
        if sel.startswith(("@", "/*")) or not any(b in sel for b in BTN):
            continue
        out.append((sel, body))
    return out


def test_rules_scoped_to_light_shell() -> None:
    for sel, _ in _button_rules():
        for part in sel.split(","):
            if part.strip() and any(b in part for b in BTN):
                assert part.strip().split("*/")[-1].strip().startswith(".qk-calm"), part   # 旧版/深色分支零影响


def test_no_purple_glow_in_shadows() -> None:
    for _, body in _button_rules():
      for m in re.finditer(r"box-shadow:([^;]+);", body):
        val = m.group(1)
        assert "acc" not in val and "109, 40, 217" not in val.replace("rgba(109, 40, 217, .45)", ""), val  # 只允许焦点环用紫


def test_jelly_installed_after_styles_and_respects_reduced_motion() -> None:
    assert APP.index('import "./calm.css"') < APP.index('import "./buttons.css"')
    assert "installJelly();" in APP
    assert "prefers-reduced-motion: reduce" in JELLY
    assert ".qk-calm .qk-pri, .qk-calm .qk-obtn, .qk-calm .qs-btn" in JELLY
