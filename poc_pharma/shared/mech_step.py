"""STEP 三维模型（ISO 10303-21·AP203 / AP214 / AP242）解析器——工程文件读取框架·硬件类（只用标准库·不引几何内核）。

**只在识别隔离容器 kbvision 里、由 eng_runner 起的一次性子进程里跑**。主服务从不 import 本模块。
- 文件头：来源软件（FILE_NAME 的 originating_system）、标准版本（FILE_SCHEMA）；
- 零件 / 装配结构：PRODUCT → PRODUCT_DEFINITION，装配关系 NEXT_ASSEMBLY_USAGE_OCCURRENCE（父 → 子·同一零件用几次）；
  零件清单 = 每种零件在整个装配里一共出现几次（按装配树逐层相乘·程序算出的确数）；
- 单位：长度单位（毫米 / 厘米 / 米 / 英寸 / 英尺），尺寸一律换算成毫米；
- 外形尺寸（**约**）：不引入几何内核时只能近似——按模型**所有棱边**算外接范围（顶点、圆 / 椭圆弧按真实弧段外扩、
  样条曲线按控制点、多面体与三角网格按顶点），装配按各零件的摆放位置（ITEM_DEFINED_TRANSFORMATION）换算到总装坐标；
  曲面在棱边之外鼓出来的部分（球面顶、自由曲面中部）算不进去，所以只标「约」、并写明口径；
- 实体 / 面的个数与实体类型统计。
"""
from __future__ import annotations

import math
import re
import sys
from collections import Counter, defaultdict, deque
from typing import Any

from poc_pharma.shared import eng_files as ef
from poc_pharma.shared.eng_files import fail

VERSION = 1
TOP_N = ef.TOP_N
MAX_ENTITIES = 8_000_000
MAX_INSTANCES = 20_000
_STMT = re.compile(r"'(?:[^']|'')*'|;")
_HEAD = re.compile(r"\s*#(\d+)\s*=\s*([A-Za-z_][A-Za-z0-9_]*|\()")
_REF = re.compile(r"#(\d+)")
_STR = re.compile(r"'(?:[^']|'')*'")
_COMMENT = re.compile(r"'(?:[^']|'')*'|/\*.*?\*/", re.S)
_NUM = re.compile(r"[-+]?(?:\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+(?:[eE][-+]?\d+)?)")
_TOKP = re.compile(r"'(?:[^']|'')*'|#\d+|\.[A-Za-z_0-9]+\.|[A-Za-z_][A-Za-z0-9_]*|"
                   r"[-+]?(?:\d+\.?\d*(?:[eE][-+]?\d+)?|\.\d+(?:[eE][-+]?\d+)?)|\$|\*|\(|\)|,|\"[0-9A-Fa-f]*\"")

_KEEP = {  # 要完整解析参数的实体类型
    "PRODUCT", "PRODUCT_DEFINITION_FORMATION", "PRODUCT_DEFINITION_FORMATION_WITH_SPECIFIED_SOURCE",
    "PRODUCT_DEFINITION", "PRODUCT_DEFINITION_WITH_ASSOCIATED_DOCUMENTS", "NEXT_ASSEMBLY_USAGE_OCCURRENCE",
    "PRODUCT_DEFINITION_SHAPE", "SHAPE_DEFINITION_REPRESENTATION", "SHAPE_REPRESENTATION_RELATIONSHIP",
    "CONTEXT_DEPENDENT_SHAPE_REPRESENTATION", "ITEM_DEFINED_TRANSFORMATION", "AXIS2_PLACEMENT_3D", "DIRECTION",
    "VERTEX_POINT", "CIRCLE", "ELLIPSE", "EDGE_CURVE", "SURFACE_CURVE", "SEAM_CURVE", "B_SPLINE_CURVE_WITH_KNOTS",
    "BEZIER_CURVE", "QUASI_UNIFORM_CURVE", "UNIFORM_CURVE", "POLYLINE", "POLY_LOOP", "COORDINATES_LIST",
    "TRIMMED_CURVE", "REPRESENTATION_RELATIONSHIP", "ADVANCED_FACE", "FACE_SURFACE", "FACE_BOUND", "FACE_OUTER_BOUND",
    "SPHERICAL_SURFACE", "TOROIDAL_SURFACE",
}
_SOLIDS = ("MANIFOLD_SOLID_BREP", "BREP_WITH_VOIDS", "FACETED_BREP", "SHELL_BASED_SURFACE_MODEL",
           "TESSELLATED_SOLID", "TRIANGULATED_FACE", "TESSELLATED_SHELL")
