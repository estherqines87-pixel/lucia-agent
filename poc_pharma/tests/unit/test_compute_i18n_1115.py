# ruff: noqa: N802 - 测试名用中文写清楚锁的是什么
"""发到界面的固定文字都有英文和马来语（前端 td(e.detail) / td(字段) 直出，AI 不可用时不能停在中文）。

扫：compute_lib_api 的 HTTPException(detail=…)·各模块 *Error(code, "…") 的人话·模板标题 / 一句话说明 / 参数说明·口径示例。
新面板 ComputeHub.tsx 的每一句中文由 test_i18n_coverage_1013 的 NEW_PANELS 管。
"""
from __future__ import annotations

import ast
import pathlib

from poc_pharma.tests.unit.test_i18n_coverage_1013 import _cjk, _const_str, _keys

PKG = pathlib.Path(__file__).resolve().parents[2]
ERR_CLASSES = {"MetricError", "AlgoError", "ScheduleError", "SnapshotError", "HTTPException", "_pause", "_fail_count"}
FILES = ("compute_lib_api.py", "shared/compute_metrics.py", "shared/compute_algos.py", "shared/compute_schedules.py",
         "shared/data_snapshots.py")


def _backend_msgs() -> list[str]:
    out: list[str] = []
    for f in FILES:
        p = PKG / f
        if not p.exists():
            continue
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) in ERR_CLASSES:
                for kw in node.keywords:
                    if kw.arg == "detail" and (s := _const_str(kw.value)):
                        out.append(s)
                if len(node.args) >= 2 and (s := _const_str(node.args[1])):
                    out.append(s)
    from poc_pharma.shared import compute_metrics, compute_templates
    out.append(f"口径最多定 {compute_metrics.MAX_METRICS} 个，先停用用不上的。")
    for t in compute_templates.TEMPLATES.values():
        out += [t.title["zh"], t.summary, *t.params.values()]
    for s in compute_metrics.SUGGESTED:
        out += [s["name"], s["definition"], s["formula"]]
    return [s for s in dict.fromkeys(out) if _cjk(s)]


def test_界面上会出现的后端文字都有英文和马来语() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    msgs = _backend_msgs()
    assert len(msgs) > 30
    miss = [m for m in msgs if m not in en or m not in ms]
    assert not miss, "缺译：\n" + "\n".join(miss[:40])
