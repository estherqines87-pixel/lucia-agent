"""计算沙箱·分析工具包（只随计算镜像分发·由 lucia 整体转出：程序里一律写 lucia.<函数名>）。

导入时只用标准库；用到哪个分析库才 import 哪个（镜像里都有：pandas / numpy / scipy / statsmodels / sklearn / duckdb /
xlrd / python_calamine / pdfplumber / docx / chinese_calendar / holidays / rjieba / networkx / rapidfuzz / pypinyin）。
全部不联网、不写家目录：临时文件只写 TMPDIR（每个作业一份、跑完删光）。

  读表        read_text / read_csv（自动认 GBK、UTF-8、UTF-16、Big5）· read_table（csv / xlsx / xls / xlsb / ods）·
              sheet_names · pdf_tables / pdf_table_frames（PDF 里的表格保留行列）· docx_tables / docx_table_frames
  大表        duck()（DuckDB 连接·已按计算环境调好）· sql("select …", 表名=DataFrame)
  预测统计    forecast（下几期·趋势 + 季节）· trend（斜率与涨跌）· anomalies（异常值·IQR / Z 分数 / 孤立森林）
  客户        rfm（按买得多少、买得勤不勤分群）· churn_risk（流失风险）· customer_value（客户价值）·
              assoc_rules / baskets_from（买了 A 常买 B）
  财务        npv · irr · payback · discounted_payback · roi · pmt · rmb_upper（人民币大写）
  日历        is_workday · add_workdays · workdays_between · holiday_name（region 写国家代码；CN 按法定节假日与调休·不写按公司所在地区）
  文字        cut · top_words（中文分词与高频词）· norm_name · similar · match_names（同一名称不同写法）·
              split_address / region_counts（地址拆省市区）· pinyin / pinyin_sort / name_en（汉字转拼音）
  图纸        cad_areas（闭合图形面积·房间名归属）
  路线网络    route（配送顺序·最近邻 + 2-opt）· assign（指派·匈牙利算法）· network_summary（关系网络）
"""
from __future__ import annotations

import csv
import io
import math
import os
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

__all__ = [
    "to_number", "to_date", "detect_encoding", "read_text", "read_csv", "read_table", "sheet_names", "pdf_tables",
    "pdf_table_frames", "docx_tables", "docx_table_frames", "duck", "sql", "trend", "forecast", "anomalies", "rfm",
    "churn_risk", "customer_value", "baskets_from", "assoc_rules", "npv", "irr", "payback", "discounted_payback",
    "roi", "pmt", "rmb_upper", "is_workday", "holiday_name", "add_workdays", "workdays_between", "STOPWORDS", "cut",
    "top_words", "norm_name", "similar", "match_names", "split_address", "region_counts", "pinyin", "name_en",
    "pinyin_sort", "cad_areas", "route", "assign", "network_summary",
]

WORK = os.environ.get("LUCIA_WORK", "/work")
_NOTES: set[str] = set()


def _note(msg: str) -> None:
    """同一条提醒一个作业只打印一次（打印的内容会回给 AI 同事）。"""
    if msg not in _NOTES:
        _NOTES.add(msg)
        print("注意：" + msg)


def _tmpdir(sub: str = "") -> str:
    base = os.environ.get("TMPDIR") or os.path.join(WORK, "tmp")
    p = os.path.join(base, sub) if sub else base
    os.makedirs(p, exist_ok=True)
    return p


def _rows_of(rows: Any) -> list[dict[str, Any]]:
    """DataFrame / list[dict] / list[list]（第一行当表头）→ list[dict]。"""
    try:
        import pandas as pd
        if isinstance(rows, pd.DataFrame):
            return rows.to_dict("records")
    except ImportError:
        pass
    rows = list(rows or [])
    if rows and isinstance(rows[0], (list, tuple)):
        head = [str(h) for h in rows[0]]
        return [dict(zip(head, r, strict=False)) for r in rows[1:]]
    return [dict(r) for r in rows]


_NUM_CLEAN = re.compile(r"[,，\s¥￥$€元]|RM|MYR|CNY|RMB|USD", re.I)


