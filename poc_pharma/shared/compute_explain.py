"""计算沙箱·「怎么算的」说明（main 侧受信代码·只读程序文本、不执行）。

回复里附一段大白话：用了哪几列、怎么筛、怎么分组、怎么求和、结果存成什么。
- 出厂模板：用模板自带的三语说明，填进模板实际认到的列（compute_templates.explain）；
- AI 写的程序 / 算法库里的程序：读程序的语法树（ast·不执行）认常见写法——读了哪份文件、按哪几列分组、对哪几列求和 / 平均 / 计数、
  筛了哪些行、怎么排序、取前几个、两张表按哪列对上、结果存成什么表 / 图。认不出的不编：只说认出来的那几步。
说明是给用户看的辅助信息，不是证明；数字以附件表格为准。列名来自程序文本，出口前照样过 compute_guard.scrub_text。
"""
from __future__ import annotations

import ast
import re
from typing import Any

LANGS = ("zh", "en", "ms")
MAX_STEPS = 10
MAX_SAVES = 3
MAX_CHARS = 700

AGG = {"sum": ("求和", "sum", "jumlah"), "mean": ("求平均", "average", "purata"), "count": ("计数", "count", "kiraan"),
       "size": ("计行数", "row count", "bilangan baris"), "nunique": ("数不同的值", "distinct count", "bilangan unik"),
       "max": ("取最大", "maximum", "maksimum"), "min": ("取最小", "minimum", "minimum"),
       "median": ("取中位数", "median", "median"), "std": ("算标准差", "standard deviation", "sisihan piawai"),
       "cumsum": ("累计求和", "running total", "jumlah kumulatif")}
CHART = {"bar": ("柱状图", "bar chart", "carta bar"), "hbar": ("横向柱状图", "horizontal bar chart", "carta bar mendatar"),
         "line": ("折线图", "line chart", "carta garis"), "pie": ("饼图", "pie chart", "carta pai"),
         "scatter": ("散点图", "scatter chart", "carta serakan")}
OPS = {ast.Eq: "=", ast.NotEq: "≠", ast.Gt: ">", ast.GtE: "≥", ast.Lt: "<", ast.LtE: "≤"}

T: dict[str, tuple[str, str, str]] = {
    "read": ("读了{x}", "read {x}", "membaca {x}"),
    "read_data": ("用了本轮查出的数据{x}", "used the data looked up this turn {x}", "menggunakan data yang dicari pusingan ini {x}"),
    "read_cad": ("读了图纸{x}", "read the drawing {x}", "membaca lukisan {x}"),
    "filter": ("只算{x}的行", "kept only rows where {x}", "hanya baris di mana {x}"),
    "isin": ("{c}在{v}之中", "{c} is one of {v}", "{c} ialah salah satu {v}"),
    "dropna": ("去掉空着的行", "dropped empty rows", "membuang baris kosong"),
    "dedup": ("去掉重复的行", "dropped duplicate rows", "membuang baris berulang"),
    "merge": ("按{x}把两张表对上", "matched two tables on {x}", "memadankan dua jadual pada {x}"),
    "group": ("按{g}分组，对{c}{a}", "grouped by {g} and took the {a} of {c}", "dikumpul ikut {g} dan mengira {a} bagi {c}"),
    "group_n": ("按{g}分组，{a}", "grouped by {g}, {a}", "dikumpul ikut {g}, {a}"),
    "pivot": ("做透视表：行是{i}，列是{c}，值是{v}的{a}", "pivot table: rows {i}, columns {c}, values = {a} of {v}",
              "jadual pangsi: baris {i}, lajur {c}, nilai = {a} bagi {v}"),
    "agg_col": ("对{c}{a}", "took the {a} of {c}", "mengira {a} bagi {c}"),
    "sort": ("按{x}{d}排", "sorted by {x} {d}", "disusun ikut {x} {d}"),
    "desc": ("从大到小", "largest first", "terbesar dahulu"),
    "asc": ("从小到大", "smallest first", "terkecil dahulu"),
    "head": ("取前 {n} 个", "kept the top {n}", "mengambil {n} teratas"),
    "save_table": ("结果存成表{x}", "saved the result as table {x}", "menyimpan hasil sebagai jadual {x}"),
    "save_chart": ("画成{k}{x}", "drew a {k} {x}", "melukis {k} {x}"),
    "save_plan": ("在图纸上标注{x}", "marked up the drawing {x}", "menanda lukisan {x}"),
    "save_figure": ("自己画了图{x}", "drew its own figure {x}", "melukis rajah sendiri {x}"),
    "cad_query": ("在图纸里找{x}", "looked for {x} in the drawing", "mencari {x} dalam lukisan"),
    "cad_named": ("名为{n}的{k}", "{k} named {n}", "{k} bernama {n}"),
    "sep": ("；", "; ", "; "),
    "and": ("且", " and ", " dan "),
    "none": ("", "", ""),
}


