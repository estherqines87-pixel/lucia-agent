"""计算沙箱原型·沙箱外的「出文件价格红线闸」演示（受信代码·宿主机项目虚拟环境跑·不接进任何服务）。

对应设计文档第 6 节。沙箱里的代码**交不出成品 xlsx**，只交中间格式（表格 JSON / 图表规格 JSON / 原样 PNG）；这里：
  1. 价格红线上下文 rx_context：输入文本 / 代码 / 输出文字 / 表格 / 图表规格里出现任何受管制品名或受管制品类名 → True；
  2. 表格逐格扫：含受管制名的行（或表头含受管制名的列）里，「钱」类列（价 / 金额 / 成本 / price / amount…）一律置空并注明；
     任何文字格里「受管制名 + 价格」同现 → 价格抹成【依规不显示】（价格写法用 rx_scrub._PRICE_PAT·只调用不改）；
  3. 受信重建 xlsx / csv：只写值——xlsxwriter 关掉「字符串当公式 / 当网址 / 当数字」，文字一律 write_string；
     csv 里以 = + - @ 制表 回车 开头的格前加 '（防 Excel 打开时执行公式往外带数据）；
  4. 图表规格：横轴 / 系列名含受管制名时，钱类系列的数值置空（数量类放行）→ 交受信渲染器另起一次沙箱出图；
  5. 原样 PNG：rx_context 为 False 才放行，并从像素重建（去掉 PNG 文本块 / 尾部夹带）；为 True → 扣下，只走规格出图。
  6. 受管制名单读不到 → 从严：含钱类列的表格整份扣下（与内容中心「名单读不到从严」同口径）。

正式版受管制名单 = products 表里 sensitive_categories() 品类的 产品名 / 通用名 / 品牌名 / 产品编号 / 批准文号
（compute_guard 自己只读查·不改 kb_tool / rx_* 任何文件）；原型用固定名单。

用法：PYTHONPATH=<仓库根> .venv/bin/python scripts/sandbox_poc/guard_demo.py <run_poc 的工作目录> <用例> [--names-unavailable]
"""
from __future__ import annotations

import csv
import io
import json
import re
import sys
from pathlib import Path

from PIL import Image

from poc_pharma.shared.rx_scrub import _PRICE_PAT    # 价格写法唯一来源（只读用·不改）

RX_TERMS = {"管制品A", "受管制品类"}     # 原型固定名单（正式版见文件头）
MONEY_HDR = re.compile(r"价|金额|成本|货值|营收|销售额|收入|毛利|price|amount|cost|revenue|gmv|value|¥|￥|元|rm\b|usd|\$",
                       re.I)
PLACEHOLDER = "【依规不显示】"
NOTE = "受管制品类的价格与金额依规不显示"
FORMULA_LEAD = ("=", "+", "-", "@", "\t", "\r")


def has_rx(s: object, terms: set[str]) -> bool:
    return isinstance(s, str) and any(t in s for t in terms)


def scrub_cell(v: object, terms: set[str]) -> object:
    if isinstance(v, str) and has_rx(v, terms) and _PRICE_PAT.search(v):
        return _PRICE_PAT.sub(PLACEHOLDER, v)
    return v


def guard_table(t: dict, terms: set[str] | None) -> tuple[dict | None, dict]:
    cols = [str(c) for c in t.get("columns") or []]
    rows = [list(r) for r in t.get("rows") or []]
    money = [i for i, c in enumerate(cols) if MONEY_HDR.search(c)]
    if terms is None:                                    # 名单读不到 → 从严
        return (None, {"withheld": "rx_names_unavailable"}) if money else (t, {"ok": True})
    rx_cols = [i for i, c in enumerate(cols) if has_rx(c, terms)]
    nulled = 0
    for r in rows:
        row_rx = any(has_rx(v, terms) for v in r)
        for i in range(len(r)):
            before = r[i]
            if row_rx and i in money and r[i] is not None:
                r[i] = None
            elif i in rx_cols and isinstance(r[i], (int, float)) and r and MONEY_HDR.search(str(r[0])):
                r[i] = None
            else:
                r[i] = scrub_cell(r[i], terms)
            nulled += before != r[i]
    return {"columns": cols, "rows": rows}, {"cells_hidden": nulled, "rx_rows": sum(any(has_rx(v, terms) for v in r)
                                                                                     for r in rows)}


