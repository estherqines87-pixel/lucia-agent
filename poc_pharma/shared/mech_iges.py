"""IGES 三维模型（.igs / .iges·固定 80 列 ASCII 格式）解析器——工程文件读取框架·硬件类（只用标准库）。

**只在识别隔离容器 kbvision 里、由 eng_runner 起的一次性子进程里跑**。主服务从不 import 本模块。
- 全局段：来源软件、文件名、单位（单位标志 + 单位名）、模型比例；
- 目录段：每个实体的类型、参数位置、变换矩阵、状态（隐藏 / 从属 / 用途：几何 / 注释 / 参数空间曲线…）→ 按实体类型统计个数；
- 近似外形尺寸（**约**）：只用几何实体里的**曲线和点**（直线 110、圆弧 100 按真实弧段外扩、复制数据 106、样条曲线 126
  按控制点、点 116），套上各自的变换矩阵 124；参数空间里的曲线（用途 05·二维的 u-v 坐标）、注释与隐藏实体不算；
  曲面在边界曲线之外鼓出的部分算不进去；整份文件只有曲面没有曲线时，按曲面控制点估算并注明「可能偏大」；
  用了子图实例（308 / 408）的没展开，摘要里注明。
"""
from __future__ import annotations

import math
import re
import sys
from collections import Counter
from typing import Any

from poc_pharma.shared import eng_files as ef
from poc_pharma.shared.eng_files import fail
from poc_pharma.shared.mech_step import IDENT, Box3, Mat, apply, mul

VERSION = 1
TOP_N = ef.TOP_N
MAX_ENTITIES = 3_000_000

ENTITY_NAMES = {
    100: "圆弧", 102: "组合曲线", 104: "二次曲线弧", 106: "复制数据（点列 / 折线）", 108: "平面", 110: "直线", 112: "参数样条曲线",
    114: "参数样条曲面", 116: "点", 118: "直纹面", 120: "回转面", 122: "列表柱面", 123: "方向", 124: "变换矩阵",
    126: "B 样条曲线", 128: "B 样条曲面", 130: "偏置曲线", 140: "偏置曲面", 141: "边界", 142: "面上曲线", 143: "有界曲面",
    144: "裁剪曲面", 154: "圆柱体", 158: "球体", 186: "流形实体（B-rep）", 190: "平面（参数）", 192: "圆柱面",
    194: "圆锥面", 196: "球面", 198: "环面", 202: "角度标注", 206: "直径标注", 210: "通用标签", 212: "通用注释",
    214: "引线", 216: "线性标注", 222: "半径标注", 228: "通用符号", 230: "剖面区域", 308: "子图定义", 314: "颜色",
    402: "关联实例", 404: "图纸", 406: "属性", 408: "子图实例", 410: "视图", 502: "顶点表", 504: "边表", 508: "环",
    510: "面", 514: "壳",
}
_UNITS = {1: (25.4, "英寸"), 2: (1.0, "毫米"), 4: (304.8, "英尺"), 5: (1609344.0, "英里"), 6: (1000.0, "米"),
          7: (1e6, "千米"), 8: (0.0254, "密耳"), 9: (0.001, "微米"), 10: (10.0, "厘米"), 11: (2.54e-5, "微英寸")}
_UNIT_NAMES = {"IN": 1, "INCH": 1, "MM": 2, "FT": 4, "MI": 5, "M": 6, "KM": 7, "MIL": 8, "UM": 9, "CM": 10, "UIN": 11}


def records(raw: bytes) -> list[str]:
    text = raw.decode("latin-1")
    if "\n" not in text[:90] and len(text) >= 160:          # 有的文件 80 列记录首尾相接、没有换行
        return [text[i:i + 80] for i in range(0, len(text), 80)]
    return [ln.rstrip("\r") for ln in text.split("\n")]


