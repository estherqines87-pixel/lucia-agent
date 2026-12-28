"""KiCad 电路板 / 原理图解析器——工程文件读取框架·硬件类（只用标准库·自写 S 表达式解析）。

**只在识别隔离容器 kbvision 里、由 eng_runner 起的一次性子进程里跑**。主服务从不 import 本模块。
- `.kicad_pcb`（KiCad 4~10）：元件（位号 / 值 / 封装 / 顶底面 / 是否进 BOM / 不贴）、铜层数、板子外形（Edge.Cuts 层上的
  直线 / 圆弧 / 圆 / 矩形 / 多边形·含封装里画的外形线·圆弧按真实外扩算；贝塞尔曲线按取点近似并标「约」）、网络数、
  过孔与钻孔按孔径分组；
- `.kicad_sch`（KiCad 6~10）：符号（电源符号不算元件）、BOM、子图（子图里的元件不在这个文件里·如实点名）、
  带名字的网络标签；KiCad 6 根原理图里的 symbol_instances 覆盖整个层次设计时，按它统计全设计；
- 老版 `.sch`（KiCad 5 及以前的 EESchema 格式）：$Comp 元件块 + $Sheet 子图 + 网络标签。
数字全是程序逐项数出来的。
"""
from __future__ import annotations

import math
import re
import sys
from collections import Counter
from typing import Any

from poc_pharma.shared import eng_files as ef
from poc_pharma.shared import eng_sniff as sn
from poc_pharma.shared.eng_files import fail
from poc_pharma.shared.pcb_common import Box, board_summary, hole_groups, size_dict

VERSION = 1
MAX_TOKENS = 40_000_000
TOP_N = ef.TOP_N

_TOK = re.compile(r'\(|\)|"(?:[^"\\]|\\.)*"|[^\s()"]+')


class Q(str):
    """带引号的字符串（与裸符号区分）。"""


def parse_sexpr(text: str) -> list[Any]:
    """S 表达式 → 嵌套 list（不递归·有符号数上限）。"""
    root: list[Any] = []
    stack: list[list[Any]] = [root]
    n = 0
    for m in _TOK.finditer(text):
        n += 1
        if n > MAX_TOKENS:
            raise MemoryError("too many tokens")
        t = m.group(0)
        if t == "(":
            node: list[Any] = []
            stack[-1].append(node)
            stack.append(node)
        elif t == ")":
            if len(stack) > 1:
                stack.pop()
        elif t[0] == '"':
            s = t[1:-1]
            if "\\" in s:
                s = re.sub(r"\\(.)", lambda mm: {"n": "\n", "t": "\t"}.get(mm.group(1), mm.group(1)), s)
            stack[-1].append(Q(s))
        else:
            stack[-1].append(t)
    if not root or not isinstance(root[0], list):
        raise ValueError("no sexpr")
    return root[0]


def head(n: Any) -> str:
    return str(n[0]) if isinstance(n, list) and n and isinstance(n[0], str) else ""


def kids(n: list[Any], key: str) -> list[list[Any]]:
    return [c for c in n[1:] if isinstance(c, list) and c and c[0] == key]


def kid(n: list[Any], key: str) -> list[Any] | None:
    for c in n[1:]:
        if isinstance(c, list) and c and c[0] == key:
            return c
    return None


def val(n: list[Any] | None, i: int = 1, default: Any = None) -> Any:
    if n is None or len(n) <= i:
        return default
    return n[i]


def num(n: list[Any] | None, i: int = 1, default: float = 0.0) -> float:
    try:
        return float(val(n, i, default))
    except (TypeError, ValueError):
        return default


def xy(n: list[Any] | None) -> tuple[float, float]:
    return num(n, 1), num(n, 2)


def _yes(n: list[Any] | None) -> bool | None:
    if n is None:
        return None
    v = str(val(n, 1, "yes")).lower()
    return v in ("yes", "true", "1", "")


