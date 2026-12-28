"""计算沙箱·受信图表渲染器（固定代码·随镜像发·不是 AI 写的）。

只按 main 扫过的图表规格出图：图上出现的每个字、每个数都来自规格本身，而规格已在沙箱外逐项检查过受管制品规则——
所以有受管制品名的那次运行，图片只能走这条路。被规则置空（null）的数值不画，标「依规不显示」。
支持 bar / hbar / line / pie / scatter / funnel（漏斗）/ heatmap（热力图）/ gantt（甘特图）。不画地图：按地区分布用条形图。
输入 = /work/in 里的 *.chart.json；输出 = /work/out/<同名>.png。
"""
from __future__ import annotations

import json
import os

import lucia
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

lucia.setup_fonts()
HIDDEN = "依规不显示"
# 图上的固定字按界面语言（main 在扫过的规格里带 lang·zh / en / ms·没带 = 中文）
HIDDEN_L = {"zh": HIDDEN, "en": "Withheld", "ms": "Disembunyikan"}
COLORS = ["#7c5cff", "#2bb3a3", "#f59f3a", "#e5566e", "#4d8fe0", "#9c6b3e", "#6c7a89", "#b05cc9"]


def _num(v: object) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _when(v: object) -> float | None:
    """甘特图的时间：数字原样；YYYY-MM-DD（可带时分）→ matplotlib 日期数。"""
    n = _num(v)
    if n is not None:
        return n
    if isinstance(v, str):
        try:
            from datetime import datetime

            import matplotlib.dates as mdates
            return float(mdates.date2num(datetime.fromisoformat(v[:19])))
        except ValueError:
            return None
    return None


def _funnel(ax: object, x: list[str], series: list[dict]) -> None:
    s = series[0] if series else {"values": []}
    vals = [_num(v) for v in (s.get("values") or [])][: len(x)]
    top = max([v for v in vals if v is not None] or [1.0]) or 1.0
    first = next((v for v in vals if v), None)
    prev = None
    for i, (lb, v) in enumerate(zip(x, vals, strict=False)):
        w = v if v is not None and v > 0 else 0.0
        ax.barh(-i, w, left=(top - w) / 2, height=0.7, color=COLORS[i % len(COLORS)])
        if v is None:
            txt = f"{lb}  {HIDDEN}"
        else:
            txt = f"{lb}  {v:g}"
            if first and i:
                txt += f"（占首层 {v / first:.0%}" + (f"·比上一层 {v / prev:.0%}" if prev else "") + "）"
        ax.text(top / 2, -i, txt, ha="center", va="center", fontsize=9, color="#222222")
        prev = v if v else prev
    ax.set_yticks([])
    ax.set_xticks([])
    for sp in ax.spines.values():
        sp.set_visible(False)


def _heatmap(fig: object, ax: object, x: list[str], ylab: list[str], series: list[dict]) -> None:
    import numpy as np
    s = series[0] if series else {"values": []}
    rows = [r for r in (s.get("values") or []) if isinstance(r, list)][:200]
    width = max([len(r) for r in rows] + [len(x), 1])
    arr = np.full((max(1, len(rows)), width), np.nan)
    hidden = []
    for i, r in enumerate(rows):
        for j, v in enumerate(r[:width]):
            n = _num(v)
            if n is None:
                hidden.append((i, j))
            else:
                arr[i, j] = n
    im = ax.imshow(arr, cmap="Purples", aspect="auto")
    fig.colorbar(im, ax=ax, fraction=0.04, label=str(s.get("unit") or ""))
    ax.set_xticks(range(len(x)), x, rotation=30 if len(x) > 6 else 0, ha="right" if len(x) > 6 else "center")
    ax.set_yticks(range(len(ylab)), ylab)
    if arr.size <= 400:
        hi = np.nanmax(arr) if np.isfinite(arr).any() else 0
        for i in range(arr.shape[0]):
            for j in range(arr.shape[1]):
                if np.isfinite(arr[i, j]):
                    ax.text(j, i, f"{arr[i, j]:g}", ha="center", va="center", fontsize=7,
                            color="white" if hi and arr[i, j] > hi * 0.6 else "#222222")
                elif (i, j) in hidden and i < len(rows) and j < len(rows[i]):
                    ax.text(j, i, "—", ha="center", va="center", fontsize=7, color="#888888")


def _gantt(ax: object, x: list[str], series: list[dict]) -> None:
    import matplotlib.dates as mdates
    s = series[0] if series else {"values": []}
    pairs = list(s.get("values") or [])[: len(x)]
    dated = False
    for i, (lb, p) in enumerate(zip(x, pairs, strict=False)):
        if not isinstance(p, list) or len(p) != 2:
            continue
        a, b = _when(p[0]), _when(p[1])
        if a is None or b is None or b < a:
            continue
        dated = dated or isinstance(p[0], str)
        ax.barh(i, b - a, left=a, height=0.6, color=COLORS[i % len(COLORS)])
    ax.set_yticks(range(len(x)), x)
    ax.invert_yaxis()
    if dated:
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%m-%d"))
    ax.grid(axis="x", alpha=0.3)


