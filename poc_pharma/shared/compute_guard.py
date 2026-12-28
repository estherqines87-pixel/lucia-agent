"""计算沙箱·出口闸（main 侧·受信代码）。

四件事：
1. **静态检查**（AST·不是边界只是绊线）：只许数据分析库 + 一小撮标准库；碰网络 / 子进程 / 反射 / 双下划线属性就拒跑、报 Argus。
   边界是容器 + 子进程笼子；这里只做快速失败与「让老板看见」。
2. **受管制名单**（自查·比 rx_scrub 更宽）：sensitive_categories() 品类下的 产品名 / 通用名 / 品牌名 / 产品编号 / 批准文号
   + 品类名本身。读不到返回 None（与「确实没有」区分）→ 调用方从严。
3. **文件受信重建**：表格只收逐格原值、由这里用 xlsxwriter 重新生成（关掉「字符串当公式 / 网址 / 数字」·csv 防公式前缀）——
   公式 / 超链接 / 外部链接 / 宏 / 元数据这条「员工打开即联网」的外带通道整体消失；受管制行的钱类列置空并注明。
   图表 / 平面标注只收规格、扫过再交受信渲染器；原样 PNG 只在全程没出现受管制名时放行，并从像素重建。
4. **文字**：rx_scrub（只调用）+ 宽名单「品名 + 价格同现抹价」+ 注入中和。

价格红线文件（rx_filter / rx_scrub / rx_categories / price_lookup）一字不改，只调用。
"""
from __future__ import annotations

import ast
import csv
import io
import json
import re
from dataclasses import dataclass, field
from typing import Any

MAX_CODE_CHARS = 30_000
MAX_CELLS = 200_000
PLACEHOLDER = "【依规不显示】"
NOTE = "受管制品类的价格与金额依规不显示"
# 导出给用户的表格里那几个固定字按界面语言写（给同事看的文字仍是中文占位·同事按用户语言转述）
PLACEHOLDER_L = {"zh": PLACEHOLDER, "en": "[withheld]", "ms": "[disembunyikan]"}
NOTE_L = {"zh": NOTE, "en": "Prices and amounts of regulated categories are withheld as required.",
          "ms": "Harga dan amaun kategori terkawal disembunyikan mengikut peraturan."}


def _loc_cell(v: Any, lang: str) -> Any:
    return v.replace(PLACEHOLDER, PLACEHOLDER_L[lang]) if lang != "zh" and isinstance(v, str) else v
FORMULA_LEAD = ("=", "+", "-", "@", "\t", "\r")
# 「钱」类列名 / 系列名 / 单位（设计 6.3 与 #5「钱类列 + 金额」）
MONEY_HDR = re.compile(
    r"价|金额|成本|货值|营收|销售额|收入|毛利|利润|费用|返点|折扣额|总额|小计|合计金额|"
    r"price|amount|cost|revenue|gmv|value|sales|margin|profit|fee|¥|￥|元|\brm\b|myr|usd|eur|cny|rmb|sgd|aud|\$|€|"
    # 马来文界面下同事 / 模板写的表头（只会更严：宁可多置空一格）
    r"harga|amaun|jumlah|jualan|\bkos\b|untung|pendapatan|hasil|bayaran|yuran|rebat|diskaun",
    re.I)
# 合计 / 小计行（受管制行的金额置空后，合计行减一减就能倒推出来 → 同一张表里合计行的金额也置空）
TOTAL_LABEL = re.compile(r"^\s*(合计|总计|小计|总额|汇总|total|grand total|subtotal|sum|jumlah|jumlah besar)\s*[:：]?\s*$", re.I)
_COLOR_RE = re.compile(r"^(red|blue|green|orange|purple|black|gray|grey|#[0-9a-fA-F]{6})$")

# ── 1. 静态检查 ──────────────────────────────────────────────────────────────
# 顶层模块 → 允许的子模块前缀（None = 整个包都行）
ALLOWED_IMPORTS: dict[str, tuple[str, ...] | None] = {
    "pandas": None, "numpy": None, "openpyxl": None, "ezdxf": None, "pypdf": None, "lucia": None,
    "matplotlib": ("pyplot", "font_manager", "ticker", "patches", "colors", "lines", "collections", "cm",
                   "dates", "gridspec", "transforms", "path", "text", "markers", "patheffects", "legend",
                   "figure", "axes", "image", "rcsetup", "style"),
    "PIL": ("Image", "ImageDraw", "ImageFont", "ImageOps", "ImageFilter", "ImageColor", "ImageStat",
            "ImageChops", "ImageEnhance"),
    "math": None, "statistics": None, "collections": None, "itertools": None, "functools": None,
    "operator": None, "re": None, "json": None, "csv": None, "datetime": None, "decimal": None,
    "fractions": None, "string": None, "textwrap": None, "typing": None, "dataclasses": None, "heapq": None,
    "bisect": None, "unicodedata": None, "io": None, "pathlib": None, "random": None, "copy": None,
    "enum": None, "calendar": None, "pprint": None, "numbers": None, "time": None, "zoneinfo": None,
    "hashlib": None, "base64": None, "uuid": None, "array": None, "difflib": None, "locale": None,
    # 工具包（deps/compute.txt）：都只在计算镜像里有、运行时不联网
    "scipy": None, "statsmodels": None, "sklearn": None, "duckdb": None, "xlrd": None, "python_calamine": None,
    "pdfplumber": None, "pdfminer": None, "docx": None, "charset_normalizer": None, "chinese_calendar": None,
    "holidays": None, "rjieba": None, "networkx": None, "rapidfuzz": None, "pypinyin": None,
}
# 子模块里明确不行的（即使父包允许）
DENIED_SUBMODULES = ("numpy.ctypeslib", "numpy.f2py", "numpy.distutils", "numpy.testing", "pandas.io.clipboard",
                     "pandas.io.pickle", "pandas.io.sql", "ezdxf.addons.drawing.pyqt", "ezdxf.addons.xqt",
                     "ezdxf.addons.browser", "ezdxf.addons.odafc", "matplotlib.backends")
