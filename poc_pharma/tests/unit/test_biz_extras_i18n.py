# ruff: noqa: N802
"""（118–127·115）：后端发到界面的固定文字都有英文和马来语（MSG 表 / HTTPException detail / 回包 error·note）。新功能的接
口文件与模块加进 FILES。"""
from __future__ import annotations

import ast
from pathlib import Path

from poc_pharma.tests.unit.test_i18n_coverage_1013 import _cjk, _const_str, _keys

BACK = Path(__file__).resolve().parents[2]
FILES = ("assistants_api.py", "shared/custom_assistants.py", "face_meeting_api.py", "shared/face_meeting.py",
         "inquiry_api.py", "shared/inquiry_router.py", "triggers_api.py", "shared/auto_triggers.py",
         "mini_apps_api.py", "shared/mini_apps.py", "meeting_issues_api.py", "shared/meeting_issues.py",
         "booking_api.py", "shared/booking.py", "prospects_api.py", "shared/prospects.py")


def _msgs(rel: str) -> list[str]:
    out: list[str] = []
    tree = ast.parse((BACK / rel).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "HTTPException":
            out += [s for kw in node.keywords if kw.arg == "detail" and (s := _const_str(kw.value))]
        elif isinstance(node, ast.Dict):
            out += [s for k, v in zip(node.keys, node.values)
                    if isinstance(k, ast.Constant) and k.value in ("error", "note") and (s := _const_str(v))]
        elif (isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and node.targets[0].id == "MSG"
              and isinstance(node.value, ast.Dict)):
            out += [s for v in node.value.values if (s := _const_str(v))]
    return [s for s in out if _cjk(s)]


def test_后端界面文案都有英文和马来语() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    msgs = [s for f in FILES for s in _msgs(f)]
    assert len(msgs) > 10
    miss = [s for s in dict.fromkeys(msgs) if s not in en or s not in ms]
    assert not miss, "缺译：\n" + "\n".join(miss[:30])