def render(spec: dict, out: str) -> None:
    lang = spec.get("lang") if spec.get("lang") in HIDDEN_L else "zh"
    hidden_txt = HIDDEN_L[lang]
    kind = spec.get("type")
    x = [str(v)[:40] for v in (spec.get("x") or [])][:200]
    series = [s for s in (spec.get("series") or []) if isinstance(s, dict)][:8]
    ylab = [str(v)[:40] for v in (spec.get("y") or [])][:200]
    size = (6.5, 6.5) if kind == "pie" else (9, max(4.0, min(14.0, 0.45 * len(x) + 1.5))) if kind in ("gantt", "funnel") \
        else (9, max(4.0, min(14.0, 0.4 * len(ylab) + 2))) if kind == "heatmap" else (9, 5)
    fig, ax = plt.subplots(figsize=size)
    if kind == "funnel":
        _funnel(ax, x, series)
    elif kind == "heatmap":
        _heatmap(fig, ax, x, ylab, series)
    elif kind == "gantt":
        _gantt(ax, x, series)
    elif kind in ("bar", "hbar"):
        n = max(1, len(series))
        width = 0.8 / n
        for i, s in enumerate(series):
            vals = [_num(v) for v in (s.get("values") or [])][: len(x)]
            pos = [j + (i - (n - 1) / 2) * width for j in range(len(vals))]
            heights = [v if v is not None else 0 for v in vals]
            unit = s.get("unit")
            lab = (f"{s.get('name', '')}（{unit}）" if lang == "zh" else f"{s.get('name', '')} ({unit})") if unit \
                else str(s.get("name", ""))
            if kind == "bar":
                ax.bar(pos, heights, width=width, label=lab, color=COLORS[i % len(COLORS)])
            else:
                ax.barh(pos, heights, height=width, label=lab, color=COLORS[i % len(COLORS)])
            for p, v in zip(pos, vals, strict=False):
                if v is None:
                    if kind == "bar":
                        ax.annotate(hidden_txt, (p, 0), ha="center", va="bottom", fontsize=8, rotation=90)
                    else:
                        ax.annotate(hidden_txt, (0, p), ha="left", va="center", fontsize=8)
        if kind == "bar":
            ax.set_xticks(range(len(x)), x, rotation=30 if len(x) > 6 else 0, ha="right" if len(x) > 6 else "center")
        else:
            ax.set_yticks(range(len(x)), x)
    elif kind == "line":
        for i, s in enumerate(series):
            vals = [_num(v) for v in (s.get("values") or [])][: len(x)]
            ax.plot(range(len(vals)), [v if v is not None else float("nan") for v in vals], marker="o",
                    label=str(s.get("name", "")), color=COLORS[i % len(COLORS)])
            for j, v in enumerate(vals):
                if v is None:
                    ax.annotate(hidden_txt, (j, 0), ha="center", fontsize=8)
        ax.set_xticks(range(len(x)), x, rotation=30 if len(x) > 8 else 0)
    elif kind == "pie":
        s = series[0] if series else {"values": []}
        vals = [_num(v) for v in (s.get("values") or [])][: len(x)]
        shown = [(lb, v) for lb, v in zip(x, vals, strict=False) if v is not None and v > 0]
        hidden = [lb for lb, v in zip(x, vals, strict=False) if v is None]
        if shown:
            ax.pie([v for _lb, v in shown], labels=[lb for lb, _v in shown], autopct="%1.1f%%",
                   colors=COLORS * 30)
        if hidden:
            ax.text(0, -1.35, (f"{hidden_txt}：{'、'.join(hidden)[:80]}" if lang == "zh" else
                              f"{hidden_txt}: {', '.join(hidden)[:80]}"), ha="center", fontsize=9)
    elif kind == "scatter":
        for i, s in enumerate(series):
            pts = [p for p in (s.get("values") or []) if isinstance(p, list) and len(p) == 2
                   and _num(p[0]) is not None and _num(p[1]) is not None][:20000]
            ax.scatter([p[0] for p in pts], [p[1] for p in pts], s=12, label=str(s.get("name", "")),
                       color=COLORS[i % len(COLORS)])
    else:
        raise SystemExit(f"不支持的图表类型：{kind}")
    ax.set_title(str(spec.get("title", ""))[:60])
    if spec.get("x_label") and kind not in ("pie", "funnel"):
        ax.set_xlabel(str(spec["x_label"])[:40])
    if spec.get("y_label") and kind not in ("pie", "funnel"):
        ax.set_ylabel(str(spec["y_label"])[:40])
    if kind not in ("pie", "funnel", "heatmap", "gantt") and series:
        ax.legend(fontsize=9)
    fig.tight_layout()
    fig.savefig(out, dpi=110, format="png")
    plt.close(fig)


def main() -> None:
    n = 0
    for p in lucia.inputs():
        if not p.endswith(".chart.json"):
            continue
        with open(p, encoding="utf-8") as fh:
            spec = json.load(fh)
        stem = os.path.basename(p)[: -len(".chart.json")]
        render(spec, os.path.join(lucia.WORK, "out", stem + ".png"))
        n += 1
    print("rendered", n)


main()
