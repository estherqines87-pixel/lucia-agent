"""计算沙箱·给 AI 写的程序用的辅助库（只随计算镜像分发·导入时只用标准库，用到时才 import pandas / matplotlib）。

出文件只能经这里（设计文档第 5.4 / 6.3 节）：沙箱交不出成品 xlsx / 图片，只交「中间格式」，沙箱外的受信代码逐格检查受管制品规则后重建。
  lucia.inputs()                       本次输入文件路径（只在 /work/in）；lucia.uploads() 只列用户上传的原件 / 材料
  lucia.data(n)                        本轮第 n 个工具结果（data:n）读成 dict
  lucia.dataset(name)                  系统数据集（live:orders / snapshot:日期:orders → {"dataset","as_of","rows":[…]}）
  lucia.save_table(rows, name, columns=None, fmt="xlsx", ledger=None)
                                       表格 → 中间格式（只存每格的值·不存格式 / 公式 / 宏）；fmt=xlsx|csv|both；上限 20 万格；
                                       ledger="台账名" → 另外请求写回飞书台账（用户在对话里点确认才写）
  lucia.save_chart_spec(spec, name)    图表规格（type=bar|hbar|line|pie|scatter|funnel|heatmap|gantt·title·x·series[{name,unit,values}]
                                       ·heatmap 另给 y）→ 受信渲染器出图
  lucia.save_figure(fig, name)         原样出图（matplotlib Figure → PNG）——放不放行由 main 定（全程没有受管制名才放行）
  lucia.save_plan(spec, name)          CAD 平面标注规格（base=输入图纸文件名·markers[{x,y,label?}]·labels[{x,y,text}]·title）
                                       → 受信平面渲染器：底图由固定代码从原图纸画、标注只来自规格
  lucia.save_report(spec, name)        Word / PPT 报告规格（title·format=docx|pptx|both·summary·sections[{heading,text,table,chart}]）
                                       → 沙箱外的受信生成器用本次的表格与图表出成品
  lucia.save_alerts(items, name, title="")
                                       异常提醒（[{label,value,why,level}]）→ 交安全值守提醒老板
  lucia.save_insight(kind, items, name, title="")
                                       给同事用的结论：cross_sell（买了 A 常买 B·给销售助理）/ churn（流失风险）/ value（客户价值）
  lucia.dwg_to_dxf(path)               DWG 转 DXF（独立进程·上限只收紧不放宽）；lucia.read_cad(path) → (doc, msp)
  lucia.setup_fonts()                  中文 / 拉丁字体回落（镜像里已配好 matplotlibrc·一般不用调）
  其余分析函数（读老版 Excel / PDF 表格 / Word 表格 / GBK、DuckDB、预测、分群、财务、节假日、分词、名称匹配、地址、拼音、
  图纸面积、路线、网络）见 lucia_kit，一律写 lucia.<函数名>。
"""
from __future__ import annotations

import json
import math
import os
import re
import subprocess
from typing import Any

WORK = os.environ.get("LUCIA_WORK", "/work")
DWG2DXF = os.environ.get("LUCIA_DWG2DXF", "/opt/libredwg/bin/dwg2dxf")
_NAME = re.compile(r"^[A-Za-z0-9_\-一-鿿]{1,60}$")
MAX_CELLS = 200_000
MAX_CELL_CHARS = 32_000
CHART_TYPES = ("bar", "hbar", "line", "pie", "scatter", "funnel", "heatmap", "gantt")
INSIGHT_KINDS = ("cross_sell", "churn", "value")
ALERT_LEVELS = ("high", "medium", "low")
_DATA_RE = re.compile(r"^data_(\d{1,2})\.json$")
_DATASET_RE = re.compile(r"^dataset_[a-z]{1,20}\.json$")


def _out(name: str, suffix: str) -> str:
    if not isinstance(name, str) or not _NAME.match(name):
        raise ValueError("文件名只能用字母、数字、下划线、横线和中文（不带扩展名，最长 60 字）")
    return os.path.join(WORK, "out", name + suffix)


def inputs() -> list[str]:
    d = os.path.join(WORK, "in")
    return sorted(os.path.join(d, f) for f in os.listdir(d)) if os.path.isdir(d) else []