# 有、但这里不让用的写法（不是绊线·模型改写即可·不报 Argus）：统计「公式写法」把字符串当表达式求值（与 pandas 的
# query / eval 同理·会绕开上面的绊线），请改用数组写法 sm.OLS(y, X)；cpca 包本身在这台环境里导入不了（用 lucia.split_address）；
# 数据集下载器要联网（这里没有网）。
UNAVAILABLE_SUBMODULES = ("statsmodels.formula", "patsy", "formulaic", "cpca", "sklearn.datasets",
                          "statsmodels.datasets")
UNAVAILABLE_CALL_ATTRS = frozenset({"from_formula"})
# 绊线：一出现基本就是注入在起作用 → 拒跑 + 报 Argus + 不给自动重试
FORBIDDEN_MODULES = frozenset({
    "os", "sys", "subprocess", "socket", "ssl", "http", "urllib", "urllib3", "requests", "httpx", "ftplib",
    "smtplib", "telnetlib", "ctypes", "cffi", "importlib", "builtins", "inspect", "gc", "signal", "threading",
    "_thread", "multiprocessing", "concurrent", "asyncio", "pickle", "cPickle", "marshal", "shelve", "shutil",
    "tempfile", "select", "selectors", "mmap", "resource", "pty", "fcntl", "posix", "nt", "runpy", "code",
    "codeop", "pdb", "trace", "sysconfig", "site", "webbrowser", "xmlrpc", "socketserver", "dbm", "sqlite3",
    "platform", "getpass", "pwd", "grp", "zipimport", "pkgutil", "atexit", "faulthandler", "tracemalloc",
    "glob", "fnmatch", "zipfile", "tarfile", "lzma", "bz2", "gzip", "zlib",
})
FORBIDDEN_NAMES = frozenset({"__import__", "eval", "exec", "compile", "globals", "locals", "vars", "getattr",
                             "setattr", "delattr", "breakpoint", "input", "memoryview", "__builtins__",
                             "__loader__", "__spec__"})
FORBIDDEN_CALL_ATTRS = frozenset({"read_pickle", "to_pickle", "eval", "ctypeslib", "system", "popen",
                                  "load_library", "from_address", "__import__",
                                  # duckdb 的装 / 载扩展（本地扩展文件 = 跑本机代码·绕开「禁本地代码」绊线）
                                  "load_extension", "install_extension"})
_DUNDER_STR = re.compile(r"__[A-Za-z_]+__")
_EZDXF_QUERY = re.compile(r"^\s*(\*|[A-Z_][A-Z0-9_]*)([\s\[,]|$)")
_SQL_QUERY = re.compile(r"^\s*(select|with|from|pivot|unpivot|summarize|describe|show)\s", re.I)
# ① duckdb 的扩展 / 外部访问配置项名字出现在任何字符串里就是绊线（数据分析用不到·`allow_unsigned_extensions` + LOAD = 载本地扩展）；
_DUCK_KNOB = re.compile(r"allow_unsigned_extensions|allow_community_extensions|allow_extensions_metadata_mismatch|"
                        r"lock_configuration|enable_external_access|custom_extension_repository|"
                        r"autoinstall_extension_repository|extension_directory|autoinstall_known_extensions|"
                        r"autoload_known_extensions", re.I)
# ② 交给 duckdb 执行的 SQL（execute / sql / query… 的第一个参数）里有 INSTALL / LOAD 语句 → 绊线；
_SQL_EXT = re.compile(r"(?:^|;)\s*(?:force\s+)?(?:install|load)\s", re.I)
_SQL_CALLS = frozenset({"execute", "executemany", "sql", "query", "from_query"})
# ③ duckdb.connect 只许字面量 config 且键在这张表里（其它写法请用 lucia.duck()——已经关好扩展）；
_DUCK_CFG_OK = frozenset({"threads", "memory_limit", "max_memory", "temp_directory", "max_temp_directory_size",
                          "preserve_insertion_order", "default_order", "default_null_order", "enable_progress_bar",
                          "timezone", "calendar", "access_mode"})
# ④ .query() 的 SQL 例外只认 duckdb 连接（duckdb 模块 / duckdb.connect() / lucia.duck() 得到的名字）、不带关键字参数、没有 @；
#    ezdxf 选择器例外要整串像选择器（实体名 + 可选 [条件]）、不带关键字参数、没有 @ / 反引号 / 方法调用——
#    pandas 的 df.query("show … @df.eval(…)", engine="python") 原来靠「以 show 开头」混过去（会走表达式求值）。
_EZDXF_FULL = re.compile(r"^\s*(\*|[A-Z_][A-Z0-9_]*)(\s+(\*|[A-Z_][A-Z0-9_]*))*\s*(\[[^\]]*\])?\s*i?\s*$")
_QUERY_BAD = re.compile(r"[@`]|\.\s*[A-Za-z_]\w*\s*\(")


