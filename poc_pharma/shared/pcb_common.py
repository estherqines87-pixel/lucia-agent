"""工程文件读取框架·电路板解析器共用小工具（只在识别隔离容器 kbvision 的一次性子进程里用·只用标准库）。

KiCad / Eagle / IPC-2581 / ODB++ / Altium 五个解析器都把结果整理成同一种「电路板摘要」形状（见 board_summary），
主服务 pcb_text.render_board 一个函数渲染：元件按位号前缀统计、按「值 + 封装」汇总成 BOM、层数、板子外形尺寸、网络数、
过孔 / 钻孔按孔径分组。外形尺寸一律从外形线（含圆弧的真实外扩）程序算出；拿不准的标 approx 并写明口径。
XML 一律经 parse_xml：拒绝任何实体声明（<!ENTITY），不取外部 DTD。
"""
from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from collections.abc import Iterable
from typing import Any

from poc_pharma.shared import eng_files as ef

TOP_N = ef.TOP_N


# ════════════════ 外形范围（含圆弧外扩）════════════════
class Box:
    def __init__(self) -> None:
        self.x0 = self.y0 = math.inf
        self.x1 = self.y1 = -math.inf

    def add(self, x: float, y: float) -> None:
        if not (math.isfinite(x) and math.isfinite(y)):
            return
        self.x0, self.x1 = min(self.x0, x), max(self.x1, x)
        self.y0, self.y1 = min(self.y0, y), max(self.y1, y)

    def add_box(self, b: Box) -> None:
        if b.ok():
            self.add(b.x0, b.y0)
            self.add(b.x1, b.y1)

    def ok(self) -> bool:
        return self.x0 <= self.x1 and self.y0 <= self.y1

    def wh(self) -> tuple[float, float]:
        return (self.x1 - self.x0, self.y1 - self.y0) if self.ok() else (0.0, 0.0)

    def add_circle(self, cx: float, cy: float, r: float) -> None:
        self.add(cx - r, cy - r)
        self.add(cx + r, cy + r)

    def add_arc(self, cx: float, cy: float, r: float, a0: float, sweep: float) -> None:
        """圆心 (cx, cy)、半径 r、起始角 a0（弧度）、逆时针扫过 sweep（弧度·负 = 顺时针）——端点 + 扫过的四个象限点。"""
        if r <= 0 or not math.isfinite(r):
            return
        if abs(sweep) >= 2 * math.pi - 1e-9:
            self.add_circle(cx, cy, r)
            return
        a_start, a_end = (a0, a0 + sweep) if sweep >= 0 else (a0 + sweep, a0)
        self.add(cx + r * math.cos(a_start), cy + r * math.sin(a_start))
        self.add(cx + r * math.cos(a_end), cy + r * math.sin(a_end))
        k = math.ceil(a_start / (math.pi / 2) - 1e-12)
        while k * (math.pi / 2) <= a_end + 1e-12:
            a = k * (math.pi / 2)
            self.add(cx + r * math.cos(a), cy + r * math.sin(a))
            k += 1

    def add_arc_3pt(self, sx: float, sy: float, mx: float, my: float, ex: float, ey: float) -> None:
        """起点 / 中间点 / 终点定一段圆弧（KiCad 6+ 的写法）。三点共线 → 当直线。"""
        d = 2 * (sx * (my - ey) + mx * (ey - sy) + ex * (sy - my))
        if abs(d) < 1e-12:
            self.add(sx, sy)
            self.add(ex, ey)
            return
        ux = ((sx * sx + sy * sy) * (my - ey) + (mx * mx + my * my) * (ey - sy) + (ex * ex + ey * ey) * (sy - my)) / d
        uy = ((sx * sx + sy * sy) * (ex - mx) + (mx * mx + my * my) * (sx - ex) + (ex * ex + ey * ey) * (mx - sx)) / d
        r = math.hypot(sx - ux, sy - uy)
        a0 = math.atan2(sy - uy, sx - ux)
        am = math.atan2(my - uy, mx - ux)
        a1 = math.atan2(ey - uy, ex - ux)
        ccw = (am - a0) % (2 * math.pi)
        tot = (a1 - a0) % (2 * math.pi)
        sweep = tot if ccw <= tot else tot - 2 * math.pi
        if abs(sx - ex) < 1e-12 and abs(sy - ey) < 1e-12:
            sweep = 2 * math.pi
        self.add_arc(ux, uy, r, a0, sweep)

    def add_arc_center(self, cx: float, cy: float, sx: float, sy: float, ex: float, ey: float, *, ccw: bool) -> None:
        """圆心 + 起点 + 终点 + 方向；起点 = 终点 → 整圆。"""
        r = math.hypot(sx - cx, sy - cy)
        a0 = math.atan2(sy - cy, sx - cx)
        a1 = math.atan2(ey - cy, ex - cx)
        if abs(sx - ex) < 1e-9 and abs(sy - ey) < 1e-9:
            self.add_circle(cx, cy, r)
            return
        sweep = (a1 - a0) % (2 * math.pi) if ccw else -((a0 - a1) % (2 * math.pi))
        self.add_arc(cx, cy, r, a0, sweep)

    def add_bezier(self, pts: list[tuple[float, float]]) -> None:
        """三次贝塞尔：按 64 段取点（近似·调用方标 approx）。"""
        if len(pts) != 4:
            for p in pts:
                self.add(*p)
            return
        (x0, y0), (x1, y1), (x2, y2), (x3, y3) = pts
        for i in range(65):
            t = i / 64
            u = 1 - t
            self.add(u * u * u * x0 + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t * t * t * x3,
                     u * u * u * y0 + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t * t * t * y3)