def to_number(v: Any) -> float | None:
    """'¥1,234.5' / '1.2万' / '(300)' / '12%' → 数字；认不出 → None。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return None if (isinstance(v, float) and (math.isnan(v) or math.isinf(v))) else float(v)
    s = unicodedata.normalize("NFKC", str(v)).strip()
    if not s:
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    mult = 1.0
    if s.endswith("%"):
        s, mult = s[:-1], 0.01
    elif s.endswith("万"):
        s, mult = s[:-1], 1e4
    elif s.endswith("亿"):
        s, mult = s[:-1], 1e8
    s = _NUM_CLEAN.sub("", s)
    try:
        x = float(s) * mult
    except ValueError:
        return None
    return -x if neg else x


_YMD = re.compile(r"^(\d{4})\s*[-/.年]\s*(\d{1,2})\s*(?:[-/.月]\s*(\d{1,2}))?")
_YMD8 = re.compile(r"^(\d{4})(\d{2})(\d{2})(?:\D|$)")


def to_date(v: Any) -> date | None:
    """日期 / 时间 / '2026-1-5' / '2026年1月5日' / Excel 序列号 → date；认不出 → None。"""
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if hasattr(v, "to_pydatetime"):
        try:
            return v.to_pydatetime().date()
        except (ValueError, TypeError):
            return None
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if 20000 < v < 80000:                       # Excel 序列号
            return date(1899, 12, 30) + timedelta(days=int(v))
        return None
    s = unicodedata.normalize("NFKC", str(v)).strip()
    m = _YMD.match(s) or _YMD8.match(s)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3) or 1))
    except ValueError:
        return None


# ── 读表 ────────────────────────────────────────────────────────────────────
_CJK = re.compile(r"[一-鿿]")


def detect_encoding(raw: bytes) -> str:
    """认文字编码：BOM → UTF-8 → GB18030（GBK / GB2312 的超集·国内软件导出最常见）→ 其它（charset_normalizer）。"""
    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"
    sample = raw[:400_000]
    try:
        sample.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError as exc:
        if exc.start >= len(sample) - 4:            # 只是样本截断在多字节字符中间
            return "utf-8"
    guess = ""
    try:
        from charset_normalizer import from_bytes
        best = from_bytes(sample).best()
        guess = str(best.encoding).lower() if best is not None else ""
    except ImportError:
        pass
    if guess in ("big5", "big5hkscs", "cp950", "utf_16", "utf_16_le", "utf_16_be", "shift_jis", "cp932", "euc_kr"):
        return guess
    try:
        txt = sample.decode("gb18030")
        if _CJK.search(txt) or not guess:
            return "gb18030"
    except UnicodeDecodeError:
        pass
    return guess or "latin-1"


def read_text(path: str, encoding: str | None = None) -> str:
    with open(path, "rb") as fh:
        raw = fh.read()
    return raw.decode(encoding or detect_encoding(raw), "replace")


def _sniff_sep(text: str) -> str:
    sample = "\n".join(text.splitlines()[:30])
    try:
        return csv.Sniffer().sniff(sample, delimiters=",\t;|").delimiter
    except csv.Error:
        return "\t" if sample.count("\t") > sample.count(",") else ","


def read_csv(path: str, encoding: str | None = None, sep: str | None = None, **kw: Any) -> Any:
    """读 CSV / TSV / TXT 表格：自动认编码（GBK 不再乱码）和分隔符 → pandas.DataFrame。"""
    import pandas as pd
    with open(path, "rb") as fh:
        raw = fh.read()
    enc = encoding or detect_encoding(raw)
    text = raw.decode(enc, "replace")
    return pd.read_csv(io.StringIO(text), sep=sep or _sniff_sep(text), **kw)


_EXCEL_ENGINE = {".xlsx": "openpyxl", ".xlsm": "openpyxl", ".xls": "xlrd", ".xlsb": "calamine", ".ods": "calamine"}


def sheet_names(path: str) -> list[str]:
    ext = os.path.splitext(path)[1].lower()
    if ext in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(path, read_only=True)
        return list(wb.sheetnames)
    from python_calamine import CalamineWorkbook
    return list(CalamineWorkbook.from_path(path).sheet_names)


def read_table(path: str, sheet: Any = 0, **kw: Any) -> Any:
    """按扩展名读成 DataFrame：csv / tsv / txt（认编码）、xlsx / xlsm、老版 xls、xlsb、ods。sheet=None → 全部工作表（dict）。"""
    import pandas as pd
    ext = os.path.splitext(path)[1].lower()
    if ext in (".csv", ".tsv", ".txt"):
        return read_csv(path, **kw)
    engine = _EXCEL_ENGINE.get(ext)
    if engine is None:
        raise ValueError(f"read_table 认不出 {ext or '这种'} 文件；PDF 用 lucia.pdf_table_frames，Word 用 lucia.docx_table_frames")
    try:
        return pd.read_excel(path, sheet_name=sheet, engine=engine, **kw)
    except Exception:  # noqa: BLE001 - xlrd 读不了的老文件（如加了奇怪格式）换 calamine 再试一次
        if engine == "calamine":
            raise
        return pd.read_excel(path, sheet_name=sheet, engine="calamine", **kw)


def _frame(rows: list[list[Any]], header: bool) -> Any:
    import pandas as pd
    if not rows:
        return pd.DataFrame()
    if not header or len(rows) < 2:
        return pd.DataFrame(rows)
    cols, seen = [], Counter()
    for i, c in enumerate(rows[0]):
        name = str(c).strip() if c not in (None, "") else f"列{i + 1}"
        seen[name] += 1
        cols.append(name if seen[name] == 1 else f"{name}_{seen[name]}")
    width = len(cols)
    body = [list(r[:width]) + [None] * (width - len(r)) for r in rows[1:]]
    return pd.DataFrame(body, columns=cols)


def pdf_tables(path: str, pages: Any = None, strategy: str = "auto", max_pages: int = 200) -> list[dict[str, Any]]:
    """PDF 里的表格（对账单 / 报价单 / 发票清单）→ [{"page": 页码, "rows": [[格, …], …]}]，保留行列结构。
    strategy：lines（有表格线）/ text（没线、按文字对齐）/ auto（先按线找，一页没找到再按文字对齐）。扫描件（图片）读不出表格。"""
    import pdfplumber
    want = {int(p) for p in pages} if pages else None
    text_opts = {"vertical_strategy": "text", "horizontal_strategy": "text"}
    out: list[dict[str, Any]] = []
    with pdfplumber.open(path) as pdf:
        total = len(pdf.pages)
        if total > max_pages and want is None:
            _note(f"PDF 有 {total} 页，只读了前 {max_pages} 页的表格")
        for i, page in enumerate(pdf.pages[:max_pages], 1):
            if want is not None and i not in want:
                continue
            found = page.extract_tables() if strategy in ("auto", "lines") else []
            if not found and strategy in ("auto", "text"):
                found = page.extract_tables(text_opts)
            for t in found:
                rows = [[("" if c is None else str(c)).strip() for c in r] for r in t if r and any(c for c in r)]
                if rows:
                    out.append({"page": i, "rows": rows})
    return out


def pdf_table_frames(path: str, pages: Any = None, header: bool = True, strategy: str = "auto") -> list[Any]:
    return [_frame(t["rows"], header) for t in pdf_tables(path, pages=pages, strategy=strategy)]


def docx_tables(path: str) -> list[list[list[str]]]:
    """Word（.docx）里的每张表格 → [[格文字, …], …]；合并单元格按 Word 的网格重复填上同一个值（便于按列算）。"""
    import docx
    d = docx.Document(path)
    out: list[list[list[str]]] = []
    for t in d.tables:
        rows = [[c.text.strip() for c in r.cells] for r in t.rows]
        if rows:
            out.append(rows)
    return out


def docx_table_frames(path: str, header: bool = True) -> list[Any]:
    return [_frame(t, header) for t in docx_tables(path)]


# ── 大表：DuckDB ──────────────────────────────────────────────────────────────
def duck(memory_mb: int = 1024, threads: int = 2) -> Any:
    """DuckDB 连接（几十万上百万行也算得动）：只用 2 个线程、内存封顶、溢出写临时目录、不自动装扩展（这里没有网）。
    读文件：con.sql("select * from read_csv_auto('路径')")；用 DataFrame：con.register("t", df) 或 lucia.sql(…, t=df)。"""
    import duckdb
    cfg: dict[str, Any] = {"threads": int(max(1, min(threads, 4))), "memory_limit": f"{int(memory_mb)}MB",
                           "temp_directory": _tmpdir("duckdb"), "autoinstall_known_extensions": False,
                           "autoload_known_extensions": False}
    try:   # 不收未签名扩展 + 锁住配置（连上以后 SET 改不了）；老版本不认这两项就按原来的配置连
        return duckdb.connect(config={**cfg, "allow_unsigned_extensions": False, "lock_configuration": True})
    except Exception:  # noqa: BLE001
        return duckdb.connect(config=cfg)


def sql(query: str, **tables: Any) -> Any:
    """lucia.sql("select 区域, sum(数量) from t group by 1", t=df) → DataFrame。"""
    con = duck()
    try:
        for name, df in tables.items():
            con.register(name, df)
        return con.execute(query).df()
    finally:
        con.close()


# ── 预测与统计 ────────────────────────────────────────────────────────────────
def _floats(values: Any) -> list[float]:
    out = []
    for v in list(values):
        x = to_number(v)
        if x is not None:
            out.append(x)
    return out


def trend(values: Any) -> dict[str, Any]:
    """最小二乘直线：slope（每期变化）、pct_per_period（相对均值）、direction 上升 / 下降 / 基本持平、r2。"""
    y = _floats(values)
    n = len(y)
    if n < 2:
        return {"n": n, "slope": 0.0, "pct_per_period": 0.0, "direction": "数据太少", "r2": 0.0}
    mx, my = (n - 1) / 2, sum(y) / n
    sxx = sum((i - mx) ** 2 for i in range(n))
    sxy = sum((i - mx) * (v - my) for i, v in enumerate(y))
    slope = sxy / sxx
    ss_tot = sum((v - my) ** 2 for v in y)
    ss_res = sum((v - (my + slope * (i - mx))) ** 2 for i, v in enumerate(y))
    r2 = 0.0 if ss_tot == 0 else max(0.0, 1 - ss_res / ss_tot)
    pct = 0.0 if my == 0 else slope / abs(my)
    direction = "基本持平" if abs(pct) < 0.01 else ("上升" if slope > 0 else "下降")
    return {"n": n, "slope": slope, "intercept": my - slope * mx, "pct_per_period": pct, "direction": direction, "r2": r2}


def forecast(values: Any, periods: int = 3, season: int | None = None) -> dict[str, Any]:
    """按历史往后预测 periods 期。season=12（月度）/ 4（季度）/ 7（日）：数据够两个周期就带季节性（Holt-Winters），
    否则只带趋势；数据很少时退回直线外推。返回 {forecast, lower, upper, method, trend, note}——区间是粗估，汇报时要说明不确定性。"""
    y = _floats(values)
    periods = int(max(1, min(periods, 60)))
    if len(y) < 3:
        raise ValueError("至少要 3 期历史数据才能预测")
    tr = trend(y)
    method, fc, resid_sd = "直线趋势外推", [], 0.0
    try:
        from statsmodels.tsa.holtwinters import ExponentialSmoothing
        seasonal = "add" if season and season >= 2 and len(y) >= 2 * season else None
        model = ExponentialSmoothing(y, trend="add" if len(y) >= 4 else None, seasonal=seasonal,
                                     seasonal_periods=season if seasonal else None,
                                     initialization_method="estimated").fit()
        fc = [float(v) for v in model.forecast(periods)]
        resid = [a - b for a, b in zip(y, model.fittedvalues, strict=False)]
        resid_sd = (sum(r * r for r in resid) / max(1, len(resid) - 1)) ** 0.5
        method = "指数平滑（趋势 + 季节）" if seasonal else "指数平滑（趋势）"
        if season and not seasonal:
            _note(f"历史不到两个完整周期（{2 * season} 期），这次没算季节性")
    except Exception:  # noqa: BLE001 - statsmodels 不在或拟合失败 → 直线外推
        n = len(y)
        fc = [tr["intercept"] + tr["slope"] * (n + k) for k in range(periods)]
        resid_sd = (sum((v - (tr["intercept"] + tr["slope"] * i)) ** 2 for i, v in enumerate(y)) / max(1, n - 2)) ** 0.5
    width = [1.96 * resid_sd * math.sqrt(1 + k * 0.25) for k in range(periods)]
    return {"forecast": [float(f) for f in fc], "lower": [float(f - w) for f, w in zip(fc, width, strict=False)],
            "upper": [float(f + w) for f, w in zip(fc, width, strict=False)], "method": method, "trend": tr["direction"],
            "note": "区间是按历史波动的粗估（约 95%），不是保证"}


def anomalies(values: Any, method: str = "iqr", k: float = 1.5, z: float = 3.0, labels: Any = None,
              contamination: float = 0.02) -> list[dict[str, Any]]:
    """找异常值（异常订单 / 异常低价 / 异常退货）→ [{index, label, value, why}]。
    iqr：四分位距（默认·对偏态稳）；zscore：偏离均值几个标准差；isolation：孤立森林（多列数据给二维列表）。"""
    labs = list(labels) if labels is not None else None
    if method == "isolation":
        from sklearn.ensemble import IsolationForest
        xs = [[to_number(c) or 0.0 for c in (row if isinstance(row, (list, tuple)) else [row])] for row in values]
        if len(xs) < 10:
            raise ValueError("孤立森林至少要 10 行数据")
        pred = IsolationForest(contamination=contamination, random_state=0).fit_predict(xs)
        return [{"index": i, "label": labs[i] if labs else i, "value": xs[i] if len(xs[i]) > 1 else xs[i][0],
                 "why": "和大多数记录差得远（孤立森林）"} for i, p in enumerate(pred) if p == -1]
    raw = list(values)
    nums = [to_number(v) for v in raw]
    ok = sorted(x for x in nums if x is not None)
    if len(ok) < 4:
        return []
    out: list[dict[str, Any]] = []
    if method == "zscore":
        mean = sum(ok) / len(ok)
        sd = (sum((x - mean) ** 2 for x in ok) / (len(ok) - 1)) ** 0.5
        if sd == 0:
            return []
        for i, x in enumerate(nums):
            if x is not None and abs(x - mean) / sd > z:
                out.append({"index": i, "label": labs[i] if labs else i, "value": x,
                            "why": f"偏离平均值 {abs(x - mean) / sd:.1f} 个标准差（{'偏高' if x > mean else '偏低'}）"})
        return out

    def _q(p: float) -> float:
        pos = (len(ok) - 1) * p
        lo = int(pos)
        return ok[lo] + (ok[min(lo + 1, len(ok) - 1)] - ok[lo]) * (pos - lo)

    q1, q3 = _q(0.25), _q(0.75)
    lo_b, hi_b = q1 - k * (q3 - q1), q3 + k * (q3 - q1)
    for i, x in enumerate(nums):
        if x is None:
            continue
        if x > hi_b:
            out.append({"index": i, "label": labs[i] if labs else i, "value": x, "why": f"高于正常上限 {hi_b:.4g}"})
        elif x < lo_b:
            out.append({"index": i, "label": labs[i] if labs else i, "value": x, "why": f"低于正常下限 {lo_b:.4g}"})
    return out


# ── 客户：分群 / 流失 / 价值 / 关联 ─────────────────────────────────────────────
def _orders(rows: Any, customer: str, date_col: str, amount: str | None) -> dict[str, list[tuple[date, float]]]:
    per: dict[str, list[tuple[date, float]]] = defaultdict(list)
    for r in _rows_of(rows):
        c, d = r.get(customer), to_date(r.get(date_col))
        if c in (None, "") or d is None:
            continue
        a = to_number(r.get(amount)) if amount else 0.0
        per[str(c)].append((d, a or 0.0))
    for v in per.values():
        v.sort()
    return per


def _score(values: list[float], x: float, bins: int, higher_better: bool) -> int:
    """x 在 values 里的分位 → 1..bins 分。"""
    if not values:
        return 1
    rank = sum(1 for v in values if v < x) + 0.5 * sum(1 for v in values if v == x)
    q = rank / len(values)
    s = min(bins, int(q * bins) + 1)
    return s if higher_better else bins + 1 - s


_SEGMENTS = {(1, 1, 1): "重要价值客户", (0, 1, 1): "重要保持客户", (1, 0, 1): "重要发展客户", (0, 0, 1): "重要挽留客户",
             (1, 1, 0): "一般价值客户", (0, 1, 0): "一般保持客户", (1, 0, 0): "一般发展客户", (0, 0, 0): "一般挽留客户"}


def rfm(rows: Any, customer: str = "customer", date: str = "date", amount: str = "amount", now: Any = None,
        bins: int = 5) -> list[dict[str, Any]]:
    """客户分群（RFM）：R=多久没买（天）、F=买了几次、M=买了多少钱，各打 1..bins 分，按高 / 低分成 8 类。
    rows=订单明细（DataFrame 或 list[dict]），一行一单。now 默认取数据里最晚那天的次日。"""
    per = _orders(rows, customer, date, amount)
    if not per:
        return []
    today = to_date(now) or (max(d for v in per.values() for d, _a in v) + timedelta(days=1))
    base = [{"customer": c, "recency_days": (today - v[-1][0]).days, "frequency": len(v),
             "monetary": round(sum(a for _d, a in v), 2), "last_order": v[-1][0].isoformat()} for c, v in per.items()]
    rs, fs, ms = ([b[k] for b in base] for k in ("recency_days", "frequency", "monetary"))
    mid = (bins + 1) / 2
    for b in base:
        b["R"] = _score(rs, b["recency_days"], bins, higher_better=False)
        b["F"] = _score(fs, b["frequency"], bins, higher_better=True)
        b["M"] = _score(ms, b["monetary"], bins, higher_better=True)
        b["segment"] = _SEGMENTS[(int(b["R"] > mid), int(b["F"] > mid), int(b["M"] > mid))]
    base.sort(key=lambda b: (-b["M"], -b["F"], b["recency_days"]))
    return base


def churn_risk(rows: Any, customer: str = "customer", date: str = "date", amount: str | None = None,
               now: Any = None) -> list[dict[str, Any]]:
    """流失风险：拿每个客户「距上次下单的天数」和他自己平时的下单间隔比——超过平时两倍算高、1.3 倍算中。
    只下过一单的按天数判（>180 天高、>90 天中）。返回按风险从高到低（同风险按买得多的在前）。"""
    per = _orders(rows, customer, date, amount)
    if not per:
        return []
    today = to_date(now) or (max(d for v in per.values() for d, _a in v) + timedelta(days=1))
    out = []
    for c, v in per.items():
        days = (today - v[-1][0]).days
        gaps = sorted((b[0] - a[0]).days for a, b in zip(v, v[1:], strict=False) if (b[0] - a[0]).days > 0)
        if gaps:
            typical = gaps[len(gaps) // 2] if len(gaps) % 2 else (gaps[len(gaps) // 2 - 1] + gaps[len(gaps) // 2]) / 2
            ratio = days / max(typical, 1)
            risk = "高" if ratio >= 2 else ("中" if ratio >= 1.3 else "低")
            why = f"平时约 {typical:.0f} 天下一单，这次已 {days} 天"
        else:
            typical, ratio = None, None
            risk = "高" if days > 180 else ("中" if days > 90 else "低")
            why = f"只下过 {len(v)} 次单（同一天），已 {days} 天" if len(v) > 1 else f"只下过一单，已 {days} 天"
        out.append({"customer": c, "risk": risk, "days_since_last": days, "typical_gap_days": typical,
                    "orders": len(v), "total": round(sum(a for _d, a in v), 2), "why": why})
    order = {"高": 0, "中": 1, "低": 2}
    out.sort(key=lambda x: (order[x["risk"]], -x["total"], -x["days_since_last"]))
    return out


def customer_value(rows: Any, customer: str = "customer", date: str = "date", amount: str = "amount",
                   now: Any = None, horizon_years: float = 1.0) -> list[dict[str, Any]]:
    """客户价值（粗估）：客单价 × 每年下单次数 × 预测年数 × 留存系数（按流失风险：低 0.9 / 中 0.6 / 高 0.3）。"""
    risk = {r["customer"]: r for r in churn_risk(rows, customer, date, amount, now)}
    per = _orders(rows, customer, date, amount)
    keep = {"低": 0.9, "中": 0.6, "高": 0.3}
    out = []
    for c, v in per.items():
        total = sum(a for _d, a in v)
        span_years = max((v[-1][0] - v[0][0]).days / 365.0, 0.25)
        per_year = len(v) / span_years
        aov = total / len(v)
        r = risk[c]["risk"]
        out.append({"customer": c, "avg_order": round(aov, 2), "orders_per_year": round(per_year, 2),
                    "risk": r, "value": round(aov * per_year * horizon_years * keep[r], 2), "total_so_far": round(total, 2)})
    out.sort(key=lambda x: -x["value"])
    return out


def baskets_from(rows: Any, order: str = "order", item: str = "item") -> list[set[str]]:
    """订单明细（一行一个商品）→ 每单买了哪些商品的集合。"""
    per: dict[str, set[str]] = defaultdict(set)
    for r in _rows_of(rows):
        o, it = r.get(order), r.get(item)
        if o not in (None, "") and it not in (None, ""):
            per[str(o)].add(str(it))
    return list(per.values())


def assoc_rules(baskets: Any, min_support: float = 0.01, min_confidence: float = 0.2, min_count: int = 3,
                top: int = 50) -> list[dict[str, Any]]:
    """买了 A 常买 B（两两关联）：support=同买的单占比、confidence=买 A 的单里也买 B 的比例、lift>1 表示比随便碰上更常一起买。"""
    bs = [set(map(str, b)) for b in baskets if b]
    n = len(bs)
    if n == 0:
        return []
    single: Counter[str] = Counter()
    pair: Counter[tuple[str, str]] = Counter()
    for b in bs:
        items = sorted(b)
        single.update(items)
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                pair[(items[i], items[j])] += 1
    out = []
    for (a, b), cnt in pair.items():
        if cnt < min_count or cnt / n < min_support:
            continue
        for x, y in ((a, b), (b, a)):
            conf = cnt / single[x]
            if conf >= min_confidence:
                out.append({"if_buy": x, "also_buy": y, "together": cnt, "support": round(cnt / n, 4),
                            "confidence": round(conf, 4), "lift": round(conf / (single[y] / n), 3)})
    out.sort(key=lambda r: (-r["lift"], -r["confidence"], -r["together"]))
    return out[:top]


# ── 财务 ──────────────────────────────────────────────────────────────────────
def npv(rate: float, cashflows: Any) -> float:
    """净现值：第一笔是第 0 期（不折现·通常是投入，写负数），之后每期按 rate 折现（与 numpy-financial 同口径）。"""
    return sum((to_number(c) or 0.0) / (1 + rate) ** t for t, c in enumerate(cashflows))


def irr(cashflows: Any, lo: float = -0.99, hi: float = 10.0) -> float | None:
    """内部收益率（让 NPV=0 的折现率）；现金流不变号（没有回本可能）→ None。"""
    cfs = [to_number(c) or 0.0 for c in cashflows]
    if not (any(c < 0 for c in cfs) and any(c > 0 for c in cfs)):
        return None
    f_lo, f_hi = npv(lo, cfs), npv(hi, cfs)
    if f_lo * f_hi > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        f_mid = npv(mid, cfs)
        if abs(f_mid) < 1e-9 or hi - lo < 1e-12:
            return mid
        if f_lo * f_mid < 0:
            hi, f_hi = mid, f_mid
        else:
            lo, f_lo = mid, f_mid
    return (lo + hi) / 2


def payback(cashflows: Any) -> float | None:
    """回本周期（期数·可带小数）：累计现金流从负转正的那一刻；一直没回本 → None。"""
    cfs = [to_number(c) or 0.0 for c in cashflows]
    cum = 0.0
    for t, c in enumerate(cfs):
        prev = cum
        cum += c
        if cum >= 0 and t > 0 and prev < 0:
            return t - 1 + (-prev / c if c else 0.0)
        if cum >= 0 and t == 0 and c >= 0:
            return 0.0
    return None


def discounted_payback(rate: float, cashflows: Any) -> float | None:
    return payback([(to_number(c) or 0.0) / (1 + rate) ** t for t, c in enumerate(cashflows)])


def roi(gain: float, cost: float) -> float | None:
    """投资回报率 =（收回 − 投入）÷ 投入。"""
    return None if not cost else (gain - cost) / cost


def pmt(rate: float, nper: int, pv: float, fv: float = 0.0, when: str = "end") -> float:
    """每期还款额（贷款 / 分期）：rate 每期利率、nper 期数、pv 本金（正数）→ 每期付款（负数=付出）。"""
    if rate == 0:
        return -(pv + fv) / nper
    w = 1 if when == "begin" else 0
    f = (1 + rate) ** nper
    return -(rate * (pv * f + fv)) / ((1 + rate * w) * (f - 1))


_UP = "零壹贰叁肆伍陆柒捌玖"
_UNIT4 = ("", "拾", "佰", "仟")
_UNIT_BIG = ("", "万", "亿", "万亿")


def rmb_upper(amount: Any) -> str:
    """人民币大写（合同 / 单据用）：1234.56 → 壹仟贰佰叁拾肆元伍角陆分；100 → 壹佰元整；0.5 → 伍角。"""
    try:
        d = Decimal(str(to_number(amount) if not isinstance(amount, Decimal) else amount))
    except (InvalidOperation, TypeError):
        raise ValueError(f"认不出金额：{amount!r}") from None
    neg = d < 0
    d = abs(d).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if d >= Decimal("10") ** 16:
        raise ValueError("金额太大（上限九千九百九十九万亿）")
    yuan = int(d)
    jiao, fen = int(d * 10) % 10, int(d * 100) % 10
    s = ""
    if yuan:
        digits = str(yuan)
        n = len(digits)
        zero = False
        for i, ch in enumerate(digits):
            p = n - 1 - i                      # 从右数第几位（个位 = 0）
            dg = int(ch)
            if dg:
                if zero:
                    s += "零"
                    zero = False
                s += _UP[dg] + _UNIT4[p % 4]
            else:
                zero = True
            if p % 4 == 0 and p > 0 and int(digits[max(0, i - 3): i + 1]):
                s += _UNIT_BIG[p // 4]         # 这一节（四位）不全是零才写「万 / 亿 / 万亿」
        s += "元"
    if jiao == 0 and fen == 0:
        s = (s or "零元") + "整"
    else:
        if jiao:
            s += _UP[jiao] + "角"
        elif yuan:
            s += "零"
        if fen:
            s += _UP[fen] + "分"
    return ("负" if neg else "") + s


# ── 日历：工作日与节假日 ────────────────────────────────────────────────────────
def _cn_calendar() -> Any:
    try:
        import chinese_calendar
        return chinese_calendar
    except ImportError:
        return None


_REGION: list[str] = []


def _default_region() -> str:
    """不写 region 时用哪个地区：这次运行参数里带的公司所在地区（_lucia_params.json 的 _region·两位国家代码）> CN。"""
    if not _REGION:
        import json
        reg = "CN"
        try:
            with open(os.path.join(WORK, "in", "_lucia_params.json"), encoding="utf-8") as fh:
                v = json.load(fh).get("_region")
            if isinstance(v, str) and re.fullmatch(r"[A-Z]{2}", v):
                reg = v
        except (OSError, ValueError, AttributeError):
            pass
        _REGION.append(reg)
    return _REGION[0]


def is_workday(day: Any, region: str | None = None) -> bool:
    """是不是工作日。CN：按国务院公布的法定节假日与调休（周末补班算工作日）；
    还没公布的年份退回「周末 + 法定节日」并提醒。其它地区（MY / SG / HK / US…）：周六日 + 当地公众假期。
    region 不写 → 公司所在地区（运行参数里带的·没设过按 CN）。"""
    d = to_date(day)
    if d is None:
        raise ValueError(f"认不出日期：{day!r}")
    region = (region or _default_region()).upper()
    if region == "CN":
        cal = _cn_calendar()
        if cal is not None:
            try:
                return bool(cal.is_workday(d))
            except NotImplementedError:
                _note(f"{d.year} 年的调休安排还没收录，这一年按周末与法定节日算（不含补班）")
    try:
        import holidays
        hol = holidays.country_holidays(region, years=d.year)
        if d in hol:
            return False
    except (ImportError, NotImplementedError, KeyError):
        _note(f"没有 {region} 的节假日数据，只按周末算")
    return d.weekday() < 5


def holiday_name(day: Any, region: str | None = None) -> str | None:
    d = to_date(day)
    if d is None:
        return None
    region = (region or _default_region()).upper()
    if region == "CN":
        cal = _cn_calendar()
        if cal is not None:
            try:
                is_hol, name = cal.get_holiday_detail(d)
                if is_hol and name:
                    try:
                        from chinese_calendar.constants import Holiday
                        return str(Holiday(str(name)).chinese)
                    except (ImportError, ValueError, AttributeError):
                        return str(name)
            except NotImplementedError:
                pass
    try:
        import holidays
        return holidays.country_holidays(region, years=d.year).get(d)
    except (ImportError, NotImplementedError, KeyError):
        return None


def add_workdays(start: Any, n: int, region: str | None = None) -> date:
    """从 start 往后数 n 个工作日（不含 start 当天）→ 那一天。n 为负往前数。交期 / 工期常用。"""
    d = to_date(start)
    if d is None:
        raise ValueError(f"认不出日期：{start!r}")
    step = 1 if n >= 0 else -1
    left = abs(int(n))
    guard = 0
    while left:
        d += timedelta(days=step)
        guard += 1
        if guard > 3700:
            raise ValueError("工作日数太大")
        if is_workday(d, region):
            left -= 1
    return d


def workdays_between(start: Any, end: Any, region: str | None = None) -> int:
    """start 到 end（两头都算）之间有几个工作日。"""
    a, b = to_date(start), to_date(end)
    if a is None or b is None:
        raise ValueError("认不出日期")
    if b < a:
        a, b = b, a
    if (b - a).days > 3700:
        raise ValueError("区间太长")
    return sum(1 for i in range((b - a).days + 1) if is_workday(a + timedelta(days=i), region))


# ── 文字：分词 / 名称 / 地址 / 拼音 ─────────────────────────────────────────────
STOPWORDS = frozenset((
    "的 了 和 是 就 都 而 及 与 着 或 一个 没有 我们 你们 他们 这个 那个 这些 那些 也 很 在 有 我 你 他 她 它 吧 吗 呢 啊 哦 呀 "
    "嗯 还 又 被 把 给 让 对 从 到 为 以 于 等 等等 但 但是 如果 因为 所以 可以 已经 还是 什么 怎么 这样 那样 非常 比较 一下 一些 "
    "自己 不是 就是 然后 而且 并且 觉得 感觉 真的 一直 还有 这么 那么 有点 一点 时候 现在 今天 比如 其实 应该 可能 需要 希望").split())


def cut(text: str, mode: str = "default") -> list[str]:
    """中文分词：mode=default 精确切分 / search 搜索引擎模式（长词再切）/ all 全模式。"""
    import rjieba
    s = str(text or "")
    if mode == "search":
        return list(rjieba.cut_for_search(s))
    if mode == "all":
        return list(rjieba.cut_all(s))
    return list(rjieba.cut(s))


def top_words(texts: Any, n: int = 20, stopwords: Any = None, min_len: int = 2, extra_stop: Any = ()) -> list[tuple[str, int]]:
    """客户反馈等文字里最常提的词 → [(词, 次数), …]。去掉常见虚词、纯数字、标点；extra_stop 可以再加要忽略的词。"""
    stop = set(STOPWORDS if stopwords is None else stopwords) | {str(x) for x in extra_stop}
    if isinstance(texts, str):
        texts = [texts]
    c: Counter[str] = Counter()
    for t in texts:
        for w in cut(str(t or "")):
            w = w.strip()
            if len(w) < min_len or w in stop or w.isdigit() or not any(ch.isalnum() for ch in w):
                continue
            c[w] += 1
    return c.most_common(int(n))


_BRACKETS = re.compile(r"[\(\[（【][^\)\]）】]{0,20}[\)\]）】]")
_PUNCT = re.compile(r"[\s\.,，。·・\-—_/\\'\"“”‘’&＆!！:：;；]+")
_NAME_SUFFIX = re.compile(r"(股份有限公司|有限责任公司|有限公司|股份公司|集团公司|集团|总公司|分公司|公司|商行|经营部|门市部|"
                          r"coltd|co|ltd|limited|inc|corp|corporation|company|sdnbhd|bhd|pteltd|pte|llc|plc|gmbh)$")


def norm_name(s: Any, keep_brackets: bool = False) -> str:
    """名称归一：全半角 / 大小写 / 空格标点统一，去掉括号里的地名与「有限公司、Co., Ltd.」等后缀。"""
    t = unicodedata.normalize("NFKC", str(s or "")).lower().strip()
    if not keep_brackets:
        t = _BRACKETS.sub("", t)
    t = _PUNCT.sub("", t)
    for _ in range(3):
        t2 = _NAME_SUFFIX.sub("", t)
        if t2 == t or not t2:
            break
        t = t2
    return t


def similar(a: Any, b: Any) -> float:
    """两个名称有多像（0~100·先归一再比）。"""
    x, y = norm_name(a), norm_name(b)
    if not x or not y:
        return 0.0
    if x == y:
        return 100.0
    try:
        from rapidfuzz import fuzz
        return float(fuzz.WRatio(x, y))
    except ImportError:
        import difflib
        return 100.0 * difflib.SequenceMatcher(None, x, y).ratio()


def match_names(names: Any, threshold: float = 88, candidates: Any = None) -> list[dict[str, Any]]:
    """同一客户 / 供应商不同写法认作一个。
    给 candidates（比如系统里的标准名单）→ 每个名字找最像的那个：[{name, match, score}]（低于 threshold 的 match=None）；
    不给 → 名单内部互相比，把像的归成组：[{canonical, members, min_score}]（只返回 2 个以上的组·canonical 取出现最多 / 最长的写法）。
    分数是参考：建议把结果给人确认后再合并，别直接改数据。"""
    items = [str(x) for x in names if x not in (None, "")]
    if candidates is not None:
        cands = [str(x) for x in candidates if x not in (None, "")]
        normc = [norm_name(c) for c in cands]
        out = []
        for nm in items:
            best, score = None, 0.0
            nn = norm_name(nm)
            for c, cn in zip(cands, normc, strict=False):
                s = 100.0 if nn and nn == cn else similar(nm, c)
                if s > score:
                    best, score = c, s
            out.append({"name": nm, "match": best if score >= threshold else None, "score": round(score, 1)})
        return out
    uniq = list(dict.fromkeys(items))
    if len(uniq) > 6000:
        raise ValueError("名称太多（上限 6000 个不同写法），请先按地区或首字分批")
    freq = Counter(items)
    parent = list(range(len(uniq)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    norms = [norm_name(u) for u in uniq]
    low: dict[tuple[int, int], float] = {}
    try:
        from rapidfuzz import fuzz, process
        mat = process.cdist(norms, norms, scorer=fuzz.WRatio, score_cutoff=threshold)
        pairs = [(i, j, float(mat[i][j])) for i in range(len(uniq)) for j in range(i + 1, len(uniq))
                 if mat[i][j] >= threshold or (norms[i] and norms[i] == norms[j])]
    except ImportError:
        if len(uniq) > 1500:
            raise ValueError("名称太多（这台环境上限 1500 个）") from None
        pairs = [(i, j, similar(uniq[i], uniq[j])) for i in range(len(uniq)) for j in range(i + 1, len(uniq))]
        pairs = [p for p in pairs if p[2] >= threshold]
    for i, j, s in pairs:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[ri] = rj
        low[(min(i, j), max(i, j))] = s
    groups: dict[int, list[int]] = defaultdict(list)
    for i in range(len(uniq)):
        groups[find(i)].append(i)
    out = []
    for members in groups.values():
        if len(members) < 2:
            continue
        names_g = [uniq[i] for i in members]
        canon = max(names_g, key=lambda x: (freq[x], bool(_CJK.search(x)), len(x)))
        scores = [s for (i, j), s in low.items() if i in members and j in members]
        out.append({"canonical": canon, "members": names_g, "min_score": round(min(scores) if scores else 100.0, 1)})
    out.sort(key=lambda g: -len(g["members"]))
    return out


_ADDR: dict[str, Any] = {}
_PROV_TRIM = re.compile(r"(壮族自治区|回族自治区|维吾尔自治区|自治区|特别行政区|省|市)$")
_CITY_TRIM = re.compile(r"(市|地区|盟|自治州)$")
_NO_TRIM = re.compile(r"$^")
_MUNI = ("11", "12", "31", "50")
_PLACEHOLDER = ("市辖区", "县", "省直辖县级行政区划", "自治区直辖县级行政区划")


def _addr_table(path: str | None = None) -> dict[str, Any]:
    """行政区划表（cpca 包随带的 adcodes.csv·只读它的数据，不导入那个包）。"""
    if _ADDR.get("path") == (path or "") and _ADDR.get("ok"):
        return _ADDR
    if path is None:
        import importlib.util
        spec = importlib.util.find_spec("cpca")
        if spec is None or not spec.submodule_search_locations:
            raise RuntimeError("这台环境没有行政区划数据")
        path = os.path.join(list(spec.submodule_search_locations)[0], "resources", "adcodes.csv")
    entries: dict[str, dict[str, str]] = {}
    names: dict[str, list[str]] = defaultdict(list)
    with open(path, encoding="utf-8") as fh:
        for rec in csv.DictReader(fh):
            code, name = str(rec.get("adcode") or "")[:6], str(rec.get("name") or "").strip()
            if len(code) != 6 or not name or code in entries:
                continue
            rank = 0 if code.endswith("0000") else (1 if code.endswith("00") else 2)
            entries[code] = {"code": code, "name": name, "rank": str(rank)}
            if name in _PLACEHOLDER:                 # 「市辖区」这类占位名只留编码、不拿来匹配地址
                continue
            keys = {name}
            short = (_PROV_TRIM if rank == 0 else _CITY_TRIM if rank == 1 else _NO_TRIM).sub("", name)
            if len(short) >= 2:
                keys.add(short)
            for k in keys:
                names[k].append(code)
    _ADDR.clear()
    _ADDR.update({"path": path if path else "", "ok": True, "entries": entries, "names": dict(names),
                  "maxlen": max(len(k) for k in names)})
    return _ADDR


def split_address(addrs: Any, table: str | None = None) -> list[dict[str, Any]]:
    """地址拆省 / 市 / 区：['广州市天河区体育西路1号', '浙江杭州西湖区…'] → [{省, 市, 区, 地址, adcode}]（认不出的留空）。
    只写了市或区也会往上补省；同名的区县（如多个「朝阳区」）没有省市就不猜。直辖市的「市」填直辖市本身。"""
    tb = _addr_table(table)
    ent, names, maxlen = tb["entries"], tb["names"], tb["maxlen"]
    single = isinstance(addrs, str)
    out = []
    for raw in ([addrs] if single else list(addrs)):
        s = unicodedata.normalize("NFKC", str(raw or "")).replace(" ", "")
        hits: list[tuple[int, int, str]] = []          # (起点, 长度, 名字)
        i = 0
        while i < len(s):
            got = None
            for ln in range(min(maxlen, len(s) - i), 1, -1):
                if s[i:i + ln] in names:
                    got = (i, ln, s[i:i + ln])
                    break
            if got:
                hits.append(got)
                i += got[1]
            else:
                i += 1
        prov = city = county = None
        end = 0
        for pos, ln, nm in hits:
            codes = names[nm]
            for code in sorted(codes, key=lambda c: (c[:2] != (prov or "")[:2], ent[c]["rank"])):
                rank = int(ent[code]["rank"])
                if rank == 0 and prov is None and city is None and county is None:
                    prov, end = code, pos + ln
                    break
                if rank == 1 and city is None and county is None and (prov is None or code[:2] == prov[:2]):
                    if prov is None and len([c for c in codes if ent[c]["rank"] == "1"]) > 1:
                        continue
                    city, end = code, pos + ln
                    break
                if rank == 2 and county is None:
                    if city is not None and code[:4] != city[:4]:
                        continue
                    if prov is not None and code[:2] != prov[:2]:
                        continue
                    if prov is None and city is None and len([c for c in codes if ent[c]["rank"] == "2"]) > 1:
                        continue
                    county, end = code, pos + ln
                    break
        if county and not city:
            c4 = county[:4] + "00"
            city = c4 if c4 in ent else None
        if (city or county) and not prov:
            p2 = (city or county)[:2] + "0000"
            prov = p2 if p2 in ent else None
        pname = ent[prov]["name"] if prov else ""
        cname = ent[city]["name"] if city else ""
        if prov and prov[:2] in _MUNI:
            cname = pname                            # 直辖市：市 = 直辖市本身
        elif cname in _PLACEHOLDER:
            cname = ent[county]["name"] if county else ""   # 省直辖的县级市（如潜江市）：市 = 它自己
        out.append({"省": pname, "市": cname, "区": ent[county]["name"] if county else "", "地址": s[end:] if hits else s,
                    "adcode": (county or city or prov or "")})
    return out[0] if single else out


def region_counts(addrs: Any, level: str = "省", table: str | None = None) -> list[tuple[str, int]]:
    """按省（或市、区）数一数有多少条 → [(名字, 条数), …]，认不出的记「未识别」。画分布用条形图（不画地图）。"""
    c: Counter[str] = Counter(r.get(level) or "未识别" for r in split_address(list(addrs), table))
    return c.most_common()


def pinyin(text: Any, style: str = "plain", sep: str = " ") -> str:
    """汉字转拼音：plain → zhang san；tone → zhāng sān；initials → zs；title → Zhang San。非汉字原样保留。"""
    import pypinyin
    s = str(text or "")
    if style == "initials":
        return "".join(pypinyin.lazy_pinyin(s, style=pypinyin.Style.FIRST_LETTER))
    if style == "tone":
        return sep.join(x[0] for x in pypinyin.pinyin(s, style=pypinyin.Style.TONE))
    words = pypinyin.lazy_pinyin(s)
    if style == "title":
        return sep.join(w[:1].upper() + w[1:] for w in words)
    return sep.join(words)


def name_en(name: Any) -> str:
    """中文人名 / 公司名 → 英文界面显示用的拼音（姓在前、首字母大写）：张三 → Zhang San。"""
    return pinyin(name, style="title")


def pinyin_sort(items: Any, key: Any = None) -> list[Any]:
    """按拼音排序（中文名单按 A~Z）。key：取排序文字的函数（默认元素本身）。"""
    import pypinyin
    get = key or (lambda x: x)
    return sorted(list(items), key=lambda x: [w.lower() for w in pypinyin.lazy_pinyin(str(get(x) or ""))])


# ── 图纸：面积 ───────────────────────────────────────────────────────────────
_UNIT_M = {1: 0.0254, 2: 0.3048, 4: 0.001, 5: 0.01, 6: 1.0, 14: 0.1, 3: 1609.344, 7: 1000.0, 8: 0.0254e-6,
           9: 0.0254e-3, 10: 0.9144}


def _shoelace(pts: list[tuple[float, float]]) -> float:
    n = len(pts)
    if n < 3:
        return 0.0
    return sum(pts[i][0] * pts[(i + 1) % n][1] - pts[(i + 1) % n][0] * pts[i][1] for i in range(n)) / 2.0


def _inside(x: float, y: float, poly: list[tuple[float, float]]) -> bool:
    c = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-300) + xi:
            c = not c
        j = i
    return c


def cad_areas(path: str, layers: Any = None, min_area: float = 0.0, unit: str | None = None,
              name_layers: Any = None, max_shapes: int = 20000) -> dict[str, Any]:
    """图纸（DXF / DWG）里闭合图形的面积：闭合多段线、圆、椭圆、填充（扣掉孔洞）。
    每个图形给 面积（图纸单位²）、面积_m2（图纸写了单位或传 unit="mm"/"cm"/"m" 时）、周长、中心点，
    以及落在它里面的文字（房间名 / 地块号·取包含它的最小那个图形）。layers / name_layers 限定图层。
    返回 {"unit", "to_m2", "shapes": [...], "skipped": n}。图纸单位没写又没传 unit 时 面积_m2 为空，汇报时要说明单位。"""
    import lucia
    from ezdxf import path as ezpath
    doc, msp = lucia.read_cad(path)
    want = {str(x) for x in layers} if layers else None
    tlay = {str(x) for x in name_layers} if name_layers else None
    factor = {"mm": 0.001, "cm": 0.01, "m": 1.0, "km": 1000.0, "in": 0.0254, "ft": 0.3048}.get(str(unit or "").lower())
    unit_name = str(unit or "")
    if factor is None:
        code = int(doc.header.get("$INSUNITS", 0) or 0)
        factor = _UNIT_M.get(code)
        unit_name = {4: "mm", 5: "cm", 6: "m", 1: "in", 2: "ft", 14: "dm"}.get(code, "") if factor else ""
    shapes: list[dict[str, Any]] = []
    skipped = 0
    for e in msp:
        if len(shapes) >= max_shapes:
            skipped += 1
            continue
        t = e.dxftype()
        lay = str(e.dxf.get("layer", ""))
        if want is not None and lay not in want:
            continue
        try:
            if t in ("LWPOLYLINE", "POLYLINE"):
                closed = bool(e.closed) if t == "LWPOLYLINE" else bool(e.is_closed)
                if not closed:
                    continue
                pts = [(p.x, p.y) for p in ezpath.make_path(e).flattening(0.01)]
                if len(pts) > 1 and pts[0] == pts[-1]:
                    pts = pts[:-1]
                area = abs(_shoelace(pts))
                perim = sum(math.dist(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts)))
            elif t == "CIRCLE":
                r = float(e.dxf.radius)
                area, perim = math.pi * r * r, 2 * math.pi * r
                c0 = e.dxf.center
                pts = [(c0.x + r * math.cos(k * math.pi / 32), c0.y + r * math.sin(k * math.pi / 32)) for k in range(64)]
            elif t == "ELLIPSE":
                if abs((e.dxf.end_param - e.dxf.start_param) - 2 * math.pi) > 1e-6:
                    continue
                pts = [(p.x, p.y) for p in e.flattening(0.01)]
                area = abs(_shoelace(pts))
                perim = sum(math.dist(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts)))
            elif t == "HATCH":
                rings = []
                for p in ezpath.from_hatch(e):
                    ring = [(v.x, v.y) for v in p.flattening(0.01)]
                    if len(ring) >= 3:
                        rings.append(ring)
                if not rings:
                    continue
                rings.sort(key=lambda r: -abs(_shoelace(r)))
                pts = rings[0]
                area = abs(_shoelace(pts)) - sum(abs(_shoelace(r)) for r in rings[1:] if _inside(r[0][0], r[0][1], pts))
                perim = sum(math.dist(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts)))
            else:
                continue
        except Exception:  # noqa: BLE001 - 个别坏图形跳过，不让整张图算不出
            skipped += 1
            continue
        if area <= min_area or len(pts) < 3:
            continue
        cx = sum(p[0] for p in pts) / len(pts)
        cy = sum(p[1] for p in pts) / len(pts)
        shapes.append({"id": str(e.dxf.handle), "type": t, "layer": lay, "area": round(area, 6),
                       "area_m2": round(area * factor * factor, 4) if factor else None, "perimeter": round(perim, 6),
                       "center": [round(cx, 3), round(cy, 3)], "names": [], "_pts": pts})
    order = sorted(range(len(shapes)), key=lambda i: shapes[i]["area"])
    for e in msp.query("TEXT MTEXT"):
        if tlay is not None and str(e.dxf.get("layer", "")) not in tlay:
            continue
        try:
            ins = e.dxf.insert
            txt = e.plain_text() if e.dxftype() == "MTEXT" else str(e.dxf.text)
        except Exception:  # noqa: BLE001
            continue
        txt = " ".join(str(txt).split())[:60]
        if not txt:
            continue
        for i in order:
            if _inside(ins.x, ins.y, shapes[i]["_pts"]):
                shapes[i]["names"].append(txt)
                break
    for s in shapes:
        s.pop("_pts", None)
    return {"unit": unit_name or "图纸单位", "to_m2": (factor * factor) if factor else None, "shapes": shapes,
            "skipped": skipped}


# ── 路线 / 指派 / 网络 ──────────────────────────────────────────────────────────
def _haversine(a: Any, b: Any) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371.0088 * math.asin(math.sqrt(h))


def route(points: Any, start: int = 0, round_trip: bool = True, geo: bool = False, dist: Any = None,
          max_passes: int = 50) -> dict[str, Any]:
    """配送 / 拜访顺序（旅行商近似：最近邻起步 + 2-opt 改进）。
    points：[(x, y), …]；geo=True 时是 (纬度, 经度)、距离按公里。dist：直接给距离矩阵（比如实际路程）。
    返回 {"order": [点的下标…], "distance": 总距离}。几百个点以内秒出；结果是好的近似，不保证绝对最短。"""
    n = len(dist) if dist is not None else len(points)
    if n == 0:
        return {"order": [], "distance": 0.0}
    if n > 3000:
        raise ValueError("点太多（上限 3000 个）")
    if dist is not None:
        dm = [[float(x) for x in row] for row in dist]
    else:
        pts = [tuple(float(c) for c in p[:2]) for p in points]
        f = _haversine if geo else math.dist
        dm = [[f(pts[i], pts[j]) for j in range(n)] for i in range(n)]
    left = set(range(n)) - {start}
    tour = [start]
    while left:
        cur = tour[-1]
        nxt = min(left, key=lambda j: dm[cur][j])
        tour.append(nxt)
        left.remove(nxt)

    def length(t: list[int]) -> float:
        s = sum(dm[t[i]][t[i + 1]] for i in range(len(t) - 1))
        return s + (dm[t[-1]][t[0]] if round_trip and len(t) > 1 else 0.0)

    improved, passes = True, 0
    while improved and passes < max_passes:
        improved, passes = False, passes + 1
        for i in range(1, n - 1):
            for k in range(i + 1, n if round_trip else n):
                a, b = tour[i - 1], tour[i]
                c = tour[k]
                d = tour[(k + 1) % n] if (round_trip or k + 1 < n) else None
                old = dm[a][b] + (dm[c][d] if d is not None else 0.0)
                new = dm[a][c] + (dm[b][d] if d is not None else 0.0)
                if new < old - 1e-12:
                    tour[i:k + 1] = reversed(tour[i:k + 1])
                    improved = True
    return {"order": tour, "distance": round(length(tour), 6)}


def assign(cost: Any, maximize: bool = False) -> list[tuple[int, int]]:
    """指派（人↔任务、车↔线路）：给代价矩阵 → 总代价最小（maximize=True 最大）的一一配对 [(行, 列), …]。"""
    from scipy.optimize import linear_sum_assignment
    r, c = linear_sum_assignment([[float(x) for x in row] for row in cost], maximize=maximize)
    return [(int(a), int(b)) for a, b in zip(r, c, strict=False)]


def network_summary(edges: Any, directed: bool = False, top: int = 10, weight: str | None = None) -> dict[str, Any]:
    """关系网络（客户之间、上下游供应商）：edges=[(甲, 乙) 或 (甲, 乙, 权重)…]。
    返回 节点 / 连线数、连通的几块、联系最多的（度）、最关键的中间人（介数·点多时抽样）、自然分成的几个圈子。"""
    import networkx as nx
    g = nx.DiGraph() if directed else nx.Graph()
    for e in edges:
        e = list(e)
        if len(e) >= 3 and weight is None:
            g.add_edge(str(e[0]), str(e[1]), weight=to_number(e[2]) or 1.0)
        elif len(e) >= 2:
            g.add_edge(str(e[0]), str(e[1]))
    n = g.number_of_nodes()
    if n == 0:
        return {"nodes": 0, "edges": 0}
    und = g.to_undirected() if directed else g
    comps = sorted(nx.connected_components(und), key=len, reverse=True)
    deg = sorted(dict(g.degree()).items(), key=lambda kv: -kv[1])[:top]
    k = None if n <= 1500 else 300
    btw = nx.betweenness_centrality(g, k=k, seed=0) if n > 2 else {}
    out: dict[str, Any] = {"nodes": n, "edges": g.number_of_edges(), "components": len(comps),
                           "largest_component": len(comps[0]), "most_connected": deg,
                           "key_brokers": sorted(btw.items(), key=lambda kv: -kv[1])[:top]}
    if n <= 5000 and und.number_of_edges():
        from networkx.algorithms.community import greedy_modularity_communities
        out["communities"] = [sorted(c)[:50] for c in greedy_modularity_communities(und)][:20]
    return out