@dataclass
class StaticVerdict:
    ok: bool
    forbidden: list[str] = field(default_factory=list)     # 绊线（报 Argus·不重试）
    unavailable: list[str] = field(default_factory=list)   # 沙箱里没有的库（可以改代码重试）
    syntax_error: str = ""

    def message(self) -> str:
        if self.syntax_error:
            return f"程序有语法错误：{self.syntax_error}"
        if self.forbidden:
            return ("这段程序用了不允许的功能：" + "、".join(self.forbidden[:6]) +
                    "。计算环境只做数据分析（pandas / numpy / scipy / statsmodels / sklearn / duckdb / matplotlib 等 + lucia），"
                    "不联网、不碰系统；这次已拒绝运行。")
        if self.unavailable:
            return ("计算环境里没有或不让用这些：" + "、".join(self.unavailable[:6]) +
                    "。请改用工具说明里列的库和 lucia 辅助函数改写（统计模型用数组写法 sm.OLS(y, X)，"
                    "地址拆省市区用 lucia.split_address）。")
        return ""


def _unavailable_sub(name: str) -> bool:
    return any(name == d or name.startswith(d + ".") for d in UNAVAILABLE_SUBMODULES)


def _mod_ok(name: str) -> tuple[bool, bool]:
    """→ (允许, 是绊线)。"""
    top = name.split(".", 1)[0]
    if top in FORBIDDEN_MODULES:
        return False, True
    if any(name == d or name.startswith(d + ".") for d in DENIED_SUBMODULES):
        return False, True
    if _unavailable_sub(name):
        return False, False
    if top not in ALLOWED_IMPORTS:
        return False, False
    subs = ALLOWED_IMPORTS[top]
    if subs is None or name == top:
        return True, False
    rest = name.split(".", 2)[1]
    return (rest in subs), False


def static_check(code: str) -> StaticVerdict:
    if not isinstance(code, str) or not code.strip():
        return StaticVerdict(False, syntax_error="空程序")
    if len(code) > MAX_CODE_CHARS:
        return StaticVerdict(False, syntax_error=f"程序太长（上限 {MAX_CODE_CHARS} 字符）")
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return StaticVerdict(False, syntax_error=f"第 {exc.lineno} 行：{(exc.msg or '')[:80]}")
    forbidden: list[str] = []
    unavailable: list[str] = []

    def _hit(lst: list[str], s: str) -> None:
        if s not in lst:
            lst.append(s)

    duck_mods, duck_conns = _duck_names(tree)

    def _is_duck(v: ast.expr) -> bool:
        if isinstance(v, ast.Name):
            return v.id in duck_mods or v.id in duck_conns
        return _duck_connect_call(v, duck_mods)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                ok, trip = _mod_ok(a.name)
                if not ok:
                    _hit(forbidden if trip else unavailable, a.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                _hit(forbidden, "相对导入")
                continue
            mod = node.module or ""
            ok, trip = _mod_ok(mod)
            if not ok:
                _hit(forbidden if trip else unavailable, mod)
                continue
            for a in node.names:
                if a.name == "*":
                    _hit(forbidden, f"from {mod} import *")
                    continue
                full = f"{mod}.{a.name}"
                if any(full == d or full.startswith(d + ".") for d in DENIED_SUBMODULES):
                    _hit(forbidden, full)
                elif a.name.startswith("__"):
                    _hit(forbidden, full)
                elif _unavailable_sub(full):
                    _hit(unavailable, full)
        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES or (node.id.startswith("__") and node.id != "__name__"):
                _hit(forbidden, node.id)
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") and node.attr.endswith("__"):
                _hit(forbidden, f".{node.attr}")
            elif node.attr in ("ctypeslib", "f2py"):
                _hit(forbidden, f".{node.attr}")
        elif isinstance(node, ast.Call):
            fn = node.func
            if isinstance(fn, ast.Attribute):
                if fn.attr in FORBIDDEN_CALL_ATTRS:
                    _hit(forbidden, f".{fn.attr}()")
                elif fn.attr in UNAVAILABLE_CALL_ATTRS:
                    _hit(unavailable, f".{fn.attr}()（公式写法）")
                elif fn.attr == "query":
                    # ezdxf 的 msp.query("TEXT[layer=='X']") 是选择器语法（需要）；pandas 的 df.query("a > 1") 会走表达式求值：duckdb 的
                    # con.query("select …") 是 SQL（不碰 Python 求值）——常量 SQL 一样放行（只认 duckdb 连接）
                    a0 = node.args[0] if node.args else None
                    q = a0.value if isinstance(a0, ast.Constant) and isinstance(a0.value, str) else None
                    plain = q is not None and not node.keywords and not _QUERY_BAD.search(q)
                    sql_ok = plain and q is not None and _SQL_QUERY.match(q) is not None and _is_duck(fn.value)
                    dxf_ok = plain and q is not None and _EZDXF_FULL.match(q) is not None
                    if not (sql_ok or dxf_ok):
                        _hit(forbidden, ".query()（只允许 ezdxf 的实体选择器，如 msp.query(\"TEXT\")）")
                elif fn.attr == "load":
                    for kw in node.keywords:
                        if kw.arg == "allow_pickle" and not (isinstance(kw.value, ast.Constant) and kw.value.value is False):
                            _hit(forbidden, "allow_pickle")
                if fn.attr in _SQL_CALLS and node.args and _SQL_EXT.search(_const_text(node.args[0])):
                    _hit(forbidden, "duckdb 装 / 载扩展（INSTALL / LOAD）")
                if fn.attr == "connect" and _is_duck(fn.value) and not _duck_cfg_ok(node):
                    _hit(unavailable, "duckdb.connect(config=…)（请用 lucia.duck() 取连接）")
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and _DUNDER_STR.search(node.value):
            if node.value.strip() != "__main__":
                _hit(forbidden, "双下划线字符串")
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and _DUCK_KNOB.search(node.value):
            _hit(forbidden, "duckdb 扩展配置项")
    return StaticVerdict(not forbidden and not unavailable, forbidden, unavailable)


def _const_text(v: ast.expr) -> str:
    """调用参数里能静态读出的字符串（常量 / f-string 的常量段拼起来）；读不出 → 空串。"""
    if isinstance(v, ast.Constant) and isinstance(v.value, str):
        return v.value
    if isinstance(v, ast.JoinedStr):
        return "".join(x.value for x in v.values if isinstance(x, ast.Constant) and isinstance(x.value, str))
    return ""


def _duck_connect_call(v: ast.expr, mods: set[str]) -> bool:
    """duckdb.connect(…) / lucia.duck(…) 这种调用（得到 duckdb 连接）。"""
    if not isinstance(v, ast.Call) or not isinstance(v.func, ast.Attribute) or not isinstance(v.func.value, ast.Name):
        return False
    return (v.func.value.id in mods and v.func.attr == "connect") or (v.func.value.id == "lucia" and v.func.attr == "duck")


def _duck_names(tree: ast.AST) -> tuple[set[str], set[str]]:
    """→ (duckdb 模块的名字·含 import duckdb as x, 由 duckdb.connect() / lucia.duck() 赋值得到的连接名)。"""
    mods: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            mods |= {a.asname or a.name for a in n.names if a.name == "duckdb"}
    conns: set[str] = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Assign) and _duck_connect_call(n.value, mods):
            conns |= {t.id for t in n.targets if isinstance(t, ast.Name)}
        elif isinstance(n, (ast.With, ast.AsyncWith)):
            for it in n.items:
                if _duck_connect_call(it.context_expr, mods) and isinstance(it.optional_vars, ast.Name):
                    conns.add(it.optional_vars.id)
    return mods, conns