_NO_DESCEND = {"PCURVE", "DEFINITIONAL_REPRESENTATION", "AXIS2_PLACEMENT_3D", "AXIS2_PLACEMENT_2D", "DIRECTION",
               "PLANE", "CYLINDRICAL_SURFACE", "CONICAL_SURFACE", "SPHERICAL_SURFACE", "TOROIDAL_SURFACE",
               "B_SPLINE_SURFACE_WITH_KNOTS", "STYLED_ITEM", "PRESENTATION_STYLE_ASSIGNMENT", "SURFACE_STYLE_USAGE",
               "COLOUR_RGB", "DRAUGHTING_PRE_DEFINED_COLOUR", "GEOMETRIC_REPRESENTATION_CONTEXT"}


def decode_str(s: str) -> str:
    """STEP 字符串 → 文字（'' 转义、\\X2\\…\\X0\\ 的 UTF-16、\\X\\hh、\\S\\c）。"""
    s = s.replace("''", "'")

    def x2(m: re.Match[str]) -> str:
        h = m.group(1)
        try:
            return bytes.fromhex(h).decode("utf-16-be", "replace")
        except ValueError:
            return ""
    s = re.sub(r"\\X2\\([0-9A-Fa-f]*)\\X0\\", x2, s)
    s = re.sub(r"\\X4\\([0-9A-Fa-f]*)\\X0\\", lambda m: bytes.fromhex(m.group(1)).decode("utf-32-be", "replace")
               if len(m.group(1)) % 8 == 0 else "", s)
    s = re.sub(r"\\X\\([0-9A-Fa-f]{2})", lambda m: bytes([int(m.group(1), 16)]).decode("latin-1"), s)
    s = re.sub(r"\\S\\(.)", lambda m: chr(ord(m.group(1)) + 128), s)
    s = s.replace("\\\\", "\\")
    if s and max(map(ord, s)) < 256 and any(ord(c) >= 0x80 for c in s):
        # 有的软件把 UTF-8 字节逐个当 latin-1 写（中文名变成「æ»è£」）：能按 UTF-8 还原的就还原
        try:
            return s.encode("latin-1").decode("utf-8")
        except UnicodeError:
            pass
    return s


class Ref(int):
    pass


def parse_args(s: str) -> list[Any]:
    """参数串（不含外层括号也行）→ 嵌套 list：Ref / float / str（字符串）/ ('.ENUM.') / None（$ / *）/ (类型, [参数])。"""
    out: list[Any] = []
    stack: list[list[Any]] = [out]
    pending_type: str | None = None
    for m in _TOKP.finditer(s):
        t = m.group(0)
        c = t[0]
        if t == "(":
            node: list[Any] = []
            if pending_type is not None:
                stack[-1].append((pending_type, node))
                pending_type = None
            else:
                stack[-1].append(node)
            stack.append(node)
        elif t == ")":
            if len(stack) > 1:
                stack.pop()
        elif t == ",":
            continue
        elif c == "'":
            stack[-1].append(decode_str(t[1:-1]))
        elif c == "#":
            stack[-1].append(Ref(int(t[1:])))
        elif c == "." and t.endswith(".") and len(t) > 2 and not t[1].isdigit():
            stack[-1].append(t.upper())
        elif t in ("$", "*"):
            stack[-1].append(None)
        elif c.isalpha() or c == "_":
            pending_type = t.upper()
        else:
            try:
                stack[-1].append(float(t))
            except ValueError:
                stack[-1].append(t)
    return out[0] if len(out) == 1 and isinstance(out[0], list) else out


