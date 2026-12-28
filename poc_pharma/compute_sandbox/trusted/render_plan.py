"""计算沙箱·受信平面标注渲染器（固定代码·随镜像发·不是 AI 写的）。

底图由本代码直接从原图纸画（只画几何：直线 / 多段线 / 圆 / 圆弧，**不画图纸里的任何文字**），
标注（红点、房间名等标签、标题）只来自 main 扫过的规格——图上出现的文字只可能来自扫过的规格。
输入 = /work/in 里的 *.plan.json + 规格 base 指名的那份图纸（DXF / DWG）；输出 = /work/out/<同名>.png。
"""
from __future__ import annotations

import json
import math
import os

import lucia
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.collections import LineCollection  # noqa: E402

lucia.setup_fonts()
MAX_SEGMENTS = 400_000


def _arc_points(cx: float, cy: float, r: float, a0: float, a1: float, n: int = 24) -> list[tuple[float, float]]:
    if a1 < a0:
        a1 += 360.0
    return [(cx + r * math.cos(math.radians(a0 + (a1 - a0) * i / n)),
             cy + r * math.sin(math.radians(a0 + (a1 - a0) * i / n))) for i in range(n + 1)]


def _segments(msp, layers: set[str]) -> list[list[tuple[float, float]]]:  # type: ignore[no-untyped-def]
    segs: list[list[tuple[float, float]]] = []
    for e in msp:
        if len(segs) > MAX_SEGMENTS:
            break
        if layers and str(e.dxf.get("layer", "")) not in layers:
            continue
        t = e.dxftype()
        try:
            if t == "LINE":
                segs.append([(e.dxf.start.x, e.dxf.start.y), (e.dxf.end.x, e.dxf.end.y)])
            elif t == "LWPOLYLINE":
                pts = [(p[0], p[1]) for p in e.get_points("xy")]
                if e.closed and pts:
                    pts.append(pts[0])
                if len(pts) > 1:
                    segs.append(pts)
            elif t == "POLYLINE":
                pts = [(v.dxf.location.x, v.dxf.location.y) for v in e.vertices]
                if e.is_closed and pts:
                    pts.append(pts[0])
                if len(pts) > 1:
                    segs.append(pts)
            elif t == "CIRCLE":
                segs.append(_arc_points(e.dxf.center.x, e.dxf.center.y, e.dxf.radius, 0, 360, 36))
            elif t == "ARC":
                segs.append(_arc_points(e.dxf.center.x, e.dxf.center.y, e.dxf.radius, e.dxf.start_angle,
                                        e.dxf.end_angle))
        except Exception:  # noqa: BLE001
            continue
    return segs


def render(spec: dict, out: str) -> None:
    base = os.path.join(lucia.WORK, "in", os.path.basename(str(spec.get("base") or "")))
    if not os.path.isfile(base):
        raise SystemExit("规格里的底图文件不在本次输入里")
    _doc, msp = lucia.read_cad(base)
    segs = _segments(msp, {str(x) for x in (spec.get("layers") or [])})
    fig, ax = plt.subplots(figsize=(12, 8))
    if segs:
        ax.add_collection(LineCollection(segs, colors="#555555", linewidths=0.6))
    for t in spec.get("labels") or []:
        ax.text(float(t["x"]), float(t["y"]), str(t.get("text", ""))[:60], fontsize=8, color="#222222")
    mk = spec.get("markers") or []
    if mk:
        ax.scatter([float(m["x"]) for m in mk], [float(m["y"]) for m in mk], s=14,
                   c=[str(m.get("color") or "red") for m in mk], zorder=3)
        for m in mk:
            if m.get("label"):
                ax.annotate(str(m["label"])[:40], (float(m["x"]), float(m["y"])), fontsize=6, color="#b00020",
                            xytext=(3, 3), textcoords="offset points")
    ax.autoscale()
    ax.set_aspect("equal")
    ax.set_title(str(spec.get("title", ""))[:80])
    fig.tight_layout()
    fig.savefig(out, dpi=110, format="png")
    plt.close(fig)


def main() -> None:
    n = 0
    for p in lucia.inputs():
        if not p.endswith(".plan.json"):
            continue
        with open(p, encoding="utf-8") as fh:
            spec = json.load(fh)
        stem = os.path.basename(p)[: -len(".plan.json")]
        render(spec, os.path.join(lucia.WORK, "out", stem + ".png"))
        n += 1
    print("rendered", n)


main()