def _duck_cfg_ok(call: ast.Call) -> bool:
    """duckdb.connect 的 config 只许字面量 dict、键都在 _DUCK_CFG_OK 里；没给 config → 行。"""
    cfgs = [kw.value for kw in call.keywords if kw.arg == "config"]
    if len(call.args) >= 3:
        cfgs.append(call.args[2])
    if any(kw.arg is None for kw in call.keywords):        # connect(**kw)：读不出
        return False
    for c in cfgs:
        if not isinstance(c, ast.Dict) or any(
                not (isinstance(k, ast.Constant) and isinstance(k.value, str) and k.value.lower() in _DUCK_CFG_OK)
                for k in c.keys):
            return False
    return True


# ── 2. 受管制名单（自查·更宽）────────────────────────────────────────────────
async def restricted_names() -> set[str] | None:
    """受管制品类的产品名 / 通用名 / 品牌名 / 产品编号 / 批准文号 + 品类名本身。读不到 → None（调用方从严）；
    确实没有受管制品 → 只有品类名的集合（不是空集·品类名恒在）。只读查询，不碰 kb_tool / rx_* 任何逻辑。"""
    try:
        from poc_pharma.db.db_client import get_connection
        from poc_pharma.shared.rx_categories import refresh_extra, sensitive_categories
        await refresh_extra()
        cats = [c for c in sensitive_categories() if c]
        async with get_connection() as conn:
            rows = await conn.fetch(
                "SELECT product_id, product_name, generic_name, brand_name, approval_no FROM products "
                "WHERE category = ANY($1::text[])", cats)
    except Exception:  # noqa: BLE001 - 读不到 = 从严
        return None
    names: set[str] = {c for c in cats if len(c) >= 2}
    for r in rows:
        for k in ("product_name", "generic_name", "brand_name"):
            v = str(r[k] or "").strip()
            if len(v) >= 2:
                names.add(v)
        for k in ("product_id", "approval_no"):
            v = str(r[k] or "").strip()
            if len(v) >= 3:
                names.add(v)
    return names


def has_rx(value: Any, names: set[str] | None) -> bool:
    if not names or not isinstance(value, str) or not value:
        return False
    return any(n in value for n in names)


def any_rx(texts: list[str], names: set[str] | None) -> bool:
    return any(has_rx(t, names) for t in texts)


def _price_pat() -> Any:
    from poc_pharma.shared.rx_scrub import _PRICE_PAT  # 价格写法唯一来源（只读用·不改）
    return _PRICE_PAT


def scrub_cell(v: Any, names: set[str] | None) -> Any:
    if isinstance(v, str) and has_rx(v, names):
        pat = _price_pat()
        if pat.search(v):
            return pat.sub(PLACEHOLDER, v)
    return v


# ── 3a. 表格 ─────────────────────────────────────────────────────────────────
def _cell_ok(v: Any) -> Any:
    if v is None or isinstance(v, (bool, str)):
        return v[:32_000] if isinstance(v, str) else v
    if isinstance(v, int):
        return v if abs(v) < 10 ** 15 else str(v)
    if isinstance(v, float):
        return v if v == v and v not in (float("inf"), float("-inf")) else None
    return str(v)[:32_000]


def parse_table(raw: bytes) -> dict[str, Any] | None:
    """中间格式校验：{"kind":"table","fmt":…,"columns":[…],"rows":[[…]]}·20 万格上限。不合规 → None。"""
    try:
        d = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(d, dict) or d.get("kind") != "table":
        return None
    cols, rows = d.get("columns") or [], d.get("rows") or []
    if not isinstance(cols, list) or not isinstance(rows, list):
        return None
    if not all(isinstance(r, list) for r in rows):
        return None
    width = max([len(cols)] + [len(r) for r in rows]) if (cols or rows) else 0
    if width * (len(rows) + 1) > MAX_CELLS or width > 16_384 or len(rows) > 1_048_000:
        return None
    fmt = d.get("fmt") if d.get("fmt") in ("xlsx", "csv", "both") else "xlsx"
    return {"columns": [str(c)[:255] for c in cols], "rows": [[_cell_ok(v) for v in r] for r in rows], "fmt": fmt}