def split_params(s: str, pd: str = ",", rd: str = ";") -> list[str]:
    """自由格式参数串 → 参数列表（认 nH 霍尔瑞斯字符串，里面的分隔符不算）。遇到记录分隔符结束。"""
    out: list[str] = []
    i, n = 0, len(s)
    cur = ""
    while i < n:
        c = s[i]
        if c == pd:
            out.append(cur.strip())
            cur = ""
            i += 1
            continue
        if c == rd:
            out.append(cur.strip())
            return out
        if c.isdigit() and not cur.strip():
            m = re.match(r"(\d+)H", s[i:])
            if m:
                ln = int(m.group(1))
                start = i + len(m.group(0))
                out.append(s[start:start + ln])
                i = start + ln
                while i < n and s[i] not in (pd, rd):
                    i += 1
                if i < n and s[i] == rd:
                    return out
                i += 1
                cur = ""
                continue
        cur += c
        i += 1
    if cur.strip():
        out.append(cur.strip())
    return out


def _f(v: str, d: float = 0.0) -> float:
    try:
        return float(v.replace("D", "E").replace("d", "e")) if v else d
    except ValueError:
        return d


def _i(v: str, d: int = 0) -> int:
    try:
        return int(float(v)) if v.strip() else d
    except ValueError:
        return d


