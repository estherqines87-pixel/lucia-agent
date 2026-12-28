"""Eagle（6.0 起的 XML 格式·含 Fusion 电子设计导出的）电路板 / 原理图解析器——工程文件读取框架·硬件类（只用标准库）。

**只在识别隔离容器 kbvision 里、由 eng_runner 起的一次性子进程里跑**。主服务从不 import 本模块。
- `.brd`：元件（位号 / 值 / 封装 / 顶底面·rot 带 M = 放在底面）、铜层数（设计规则里的层叠 layerSetup）、
  板子外形（Dimension 层 20 上的线 / 弧 / 圆·按真实圆弧外扩算）、网络数、过孔与焊盘钻孔按孔径分组；
- `.sch`：元件（没有封装的器件 = 电源 / 接地 / 图框符号，不算元件）、BOM、网络数、页数。
Eagle 6.0 以前的二进制格式不在这里（文件头认不出 → 主服务给导出指引）。XML 一律经 pcb_common.parse_xml（拒实体声明）。
"""
from __future__ import annotations

import math
import re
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
    parse_xml,
    size_dict,
)

VERSION = 1
TOP_N = ef.TOP_N


def _f(e: ET.Element, k: str, d: float = 0.0) -> float:
    try:
        return float(e.get(k, d))
    except (TypeError, ValueError):
        return d


def _wire(box: Box, w: ET.Element) -> None:
    x1, y1, x2, y2 = _f(w, "x1"), _f(w, "y1"), _f(w, "x2"), _f(w, "y2")
    curve = _f(w, "curve")
    if not curve:
        box.add(x1, y1)
        box.add(x2, y2)
        return
    th = math.radians(curve)
    dx, dy = x2 - x1, y2 - y1
    c = math.hypot(dx, dy)
    if c <= 0 or abs(math.sin(th / 2)) < 1e-12:
        box.add(x1, y1)
        box.add(x2, y2)
        return
    r = c / (2 * abs(math.sin(th / 2)))
    h = r * math.cos(th / 2)                       # 弦中点到圆心（正 = 在弦左侧·逆时针弧）
    mx, my = (x1 + x2) / 2, (y1 + y2) / 2
    nx, ny = -dy / c, dx / c
    sgn = 1 if th > 0 else -1
    cx, cy = mx + sgn * h * nx, my + sgn * h * ny
    box.add_arc(cx, cy, r, math.atan2(y1 - cy, x1 - cx), th)


def _copper_layers(root: ET.Element) -> tuple[int | None, str]:
    for p in root.iter("param"):
        if p.get("name") == "layerSetup":
            v = p.get("value") or ""
            nums = {int(n) for n in re.findall(r"\d+", v) if 1 <= int(n) <= 16}
            if nums:
                return len(nums), "layer_setup"
    return None, ""


def _packages(root: ET.Element) -> dict[tuple[str, str], ET.Element]:
    out: dict[tuple[str, str], ET.Element] = {}
    for lib in root.iter("library"):
        ln = lib.get("name", "")
        pk = lib.find("packages")
        for p in (pk if pk is not None else []):
            out[(ln, p.get("name", ""))] = p
    return out