def _i(lang: str) -> int:
    return LANGS.index(lang) if lang in LANGS else 0


def _q(v: Any, lang: str) -> str:
    s = str(v)[:40]
    return f"「{s}」" if _i(lang) == 0 else f"“{s}”"


def _const(node: ast.AST | None) -> Any:
    if isinstance(node, ast.Constant) and isinstance(node.value, (str, int, float, bool)):
        return node.value
    if isinstance(node, (ast.List, ast.Tuple)):
        vals = [_const(e) for e in node.elts]
        return vals if all(v is not None for v in vals) else None
    return None


def _strs(v: Any) -> list[str]:
    if isinstance(v, str):
        return [v]
    if isinstance(v, list):
        return [str(x) for x in v if isinstance(x, (str, int, float))]
    return []


def _kw(call: ast.Call, name: str) -> Any:
    for k in call.keywords:
        if k.arg == name:
            return _const(k.value)
    return None


def _col_of(node: ast.AST) -> str | None:
    """df["列"] → 列名。"""
    if isinstance(node, ast.Subscript):
        v = _const(node.slice)
        if isinstance(v, str):
            return v
    return None


def _cond(node: ast.AST, lang: str) -> list[str]:
    """筛选条件 → 人话片段。认 df["a"] > 1 / df["a"] == "x" / df["a"].isin([...]) / & 组合。"""
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.BitAnd, ast.BitOr)):
        return _cond(node.left, lang) + _cond(node.right, lang)
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in OPS:
        c, v = _col_of(node.left), _const(node.comparators[0])
        if c is not None and v is not None and not isinstance(v, list):
            return [f"{_q(c, lang)} {OPS[type(node.ops[0])]} {_q(v, lang) if isinstance(v, str) else v}"]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "isin":
        c, v = _col_of(node.func.value), _const(node.args[0]) if node.args else None
        if c is not None and isinstance(v, list):
            return [T["isin"][_i(lang)].format(c=_q(c, lang), v=" / ".join(_q(x, lang) for x in v[:6]))]
    return []


def _chain_groupby(call: ast.Call) -> tuple[list[str], list[str], str] | None:
    """X.groupby(g)[c].agg() / X.groupby(g).agg({...}) / .groupby(g).sum() → (分组列, 值列, 聚合)。"""
    if not isinstance(call.func, ast.Attribute):
        return None
    agg = call.func.attr
    base = call.func.value
    if agg == "agg" or agg == "aggregate":
        a0 = _const(call.args[0]) if call.args else None
        if isinstance(a0, str):
            agg = a0
        elif call.args and isinstance(call.args[0], ast.Dict):
            d = call.args[0]
            dcols = [str(_const(k)) for k in d.keys if isinstance(_const(k), str)]
            aggs = [str(_const(v)) for v in d.values if isinstance(_const(v), str)]
            gb = _find_groupby(base)
            if gb is not None:
                return gb, dcols, aggs[0] if aggs else "sum"
            return None
        else:
            return None
    if agg not in AGG:
        return None
    cols: list[str] = []
    if isinstance(base, ast.Subscript):
        cols = _strs(_const(base.slice))
        base = base.value
    gb = _find_groupby(base)
    if gb is None:
        return None
    return gb, cols, agg


def _find_groupby(node: ast.AST) -> list[str] | None:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "groupby":
        g = _const(node.args[0]) if node.args else _kw(node, "by")
        return _strs(g) or ["?"]
    return None