def size_dict(b: Box, *, source: str, approx: bool = False, note: str = "") -> dict[str, Any]:
    if not b.ok():
        return {}
    w, h = b.wh()
    if w <= 0 or h <= 0:
        return {}
    return {"w": round(w, 3), "h": round(h, 3), "source": source, "approx": bool(approx), "note": note}


# ════════════════ 位号 / BOM ════════════════
_REF_RE = re.compile(r"^([A-Za-z]+)")
_NUM = re.compile(r"(\d+)")


def ref_prefix(ref: str) -> str:
    m = _REF_RE.match((ref or "").strip())
    return m.group(1).upper() if m else ""


def natural_key(s: str) -> list[Any]:
    return [int(p) if p.isdigit() else p.upper() for p in _NUM.split(s or "")]


def compress_refs(refs: Iterable[str], limit: int = 40) -> tuple[str, int]:
    """R1 R2 R3 R5 → 「R1~R3、R5」；只列前 limit 个位号，返回 (文字, 没列出的个数)。"""
    rs = sorted({r for r in refs if r}, key=natural_key)
    shown, more = rs[:limit], max(0, len(rs) - limit)
    out: list[str] = []
    i = 0
    while i < len(shown):
        m = re.fullmatch(r"([A-Za-z_]*)(\d+)", shown[i])
        j = i
        if m:
            pre, n = m.group(1), int(m.group(2))
            while j + 1 < len(shown):
                m2 = re.fullmatch(r"([A-Za-z_]*)(\d+)", shown[j + 1])
                if not m2 or m2.group(1) != pre or int(m2.group(2)) != n + (j + 1 - i):
                    break
                j += 1
        out.append(shown[i] if j == i else (f"{shown[i]}、{shown[j]}" if j == i + 1 else f"{shown[i]}~{shown[j]}"))
        i = j + 1
    return "、".join(out), more


def _clip(s: Any, n: int = 60) -> str:
    return " ".join(str(s or "").split())[:n]


