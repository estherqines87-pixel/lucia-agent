"""计算沙箱原型·给用户代码用的辅助库（设计文档第 6 节「出文件只走辅助函数」的最小实现）。

  lucia.inputs()                 → 本次输入文件的路径列表（只在 /work/in 下）
  lucia.save_table(rows, name, columns=None)
                                 → 表格**不直接写 xlsx**：写成中间格式 JSON（列名 + 每格原值）。
                                   真正的 xlsx 由沙箱外的受信代码逐格扫价格红线后重新生成（见 guard_demo.py）
  lucia.save_chart_spec(spec, name)
                                 → 图表规格（标题 / 坐标轴 / 系列 / 数据 / 标注），沙箱外扫过再交受信渲染器出图
  lucia.save_figure(fig, name)   → 原样出图（matplotlib Figure → PNG）；正式版只在「全程没有受管制品名」时才放行
  lucia.dwg_to_dxf(path)         → 调 dwg2dxf（独立进程·再限一次时长与内存）把 DWG 转成 DXF，返回 DXF 路径
"""
from __future__ import annotations

import json
import os
import re
import resource
import subprocess

WORK = os.environ.get("LUCIA_WORK", "/work")
_NAME = re.compile(r"^[A-Za-z0-9_\-一-鿿]{1,60}$")
MAX_CELLS = 200_000


def _out(name: str, ext: str) -> str:
    if not _NAME.match(name or ""):
        raise ValueError("文件名只能是字母数字下划线与中文（不带扩展名）")
    return os.path.join(WORK, "out", name + ext)


def inputs() -> list[str]:
    d = os.path.join(WORK, "in")
    return sorted(os.path.join(d, f) for f in os.listdir(d))


def _cell(v):
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return None if v != v else v          # NaN → 空
    try:                                       # numpy 标量 / pandas 时间
        import numpy as np
        if isinstance(v, np.generic):
            return _cell(v.item())
    except Exception:  # noqa: BLE001
        pass
    return str(v)


def save_table(rows, name: str, columns=None) -> str:
    """rows：pandas.DataFrame 或「list[list]」。只存值不存格式 / 公式 / 宏——一律当数据。"""
    try:
        import pandas as pd
        if isinstance(rows, pd.DataFrame):
            columns = [str(c) for c in rows.columns]
            rows = rows.itertuples(index=False, name=None)
    except ImportError:
        pass
    data = [[_cell(v) for v in r] for r in rows]
    if sum(len(r) for r in data) > MAX_CELLS:
        raise ValueError(f"表格太大（上限 {MAX_CELLS} 格）")
    p = _out(name, ".json")
    with open(p, "w", encoding="utf-8") as fh:
        json.dump({"kind": "table", "columns": [str(c) for c in (columns or [])], "rows": data}, fh, ensure_ascii=False)
    return p


def save_chart_spec(spec: dict, name: str) -> str:
    p = _out(name, ".chart.json")
    with open(p, "w", encoding="utf-8") as fh:
        json.dump({"kind": "chart", **spec}, fh, ensure_ascii=False)
    return p


def save_figure(fig, name: str, dpi: int = 110) -> str:
    p = _out(name, ".png")
    fig.savefig(p, dpi=dpi)
    return p


def dwg_to_dxf(path: str, timeout: float = 60) -> str:
    out = os.path.join(WORK, "tmp", os.path.basename(path) + ".dxf")

    def _lim():  # 只能收紧不能放宽：外壳给的硬上限之内再取小（原型实测：想放宽到外壳上限以上 → preexec 失败）
        for r, want in ((resource.RLIMIT_AS, 1536 * 1024 * 1024), (resource.RLIMIT_CPU, int(timeout))):
            _soft, hard = resource.getrlimit(r)
            v = want if hard == resource.RLIM_INFINITY else min(want, hard)
            resource.setrlimit(r, (v, v))

    r = subprocess.run(["/opt/libredwg/bin/dwg2dxf", "-y", "-o", out, path], stdin=subprocess.DEVNULL,
                       capture_output=True, timeout=timeout, preexec_fn=_lim)
    if r.returncode != 0 or not os.path.isfile(out):
        raise RuntimeError("DWG 转换失败：" + (r.stderr or b"")[-200:].decode("utf-8", "replace"))
    return out
