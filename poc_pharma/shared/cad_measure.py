"""图纸读尺寸和面积（读取侧·按房间算面积等「另算」的活在计算侧）。

读的是图上**已经有的**：
- **尺寸标注**（DIMENSION）：线性 / 对齐 / 角度 / 直径 / 半径 / 弧长 / 坐标各几处；每处的测量值（图纸单位）+ 改写过的标注文字
  （「<>」= 用测量值）；按值出现次数排（同一个尺寸标了好几处的排前面）。
- **闭合区域的面积**：闭合多段线（含圆弧段·按凸度算弓形面积）/ 圆 / 填充（多段线边界）——面积按图纸单位²，单位是毫米 / 厘米 / 米时
  另给平方米；区域里面有文字（房间名）就带上（取区域里最大的那行非编号文字·按版面推断·要核对）。图框那种占整张图的大矩形不算。
全程只读几何、纯计算（本模块不引用那个图纸库——它只许在 cad_reader 里用·锁；这里收的是 cad_reader 递过来的对象，鸭子类型）。
"""
from __future__ import annotations

import math
from collections import Counter
from typing import Any

MAX_SCAN = 200_000
MAX_DIMS = 60
MAX_AREAS = 60
DIM_TYPES = {0: "线性", 1: "对齐", 2: "角度", 3: "直径", 4: "半径", 5: "角度", 6: "坐标", 8: "弧长"}
# 图纸单位 → 平方米的换算（INSUNITS：4 毫米 / 5 厘米 / 6 米 / 1 英寸 / 2 英尺）
_TO_M2 = {4: 1e-6, 5: 1e-4, 6: 1.0, 1: 0.00064516, 2: 0.09290304}


def bulge_segment_area(p1: tuple[float, float], p2: tuple[float, float], bulge: float) -> float:
    """两点之间按凸度画的圆弧与弦围成的弓形面积（带符号：凸度 > 0 逆时针鼓出 = 正）。凸度 0 → 0。"""
    if not bulge:
        return 0.0
    c = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
    if c <= 0:
        return 0.0
    theta = 4.0 * math.atan(bulge)
    r = c / (2.0 * math.sin(abs(theta) / 2.0))
    seg = r * r / 2.0 * (abs(theta) - math.sin(abs(theta)))
    return seg if bulge > 0 else -seg


def polygon_area(pts: list[tuple[float, float, float]]) -> float:
    """[(x, y, 凸度)] 闭合 → 面积（绝对值）。鞋带公式 + 每段弓形修正。"""
    n = len(pts)
    if n < 2:
        return 0.0
    s = 0.0
    arc = 0.0
    for i in range(n):
        x1, y1, b = pts[i]
        x2, y2, _ = pts[(i + 1) % n]
        s += x1 * y2 - x2 * y1
        arc += bulge_segment_area((x1, y1), (x2, y2), b)
    a = s / 2.0
    # 正凸度 = 从起点到终点逆时针画弧 = 弧在行进方向右侧：逆时针多段线（a > 0·里面在左）是向外鼓、加面积；
    # 顺时针多段线（a < 0·里面在右）是向里凹、减面积——两种情况带符号相加后取绝对值都对
    return abs(a + arc)


def point_in(x: float, y: float, poly: list[tuple[float, float, float]]) -> bool:
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1, _ = poly[i]
        x2, y2, _ = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / ((y2 - y1) or 1e-12) + x1:
            inside = not inside
    return inside


def _closed_paths(e: Any) -> list[list[tuple[float, float, float]]]:
    t = e.dxftype()
    if t == "LWPOLYLINE":
        if not bool(getattr(e, "closed", False)):
            return []
        return [[(float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else 0.0) for p in e.get_points("xyb")]]
    if t == "POLYLINE":
        if not getattr(e, "is_2d_polyline", False) or not getattr(e, "is_closed", False):
            return []
        return [[(float(v.dxf.location.x), float(v.dxf.location.y), float(v.dxf.get("bulge", 0) or 0))
                 for v in e.vertices]]
    if t == "HATCH":
        out = []
        for path in getattr(getattr(e, "paths", None), "paths", None) or []:
            verts = getattr(path, "vertices", None)
            if verts and getattr(path, "is_closed", True):
                out.append([(float(v[0]), float(v[1]), float(v[2]) if len(v) > 2 else 0.0) for v in verts])
        return out
    return []


def _label_inside(poly: list[tuple[float, float, float]], texts: list[dict[str, Any]]) -> str:
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    best: tuple[float, str] | None = None
    for t in texts:
        if t.get("code") or t.get("hidden"):
            continue
        tx, ty = float(t.get("x") or 0), float(t.get("y") or 0)
        if not (x0 <= tx <= x1 and y0 <= ty <= y1) or not point_in(tx, ty, poly):
            continue
        txt = str(t.get("t") or "").strip()
        if not txt or len(txt) > 30 or txt.replace(".", "").replace("㎡", "").replace("m2", "").strip().isdigit():
            continue
        h = float(t.get("h") or 0)
        if best is None or h > best[0]:
            best = (h, txt)
    return best[1] if best else ""


