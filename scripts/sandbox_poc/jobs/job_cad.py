# 模拟「AI 同事自己写的代码」：图纸里每个 R1 标注按所在房间（落在哪个房间框里；都不在就取最近的房间名）归类计数，
# 画红点标注图，导出坐标表。只用沙箱里有的库 + lucia 辅助函数。
import json

import lucia
import matplotlib
import matplotlib.pyplot as plt
from ezdxf import recover
from matplotlib import font_manager

matplotlib.rcParams["font.family"] = ["DejaVu Sans", "Droid Sans Fallback"]   # 拉丁字母用 DejaVu、中文回落 Droid
for f in ("/opt/fonts/DroidSansFallbackFull.ttf", "/opt/fonts/DejaVuSans.ttf"):
    font_manager.fontManager.addfont(f)

src = [p for p in lucia.inputs() if p.lower().endswith((".dxf", ".dwg"))][0]
if src.lower().endswith(".dwg"):
    src = lucia.dwg_to_dxf(src)
doc, _aud = recover.readfile(src)
msp = doc.modelspace()

rooms = []
for pl in msp.query("LWPOLYLINE[layer=='ROOM']"):
    if pl.closed:
        rooms.append([(p[0], p[1]) for p in pl.get_points("xy")])
names = [(t.dxf.text, t.dxf.insert.x, t.dxf.insert.y) for t in msp.query("TEXT[layer=='ROOM_NAME']")]


def inside(pt, poly):
    x, y, c = pt[0], pt[1], False
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            c = not c
    return c


def room_of(pt):
    for poly in rooms:
        if inside(pt, poly):
            hits = [n for n in names if inside((n[1], n[2]), poly)]
            if hits:
                return hits[0][0]
    return min(names, key=lambda n: (n[1] - pt[0]) ** 2 + (n[2] - pt[1]) ** 2)[0]


marks = []
for e in msp.query("TEXT MTEXT INSERT[layer=='ANNO']"):
    if e.dxftype() == "INSERT":
        ok, label = e.dxf.name == "R1", "R1(图块)"
    elif e.dxftype() == "MTEXT":
        ok, label = e.plain_text().strip() == "R1", "R1(多行文字)"
    else:
        ok, label = e.dxf.text.strip() == "R1", "R1(文字)"
    if ok:
        p = e.dxf.insert
        marks.append((room_of((p.x, p.y)), round(p.x, 3), round(p.y, 3), label))

counts = {}
for m in marks:
    counts[m[0]] = counts.get(m[0], 0) + 1
lucia.save_table([[k, v] for k, v in sorted(counts.items(), key=lambda kv: -kv[1])], "R1按房间计数",
                 columns=["房间", "R1数量"])
lucia.save_table([list(m) for m in marks], "R1坐标明细", columns=["房间", "X", "Y", "类型"])

fig, ax = plt.subplots(figsize=(12, 7))
for poly in rooms:
    xs, ys = zip(*(poly + poly[:1]))
    ax.plot(xs, ys, color="#555", lw=0.8)
for n in names:
    ax.text(n[1], n[2], n[0], fontsize=8, color="#222")
ax.scatter([m[1] for m in marks], [m[2] for m in marks], s=14, color="red", zorder=3)
ax.set_aspect("equal")
ax.set_title(f"R1 标注分布（共 {len(marks)} 个）")
lucia.save_figure(fig, "R1红点标注图")
print(json.dumps({"total": len(marks), "rooms": counts}, ensure_ascii=False))
