"""CAD 图纸（DWG / DXF）解析器——工程文件读取框架的第一个解析器（方案 A：开源 LibreDWG 转 DXF + ezdxf·程序精确计数）。

**只在识别隔离容器 kbvision 里、由 eng_runner 起的一次性子进程里跑**（不出网·只读根·零密钥·限时限内存·超时整组杀）：
- DWG 先交 GNU LibreDWG 的 dwg2dxf 转成 DXF（独立程序·子进程·限时·不与我方代码链接）；
- ezdxf 读 DXF：按块名数图块（动态块的匿名块 `*U…` 还原成原始块名）、按属性值数、数「字母+数字」短编号文字，
  按图框 / 布局视口把计数分到各张图，能认出图例就带上「编号 = 说明」。
主服务（main）只经内网 `/v1/eng/summarize` 拿统一外壳的 JSON 摘要（`cad_text.render` 渲染成中文），从不 import 本模块。
类型登记（扩展名 / 上限 / 导出指引）在 eng_files.CAD。

计数一律是程序逐个数出来的确数；「分图（图框 / 视口 / 图名）」与「图例对照」是按版面推断，摘要里如实注明口径。
"""
from __future__ import annotations

import contextlib
import os
import re
import subprocess
import sys
import time
import unicodedata
from collections import Counter, defaultdict
from typing import Any

from poc_pharma.shared import eng_files as ef
from poc_pharma.shared.eng_files import fail

VERSION = 1                # 本解析器 summary 的版本（外壳里的 version）
DWG2DXF = os.getenv("KB_CAD_DWG2DXF", "/opt/libredwg/bin/dwg2dxf")
CONVERT_TIMEOUT = float(os.getenv("CAD_CONVERT_TIMEOUT", "90"))             # dwg2dxf 限时
PARSE_BUDGET = float(os.getenv("CAD_PARSE_BUDGET", "100"))                  # 统计阶段的时间预算（到了就截断并注明）
MAX_ENTITIES = int(os.getenv("CAD_MAX_ENTITIES", "3000000"))
TOP_N = ef.TOP_N
MAX_SHEETS = 40
MAX_LAYOUTS = 20
MAX_FRAME_CANDS = 400

# 文件头 → AutoCAD 版本（DWG 头 6 字节 / DXF 的 $ACADVER 同一套编号）
RELEASES: dict[str, str] = {
    "AC1.2": "AutoCAD R1.2", "AC1.40": "AutoCAD R1.40", "AC1.50": "AutoCAD R2.05", "AC2.10": "AutoCAD R2.10",
    "AC1001": "AutoCAD R2.22", "AC1002": "AutoCAD R2.5", "AC1003": "AutoCAD R2.6", "AC1004": "AutoCAD R9",
    "AC1006": "AutoCAD R10", "AC1009": "AutoCAD R11/R12", "AC1012": "AutoCAD R13", "AC1014": "AutoCAD R14",
    "AC1015": "AutoCAD 2000", "AC1018": "AutoCAD 2004", "AC1021": "AutoCAD 2007", "AC1024": "AutoCAD 2010",
    "AC1027": "AutoCAD 2013", "AC1032": "AutoCAD 2018",
}
UNITS = {0: "", 1: "英寸", 2: "英尺", 4: "毫米", 5: "厘米", 6: "米", 7: "千米"}

# 短编号：字母 1~3 个 + 数字 1~3 位（可带一段 -1 / .1 与一个字母尾巴）：R1、D12、WL3、R1-2、L2a
CODE_RE = re.compile(r"^[A-Za-z]{1,3}\d{1,3}(?:[-.]\d{1,2})?[A-Za-z]?$")
_FRAME_NAME = re.compile(r"图框|图签|标题栏|图幅|(?:^|[^A-Za-z])TK(?:[^A-Za-z]|$)|frame|border|title.?block", re.I)
_TITLE_LABELS = {"图名", "图号", "图别", "图幅", "图纸", "图例", "图纸名称", "图纸编号", "图纸目录", "附图", "图示", "图层"}
_TITLE_TAGS = re.compile(r"图名|TITLE|DWG.?NAME|DRAWING.?NAME|^TM$|NAME", re.I)
_TITLE_TAIL = re.compile(r"(平面图|布置图|系统图|详图|大样图|立面图|剖面图|示意图|原理图|接线图|配电图|总图|轴测图|节点图)$")
_LEGEND_HEAD = re.compile(r"^图\s*例\s*[:：]?$|^图例(?:说明|表)?\s*[:：]?$|^(?:主要)?设备材料表$")
_SCALE_TAIL = re.compile(r"\s*(?:比例)?\s*[:：]?\s*1\s*[:：]\s*\d+\s*$")


def release_of(code: str) -> str:
    return RELEASES.get((code or "").strip().upper(), "")


def sniff(raw: bytes) -> tuple[str, str]:
    """按文件头判类型（不信扩展名）→ (dwg / dxf / dxb / '', DWG 版本编号)。"""
    kind = ef.sniff_cad(raw)
    return kind, (ef.dwg_version(raw) if kind == "dwg" else "")


def dwg2dxf_present() -> bool:
    return os.path.isfile(DWG2DXF) and os.access(DWG2DXF, os.X_OK)


def available() -> bool:
    """本容器能不能读图纸：转换程序在 + ezdxf 装着（只查不 import）。"""
    import importlib.util
    return dwg2dxf_present() and importlib.util.find_spec("ezdxf") is not None