# ════════════════ 读文件 ════════════════
class StepFile:
    def __init__(self, text: str) -> None:
        self.types: Counter[str] = Counter()
        self.kind: dict[int, str] = {}
        self.refs: dict[int, list[int]] = {}
        self.args: dict[int, list[Any]] = {}
        self.points: dict[int, tuple[float, ...]] = {}
        self.complex: dict[int, list[tuple[str, list[Any]]]] = {}
        self.header: dict[str, list[Any]] = {}
        self.truncated = False
        if "/*" in text:                     # 注释 /* … */ 可以出现在任何位置（字符串里的不算）
            text = _COMMENT.sub(lambda m: m.group(0) if m.group(0)[0] == "'" else " ", text)
        hi = text.upper().find("DATA;")
        head = text[:hi] if hi >= 0 else text[:20000]
        for nm in ("FILE_NAME", "FILE_SCHEMA", "FILE_DESCRIPTION"):
            m = re.search(nm + r"\s*\((.*?)\)\s*;", head, re.S | re.I)
            if m:
                try:
                    self.header[nm] = parse_args("(" + m.group(1) + ")")
                except Exception:  # noqa: BLE001
                    self.header[nm] = []
        body = text[hi + 5:] if hi >= 0 else text
        start = 0
        n = 0
        for m in _STMT.finditer(body):
            if m.group(0) != ";":
                continue
            stmt = body[start:m.start()]
            start = m.end()
            hm = _HEAD.match(stmt)
            if not hm:
                continue
            n += 1
            if n > MAX_ENTITIES:
                self.truncated = True
                break
            eid = int(hm.group(1))
            rest = stmt[hm.end():]
            if hm.group(2) == "(":
                self._complex(eid, "(" + rest)
                continue
            typ = hm.group(2).upper()
            self.types[typ] += 1
            self.kind[eid] = typ
            if typ == "CARTESIAN_POINT":
                inner = _STR.sub("", rest)                 # 点名里的数字不能当坐标
                nums = [float(x) for x in _NUM.findall(inner)]
                self.points[eid] = tuple(nums[:3])
                continue
            refs = [int(r) for r in _REF.findall(_STR.sub("", rest))]
            if refs:
                self.refs[eid] = refs
            if typ in _KEEP or typ.endswith("REPRESENTATION"):
                try:
                    self.args[eid] = parse_args(rest)          # rest 自带「(…)」
                except Exception:  # noqa: BLE001
                    pass

    def _complex(self, eid: int, s: str) -> None:
        try:
            parts = parse_args(s)
        except Exception:  # noqa: BLE001
            return
        subs = [p for p in parts if isinstance(p, tuple)]
        if not subs and parts and isinstance(parts[0], list):
            subs = [p for p in parts[0] if isinstance(p, tuple)]
        names = [p[0] for p in subs]
        for nm in names:
            self.types[nm] += 1
        self.kind[eid] = "+".join(names)
        self.complex[eid] = subs
        refs = [int(r) for r in _REF.findall(s)]
        if refs:
            self.refs[eid] = refs

    def sub(self, eid: int, name: str) -> list[Any] | None:
        for nm, a in self.complex.get(eid, []):
            if nm == name:
                return a
        return None

    def a(self, eid: Any, i: int, default: Any = None) -> Any:
        args = self.args.get(int(eid)) if isinstance(eid, int) else None
        if not args or len(args) <= i:
            return default
        return args[i]


# ════════════════ 单位 ════════════════
_PREFIX = {".MILLI.": 1.0, ".CENTI.": 10.0, ".DECI.": 100.0, ".KILO.": 1e6, ".MICRO.": 1e-3, ".NANO.": 1e-6}


def length_unit(sf: StepFile) -> tuple[float, str]:
    """→ (换算到毫米的系数, 单位名)。认不出 → (1.0, '')。
    以几何上下文（GLOBAL_UNIT_ASSIGNED_CONTEXT）实际引用的长度单位为准——英寸文件里还会有一个作换算基准的毫米单位，
    不能按出现次数挑。"""
    found: list[tuple[float, str]] = []
    assigned: set[int] = set()
    for _eid, subs in sf.complex.items():
        for nm, a in subs:
            if nm == "GLOBAL_UNIT_ASSIGNED_CONTEXT" and a and isinstance(a[0], list):
                assigned.update(int(x) for x in a[0] if isinstance(x, int))
    for eid, subs in sf.complex.items():
        names = [s[0] for s in subs]
        if "LENGTH_UNIT" not in names or (assigned and eid not in assigned):
            continue
        si = sf.sub(eid, "SI_UNIT")
        if si is not None:
            pre = si[0] if si and isinstance(si[0], str) and si[0].startswith(".") else None
            unit = si[1] if len(si) > 1 else ".METRE."
            if unit == ".METRE.":
                f = 1000.0 if pre is None else _PREFIX.get(pre, 1000.0)
                found.append((f, {1000.0: "米", 1.0: "毫米", 10.0: "厘米", 100.0: "分米", 1e6: "千米",
                                  1e-3: "微米", 1e-6: "纳米"}.get(f, "米")))
            continue
        cb = sf.sub(eid, "CONVERSION_BASED_UNIT")
        if cb is not None:
            nm = str(cb[0] if cb else "").strip().upper()
            if nm in ("INCH", "IN", "INCHES"):
                found.append((25.4, "英寸"))
            elif nm in ("FOOT", "FT", "FEET"):
                found.append((304.8, "英尺"))
            elif nm in ("MILLIMETRE", "MILLIMETER", "MM"):
                found.append((1.0, "毫米"))
    if not found:
        return 1.0, ""
    return Counter(found).most_common(1)[0][0]


