"""电路板 Gerber（RS-274X）+ Excellon 钻孔解析器——工程文件读取框架·硬件类（只用标准库·自写轻量解析）。

**只在识别隔离容器 kbvision 里、由 eng_runner 起的一次性子进程里跑**（限时限内存·超时整组杀）。主服务从不 import 本模块。
单个 Gerber / 钻孔文件，或一整包（zip·常见的发板方式）一起读成「一块板」：
- 每个文件的用途（铜层 / 阻焊 / 丝印 / 钢网 / 板框 / 钻孔…）：优先用文件里自带的层用途标记（Gerber X2 的 FileFunction、
  KiCad 的 .gbrjob 作业文件），没有才按各家软件的文件名约定推断（摘要里分开标「文件自带」与「按文件名推断」）；
- 板子外形尺寸：板框层上所有线条（直线 + 圆弧的真实外扩）的范围，按线条中心线算；
- 钻孔：按孔径分组数孔数（金属化 / 非金属化分开·铣槽另计）；单位：毫米（英寸文件已换算）。
数字全是程序逐条数 / 算出来的；推断的部分在摘要里如实注明。
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
from collections import Counter
from typing import Any

from poc_pharma.shared import eng_files as ef
from poc_pharma.shared import eng_sniff as sn
from poc_pharma.shared.eng_files import fail
from poc_pharma.shared.pcb_common import Box, size_dict

VERSION = 1
MAX_OPS = int(os.getenv("PCB_GERBER_MAX_OPS", "6000000"))      # 整包累计处理的绘图命令上限（到了截断并注明）
MAX_MEMBERS = 300                                               # 一包里最多读这么多个文件
TOP_N = ef.TOP_N

# 注释（G04 … *）先认：Eagle 等把 X2 属性写成「G04 #@! %TF.FileFunction,…*」，注释里的 % 不能当成扩展命令的边界
_TOKEN = re.compile(r"\s*G0?4(?![0-9])[^*]*\*|%[^%]*%|[^%*]+\*")
_WORD = re.compile(r"([GDXYIJM])([+-]?\d*\.?\d+)")
_FS = re.compile(r"FS([LTD]?)([AI])N?\d*X(\d)(\d)Y(\d)(\d)")
_SR = re.compile(r"SRX(\d+)Y(\d+)I([+-]?[\d.]+)J([+-]?[\d.]+)")


class _Budget:
    def __init__(self, n: int) -> None:
        self.left = n
        self.hit = False

    def take(self, n: int = 1) -> bool:
        self.left -= n
        if self.left < 0:
            self.hit = True
            return False
        return True


# ════════════════ Gerber ════════════════
def _coord(s: str, intd: int, decd: int, zero: str) -> float:
    if "." in s:
        return float(s)
    neg = s.startswith("-")
    d = s.lstrip("+-")
    if zero == "T":                       # 省略尾零：右补齐
        d = d.ljust(intd + decd, "0")
    v = int(d or "0") / (10.0 ** decd)
    return -v if neg else v


def _arc_center_single(x0: float, y0: float, x1: float, y1: float, i: float, j: float,
                       cw: bool) -> tuple[float, float]:
    """单象限模式（G74）：I / J 不带符号——四个候选圆心里挑到两端距离一致、且扫角不超过 90° 的。"""
    best = (x0 + i, y0 + j)
    best_err = math.inf
    for sx in (1, -1):
        for sy in (1, -1):
            cx, cy = x0 + sx * abs(i), y0 + sy * abs(j)
            r0, r1 = math.hypot(x0 - cx, y0 - cy), math.hypot(x1 - cx, y1 - cy)
            a0, a1 = math.atan2(y0 - cy, x0 - cx), math.atan2(y1 - cy, x1 - cx)
            sweep = (a0 - a1) % (2 * math.pi) if cw else (a1 - a0) % (2 * math.pi)
            if sweep > math.pi / 2 + 1e-6:
                continue
            err = abs(r0 - r1)
            if err < best_err:
                best, best_err = (cx, cy), err
    return best


def parse_gerber(data: bytes, budget: _Budget) -> dict[str, Any]:
    """一个 Gerber 文件 → {units, function(X2), software, bbox_draw, bbox_all, counts…}（坐标已换成毫米）。"""
    text = data.decode("latin-1")
    fs: tuple[str, int, int, int, int] | None = None     # (零省略, X 整数位, X 小数位, Y 整数位, Y 小数位)
    unit = ""
    absolute = True
    interp = 1                     # 1 直线 / 2 顺时针 / 3 逆时针
    multi = True                   # G75 多象限（默认按多象限：现行规范要求显式给 G75，老文件给 G74）
    saw_quadrant = False
    x = y = 0.0
    dcode = 2
    draws = flashes = regions = apertures = arcs = 0
    bd, ba = Box(), Box()          # 只算线条（D01）/ 线条 + 闪烁点
    attrs: dict[str, str] = {}
    comments: list[str] = []
    notes: set[str] = set()
    scale = 1.0
    swap = False
    sr = (1, 1, 0.0, 0.0)
    max_sr = (1, 1, 0.0, 0.0)
    ap_dia: dict[int, float] = {}            # 圆形光圈直径（原单位）——「用 Gerber 画的钻孔图」按它数孔
    flash_by_ap: Counter[int] = Counter()
    cur_ap = 0

    def apply_ext(stmt: str) -> None:
        nonlocal fs, unit, scale, swap, sr, max_sr, apertures
        s = stmt.strip()
        if s.startswith("FS"):
            m = _FS.match(s.replace(" ", ""))
            if m:
                fs = (m.group(1) or "L", int(m.group(3)), int(m.group(4)), int(m.group(5)), int(m.group(6)))
                if m.group(2) == "I":
                    notes.add("incremental")
        elif s.startswith("MO"):
            unit = "in" if s.startswith("MOIN") else ("mm" if s.startswith("MOMM") else unit)
        elif s.startswith("AD"):
            apertures += 1
            am = re.match(r"ADD(\d+)C,([\d.]+)", s.replace(" ", ""))
            if am:
                ap_dia[int(am.group(1))] = float(am.group(2))
        elif s.startswith("TF."):
            k, _sep, v = s[3:].partition(",")
            attrs[k] = v
        elif s.startswith("SF"):
            m = re.match(r"SFA([\d.]+)B([\d.]+)", s)
            if m and abs(float(m.group(1)) - 1) > 1e-9:
                scale = float(m.group(1))
                notes.add("scaled")
        elif s.startswith("IR"):
            if s[2:].strip() in ("90", "270"):
                swap = True
        elif s.startswith("SR"):
            m = _SR.match(s.replace(" ", ""))
            if m:
                sr = (int(m.group(1)), int(m.group(2)), float(m.group(3)), float(m.group(4)))
                if sr[0] * sr[1] > max_sr[0] * max_sr[1]:
                    max_sr = sr
            else:
                sr = (1, 1, 0.0, 0.0)
        elif s.startswith(("MI", "OF")) and re.search(r"[AB]1|[AB][+-]?0*[1-9]", s):
            notes.add("mirrored_or_offset")

    for m in _TOKEN.finditer(text):
        tok = m.group(0)
        if tok.startswith("%"):
            for stmt in tok[1:-1].replace("\r", "").replace("\n", "").split("*"):
                if stmt:
                    apply_ext(stmt)
            continue
        w = tok[:-1].replace("\r", "").replace("\n", "").strip()
        if not w:
            continue
        if w.startswith("G04") or w.startswith("G4 ") or w == "G4":
            c = w[3:].strip()
            if c.startswith("#@!"):
                c2 = c[3:].strip().lstrip("%")
                if c2.startswith("TF."):
                    ak, _sep, av = c2[3:].partition(",")
                    attrs.setdefault(ak, av)
            elif len(comments) < 30:
                comments.append(c[:120])
            continue
        if not budget.take():
            break
        words = _WORD.findall(w)
        if not words:
            continue
        nx, ny = x, y
        i = j = 0.0
        has_xy = has_ij = False
        d_here = None
        for code, val in words:
            if code == "G":
                g = int(float(val))
                if g in (1, 2, 3):
                    interp = g
                elif g == 36:
                    regions += 1
                elif g == 74:
                    multi, saw_quadrant = False, True
                elif g == 75:
                    multi, saw_quadrant = True, True
                elif g == 70:
                    unit = unit or "in"
                elif g == 71:
                    unit = unit or "mm"
                elif g == 91:
                    absolute = False
                    notes.add("incremental")
                elif g == 90:
                    absolute = True
            elif code == "D":
                d = int(float(val))
                if d in (1, 2, 3):
                    d_here = d
                elif d >= 10:
                    cur_ap = d
            elif code in "XY" and fs is not None:
                zero, xi, xd, yi, yd = fs
                v = _coord(val, xi if code == "X" else yi, xd if code == "X" else yd, zero)
                if code == "X":
                    nx = v if absolute else x + v
                else:
                    ny = v if absolute else y + v
                has_xy = True
            elif code in "IJ" and fs is not None:
                zero, xi, xd, yi, yd = fs
                v = _coord(val, xi if code == "I" else yi, xd if code == "I" else yd, zero)
                if code == "I":
                    i = v
                else:
                    j = v
                has_ij = True
        if d_here is not None:
            dcode = d_here
        elif not has_xy:
            continue
        if dcode == 1 and (has_xy or has_ij):
            draws += 1
            if interp in (2, 3) and has_ij:
                arcs += 1
                if multi:
                    cx, cy = x + i, y + j
                else:
                    cx, cy = _arc_center_single(x, y, nx, ny, i, j, interp == 2)
                bd.add_arc_center(cx, cy, x, y, nx, ny, ccw=interp == 3)
            else:
                bd.add(x, y)
                bd.add(nx, ny)
        elif dcode == 3:
            flashes += 1
            flash_by_ap[cur_ap] += 1
            ba.add(nx, ny)
        x, y = nx, ny
    ba.add_box(bd)
    if fs is None and apertures == 0:
        return {"ok": False, "why": "gerber_274d"}
    f = (25.4 if unit == "in" else 1.0) * scale

    def box_mm(b: Box) -> list[float] | None:
        if not b.ok():
            return None
        nx_, ny_, ix, jy = max_sr
        x1 = b.x1 + (nx_ - 1) * ix
        y1 = b.y1 + (ny_ - 1) * jy
        v = [b.x0 * f, b.y0 * f, x1 * f, y1 * f]
        if swap:
            v = [v[1], v[0], v[3], v[2]]
        return v
    if not saw_quadrant and arcs:
        notes.add("quadrant_assumed")
    if max_sr != (1, 1, 0.0, 0.0):
        notes.add("step_repeat")
    return {"ok": True, "units": unit, "function": attrs.get("FileFunction", ""),
            "polarity": attrs.get("FilePolarity", ""), "software": attrs.get("GenerationSoftware", ""),
            "draw_box": box_mm(bd), "all_box": box_mm(ba), "draws": draws, "flashes": flashes, "regions": regions,
            "apertures": apertures, "arcs": arcs, "comments": comments, "notes": sorted(notes),
            "unit_missing": not unit,
            "flash_holes": [[round(ap_dia[a] * f, 3), n] for a, n in flash_by_ap.items() if a in ap_dia],
            "flash_other": sum(n for a, n in flash_by_ap.items() if a not in ap_dia)}


# ════════════════ Excellon 钻孔 ════════════════
_TOOLDEF = re.compile(r"^T(\d{1,4})((?:[A-Z][+-]?[\d.]*)*?)C([+-]?\d*\.?\d+)")
_TOOLSEL = re.compile(r"^T(\d{1,4})(?![\dC]*C)")


def _plating_of(text: str) -> str:
    t = text.lower()
    if re.search(r"non[-_ ]?plated|nonplated|unplated|npth|nplt|non_plated", t):
        return "npth"
    if re.search(r"(?<![a-z])plated|(?<![a-z])pth(?![a-z])|(?<![a-z])plt(?![a-z])", t):
        return "pth"
    return ""


def parse_excellon(data: bytes, name: str = "") -> dict[str, Any]:
    """一个钻孔文件 → {units, tools{号: 直径(原单位)}, hits{号: 孔数}, slots{号: 槽数}, plating, roles…}。"""
    text = data.decode("latin-1")
    unit = ""
    tools: dict[int, float] = {}
    tools_mm: dict[int, float] = {}          # 注释里直接带单位的刀具（Allegro）
    roles: dict[int, str] = {}
    tool_plating: dict[int, str] = {}
    hits: Counter[int] = Counter()
    slots: Counter[int] = Counter()
    cur = 0
    header = False
    route = False
    plunged = False
    file_plating = _plating_of(name)
    pending_role = ""
    pending_plating = ""
    section_plating = ""          # Altium 合并钻孔文件：头里「;TYPE=PLATED」「;TYPE=NON_PLATED」分段定义刀具
    for raw_line in text.splitlines():
        ln = raw_line.strip()
        if not ln:
            continue
        if ln.startswith(";"):
            c = ln[1:].strip()
            if c.startswith("#@!"):
                c2 = c[3:].strip()
                if c2.startswith("TF.FileFunction"):
                    file_plating = _plating_of(c2) or file_plating
                elif c2.startswith("TA.AperFunction"):
                    parts = [p.strip() for p in c2.split(",")]
                    pending_plating = _plating_of(",".join(parts[1:3]))
                    pending_role = parts[3] if len(parts) > 3 else ""
            elif re.match(r"(?i)type\s*=", c):
                section_plating = _plating_of(c)
            else:
                # Allegro：刀具只写在注释里「;T01 Holesize 1. = 12.000000 Tolerance = … PLATED MILS Quantity = 241」
                am = re.match(r"(?i)T(\d+)\s+Holesize\s+[\d.]+\s*=\s*([\d.]+).*?\b(NON_PLATED|PLATED|OPTIONAL)?\s*"
                              r"\b(MILS|MM|INCH|INCHES)\b", c)
                if am:
                    t = int(am.group(1))
                    f_ = {"MILS": 0.0254, "MM": 1.0, "INCH": 25.4, "INCHES": 25.4}[am.group(4).upper()]
                    tools_mm[t] = float(am.group(2)) * f_
                    if am.group(3):
                        tool_plating[t] = "npth" if am.group(3).upper() == "NON_PLATED" else (
                            "pth" if am.group(3).upper() == "PLATED" else "")
            continue
        u = ln.upper()
        if u.startswith("M48"):
            header = True
            continue
        if header and (u == "%" or u.startswith("M95")):
            header = False
            continue
        if u.startswith(("METRIC", "M71")):
            unit = "mm"
        elif u.startswith(("INCH", "M72")):
            unit = "in"
        m = _TOOLDEF.match(u)
        if m:
            t = int(m.group(1))
            tools[t] = float(m.group(3))
            if pending_role:
                roles[t] = pending_role
            if pending_plating or section_plating:
                tool_plating[t] = pending_plating or section_plating
            pending_role = pending_plating = ""
            if not header:
                cur = t
            continue
        if header:
            continue
        m2 = _TOOLSEL.match(u)
        if m2 and not re.search(r"[XY]", u):
            cur = int(m2.group(1))
            continue
        if u.startswith("G00"):
            route, plunged = True, False
            continue
        if u.startswith("G05"):
            route = False
            continue
        if u.startswith("M15"):
            if route:
                slots[cur] += 1
                plunged = True
            continue
        if u.startswith(("M16", "M17")):
            if route and not plunged:
                slots[cur] += 1
            plunged = False
            continue
        if route:
            continue
        if "X" in u or "Y" in u:
            if "G85" in u:
                slots[cur] += 1
                continue
            rm = re.match(r"^R(\d+)", u)
            hits[cur] += int(rm.group(1)) if rm else 1
    guessed = False
    if not unit and tools:
        # 文件没写单位：看刀具直径的量级猜（英寸文件里的孔径一般 < 0.3）——摘要里注明「单位是推断的」
        big = max(tools.values() or [0.0])
        unit = "in" if 0 < big < 0.3 else "mm"
        guessed = True
    f = 25.4 if unit == "in" else 1.0
    mm = {t: d * f for t, d in tools.items()}
    for t, d in tools_mm.items():
        mm.setdefault(t, d)
    return {"ok": True, "units": unit or "mm", "units_guessed": guessed, "tools_mm": mm, "hits": dict(hits),
            "slots": dict(slots), "plating": file_plating, "tool_plating": tool_plating, "roles": roles,
            "unknown_tools": sorted(t for t in set(hits) | set(slots) if t not in mm)}


# ════════════════ 层用途 ════════════════
_FF_ROLE = {"copper": "copper", "soldermask": "mask", "legend": "silk", "paste": "paste", "profile": "outline",
            "drillmap": "drill_map", "fabricationdrawing": "fab", "assemblydrawing": "assembly", "component": "component",
            "plated": "drill", "nonplated": "drill", "keep-out": "keepout", "glue": "glue", "pads": "pads",
            "otherdrawing": "other", "arraydrawing": "other", "other": "other", "carbonmask": "other",
            "goldmask": "other", "heatsinkmask": "other", "peelablemask": "other", "silvermask": "other",
            "tinmask": "other", "depthrout": "other", "vcut": "outline", "viafill": "other"}


def role_from_x2(ff: str) -> tuple[str, str, int | None]:
    """X2 FileFunction → (用途, 面 top/bottom/inner, 铜层序号)。"""
    parts = [p.strip() for p in (ff or "").split(",")]
    if not parts or not parts[0]:
        return "", "", None
    role = _FF_ROLE.get(parts[0].lower(), "other")
    side, layer = "", None
    for p in parts[1:]:
        pl = p.lower()
        if pl == "top":
            side = "top"
        elif pl in ("bot", "bottom"):
            side = "bottom"
        elif pl in ("inr", "inner"):
            side = "inner"
        m = re.fullmatch(r"l(\d+)", pl)
        if m:
            layer = int(m.group(1))
    return role, side, layer


_TOKS_BOTTOM = {"bot", "bottom", "back", "sec", "secondary", "sms", "sps", "bslk", "ssb", "smb", "bl", "bo", "bs", "bp", "b"}
_TOKS_TOP = {"top", "front", "prm", "primary", "comp", "component", "smc", "spc", "tslk", "sst", "smt", "tl", "to", "ts",
             "tp", "a"}


def _side_of(n: str) -> str:
    """文件名 → 面（top / bottom / ''）。先看底面词（「stopbot」「pastebot」这类粘在一起的也认），再看顶面词；
    「stop」（阻焊的德语叫法）里的 top 不算。单字母 a / b 只认「-A.」「-B.」这种（Zuken 的面 A / 面 B）。"""
    s = n.replace("stop", "_")
    toks = [t for t in re.split(r"[^a-z0-9]+", s) if t]
    if "bottom" in s or re.search(r"bot(?![a-z])", s) or any(t in _TOKS_BOTTOM - {"b"} for t in toks) \
            or re.search(r"[-_]b\.[a-z0-9]+$", n):
        return "bottom"
    if re.search(r"top(?![a-z])|toplayer|top(?:silk|mask|paste|solder|overlay|layer)", s) \
            or any(t in _TOKS_TOP - {"a"} for t in toks) or re.search(r"[-_]a\.[a-z0-9]+$", n):
        return "top"
    return ""


def role_from_name(name: str) -> tuple[str, str, int | None]:
    """按各家软件的文件名约定推断 (用途, 面, 铜层序号)。认不出 → ('', '', None)。"""
    full = (name or "").lower().replace("\\", "/")
    n = full.rsplit("/", 1)[-1]
    stem, _dot, ext = n.rpartition(".")
    if not _dot:
        stem, ext = n, ""
    ext = "." + ext if ext else ""
    # Protel / Altium 扩展名约定（最可靠的一类）
    prot = {".gtl": ("copper", "top"), ".gbl": ("copper", "bottom"), ".gto": ("silk", "top"),
            ".gbo": ("silk", "bottom"), ".gts": ("mask", "top"), ".gbs": ("mask", "bottom"),
            ".gtp": ("paste", "top"), ".gbp": ("paste", "bottom"), ".gko": ("outline", ""), ".gml": ("outline", ""),
            ".gd1": ("drill_map", ""), ".gg1": ("drill_map", ""), ".gpt": ("other", "top"), ".gpb": ("other", "bottom"),
            ".cmp": ("copper", "top"), ".sol": ("copper", "bottom"), ".stc": ("mask", "top"), ".sts": ("mask", "bottom"),
            ".plc": ("silk", "top"), ".pls": ("silk", "bottom"), ".crc": ("paste", "top"), ".crs": ("paste", "bottom"),
            ".dim": ("outline", "")}
    if ext in prot:
        r, s = prot[ext]
        return r, s, None
    m = re.fullmatch(r"\.g(\d{1,2})", ext) or re.fullmatch(r"\.gp(\d{1,2})", ext) or re.fullmatch(r"\.ly(\d{1,2})", ext)
    if m:
        return "copper", "inner", int(m.group(1)) + (1 if ext.startswith(".g") and not ext.startswith(".gp") else 0)
    if re.fullmatch(r"\.gm(\d{1,2})", ext):
        return "mechanical", "", None
    s = stem + ext
    side = _side_of(s)
    # KiCad 层名（F_Cu / B.Cu / In1_Cu / Edge_Cuts …）
    km = re.search(r"(?:^|[-_.])(f|b)[._](cu|mask|silks|silkscreen|paste|fab|courtyard|crtyd|adhes|adhesive)(?:[-_.]|$)", s)
    if km:
        r = {"cu": "copper", "mask": "mask", "silks": "silk", "silkscreen": "silk", "paste": "paste", "fab": "fab",
             "courtyard": "other", "crtyd": "other", "adhes": "glue", "adhesive": "glue"}[km.group(2)]
        return r, "top" if km.group(1) == "f" else "bottom", None
    im = re.search(r"(?:^|[-_.])in(\d{1,2})[._]cu(?:[-_.]|$)", s)
    if im:
        return "copper", "inner", int(im.group(1)) + 1
    if re.search(r"edge[._]?cuts|outl+ine|profile|boardoutline|board[_ ]outline|contour|(?:^|[^a-z])border(?:[^a-z]|$)|"
                 r"(?:^|[^a-z])(?:ko|dim|mill)(?:[^a-z]|$)|keepout|keep-out|dimension", s):
        return "outline", "", None
    if re.search(r"drill[_ ]?(?:drawing|map|guide)|drl[_]?map|drillmap|-drl_map", s):
        return "drill_map", side, None
    if re.search(r"silk|legend|overlay|symbol|(?:^|[^a-z])(?:ss[tb]|sst|ssb|to|bo|tslk|bslk)(?:[^a-z]|$)|posi", s):
        return "silk", side, None
    if re.search(r"paste|cream|metalmask|stencil|(?:^|[^a-z])(?:sp[cs]|tp|bp)(?:[^a-z]|$)", s):
        return "paste", side, None
    if re.search(r"mask|stop|resist|(?:^|[^a-z])(?:sm[tbcs]|ts|bs)(?:[^a-z]|$)", s):
        return "mask", side, None
    if re.search(r"assy|assembly|(?:^|[^a-z])as[tb](?:[^a-z]|$)", s):
        return "assembly", side, None
    if re.search(r"(?:^|[^a-z])fab(?:[^a-z]|$)|fabrication", s):
        return "fab", side, None
    inner = bool(re.search(r"inner|(?:^|[^a-z])(?:int|in|mid)\d|gnd|pwr|vcc|power|plane", s))
    lm = re.search(r"(?:^|[^a-z])(?:l|lyr|layer|layer_|conductive-?)(\d{1,2})(?:[^0-9]|$)", s)
    if lm:
        no = int(lm.group(1))
        return "copper", side or ("inner" if inner else ""), no
    if re.search(r"copper|(?:^|[^a-z])cu(?:[^a-z]|$)|etch|signal|conductive|toplayer|bottomlayer|"
                 r"(?:^|[^a-z])(?:top|bottom|bot|tl|bl|gnd\d*|pwr\d*|vcc\d*|power|plane\d*|inner\d*|int\d+)(?:[^a-z]|$)", s):
        return "copper", side or ("inner" if inner else ""), None
    return "", side, None


_DRILLISH = re.compile(r"\.(?:xln|drl|drd|exc)$|(?:^|[^a-z])(?:drill|drl|pth|npth)(?:[^a-z]|$)(?!.*(?:map|draw|guide))")

_ROLE_ORDER = {"copper": 0, "mask": 1, "silk": 2, "paste": 3, "outline": 4, "drill": 5, "drill_map": 6, "mechanical": 7,
               "assembly": 8, "fab": 9, "keepout": 10, "glue": 11, "component": 12, "pads": 13, "other": 14, "": 15}


# ════════════════ 整包 / 单文件 ════════════════
def _members(path: str, name: str) -> tuple[list[tuple[str, bytes]], list[str]]:
    from poc_pharma.shared import eng_archive as ea
    with open(path, "rb") as fh:
        raw = fh.read()
    if not raw.startswith(b"PK"):
        return [(name or "file", raw)], []
    warns: list[str] = []
    zf, infos = ea.open_zip(path)
    out: list[tuple[str, bytes]] = []
    try:
        for nm, info in infos:
            base = nm.rsplit("/", 1)[-1]
            if "__MACOSX" in nm or base.startswith(".") or not base:
                continue
            low = base.lower()
            if low.endswith((".zip", ".tgz", ".gz", ".rar", ".7z", ".tar")):
                warns.append("nested_archive")
                continue
            if low.endswith((".pdf", ".svg", ".png", ".jpg", ".jpeg", ".log", ".html", ".htm", ".kicad_pcb", ".kicad_sch",
                             ".brd", ".sch", ".step", ".stp", ".dxf", ".dwg", ".xlsx", ".xls", ".csv", ".doc", ".docx")):
                continue
            if len(out) >= MAX_MEMBERS:
                warns.append("too_many_files")
                break
            try:
                out.append((nm, ea.read_member(zf, info)))
            except ea.ArchiveError as exc:
                if exc.reason == "archive_encrypted":
                    raise
                warns.append("member_unreadable")
    finally:
        zf.close()
    return out, warns


def _classify(nm: str, data: bytes) -> str:
    k = sn.gerber_kind_by_name(nm)
    if k == "job":
        return "job"
    if sn.is_gerber(data):
        return "gerber"
    if sn.is_excellon(data):
        return "drill"
    return ""


def process_file(path: str, name: str = "") -> dict[str, Any]:
    from poc_pharma.shared import eng_archive as ea
    try:
        members, warns = _members(path, name)
    except ea.ArchiveError as exc:
        return fail(exc.reason)
    budget = _Budget(MAX_OPS)
    is_bundle = len(members) != 1 or members[0][0] != (name or "file")
    files: list[dict[str, Any]] = []
    gerbers: list[tuple[dict[str, Any], dict[str, Any]]] = []
    drills: list[tuple[dict[str, Any], dict[str, Any]]] = []
    job: dict[str, Any] = {}
    skipped = unreadable = 0
    for nm, data in members:
        kind = _classify(nm, data)
        if kind == "job":
            try:
                job = json.loads(data.decode("utf-8", "replace"))
            except ValueError:
                job = {}
            continue
        if not kind:
            skipped += 1
            continue
        base = nm.rsplit("/", 1)[-1]
        rec: dict[str, Any] = {"name": base[:80], "kind": kind}
        if kind == "gerber":
            g = parse_gerber(data, budget)
            if not g.get("ok"):
                if not is_bundle:
                    return fail(str(g.get("why") or "parse_failed"))
                unreadable += 1                  # 包里像 Gerber 却量不了的（光圈库 / 老式 274D）：只计数
                continue
            r, s, ly = role_from_x2(g["function"])
            src = "x2" if r else ""
            if not r:
                r, s, ly = role_from_name(nm)
                src = "name" if r else ""
            low = base.lower()
            if r == "drill" or (r in ("", "other") and _DRILLISH.search(low)):
                # 用 Gerber 格式画的钻孔层（Upverter 的 .xln、X2 标成 Plated / NonPlated 的）：每个闪烁点 = 一个孔
                d: dict[str, Any] = {"units": g["units"] or "mm", "units_guessed": False, "hits": {}, "slots": {}, "roles": {},
                     "tool_plating": {}, "unknown_tools": [], "tools_mm": {},
                     "plating": "npth" if "nonplated" in g["function"].lower().replace(" ", "")
                     else ("pth" if g["function"].lower().startswith("plated") else _plating_of(low))}
                for k, (dia, n) in enumerate(g.get("flash_holes") or []):
                    d["tools_mm"][k] = dia
                    d["hits"][k] = n
                rec.update({"kind": "drill", "role": "drill", "side": "", "layer": None, "source": src or "name",
                            "units": g["units"]})
                drills.append((rec, d))
                files.append(rec)
                continue
            rec.update({"role": r, "side": s, "layer": ly, "source": src, "units": g["units"],
                        "software": g["software"][:60]})
            gerbers.append((rec, g))
        else:
            d = parse_excellon(data, nm)
            role = "rout" if re.search(r"contour|outline|\.rou$|(?:^|[^a-z])rout(?:e|ing)?(?:[^a-z]|$)", base.lower()) \
                and not d["hits"] else "drill"
            rec.update({"role": role, "side": "", "layer": None, "source": "content", "units": d["units"]})
            drills.append((rec, d))
        files.append(rec)
        if budget.hit:
            break
    if not files:
        return fail("no_board_files" if is_bundle else "not_recognized")
    summary = _summarize(files, gerbers, drills, job, is_bundle=is_bundle)
    summary["skipped_files"] = skipped
    summary["unreadable_gerbers"] = unreadable
    summary["truncated"] = budget.hit
    warnings = sorted(set(warns) | ({"truncated"} if budget.hit else set()))
    summary["archive_notes"] = sorted(set(warns))
    counts = {"files": len(files), "copper_layers": summary.get("copper") or 0,
              "holes": (summary.get("drill") or {}).get("holes", 0)}
    return {"ok": True, "version": VERSION, "summary": summary, "counts": counts, "warnings": warnings,
            "truncated": budget.hit}


def _summarize(files: list[dict[str, Any]], gerbers: list[tuple[dict[str, Any], dict[str, Any]]],
               drills: list[tuple[dict[str, Any], dict[str, Any]]], job: dict[str, Any], *,
               is_bundle: bool) -> dict[str, Any]:
    s: dict[str, Any] = {"format": "gerber_bundle" if is_bundle else ("excellon" if drills and not gerbers else "gerber"),
                         "units": "mm"}
    # ── 铜层数 ──
    cu = [(r, g) for r, g in gerbers if r["role"] == "copper"]
    unknown_side = [r for r, _g in cu if not r["side"]]
    if unknown_side:
        # 文件名没写面的铜层：已有明确的顶层 / 底层 → 其余是内层；全是编号（l1 … l10）→ 最小号顶层、最大号底层
        if any(r["side"] in ("top", "bottom") for r, _g in cu):
            for r in unknown_side:
                r["side"] = "inner"
        else:
            nums = [r["layer"] for r in unknown_side if r["layer"]]
            if len(nums) >= 2 and len(nums) == len(unknown_side):
                lo, hi = min(nums), max(nums)
                for r in unknown_side:
                    r["side"] = "top" if r["layer"] == lo else ("bottom" if r["layer"] == hi else "inner")
    x2_layers = {r["layer"] for r, _g in cu if r["source"] == "x2" and r["layer"]}
    job_layers = 0
    gs = (job.get("GeneralSpecs") or {}) if isinstance(job, dict) else {}
    if isinstance(gs, dict):
        try:
            job_layers = int(gs.get("LayerNumber") or 0)
        except (TypeError, ValueError):
            job_layers = 0
    if cu and all(r["source"] == "x2" for r, _g in cu) and x2_layers:
        s["copper"], s["copper_source"] = max(len(cu), max(x2_layers)), "x2"
    elif job_layers:
        s["copper"], s["copper_source"] = job_layers, "job"
    elif cu:
        s["copper"], s["copper_source"] = len(cu), "name"
    # ── 板框 ──
    ext = Box()                    # 铜层图形范围：核对板框是否靠谱 + 没有板框时作参考（约）
    for r, g in gerbers:
        if r["role"] == "copper" and g.get("all_box"):
            x0, y0, x1, y1 = g["all_box"]
            ext.add(x0, y0)
            ext.add(x1, y1)
    outl = [(r, g) for r, g in gerbers if r["role"] == "outline" and g.get("draw_box")]
    if not outl:
        outl = [(r, g) for r, g in gerbers if r["role"] == "mechanical" and g.get("draw_box")
                and r["name"].lower().endswith((".gm1", ".gm"))]
        for r, _g in outl:
            r["role"], r["source"] = "outline", "name_mech1"
    boards = []
    for r, g in outl[:6]:
        if g.get("unit_missing"):
            s["board_unit_missing"] = True
            continue
        x0, y0, x1, y1 = g["draw_box"]
        b = Box()
        b.add(x0, y0)
        b.add(x1, y1)
        sz = size_dict(b, source=r["source"], approx=False, note=r["name"])
        if not sz:
            continue
        if r["source"] != "x2" and ext.ok():
            # 不是文件自带「板框」标记的（按文件名认的）：板框范围比铜层图形大出好几倍 = 这一层上还画了图框 / 标注 / 尺寸线
            ew, eh = ext.wh()
            if sz["w"] * sz["h"] > 2.5 * max(ew * eh, 1e-9) or sz["w"] < 0.8 * ew or sz["h"] < 0.8 * eh:
                sz["suspect"] = True
        boards.append(sz)
    good = [b for b in boards if not b.get("suspect")]
    if good:
        s["board"] = max(good, key=lambda d: d["w"] * d["h"])
        if len({(round(b["w"], 1), round(b["h"], 1)) for b in good}) > 1:
            s["boards"] = good
    elif boards:
        s["board_suspect"] = boards[0]          # 只给参考、不当板子尺寸（渲染时如实说）
    if "board" not in s:
        cd = size_dict(ext, source="copper_extent", approx=True)
        if cd:
            s["copper_extent"] = cd
    if isinstance(gs, dict) and isinstance(gs.get("Size"), dict):
        try:
            s["job_size"] = [round(float(gs["Size"]["X"]), 3), round(float(gs["Size"]["Y"]), 3)]
        except (KeyError, TypeError, ValueError):
            pass
        try:
            s["thickness"] = round(float(str(gs.get("BoardThickness"))), 3)
        except (TypeError, ValueError):
            pass
    # ── 钻孔 ──
    drill_files = []
    seen_sig: set[tuple[tuple[float, int], ...]] = set()
    dup = 0
    for r, d in drills:
        if r["role"] != "drill":
            continue
        # 同一份钻孔数据导出了两种格式（Upverter 同时给 .drl 和 Gerber 格式的 .xln）：孔径 × 孔数完全一样的只算一次
        c: Counter[float] = Counter()
        for t, n in d["hits"].items():
            c[round(d["tools_mm"].get(t, 0.0), 3)] += n
        sig = tuple(sorted(c.items()))
        if sig and sig in seen_sig:
            r["duplicate"] = True
            dup += 1
            continue
        seen_sig.add(sig)
        drill_files.append((r, d))
    if dup:
        s["drill_duplicates"] = dup
    if drill_files:
        groups: Counter[tuple[float, str]] = Counter()
        slot_groups: Counter[tuple[float, str]] = Counter()
        guessed = False
        unknown_tools = 0
        for r, d in drill_files:
            guessed = guessed or d["units_guessed"]
            unknown_tools += len(d.get("unknown_tools") or [])
            for t, n in d["hits"].items():
                dia = round(d["tools_mm"].get(t, 0.0), 3)
                kind = d["tool_plating"].get(t) or d["plating"] or ""
                if (d["roles"].get(t) or "").lower() == "viadrill":
                    kind = "via"
                groups[(dia, kind)] += n
            for t, n in d["slots"].items():
                slot_groups[(round(d["tools_mm"].get(t, 0.0), 3), d["tool_plating"].get(t) or d["plating"] or "")] += n
            r["holes"] = sum(d["hits"].values())
        s["drill"] = {"holes": sum(groups.values()), "slots": sum(slot_groups.values()), "files": len(drill_files),
                      "unknown_size_tools": unknown_tools,
                      "groups": [[d, n, k] for (d, k), n in sorted(groups.items(), key=lambda kv: (-kv[1], kv[0][0]))[:TOP_N]],
                      "groups_more": max(0, len(groups) - TOP_N),
                      "slot_groups": [[d, n, k] for (d, k), n in sorted(slot_groups.items(),
                                                                         key=lambda kv: (-kv[1], kv[0][0]))[:TOP_N]],
                      "units_guessed": guessed}
    # ── 文件清单 ──
    files_sorted = sorted(files, key=lambda r: (_ROLE_ORDER.get(r.get("role") or "", 15),
                                                {"top": 0, "inner": 1, "bottom": 2}.get(r.get("side") or "", 3),
                                                r.get("layer") or 0, r["name"]))
    s["files"] = [{k: r.get(k) for k in ("name", "kind", "role", "side", "layer", "source", "holes", "duplicate")}
                  for r in files_sorted[:TOP_N]]
    s["files_more"] = max(0, len(files_sorted) - TOP_N)
    s["unknown_gerbers"] = sum(1 for r, _g in gerbers if not r["role"])
    sw = Counter(r.get("software") for r, _g in gerbers if r.get("software"))
    if sw:
        s["software"] = sw.most_common(1)[0][0]
    notes: set[str] = set()
    for _r, g in gerbers:
        notes |= set(g.get("notes") or [])
        if g.get("unit_missing"):
            notes.add("unit_missing")
    s["notes"] = sorted(notes)
    return s


def available() -> bool:
    return True


if __name__ == "__main__":
    from poc_pharma.shared import eng_runner
    sys.exit(eng_runner.child_main(sys.argv[1:], process_file))