CAD_KIND = {"INSERT": ("块", "blocks", "blok"), "TEXT": ("文字", "text", "teks"), "MTEXT": ("文字", "text", "teks"),
            "LINE": ("线", "lines", "garisan"), "LWPOLYLINE": ("多段线", "polylines", "poligaris"),
            "CIRCLE": ("圆", "circles", "bulatan"), "ATTRIB": ("属性", "attributes", "atribut"),
            "DIMENSION": ("尺寸标注", "dimensions", "dimensi")}
_CAD_NAME = re.compile(r"name\s*==\s*['\"]([^'\"]{1,40})['\"]")


def _cad_sel(sel: str, lang: str) -> str:
    li = _i(lang)
    kinds = [CAD_KIND[k][li] for k in re.findall(r"[A-Z_]+", sel.split("[", 1)[0]) if k in CAD_KIND]
    kind = " / ".join(dict.fromkeys(kinds)) or ("图元" if li == 0 else "entities" if li == 1 else "entiti")
    m = _CAD_NAME.search(sel)
    return T["cad_named"][li].format(n=_q(m.group(1), lang), k=kind) if m else kind


def explain_code(code: str, lang: str = "zh") -> list[str]:
    """读程序语法树 → 人话步骤（按出现顺序·去重·最多 8 步）。解析不了 → []。"""
    try:
        tree = ast.parse(code or "")
    except SyntaxError:
        return []
    li = _i(lang)
    steps: list[str] = []
    saves: list[str] = []
    seen: set[str] = set()

    def add(s: str, save: bool = False) -> None:
        if not s or s in seen:
            return
        seen.add(s)
        if save:
            if len(saves) < MAX_SAVES:
                saves.append(s)
        else:
            steps.append(s)

    # 同一行的链式调用：里层先结束（end_col_offset 小）→ 按「行、起点、终点」排就是执行顺序
    calls = sorted((n for n in ast.walk(tree) if isinstance(n, (ast.Call, ast.Subscript))),
                   key=lambda n: (getattr(n, "lineno", 0), getattr(n, "col_offset", 0), getattr(n, "end_lineno", 0),
                                  getattr(n, "end_col_offset", 0)))
    grouped: set[int] = set()
    for n in calls:
        if isinstance(n, ast.Subscript):
            parts = _cond(n.slice, lang)
            if parts:
                add(T["filter"][li].format(x=T["and"][li].join(parts)))
            continue
        f = n.func
        name = f.attr if isinstance(f, ast.Attribute) else (f.id if isinstance(f, ast.Name) else "")
        if name in ("read_csv", "read_excel", "load_workbook", "read_json", "read_table"):
            a0 = _const(n.args[0]) if n.args else None
            add(T["read"][li].format(x=_q(str(a0).rsplit("/", 1)[-1], lang) if isinstance(a0, str) else
                                     ("CSV" if name == "read_csv" else "Excel" if name in ("read_excel", "load_workbook") else name)))
        elif name == "data" and isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "lucia":
            a0 = _const(n.args[0]) if n.args else None
            add(T["read_data"][li].format(x=f"data:{a0}" if a0 is not None else ""))
        elif name == "read_cad":
            add(T["read_cad"][li].format(x=""))
        elif name in ("dropna",):
            add(T["dropna"][li])
        elif name in ("drop_duplicates",):
            add(T["dedup"][li])
        elif name == "merge":
            on = _strs(_kw(n, "on"))
            if on:
                add(T["merge"][li].format(x=" / ".join(_q(c, lang) for c in on)))
        elif name == "pivot_table":
            i, c, v = _strs(_kw(n, "index")), _strs(_kw(n, "columns")), _strs(_kw(n, "values"))
            a = _kw(n, "aggfunc")
            an = AGG.get(str(a), AGG["mean"] if a is None else (str(a),) * 3)[li]
            add(T["pivot"][li].format(i=" / ".join(_q(x, lang) for x in i) or "—", c=" / ".join(_q(x, lang) for x in c) or "—",
                                      v=" / ".join(_q(x, lang) for x in v) or "—", a=an))
        elif name == "sort_values":
            by_v = _kw(n, "by")
            by = _strs(by_v if by_v is not None else (_const(n.args[0]) if n.args else None))
            asc = _kw(n, "ascending")
            if by:
                add(T["sort"][li].format(x=" / ".join(_q(c, lang) for c in by), d=T["desc" if asc is False else "asc"][li]))
        elif name in ("head", "nlargest"):
            k = _const(n.args[0]) if n.args else _kw(n, "n")
            if isinstance(k, int):
                add(T["head"][li].format(n=k))
        elif name in ("save_table", "save_chart_spec", "save_plan", "save_figure") and isinstance(f, ast.Attribute):
            nm = _const(n.args[1]) if len(n.args) > 1 else _kw(n, "name")
            x = _q(nm, lang) if isinstance(nm, str) else ""
            if name == "save_table":
                add(T["save_table"][li].format(x=x), save=True)
            elif name == "save_chart_spec":
                kind = None
                if n.args and isinstance(n.args[0], ast.Dict):
                    for k0, v0 in zip(n.args[0].keys, n.args[0].values, strict=False):
                        if _const(k0) == "type":
                            kind = _const(v0)
                add(T["save_chart"][li].format(k=CHART.get(str(kind), CHART["bar"])[li] if kind else CHART["bar"][li], x=x),
                    save=True)
            elif name == "save_plan":
                add(T["save_plan"][li].format(x=x), save=True)
            else:
                add(T["save_figure"][li].format(x=x), save=True)
        elif name == "query" and n.args and isinstance(_const(n.args[0]), str):
            add(T["cad_query"][li].format(x=_cad_sel(str(_const(n.args[0]))[:80], lang)))
        else:
            gb = _chain_groupby(n)
            if gb is not None and id(n) not in grouped:
                grouped.add(id(n))
                g, cols, agg = gb
                an = AGG.get(agg, (agg,) * 3)[li]
                gtxt = " / ".join(_q(x, lang) for x in g)
                if cols:
                    add(T["group"][li].format(g=gtxt, c=" / ".join(_q(c, lang) for c in cols), a=an))
                else:
                    add(T["group_n"][li].format(g=gtxt, a=an))
            elif name in AGG and isinstance(f, ast.Attribute) and _col_of(f.value) and _find_groupby(f.value) is None:
                add(T["agg_col"][li].format(c=_q(_col_of(f.value), lang), a=AGG[name][li]))
    return steps[:MAX_STEPS - len(saves)] + saves      # 存表画图那几步不被步数上限挤掉