def dwg_to_dxf(src: str, dst: str) -> tuple[bool, str]:
    """DWG → DXF（GNU LibreDWG dwg2dxf·子进程·限时）。→ (成功否, 失败原因代码 / "warn")。"""
    env = {"PATH": "/usr/bin:/bin", "HOME": os.path.dirname(dst), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}
    try:
        # 告警输出全丢掉（真实图纸一份就上万行·恶意图纸可以刷到撑爆内存）——成败只看返回码与有没有写出 DXF
        p = subprocess.run([DWG2DXF, "-v0", "-y", "-o", dst, src], env=env, cwd=os.path.dirname(dst),
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=CONVERT_TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        return False, "convert_timeout"
    except OSError:
        return False, "no_converter"
    ok = os.path.isfile(dst) and os.path.getsize(dst) > 64
    if p.returncode < 0:
        return False, "convert_crashed"
    if not ok:
        return False, "convert_failed"
    return True, ("warn" if p.returncode else "")   # 返回码非零但写出了 DXF = 个别对象没转出来·照常读、摘要里注明


def process_file(path: str, name: str = "") -> dict[str, Any]:
    """子进程主体（eng_runner.child_main 调）：判型 → （DWG）转换 → 统计 → 解析器结果。"""
    with open(path, "rb") as fh:
        head = fh.read(4096)
    kind, ver = sniff(head)
    if not kind:
        return fail("not_cad")
    if kind == "dxb":
        return fail("dxb")
    dxf, why = path, ""
    if kind == "dwg":
        if not dwg2dxf_present():
            return fail("no_converter")
        dxf = os.path.join(os.path.dirname(path), "conv.dxf")
        ok, why = dwg_to_dxf(path, dxf)
        if not ok:
            return fail(why)
    try:
        summary = analyze(dxf, src_kind=kind, dwg_version=ver)
    except MemoryError:
        return fail("too_complex")
    except _NotDxfError:
        return fail("parse_failed" if kind == "dwg" else "not_cad")
    warnings: list[str] = []
    if why == "warn":
        summary["convert_warn"] = True
        warnings.append("convert_warn")
    if summary.get("truncated"):
        warnings.append("truncated")
    if not summary.get("sheets") and not summary.get("views"):
        warnings.append("no_partition")
    if summary.get("xrefs"):
        warnings.append("xref")
    m = summary.get("model") or {}
    counts = {"layers": summary.get("layers", 0), "sheets": len(summary.get("sheets") or []),
              "views": len(summary.get("views") or []), "inserts": m.get("inserts", 0),
              "labels": sum(int(v) for _k, v in m.get("labels") or []), "texts": m.get("texts", 0)}
    return {"ok": True, "version": VERSION, "summary": summary, "counts": counts, "warnings": warnings,
            "truncated": bool(summary.get("truncated"))}


class _NotDxfError(Exception):
    pass


# ════════════════ 统计 ════════════════
def _clean(s: Any, n: int = 200) -> str:
    """图纸里的字 → 干净的一行（NFKC·去 %%u 等控制码·去控制字符·压空白·截断）。"""
    t = unicodedata.normalize("NFKC", str(s or ""))
    t = re.sub(r"%%[uUoOkK]", "", t)
    t = t.replace("%%c", "Φ").replace("%%C", "Φ").replace("%%d", "°").replace("%%D", "°") \
        .replace("%%p", "±").replace("%%P", "±")
    t = "".join(ch if (ch == "\n" or unicodedata.category(ch)[0] != "C") else " " for ch in t)
    t = re.sub(r"[ \t　]+", " ", t).strip()
    return t[:n]


def _one_line(s: str, n: int = 60) -> str:
    return re.sub(r"\s+", " ", s or "").strip()[:n]


def is_code(s: str) -> bool:
    return bool(CODE_RE.match(s or ""))


def _title_like(t: str) -> bool:
    s = _SCALE_TAIL.sub("", t).replace(" ", "")
    if not (3 <= len(s) <= 40) or "图" not in s:
        return False
    if s in _TITLE_LABELS or s.startswith(("说明", "注", "附注", "图例")) or re.search(r"[，。；;]", s):
        return False
    return not re.fullmatch(r"图[号名别幅][:：].*", s)


def _title_text(t: str) -> str:
    s = _SCALE_TAIL.sub("", t)
    s = re.sub(r"^(?:图\s*名|图纸名称)\s*[:：]\s*", "", s)
    return _one_line(s, 40)


class _Box:
    __slots__ = ("x0", "y0", "x1", "y1", "src", "named")

    def __init__(self, x0: float, y0: float, x1: float, y1: float, src: str = "", named: bool = False) -> None:
        self.x0, self.y0, self.x1, self.y1 = min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)
        self.src, self.named = src, named

    @property
    def w(self) -> float:
        return self.x1 - self.x0

    @property
    def h(self) -> float:
        return self.y1 - self.y0

    @property
    def area(self) -> float:
        return self.w * self.h

    def has(self, x: float, y: float, tol: float = 0.0) -> bool:
        return self.x0 - tol <= x <= self.x1 + tol and self.y0 - tol <= y <= self.y1 + tol

    def contains(self, o: _Box, tol: float) -> bool:
        return (self.x0 - tol <= o.x0 and self.y0 - tol <= o.y0 and o.x1 <= self.x1 + tol and o.y1 <= self.y1 + tol)

    def same(self, o: _Box, tol: float) -> bool:
        return (abs(self.x0 - o.x0) <= tol and abs(self.y0 - o.y0) <= tol and abs(self.x1 - o.x1) <= tol
                and abs(self.y1 - o.y1) <= tol)

    def overlap(self, o: _Box) -> float:
        w = min(self.x1, o.x1) - max(self.x0, o.x0)
        h = min(self.y1, o.y1) - max(self.y0, o.y0)
        return w * h if w > 0 and h > 0 else 0.0

    def as_list(self) -> list[float]:
        return [round(self.x0, 2), round(self.y0, 2), round(self.x1, 2), round(self.y1, 2)]


def _rect_from_pts(pts: list[tuple[float, float]], closed: bool) -> _Box | None:
    if len(pts) >= 2 and abs(pts[0][0] - pts[-1][0]) < 1e-9 and abs(pts[0][1] - pts[-1][1]) < 1e-9:
        pts, closed = pts[:-1], True
    if not closed or len(pts) != 4:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    w, h = max(xs) - min(xs), max(ys) - min(ys)
    if w <= 0 or h <= 0:
        return None
    tol = 0.005 * max(w, h)
    for i in range(4):
        (ax, ay), (bx, by) = pts[i], pts[(i + 1) % 4]
        if not (abs(ax - bx) <= tol or abs(ay - by) <= tol):
            return None
    return _Box(min(xs), min(ys), max(xs), max(ys), "poly")