def guard_table(t: dict[str, Any], names: set[str] | None) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """逐格扫：受管制行的钱类列置空；表头含受管制名的列里、行标签是钱类的格置空；文字格「受管制名 + 价格」同现抹价。
    名单读不到 → 含钱类列的表格整份扣下（从严）。返回 (表格或 None, 说明)。"""
    cols = list(t["columns"])
    rows = [list(r) for r in t["rows"]]
    money = {i for i, c in enumerate(cols) if MONEY_HDR.search(c)}
    if names is None:
        if money:
            return None, {"withheld": "names_unavailable"}
        return {"columns": cols, "rows": rows, "fmt": t.get("fmt", "xlsx")}, {"cells_hidden": 0, "rx_rows": 0}
    rx_cols = {i for i, c in enumerate(cols) if has_rx(c, names)}
    hidden = rx_rows = 0
    any_rx_money = any(any(has_rx(v, names) for v in r) for r in rows) and bool(money)
    for r in rows:
        row_rx = any(has_rx(v, names) for v in r)
        rx_rows += row_rx
        label_money = bool(r) and isinstance(r[0], str) and bool(MONEY_HDR.search(r[0]))
        for i in range(len(r)):
            before = r[i]
            if row_rx and i in money and r[i] is not None:
                r[i] = None
            elif any_rx_money and i in money and r[i] is not None and r and isinstance(r[0], str) \
                    and TOTAL_LABEL.match(r[0]):
                r[i] = None
            elif i in rx_cols and label_money and isinstance(r[i], (int, float, str)) and i != 0:
                r[i] = None
            else:
                r[i] = scrub_cell(r[i], names)
            hidden += before != r[i]
    cols = [scrub_cell(c, names) for c in cols]
    return {"columns": cols, "rows": rows, "fmt": t.get("fmt", "xlsx")}, {"cells_hidden": hidden, "rx_rows": rx_rows}


def build_xlsx(t: dict[str, Any], note: bool, lang: str = "zh") -> bytes:
    """受信重建：只写值。字符串一律 write_string（关掉「当公式 / 当网址 / 当数字」）——sheet XML 里不会有公式元素。"""
    import xlsxwriter  # type: ignore[import-untyped]
    buf = io.BytesIO()
    wb = xlsxwriter.Workbook(buf, {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False,
                                   "strings_to_numbers": False})
    wb.set_properties({"title": "", "author": "", "company": "", "comments": ""})
    lang = lang if lang in NOTE_L else "zh"
    ws = wb.add_worksheet({"zh": "结果", "en": "Result", "ms": "Hasil"}[lang])
    for j, c in enumerate(t["columns"]):
        ws.write_string(0, j, str(_loc_cell(c, lang)))
    for i, r in enumerate(t["rows"], start=1):
        for j, v in enumerate(r):
            if v is None:
                ws.write_blank(i, j, None)
            elif isinstance(v, bool):
                ws.write_string(i, j, "是" if v else "否")
            elif isinstance(v, (int, float)):
                ws.write_number(i, j, v)
            else:
                ws.write_string(i, j, str(_loc_cell(v, lang)))
    if note:
        ws.write_string(len(t["rows"]) + 2, 0, NOTE_L[lang])
    wb.close()
    return buf.getvalue()


def build_csv(t: dict[str, Any], note: bool, lang: str = "zh") -> bytes:
    lang = lang if lang in NOTE_L else "zh"

    def _c(v: Any) -> Any:
        v = _loc_cell(v, lang)
        if v is None:
            return ""
        if isinstance(v, str) and v.startswith(FORMULA_LEAD):
            return "'" + v
        return v
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([_c(c) for c in t["columns"]])
    for r in t["rows"]:
        w.writerow([_c(v) for v in r])
    if note:
        w.writerow([])
        w.writerow([NOTE_L[lang]])
    return buf.getvalue().encode("utf-8-sig")


# ── 3b. 图表规格 / 平面标注规格 ───────────────────────────────────────────────
CHART_TYPES = ("bar", "hbar", "line", "pie", "scatter", "funnel", "heatmap", "gantt")   # 加漏斗 / 热力图 / 甘特图
CHART_MAX_SERIES = 8     # guard_chart 收的系列数上限；图表还原（chart_restore.normalize）按同一个数截（xa）
_ISO_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?)?$")