def uploads() -> list[str]:
    """只列用户上传的原件（不含 data_n.json 工具结果、dataset_*.json 系统数据集与 _lucia_params.json 运行参数）。"""
    return [p for p in inputs() if not _DATA_RE.match(os.path.basename(p)) and not _DATASET_RE.match(os.path.basename(p))
            and os.path.basename(p) != "_lucia_params.json"]


def dataset(name: str) -> Any:
    """系统数据集：live:orders / snapshot:日期:orders → {"dataset", "as_of", "rows": [...]}。"""
    p = os.path.join(WORK, "in", f"dataset_{name}.json")
    if not re.fullmatch(r"[a-z]{1,20}", str(name)) or not os.path.isfile(p):
        raise FileNotFoundError(f"没有数据集 {name}（只认调用 compute_sandbox 时在 inputs 里列出的 live:/snapshot: 数据集）")
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def data(n: int) -> Any:
    p = os.path.join(WORK, "in", f"data_{int(n)}.json")
    if not os.path.isfile(p):
        raise FileNotFoundError(f"没有 data:{n}（只认本轮调用 compute_sandbox 时在 inputs 里列出的 data:序号）")
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def _cell(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int)):
        return v
    if isinstance(v, float):
        return None if (math.isnan(v) or math.isinf(v)) else v
    if isinstance(v, str):
        # 图纸 / 文件里编码不对的文字会带孤立代理字符（DWG 里的中文常见）→ 换成 �，不让整张表写不出来
        return v[:MAX_CELL_CHARS].encode("utf-8", "replace").decode("utf-8")
    try:
        import numpy as np
        if isinstance(v, np.generic):
            return _cell(v.item())
    except ImportError:
        pass
    if hasattr(v, "isoformat"):
        try:
            return str(v.isoformat())
        except Exception:  # noqa: BLE001
            pass
    try:
        from decimal import Decimal
        if isinstance(v, Decimal):
            return _cell(float(v))
    except Exception:  # noqa: BLE001
        pass
    return str(v)[:MAX_CELL_CHARS].encode("utf-8", "replace").decode("utf-8")


def _txt(v: Any, n: int) -> str:
    return str(v)[:n].encode("utf-8", "replace").decode("utf-8")


def _nested(v: Any, depth: int = 0) -> Any:
    """图表值：数字 / 文字 / 一层或两层列表（散点 [x, y]、甘特 [开始, 结束]、热力图一行）。"""
    if isinstance(v, (list, tuple)) and depth < 2:
        return [_nested(x, depth + 1) for x in list(v)[:2000]]
    try:
        import numpy as np
        if isinstance(v, np.ndarray) and depth < 2:
            return [_nested(x, depth + 1) for x in v.tolist()[:2000]]
    except ImportError:
        pass
    return _cell(v)


def _write(p: str, obj: dict[str, Any]) -> str:
    with open(p, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False)
    return p


def save_table(rows: Any, name: str, columns: list[Any] | None = None, fmt: str = "xlsx",
               ledger: str | None = None) -> str:
    """rows：pandas.DataFrame / list[list] / list[dict]。只存值——公式、格式、宏一律不存（main 重建时也只写值）。
    ledger="台账名"：另外请求把这张表写回飞书台账（新建或追加到同名的计算结果表）——用户在对话里点「确认」才写，
    受管制品类的价格 / 金额不写。"""
    if fmt not in ("xlsx", "csv", "both"):
        raise ValueError("fmt 只能是 xlsx、csv 或 both")
    if ledger is not None and (not isinstance(ledger, str) or not _NAME.match(ledger)):
        raise ValueError("ledger 是台账名：字母、数字、下划线、横线和中文（最长 60 字）")
    try:
        import pandas as pd
        if isinstance(rows, pd.Series):
            rows = rows.to_frame()
        if isinstance(rows, pd.DataFrame):
            if not isinstance(rows.index, pd.RangeIndex):
                rows = rows.reset_index()
            columns = [str(c) for c in rows.columns]
            rows = list(rows.itertuples(index=False, name=None))
    except ImportError:
        pass
    rows = list(rows or [])
    if rows and isinstance(rows[0], dict):
        cols: list[str] = list(columns or [])
        for r in rows:
            for k in r:
                if str(k) not in cols:
                    cols.append(str(k))
        columns = cols
        rows = [[r.get(c) for c in cols] for r in rows]
    data_rows = [[_cell(v) for v in r] for r in rows]
    width = max([len(columns or [])] + [len(r) for r in data_rows]) if (columns or data_rows) else 0
    if width * (len(data_rows) + 1) > MAX_CELLS:
        raise ValueError(f"表格太大（上限 {MAX_CELLS} 格），请先汇总或拆成几张表")
    obj: dict[str, Any] = {"kind": "table", "fmt": fmt, "columns": [_txt(c, 255) for c in (columns or [])],
                           "rows": data_rows}
    if ledger:
        obj["ledger"] = {"name": ledger}
    return _write(_out(name, ".table.json"), obj)