def _rects_from_lines(hs: list[tuple[float, float, float]], vs: list[tuple[float, float, float]],
                      tol: float, min_side: float) -> list[_Box]:
    """四条直线围成的矩形（横线 (y, x0, x1)，竖线 (x, y0, y1)）。只看最长的几百条，免得平方爆炸。"""
    hs = sorted((h for h in hs if h[2] - h[1] >= min_side), key=lambda h: h[1] - h[2])[:300]
    vs = sorted((v for v in vs if v[2] - v[1] >= min_side), key=lambda v: v[1] - v[2])[:300]
    out: list[_Box] = []

    def vline(x: float, y0: float, y1: float) -> bool:
        return any(abs(v[0] - x) <= tol and v[1] <= y0 + tol and v[2] >= y1 - tol for v in vs)
    for i in range(len(hs)):
        yi, a0, a1 = hs[i]
        for j in range(i + 1, len(hs)):
            yj, b0, b1 = hs[j]
            if abs(a0 - b0) > tol or abs(a1 - b1) > tol or abs(yi - yj) < min_side:
                continue
            lo, hi = min(yi, yj), max(yi, yj)
            if vline(a0, lo, hi) and vline(a1, lo, hi):
                out.append(_Box(a0, lo, a1, hi, "lines"))
    return out


class _Budget:
    def __init__(self, sec: float, max_entities: int) -> None:
        self.t0, self.sec, self.max_n, self.n, self.hit = time.monotonic(), sec, max_entities, 0, False

    def tick(self, k: int = 1) -> bool:
        """True = 还能继续。"""
        self.n += k
        if self.n > self.max_n or (self.n % 2000 == 0 and time.monotonic() - self.t0 > self.sec):
            self.hit = True
        return not self.hit


def analyze(path: str, *, src_kind: str = "dxf", dwg_version: str = "") -> dict[str, Any]:
    """DXF 文件 → 摘要 dict（ok 缺省=成功）。读不出抛 _NotDxfError。"""
    from ezdxf import recover
    from ezdxf.lldxf.const import DXFStructureError
    try:
        doc, auditor = recover.readfile(path)
    except (OSError, DXFStructureError, UnicodeDecodeError, ValueError) as exc:
        raise _NotDxfError(type(exc).__name__) from exc
    return _Analyzer(doc, auditor, src_kind=src_kind, dwg_version=dwg_version).run()