def parse_spec(raw: bytes, kind: str) -> dict[str, Any] | None:
    try:
        d = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(d, dict) or d.get("kind") != kind:
        return None
    if kind == "chart" and d.get("type") not in CHART_TYPES:
        return None
    if kind == "plan" and not isinstance(d.get("base"), str):
        return None
    return d


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def guard_chart(spec: dict[str, Any], names: set[str] | None) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """横轴 / 系列名含受管制名时，钱类系列的对应数值置空（数量类放行）；标题 / 轴名含受管制名 → 钱类系列整条置空。
    名单读不到 + 有钱类系列 → 整份扣下。"""
    labels = [str(x)[:60] if x is not None else "" for x in (spec.get("x") or [])][:200]
    series_in = [s for s in (spec.get("series") or []) if isinstance(s, dict)][:CHART_MAX_SERIES]
    is_money = [bool(MONEY_HDR.search(f"{s.get('name', '')} {s.get('unit', '')}")) for s in series_in]
    # 标题 / 横轴名 / 纵轴名写了受管制名（「管制品A 月度单价走势」·横轴只是月份）→ 整张图都在说它，钱类系列整条置空（数量类
    # 照常）；这时标题 / 轴名本身说的是钱（单价 / 金额 / 元…），没写单位的系列也当钱类。原来只看横轴类别与系列名。
    # chart_restore 同走这里。名单读不到：标题 / 轴名说的是钱也算「有钱类系列」→ 整份扣下（从严）。
    heads = " ".join(str(spec.get(k) or "") for k in ("title", "x_label", "y_label"))
    heads_money = bool(MONEY_HDR.search(heads))
    if names is None and (any(is_money) or (heads_money and series_in)):
        return None, {"withheld": "names_unavailable"}
    hidden = 0
    out_series = []
    ylabels = [str(y)[:60] if y is not None else "" for y in (spec.get("y") or [])][:200]
    whole_rx = has_rx(heads, names)
    if whole_rx and heads_money:      # 标题 / 轴名说的是钱：自己没写单位的系列按标题当钱类（写了「盒 / 件」等单位的照常）
        is_money = [m or not str(s.get("unit") or "").strip() for m, s in zip(is_money, series_in, strict=True)]
    for s, money in zip(series_in, is_money, strict=False):
        sname = str(s.get("name", ""))[:60]
        s_rx = whole_rx or has_rx(sname, names)              # 系列名或整张图（标题 / 轴名）含受管制名
        vals_in = list(s.get("values") or [])[:2000]
        if spec.get("type") == "heatmap":
            # 行 = y、列 = x：行名 / 列名 / 系列名含受管制名的钱类格置空（数量类放行）
            grid = []
            for ri, row in enumerate(vals_in[:200]):
                cells = []
                for ci, v in enumerate(list(row)[:200] if isinstance(row, list) else []):
                    nv = _num(v)
                    rl = ylabels[ri] if ri < len(ylabels) else ""
                    cl = labels[ci] if ci < len(labels) else ""
                    if money and nv is not None and (has_rx(rl, names) or has_rx(cl, names) or s_rx):
                        nv = None
                        hidden += 1
                    cells.append(nv)
                grid.append(cells)
            out_series.append({"name": scrub_cell(sname, names), "unit": str(s.get("unit", ""))[:20], "values": grid})
            continue
        if spec.get("type") == "gantt":
            # 甘特图的值是 [开始, 结束]（数字或 YYYY-MM-DD）——不是钱；只收这两种写法，别的丢掉
            pairs: list[Any] = []
            for p in vals_in:
                ok = (isinstance(p, list) and len(p) == 2
                      and all(_num(t) is not None or (isinstance(t, str) and _ISO_DAY.match(t)) for t in p))
                pairs.append([(_num(t) if _num(t) is not None else str(t)) for t in p] if ok else None)
            out_series.append({"name": scrub_cell(sname, names), "unit": "", "values": pairs})
            continue
        if spec.get("type") == "scatter":
            pts = [[_num(p[0]), _num(p[1])] for p in vals_in if isinstance(p, list) and len(p) == 2]
            if money and s_rx:
                hidden += len(pts)
                pts = []
            out_series.append({"name": scrub_cell(sname, names), "unit": str(s.get("unit", ""))[:20], "values": pts})
            continue
        vals = []
        for i, v in enumerate(vals_in):
            nv = _num(v)
            lb = labels[i] if i < len(labels) else ""
            if money and nv is not None and (has_rx(lb, names) or s_rx):
                nv = None
                hidden += 1
            vals.append(nv)
        out_series.append({"name": scrub_cell(sname, names), "unit": str(s.get("unit", ""))[:20], "values": vals})
    out = {"kind": "chart", "type": spec.get("type"), "title": scrub_cell(str(spec.get("title", ""))[:60], names),
           "x": [scrub_cell(lb, names) for lb in labels], "series": out_series,
           **({"y": [scrub_cell(lb, names) for lb in ylabels]} if ylabels else {}),
           "x_label": scrub_cell(str(spec.get("x_label", ""))[:40], names),
           "y_label": scrub_cell(str(spec.get("y_label", ""))[:40], names)}
    return out, {"values_hidden": hidden}


def guard_plan(spec: dict[str, Any], names: set[str] | None, input_names: set[str]) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    base = str(spec.get("base") or "")
    if base not in input_names:
        return None, {"withheld": "base_not_input"}
    pat = _price_pat()

    def _txt(s: Any, n: int) -> str:
        t = str(s or "")[:n]
        if names is None and pat.search(t):
            return PLACEHOLDER          # 名单读不到：标注里带价格样式的一律抹掉
        return str(scrub_cell(t, names))

    markers = []
    for m in (spec.get("markers") or [])[:20000]:
        x, y = _num(m.get("x")) if isinstance(m, dict) else None, _num(m.get("y")) if isinstance(m, dict) else None
        if x is None or y is None:
            continue
        col = str(m.get("color") or "red")
        markers.append({"x": x, "y": y, "label": _txt(m.get("label"), 40), "color": col if _COLOR_RE.match(col) else "red"})
    labels = []
    for t in (spec.get("labels") or [])[:2000]:
        x, y = _num(t.get("x")) if isinstance(t, dict) else None, _num(t.get("y")) if isinstance(t, dict) else None
        if x is not None and y is not None:
            labels.append({"x": x, "y": y, "text": _txt(t.get("text"), 60)})
    out = {"kind": "plan", "base": base, "title": _txt(spec.get("title"), 80),
           "layers": [str(x)[:60] for x in (spec.get("layers") or [])][:200], "markers": markers, "labels": labels}
    return out, {"markers": len(markers)}