# ════════════════ .kicad_pcb ════════════════
def _fp_props(fp: list[Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in kids(fp, "property"):
        if len(p) >= 3:
            out[str(p[1])] = str(p[2])
    for t in kids(fp, "fp_text"):
        if len(t) >= 3 and str(t[1]) in ("reference", "value"):
            out.setdefault("Reference" if str(t[1]) == "reference" else "Value", str(t[2]))
    return out


def _rot(lx: float, ly: float, deg: float) -> tuple[float, float]:
    if not deg:
        return lx, ly
    a = math.radians(deg)
    return lx * math.cos(a) + ly * math.sin(a), -lx * math.sin(a) + ly * math.cos(a)


def _edge_shape(g: list[Any], box: Box, tf: Any) -> bool:
    """一个 Edge.Cuts 图元 → 加进外形范围。返回是否用了近似（贝塞尔）。tf：局部坐标 → 板坐标。"""
    h = head(g).replace("fp_", "gr_")
    if h == "gr_line":
        box.add(*tf(*xy(kid(g, "start"))))
        box.add(*tf(*xy(kid(g, "end"))))
    elif h == "gr_rect":
        (x0, y0), (x1, y1) = xy(kid(g, "start")), xy(kid(g, "end"))
        for p in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
            box.add(*tf(*p))
    elif h == "gr_circle":
        c, e = xy(kid(g, "center")), xy(kid(g, "end"))
        cx, cy = tf(*c)
        box.add_circle(cx, cy, math.hypot(e[0] - c[0], e[1] - c[1]))
    elif h == "gr_arc":
        if kid(g, "mid") is not None:                       # KiCad 6+：起点 / 中间点 / 终点
            box.add_arc_3pt(*tf(*xy(kid(g, "start"))), *tf(*xy(kid(g, "mid"))), *tf(*xy(kid(g, "end"))))
        else:                                               # KiCad 5：start = 圆心，end = 起点，angle = 扫角（度）
            c, s = tf(*xy(kid(g, "start"))), tf(*xy(kid(g, "end")))
            box.add_arc(c[0], c[1], math.hypot(s[0] - c[0], s[1] - c[1]),
                        math.atan2(s[1] - c[1], s[0] - c[0]), math.radians(num(kid(g, "angle"))))
    elif h in ("gr_poly", "gr_curve"):
        pts_n = kid(g, "pts")
        pts: list[tuple[float, float]] = []
        for p in (pts_n or [])[1:]:
            if head(p) == "xy":
                pts.append(tf(*xy(p)))
            elif head(p) == "arc":
                box.add_arc_3pt(*tf(*xy(kid(p, "start"))), *tf(*xy(kid(p, "mid"))), *tf(*xy(kid(p, "end"))))
        if h == "gr_curve":
            box.add_bezier(pts)
            return True
        for p2 in pts:
            box.add(*p2)
    return False


def _on_edge(g: list[Any]) -> bool:
    ly = kid(g, "layer")
    if ly is not None and str(val(ly)) in ("Edge.Cuts", "Edge_Cuts"):
        return True
    lys = kid(g, "layers")
    return bool(lys and any(str(x) in ("Edge.Cuts", "Edge_Cuts") for x in lys[1:]))


def analyze_pcb(root: list[Any]) -> dict[str, Any]:
    gen = str(val(kid(root, "generator"), 1, "") or "")
    gver = str(val(kid(root, "generator_version"), 1, "") or "")
    ver = str(val(kid(root, "version"), 1, "") or "")
    tool = "KiCad" + (f" {gver}" if gver else "") if gen in ("pcbnew", "") else gen
    copper: list[str] = []
    others: list[str] = []
    lay = kid(root, "layers")
    for e in (lay or [])[1:]:
        if isinstance(e, list) and len(e) >= 3:
            nm, typ = str(e[1]), str(e[2])
            if nm.endswith(".Cu") and typ in ("signal", "power", "mixed", "jumper"):
                copper.append(nm)
            else:
                others.append(nm)
    thick = None
    gen_n = kid(root, "general")
    if gen_n is not None and kid(gen_n, "thickness") is not None:
        thick = round(num(kid(gen_n, "thickness")), 3)
    parts: list[dict[str, Any]] = []
    edge = Box()
    approx = False
    holes: list[tuple[float, str]] = []
    slots = 0
    pads = 0
    pad_nets: set[str] = set()
    fps = kids(root, "footprint") or kids(root, "module")
    for fp in fps:
        props = _fp_props(fp)
        at = kid(fp, "at")
        fx, fy, frot = num(at, 1), num(at, 2), num(at, 3)
        side = "bottom" if str(val(kid(fp, "layer"), 1, "")) == "B.Cu" else "top"
        attrs = {str(a) for a in (kid(fp, "attr") or [])[1:]}
        dnp = "dnp" in attrs or bool(_yes(kid(fp, "dnp")))
        no_bom = "exclude_from_bom" in attrs or "board_only" in attrs or _yes(kid(fp, "exclude_from_bom")) is True
        parts.append({"ref": props.get("Reference", ""), "value": props.get("Value", ""),
                      "footprint": str(val(fp, 1, "") or "").split(":", 1)[-1], "side": side,
                      "bom": not no_bom, "dnp": dnp})

        def tf(lx: float, ly: float, _fx: float = fx, _fy: float = fy, _r: float = frot) -> tuple[float, float]:
            rx, ry = _rot(lx, ly, _r)
            return _fx + rx, _fy + ry
        for g in fp[1:]:
            if isinstance(g, list) and head(g).startswith("fp_") and _on_edge(g):
                approx |= _edge_shape(g, edge, tf)
        for pd in kids(fp, "pad"):
            pads += 1
            typ = str(val(pd, 2, ""))
            dr = kid(pd, "drill")
            if dr is not None and typ in ("thru_hole", "np_thru_hole"):
                if str(val(dr, 1, "")) == "oval":
                    slots += 1
                else:
                    d = num(dr, 1)
                    if d > 0:
                        holes.append((d, "npth" if typ == "np_thru_hole" else "pth"))
            nn = kid(pd, "net")
            if nn is not None:
                nm = str(val(nn, 2 if len(nn) > 2 else 1, "") or "")
                if nm:
                    pad_nets.add(nm)
    for g in root[1:]:
        if isinstance(g, list) and head(g).startswith("gr_") and _on_edge(g):
            approx |= _edge_shape(g, edge, lambda a, b: (a, b))
    vias: Counter[float] = Counter()
    for v in kids(root, "via"):
        vias[round(num(kid(v, "drill")), 3)] += 1
    nets = {str(val(n, 2, "")) for n in kids(root, "net") if len(n) > 2 and str(val(n, 2, ""))}
    nets |= pad_nets
    unconnected = sum(1 for n in nets if n.startswith("unconnected-"))
    title = str(val(kid(kid(root, "title_block") or ["title_block"], "title"), 1, "") or "")
    board = size_dict(edge, source="edge_cuts", approx=approx)
    return board_summary(
        "kicad_pcb", "board", parts, tool=tool, file_version=ver, title=title[:80], board=board, thickness=thick,
        copper=len(copper) or None, copper_names=copper[:TOP_N], layers_other=others[:TOP_N],
        nets=len(nets) - unconnected if nets else None, nets_unconnected=unconnected,
        vias=[[d, n] for d, n in vias.most_common(TOP_N)], via_total=sum(vias.values()),
        holes=hole_groups(holes), hole_total=len(holes), slots=slots, pads=pads,
        tracks=len(kids(root, "segment")) + len(kids(root, "arc")))


# ════════════════ .kicad_sch ════════════════
def _sym_props(s: list[Any]) -> dict[str, str]:
    return {str(p[1]): str(p[2]) for p in kids(s, "property") if len(p) >= 3}


def analyze_sch(root: list[Any]) -> dict[str, Any]:
    gver = str(val(kid(root, "generator_version"), 1, "") or "")
    ver = str(val(kid(root, "version"), 1, "") or "")
    lib_power: set[str] = set()
    lib_nobom: set[str] = set()
    ls = kid(root, "lib_symbols")
    for s in kids(ls or ["lib_symbols"], "symbol"):
        nm = str(val(s, 1, ""))
        if kid(s, "power") is not None:
            lib_power.add(nm)
        if _yes(kid(s, "in_bom")) is False:
            lib_nobom.add(nm)
    parts: list[dict[str, Any]] = []
    power_vals: set[str] = set()
    for s in kids(root, "symbol"):
        lib_id = str(val(kid(s, "lib_id"), 1, "") or "")
        pr = _sym_props(s)
        ref = pr.get("Reference", "")
        is_power = lib_id in lib_power or ref.startswith("#")
        if is_power:
            power_vals.add(pr.get("Value", ""))
        in_bom = _yes(kid(s, "in_bom"))
        parts.append({"ref": ref, "value": pr.get("Value", ""), "footprint": pr.get("Footprint", "").split(":", 1)[-1],
                      "side": "", "power": is_power,
                      "bom": not (in_bom is False or lib_id in lib_nobom), "dnp": bool(_yes(kid(s, "dnp")))})
    whole = False
    si = kid(root, "symbol_instances")          # KiCad 6 根原理图：整个层次设计的全部符号实例
    if si is not None:
        inst = []
        for p in kids(si, "path"):
            ref = str(val(kid(p, "reference"), 1, "") or "")
            inst.append({"ref": ref, "value": str(val(kid(p, "value"), 1, "") or ""),
                         "footprint": str(val(kid(p, "footprint"), 1, "") or "").split(":", 1)[-1], "side": "",
                         "power": ref.startswith("#")})
        if len({p["ref"] for p in inst if not p["power"]}) > len({p["ref"] for p in parts if not p.get("power")}):
            parts, whole = inst, True
    sheets = []
    for sh in kids(root, "sheet"):
        pr = _sym_props(sh)
        f = pr.get("Sheetfile") or pr.get("Sheet file") or ""
        sheets.append({"name": (pr.get("Sheetname") or pr.get("Sheet name") or "")[:60], "file": f[:80]})
    labels = {str(val(lb, 1, "")) for k in ("label", "global_label", "hierarchical_label") for lb in kids(root, k)}
    labels |= {v for v in power_vals if v}
    title = str(val(kid(kid(root, "title_block") or ["title_block"], "title"), 1, "") or "")
    return board_summary("kicad_sch", "schematic", parts, tool="KiCad" + (f" {gver}" if gver else ""),
                         file_version=ver, title=title[:80], sheets=sheets[:TOP_N], whole_design=whole,
                         net_labels=len({x for x in labels if x}))


# ════════════════ 老版 .sch（EESchema·KiCad 5 及以前）════════════════
def analyze_legacy_sch(text: str) -> dict[str, Any]:
    parts: list[dict[str, Any]] = []
    sheets: list[dict[str, str]] = []
    labels: set[str] = set()
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        ln = lines[i].strip()
        if ln == "$Comp":
            comp: dict[str, Any] = {"side": ""}
            lib = ""
            refs_ar: list[str] = []
            i += 1
            while i < len(lines) and lines[i].strip() != "$EndComp":
                c = lines[i].strip()
                if c.startswith("L "):
                    bits = c.split()
                    lib = bits[1] if len(bits) > 1 else ""
                    comp["ref"] = bits[2] if len(bits) > 2 else ""
                elif c.startswith("F "):
                    m = re.match(r'F\s+(\d+)\s+"((?:[^"\\]|\\.)*)"', c)
                    if m:
                        if m.group(1) == "0":
                            comp["ref"] = m.group(2)
                        elif m.group(1) == "1":
                            comp["value"] = m.group(2)
                        elif m.group(1) == "2":
                            comp["footprint"] = m.group(2).split(":", 1)[-1]
                elif c.startswith("AR "):
                    m2 = re.search(r'Ref="([^"]+)"', c)
                    if m2:
                        refs_ar.append(m2.group(1))
                i += 1
            ref = str(comp.get("ref") or "")
            comp["power"] = ref.startswith("#") or lib.lower().startswith("power:")
            if comp["power"] and comp.get("value"):
                labels.add(str(comp["value"]))
            if len(refs_ar) > 1:                   # 层次设计里同一张子图用了好几次：每个实例一个位号
                for r in refs_ar:
                    parts.append({**comp, "ref": r})
            else:
                parts.append(comp)
        elif ln == "$Sheet":
            sh: dict[str, str] = {}
            i += 1
            while i < len(lines) and lines[i].strip() != "$EndSheet":
                c = lines[i].strip()
                m = re.match(r'F([01])\s+"((?:[^"\\]|\\.)*)"', c)
                if m:
                    sh["name" if m.group(1) == "0" else "file"] = m.group(2)[:80]
                i += 1
            sheets.append(sh)
        elif re.match(r"Text (?:Label|GLabel|HLabel)\b", ln) and i + 1 < len(lines):
            labels.add(lines[i + 1].strip())
            i += 1
        i += 1
    ver = ""
    m3 = re.match(r"EESchema Schematic File Version\s+(\d+)", text)
    if m3:
        ver = m3.group(1)
    return board_summary("kicad_sch_legacy", "schematic", parts, tool="KiCad（老版原理图格式）", file_version=ver,
                         sheets=sheets[:TOP_N], net_labels=len({x for x in labels if x}))


def process_file(path: str, name: str = "") -> dict[str, Any]:
    with open(path, "rb") as fh:
        raw = fh.read()
    kind = sn.sniff_kicad(raw)
    if not kind:
        if raw.lstrip()[:12] == b"PCBNEW-BOARD":
            return fail("kicad_legacy_pcb")
        return fail("not_recognized")
    text = raw.decode("utf-8", "replace")
    try:
        if kind == "kicad_sch_legacy":
            s = analyze_legacy_sch(text)
        else:
            root = parse_sexpr(text)
            s = analyze_pcb(root) if head(root) == "kicad_pcb" else analyze_sch(root)
    except MemoryError:
        return fail("too_complex")
    except (ValueError, IndexError, TypeError):
        return fail("parse_failed")
    warnings = []
    if s.get("sheets"):
        warnings.append("subsheets")
    if (s.get("board") or {}).get("approx"):
        warnings.append("approx_outline")
    counts = {"parts": s["parts"]["total"], "bom_kinds": s.get("bom_kinds", 0), "copper_layers": s.get("copper") or 0,
              "nets": s.get("nets") or 0}
    return {"ok": True, "version": VERSION, "summary": s, "counts": counts, "warnings": warnings, "truncated": False}


def available() -> bool:
    return True


if __name__ == "__main__":
    from poc_pharma.shared import eng_runner
    sys.exit(eng_runner.child_main(sys.argv[1:], process_file))