# ════════════════ 线性代数（3×4 仿射）════════════════
Mat = tuple[tuple[float, float, float, float], tuple[float, float, float, float], tuple[float, float, float, float]]
IDENT: Mat = ((1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0))


def _norm(v: tuple[float, float, float]) -> tuple[float, float, float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return (v[0] / n, v[1] / n, v[2] / n)


def _cross(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _dot(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def mul(a: Mat, b: Mat) -> Mat:
    r = []
    for i in range(3):
        row = [sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)]
        row.append(sum(a[i][k] * b[k][3] for k in range(3)) + a[i][3])
        r.append(tuple(row))
    return (r[0], r[1], r[2])  # type: ignore[return-value]


def inv(m: Mat) -> Mat:
    """刚体变换（正交旋转 + 平移）求逆：转置旋转 + 反向平移。"""
    rt = [[m[j][i] for j in range(3)] for i in range(3)]
    t = [-sum(rt[i][k] * m[k][3] for k in range(3)) for i in range(3)]
    return ((rt[0][0], rt[0][1], rt[0][2], t[0]), (rt[1][0], rt[1][1], rt[1][2], t[1]),
            (rt[2][0], rt[2][1], rt[2][2], t[2]))


def apply(m: Mat, p: tuple[float, float, float]) -> tuple[float, float, float]:
    return (m[0][0] * p[0] + m[0][1] * p[1] + m[0][2] * p[2] + m[0][3],
            m[1][0] * p[0] + m[1][1] * p[1] + m[1][2] * p[2] + m[1][3],
            m[2][0] * p[0] + m[2][1] * p[1] + m[2][2] * p[2] + m[2][3])


class Box3:
    def __init__(self) -> None:
        self.lo = [math.inf] * 3
        self.hi = [-math.inf] * 3

    def add(self, p: tuple[float, ...]) -> None:
        if len(p) < 3:
            p = tuple(p) + (0.0,) * (3 - len(p))
        for i in range(3):
            v = float(p[i])
            if math.isfinite(v):
                self.lo[i] = min(self.lo[i], v)
                self.hi[i] = max(self.hi[i], v)

    def ok(self) -> bool:
        return all(self.lo[i] <= self.hi[i] for i in range(3))

    def corners(self) -> list[tuple[float, float, float]]:
        return [(x, y, z) for x in (self.lo[0], self.hi[0]) for y in (self.lo[1], self.hi[1])
                for z in (self.lo[2], self.hi[2])]

    def size(self) -> list[float]:
        return [self.hi[i] - self.lo[i] for i in range(3)]


# ════════════════ 几何 ════════════════
class Geo:
    def __init__(self, sf: StepFile) -> None:
        self.sf = sf
        self.cache: dict[int, Box3] = {}

    def pt(self, ref: Any) -> tuple[float, float, float] | None:
        p = self.sf.points.get(int(ref)) if isinstance(ref, int) else None
        if p is None or len(p) < 2:
            return None
        return (p[0], p[1], p[2] if len(p) > 2 else 0.0)

    def vec(self, ref: Any, default: tuple[float, float, float]) -> tuple[float, float, float]:
        if not isinstance(ref, int):
            return default
        d = self.sf.a(ref, 1)
        if isinstance(d, list) and len(d) >= 2:
            v = (float(d[0]), float(d[1]), float(d[2]) if len(d) > 2 else 0.0)
            if any(abs(x) > 1e-15 for x in v):
                return _norm(v)
        return default

    def frame(self, ax: Any) -> tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float],
                                      tuple[float, float, float]] | None:
        """AXIS2_PLACEMENT_3D → (原点, X 轴, Y 轴, Z 轴)。"""
        if not isinstance(ax, int) or self.sf.kind.get(int(ax)) != "AXIS2_PLACEMENT_3D":
            return None
        o = self.pt(self.sf.a(ax, 1))
        if o is None:
            return None
        z = self.vec(self.sf.a(ax, 2), (0.0, 0.0, 1.0))
        xr = self.vec(self.sf.a(ax, 3), (1.0, 0.0, 0.0) if abs(z[0]) < 0.9 else (0.0, 1.0, 0.0))
        x = _norm(tuple(xr[i] - _dot(xr, z) * z[i] for i in range(3)))  # type: ignore[arg-type]
        y = _cross(z, x)
        return o, x, y, z

    def matrix(self, ax: Any) -> Mat | None:
        f = self.frame(ax)
        if f is None:
            return None
        o, x, y, z = f
        return ((x[0], y[0], z[0], o[0]), (x[1], y[1], z[1], o[1]), (x[2], y[2], z[2], o[2]))

    def _conic_arc(self, box: Box3, ax: Any, a: float, b: float, p0: tuple[float, float, float] | None,
                   p1: tuple[float, float, float] | None, forward: bool) -> None:
        f = self.frame(ax)
        if f is None or a <= 0:
            if p0:
                box.add(p0)
            if p1:
                box.add(p1)
            return
        o, x, y, _z = f

        def ang(p: tuple[float, float, float]) -> float:
            d = (p[0] - o[0], p[1] - o[1], p[2] - o[2])
            return math.atan2(_dot(d, y) / (b or 1.0), _dot(d, x) / a)

        def at(t: float) -> tuple[float, float, float]:
            return tuple(o[i] + a * math.cos(t) * x[i] + b * math.sin(t) * y[i] for i in range(3))  # type: ignore[return-value]
        if p0 is None or p1 is None or math.dist(p0, p1) < 1e-9 * max(a, 1.0):
            t0, sweep = 0.0, 2 * math.pi
        else:
            t0, t1 = ang(p0), ang(p1)
            if not forward:
                t0, t1 = t1, t0
            sweep = (t1 - t0) % (2 * math.pi) or 2 * math.pi
        box.add(at(t0))
        box.add(at(t0 + sweep))
        for i in range(3):                       # 每个坐标方向的极值点（在弧段内才算）
            te = math.atan2(b * y[i], a * x[i])
            for cand in (te, te + math.pi):
                if (cand - t0) % (2 * math.pi) <= sweep + 1e-12:
                    box.add(at(cand))

    def curve(self, box: Box3, c: Any, p0: tuple[float, float, float] | None, p1: tuple[float, float, float] | None,
              forward: bool, depth: int = 0) -> None:
        if not isinstance(c, int) or depth > 4:
            return
        k = self.sf.kind.get(int(c), "")
        if k == "CIRCLE":
            self._conic_arc(box, self.sf.a(c, 1), float(self.sf.a(c, 2, 0.0) or 0.0),
                            float(self.sf.a(c, 2, 0.0) or 0.0), p0, p1, forward)
        elif k == "ELLIPSE":
            self._conic_arc(box, self.sf.a(c, 1), float(self.sf.a(c, 2, 0.0) or 0.0),
                            float(self.sf.a(c, 3, 0.0) or 0.0), p0, p1, forward)
        elif k in ("SURFACE_CURVE", "SEAM_CURVE"):
            self.curve(box, self.sf.a(c, 1), p0, p1, forward, depth + 1)
        elif k == "TRIMMED_CURVE":
            self.curve(box, self.sf.a(c, 1), p0, p1, forward, depth + 1)
        elif k in ("B_SPLINE_CURVE_WITH_KNOTS", "BEZIER_CURVE", "QUASI_UNIFORM_CURVE", "UNIFORM_CURVE"):
            for r in self.sf.a(c, 2, []) or []:
                p = self.pt(r)
                if p:
                    box.add(p)
        elif k == "POLYLINE":
            for r in self.sf.a(c, 1, []) or []:
                p = self.pt(r)
                if p:
                    box.add(p)
        elif "B_SPLINE_CURVE" in k:              # 有理样条（复合实体）
            bs = self.sf.sub(int(c), "B_SPLINE_CURVE")
            for r in (bs[1] if bs and len(bs) > 1 and isinstance(bs[1], list) else []):
                p = self.pt(r)
                if p:
                    box.add(p)
        if p0:
            box.add(p0)
        if p1:
            box.add(p1)

    def rep_box(self, reps: list[int]) -> Box3:
        """若干个表示（表示里的几何项）→ 按棱边算的外接范围（局部坐标·文件单位）。"""
        key = hash(tuple(sorted(reps)))
        if key in self.cache:
            return self.cache[key]
        box = Box3()
        seen: set[int] = set()
        dq: deque[int] = deque()
        for r in reps:
            items = self.sf.a(r, 1, [])
            for it in items if isinstance(items, list) else []:
                if isinstance(it, int) and self.sf.kind.get(int(it)) not in ("AXIS2_PLACEMENT_3D", "MAPPED_ITEM"):
                    dq.append(int(it))
        while dq:
            e = dq.popleft()
            if e in seen:
                continue
            seen.add(e)
            k = self.sf.kind.get(e, "")
            if k == "EDGE_CURVE":
                p0 = self.pt(self.sf.a(self.sf.a(e, 1), 1))
                p1 = self.pt(self.sf.a(self.sf.a(e, 2), 1))
                self.curve(box, self.sf.a(e, 3), p0, p1, self.sf.a(e, 4) != ".F.")
                continue
            if k == "VERTEX_POINT":
                p = self.pt(self.sf.a(e, 1))
                if p:
                    box.add(p)
                continue
            if k == "POLY_LOOP":
                for r in self.sf.a(e, 1, []) or []:
                    p = self.pt(r)
                    if p:
                        box.add(p)
                continue
            if k == "COORDINATES_LIST":
                for xyz in self.sf.a(e, 2, []) or []:
                    if isinstance(xyz, list) and len(xyz) >= 3:
                        box.add((float(xyz[0]), float(xyz[1]), float(xyz[2])))
                continue
            if k in ("ADVANCED_FACE", "FACE_SURFACE"):
                self._edgeless_face(box, e)
            for r in self.sf.refs.get(e, []):
                if r not in seen and k not in _NO_DESCEND and k != "CARTESIAN_POINT":
                    dq.append(r)
        self.cache[key] = box
        return box

    def _edgeless_face(self, box: Box3, face: int) -> None:
        """没有棱边的面（整球 / 整个圆环：边界只有一个顶点环）——棱边量不到它，按整个曲面的外扩补上。"""
        bounds = self.sf.a(face, 1, [])
        if not isinstance(bounds, list) or not bounds:
            return
        for b in bounds:
            loop = self.sf.a(b, 1) if isinstance(b, int) else None
            if not isinstance(loop, int) or self.sf.kind.get(int(loop)) != "VERTEX_LOOP":
                return
        srf = self.sf.a(face, 2)
        if not isinstance(srf, int):
            return
        sk = self.sf.kind.get(int(srf), "")
        f = self.frame(self.sf.a(srf, 1))
        if f is None:
            return
        o = f[0]
        if sk == "SPHERICAL_SURFACE":
            r = float(self.sf.a(srf, 2, 0.0) or 0.0)
        elif sk == "TOROIDAL_SURFACE":
            r = float(self.sf.a(srf, 2, 0.0) or 0.0) + float(self.sf.a(srf, 3, 0.0) or 0.0)
        else:
            return
        box.add((o[0] - r, o[1] - r, o[2] - r))
        box.add((o[0] + r, o[1] + r, o[2] + r))