class _Analyzer:
    def __init__(self, doc: Any, auditor: Any, *, src_kind: str, dwg_version: str) -> None:
        self.doc, self.auditor = doc, auditor
        self.src_kind, self.dwg_version = src_kind, dwg_version
        self.budget = _Budget(PARSE_BUDGET, MAX_ENTITIES)
        self._eff: dict[str, tuple[str, str]] = {}          # 原块名 → (显示块名, 类型 ''/'dyn'/'anon')
        self._nested: dict[str, Counter[str]] = {}
        self._bext: dict[str, _Box | None] = {}
        self._frame_blk: dict[str, bool] = {}
        self.notes: list[str] = []
        self.xrefs: list[str] = []
        self.known_codes: set[str] = set()

    # ── 块名 ──
    def eff(self, raw_name: str) -> tuple[str, str]:
        if raw_name in self._eff:
            return self._eff[raw_name]
        res = (raw_name, "")
        if raw_name.upper().startswith("*U"):
            res = (raw_name, "anon")
            try:
                from ezdxf import dynblkhelper
                blk = self.doc.blocks.get(raw_name)
                if blk is not None:
                    h = dynblkhelper.get_dynamic_block_record_handle(blk.block_record)
                    rec = self.doc.entitydb.get(h) if h else None
                    nm = str(rec.dxf.get("name", "") or "") if rec is not None else ""
                    if nm:
                        res = (nm, "dyn")
            except Exception:  # noqa: BLE001
                pass
        self._eff[raw_name] = res
        return res

    def nested(self, raw_name: str, stack: tuple[str, ...] = ()) -> Counter[str]:
        """块定义里（递归）套着的图块 → {显示块名: 个数}（已按 MINSERT 行列数乘过）。"""
        if raw_name in self._nested:
            return self._nested[raw_name]
        c: Counter[str] = Counter()
        if raw_name in stack or len(stack) > 12:
            return c
        blk = self.doc.blocks.get(raw_name)
        if blk is None or self._is_xref(blk):
            self._nested[raw_name] = c
            return c
        for e in blk.query("INSERT"):
            if not self.budget.tick():
                break
            k = max(1, int(e.mcount or 1))
            child = str(e.dxf.name)
            c[self.eff(child)[0]] += k
            for nm, v in self.nested(child, (*stack, raw_name)).items():
                c[nm] += v * k
        self._nested[raw_name] = c
        return c

    def _is_xref(self, blk: Any) -> bool:
        try:
            if blk.block_record.is_xref:
                nm = _one_line(_clean(blk.name), 40)
                if nm not in self.xrefs:
                    self.xrefs.append(nm)
                return True
        except Exception:  # noqa: BLE001
            pass
        return False

    # ── 块的外框（块坐标·只看几何·不量文字）──
    def block_ext(self, raw_name: str) -> _Box | None:
        if raw_name in self._bext:
            return self._bext[raw_name]
        box = None
        blk = self.doc.blocks.get(raw_name)
        if blk is not None and not self._is_xref(blk) and len(blk) <= 20000:
            xs: list[float] = []
            ys: list[float] = []
            for e in blk:
                for x, y in _geom_points(e):
                    xs.append(x)
                    ys.append(y)
            if xs:
                box = _Box(min(xs), min(ys), max(xs), max(ys), "block")
        self._bext[raw_name] = box
        return box

    def is_frame_block(self, raw_name: str) -> bool:
        """块像不像图框：名字像（图框/TK/frame…），或块里有一个占块外框九成以上的矩形。"""
        if raw_name in self._frame_blk:
            return self._frame_blk[raw_name]
        ok = bool(_FRAME_NAME.search(self.eff(raw_name)[0]))
        if not ok:
            ext = self.block_ext(raw_name)
            blk = self.doc.blocks.get(raw_name)
            if ext is not None and blk is not None and ext.area > 0 and len(blk) <= 20000:
                hs: list[tuple[float, float, float]] = []
                vs: list[tuple[float, float, float]] = []
                rects = _collect_rects(blk, hs, vs)
                rects += _rects_from_lines(hs, vs, 0.003 * max(ext.w, ext.h), 0.5 * min(ext.w, ext.h))
                ok = any(r.area >= 0.9 * ext.area for r in rects)
        self._frame_blk[raw_name] = ok
        return ok

    def insert_box(self, e: Any) -> _Box | None:
        ext = self.block_ext(str(e.dxf.name))
        if ext is None:
            return None
        try:
            m = e.matrix44()
            pts = list(m.transform_vertices([(ext.x0, ext.y0, 0), (ext.x1, ext.y0, 0), (ext.x1, ext.y1, 0),
                                             (ext.x0, ext.y1, 0)]))
        except Exception:  # noqa: BLE001
            return None
        xs, ys = [p.x for p in pts], [p.y for p in pts]
        return _Box(min(xs), min(ys), max(xs), max(ys), "insert")

    # ── 一个空间（模型空间 / 某个布局）──
    def scan_space(self, layout: Any, *, frames: bool) -> dict[str, Any]:
        inserts: list[dict[str, Any]] = []
        texts: list[dict[str, Any]] = []
        hs: list[tuple[float, float, float]] = []
        vs: list[tuple[float, float, float]] = []
        rects: list[_Box] = []
        pts_x: list[float] = []
        pts_y: list[float] = []
        vps: list[Any] = []
        for e in layout:
            if not self.budget.tick():
                break
            t = e.dxftype()
            try:
                lyr = str(e.dxf.get("layer", "0") or "0").lower()
                if t == "VIEWPORT":
                    vps.append(e)
                elif t == "INSERT":
                    raw = str(e.dxf.name)
                    name, how = self.eff(raw)
                    ins = e.dxf.insert
                    attrs = []
                    for a in e.attribs:
                        tag = _one_line(_clean(a.dxf.get("tag", "")), 30)
                        val = _clean(a.dxf.get("text", ""), 120)
                        attrs.append((tag, val))
                        if val:
                            ap = a.dxf.get("insert")
                            texts.append({"t": val, "x": float(ap.x) if ap else float(ins.x),
                                          "y": float(ap.y) if ap else float(ins.y),
                                          "h": float(a.dxf.get("height", 0) or 0), "attr": tag, "code": False,
                                          "layer": str(a.dxf.get("layer", lyr) or lyr).lower(),
                                          "hidden": bool(getattr(a, "is_invisible", False))})
                    blk = self.doc.blocks.get(raw)
                    if blk is not None:
                        self._is_xref(blk)
                    inserts.append({"raw": raw, "name": name, "how": how, "x": float(ins.x), "y": float(ins.y),
                                    "k": max(1, int(e.mcount or 1)), "attrs": attrs, "e": e, "layer": lyr})
                    pts_x.append(float(ins.x))
                    pts_y.append(float(ins.y))
                elif t in ("TEXT", "MTEXT"):
                    if t == "TEXT":
                        lines = [_clean(e.dxf.get("text", ""))]
                        h = float(e.dxf.get("height", 0) or 0)
                    else:
                        lines = [_clean(x) for x in e.plain_text(split=True)]
                        h = float(e.dxf.get("char_height", 0) or 0)
                    p = e.dxf.insert
                    for i, ln in enumerate(x for x in lines if x):
                        texts.append({"t": ln, "x": float(p.x), "y": float(p.y) - i * h * 1.5, "h": h,
                                      "attr": "", "code": is_code(ln), "layer": lyr})
                    pts_x.append(float(p.x))
                    pts_y.append(float(p.y))
                elif frames and t in ("LWPOLYLINE", "POLYLINE", "LINE"):
                    for x, y in _geom_points(e):
                        pts_x.append(x)
                        pts_y.append(y)
                    r = _rect_of(e, hs, vs)
                    if r is not None:
                        rects.append(r)
            except Exception:  # noqa: BLE001 单个坏对象跳过，不废整张图
                continue
        return {"inserts": inserts, "texts": texts, "hs": hs, "vs": vs, "rects": rects,
                "px": pts_x, "py": pts_y, "vps": vps}

    # ── 计数 ──
    def count_blocks(self, inserts: list[dict[str, Any]]) -> tuple[Counter[str], Counter[str], dict[str, str]]:
        direct: Counter[str] = Counter()
        total: Counter[str] = Counter()
        how: dict[str, str] = {}
        for it in inserts:
            direct[it["name"]] += it["k"]
            total[it["name"]] += it["k"]
            if it["how"]:
                how[it["name"]] = "dyn" if it["how"] == "dyn" or how.get(it["name"]) == "dyn" else it["how"]
            for nm, v in self.nested(it["raw"]).items():
                total[nm] += v * it["k"]
        return direct, total, how

    @staticmethod
    def count_attrs(inserts: list[dict[str, Any]]) -> dict[tuple[str, str], Counter[str]]:
        out: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
        for it in inserts:
            for tag, val in it["attrs"]:
                if val:
                    out[(it["name"], tag)][_one_line(val, 40)] += it["k"]
        return out

    @staticmethod
    def count_labels(texts: list[dict[str, Any]]) -> Counter[str]:
        return Counter(t["t"] for t in texts if t.get("code") and not t.get("legend"))

    def run(self) -> dict[str, Any]:
        doc = self.doc
        out: dict[str, Any] = {"v": VERSION, "format": self.src_kind, "converted": self.src_kind == "dwg"}
        acad = str(doc.dxfversion or "")
        out["dwg_version"] = self.dwg_version
        out["dxf_version"] = acad
        out["release"] = release_of(self.dwg_version or acad)
        try:
            out["units"] = UNITS.get(int(doc.header.get("$INSUNITS", 0) or 0), "")
        except Exception:  # noqa: BLE001
            out["units"] = ""
        out["layers"] = len(doc.layers)
        names = list(doc.layouts.names_in_taborder())
        out["layouts"] = [_one_line(_clean(n), 40) for n in names][:MAX_LAYOUTS + 1]
        fixes = len(getattr(self.auditor, "fixes", []) or [])
        errs = len(getattr(self.auditor, "errors", []) or [])
        out["repaired"] = fixes + errs

        msp = doc.modelspace()
        ms = self.scan_space(msp, frames=True)
        self.known_codes = {it["name"] for it in ms["inserts"]} | {t["t"] for t in ms["texts"] if t.get("code")} | {
            v for it in ms["inserts"] for _t, v in it["attrs"]}
        sheets, outside = self.partition(ms)
        legend, samples = self.find_legend(ms, sheets)
        out["model"] = self.space_summary(ms, legend_samples=samples)
        out["sheets"] = [self.sheet_summary(ms, s, i, samples) for i, s in enumerate(sheets)]
        if sheets:
            out["outside"] = self.sheet_summary(ms, None, -1, samples, only=outside)
        hidden = self.hidden_layers()
        pls: list[dict[str, Any]] = []
        views: list[dict[str, Any]] = []
        for nm in names:
            if nm.lower() == "model" or len(pls) >= MAX_LAYOUTS:
                continue
            try:
                lay = doc.layouts.get(nm)
            except Exception:  # noqa: BLE001
                continue
            sp = self.scan_space(lay, frames=False)
            sm = self.space_summary(sp, legend_samples=set())
            lname = _one_line(_clean(nm), 40)
            if sm["blocks"] or sm["labels"]:
                sm["name"] = lname
                pls.append(sm)
            if len(views) < MAX_SHEETS:
                views += self.views_of(lname, sp, ms, hidden)[:MAX_SHEETS - len(views)]
            pleg, _ps = self.find_legend(sp, [])
            for row in pleg:
                if all(r["code"] != row["code"] for r in legend):
                    legend.append(row)
        out["legend"] = legend[:TOP_N]
        out["paper"] = pls
        out["views"] = views
        out["near"] = self.nearest_blocks(ms)
        # 图上已有的尺寸标注与闭合区域面积（纯几何计算·模块里不 import ezdxf）
        try:
            from poc_pharma.shared import cad_measure
            ext = 0.0
            if ms["px"] and ms["py"]:
                ext = (max(ms["px"]) - min(ms["px"])) * (max(ms["py"]) - min(ms["py"]))
            out["measure"] = cad_measure.measure(msp, ms["texts"], int(doc.header.get("$INSUNITS", 0) or 0), extent=ext)
        except Exception as exc:  # noqa: BLE001 尺寸面积读不出不影响计数
            self.notes.append(f"尺寸与面积没读出来（{type(exc).__name__}）")
        out["hidden_layers"] = len(hidden)
        out["xrefs"] = self.xrefs[:20]
        out["truncated"] = self.budget.hit
        out["entities"] = self.budget.n
        out["notes"] = self.notes[:10]
        return out

    def space_summary(self, sp: dict[str, Any], *, legend_samples: set[int]) -> dict[str, Any]:
        ins = sp["inserts"]
        direct, total, how = self.count_blocks(ins)
        in_legend: Counter[str] = Counter()
        for i in legend_samples:
            in_legend[ins[i]["name"]] += ins[i]["k"]
        blocks = []
        # 直接画在图上的排前面（按个数），只在别的图块里面套着的排后面
        for nm, c in sorted(total.items(), key=lambda kv: (-direct.get(kv[0], 0), -kv[1], kv[0])):
            row: dict[str, Any] = {"name": _one_line(_clean(nm), 40), "count": direct.get(nm, 0), "nested": c}
            if how.get(nm):
                row["how"] = how[nm]
            if in_legend.get(nm):
                row["legend"] = in_legend[nm]
            blocks.append(row)
        anon = sum(r["count"] for r in blocks if r.get("how") == "anon")
        attrs = self.count_attrs(ins)
        arows = []
        for (blk, tag), vals in sorted(attrs.items(), key=lambda kv: -sum(kv[1].values()))[:20]:
            arows.append({"block": _one_line(_clean(blk), 40), "tag": tag,
                          "values": [[v, n] for v, n in vals.most_common(30)], "distinct": len(vals)})
        labels = self.count_labels(sp["texts"])
        return {"blocks": blocks[:TOP_N], "blocks_more": max(0, len(blocks) - TOP_N),
                "inserts": sum(direct.values()), "anon_unresolved": anon, "attrs": arows,
                "labels": [[k, v] for k, v in labels.most_common(TOP_N)], "labels_more": max(0, len(labels) - TOP_N),
                "texts": len(sp["texts"])}

    def sheet_summary(self, ms: dict[str, Any], sheet: dict[str, Any] | None, idx: int, samples: set[int],
                      only: dict[str, list[int]] | None = None) -> dict[str, Any]:
        if sheet is not None:
            ii, tt = sheet["inserts"], sheet["texts"]
        else:
            ii, tt = (only or {}).get("inserts", []), (only or {}).get("texts", [])
        sub_ins = [ms["inserts"][i] for i in ii if i not in samples]
        sub_txt = [ms["texts"][i] for i in tt]
        sp = {"inserts": sub_ins, "texts": sub_txt}
        sm = self.space_summary(sp, legend_samples=set())
        leg: Counter[str] = Counter()
        for i in ii:
            if i in samples:
                leg[ms["inserts"][i]["name"]] += ms["inserts"][i]["k"]
        if leg:
            sm["legend_samples"] = [[_one_line(_clean(k), 40), v] for k, v in leg.most_common(TOP_N)]
        if sheet is not None:
            sm["title"] = sheet.get("title", "")
            sm["box"] = sheet["box"].as_list()
            sm["frame"] = sheet["box"].src
        return sm

    # ── 分图（图框 + 图名）──
    def partition(self, ms: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, list[int]]]:
        px, py = ms["px"], ms["py"]
        none: dict[str, list[int]] = {"inserts": list(range(len(ms["inserts"]))), "texts": list(range(len(ms["texts"])))}
        if len(px) < 4:
            return [], none
        sx, sy = sorted(px), sorted(py)

        def q(a: list[float], f: float) -> float:
            return a[min(len(a) - 1, max(0, int(f * (len(a) - 1))))]
        rx0, rx1, ry0, ry1 = q(sx, 0.01), q(sx, 0.99), q(sy, 0.01), q(sy, 0.99)
        rw, rh = max(rx1 - rx0, 1e-9), max(ry1 - ry0, 1e-9)
        min_area = 0.002 * rw * rh
        min_side = 0.03 * min(rw, rh)
        tol = 0.002 * max(rw, rh)
        cands: list[_Box] = [r for r in ms["rects"] if r.area >= min_area and min(r.w, r.h) >= min_side]
        cands += [r for r in _rects_from_lines(ms["hs"], ms["vs"], tol, min_side) if r.area >= min_area]
        for it in ms["inserts"]:
            if not self.budget.tick(0):
                break
            b = self.insert_box(it["e"])
            if b is None or b.area < min_area or min(b.w, b.h) < min_side:
                continue
            if self.is_frame_block(it["raw"]):
                b.src, b.named = "insert", True
                cands.append(b)
        uniq: list[_Box] = []
        # 只看最大的几百个候选（恶意图纸画几十万个矩形也不会让包含关系判断平方爆炸）
        cands = sorted(cands, key=lambda b: (not b.named, -b.area))[:MAX_FRAME_CANDS]
        for c in cands:
            if not any(u.same(c, tol * 2) for u in uniq):
                uniq.append(c)
        if not uniq:
            return [], none
        titles = [i for i, t in enumerate(ms["texts"]) if not t.get("hidden") and _title_like(t["t"])]
        uniq.sort(key=lambda b: -b.area)
        parent: list[int] = [-1] * len(uniq)
        for i, b in enumerate(uniq):
            best = -1
            for j in range(i):
                if uniq[j].area > b.area * 1.02 and uniq[j].contains(b, tol) and (
                        best < 0 or uniq[j].area < uniq[best].area):
                    best = j
            parent[i] = best
        kids: dict[int, list[int]] = defaultdict(list)
        for i, p in enumerate(parent):
            kids[p].append(i)
        titled = {i: [k for k in titles if b.has(ms["texts"][k]["x"], ms["texts"][k]["y"])] for i, b in enumerate(uniq)}

        def sheets_of(i: int, depth: int = 0) -> list[int]:
            if depth > 20:
                return []
            subs: list[int] = []
            for k in kids.get(i, []):
                for s in sheets_of(k, depth + 1):
                    if all(uniq[s].overlap(uniq[o]) < 0.2 * min(uniq[s].area, uniq[o].area) for o in subs):
                        subs.append(s)
            if len(subs) >= 2 and sum(uniq[s].area for s in subs) >= 0.5 * uniq[i].area:
                return subs
            if titled[i] or uniq[i].named:
                return [i]
            return subs
        picked: list[int] = []
        for r in kids.get(-1, []):
            for s in sheets_of(r):
                if all(uniq[s].overlap(uniq[o]) < 0.2 * min(uniq[s].area, uniq[o].area) for o in picked):
                    picked.append(s)
        picked = [s for s in picked if titled[s] or uniq[s].named][:MAX_SHEETS]
        if not picked:
            self.notes.append("没找到图框（或图框里没有图名），按全图统计")
            return [], none
        picked.sort(key=lambda s: (-uniq[s].y1, uniq[s].x0))       # 从上到下、从左到右
        sheets: list[dict[str, Any]] = [{"box": uniq[s], "inserts": [], "texts": [], "cands": titled[s]}
                                        for s in picked]

        def which(x: float, y: float) -> int:
            best, area = -1, 0.0
            for k, sh in enumerate(sheets):
                b = sh["box"]
                if b.has(x, y, tol) and (best < 0 or b.area < area):
                    best, area = k, b.area
            return best
        outside: dict[str, list[int]] = {"inserts": [], "texts": []}
        for i, it in enumerate(ms["inserts"]):
            k = which(it["x"], it["y"])
            (sheets[k]["inserts"] if k >= 0 else outside["inserts"]).append(i)
        for i, t in enumerate(ms["texts"]):
            k = which(t["x"], t["y"])
            (sheets[k]["texts"] if k >= 0 else outside["texts"]).append(i)
        self._pick_titles(ms, sheets)
        return sheets, outside

    def _pick_titles(self, ms: dict[str, Any], sheets: list[dict[str, Any]]) -> None:
        seen: Counter[str] = Counter()
        for sh in sheets:
            for t in {_title_text(ms["texts"][k]["t"]) for k in sh["cands"]}:
                seen[t] += 1
        for sh in sheets:
            b: _Box = sh["box"]
            cands = sh["cands"]
            if not cands:
                sh["title"] = ""
                continue
            hmax = max((ms["texts"][k]["h"] for k in cands), default=0) or 1.0
            best, best_s = "", -1e9
            for k in cands:
                t = ms["texts"][k]
                title = _title_text(t["t"])
                s = 3.0 * (t["h"] / hmax)
                if t["y"] <= b.y0 + 0.3 * b.h:
                    s += 1.0
                if _TITLE_TAIL.search(title):
                    s += 1.5
                if t.get("attr") and _TITLE_TAGS.search(t["attr"]):
                    s += 1.0
                if len(sheets) > 1 and seen[title] > 1:
                    s -= 2.5                 # 每张图都写着的（项目名 / 图集名）不当图名
                if s > best_s:
                    best, best_s = title, s
            sh["title"] = best

    # ── 布局视口（同一份模型内容 + 各视口冻结不同图层 = 不同的图）──
    def hidden_layers(self) -> set[str]:
        """全局关闭 / 冻结的图层（小写名）——哪个视口里都看不见。"""
        out: set[str] = set()
        for ly in self.doc.layers:
            with contextlib.suppress(Exception):
                if ly.is_off() or ly.is_frozen():
                    out.add(str(ly.dxf.name).lower())
        return out

    def views_of(self, layout_name: str, sp: dict[str, Any], ms: dict[str, Any],
                 hidden: set[str]) -> list[dict[str, Any]]:
        """布局里的每个视口 → 一张图：图名取图纸空间里离这个视口最近的「像图名」的文字；
        计数 = 模型空间里落在视口显示范围内、且图层没被这个视口（或全局）冻结 / 关闭的图块与文字。"""
        vps = []
        for v in sp.get("vps") or []:
            try:
                if int(v.dxf.get("id", 0) or 0) == 1 or int(v.dxf.get("status", 1) or 0) == 0:
                    continue                      # 1 号是布局本身的那个；0 = 视口关着
                vh, pw, ph = float(v.dxf.view_height), float(v.dxf.width), float(v.dxf.height)
                if vh <= 0 or pw <= 0 or ph <= 0:
                    continue
                c, d = v.dxf.center, v.dxf.get("view_direction_vector")
                note = ""
                if d is not None and (abs(float(d.x)) > 1e-6 or abs(float(d.y)) > 1e-6):
                    note = "3d"                   # 三维视角：显示范围算不准，只数不分
                if abs(float(v.dxf.get("view_twist_angle", 0) or 0)) > 1e-6:
                    note = note or "twist"               # 扭转视图：按扭转角换算，边缘处可能有出入
                if str(v.dxf.get("clipping_boundary_handle", "0") or "0") not in ("0", ""):
                    note = note or "clip"
                vps.append({"e": v, "paper": _Box(float(c.x) - pw / 2, float(c.y) - ph / 2,
                                                  float(c.x) + pw / 2, float(c.y) + ph / 2, "viewport"),
                            "vh": vh, "vw": vh * pw / ph, "note": note,
                            "frozen": {str(x).lower() for x in (v.frozen_layers or [])}})
            except Exception:  # noqa: BLE001
                continue
        if not vps:
            return []
        cand = [t for t in sp["texts"] if not t.get("hidden") and _title_like(t["t"])]
        owner: dict[int, list[tuple[float, dict[str, Any]]]] = defaultdict(list)
        for t in cand:
            best, bd = -1, 0.0
            for i, vp in enumerate(vps):
                b = vp["paper"]
                dx = max(b.x0 - t["x"], 0.0, t["x"] - b.x1)
                dy = max(b.y0 - t["y"], 0.0, t["y"] - b.y1)
                dist = (dx * dx + dy * dy) ** 0.5
                if dist <= 0.3 * b.h and (best < 0 or dist < bd):
                    best, bd = i, dist
            if best >= 0:
                owner[best].append((bd, t))
        seen: Counter[str] = Counter()
        for i in owner:
            for tt in {_title_text(t["t"]) for _d, t in owner[i]}:
                seen[tt] += 1
        out: list[dict[str, Any]] = []
        order = sorted(range(len(vps)), key=lambda i: (-round(vps[i]["paper"].y1 / max(vps[i]["paper"].h * 0.5, 1e-9)),
                                                      vps[i]["paper"].x0))
        for n, i in enumerate(order[:MAX_SHEETS], 1):
            vp = vps[i]
            title = ""
            if owner.get(i):
                hmax = max(t["h"] for _d, t in owner[i]) or 1.0
                best_s = -1e9
                for dist, t in owner[i]:
                    tt = _title_text(t["t"])
                    sc = 3.0 * t["h"] / hmax - dist / max(vp["paper"].h, 1e-9) + (
                        1.5 if _TITLE_TAIL.search(tt) else 0.0) - (4.0 if len(vps) > 2 and seen[tt] > 2 else 0.0)
                    if sc > best_s:
                        title, best_s = tt, sc
            ins_i, txt_i = self._in_view(vp, ms, hidden)
            sub = {"inserts": [ms["inserts"][k] for k in ins_i], "texts": [ms["texts"][k] for k in txt_i]}
            sm = self.space_summary(sub, legend_samples=set())
            sm.update({"layout": layout_name, "index": n, "title": title, "frozen": len(vp["frozen"])})
            if vp["note"]:
                sm["approx"] = vp["note"]
            out.append(sm)
        return out

    @staticmethod
    def _in_view(vp: dict[str, Any], ms: dict[str, Any], hidden: set[str]) -> tuple[list[int], list[int]]:
        import math
        e = vp["e"]
        c = e.dxf.view_center_point
        tg = e.dxf.get("view_target_point")
        tx, ty = (float(tg.x), float(tg.y)) if tg is not None else (0.0, 0.0)
        tw = math.radians(float(e.dxf.get("view_twist_angle", 0) or 0))
        ca, sa = math.cos(-tw), math.sin(-tw)
        hw, hh = vp["vw"] / 2, vp["vh"] / 2
        cx, cy = float(c.x), float(c.y)
        frozen = vp["frozen"] | hidden

        def inside(x: float, y: float) -> bool:
            dx, dy = x - tx, y - ty                       # 世界坐标 → 视口的显示坐标（目标点为原点·扭转角转回来）
            u, w = dx * ca - dy * sa, dx * sa + dy * ca
            return bool(abs(u - cx) <= hw and abs(w - cy) <= hh)
        ins = [k for k, it in enumerate(ms["inserts"]) if it.get("layer") not in frozen and inside(it["x"], it["y"])]
        txt = [k for k, t in enumerate(ms["texts"]) if t.get("layer") not in frozen and inside(t["x"], t["y"])]
        return ins, txt

    # ── 编号文字旁边最近的图块（帮着判断「R1 标的是哪种灯」·只作参考）──
    def nearest_blocks(self, ms: dict[str, Any], top: int = 20) -> list[dict[str, Any]]:
        labels = [t for t in ms["texts"] if t.get("code")]
        if not labels or not ms["inserts"]:
            return []
        codes = [c for c, _n in Counter(t["t"] for t in labels).most_common(top)]
        hs = sorted(t["h"] for t in labels if t["h"] > 0)
        cell = max((hs[len(hs) // 2] if hs else 1.0) * 6, 1e-6)
        grid: dict[tuple[int, int], list[int]] = defaultdict(list)
        for k, it in enumerate(ms["inserts"]):
            grid[(int(it["x"] // cell), int(it["y"] // cell))].append(k)
        out = []
        for code in codes:
            near: Counter[str] = Counter()
            n = 0
            for t in labels:
                if t["t"] != code:
                    continue
                n += 1
                gx, gy = int(t["x"] // cell), int(t["y"] // cell)
                best, bd = -1, cell * cell
                for ix in (gx - 1, gx, gx + 1):
                    for iy in (gy - 1, gy, gy + 1):
                        for k in grid.get((ix, iy), ()):
                            it = ms["inserts"][k]
                            d = (it["x"] - t["x"]) ** 2 + (it["y"] - t["y"]) ** 2
                            if d < bd and it["name"] != code:
                                best, bd = k, d
                if best >= 0:
                    near[ms["inserts"][best]["name"]] += 1
            if near:
                nm, c = near.most_common(1)[0]
                out.append({"code": code, "labels": n, "block": _one_line(_clean(nm), 40), "near": c})
        return out

    # ── 图例 ──
    def find_legend(self, ms: dict[str, Any], sheets: list[dict[str, Any]]) -> tuple[list[dict[str, str]], set[int]]:
        texts, inserts = ms["texts"], ms["inserts"]
        heads = [i for i, t in enumerate(texts) if _LEGEND_HEAD.match(t["t"].replace(" ", ""))
                 or _LEGEND_HEAD.match(t["t"])]
        mapping: dict[str, str] = {}
        samples: set[int] = set()
        if not heads:
            return [], samples
        known = {it["name"] for it in inserts} | {v for it in inserts for _t, v in it["attrs"]} | \
                {t["t"] for t in texts if t.get("code")} | self.known_codes
        for hi in heads[:10]:
            h = texts[hi]
            hh = h["h"] or 1.0
            region = _Box(h["x"] - 20 * hh, h["y"] - 80 * hh, h["x"] + 80 * hh, h["y"] + 2 * hh)
            sheet_box = next((s["box"] for s in sheets if s["box"].has(h["x"], h["y"])), None)
            rows_t = [i for i, t in enumerate(texts) if i != hi and region.has(t["x"], t["y"])
                      and t["y"] < h["y"] - 0.2 * hh and (sheet_box is None or sheet_box.has(t["x"], t["y"]))]
            if not rows_t:
                continue
            rows_t.sort(key=lambda i: -texts[i]["y"])
            med = sorted(texts[i]["h"] for i in rows_t)[len(rows_t) // 2] or hh
            rows: list[list[int]] = []
            last_y = h["y"]
            for i in rows_t:
                y = texts[i]["y"]
                if rows and abs(texts[rows[-1][0]]["y"] - y) <= 0.6 * med:
                    rows[-1].append(i)
                    continue
                if last_y - y > 6 * med:
                    break
                rows.append([i])
                last_y = y
            xs = [texts[i]["x"] for r in rows for i in r]
            if not xs:
                continue
            lx0, lx1 = min(xs) - 15 * med, max(xs) + 2 * med
            ys = [texts[i]["y"] for r in rows for i in r]
            band = max(med, 0.5 * hh) * 1.2
            near_ins = [j for j, it in enumerate(inserts)          # 先圈出图例区附近的图块，别每一行都扫一遍全图
                        if lx0 <= it["x"] <= lx1 and min(ys) - band <= it["y"] <= max(ys) + band]
            for r in rows:
                r.sort(key=lambda i: texts[i]["x"])
                code, desc = "", []
                for i in r:
                    s = texts[i]["t"]
                    first = s.split(" ", 1)
                    if not code and is_code(s):
                        code = s
                        texts[i]["legend"] = True
                    elif not code and len(first) == 2 and is_code(first[0]):
                        code, rest = first[0], first[1]
                        desc.append(rest)
                        texts[i]["legend"] = True
                    elif not re.fullmatch(r"[\d.\s]+", s):
                        desc.append(s)
                ry = sum(texts[i]["y"] for i in r) / len(r)
                for j in near_ins:
                    it = inserts[j]
                    if abs(it["y"] - ry) <= band:
                        samples.add(j)
                        if not code and is_code(it["name"]):
                            code = it["name"]
                d = _one_line(" ".join(desc), 60)
                if code and d and code in known and code not in mapping:
                    mapping[code] = d
        return [{"code": k, "desc": v} for k, v in list(mapping.items())[:TOP_N]], samples


def _geom_points(e: Any) -> list[tuple[float, float]]:
    """几何对象的控制点（算外框用·不量文字·不展开嵌套块）。"""
    t = e.dxftype()
    try:
        if t == "LINE":
            return [(float(e.dxf.start.x), float(e.dxf.start.y)), (float(e.dxf.end.x), float(e.dxf.end.y))]
        if t == "LWPOLYLINE":
            return [(float(p[0]), float(p[1])) for p in e.get_points("xy")]
        if t == "POLYLINE":
            return [(float(v.dxf.location.x), float(v.dxf.location.y)) for v in e.vertices]
        if t in ("CIRCLE", "ARC"):
            c, r = e.dxf.center, float(e.dxf.radius)
            return [(float(c.x) - r, float(c.y) - r), (float(c.x) + r, float(c.y) + r)]
        if t in ("TEXT", "MTEXT", "INSERT", "POINT"):
            p = e.dxf.insert if t != "POINT" else e.dxf.location
            return [(float(p.x), float(p.y))]
    except Exception:  # noqa: BLE001
        return []
    return []


def _rect_of(e: Any, hs: list[tuple[float, float, float]], vs: list[tuple[float, float, float]]) -> _Box | None:
    t = e.dxftype()
    if t == "LWPOLYLINE":
        return _rect_from_pts([(float(p[0]), float(p[1])) for p in e.get_points("xy")], bool(e.closed))
    if t == "POLYLINE":
        if not e.is_2d_polyline:
            return None
        return _rect_from_pts([(float(v.dxf.location.x), float(v.dxf.location.y)) for v in e.vertices],
                              bool(e.is_closed))
    if t == "LINE":
        (x0, y0), (x1, y1) = _geom_points(e)
        length = max(abs(x1 - x0), abs(y1 - y0))
        if length <= 0:
            return None
        if abs(y1 - y0) <= 0.002 * length:
            hs.append(((y0 + y1) / 2, min(x0, x1), max(x0, x1)))
        elif abs(x1 - x0) <= 0.002 * length:
            vs.append(((x0 + x1) / 2, min(y0, y1), max(y0, y1)))
    return None


def _collect_rects(entities: Any, hs: list[tuple[float, float, float]],
                   vs: list[tuple[float, float, float]]) -> list[_Box]:
    out: list[_Box] = []
    for e in entities:
        if e.dxftype() in ("LWPOLYLINE", "POLYLINE", "LINE"):
            with contextlib.suppress(Exception):
                r = _rect_of(e, hs, vs)
                if r is not None:
                    out.append(r)
    return out


if __name__ == "__main__":
    from poc_pharma.shared import eng_runner
    sys.exit(eng_runner.child_main(sys.argv[1:], process_file))
