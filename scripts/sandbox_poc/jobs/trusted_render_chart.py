# 受信渲染器（固定代码·随镜像发·不是 AI 写的）：只按扫过的图表规格出图。图上出现的每个字 / 数都来自规格本身，
# 而规格已在沙箱外逐项扫过价格红线——所以有受管制品名的运行，图片只能走这条路。数值为空（被价格红线置空）的柱子不画、标「依规不显示」。
import json

import lucia
import matplotlib
import matplotlib.pyplot as plt
from matplotlib import font_manager

for f in ("/opt/fonts/DroidSansFallbackFull.ttf", "/opt/fonts/DejaVuSans.ttf"):
    font_manager.fontManager.addfont(f)
matplotlib.rcParams["font.family"] = ["DejaVu Sans", "Droid Sans Fallback"]

spec = json.load(open(lucia.inputs()[0], encoding="utf-8"))
if spec.get("type") != "bar":
    raise SystemExit("原型只实现柱状图")
x = [str(v)[:40] for v in spec["x"]][:60]
fig, ax = plt.subplots(figsize=(8, 4))
for s in spec["series"][:6]:
    vals = [v if isinstance(v, (int, float)) else 0 for v in s["values"][: len(x)]]
    bars = ax.bar(x, vals, label=f"{s.get('name', '')}（{s.get('unit', '')}）", color="#7c5cff")
    for b, v in zip(bars, s["values"]):
        if v is None:
            ax.annotate("依规不显示", (b.get_x() + b.get_width() / 2, 0), ha="center", va="bottom", fontsize=8)
ax.set_title(str(spec.get("title", ""))[:60])
ax.legend()
lucia.save_figure(fig, "chart")
print("rendered", len(x), "bars")