# ════════════════ 产品结构 ════════════════
def analyze(sf: StepFile) -> dict[str, Any]:
    f_mm, unit_name = length_unit(sf)
    kind = sf.kind
    products = {e: sf.a(e, 1) or sf.a(e, 0) or "" for e, k in kind.items() if k == "PRODUCT"}
    pdf_prod = {e: sf.a(e, 2) for e, k in kind.items() if k.startswith("PRODUCT_DEFINITION_FORMATION")}
    pd_prod: dict[int, int] = {}
    for e, k in kind.items():
        if k in ("PRODUCT_DEFINITION", "PRODUCT_DEFINITION_WITH_ASSOCIATED_DOCUMENTS"):
            pdf = sf.a(e, 2)
            if isinstance(pdf, int) and int(pdf) in pdf_prod and isinstance(pdf_prod[int(pdf)], int):
                pd_prod[e] = int(pdf_prod[int(pdf)])
    children: dict[int, list[int]] = defaultdict(list)
    nauo_child: dict[int, tuple[int, int]] = {}
    for e, k in kind.items():
        if k == "NEXT_ASSEMBLY_USAGE_OCCURRENCE":
            p, c = sf.a(e, 3), sf.a(e, 4)
            if isinstance(p, int) and isinstance(c, int) and int(p) in pd_prod and int(c) in pd_prod:
                children[int(p)].append(e)
                nauo_child[e] = (int(p), int(c))
    # PD → 形状表示
    pds_def = {e: sf.a(e, 2) for e, k in kind.items() if k == "PRODUCT_DEFINITION_SHAPE"}
    sr_of: dict[int, list[int]] = defaultdict(list)
    for e, k in kind.items():
        if k == "SHAPE_DEFINITION_REPRESENTATION":
            pds, sr = sf.a(e, 0), sf.a(e, 1)
            if isinstance(pds, int) and isinstance(sr, int):
                d = pds_def.get(int(pds))
                if isinstance(d, int):
                    sr_of[int(d)].append(int(sr))
    related: dict[int, set[int]] = defaultdict(set)      # 不带变换的表示关系（SR ↔ 实体 BREP 表示）
    for e, k in kind.items():
        if k == "SHAPE_REPRESENTATION_RELATIONSHIP" or (k == "REPRESENTATION_RELATIONSHIP"):
            r1, r2 = sf.a(e, 2), sf.a(e, 3)
            if isinstance(r1, int) and isinstance(r2, int):
                related[int(r1)].add(int(r2))
                related[int(r2)].add(int(r1))
    # 装配摆放：NAUO → 变换（子坐标 → 父坐标）
    geo = Geo(sf)
    place: dict[int, Mat] = {}
    for e, k in kind.items():
        if k != "CONTEXT_DEPENDENT_SHAPE_REPRESENTATION":
            continue
        rr, pds = sf.a(e, 0), sf.a(e, 1)
        if not isinstance(rr, int) or not isinstance(pds, int):
            continue
        nauo = pds_def.get(int(pds))
        if not isinstance(nauo, int) or int(nauo) not in nauo_child:
            continue
        rel = sf.sub(int(rr), "REPRESENTATION_RELATIONSHIP")
        rwt = sf.sub(int(rr), "REPRESENTATION_RELATIONSHIP_WITH_TRANSFORMATION")
        if rel is None or rwt is None or len(rel) < 4 or not rwt:
            continue
        idt = rwt[0]
        if not isinstance(idt, int) or kind.get(int(idt)) != "ITEM_DEFINED_TRANSFORMATION":
            continue
        m1, m2 = geo.matrix(sf.a(idt, 2)), geo.matrix(sf.a(idt, 3))
        if m1 is None or m2 is None:
            continue
        _parent, child = nauo_child[int(nauo)]
        child_srs = set(sr_of.get(child, []))
        if rel[2] in child_srs or (isinstance(rel[2], int) and child_srs & related.get(int(rel[2]), set())):
            place[int(nauo)] = mul(m2, inv(m1))
        else:
            place[int(nauo)] = mul(m1, inv(m2))
    child_pds = {c for _p, c in nauo_child.values()}
    roots = [pd for pd in pd_prod if pd not in child_pds and (children.get(pd) or pd in sr_of)]
    if not roots:
        roots = [pd for pd in pd_prod if pd not in child_pds]
    # 零件清单：每种零件（没有子件的 PD）在整个装配里出现几次
    leaf_count: Counter[int] = Counter()
    asm_count: Counter[int] = Counter()

    def walk(pd: int, mult: int, depth: int, path: frozenset[int]) -> None:
        if depth > 40 or pd in path:
            return
        kids = children.get(pd) or []
        if not kids:
            leaf_count[pd] += mult
            return
        asm_count[pd] += mult
        sub_counts = Counter(nauo_child[n][1] for n in kids)
        for c, n in sub_counts.items():
            walk(c, mult * n, depth + 1, path | {pd})
    for r in roots:
        walk(r, 1, 0, frozenset())
    def name(pd: int) -> str:
        return str(products.get(pd_prod.get(pd, -1), "") or "")

    def local_box(pd: int) -> Box3:
        reps = list(sr_of.get(pd, []))
        for r in list(reps):
            reps += list(related.get(r, set()))
        return geo.rep_box(reps) if reps else Box3()
    total = Box3()
    instances = [0]
    unplaced = [0]

    def place_walk(pd: int, m: Mat, depth: int, path: frozenset[int]) -> None:
        if instances[0] > MAX_INSTANCES or depth > 40 or pd in path:
            return
        lb = local_box(pd)
        if lb.ok():
            instances[0] += 1
            for c in lb.corners():
                total.add(apply(m, c))
        for n in children.get(pd) or []:
            child = nauo_child[n][1]
            if n in place:
                place_walk(child, mul(m, place[n]), depth + 1, path | {pd})
            else:
                unplaced[0] += 1
                place_walk(child, m, depth + 1, path | {pd})
    for r in roots:
        place_walk(r, IDENT, 0, frozenset())
    size = [round(v * f_mm, 3) for v in total.size()] if total.ok() else None
    if size is not None and max(size) <= 0:
        size = None                                 # 只量到一个点（没有棱边的曲面体）= 量不出，不报 0
    parts = sorted(((name(pd) or "（未命名零件）", n) for pd, n in leaf_count.items()), key=lambda x: (-x[1], x[0]))
    merged: Counter[str] = Counter()
    for nm, n in parts:
        merged[nm[:80]] += n
    part_rows = [[k, v] for k, v in merged.most_common(TOP_N)]
    solids = sum(sf.types.get(t, 0) for t in _SOLIDS[:4])
    hdr_name = sf.header.get("FILE_NAME") or []
    origin = str(hdr_name[5]) if len(hdr_name) > 5 and isinstance(hdr_name[5], str) else ""
    pre = str(hdr_name[4]) if len(hdr_name) > 4 and isinstance(hdr_name[4], str) else ""
    schema = sf.header.get("FILE_SCHEMA") or []
    sch = ""
    if schema and isinstance(schema[0], list) and schema[0]:
        sch = str(schema[0][0])
    elif schema and isinstance(schema[0], str):
        sch = schema[0]
    ap = ("AP242" if "AP242" in sch.upper() or "MANAGED_MODEL_BASED_3D" in sch.upper() else
          "AP214" if "AUTOMOTIVE_DESIGN" in sch.upper() or "214" in sch else
          "AP203" if "CONFIG_CONTROL_DESIGN" in sch.upper() or "203" in sch else "")
    top_types = [[k, v] for k, v in sf.types.most_common(TOP_N)]
    return {
        "format": "step", "schema": ap, "origin": origin[:80], "preprocessor": pre[:80], "unit": unit_name,
        "unit_known": bool(unit_name), "assembly": bool(nauo_child),
        "top": [name(r)[:80] for r in roots][:10], "products": len(products), "part_kinds": len(merged),
        "part_instances": sum(leaf_count.values()), "subassemblies": sum(1 for pd in asm_count if pd not in roots),
        "parts": part_rows, "parts_more": max(0, len(merged) - TOP_N),
        "size": size if unit_name else None, "size_raw": [round(v, 4) for v in total.size()] if total.ok() else None,
        "size_unplaced": unplaced[0], "size_capped": instances[0] > MAX_INSTANCES,
        "solids": solids, "faces": sf.types.get("ADVANCED_FACE", 0) + sf.types.get("FACE_SURFACE", 0),
        "entities": sum(sf.types.values()), "types": top_types, "truncated": sf.truncated,
        "mapped_items": sf.types.get("MAPPED_ITEM", 0),
    }