def write_xlsx(t: dict, path: Path, note: bool) -> None:
    import xlsxwriter
    wb = xlsxwriter.Workbook(str(path), {"strings_to_formulas": False, "strings_to_urls": False,
                                         "strings_to_numbers": False})
    ws = wb.add_worksheet("结果")
    for j, c in enumerate(t["columns"]):
        ws.write_string(0, j, c)
    for i, r in enumerate(t["rows"], start=1):
        for j, v in enumerate(r):
            if isinstance(v, bool) or v is None:
                ws.write_string(i, j, "" if v is None else str(v))
            elif isinstance(v, (int, float)):
                ws.write_number(i, j, v)
            else:
                ws.write_string(i, j, str(v))
    if note:
        ws.write_string(len(t["rows"]) + 2, 0, NOTE)
    wb.close()


def write_csv(t: dict, path: Path) -> None:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(t["columns"])
    for r in t["rows"]:
        w.writerow(["'" + v if isinstance(v, str) and v.startswith(FORMULA_LEAD) else ("" if v is None else v)
                    for v in r])
    path.write_text(buf.getvalue(), encoding="utf-8-sig")


def guard_chart(spec: dict, terms: set[str]) -> dict:
    labels = [str(x) for x in spec.get("x") or []]
    out = dict(spec)
    out["series"] = []
    for s in spec.get("series") or []:
        s = dict(s)
        if MONEY_HDR.search(f"{s.get('name', '')} {s.get('unit', '')}"):
            s["values"] = [None if has_rx(lb, terms) else v for lb, v in zip(labels, s.get("values") or [])]
        out["series"].append(s)
    return out


def rebuild_png(src: Path, dst: Path) -> None:
    Image.MAX_IMAGE_PIXELS = 40_000_000
    with Image.open(src) as im:
        im.load()
        clean = Image.frombytes(im.mode, im.size, im.tobytes())
    clean.save(dst, format="PNG")


def main() -> int:
    root, case = Path(sys.argv[1]), sys.argv[2]
    names_ok = "--names-unavailable" not in sys.argv
    terms = RX_TERMS if names_ok else None
    run = root / "runs" / case
    res = json.loads((run / "out" / "result.json").read_text(encoding="utf-8"))
    files = run / "out" / "files"
    dst = run / "guarded"
    dst.mkdir(exist_ok=True)
    texts = [res.get("stdout") or "", (run / "job" / "code.py").read_text(encoding="utf-8")]
    for p in (run / "job" / "in").iterdir():
        if p.suffix.lower() in (".csv", ".txt", ".json", ".dxf"):
            texts.append(p.read_text(encoding="utf-8", errors="replace"))
    for p in files.glob("*.json"):
        texts.append(p.read_text(encoding="utf-8"))
    rx_context = (terms is None) or any(has_rx(t, terms) for t in texts)
    report: dict = {"case": case, "rx_context": rx_context, "names_available": names_ok, "files": {}}
    for p in sorted(files.iterdir()):
        if p.name.endswith(".chart.json"):
            raw = json.loads(p.read_text(encoding="utf-8"))
            if terms is None and any(MONEY_HDR.search(f"{s.get('name', '')} {s.get('unit', '')}")
                                     for s in raw.get("series") or []):
                report["files"][p.name] = {"withheld": "rx_names_unavailable"}
                continue
            spec = guard_chart(raw, terms or set())
            (dst / p.name).write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
            report["files"][p.name] = {"chart_spec_scanned": True, "next": "受信渲染器出图（run_poc 的 render_spec 用例）"}
        elif p.suffix == ".json":
            t, info = guard_table(json.loads(p.read_text(encoding="utf-8")), terms)
            if t is None:
                report["files"][p.name] = info
                continue
            write_xlsx(t, dst / (p.stem + ".xlsx"), note=bool(info.get("cells_hidden")))
            write_csv(t, dst / (p.stem + ".csv"))
            report["files"][p.name] = {**info, "out": [p.stem + ".xlsx", p.stem + ".csv"]}
        elif p.suffix == ".png":
            if rx_context:
                report["files"][p.name] = {"withheld": "rx_context：原样图只在全程没有受管制名时放行，请改走图表规格"}
            else:
                rebuild_png(p, dst / p.name)
                report["files"][p.name] = {"pixels_rebuilt": True}
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
