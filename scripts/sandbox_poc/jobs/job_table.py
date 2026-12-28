# 模拟「AI 同事自己写的代码」：5 万行销售明细按区域 × 产品汇总，出汇总表 + 图表规格 + 原样柱状图。
# 故意把「管制品A」的单价列也带进汇总表——检验沙箱外的逐格价格红线扫描会不会把它抹掉（guard_demo.py）。
import lucia
import matplotlib.pyplot as plt
import pandas as pd
from matplotlib import font_manager

font_manager.fontManager.addfont("/opt/fonts/DroidSansFallbackFull.ttf")
plt.rcParams["font.family"] = ["DejaVu Sans", "Droid Sans Fallback"]

df = pd.read_csv([p for p in lucia.inputs() if p.endswith(".csv")][0])
df["金额"] = df["数量"] * df["单价"]
g = df.groupby(["区域", "产品"], as_index=False).agg(数量=("数量", "sum"), 单价=("单价", "first"), 金额=("金额", "sum"))
lucia.save_table(g, "区域产品汇总")
by_prod = df.groupby("产品")["数量"].sum().sort_values(ascending=False)
lucia.save_chart_spec({"type": "bar", "title": "各产品销量", "x": list(by_prod.index),
                       "series": [{"name": "数量", "unit": "件", "values": [int(v) for v in by_prod.values]}]},
                      "各产品销量")
amt = df.groupby("产品")["金额"].sum().sort_values(ascending=False)
lucia.save_chart_spec({"type": "bar", "title": "各产品销售额", "x": list(amt.index),
                       "series": [{"name": "金额", "unit": "元", "values": [float(v) for v in amt.values]}]},
                      "各产品金额")
fig, ax = plt.subplots(figsize=(8, 4))
ax.bar(by_prod.index, by_prod.values, color="#7c5cff")
ax.set_title("各产品销量")
lucia.save_figure(fig, "各产品销量_原样")
print(f"rows={len(df)} groups={len(g)} total_qty={int(df['数量'].sum())}")