def process_file(path: str, name: str = "") -> dict[str, Any]:
    with open(path, "rb") as fh:
        raw = fh.read()
    if raw[:2] == b"\x1f\x8b":                      # .stpZ：gzip 压缩的 STEP
        from poc_pharma.shared import eng_archive as ea
        try:
            raw = ea.gunzip(raw, cap=int(ef.STEP.max_bytes * 8))
        except ea.ArchiveError as exc:
            return fail(exc.reason)
    try:                                            # 规范要求 \X2\ 转义，但很多软件直接写 UTF-8（中文零件名）
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")
    if not text.lstrip("﻿ \r\n\t").upper().startswith("ISO-10303-21"):
        return fail("not_recognized")
    try:
        sf = StepFile(text)
        if not sf.kind:
            return fail("step_no_data")
        s = analyze(sf)
    except MemoryError:
        return fail("too_complex")
    if not s["products"] and not s["solids"] and not s["entities"]:
        return fail("step_no_data")
    counts = {"products": s["products"], "part_kinds": s["part_kinds"], "part_instances": s["part_instances"],
              "solids": s["solids"], "faces": s["faces"]}
    warnings = ["truncated"] if s["truncated"] else []
    return {"ok": True, "version": VERSION, "summary": s, "counts": counts, "warnings": warnings,
            "truncated": bool(s["truncated"])}


def available() -> bool:
    return True


if __name__ == "__main__":
    from poc_pharma.shared import eng_runner
    sys.exit(eng_runner.child_main(sys.argv[1:], process_file))