def _round(v: float) -> float:
    return round(v, 3) if abs(v) < 100 else round(v, 1)


def measure(entities: Any, texts: list[dict[str, Any]], unit_code: int = 0, *, extent: float = 0.0) -> dict[str, Any]:
    """模型空间对象 + cad_reader 收好的文字 → {dims: {...}, areas: [...], unit_code, truncated}。坏对象跳过。"""
    dim_rows: list[dict[str, Any]] = []
    types: Counter[str] = Counter()
    polys: list[tuple[float, list[tuple[float, float, float]], str]] = []
    n = 0
    truncated = False
    for e in entities:
        n += 1
        if n > MAX_SCAN:
            truncated = True
            break
        try:
            t = e.dxftype()
            layer = str(e.dxf.get("layer", "0") or "0")
            if t == "DIMENSION":
                dt = int(getattr(e, "dimtype", 0) or 0) & 0x0F
                kind = DIM_TYPES.get(dt, "其它")
                types[kind] += 1
                m = e.get_measurement()
                val = float(m) if isinstance(m, (int, float)) else None
                if val is not None and kind == "角度":
                    val = math.degrees(val) if abs(val) <= 2 * math.pi + 1e-9 else val
                txt = str(e.dxf.get("text", "") or "").strip()
                dim_rows.append({"kind": kind, "value": None if val is None else _round(val),
                                 "text": "" if txt in ("", "<>") else txt[:40], "layer": layer[:40]})
            elif t == "CIRCLE":
                r = float(e.dxf.radius)
                c = e.dxf.center
                pts = [(float(c.x) + r * math.cos(a), float(c.y) + r * math.sin(a), 0.0)
                       for a in (i * math.pi / 8 for i in range(16))]
                polys.append((math.pi * r * r, pts, layer))
            else:
                for p in _closed_paths(e):
                    if len(p) >= 3:
                        polys.append((polygon_area(p), p, layer))
        except Exception:  # noqa: BLE001 单个坏对象跳过
            continue
    vals: Counter[tuple[str, float]] = Counter((d["kind"], d["value"]) for d in dim_rows if d["value"] is not None)
    top = [{"kind": k, "value": v, "count": c} for (k, v), c in vals.most_common(MAX_DIMS)]
    overrides = [d for d in dim_rows if d["text"]][:20]
    factor = _TO_M2.get(int(unit_code or 0))
    big = 0.5 * extent if extent > 0 else 0.0
    areas: list[dict[str, Any]] = []
    for a, p, layer in sorted(polys, key=lambda x: -x[0]):
        if a <= 0 or (big and a >= big):
            continue                     # 图框那种占半张图以上的大矩形不算
        row: dict[str, Any] = {"area": _round(a), "layer": layer[:40], "label": _label_inside(p, texts)[:30]}
        if factor:
            row["m2"] = round(a * factor, 2)
        areas.append(row)
        if len(areas) >= MAX_AREAS * 3:
            break
    labeled = [r for r in areas if r["label"]]
    rest = [r for r in areas if not r["label"]]
    areas = (labeled + rest)[:MAX_AREAS]
    return {"dims": {"total": len(dim_rows), "types": dict(types), "top": top, "overrides": overrides},
            "areas": areas, "areas_total": len(polys), "unit_code": int(unit_code or 0), "m2": bool(factor),
            "truncated": truncated}


def render_lines(m: dict[str, Any], unit_label: str) -> list[str]:
    """给 cad_text 拼进读取结果的几行（没有就空）。"""
    out: list[str] = []
    dims = m.get("dims") or {}
    if dims.get("total"):
        ty = "、".join(f"{k} {v} 处" for k, v in sorted((dims.get("types") or {}).items(), key=lambda kv: -kv[1]))
        out.append(f"尺寸标注共 {int(dims['total'])} 处（{ty}）；数值是图上标注的测量值（单位：{unit_label or '图纸单位'}；角度为度）：")
        top = dims.get("top") or []
        if top:
            out.append("；".join(f"{d['kind']} {d['value']:g}" + (f"×{d['count']}" if d["count"] > 1 else "")
                                for d in top[:40]))
        ov = dims.get("overrides") or []
        if ov:
            out.append("标注文字被改写过的（以改写后的文字为准·请核对）：" + "；".join(
                f"{d['text']}（实测 {d['value']:g}）" if d.get("value") is not None else d["text"] for d in ov[:15]))
    areas = m.get("areas") or []
    if areas:
        unit2 = f"{unit_label}²" if unit_label else "图纸单位²"
        out.append(f"闭合区域 {int(m.get('areas_total') or len(areas))} 个，面积（按图上线条算出；名字是区域里面的文字、按版面推断、请核对）：")
        rows = []
        for r in areas[:40]:
            v = f"{r['m2']:g} 平方米" if r.get("m2") is not None else f"{r['area']:g} {unit2}"
            rows.append(f"{r['label'] or '（没认出名字）'} {v}")
        out.append("；".join(rows))
    if m.get("truncated"):
        out.append("图纸对象太多，尺寸与面积只读了前一部分")
    return out


__all__ = ["bulge_segment_area", "measure", "point_in", "polygon_area", "render_lines"]
