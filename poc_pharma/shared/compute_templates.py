"""计算沙箱·出厂预置分析模板。

八个常用分析：客户分层（RFM）/ 库存 ABC 分类 / 安全库存 / 同比环比 / 二八分析 / 毛利 / 账龄 / 漏斗。
每个模板 = 一段**固定程序**（不是 AI 写的）+ 参数说明 + 三语「怎么算的」+ 版本号。同事用法：
  compute_sandbox(use="tpl:rfm", params={"customer": "客户名称", ...}, inputs=["upload:latest"], purpose=...)
main（compute_api）照旧走静态检查 → 一次性计算容器 → 价格红线闸 → 留痕，只是程序取自这里、参数写成 `_lucia_params.json` 交进去。

为什么只用标准库 + openpyxl：计算镜像里也有 pandas，但模板要在开发机上起**真作业代理**端到端测（
test_compute_templates_1115），开发机没装 pandas；纯标准库还更省内存、行为不随 pandas 升级漂移（「模板记工具版本」：模
板自己的版本号 + 运行时工具版本一起记）。

模板程序和 AI 写的程序同等对待（静态检查、笼子、出口价格红线闸一样不少）；唯一多信一点的是它打印的协议行（`LUCIA_USED
/ LUCIA_CHECK / LUCIA_WARN / LUCIA_ERR`）：只有程序指纹与本表一致时，main 才把「自检通过」当成模板自检。

毛利模板（sensitive=True）只有老板 / 经理能用（出厂价可见性）；输出表的金额列照常过 compute_guard（受管制行置空）。
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

LANGS = ("zh", "en", "ms")
PARAMS_FILE = "_lucia_params.json"

# ── 所有模板共用的前半段（读表 / 认列 / 认数字与日期 / 协议行 / 自检）──────────────────────────
PRELUDE = r'''
import csv
import io
import json
import math
import re
import statistics
from collections import OrderedDict, defaultdict
from datetime import date, datetime, timedelta

import lucia

P = {}
for _p in lucia.inputs():
    if _p.endswith("_lucia_params.json"):
        with open(_p, encoding="utf-8") as _fh:
            P = json.load(_fh)
LANG = P.get("_lang") if P.get("_lang") in ("zh", "en", "ms") else "zh"
BAD = {}
BAD_N = {}
SKIP = {"n": 0}


def L(d):
    return d.get(LANG) or d["zh"]


def say(tag, **kw):
    print(tag + " " + json.dumps(kw, ensure_ascii=False, default=str))


def fail(kind, **kw):
    say("LUCIA_ERR", kind=kind, **kw)
    raise SystemExit(2)


def _json_rows(obj, depth=0):
    if depth > 4:
        return []
    if isinstance(obj, list):
        if obj and all(isinstance(x, dict) for x in obj[:50]):
            return obj
        return []
    if isinstance(obj, dict):
        for v in obj.values():
            got = _json_rows(v, depth + 1)
            if got:
                return got
    return []


def _fname(p):
    return p.replace("\\", "/").rsplit("/", 1)[-1]


def load_rows():
    files = [p for p in lucia.inputs() if not p.endswith("_lucia_params.json")]
    if not files:
        fail("no_input")
    p = files[0]
    low = p.lower()
    if low.endswith((".xlsx", ".xlsm")):
        import openpyxl
        try:
            wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
        except Exception:
            fail("bad_excel", file=_fname(p))
        sheet = P.get("sheet")
        ws = wb[sheet] if sheet and sheet in wb.sheetnames else wb.worksheets[0]
        head, rows = None, []
        for r in ws.iter_rows(values_only=True):
            if head is None:
                if r and any(v is not None and str(v).strip() for v in r):
                    head = [str(v).strip() if v is not None and str(v).strip() else "col" + str(i + 1)
                            for i, v in enumerate(r)]
                continue
            if not r or all(v is None or str(v).strip() == "" for v in r):
                continue
            rows.append({head[i]: r[i] for i in range(min(len(head), len(r)))})
        return rows, head or []
    if low.endswith(".json"):
        with open(p, encoding="utf-8") as fh:
            obj = json.load(fh)
        rows = _json_rows(obj)
        cols = list(OrderedDict.fromkeys(str(k) for r in rows for k in r))
        return [{str(k): v for k, v in r.items()} for r in rows], cols
    if not low.endswith((".csv", ".tsv", ".txt")):
        fail("bad_type", file=_fname(p))
    with open(p, "rb") as fh:
        raw = fh.read()
    txt = None
    for enc in ("utf-8-sig", "gb18030"):
        try:
            txt = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if txt is None:
        fail("encoding", file=_fname(p))
    first = txt.split("\n", 1)[0]
    delim = "\t" if first.count("\t") > first.count(",") else ","
    head, rows, extra = None, [], []
    for i, r in enumerate(csv.reader(io.StringIO(txt), delimiter=delim), start=1):
        if head is None:
            if any(x.strip() for x in r):
                head = [x.strip() or "col" + str(j + 1) for j, x in enumerate(r)]
            continue
        if not any(x.strip() for x in r):
            continue
        if len(r) > len(head) and len(extra) < 5:
            extra.append(i)
        rows.append({head[j]: r[j] for j in range(min(len(head), len(r)))})
    if extra:
        say("LUCIA_WARN", kind="extra_fields", rows=extra)
    return rows, head or []


def col(role, aliases, cols, required=True, avoid=()):
    want = str(P.get(role) or "").strip()
    if want:
        for c in cols:
            if c == want or c.strip().lower() == want.lower():
                return c
        fail("col_missing", col=want, role=role, have=cols[:40])
    for a in aliases:
        for c in cols:
            if c.strip().lower() == a.lower():
                return c
    for a in aliases:
        for c in cols:
            low = c.strip().lower()
            if a.lower() in low and not any(x in low for x in avoid):
                return c
    if required:
        fail("col_unknown", role=role, have=cols[:40])
    return None


_STRIP = re.compile(r"[,\s¥￥$€]|元|RM|MYR|USD|CNY|RMB", re.I)
_NULLS = ("", "-", "—", "N/A", "NA", "null", "None", "nan")


def _bad(colname, rowno, raw):
    b = BAD.setdefault(colname, [])
    if len(b) < 5:
        b.append([rowno, str(raw)[:30]])
    BAD_N[colname] = BAD_N.get(colname, 0) + 1


def num(v, colname="", rowno=0):
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return None if isinstance(v, float) and (math.isnan(v) or math.isinf(v)) else float(v)
    s = str(v).strip()
    if s in _NULLS:
        return None
    neg = s.startswith("(") and s.endswith(")")
    s2 = _STRIP.sub("", s.strip("()"))
    pct = s2.endswith("%")
    if pct:
        s2 = s2[:-1]
    try:
        x = float(s2)
    except ValueError:
        _bad(colname, rowno, s)
        return None
    if math.isnan(x) or math.isinf(x):
        _bad(colname, rowno, s)
        return None
    if pct:
        x = x / 100
    return -x if neg else x


_D1 = re.compile(r"^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})")
_D2 = re.compile(r"^(\d{4})[-/.年](\d{1,2})月?$")
_D3 = re.compile(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})")


def dt(v, colname="", rowno=0):
    if isinstance(v, datetime):
        return v.replace(tzinfo=None)
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day)
    if isinstance(v, (int, float)) and not isinstance(v, bool) and 20000 < v < 80000:
        return datetime(1899, 12, 30) + timedelta(days=float(v))
    s = str(v or "").strip()
    if not s or s in _NULLS:
        return None
    try:
        m = _D1.match(s)
        if m:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = _D2.match(s)
        if m:
            return datetime(int(m.group(1)), int(m.group(2)), 1)
        m = _D3.match(s)
        if m:
            a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            return datetime(y, a, b) if b > 12 else datetime(y, b, a)
    except ValueError:
        pass
    _bad(colname, rowno, s)
    return None


def text(v):
    return "" if v is None else str(v).strip()


def param_num(name, default, lo, hi):
    x = num(P.get(name))
    if x is None:
        return default
    return max(lo, min(hi, x))


def param_date(name):
    v = P.get(name)
    if not v:
        return None
    d = dt(v, name, 0)
    if d is None:
        fail("bad_param", name=name, value=str(v)[:30])
    return d


def r2(x):
    return None if x is None else round(x, 2)


def check(what, expected, actual, tol=0.005):
    e, a = float(expected or 0), float(actual or 0)
    ok = abs(e - a) <= max(0.01, abs(e) * tol)
    say("LUCIA_CHECK", what=what, expected=round(e, 2), actual=round(a, 2), ok=ok)


def finish(used, rows_in):
    if BAD_N:
        say("LUCIA_WARN", kind="bad_values", cols={k: {"n": BAD_N[k], "samples": BAD.get(k, [])} for k in BAD_N})
    if SKIP["n"]:
        say("LUCIA_WARN", kind="skipped_rows", n=SKIP["n"])
    say("LUCIA_USED", cols=used, rows=rows_in)
'''


@dataclass(frozen=True)
class Template:
    tid: str
    version: str
    title: dict[str, str]
    summary: str                      # 一句话（给同事看的工具说明里用·中文）
    params: dict[str, str]            # 参数名 → 说明（中文·给同事）
    explain: dict[str, str]           # 三语「怎么算的」·{占位}=实际用到的列 / 参数
    body: str
    sensitive: bool = False
    aliases: dict[str, tuple[str, ...]] = field(default_factory=dict)


_RFM = r'''
rows, cols = load_rows()
c_cust = col("customer", ("客户", "客户名称", "customer", "client", "pelanggan"), cols)
c_date = col("date", ("日期", "下单日期", "订单日期", "date", "order date", "tarikh"), cols)
c_amt = col("amount", ("金额", "销售额", "订单金额", "amount", "sales", "revenue", "jumlah", "amaun"), cols)
last, cnt, money = {}, defaultdict(int), defaultdict(float)
total = 0.0
for i, r in enumerate(rows, start=2):
    c, d, a = text(r.get(c_cust)), dt(r.get(c_date), c_date, i), num(r.get(c_amt), c_amt, i)
    if not c or d is None or a is None:
        SKIP["n"] += 1
        continue
    last[c] = max(last.get(c, d), d)
    cnt[c] += 1
    money[c] += a
    total += a
if not last:
    fail("no_rows")
as_of = param_date("as_of") or max(last.values())
R = {c: max(0, (as_of - last[c]).days) for c in last}
avgR, avgF, avgM = statistics.mean(R.values()), statistics.mean(cnt.values()), statistics.mean(money.values())
SEG = {(1, 1, 1): {"zh": "重要价值客户", "en": "Important value", "ms": "Nilai penting"},
       (0, 1, 1): {"zh": "重要保持客户", "en": "Important retain", "ms": "Kekal penting"},
       (1, 0, 1): {"zh": "重要发展客户", "en": "Important develop", "ms": "Bangun penting"},
       (0, 0, 1): {"zh": "重要挽留客户", "en": "Important win-back", "ms": "Tarik balik penting"},
       (1, 1, 0): {"zh": "一般价值客户", "en": "General value", "ms": "Nilai biasa"},
       (0, 1, 0): {"zh": "一般保持客户", "en": "General retain", "ms": "Kekal biasa"},
       (1, 0, 0): {"zh": "一般发展客户", "en": "General develop", "ms": "Bangun biasa"},
       (0, 0, 0): {"zh": "一般挽留客户", "en": "General win-back", "ms": "Tarik balik biasa"}}
H = L({"zh": ["客户", "最近购买日期", "距今天数", "购买次数", "金额合计", "分层"],
       "en": ["Customer", "Last purchase", "Days since", "Orders", "Total amount", "Segment"],
       "ms": ["Pelanggan", "Pembelian terakhir", "Hari sejak", "Bil. pesanan", "Jumlah amaun", "Segmen"]})
detail, seg_n, seg_m = [], defaultdict(int), defaultdict(float)
for c in sorted(last, key=lambda k: -money[k]):
    key = (int(R[c] <= avgR), int(cnt[c] >= avgF), int(money[c] >= avgM))
    s = L(SEG[key])
    seg_n[s] += 1
    seg_m[s] += money[c]
    detail.append([c, last[c].strftime("%Y-%m-%d"), R[c], cnt[c], r2(money[c]), s])
lucia.save_table(detail, L({"zh": "客户分层明细", "en": "RFM_detail", "ms": "Segmen_pelanggan"}), columns=H)
order = [L(SEG[k]) for k in SEG if L(SEG[k]) in seg_n]
H2 = L({"zh": ["分层", "客户数", "金额合计", "金额占比(%)"], "en": ["Segment", "Customers", "Total amount", "Amount share (%)"],
        "ms": ["Segmen", "Bil. pelanggan", "Jumlah amaun", "Bahagian amaun (%)"]})
summ = [[s, seg_n[s], r2(seg_m[s]), r2(seg_m[s] / total * 100 if total else 0)] for s in order]
lucia.save_table(summ, L({"zh": "客户分层汇总", "en": "RFM_summary", "ms": "Ringkasan_segmen"}), columns=H2)
lucia.save_chart_spec({"type": "bar", "title": L({"zh": "各分层客户数", "en": "Customers by segment", "ms": "Pelanggan ikut segmen"}),
                       "x": order, "series": [{"name": H2[1], "unit": "", "values": [seg_n[s] for s in order]}]},
                      L({"zh": "客户分层图", "en": "RFM_chart", "ms": "Carta_segmen"}))
check("segments_total", total, sum(seg_m.values()))
print("customers", len(last), "as_of", as_of.strftime("%Y-%m-%d"))
for s in order:
    print(s, seg_n[s])
finish({"customer": c_cust, "date": c_date, "amount": c_amt, "as_of": as_of.strftime("%Y-%m-%d")}, len(rows))
'''

_ABC = r'''
rows, cols = load_rows()
c_item = col("item", ("产品", "产品名称", "商品", "物料", "品名", "item", "product", "sku", "produk"), cols)
c_val = col("value", ("金额", "库存金额", "销售额", "value", "amount", "sales", "nilai", "jumlah"), cols, required=False)
c_qty = c_up = None
if c_val is None:
    c_qty = col("qty", ("数量", "库存", "qty", "quantity", "stock", "kuantiti"), cols)
    c_up = col("unit_value", ("单价", "成本价", "unit price", "unit cost", "harga"), cols)
a_cut = param_num("a_pct", 80, 1, 99)
b_cut = max(a_cut, param_num("b_pct", 95, 1, 100))
val = defaultdict(float)
total = 0.0
for i, r in enumerate(rows, start=2):
    it = text(r.get(c_item))
    if c_val is not None:
        v = num(r.get(c_val), c_val, i)
    else:
        q, u = num(r.get(c_qty), c_qty, i), num(r.get(c_up), c_up, i)
        v = None if q is None or u is None else q * u
    if not it or v is None or v < 0:
        SKIP["n"] += 1
        continue
    val[it] += v
    total += v
if not val or total <= 0:
    fail("no_rows")
vname = c_val or L({"zh": "金额", "en": "Amount", "ms": "Amaun"})
H = L({"zh": ["项目", vname, "占比(%)", "累计占比(%)", "类别"], "en": ["Item", vname, "Share (%)", "Cumulative (%)", "Class"],
       "ms": ["Item", vname, "Bahagian (%)", "Kumulatif (%)", "Kelas"]})
detail, cum = [], 0.0
cls_n, cls_v = defaultdict(int), defaultdict(float)
for it in sorted(val, key=lambda k: -val[k]):
    before = cum
    cum += val[it] / total * 100
    k = "A" if before < a_cut else ("B" if before < b_cut else "C")
    cls_n[k] += 1
    cls_v[k] += val[it]
    detail.append([it, r2(val[it]), r2(val[it] / total * 100), r2(cum), k])
lucia.save_table(detail, L({"zh": "ABC分类明细", "en": "ABC_detail", "ms": "Kelas_ABC"}), columns=H)
H2 = L({"zh": ["类别", "项目数", "项目数占比(%)", vname, "金额占比(%)"], "en": ["Class", "Items", "Items share (%)", vname, "Amount share (%)"],
        "ms": ["Kelas", "Bil. item", "Bahagian item (%)", vname, "Bahagian amaun (%)"]})
n = len(val)
summ = [[k, cls_n[k], r2(cls_n[k] / n * 100), r2(cls_v[k]), r2(cls_v[k] / total * 100)] for k in ("A", "B", "C") if cls_n[k]]
lucia.save_table(summ, L({"zh": "ABC分类汇总", "en": "ABC_summary", "ms": "Ringkasan_ABC"}), columns=H2)
lucia.save_chart_spec({"type": "bar", "title": L({"zh": "ABC 各类项目数", "en": "Items per ABC class", "ms": "Item ikut kelas ABC"}),
                       "x": [s[0] for s in summ], "series": [{"name": H2[1], "unit": "", "values": [s[1] for s in summ]}]},
                      L({"zh": "ABC分类图", "en": "ABC_chart", "ms": "Carta_ABC"}))
check("classes_total", total, sum(cls_v.values()))
print("items", n, "A", cls_n["A"], "B", cls_n["B"], "C", cls_n["C"])
finish({"item": c_item, "value": c_val, "qty": c_qty, "unit_value": c_up, "a_pct": a_cut, "b_pct": b_cut}, len(rows))
'''

_SAFETY = r'''
rows, cols = load_rows()
c_item = col("item", ("产品", "产品名称", "商品", "物料", "item", "product", "sku", "produk"), cols)
c_date = col("date", ("日期", "出库日期", "销售日期", "date", "tarikh"), cols)
c_qty = col("qty", ("数量", "出库数量", "销量", "qty", "quantity", "kuantiti"), cols)
c_stock = col("stock", ("当前库存", "库存", "stock", "on hand", "stok"), cols, required=False)
if c_stock == c_qty:
    c_stock = None
lead = param_num("lead_time_days", 7, 1, 365)
sl = param_num("service_level", 0.95, 0.5, 0.999)
if sl > 1:
    sl = sl / 100
Z = [(0.999, 3.09), (0.99, 2.33), (0.98, 2.05), (0.97, 1.88), (0.95, 1.65), (0.9, 1.28), (0.85, 1.04), (0.8, 0.84), (0.0, 0.0)]
z = next(v for k, v in Z if sl >= k)
daily = defaultdict(lambda: defaultdict(float))
stock = {}
total, dmin, dmax = 0.0, None, None
for i, r in enumerate(rows, start=2):
    it, d, q = text(r.get(c_item)), dt(r.get(c_date), c_date, i), num(r.get(c_qty), c_qty, i)
    if not it or d is None or q is None:
        SKIP["n"] += 1
        continue
    day = d.date()
    daily[it][day] += q
    total += q
    dmin = day if dmin is None or day < dmin else dmin
    dmax = day if dmax is None or day > dmax else dmax
    if c_stock:
        s = num(r.get(c_stock), c_stock, i)
        if s is not None:
            stock[it] = (day, s) if it not in stock or day >= stock[it][0] else stock[it]
if not daily:
    fail("no_rows")
ndays = (dmax - dmin).days + 1
H = L({"zh": ["项目", "统计天数", "日均需求", "需求标准差", "安全库存", "再订货点"],
       "en": ["Item", "Days", "Avg daily demand", "Demand std dev", "Safety stock", "Reorder point"],
       "ms": ["Item", "Hari", "Purata permintaan harian", "Sisihan piawai", "Stok keselamatan", "Titik pesanan semula"]})
if c_stock:
    H = H + L({"zh": ["当前库存", "需要补货"], "en": ["On hand", "Reorder now"], "ms": ["Stok semasa", "Perlu pesan"]})
yes, no = L({"zh": "是", "en": "Yes", "ms": "Ya"}), L({"zh": "否", "en": "No", "ms": "Tidak"})
out, back = [], 0.0
for it in sorted(daily):
    series = [daily[it].get(dmin + timedelta(days=k), 0.0) for k in range(ndays)]
    back += sum(series)
    avg = statistics.mean(series)
    sd = statistics.pstdev(series) if ndays > 1 else 0.0
    ss = math.ceil(z * sd * math.sqrt(lead))
    rop = math.ceil(avg * lead + ss)
    row = [it, ndays, r2(avg), r2(sd), ss, rop]
    if c_stock:
        cur = stock.get(it, (None, None))[1]
        row += [cur, (yes if cur <= rop else no) if cur is not None else ""]
    out.append(row)
out.sort(key=lambda x: -x[5])
lucia.save_table(out, L({"zh": "安全库存", "en": "Safety_stock", "ms": "Stok_keselamatan"}), columns=H)
top = out[:20]
lucia.save_chart_spec({"type": "hbar", "title": L({"zh": "再订货点（前 20）", "en": "Reorder point (top 20)", "ms": "Titik pesanan semula (20 teratas)"}),
                       "x": [x[0] for x in top], "series": [{"name": H[5], "unit": "", "values": [x[5] for x in top]}]},
                      L({"zh": "再订货点图", "en": "Reorder_chart", "ms": "Carta_pesanan"}))
check("demand_total", total, back)
print("items", len(out), "days", ndays, "lead_time_days", lead, "service_level", sl, "z", z)
finish({"item": c_item, "date": c_date, "qty": c_qty, "stock": c_stock, "lead_time_days": lead, "service_level": sl,
        "z": z, "from": dmin.isoformat(), "to": dmax.isoformat()}, len(rows))
'''

_YOY = r'''
rows, cols = load_rows()
c_date = col("date", ("日期", "月份", "期间", "date", "month", "period", "tarikh", "bulan"), cols)
c_val = col("value", ("金额", "销售额", "数量", "value", "amount", "sales", "revenue", "jumlah", "nilai"), cols)
c_grp = col("group", (), cols, required=False) if P.get("group") else None
gran = "quarter" if str(P.get("granularity") or "").lower() in ("quarter", "q", "季度", "suku") else "month"


def key(d):
    return (d.year, (d.month - 1) // 3 + 1) if gran == "quarter" else (d.year, d.month)


def label(k):
    return str(k[0]) + ("Q" + str(k[1]) if gran == "quarter" else "-" + str(k[1]).zfill(2))


def prev(k):
    if gran == "quarter":
        return (k[0] - 1, 4) if k[1] == 1 else (k[0], k[1] - 1)
    return (k[0] - 1, 12) if k[1] == 1 else (k[0], k[1] - 1)


agg = defaultdict(lambda: defaultdict(float))
total = 0.0
for i, r in enumerate(rows, start=2):
    d, v = dt(r.get(c_date), c_date, i), num(r.get(c_val), c_val, i)
    if d is None or v is None:
        SKIP["n"] += 1
        continue
    g = text(r.get(c_grp)) if c_grp else ""
    agg[g][key(d)] += v
    total += v
if not agg:
    fail("no_rows")


def pct(a, b):
    return None if b in (None, 0) or a is None else r2((a - b) / abs(b) * 100)


H = L({"zh": ["期间", c_val, "上期", "环比(%)", "去年同期", "同比(%)"],
       "en": ["Period", c_val, "Previous period", "MoM (%)", "Same period last year", "YoY (%)"],
       "ms": ["Tempoh", c_val, "Tempoh sebelum", "MoM (%)", "Tempoh sama tahun lalu", "YoY (%)"]})
if gran == "quarter":
    H[3] = L({"zh": "环比(%)", "en": "QoQ (%)", "ms": "QoQ (%)"})
if c_grp:
    H = [c_grp] + H
out, back = [], 0.0
for g in sorted(agg):
    s = agg[g]
    for k in sorted(s):
        back += s[k]
        pv, ly = s.get(prev(k)), s.get((k[0] - 1, k[1]))
        row = [label(k), r2(s[k]), r2(pv), pct(s[k], pv), r2(ly), pct(s[k], ly)]
        out.append(([g] if c_grp else []) + row)
lucia.save_table(out, L({"zh": "同比环比", "en": "YoY_MoM", "ms": "YoY_MoM"}), columns=H)
keys = sorted({k for g in agg for k in agg[g]})
series = [{"name": (g or c_val)[:60], "unit": "", "values": [r2(agg[g].get(k)) for k in keys]} for g in sorted(agg)[:8]]
lucia.save_chart_spec({"type": "line", "title": L({"zh": "走势", "en": "Trend", "ms": "Trend"}), "x": [label(k) for k in keys],
                       "series": series}, L({"zh": "走势图", "en": "Trend_chart", "ms": "Carta_trend"}))
check("periods_total", total, back)
print("periods", len(keys), "groups", len(agg), "granularity", gran)
finish({"date": c_date, "value": c_val, "group": c_grp, "granularity": gran}, len(rows))
'''

_PARETO = r'''
rows, cols = load_rows()
c_item = col("item", ("产品", "客户", "项目", "item", "product", "customer", "produk", "pelanggan"), cols)
c_val = col("value", ("金额", "销售额", "数量", "value", "amount", "sales", "revenue", "jumlah", "nilai"), cols)
cut = param_num("cut", 80, 1, 99)
val = defaultdict(float)
total = 0.0
for i, r in enumerate(rows, start=2):
    it, v = text(r.get(c_item)), num(r.get(c_val), c_val, i)
    if not it or v is None or v < 0:
        SKIP["n"] += 1
        continue
    val[it] += v
    total += v
if not val or total <= 0:
    fail("no_rows")
yes, no = L({"zh": "是", "en": "Yes", "ms": "Ya"}), L({"zh": "否", "en": "No", "ms": "Tidak"})
H = L({"zh": ["排名", "项目", c_val, "占比(%)", "累计占比(%)", "属于头部"], "en": ["Rank", "Item", c_val, "Share (%)", "Cumulative (%)", "Top group"],
       "ms": ["Kedudukan", "Item", c_val, "Bahagian (%)", "Kumulatif (%)", "Kumpulan teratas"]})
out, cum, head_n, head_v = [], 0.0, 0, 0.0
for n, it in enumerate(sorted(val, key=lambda k: -val[k]), start=1):
    before = cum
    cum += val[it] / total * 100
    top = before < cut
    if top:
        head_n += 1
        head_v += val[it]
    out.append([n, it, r2(val[it]), r2(val[it] / total * 100), r2(cum), yes if top else no])
lucia.save_table(out, L({"zh": "二八分析", "en": "Pareto", "ms": "Pareto"}), columns=H)
t20 = out[:20]
lucia.save_chart_spec({"type": "bar", "title": L({"zh": "前 20 名", "en": "Top 20", "ms": "20 teratas"}), "x": [x[1] for x in t20],
                       "series": [{"name": c_val[:60], "unit": "", "values": [x[2] for x in t20]}]},
                      L({"zh": "二八分析图", "en": "Pareto_chart", "ms": "Carta_Pareto"}))
check("items_total", total, sum(val.values()))
print("items", len(val), "head_items", head_n, "head_items_pct", r2(head_n / len(val) * 100),
      "head_share_pct", r2(head_v / total * 100), "cut", cut)
finish({"item": c_item, "value": c_val, "cut": cut, "head_items": head_n, "items": len(val)}, len(rows))
'''

_MARGIN = r'''
rows, cols = load_rows()
c_grp = col("group", ("产品", "产品名称", "客户", "品类", "item", "product", "customer", "category", "produk"), cols)
UNIT = ("价", "单位", "unit", "per", "seunit", "harga")
c_rev = col("revenue", ("销售额", "收入", "营收", "金额", "revenue", "sales", "amount", "jualan"), cols, required=False, avoid=UNIT)
c_cost = col("cost", ("成本", "销售成本", "cost", "cogs", "kos"), cols, required=False, avoid=UNIT)
c_qty = c_price = c_ucost = None
if c_rev is None or c_cost is None:
    c_qty = col("qty", ("数量", "销量", "qty", "quantity", "kuantiti"), cols)
    if c_rev is None:
        c_price = col("unit_price", ("单价", "售价", "unit price", "price", "harga"), cols)
    if c_cost is None:
        c_ucost = col("unit_cost", ("单位成本", "成本价", "进价", "unit cost", "kos seunit"), cols)
rev, cost = defaultdict(float), defaultdict(float)
t_rev = t_cost = 0.0
for i, r in enumerate(rows, start=2):
    g = text(r.get(c_grp))
    q = num(r.get(c_qty), c_qty, i) if c_qty else None
    if c_rev:
        rv = num(r.get(c_rev), c_rev, i)
    else:
        up = num(r.get(c_price), c_price, i)
        rv = None if q is None or up is None else q * up
    if c_cost:
        cs = num(r.get(c_cost), c_cost, i)
    else:
        uc = num(r.get(c_ucost), c_ucost, i)
        cs = None if q is None or uc is None else q * uc
    if not g or rv is None or cs is None:
        SKIP["n"] += 1
        continue
    rev[g] += rv
    cost[g] += cs
    t_rev += rv
    t_cost += cs
if not rev:
    fail("no_rows")
H = L({"zh": [c_grp, "销售额", "成本", "毛利", "毛利率(%)"], "en": [c_grp, "Revenue", "Cost", "Gross profit", "Gross margin (%)"],
       "ms": [c_grp, "Jualan", "Kos", "Untung kasar", "Margin kasar (%)"]})
out = []
for g in sorted(rev, key=lambda k: -(rev[k] - cost[k])):
    gp = rev[g] - cost[g]
    out.append([g, r2(rev[g]), r2(cost[g]), r2(gp), r2(gp / rev[g] * 100) if rev[g] else None])
lucia.save_table(out, L({"zh": "毛利分析", "en": "Gross_margin", "ms": "Margin_kasar"}), columns=H)
top = out[:20]
lucia.save_chart_spec({"type": "bar", "title": L({"zh": "毛利（前 20）", "en": "Gross profit (top 20)", "ms": "Untung kasar (20 teratas)"}),
                       "x": [x[0] for x in top], "series": [{"name": H[3], "unit": "", "values": [x[3] for x in top]}]},
                      L({"zh": "毛利图", "en": "Margin_chart", "ms": "Carta_margin"}))
check("revenue_total", t_rev, sum(rev.values()))
check("cost_total", t_cost, sum(cost.values()))
print("groups", len(out), "overall_margin_pct", r2((t_rev - t_cost) / t_rev * 100) if t_rev else None)
finish({"group": c_grp, "revenue": c_rev, "cost": c_cost, "qty": c_qty, "unit_price": c_price, "unit_cost": c_ucost}, len(rows))
'''

_AGING = r'''
rows, cols = load_rows()
c_cust = col("customer", ("客户", "客户名称", "customer", "client", "pelanggan"), cols)
c_date = col("date", ("到期日", "开票日期", "发票日期", "日期", "due date", "invoice date", "date", "tarikh"), cols)
c_amt = col("amount", ("未收金额", "应收金额", "金额", "outstanding", "amount", "balance", "baki", "amaun"), cols)
c_paid = col("paid", (), cols, required=False) if P.get("paid") else None
as_of = param_date("as_of") or datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
raw = P.get("buckets") or [30, 60, 90]
edges = sorted({int(num(x)) for x in raw if num(x) is not None and 0 < num(x) < 3650})[:6] or [30, 60, 90]
names = []
lo = 0
for e in edges:
    names.append(str(lo) + "-" + str(e))
    lo = e + 1
names.append(">" + str(edges[-1]))
unit = L({"zh": "天金额", "en": " days amount", "ms": " hari (amaun)"})
H = [L({"zh": "客户", "en": "Customer", "ms": "Pelanggan"})] + [n + unit for n in names] + [L({"zh": "合计金额", "en": "Total amount", "ms": "Jumlah amaun"})]
per = defaultdict(lambda: [0.0] * len(names))
total = 0.0
for i, r in enumerate(rows, start=2):
    c, d, a = text(r.get(c_cust)), dt(r.get(c_date), c_date, i), num(r.get(c_amt), c_amt, i)
    if c_paid and a is not None:
        p = num(r.get(c_paid), c_paid, i)
        a = a - (p or 0)
    if not c or d is None or a is None or a <= 0:
        SKIP["n"] += 1
        continue
    days = (as_of - d).days
    b = len(names) - 1
    for k, e in enumerate(edges):
        if days <= e:
            b = k
            break
    per[c][b] += a
    total += a
if not per:
    fail("no_rows")
out = [[c] + [r2(x) for x in v] + [r2(sum(v))] for c, v in sorted(per.items(), key=lambda kv: -sum(kv[1]))]
lucia.save_table(out, L({"zh": "账龄分析", "en": "AR_aging", "ms": "Umur_hutang"}), columns=H)
tot_b = [sum(v[k] for v in per.values()) for k in range(len(names))]
lucia.save_chart_spec({"type": "bar", "title": L({"zh": "各账龄段金额", "en": "Amount by aging bucket", "ms": "Amaun ikut tempoh"}),
                       "x": [n + L({"zh": "天", "en": " days", "ms": " hari"}) for n in names],
                       "series": [{"name": L({"zh": "未收金额", "en": "Outstanding amount", "ms": "Amaun tertunggak"}), "unit": "",
                                   "values": [r2(x) for x in tot_b]}]},
                      L({"zh": "账龄图", "en": "Aging_chart", "ms": "Carta_umur"}))
check("buckets_total", total, sum(tot_b))
print("customers", len(per), "as_of", as_of.strftime("%Y-%m-%d"), "buckets", ",".join(names))
finish({"customer": c_cust, "date": c_date, "amount": c_amt, "paid": c_paid, "as_of": as_of.strftime("%Y-%m-%d"),
        "buckets": names}, len(rows))
'''

_FUNNEL = r'''
rows, cols = load_rows()
c_stage = col("stage", ("阶段", "状态", "环节", "stage", "status", "step", "peringkat"), cols)
c_cnt = col("count", (), cols, required=False) if P.get("count") else None
furthest = str(P.get("furthest", "true")).lower() not in ("false", "0", "no", "否")
cnt = OrderedDict()
n_rec = 0
for i, r in enumerate(rows, start=2):
    s = text(r.get(c_stage))
    if not s:
        SKIP["n"] += 1
        continue
    if c_cnt:
        v = num(r.get(c_cnt), c_cnt, i)
        if v is None:
            SKIP["n"] += 1
            continue
    else:
        v = 1
    cnt[s] = cnt.get(s, 0) + v
    n_rec += v
if not cnt:
    fail("no_rows")
order = [str(x) for x in (P.get("stages") or []) if str(x) in cnt]
order += [s for s in sorted(cnt, key=lambda k: -cnt[k]) if s not in order]
reach = []
for k, s in enumerate(order):
    reach.append(sum(cnt[x] for x in order[k:]) if (furthest and not c_cnt) else cnt[s])
H = L({"zh": ["阶段", "数量", "占第一阶段(%)", "环节转化率(%)"], "en": ["Stage", "Count", "Of first stage (%)", "Step conversion (%)"],
       "ms": ["Peringkat", "Bilangan", "Daripada peringkat pertama (%)", "Penukaran langkah (%)"]})
out = []
for k, s in enumerate(order):
    out.append([s, r2(reach[k]), r2(reach[k] / reach[0] * 100) if reach[0] else None,
                r2(reach[k] / reach[k - 1] * 100) if k and reach[k - 1] else None])
lucia.save_table(out, L({"zh": "漏斗分析", "en": "Funnel", "ms": "Corong"}), columns=H)
lucia.save_chart_spec({"type": "hbar", "title": L({"zh": "漏斗", "en": "Funnel", "ms": "Corong"}), "x": order,
                       "series": [{"name": H[1], "unit": "", "values": [r2(x) for x in reach]}]},
                      L({"zh": "漏斗图", "en": "Funnel_chart", "ms": "Carta_corong"}))
check("records_total", n_rec, sum(cnt.values()))
print("stages", len(order), "records", n_rec, "furthest_stage_mode", bool(furthest and not c_cnt))
finish({"stage": c_stage, "count": c_cnt, "stages": order, "furthest": bool(furthest and not c_cnt)}, len(rows))
'''

TEMPLATES: dict[str, Template] = {t.tid: t for t in (
    Template("rfm", "1.0", {"zh": "客户分层（RFM）", "en": "Customer segmentation (RFM)", "ms": "Segmentasi pelanggan (RFM)"},
             "按最近一次购买、购买次数、金额把客户分成 8 层",
             {"customer": "客户列", "date": "日期列", "amount": "金额列", "as_of": "以哪天为准（不填=数据里最晚那天）"},
             {"zh": "每位客户（{customer}）算三样：最近一次购买（{date}）离 {as_of} 多少天、一共买了几次、{amount} 合计；"
                    "三样各和全体客户的平均值比高低，组合成 8 个分层（如三样都好=重要价值客户）。",
              "en": "For each customer ({customer}): days from the last purchase ({date}) to {as_of}, number of orders, and total {amount}. "
                    "Each is compared with the average of all customers; the three high/low results combine into 8 segments.",
              "ms": "Bagi setiap pelanggan ({customer}): bilangan hari dari pembelian terakhir ({date}) hingga {as_of}, bilangan pesanan dan jumlah {amount}. "
                    "Setiap satu dibanding dengan purata semua pelanggan; gabungan tinggi/rendah membentuk 8 segmen."},
             _RFM),
    Template("abc", "1.0", {"zh": "库存 ABC 分类", "en": "ABC inventory classification", "ms": "Klasifikasi inventori ABC"},
             "按金额从大到小累计：前 80% 为 A、到 95% 为 B、其余为 C（界线可改）",
             {"item": "项目列（产品 / 物料）", "value": "金额列（没有就给 qty 与 unit_value）", "qty": "数量列", "unit_value": "单价列",
              "a_pct": "A 类界线 %（默认 80）", "b_pct": "B 类界线 %（默认 95）"},
             {"zh": "按 {item} 把 {value} 加总，从大到小排；累计占比还没到 {a_pct}% 之前的算 A 类，到 {b_pct}% 之前的算 B 类，其余 C 类。",
              "en": "Totals {value} per {item}, sorted from largest; items before the running share reaches {a_pct}% are class A, "
                    "before {b_pct}% class B, the rest class C.",
              "ms": "Jumlahkan {value} bagi setiap {item}, susun dari terbesar; item sebelum bahagian kumulatif mencapai {a_pct}% ialah kelas A, "
                    "sebelum {b_pct}% kelas B, selebihnya kelas C."},
             _ABC),
    Template("safety_stock", "1.0", {"zh": "安全库存与再订货点", "en": "Safety stock & reorder point", "ms": "Stok keselamatan & titik pesanan semula"},
             "按每天出库量的波动算安全库存 = z × 标准差 × √补货天数",
             {"item": "项目列", "date": "日期列", "qty": "出库 / 销售数量列", "stock": "当前库存列（可不给）",
              "lead_time_days": "补货要几天（默认 7）", "service_level": "不断货的把握（默认 0.95）"},
             {"zh": "按 {item} 把 {qty} 按天加总（{from} 到 {to}，没出库的日子算 0），求日均需求和标准差；"
                    "安全库存 = {z} × 标准差 × √{lead_time_days}，再订货点 = 日均需求 × {lead_time_days} + 安全库存（都向上取整）。",
              "en": "Daily totals of {qty} per {item} from {from} to {to} (days without demand count as 0) give the average and standard deviation; "
                    "safety stock = {z} × std dev × √{lead_time_days}, reorder point = average × {lead_time_days} + safety stock (rounded up).",
              "ms": "Jumlah harian {qty} bagi setiap {item} dari {from} hingga {to} (hari tanpa permintaan dikira 0) memberi purata dan sisihan piawai; "
                    "stok keselamatan = {z} × sisihan piawai × √{lead_time_days}, titik pesanan semula = purata × {lead_time_days} + stok keselamatan."},
             _SAFETY),
    Template("yoy_mom", "1.0", {"zh": "同比环比", "en": "YoY / MoM", "ms": "YoY / MoM"},
             "按月（或季度）汇总，算环比（和上一期比）与同比（和去年同期比）",
             {"date": "日期列", "value": "数值列", "group": "分组列（可不给）", "granularity": "month 或 quarter（默认 month）"},
             {"zh": "把 {value} 按 {date} 所在的{granularity}加总（{group}）；环比 =（本期 − 上期）÷ 上期，同比 =（本期 − 去年同期）÷ 去年同期，没有对比期的留空。",
              "en": "Sums {value} by {granularity} of {date} ({group}); period-over-period = (this − previous) ÷ previous, "
                    "year-over-year = (this − same period last year) ÷ that; blank when there is nothing to compare.",
              "ms": "Jumlahkan {value} mengikut {granularity} bagi {date} ({group}); perbandingan tempoh = (kini − sebelum) ÷ sebelum, "
                    "tahun ke tahun = (kini − tempoh sama tahun lalu) ÷ itu; kosong jika tiada perbandingan."},
             _YOY),
    Template("pareto", "1.0", {"zh": "二八分析", "en": "Pareto (80/20) analysis", "ms": "Analisis Pareto (80/20)"},
             "看多少比例的项目贡献了 80%（界线可改）",
             {"item": "项目列（产品 / 客户）", "value": "数值列", "cut": "头部界线 %（默认 80）"},
             {"zh": "按 {item} 把 {value} 加总后从大到小排，累计占比还没到 {cut}% 之前的算头部——一共 {items} 个项目里头部有 {head_items} 个。",
              "en": "Totals {value} per {item}, sorted from largest; items before the running share reaches {cut}% form the top group "
                    "({head_items} of {items} items).",
              "ms": "Jumlahkan {value} bagi setiap {item}, susun dari terbesar; item sebelum bahagian kumulatif mencapai {cut}% ialah kumpulan teratas "
                    "({head_items} daripada {items} item)."},
             _PARETO),
    Template("margin", "1.0", {"zh": "毛利分析", "en": "Gross margin analysis", "ms": "Analisis margin kasar"},
             "按分组算销售额、成本、毛利与毛利率（只有老板 / 经理能用）",
             {"group": "分组列（产品 / 客户 / 品类）", "revenue": "销售额列（没有就给 qty + unit_price）", "cost": "成本列（没有就给 qty + unit_cost）",
              "qty": "数量列", "unit_price": "单价列", "unit_cost": "单位成本列"},
             {"zh": "按 {group} 把销售额（{revenue}）和成本（{cost}）分别加总；毛利 = 销售额 − 成本，毛利率 = 毛利 ÷ 销售额。",
              "en": "Totals revenue ({revenue}) and cost ({cost}) per {group}; gross profit = revenue − cost, gross margin = gross profit ÷ revenue.",
              "ms": "Jumlahkan jualan ({revenue}) dan kos ({cost}) bagi setiap {group}; untung kasar = jualan − kos, margin kasar = untung kasar ÷ jualan."},
             _MARGIN, sensitive=True),
    Template("aging", "1.0", {"zh": "账龄分析", "en": "Accounts receivable aging", "ms": "Analisis umur hutang"},
             "按欠款天数分段（默认 0-30 / 31-60 / 61-90 / 90 天以上）汇总未收金额",
             {"customer": "客户列", "date": "开票日或到期日列", "amount": "未收金额列", "paid": "已收金额列（可不给）",
              "as_of": "以哪天为准（不填=今天）", "buckets": "分段天数（默认 [30,60,90]）"},
             {"zh": "每笔未收（{amount}{paid}）按 {date} 到 {as_of} 的天数归到 {buckets} 天这几段，再按 {customer} 加总。",
              "en": "Each open amount ({amount}{paid}) goes into the {buckets} day buckets by days from {date} to {as_of}, then is summed per {customer}.",
              "ms": "Setiap amaun tertunggak ({amount}{paid}) dimasukkan ke tempoh {buckets} hari mengikut hari dari {date} hingga {as_of}, "
                    "kemudian dijumlahkan bagi setiap {customer}."},
             _AGING),
    Template("funnel", "1.0", {"zh": "漏斗分析", "en": "Funnel analysis", "ms": "Analisis corong"},
             "每个阶段有多少、到下一阶段转化多少",
             {"stage": "阶段列", "stages": "阶段顺序（列表·可不给=按数量从多到少）", "count": "数量列（每行已是汇总数时给）",
              "furthest": "每条记录的阶段是不是它走到的最远一步（默认是）"},
             {"zh": "按 {stage} 数每个阶段有多少条；{mode}；占第一阶段 = 本阶段 ÷ 第一阶段，环节转化率 = 本阶段 ÷ 上一阶段。",
              "en": "Counts records per {stage}; {mode}; share of first stage = this ÷ first, step conversion = this ÷ previous.",
              "ms": "Kira rekod bagi setiap {stage}; {mode}; bahagian peringkat pertama = ini ÷ pertama, penukaran langkah = ini ÷ sebelum."},
             _FUNNEL),
)}

_SHA: dict[str, str] = {}
_TID = re.compile(r"^[a-z0-9_]{1,40}$")


def get(tid: str) -> Template | None:
    return TEMPLATES.get(tid) if isinstance(tid, str) and _TID.match(tid) else None


def code(tid: str) -> str:
    """完整程序（共用前半段 + 模板主体）。"""
    t = TEMPLATES[tid]
    return PRELUDE.lstrip("\n") + "\n" + t.body.lstrip("\n")


def sha(tid: str) -> str:
    if tid not in _SHA:
        _SHA[tid] = hashlib.sha256(code(tid).encode("utf-8")).hexdigest()
    return _SHA[tid]


def is_template_code(code_sha256: str) -> str | None:
    """这段程序是不是某个出厂模板（按指纹认）→ 模板编号；不是 → None。"""
    for tid in TEMPLATES:
        if sha(tid) == code_sha256:
            return tid
    return None


def allowed(t: Template, role: str) -> bool:
    """毛利等涉及出厂价 / 成本的模板只给老板 / 经理（出厂价可见性）。"""
    return not t.sensitive or role in ("boss", "manager")


_PARAM_STR = 120
_PARAM_LIST = 30


def clean_params(t: Template, params: Any) -> dict[str, Any]:
    """只收模板登记过的参数；值只许短文字 / 数字 / 文字或数字的短列表（不收对象、不收长文）。"""
    out: dict[str, Any] = {}
    if not isinstance(params, dict):
        return out
    for k, v in params.items():
        if k not in t.params:
            continue
        if isinstance(v, bool):
            out[k] = v
        elif isinstance(v, (int, float)):
            out[k] = v
        elif isinstance(v, str):
            out[k] = v.strip()[:_PARAM_STR]
        elif isinstance(v, list):
            out[k] = [x if isinstance(x, (int, float)) and not isinstance(x, bool) else str(x)[:_PARAM_STR]
                      for x in v[:_PARAM_LIST] if isinstance(x, (str, int, float))]
    return out


def catalog(lang: str = "zh", role: str = "boss") -> list[dict[str, Any]]:
    lg = lang if lang in LANGS else "zh"
    return [{"id": t.tid, "version": t.version, "title": t.title.get(lg) or t.title["zh"], "summary": t.summary,
             "params": dict(t.params), "sensitive": t.sensitive, "allowed": allowed(t, role)} for t in TEMPLATES.values()]


def tool_lines() -> str:
    """给同事看的工具说明里那一段（固定文字·出厂）。"""
    rows = [f"tpl:{t.tid} {t.title['zh']}（{t.summary}；参数 {'、'.join(t.params)}）" for t in TEMPLATES.values()]
    return "；".join(rows)


_MODE = {"zh": ("每条记录算到它走到的那一步为止，前面各步都算经过", "按每行给的数量"),
         "en": ("each record counts for every stage up to the furthest it reached", "using the count given on each row"),
         "ms": ("setiap rekod dikira bagi setiap peringkat hingga yang terjauh dicapai", "menggunakan bilangan pada setiap baris")}
_GRAN = {"zh": {"month": "月份", "quarter": "季度"}, "en": {"month": "month", "quarter": "quarter"},
         "ms": {"month": "bulan", "quarter": "suku tahun"}}
_NONE = {"zh": "（没分组）", "en": "(no grouping)", "ms": "(tiada kumpulan)"}


def explain(tid: str, used: dict[str, Any] | None, lang: str = "zh") -> str:
    """三语「怎么算的」（模板版）：把模板实际认到的列 / 参数填进固定句子。认不到的位置写「—」。"""
    t = TEMPLATES.get(tid)
    if t is None:
        return ""
    lg = lang if lang in LANGS else "zh"
    u: dict[str, Any] = {k: v for k, v in (used or {}).items() if v not in (None, "", [])}

    def q(v: Any) -> str:
        if isinstance(v, list):
            return " / ".join(str(x) for x in v[:8])
        return f"「{v}」" if lg == "zh" and isinstance(v, str) else str(v)

    vals = {k: q(v) for k, v in u.items()}
    if tid == "abc" and "value" not in u and u.get("qty"):
        vals["value"] = (f"{q(u['qty'])} × {q(u.get('unit_value', '—'))}")
    if tid == "margin":
        if "revenue" not in u and u.get("qty"):
            vals["revenue"] = f"{q(u['qty'])} × {q(u.get('unit_price', '—'))}"
        if "cost" not in u and u.get("qty"):
            vals["cost"] = f"{q(u['qty'])} × {q(u.get('unit_cost', '—'))}"
    if tid == "yoy_mom":
        vals["granularity"] = _GRAN[lg].get(str(u.get("granularity") or "month"), _GRAN[lg]["month"])
        vals["group"] = q(u["group"]) if u.get("group") else _NONE[lg]
    if tid == "aging":
        vals["paid"] = (" − " + q(u["paid"])) if u.get("paid") else ""
        vals["buckets"] = " / ".join(str(x) for x in (u.get("buckets") or []))
    if tid == "funnel":
        vals["mode"] = _MODE[lg][0] if u.get("furthest") else _MODE[lg][1]

    class _D(dict):  # type: ignore[type-arg]
        def __missing__(self, k: str) -> str:
            return "—"
    try:
        out = t.explain[lg].format_map(_D(vals))
    except (KeyError, ValueError, IndexError):
        out = t.explain[lg]
    if lg == "zh":   # 中文里引号两边不留空格
        out = re.sub(r"\s*([「」])\s*", lambda m: m.group(1), out)
    return out
