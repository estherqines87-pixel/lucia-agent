# ruff: noqa: N802
"""C12 数据中枢：后端发到界面的固定文字（报错 MSG / 统一字段叫法 / 来源与实体叫法 / 报表与体检的固定标题列名）都有英文和马来语。
前端面板 BizDataTools.tsx 的每一句中文由 test_i18n_coverage_1013 的 NEW_PANELS 锁。"""
from __future__ import annotations

import json
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[3] / "frontend" / "src"


def _keys(name: str) -> set[str]:
    out: set[str] = set()
    for m in re.finditer(r'^\s*"((?:[^"\\]|\\.)*)"\s*:', (SRC / name).read_text(encoding="utf-8"), re.M):
        try:
            out.add(json.loads(f'"{m.group(1)}"'))
        except ValueError:
            pass
    return out


def _cjk(s: str) -> bool:
    return any("一" <= c <= "鿿" for c in s)


def _labels() -> list[str]:
    from poc_pharma import datahub_api
    from poc_pharma.shared import datahub_common as dc
    from poc_pharma.shared import field_mapping as fm
    out: list[str] = [*datahub_api.MSG.values(), *fm.MSG.values(), *dc.KIND_CN.values(), *dc.FAMILY_CN.values(), dc.UNAVAILABLE]
    for fields in fm.TARGETS.values():
        out += list(fields.values())
    for k in ("bizdata", "bizreports", "data_health"):
        try:
            mod = __import__(f"poc_pharma.shared.{k}", fromlist=["UI_TEXT"])
        except ImportError:
            continue
        out += list(getattr(mod, "UI_TEXT", ()))
        out += list(getattr(mod, "MSG", {}).values())
    return [s for s in out if _cjk(s)]


def test_后端固定文字都有英文和马来语() -> None:
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    miss = sorted({s for s in _labels() if s not in en or s not in ms})
    assert not miss, "缺译：\n" + "\n".join(miss[:40])