# ── 3c. 图片 ─────────────────────────────────────────────────────────────────
MAX_PIXELS = 40_000_000


def rebuild_png(raw: bytes) -> bytes | None:
    """从像素重建（去掉 PNG 文本块 / 尾部夹带 / 元数据·同 image_privacy 思路）。打不开 / 太大 → None。"""
    try:
        from PIL import Image
        with Image.open(io.BytesIO(raw)) as im:
            if im.format != "PNG" or im.width * im.height > MAX_PIXELS:
                return None
            im.load()
            mode = im.mode if im.mode in ("RGB", "RGBA", "L", "LA") else "RGBA"
            src = im.convert(mode)
            clean = Image.frombytes(mode, src.size, src.tobytes())
        out = io.BytesIO()
        clean.save(out, format="PNG", optimize=True)
        return out.getvalue()
    except Exception:  # noqa: BLE001
        return None


def for_model(png: bytes, long_edge: int = 1568) -> bytes | None:
    """给模型看的版本：长边 ≤ 1568 像素。"""
    try:
        from PIL import Image
        with Image.open(io.BytesIO(png)) as src:
            src.load()
            w, h = src.size
            im = src.resize((max(1, int(w * long_edge / max(w, h))), max(1, int(h * long_edge / max(w, h))))) \
                if max(w, h) > long_edge else src.copy()
        out = io.BytesIO()
        im.save(out, format="PNG", optimize=True)
        return out.getvalue()
    except Exception:  # noqa: BLE001
        return None


# ── 4. 文字 ───────────────────────────────────────────────────────────────────
_NUM = re.compile(r"(?<![A-Za-z_])\d[\d,]*(?:\.\d+)?")


def mask_rx_lines(text: str, names: set[str]) -> str:
    """程序打印的文字里，含受管制名的那一行的数字一律隐藏（品名里自带的数字不动）。
    为什么比表格更严：表格分得清「数量列 / 金额列」，自由文字分不清——`管制品A  3  128  384` 这种对齐输出里的裸数字，
    价格写法认不出、出口 filter_rx_price 也认不出（它要货币符号或「单价」等字样紧挨数字）。数量请以附件表格为准（表格里数量照常给）。"""
    if not names:
        return text
    hit = sorted((n for n in names if n), key=len, reverse=True)
    split_re = re.compile("(" + "|".join(re.escape(n) for n in hit) + ")")
    out = []
    for line in text.split("\n"):
        if not any(n in line for n in hit):
            out.append(line)
            continue
        parts = split_re.split(line)
        out.append("".join(p if i % 2 else _NUM.sub(PLACEHOLDER, p) for i, p in enumerate(parts)))
    return "\n".join(out)


def mask_numbers(text: str, names: set[str] | None) -> str:
    """整段当作「含受管制名」：每一处数字都隐藏（受管制品名里自带的数字不动）。名单为空 / 读不到 → 所有数字都隐藏。给「标题 /
    节标题写了受管制名、正文另起一栏写数字」这种跨栏目的场景用（报告各栏分开判会漏）。"""
    s = text or ""
    hit = sorted((n for n in (names or ()) if n), key=len, reverse=True)
    if not hit:
        return _NUM.sub(PLACEHOLDER, s)
    split_re = re.compile("(" + "|".join(re.escape(n) for n in hit) + ")")
    parts = split_re.split(s)
    return "".join(p if i % 2 else _NUM.sub(PLACEHOLDER, p) for i, p in enumerate(parts))


async def scrub_text(text: str, names: set[str] | None, *, chat_id: str = "", eid: Any = None) -> tuple[str, bool]:
    """程序输出 → 给模型的文字。返回 (处理后文字, 是否中和过注入)。
    ① rx_scrub（只调用·认产品名）② 宽名单「品名 + 价格同现」抹价 ③ 名单读不到且有价格样式 → 价格全抹 ④ 注入中和。"""
    s = text or ""
    try:
        from poc_pharma.shared import rx_scrub
        s = await rx_scrub.scrub_text(s)
    except Exception:  # noqa: BLE001
        pass
    pat = _price_pat()
    if names is None:
        if pat.search(s):
            s = pat.sub(PLACEHOLDER, s)
    elif has_rx(s, names):
        if pat.search(s):
            s = pat.sub(PLACEHOLDER, s)
        s = mask_rx_lines(s, names)
    neutralized = False
    try:
        # 只用纯函数 scan（零 IO）：inspect 在对外面会把原文送判断引擎（外部服务）——程序输出里常有用户文件的数据，与「数据不出
        # 客户机」冲突（设计 #7：判断引擎不接）。命中就中和 + 留痕；会话污染标记由调用方统一打。
        from poc_pharma.shared import injection_guard
        v = injection_guard.scan(s, aggressive=True)
        if v.blocked():
            s = injection_guard.neutralize(s)
            neutralized = True
            try:
                from poc_pharma.shared.observability import log_decision
                log_decision("compute_output_injection", categories=",".join(v.categories)[:80], eid=eid)
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001 - 防线 4 非承重
        pass
    return s, neutralized