def save_chart_spec(spec: dict[str, Any], name: str) -> str:
    if not isinstance(spec, dict) or spec.get("type") not in CHART_TYPES:
        raise ValueError(f"图表 type 只能是 {', '.join(CHART_TYPES)}")
    series = spec.get("series") or []
    if not isinstance(series, list) or not series or len(series) > 8:
        raise ValueError("series 要有 1~8 个系列，每个 {name, unit, values}")
    clean = {k: _txt(v, 80) for k, v in spec.items() if k in ("type", "title", "x_label", "y_label") and v is not None}
    clean["x"] = [_cell(x) for x in (spec.get("x") or [])][:200]
    if spec.get("y") is not None:
        clean["y"] = [_cell(y) for y in (spec.get("y") or [])][:200]
    clean["series"] = [{"name": _txt(s.get("name", ""), 60), "unit": _txt(s.get("unit", ""), 20),
                        "values": _nested(list(s.get("values") or []))}
                       for s in series if isinstance(s, dict)]
    return _write(_out(name, ".chart.json"), {"kind": "chart", **clean})


def save_figure(fig: Any, name: str, dpi: int = 110) -> str:
    p = _out(name, ".png")
    w, h = fig.get_size_inches()
    dpi = int(max(50, min(dpi, 4000 / max(w, h, 1))))     # 长边不超过约 4000 像素
    fig.savefig(p, dpi=dpi, format="png")
    return p


def save_plan(spec: dict[str, Any], name: str) -> str:
    if not isinstance(spec, dict) or not isinstance(spec.get("base"), str):
        raise ValueError("save_plan 要给 base（输入图纸的文件名）")
    markers = [{"x": float(m["x"]), "y": float(m["y"]), "label": _txt(m.get("label", ""), 40),
                "color": str(m.get("color", "red"))[:20]} for m in (spec.get("markers") or [])[:20000]]
    labels = [{"x": float(t["x"]), "y": float(t["y"]), "text": _txt(t.get("text", ""), 60)}
              for t in (spec.get("labels") or [])[:2000]]
    clean = {"kind": "plan", "base": os.path.basename(spec["base"]), "title": _txt(spec.get("title", ""), 80),
             "layers": [str(x)[:60] for x in (spec.get("layers") or [])][:200], "markers": markers, "labels": labels}
    return _write(_out(name, ".plan.json"), clean)


def save_report(spec: dict[str, Any], name: str) -> str:
    """Word / PPT 报告：{title, format: docx|pptx|both, summary, sections: [{heading, text, table, chart}]}。
    table / chart 写本次 save_table / save_chart_spec / save_figure 用过的名字（不带扩展名）；成品由沙箱外的受信生成器出。"""
    if not isinstance(spec, dict) or not spec.get("title"):
        raise ValueError("save_report 要给 title")
    fmt = spec.get("format", "docx")
    if fmt not in ("docx", "pptx", "both"):
        raise ValueError("format 只能是 docx、pptx 或 both")
    secs = []
    for sec in (spec.get("sections") or [])[:30]:
        if not isinstance(sec, dict):
            continue
        secs.append({"heading": _txt(sec.get("heading", ""), 80), "text": _txt(sec.get("text", ""), 4000),
                     "table": _txt(sec.get("table", ""), 60) if sec.get("table") else "",
                     "chart": _txt(sec.get("chart", ""), 60) if sec.get("chart") else ""})
    return _write(_out(name, ".report.json"), {"kind": "report", "title": _txt(spec["title"], 80), "format": fmt,
                                               "summary": _txt(spec.get("summary", ""), 4000), "sections": secs})