def analyze_board(root: ET.Element, ver: str) -> dict[str, Any]:
    board = root.find("./drawing/board")
    assert board is not None
    pkgs = _packages(board)
    parts: list[dict[str, Any]] = []
    holes: list[tuple[float, str]] = []
    pads = smds = 0
    for el in board.iter("element"):
        pk = pkgs.get((el.get("library", ""), el.get("package", "")))
        npad = nsmd = 0
        if pk is not None:
            for p in pk.iter("pad"):
                npad += 1
                d = _f(p, "drill")
                if d > 0:
                    holes.append((d, "pth"))
            nsmd = sum(1 for _ in pk.iter("smd"))
            for h in pk.iter("hole"):
                holes.append((_f(h, "drill"), "npth"))
        pads += npad
        smds += nsmd
        rot = el.get("rot") or ""
        parts.append({"ref": el.get("name", ""), "value": el.get("value", ""), "footprint": el.get("package", ""),
                      "side": "bottom" if "M" in rot.upper() else "top",
                      "bom": (npad + nsmd) > 0 if pk is not None else True,
                      "dnp": (el.get("populate") or "").lower() == "no"})
    plain = board.find("plain")
    edge = Box()
    for w in (plain if plain is not None else []):
        if w.get("layer") != "20":
            continue
        if w.tag == "wire":
            _wire(edge, w)
        elif w.tag == "circle":
            edge.add_circle(_f(w, "x"), _f(w, "y"), _f(w, "radius"))
        elif w.tag == "rectangle":
            edge.add(_f(w, "x1"), _f(w, "y1"))
            edge.add(_f(w, "x2"), _f(w, "y2"))
        elif w.tag == "polygon":
            for v in w.iter("vertex"):
                edge.add(_f(v, "x"), _f(v, "y"))
    for h in (plain.iter("hole") if plain is not None else []):
        holes.append((_f(h, "drill"), "npth"))
    vias: Counter[float] = Counter()
    sigs = board.find("signals")
    nets = 0
    for sg in (sigs if sigs is not None else []):
        if sg.tag != "signal":
            continue
        nets += 1
        for v in sg.iter("via"):
            vias[round(_f(v, "drill"), 3)] += 1
    cu, cu_src = _copper_layers(board)
    return board_summary(
        "eagle_brd", "board", parts, tool=f"Eagle {ver}".strip(), board=size_dict(edge, source="dimension"),
        copper=cu, copper_source=cu_src, nets=nets, vias=[[d, n] for d, n in vias.most_common(TOP_N)],
        via_total=sum(vias.values()), holes=hole_groups(holes), hole_total=len([h for h in holes if h[0] > 0]),
        pads=pads + smds)


def analyze_schematic(root: ET.Element, ver: str) -> dict[str, Any]:
    sch = root.find("./drawing/schematic")
    assert sch is not None
    devs: dict[tuple[str, str, str], str | None] = {}       # (库, 器件集, 器件) → 封装（None = 没有封装 = 不是实物）
    for lib in sch.iter("library"):
        ln = lib.get("name", "")
        dss = lib.find("devicesets")
        for ds in (dss if dss is not None else []):
            for d in ds.iter("device"):
                devs[(ln, ds.get("name", ""), d.get("name", ""))] = d.get("package")
    parts: list[dict[str, Any]] = []
    for p in sch.iter("part"):
        key = (p.get("library", ""), p.get("deviceset", ""), p.get("device", ""))
        pkg = devs.get(key, "?")
        virtual = pkg is None
        value = p.get("value") or (p.get("deviceset", "") + p.get("device", ""))
        parts.append({"ref": p.get("name", ""), "value": value, "footprint": "" if pkg in (None, "?") else pkg,
                      "side": "", "power": virtual, "dnp": (p.get("populate") or "").lower() == "no"})
    nets = {n.get("name", "") for n in sch.iter("net")}
    sheets = sch.find("sheets")
    n_sheets = len(list(sheets)) if sheets is not None else 0
    mods = sch.find("modules")
    return board_summary("eagle_sch", "schematic", parts, tool=f"Eagle {ver}".strip(), nets=len(nets - {""}),
                         pages=n_sheets, has_modules=mods is not None and len(mods) > 0)


def process_file(path: str, name: str = "") -> dict[str, Any]:
    with open(path, "rb") as fh:
        raw = fh.read()
    try:
        root = parse_xml(raw)
    except UnsafeXmlError:
        return fail("parse_failed", "entity")
    except ET.ParseError:
        return fail("eagle_binary" if not raw.lstrip()[:1] == b"<" else "parse_failed")
    if root.tag != "eagle":
        return fail("not_recognized")
    ver = root.get("version", "")
    try:
        if root.find("./drawing/board") is not None:
            s = analyze_board(root, ver)
        elif root.find("./drawing/schematic") is not None:
            s = analyze_schematic(root, ver)
        elif root.find("./drawing/library") is not None:
            return fail("eagle_library")
        else:
            return fail("not_recognized")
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