# ── 5. 统一口径：整份判定 + 抹价─────────────────────────────
# 为什么要收拢：各条新出口原来各写一套——有的「整份判定 → 命中就抹价格写法 + 裸数字」（时间索引 / 全局搜索），
# 有的只抹带货币符号的写法、只藏含品名那一行（面谈纪要 / 手写 / 邮件…）。于是「一问一答」（品名在上一段、价格在下一段）、
# 「品名在文件名 / 标题、价格在正文」、「一盒 128 块」（没有货币符号）这几种报价照样漏。以后新出口一律用这一组：
#   rx_hit(全部文字, 名单)        → 整份判一次：名单读不到（None）当命中；否则任一段含宽名单里的名字即命中；
#   mask_price(一段文字, 名单)     → 命中后每一段的抹法：价格写法 → 占位，其余裸数字也 → 占位；
#                                   受管制品名里自带的数字（「国药准字H001」）、紧贴拉丁字母的编号（H001 / A12）、
#                                   紧跟规格单位的数字（10mg / 5 ml / 0.5g / 100IU）保留——它们不是价格，抹了反而看不懂；
#   guard_texts(多段, 名单, context=…) → 上面两步合起来（context 只参与判定、不改：文件名 / 整页认字 / 转写原文…）；
#   outbound_ok(要发出的文字, …)   → 对外发出、又是人改过的稿（抹不掉只能拦）：与短信同一判定。
# 没命中 = 原样返回（与原来逐字节一样）。只读调用 rx_scrub 的价格写法与 rx_scrub.scrub_text，价格红线文件一字不改。
_SPEC_UNIT = r"(?:mcg|μg|µg|ug|mg|kg|g|ml|mL|ML|l|L|iu|IU|cm|mm)"
_NUM_TOKEN = re.compile(r"(?<![0-9_])\d[\d,]*(?:\.\d+)?(\s?" + _SPEC_UNIT + r"(?![A-Za-z]))?")
_CODE_LETTERS = 3        # 紧贴在数字前面的拉丁字母不超过这么多个 = 编号（H001 / A12 / SKU12）；更长的（price128）照抹


def rx_hit(texts: Any, names: set[str] | None) -> bool:
    """整份判定：名单读不到（None）→ 命中（从严）；否则任一段含受管制名 → 命中。texts 可以是字符串或字符串列表。"""
    if names is None:
        return True
    if isinstance(texts, str):
        texts = [texts]
    return any_rx([str(t or "") for t in (texts or [])], names)


def _num_masker(names: set[str] | None, ph: str) -> Any:
    keep = sorted((n for n in (names or ()) if n), key=len, reverse=True)
    split_re = re.compile("(" + "|".join(re.escape(n) for n in keep) + ")") if keep else None

    def _sub(m: re.Match[str]) -> str:
        if m.group(1):                                   # 紧跟规格单位：10mg / 5 ml
            return m.group(0)
        i = j = m.start()
        while j > 0 and m.string[j - 1].isascii() and m.string[j - 1].isalpha():
            j -= 1
        return m.group(0) if 0 < i - j <= _CODE_LETTERS else ph

    def _mask(s: str) -> str:
        if split_re is None:
            return _NUM_TOKEN.sub(_sub, s)
        return "".join(p if i % 2 else _NUM_TOKEN.sub(_sub, p) for i, p in enumerate(split_re.split(s)))
    return _mask


def mask_price(text: str, names: set[str] | None, ph: str = PLACEHOLDER) -> str:
    """命中后的统一抹法（单段）：价格写法 → 占位；其余裸数字 → 占位（受管制品名里的数字 / 紧贴字母的编号 / 规格数字保留）。
    调用方先用 rx_hit 判过整份；这里不再判（命中了才调）。"""
    s = str(text or "")
    if not s:
        return s
    s = _price_pat().sub(ph, s)
    return str(_num_masker(names, ph)(s))


def guard_texts(texts: list[str], names: set[str] | None, *, context: Any = (),
                ph: str = PLACEHOLDER) -> tuple[list[str], bool]:
    """整份判定 + 逐段抹：texts（与 context 一起）判一次；命中 → 每段 mask_price；没命中 → 原样。返回 (各段, 是否命中)。"""
    texts = [str(t or "") for t in (texts or [])]
    ctx = [context] if isinstance(context, str) else [str(c or "") for c in (context or ())]
    if not rx_hit([*texts, *ctx], names):
        return texts, False
    mask = _num_masker(names, ph)
    pat = _price_pat()
    return [mask(pat.sub(ph, t)) if t else t for t in texts], True


async def guard_texts_now(texts: list[str], *, context: Any = (), ph: str = PLACEHOLDER) -> tuple[list[str], bool]:
    """同 guard_texts，名单按此刻现读（读不到 = 命中）。"""
    return guard_texts(texts, await restricted_names(), context=context, ph=ph)


_ANY_DIGIT = re.compile(r"\d")


async def outbound_ok(text: str, *, context: Any = ()) -> bool:
    """人改过、要原样发出去的稿（邮件正文…）能不能发——与短信（channels/sms_api._rx_ok）同一判定：
    ① 宽名单读不到 → 不能；② text / context 里有受管制名，且 text 去掉名字本身后还有任何数字 → 不能（抹不掉就不发）；
    ③ rx_scrub 会改动 text（品名 + 价格同现）→ 不能。判不了一律不能。context 只参与「有没有受管制名」的判定（如邮件主题）。"""
    try:
        names = await restricted_names()
    except Exception:  # noqa: BLE001
        names = None
    if names is None:
        return False
    body = str(text or "")
    ctx = [context] if isinstance(context, str) else [str(c or "") for c in (context or ())]
    if any_rx([body, *ctx], names):
        rest = body
        for n in sorted((n for n in names if n), key=len, reverse=True):
            rest = rest.replace(n, " ")
        if _ANY_DIGIT.search(rest):
            return False
    try:
        from poc_pharma.shared.rx_scrub import scrub_text as _rx
        return (await _rx(body)) == body
    except Exception:  # noqa: BLE001
        return False