HEAD = ("怎么算的：", "How it was computed: ", "Cara pengiraan: ")


def explain(source: str, code: str, used: dict[str, Any] | None, lang: str = "zh") -> str:
    """一段「怎么算的」（中 / 英 / 马·按界面语言）。模板用模板说明；其余读程序。什么都认不出 → ""。"""
    li = _i(lang)
    text = ""
    if source.startswith("tpl:"):
        from poc_pharma.shared import compute_templates
        text = compute_templates.explain(source[4:], used, LANGS[li])
    else:
        steps = explain_code(code, LANGS[li])
        if steps:
            text = T["sep"][li].join(steps) + ("。" if li == 0 else ".")
    if not text:
        return ""
    return (HEAD[li] + text)[:MAX_CHARS]


_ROW_CUT = {"dropna", "drop_duplicates", "head", "tail", "nlargest", "nsmallest", "sample", "query", "filter", "drop",
            "loc", "iloc", "between"}


def cuts_rows(code: str) -> bool:
    """程序有没有筛掉 / 截掉一部分行（布尔筛选、去空去重、取前几、切片、循环里的 if、推导式里的 if）——有就不拿结果合计和系统
    数据比（本来就该不一样）。解析不了 → 当有（不比）。"""
    try:
        tree = ast.parse(code or "")
    except SyntaxError:
        return True
    for n in ast.walk(tree):
        if isinstance(n, ast.Subscript):
            sl = n.slice
            if isinstance(sl, (ast.Compare, ast.BinOp, ast.UnaryOp, ast.Slice)):
                return True
            if isinstance(sl, ast.Call) and isinstance(sl.func, ast.Attribute) and sl.func.attr in ("isin", "notna",
                                                                                                     "isna", "between"):
                return True
            if isinstance(n.value, ast.Attribute) and n.value.attr in ("loc", "iloc"):
                return True
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in _ROW_CUT:
            return True
        elif isinstance(n, ast.comprehension) and n.ifs:
            return True
        elif isinstance(n, (ast.For, ast.While)) and any(isinstance(x, (ast.If, ast.Continue, ast.Break))
                                                         for x in ast.walk(n)):
            return True
    return False