class IgesFile:
    def __init__(self, raw: bytes) -> None:
        recs = records(raw)
        sec: dict[str, list[str]] = {"S": [], "G": [], "D": [], "P": [], "T": []}
        for r in recs:
            if len(r) >= 73 and r[72] in sec:
                sec[r[72]].append(r)
        self.ok = bool(sec["D"])
        g = "".join(r[:72] for r in sec["G"])
        pd, rd = ",", ";"
        m = re.match(r"\s*1H(.)", g)
        if m:
            pd = m.group(1)
            m2 = re.match(r"\s*1H.\s*" + re.escape(pd) + r"\s*1H(.)", g)
            if m2:
                rd = m2.group(1)
        elif g.strip().startswith(","):
            pass
        self.pd, self.rd = pd, rd
        self.glob = split_params(g, pd, rd)
        self.de: dict[int, dict[str, Any]] = {}
        drs = sec["D"]
        for k in range(0, len(drs) - 1, 2):
            a, b = drs[k], drs[k + 1]
            f1 = [a[i:i + 8] for i in range(0, 72, 8)]
            f2 = [b[i:i + 8] for i in range(0, 72, 8)]
            seq = _i(a[73:80].strip(), 2 * (k // 2) + 1)
            status = f1[8].strip().rjust(8, "0") if f1[8].strip() else "00000000"
            self.de[seq] = {"type": _i(f1[0]), "pdata": _i(f1[1]), "xform": _i(f1[6]), "status": status,
                            "lines": _i(f2[3]), "form": _i(f2[4])}
            if len(self.de) > MAX_ENTITIES:
                break
        self.p_lines: dict[int, str] = {}
        for r in sec["P"]:
            seq = _i(r[73:80].strip())
            if seq:
                self.p_lines[seq] = r[:64]

    def params(self, de_ptr: int) -> list[str]:
        e = self.de.get(de_ptr)
        if not e:
            return []
        s = "".join(self.p_lines.get(e["pdata"] + i, "") for i in range(max(1, e["lines"])))
        return split_params(s, self.pd, self.rd)

    def g(self, i: int) -> str:
        return self.glob[i - 1] if 0 < i <= len(self.glob) else ""


def _matrix(ig: IgesFile, ptr: int, depth: int = 0) -> Mat | None:
    if not ptr or depth > 10:
        return None
    e = ig.de.get(ptr)
    if not e or e["type"] != 124:
        return None
    p = ig.params(ptr)
    if len(p) < 13:
        return None
    v = [_f(x) for x in p[1:13]]
    m: Mat = ((v[0], v[1], v[2], v[3]), (v[4], v[5], v[6], v[7]), (v[8], v[9], v[10], v[11]))
    outer = _matrix(ig, e["xform"], depth + 1)
    return mul(outer, m) if outer else m


def _definition_curves(ig: IgesFile) -> set[int]:
    """只是「定义用」的曲线（参数空间里的 u-v 曲线、回转面的母线与轴线、拉伸面的准线）——它们不是零件的边，
    有的软件还把它们标成普通几何（用途 00），只看状态位会把它们算进尺寸（实测 OpenCascade 输出的 B-rep 里，
    参数曲线坐标是「角度 0~360 × 高度」）。从引用关系里把它们挑出来排除。"""
    out: set[int] = set()
    for ptr, e in ig.de.items():
        t = e["type"]
        if t not in (508, 142, 120, 122, 141):
            continue
        p = [_i(x) for x in ig.params(ptr)]
        try:
            if t == 508:
                n, i = p[1], 2
                for _ in range(n):
                    k = p[i + 4]
                    out.update(p[i + 5 + 2 * j + 1] for j in range(k))
                    i += 5 + 2 * k
            elif t == 142:
                out.add(p[3])
            elif t == 120:
                out.update((p[1], p[2]))
            elif t == 122:
                out.add(p[1])
            elif t == 141:
                n, i = p[4], 5
                for _ in range(n):
                    k = p[i + 2]
                    out.update(p[i + 3:i + 3 + k])
                    i += 3 + k
        except IndexError:
            continue
    out.discard(0)
    return out


def analyze(ig: IgesFile) -> dict[str, Any]:
    types: Counter[int] = Counter(e["type"] for e in ig.de.values())
    skip = _definition_curves(ig)
    flag = _i(ig.g(14), 0)
    uname = ig.g(15).strip().upper()
    if flag == 3 and uname in _UNIT_NAMES:
        flag = _UNIT_NAMES[uname]
    f_mm, unit = _UNITS.get(flag, (1.0, ""))
    scale = _f(ig.g(13), 1.0) or 1.0
    curves = Box3()
    surf = Box3()
    n_curve = n_annot = n_param = 0
    for ptr, e in ig.de.items():
        t = e["type"]
        st = e["status"]
        blank, use = st[0:2], st[4:6]
        if use == "01":
            n_annot += 1
        if use == "05":
            n_param += 1
        if blank == "01" or use != "00" or ptr in skip:
            continue
        if t not in (100, 104, 106, 110, 116, 126, 128, 502):
            continue
        m = _matrix(ig, e["xform"]) or IDENT
        p = ig.params(ptr)
        if not p:
            continue
        try:
            pts: list[tuple[float, float, float]] = []
            tgt = curves
            if t == 110 and len(p) >= 7:
                pts = [(_f(p[1]), _f(p[2]), _f(p[3])), (_f(p[4]), _f(p[5]), _f(p[6]))]
            elif t == 116 and len(p) >= 4:
                pts = [(_f(p[1]), _f(p[2]), _f(p[3]))]
            elif t == 502 and len(p) >= 2:                  # B-rep 顶点表：顶点坐标直接写在表里
                n = _i(p[1])
                vals = [_f(x) for x in p[2:2 + 3 * n]]
                pts = [(vals[i], vals[i + 1], vals[i + 2]) for i in range(0, len(vals) - 2, 3)]
            elif t == 100 and len(p) >= 8:
                # 圆弧在自己的定义平面里（逆时针从起点到终点），套上变换矩阵后按每个坐标方向的真实极值点外扩
                zt, cx, cy, sx, sy, ex, ey = (_f(x) for x in p[1:8])
                r = math.hypot(sx - cx, sy - cy)
                a0 = math.atan2(sy - cy, sx - cx)
                sweep = (math.atan2(ey - cy, ex - cx) - a0) % (2 * math.pi)
                if sweep < 1e-12 or (abs(sx - ex) < 1e-12 and abs(sy - ey) < 1e-12):
                    sweep = 2 * math.pi
                ts = [a0, a0 + sweep]
                for row in m:
                    te = math.atan2(row[1], row[0])
                    for cand in (te, te + math.pi):
                        if (cand - a0) % (2 * math.pi) <= sweep + 1e-12:
                            ts.append(cand)
                pts = [(cx + r * math.cos(tt), cy + r * math.sin(tt), zt) for tt in ts]
            elif t == 104 and len(p) >= 12:
                zt = _f(p[7])
                pts = [(_f(p[8]), _f(p[9]), zt), (_f(p[10]), _f(p[11]), zt)]
            elif t == 106 and len(p) >= 3:
                ip, n = _i(p[1]), _i(p[2])
                if ip == 1 and len(p) >= 4:
                    zt = _f(p[3])
                    vals = [_f(x) for x in p[4:4 + 2 * n]]
                    pts = [(vals[i], vals[i + 1], zt) for i in range(0, len(vals) - 1, 2)]
                elif ip in (2, 3):
                    step = 3 if ip == 2 else 6
                    vals = [_f(x) for x in p[3:3 + step * n]]
                    pts = [(vals[i], vals[i + 1], vals[i + 2]) for i in range(0, len(vals) - 2, step)]
            elif t == 126 and len(p) >= 7:
                k, mdeg = _i(p[1]), _i(p[2])
                nk = k + mdeg + 2
                base = 7 + nk + (k + 1)
                vals = [_f(x) for x in p[base:base + 3 * (k + 1)]]
                pts = [(vals[i], vals[i + 1], vals[i + 2]) for i in range(0, len(vals) - 2, 3)]
            elif t == 128 and len(p) >= 10:
                k1, k2, m1, m2 = (_i(x) for x in p[1:5])
                base = 10 + (k1 + m1 + 2) + (k2 + m2 + 2) + (k1 + 1) * (k2 + 1)
                cnt = (k1 + 1) * (k2 + 1)
                vals = [_f(x) for x in p[base:base + 3 * cnt]]
                pts = [(vals[i], vals[i + 1], vals[i + 2]) for i in range(0, len(vals) - 2, 3)]
                tgt = surf
            if t != 128:
                n_curve += 1
            for q in pts:
                tgt.add(apply(m, q))
        except (IndexError, ValueError):
            continue
    use_box, basis = (curves, "curves") if curves.ok() else ((surf, "surface_cp") if surf.ok() else (None, ""))
    size = None
    if use_box is not None:
        size = [round(v * f_mm / scale, 3) for v in use_box.size()]
        if max(size) <= 0:
            size, basis = None, ""
    top = [[ENTITY_NAMES.get(k, f"类型 {k}"), v, k] for k, v in types.most_common(TOP_N)]
    return {"format": "iges", "origin": ig.g(5)[:80], "preprocessor": ig.g(6)[:80], "file_name": ig.g(4)[:80],
            "unit": unit, "unit_known": bool(unit), "scale": scale, "size": size if unit else None,
            "size_raw": [round(v, 4) for v in use_box.size()] if use_box is not None and use_box.ok() else None,
            "size_basis": basis, "entities": sum(types.values()), "types": top, "types_more": max(0, len(types) - TOP_N),
            "solids": types.get(186, 0), "surfaces": sum(types.get(x, 0) for x in (114, 118, 120, 122, 128, 140, 143, 144,
                                                                                   190, 192, 194, 196, 198, 510)),
            "curves": n_curve, "annotations": n_annot, "param_curves": n_param,
            "subfigures": types.get(408, 0), "truncated": len(ig.de) > MAX_ENTITIES}


def process_file(path: str, name: str = "") -> dict[str, Any]:
    with open(path, "rb") as fh:
        raw = fh.read()
    from poc_pharma.shared import eng_sniff as sn
    if not sn.sniff_iges(raw):
        return fail("not_recognized")
    try:
        ig = IgesFile(raw)
        if not ig.ok:
            return fail("parse_failed")
        s = analyze(ig)
    except MemoryError:
        return fail("too_complex")
    counts = {"entities": s["entities"], "solids": s["solids"], "surfaces": s["surfaces"], "curves": s["curves"]}
    return {"ok": True, "version": VERSION, "summary": s, "counts": counts, "warnings": [], "truncated": s["truncated"]}


def available() -> bool:
    return True


if __name__ == "__main__":
    from poc_pharma.shared import eng_runner
    sys.exit(eng_runner.child_main(sys.argv[1:], process_file))