def board_summary(fmt: str, doc: str, parts: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
    """元件清单 → 统一的电路板摘要。

    parts 每项：ref（位号）、value（值 / 型号）、footprint（封装）、side（top / bottom / ''）、
    bom（是否进物料清单·默认 True）、power（电源 / 接地符号·不算元件）、dnp（不贴）。
    同一位号出现多次（多单元芯片 U1A / U1B 各算一个符号）只算一个元件。
    """
    seen: dict[str, dict[str, Any]] = {}
    no_ref = power = 0
    for p in parts:
        ref = _clip(p.get("ref"), 40)
        if p.get("power"):
            power += 1
            continue
        if not ref or ref.endswith("?") or ref in ("REF**", "~"):
            no_ref += 1
            continue
        if ref not in seen:
            seen[ref] = p
    comps = list(seen.values())
    bom_parts = [p for p in comps if p.get("bom", True) and not p.get("dnp")]
    prefix = Counter(ref_prefix(_clip(p.get("ref"), 40)) or "?" for p in comps)
    groups: dict[tuple[str, str], list[str]] = defaultdict(list)
    for p in bom_parts:
        groups[(_clip(p.get("value")), _clip(p.get("footprint")))].append(_clip(p.get("ref"), 40))
    rows = sorted(groups.items(), key=lambda kv: (-len(kv[1]), natural_key(min(kv[1], key=natural_key))))
    bom = []
    for (val, fp), refs in rows[:TOP_N]:
        text, more = compress_refs(refs)
        bom.append({"value": val, "footprint": fp, "qty": len(refs), "refs": text, "refs_more": more})
    sides = Counter(str(p.get("side") or "") for p in comps)
    out: dict[str, Any] = {
        "format": fmt, "doc": doc, "units": "mm",
        "parts": {"total": len(comps), "top": sides.get("top", 0), "bottom": sides.get("bottom", 0),
                  "bom": len(bom_parts), "no_bom": sum(1 for p in comps if not p.get("bom", True)),
                  "dnp": sum(1 for p in comps if p.get("dnp")), "no_ref": no_ref, "power": power},
        "prefix": [[k, v] for k, v in prefix.most_common(TOP_N)], "prefix_more": max(0, len(prefix) - TOP_N),
        "bom": bom, "bom_more": max(0, len(rows) - TOP_N), "bom_kinds": len(rows),
    }
    out.update({k: v for k, v in kw.items() if v is not None})
    return out


def hole_groups(holes: Iterable[tuple[float, str]]) -> list[list[Any]]:
    """[(孔径 mm, 'pth' / 'npth' / 'via' / '')…] → [[孔径, 个数, 类别]…]（按个数降序·最多 TOP_N）。"""
    c = Counter((round(d, 3), k) for d, k in holes if d and d > 0)
    return [[d, n, k] for (d, k), n in sorted(c.items(), key=lambda kv: (-kv[1], kv[0][0]))[:TOP_N]]


# ════════════════ 单位 ════════════════
def to_mm(v: str | float, default_unit: str = "mm") -> float:
    """「1000mil」「25.4mm」「0.1in」「12.5」→ 毫米。"""
    if isinstance(v, (int, float)):
        return float(v) * {"mm": 1.0, "mil": 0.0254, "in": 25.4, "inch": 25.4, "um": 0.001}.get(default_unit, 1.0)
    s = str(v).strip().lower()
    m = re.fullmatch(r"([+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)\s*(mm|mil|mils|in|inch|um|µm)?", s)
    if not m:
        raise ValueError(s)
    unit = m.group(2) or default_unit
    f = {"mm": 1.0, "mil": 0.0254, "mils": 0.0254, "in": 25.4, "inch": 25.4, "um": 0.001, "µm": 0.001}[unit]
    return float(m.group(1)) * f


# ════════════════ XML（不信任的文件）════════════════
class UnsafeXmlError(Exception):
    pass


def parse_xml(raw: bytes) -> ET.Element:
    """不信任的 XML → 根元素。出现实体声明（<!ENTITY）直接拒——正常的 Eagle / IPC-2581 / 3MF 都没有；
    外部 DTD（Eagle 的 eagle.dtd）解析器本来就不去取。"""
    if re.search(rb"<!ENTITY", raw[:1 << 20], re.I) or re.search(rb"<!ENTITY", raw, re.I):
        raise UnsafeXmlError("entity")
    return ET.fromstring(raw)


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


__all__ = ["TOP_N", "Box", "UnsafeXmlError", "board_summary", "compress_refs", "hole_groups", "local",
           "natural_key", "parse_xml", "ref_prefix", "size_dict", "to_mm"]