def save_alerts(items: Any, name: str, title: str = "") -> str:
    """异常提醒（异常订单 / 异常低价 / 异常退货…）：[{label: 哪一条, value: 数值, why: 为什么异常, level: high|medium|low}]，
    最多 50 条 → 沙箱外检查后交安全值守提醒老板（受管制品类的数值不显示）。"""
    out = []
    for it in list(items or [])[:50]:
        if not isinstance(it, dict):
            continue
        lv = str(it.get("level") or "medium")
        out.append({"label": _txt(it.get("label", ""), 80), "value": _cell(it.get("value")),
                    "why": _txt(it.get("why", ""), 200), "level": lv if lv in ALERT_LEVELS else "medium"})
    if not out:
        raise ValueError("save_alerts 至少要一条 {label, value, why}")
    return _write(_out(name, ".alerts.json"), {"kind": "alerts", "title": _txt(title, 60), "items": out})


def save_insight(kind: str, items: Any, name: str, title: str = "") -> str:
    """给同事用的结论（存进本企业、同事回答相关问题时能查到）：
    cross_sell → [{if_buy, also_buy, confidence, lift, together}]（销售助理做交叉销售建议）；
    churn → [{customer, risk, why, days_since_last}]；value → [{customer, value, risk}]（客户管家用）。最多 200 条。"""
    if kind not in INSIGHT_KINDS:
        raise ValueError(f"kind 只能是 {', '.join(INSIGHT_KINDS)}")
    out = []
    for it in list(items or [])[:200]:
        if isinstance(it, dict):
            out.append({str(k)[:30]: (_cell(v) if not isinstance(v, (list, dict)) else _txt(v, 200))
                        for k, v in list(it.items())[:12]})
    if not out:
        raise ValueError("save_insight 至少要一条")
    return _write(_out(name, ".insight.json"), {"kind": "insight", "type": kind, "title": _txt(title, 60), "items": out})


def dwg_to_dxf(path: str, timeout: float = 60) -> str:
    out = os.path.join(WORK, "tmp", os.path.basename(path) + ".dxf")
    if os.path.isfile(out):
        return out

    def _lim() -> None:      # 只能收紧不能放宽：外壳给的硬上限之内再取小
        import resource
        for r, want in ((resource.RLIMIT_AS, 1536 * 1024 * 1024), (resource.RLIMIT_CPU, int(timeout))):
            _soft, hard = resource.getrlimit(r)
            v = want if hard == resource.RLIM_INFINITY else min(want, hard)
            resource.setrlimit(r, (v, v))

    r = subprocess.run([DWG2DXF, "-y", "-o", out, path], stdin=subprocess.DEVNULL, capture_output=True,
                       timeout=timeout, preexec_fn=_lim, check=False)
    if r.returncode != 0 or not os.path.isfile(out):
        tail = (r.stderr or b"")[-300:].decode("utf-8", "replace")
        raise RuntimeError("DWG 转换失败（文件可能损坏或版本太新，可以请用户在 CAD 里另存为 DXF 再传）：" + tail)
    return out


def read_cad(path: str) -> tuple[Any, Any]:
    """读 DWG / DXF → (doc, modelspace)。DWG 先转 DXF；用 ezdxf.recover 容错读取。"""
    from ezdxf import recover
    if path.lower().endswith(".dwg"):
        path = dwg_to_dxf(path)
    doc, _auditor = recover.readfile(path)
    return doc, doc.modelspace()


def setup_fonts() -> None:
    import matplotlib
    matplotlib.rcParams["font.family"] = ["DejaVu Sans", "Droid Sans Fallback"]
    matplotlib.rcParams["axes.unicode_minus"] = False


# 分析工具包整体转出（lucia.read_table / lucia.forecast / lucia.rfm …）：只在镜像里与本文件同目录
try:
    from lucia_kit import *  # noqa: F403,E402
    from lucia_kit import __all__ as KIT  # noqa: E402,N812
except ImportError:          # 测试环境单独导入本文件时没有同目录的 lucia_kit
    KIT = []
