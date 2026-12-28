"""IPC-2581（电路板制造数据交换 XML·A / B / C 版）解析器——工程文件读取框架·硬件类（只用标准库）。

**只在识别隔离容器 kbvision 里、由 eng_runner 起的一次性子进程里跑**。主服务从不 import 本模块。
读出：元件（Ecad 里的 Component：位号 / 封装 / 顶底面）+ BOM（Bom 里的 BomItem：料号 / 数量 / 值）、层叠（导电层 /
平面层个数、总厚度）、板子外形（Profile 多边形·含圆弧的真实外扩）、网络数、钻孔（钻孔层上的 Hole 按孔径 + 金属化分组）。
单位按文件头 CadHeader 的 units（英寸 / 毫米 / 微米）换算成毫米。XML 一律经 pcb_common.parse_xml（拒实体声明）。
"""
from __future__ import annotations

import sys
import xml.etree.ElementTree as ET
from collections import Counter
from typing import Any

from poc_pharma.shared import eng_files as ef
from poc_pharma.shared.eng_files import fail
from poc_pharma.shared.pcb_common import (
    Box,
    UnsafeXmlError,
    board_summary,
    hole_groups,
    local,
    parse_xml,
    size_dict,
)

VERSION = 1
TOP_N = ef.TOP_N
_UNITS = {"INCH": 25.4, "MILLIMETER": 1.0, "MICRON": 0.001, "MM": 1.0}
_COPPER = {"CONDUCTOR", "PLANE", "MIXED", "SIGNAL", "POWER_GROUND", "CONDFILM", "CONDFOIL", "PLANE_SIGNAL"}


def _strip_ns(root: ET.Element) -> None:
    for e in root.iter():
        e.tag = local(e.tag)


def _f(e: ET.Element, k: str, d: float = 0.0) -> float:
    try:
        return float(e.get(k, d))
    except (TypeError, ValueError):
        return d


def _profile(step: ET.Element, f: float) -> Box:
    box = Box()
    prof = step.find("Profile")
    if prof is None:
        return box
    for poly in prof.iter("Polygon"):
        px = py = None
        for st in poly:
            if st.tag == "PolyBegin":
                px, py = _f(st, "x") * f, _f(st, "y") * f
                box.add(px, py)
            elif st.tag == "PolyStepSegment":
                px, py = _f(st, "x") * f, _f(st, "y") * f
                box.add(px, py)
            elif st.tag == "PolyStepCurve" and px is not None and py is not None:
                ex, ey = _f(st, "x") * f, _f(st, "y") * f
                cx, cy = _f(st, "centerX") * f, _f(st, "centerY") * f
                cw = (st.get("clockwise") or "").lower() == "true"
                box.add_arc_center(cx, cy, px, py, ex, ey, ccw=not cw)
                px, py = ex, ey
    return box


def analyze(root: ET.Element) -> dict[str, Any]:
    _strip_ns(root)
    rev = root.get("revision", "")
    hdr = root.find("./Ecad/CadHeader")
    f = _UNITS.get(((hdr.get("units") if hdr is not None else "") or "").upper(), 0.0)
    unit_known = f > 0
    if not unit_known:
        f = 1.0
    layers = root.findall("./Ecad/CadData/Layer")
    side_of_layer = {ly.get("name", ""): (ly.get("side") or "").upper() for ly in layers}
    copper = [ly.get("name", "") for ly in layers if (ly.get("layerFunction") or "").upper() in _COPPER]
    others = [ly.get("name", "") for ly in layers if (ly.get("layerFunction") or "").upper() not in _COPPER]
    thick = None
    st = root.find("./Ecad/CadData/Stackup")
    if st is not None and st.get("overallThickness"):
        thick = round(_f(st, "overallThickness") * f, 3)
    # BOM：位号 → (料号, 值)
    bom_of: dict[str, tuple[str, str]] = {}
    bom_qty: Counter[str] = Counter()
    for bi in root.iter("BomItem"):
        oem = bi.get("OEMDesignNumberRef", "")
        value = ""
        for t in bi.iter("Textual"):
            if (t.get("textualCharacteristicName") or "").upper() in ("VALUE", "PART_VALUE", "COMP_VALUE"):
                value = t.get("textualCharacteristicValue") or ""
                break
        for rd in bi.iter("RefDes"):
            if (rd.get("populate") or "true").lower() != "false":
                bom_of[rd.get("name", "")] = (oem, value)
        try:
            bom_qty[oem] += int(float(bi.get("quantity") or 0))
        except ValueError:
            pass
    steps = root.findall("./Ecad/CadData/Step")
    step = max(steps, key=lambda s: len(s.findall("Component"))) if steps else None
    parts: list[dict[str, Any]] = []
    holes: list[tuple[float, str]] = []
    nets = 0
    board: dict[str, Any] = {}
    if step is not None:
        for c in step.findall("Component"):
            ref = c.get("refDes", "")
            oem, value = bom_of.get(ref, (c.get("part", ""), ""))
            side = side_of_layer.get(c.get("layerRef", ""), "")
            parts.append({"ref": ref, "value": value or oem, "footprint": c.get("packageRef", ""),
                          "side": "bottom" if side == "BOTTOM" else ("top" if side == "TOP" else ""),
                          "bom": ref in bom_of if bom_of else True})
        nets = len({n.get("name", "") for n in step.iter("LogicalNet")} - {""}) or \
            len({n.get("name", "") for n in step.iter("PhyNet")} - {""})
        for lf in step.iter("LayerFeature"):
            for h in lf.iter("Hole"):
                plat = (h.get("platingStatus") or "").upper()
                holes.append((_f(h, "diameter") * f, "via" if plat == "VIA" else ("npth" if plat == "NONPLATED" else "pth")))
        board = size_dict(_profile(step, f), source="profile") if unit_known else {}
    elif bom_of:
        parts = [{"ref": r, "value": v or o, "footprint": "", "side": ""} for r, (o, v) in bom_of.items()]
    cu_n = len(copper) or None
    return board_summary(
        "ipc2581", "board_data", parts, tool=f"IPC-2581 {rev}".strip(), board=board, thickness=thick,
        copper=cu_n, copper_names=copper[:TOP_N], layers_other=others[:TOP_N], nets=nets or None,
        holes=hole_groups(holes), hole_total=len(holes), steps=[s.get("name", "")[:60] for s in steps][:10],
        unit_missing=not unit_known, bom_file_qty=sum(bom_qty.values()) or None)


def process_file(path: str, name: str = "") -> dict[str, Any]:
    with open(path, "rb") as fh:
        raw = fh.read()
    try:
        root = parse_xml(raw)
    except UnsafeXmlError:
        return fail("parse_failed", "entity")
    except ET.ParseError:
        return fail("parse_failed")
    if local(root.tag) != "IPC-2581":
        return fail("not_recognized")
    try:
        s = analyze(root)
    except MemoryError:
        return fail("too_complex")
    counts = {"parts": s["parts"]["total"], "bom_kinds": s.get("bom_kinds", 0), "copper_layers": s.get("copper") or 0,
              "nets": s.get("nets") or 0}
    return {"ok": True, "version": VERSION, "summary": s, "counts": counts, "warnings": [], "truncated": False}


def available() -> bool:
    return True


if __name__ == "__main__":
    from poc_pharma.shared import eng_runner
    sys.exit(eng_runner.child_main(sys.argv[1:], process_file))
