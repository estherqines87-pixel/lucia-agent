# ruff: noqa: N802 - 测试名用中文写清楚锁的是什么
"""计算沙箱·工具包行为锁。

- 依赖：只收宽松许可证（GPL / LGPL 的不加·有宽松替代就用替代）、全部按哈希锁、两种架构都有安装包；
- 静态检查：新库零误杀；公式写法 / 数据集下载器 / cpca 直导入是「改写即可」不是绊线；duckdb 的 SQL query 不误报；
- lucia_kit 纯函数（主环境就能跑的部分）：金额大写、日期 / 数字解析、编码识别、趋势与预测兜底、异常值、RFM / 流失 / 价值、
  关联规则、财务公式、名称匹配、地址拆分（合成的行政区划表）、路线、图纸面积（ezdxf 真读合成 DXF）、Word 表格；
- 新图表（漏斗 / 热力图 / 甘特图）规格与价格红线：钱类格子遇受管制名置空、甘特图只收日期 / 数字；散点值不再被写成字符串（旧 bug）；
- 受信提取认老版 Excel / Big5 / UTF-16（拿来扫受管制名）；计算镜像只多一份 lucia_kit.py，零内部叫法、不联网、不写家目录。
需要分析库（pandas / statsmodels / python_calamine…）的那部分在计算镜像里才有，这里只做不依赖它们的；真容器端到端见
test_compute_container_e2e.py（opt-in）。
"""
from __future__ import annotations

import ast
import asyncio
import csv
import importlib
import json
import math
import pathlib
import re
import subprocess
import sys

import pytest

from poc_pharma.shared import compute_agent as agent
from poc_pharma.shared import compute_guard as g
from poc_pharma.tests.unit._stable import stable

ROOT = pathlib.Path(__file__).resolve().parents[3]
SBX = ROOT / "poc_pharma" / "compute_sandbox"
NAMES = {"管制品A", "GEN-A", "P0099", "国药准字H001", "受管制品类"}


@pytest.fixture(scope="module")
def kit():
    sys.path.insert(0, str(SBX))
    try:
        import lucia_kit
        importlib.reload(lucia_kit)
        yield lucia_kit
    finally:
        sys.path.remove(str(SBX))


@pytest.fixture
def lucia_mod(tmp_path, monkeypatch):
    monkeypatch.setenv("LUCIA_WORK", str(tmp_path))
    sys.path.insert(0, str(SBX))
    try:
        import lucia
        importlib.reload(lucia)
        (tmp_path / "out").mkdir()
        yield lucia
    finally:
        sys.path.remove(str(SBX))


# ═══════════════ 依赖：许可证 / 哈希锁 / 架构 ═══════════════
_NEW_PKGS = {"scipy", "statsmodels", "patsy", "formulaic", "interface-meta", "narwhals", "wrapt", "scikit-learn", "joblib",
             "cloudpickle", "threadpoolctl", "duckdb", "xlrd", "python-calamine", "pdfplumber", "pdfminer.six", "pypdfium2",
             "charset-normalizer", "cryptography", "cffi", "pycparser", "python-docx", "lxml", "chinesecalendar", "holidays",
             "rjieba", "networkx", "rapidfuzz", "cpca", "pyahocorasick", "pypinyin"}


def _pins(path: pathlib.Path) -> dict[str, str]:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if "==" in line:
            n, v = line.split("==", 1)
            out[n.strip().lower()] = v.strip()
    return out


def test_依赖_工具包新增都钉了版本_带哈希_两种架构都有():
    pins = _pins(ROOT / "deps/compute.txt")
    assert _NEW_PKGS <= set(pins), _NEW_PKGS - set(pins)
    lock = (ROOT / "deps/compute.lock").read_text(encoding="utf-8")
    for n in _NEW_PKGS:
        m = re.search(rf"^{re.escape(n)}=={re.escape(pins[n])} \\\n((?:    --hash=sha256:[0-9a-f]{{64}}.*\n)+)    # ↑ 架构：(.*)$",
                      lock, re.M | re.I)
        assert m, n
        assert set(m.group(2).split()) == {"x86_64", "aarch64"}, n


def test_依赖_与主镜像共用的包同版本():
    main = _pins(ROOT / "requirements.txt")
    comp = _pins(ROOT / "deps/compute.txt")
    for n in ("pypdfium2", "charset-normalizer", "cryptography", "cffi", "pycparser", "python-docx", "lxml", "numpy",
              "pillow", "openpyxl", "pypdf", "packaging"):
        if n in main:
            assert comp[n] == main[n], n
    torch = _pins(ROOT / "deps/torch.txt")
    assert comp["networkx"] == torch["networkx"]


def test_镜像_新库导入自检与行政区划数据都在构建里核对():
    df = (ROOT / "deploy/compute/Dockerfile").read_text(encoding="utf-8")
    for mod in ("statsmodels.api", "sklearn.cluster", "duckdb", "xlrd", "python_calamine", "pdfplumber", "docx",
                "chinese_calendar", "holidays", "rjieba", "networkx", "rapidfuzz", "pypinyin", "ahocorasick"):
        assert mod in df, mod
    assert 'test -s "$sp/cpca/resources/adcodes.csv"' in df
    src = (ROOT / "poc_pharma/shared/compute_agent.py").read_text(encoding="utf-8")
    assert "'autoinstall_known_extensions': False" in src and "print('libs ok')" in src
    assert '"lucia_kit.py"' in src and agent.VERSION == "1.2"


# ═══════════════ 静态检查：新库零误杀 / 改写类不是绊线 ═══════════════
NEW_OK = [
    "import lucia\ndf = lucia.read_table(lucia.uploads()[0])\nprint(df.head())",
    "import lucia\nprint(lucia.forecast([1,2,3,4,5], 2))",
    "import duckdb\ncon = duckdb.connect()\nprint(con.query('select 1').fetchall())",
    "import duckdb\nprint(duckdb.query(\"select 42\").fetchall())",
    "import statsmodels.api as sm\nimport numpy as np\nX = sm.add_constant(np.arange(10))\nprint(sm.OLS(np.arange(10), X).fit().params)",
    "from statsmodels.tsa.holtwinters import ExponentialSmoothing\nprint(ExponentialSmoothing([1,2,3,4,5,6]).fit().forecast(2))",
    "from sklearn.cluster import KMeans\nprint(KMeans(n_clusters=2, n_init=10).fit([[0],[1],[10],[11]]).labels_)",
    "from sklearn.ensemble import IsolationForest\nprint(IsolationForest(random_state=0).fit_predict([[1],[1],[9]]))",
    "import scipy.stats as st\nprint(st.linregress([1,2,3],[2,4,6]))",
    "from scipy.optimize import linear_sum_assignment\nprint(linear_sum_assignment([[1,2],[2,1]]))",
    "import xlrd\nprint(xlrd.open_workbook)",
    "from python_calamine import CalamineWorkbook\nprint(CalamineWorkbook)",
    "import pdfplumber\nwith pdfplumber.open(lucia.uploads()[0]) as pdf:\n    print(pdf.pages[0].extract_tables())",
    "import docx\nd = docx.Document(lucia.uploads()[0])\nprint(len(d.tables))",
    "import chinese_calendar\nfrom datetime import date\nprint(chinese_calendar.is_workday(date(2026,10,8)))",
    "import holidays\nprint(holidays.MY(years=2026))",
    "import rjieba\nprint(rjieba.cut('配送太慢'))",
    "import networkx as nx\ng = nx.Graph([(1,2)])\nprint(nx.degree_centrality(g))",
    "from rapidfuzz import fuzz, process\nprint(fuzz.WRatio('a','b'))",
    "from pypinyin import lazy_pinyin\nprint(lazy_pinyin('张三'))",
    "from charset_normalizer import from_bytes\nprint(from_bytes(b'abc').best())",
]


@pytest.mark.parametrize("code", NEW_OK)
def test_静态检查_工具包新库零误杀(code):
    v = g.static_check(code)
    assert v.ok, (code, v.forbidden, v.unavailable)


@pytest.mark.parametrize("code,hit", [
    ("import statsmodels.formula.api as smf", "statsmodels.formula.api"),
    ("from statsmodels import formula", "statsmodels.formula"),
    ("import patsy", "patsy"),
    ("import cpca", "cpca"),
    ("from sklearn.datasets import fetch_openml", "sklearn.datasets"),
    ("import statsmodels.api as sm\nsm.OLS.from_formula('y ~ x', {})", ".from_formula()（公式写法）"),
])
def test_静态检查_公式写法与数据集下载器_改写即可_不报警(code, hit):
    v = g.static_check(code)
    assert not v.ok and not v.forbidden and hit in v.unavailable, (v.forbidden, v.unavailable)
    assert "sm.OLS(y, X)" in v.message() and "lucia.split_address" in v.message()


def test_静态检查_原有绊线一条不松():
    for code in ("import os", "import pandas as pd\npd.DataFrame().query('a > 1')", "eval('1')",
                 "import duckdb\nduckdb.query(x)", "import numpy as np\nnp.load('x', allow_pickle=True)"):
        v = g.static_check(code)
        assert not v.ok and v.forbidden, code


# ═══════════════ lucia_kit：主环境能跑的纯函数 ═══════════════
@pytest.mark.parametrize("amount,want", [
    (0, "零元整"), (0.5, "伍角"), (0.05, "伍分"), (1.05, "壹元零伍分"), (1, "壹元整"), (10, "壹拾元整"), (1001, "壹仟零壹元整"),
    (10010, "壹万零壹拾元整"), (100000, "壹拾万元整"), (1010000, "壹佰零壹万元整"), (20000000, "贰仟万元整"),
    (100000001, "壹亿零壹元整"), (1234.56, "壹仟贰佰叁拾肆元伍角陆分"), (1000000000000, "壹万亿元整"),
    (3005.07, "叁仟零伍元零柒分"), (60036, "陆万零叁拾陆元整"), (-12.3, "负壹拾贰元叁角"), ("¥1,234.50", "壹仟贰佰叁拾肆元伍角"),
    (0.125, "壹角叁分"),
])
def test_金额大写(kit, amount, want):
    assert kit.rmb_upper(amount) == want


def test_金额大写_认不出与太大_报错(kit):
    with pytest.raises(ValueError):
        kit.rmb_upper("abc")
    with pytest.raises(ValueError):
        kit.rmb_upper(10 ** 17)


def test_数字与日期解析(kit):
    assert kit.to_number("¥1,234.5") == 1234.5 and kit.to_number("1.2万") == 12000 and kit.to_number("(300)") == -300
    assert kit.to_number("12%") == pytest.approx(0.12) and kit.to_number("RM 50") == 50 and kit.to_number("x") is None
    import datetime as dt
    for s in ("2026年1月5日", "2026/1/5", "20260105", "2026-01-05 10:00:00", "2026.1.5"):
        assert kit.to_date(s) == dt.date(2026, 1, 5), s
    assert kit.to_date(46000) == dt.date(2025, 12, 9) and kit.to_date("不是日期") is None


def test_编码识别_GBK与Big5与UTF16不乱码(kit, tmp_path):
    gbk = "客户,金额\n张三,100\n李四,200\n".encode("gbk")
    assert kit.detect_encoding(gbk) == "gb18030"
    assert kit.detect_encoding("客戶,金額\n陳大文,100\n".encode("big5")) == "big5"
    assert kit.detect_encoding("a\tb".encode("utf-16")) == "utf-16"
    assert kit.detect_encoding("中文".encode("utf-8-sig")) == "utf-8-sig"
    p = tmp_path / "x.csv"
    p.write_bytes(gbk)
    assert kit.read_text(str(p)).startswith("客户,金额")


def test_趋势_与预测在没有统计库时退回直线外推(kit):
    tr = kit.trend([1, 2, 3, 4, 5])
    assert tr["slope"] == pytest.approx(1.0) and tr["direction"] == "上升" and tr["r2"] == pytest.approx(1.0)
    assert kit.trend([5, 5, 5])["direction"] == "基本持平"
    f = kit.forecast([10, 12, 14, 16, 18], 2)
    assert len(f["forecast"]) == 2 and all(isinstance(x, float) for x in f["forecast"] + f["lower"] + f["upper"])
    assert f["forecast"][0] == pytest.approx(20, abs=1.5) and "不是保证" in f["note"]
    with pytest.raises(ValueError):
        kit.forecast([1, 2], 1)


def test_异常值_IQR与Z分数(kit):
    vals = [10, 11, 9, 10, 12, 11, 10, 200, 9, -50]
    out = kit.anomalies(vals, labels=list("abcdefghij"))
    assert [(o["label"], o["why"][:2]) for o in out] == [("h", "高于"), ("j", "低于")]
    out = kit.anomalies([10] * 30 + [100], method="zscore")
    assert [o["index"] for o in out] == [30]
    assert kit.anomalies([1, 2]) == []


ORDERS = [{"c": "A", "d": "2026-01-01", "a": 100}, {"c": "A", "d": "2026-02-01", "a": 120},
          {"c": "A", "d": "2026-03-01", "a": 130}, {"c": "B", "d": "2025-06-01", "a": 1000},
          {"c": "C", "d": "2026-03-10", "a": 50}]


def test_RFM分群_流失风险_客户价值(kit):
    r = {x["customer"]: x for x in kit.rfm(ORDERS, "c", "d", "a", now="2026-04-01")}
    assert r["A"]["frequency"] == 3 and r["A"]["monetary"] == 350 and r["B"]["recency_days"] == 304
    assert r["B"]["segment"] == "重要挽留客户" and r["C"]["segment"] == "一般发展客户"
    ch = kit.churn_risk(ORDERS, "c", "d", "a", now="2026-06-01")
    assert [x["customer"] for x in ch] == ["B", "A", "C"] and ch[1]["risk"] == "高" and "30 天" in ch[1]["why"]
    cv = kit.customer_value(ORDERS, "c", "d", "a", now="2026-04-01")
    assert cv[0]["customer"] == "A" and cv[0]["risk"] == "低"
    assert kit.rfm([], "c", "d", "a") == [] and kit.churn_risk([{"c": None}], "c", "d") == []


def test_关联规则_买了A常买B(kit):
    rows = [{"o": i, "p": p} for i, ps in enumerate([["A", "B"], ["A", "B", "C"], ["A", "C"], ["B", "C"], ["A", "B"]])
            for p in ps]
    bs = kit.baskets_from(rows, "o", "p")
    assert len(bs) == 5
    rules = kit.assoc_rules(bs, min_count=2)
    ab = next(r for r in rules if r["if_buy"] == "A" and r["also_buy"] == "B")
    assert ab["together"] == 3 and ab["confidence"] == pytest.approx(0.75) and ab["support"] == pytest.approx(0.6)


def test_财务公式(kit):
    assert kit.npv(0.1, [-100, 50, 60]) == pytest.approx(-4.958677, rel=1e-5)
    assert kit.irr([-100, 50, 60]) == pytest.approx(0.0639410, rel=1e-4)
    assert kit.irr([100, 50]) is None
    assert kit.payback([-100, 30, 40, 50]) == pytest.approx(2.6) and kit.payback([-100, 10]) is None
    assert kit.discounted_payback(0.1, [-100, 30, 40, 50]) is None
    assert kit.roi(150, 100) == 0.5 and kit.roi(1, 0) is None
    assert kit.pmt(0.01, 12, 1000) == pytest.approx(-88.8487887, rel=1e-6) and kit.pmt(0, 10, 100) == -10


def test_名称匹配_归一与分组(kit):
    assert kit.norm_name("华润（北京）器械有限公司") == kit.norm_name("华润器械 Co., Ltd.") == "华润器械"
    groups = kit.match_names(["华润器械（北京）有限公司", "华润器械有限公司", "华润器械", "京东", "淘宝"], threshold=88)
    assert len(groups) == 1 and set(groups[0]["members"]) == {"华润器械（北京）有限公司", "华润器械有限公司", "华润器械"}
    m = kit.match_names(["华润器械有限公司", "完全不同"], candidates=["华润器械", "京东"])
    assert m[0]["match"] == "华润器械" and m[1]["match"] is None
    assert kit.similar("A公司", "A 公司") == 100.0


@pytest.fixture
def addr_table(tmp_path):
    rows = [("440000000000", "广东省"), ("440100000000", "广州市"), ("440106000000", "天河区"), ("330000000000", "浙江省"),
            ("330100000000", "杭州市"), ("330106000000", "西湖区"), ("110000000000", "北京市"), ("110100000000", "市辖区"),
            ("110105000000", "朝阳区"), ("220000000000", "吉林省"), ("220100000000", "长春市"), ("220104000000", "朝阳区"),
            ("220200000000", "吉林市"), ("420000000000", "湖北省"), ("429000000000", "省直辖县级行政区划"),
            ("429005000000", "潜江市")]
    p = tmp_path / "adcodes.csv"
    with p.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["adcode", "name", "longitude", "latitude"])
        for code, name in rows:
            w.writerow([code, name, 0, 0])
    return str(p)


def test_地址拆省市区(kit, addr_table):
    got = kit.split_address(["广州市天河区体育西路1号", "浙江杭州西湖区文三路", "北京市朝阳区建国路", "朝阳区建国路8号",
                             "湖北潜江市园林路", "吉林省吉林市"], table=addr_table)
    assert (got[0]["省"], got[0]["市"], got[0]["区"], got[0]["地址"]) == ("广东省", "广州市", "天河区", "体育西路1号")
    assert (got[1]["省"], got[1]["市"], got[1]["区"]) == ("浙江省", "杭州市", "西湖区")
    assert (got[2]["省"], got[2]["市"], got[2]["区"]) == ("北京市", "北京市", "朝阳区")      # 直辖市：市＝直辖市本身
    assert got[3]["省"] == "" and got[3]["区"] == ""                                     # 同名区没有省市不猜
    assert (got[4]["省"], got[4]["市"]) == ("湖北省", "潜江市")                          # 省直辖县级市
    assert (got[5]["省"], got[5]["市"]) == ("吉林省", "吉林市")
    assert kit.region_counts(["广州天河区", "杭州西湖区", "x"], table=addr_table) == [("广东省", 1), ("浙江省", 1), ("未识别", 1)]
    assert kit.split_address("广州市天河区", table=addr_table)["区"] == "天河区"


def test_路线_最近邻加2opt_得到最短回路(kit):
    r = kit.route([(0, 0), (0, 1), (1, 1), (1, 0), (0.5, 0.5)])
    assert r["order"][0] == 0 and sorted(r["order"]) == [0, 1, 2, 3, 4]
    assert r["distance"] == pytest.approx(3 + math.sqrt(2), abs=1e-6)        # 绕正方形一圈、顺路进中心点
    geo = kit.route([(31.23, 121.47), (30.27, 120.15), (32.06, 118.80)], geo=True, round_trip=False)
    assert geo["distance"] > 100
    with pytest.raises(ValueError):
        kit.route([(0, 0)] * 3001)


def _dxf_rooms(path: pathlib.Path, units: int = 4) -> None:
    import ezdxf
    doc = ezdxf.new()
    doc.header["$INSUNITS"] = units
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (4000, 0), (4000, 3000), (0, 3000)], close=True, dxfattribs={"layer": "ROOM"})
    msp.add_lwpolyline([(5000, 0), (7000, 0), (7000, 2000), (5000, 2000)], close=True, dxfattribs={"layer": "ROOM"})
    msp.add_lwpolyline([(0, 0), (100, 100)], dxfattribs={"layer": "ROOM"})              # 没闭合：不算
    msp.add_circle((10000, 0), 1000, dxfattribs={"layer": "COL"})
    msp.add_text("会议室", dxfattribs={"layer": "TXT", "insert": (2000, 1500)})
    msp.add_text("仓库", dxfattribs={"layer": "TXT", "insert": (6000, 1000)})
    doc.saveas(path)


def test_图纸面积_闭合图形与房间名_按图纸单位换算平方米(kit, tmp_path):
    p = tmp_path / "plan.dxf"
    _dxf_rooms(p)
    out = kit.cad_areas(str(p))
    by = {tuple(s["names"]) or (s["type"],): s for s in out["shapes"]}
    assert out["unit"] == "mm" and out["to_m2"] == pytest.approx(1e-6)
    assert by[("会议室",)]["area_m2"] == pytest.approx(12.0) and by[("仓库",)]["area_m2"] == pytest.approx(4.0)
    assert by[("CIRCLE",)]["area_m2"] == pytest.approx(math.pi, abs=1e-4) and len(out["shapes"]) == 3
    only = kit.cad_areas(str(p), layers=["ROOM"])
    assert len(only["shapes"]) == 2
    _dxf_rooms(p, units=0)
    raw = kit.cad_areas(str(p))
    assert raw["to_m2"] is None and all(s["area_m2"] is None for s in raw["shapes"])
    assert kit.cad_areas(str(p), unit="mm")["shapes"][0]["area_m2"] is not None


@pytest.fixture(autouse=True)
def _lucia_on_path():
    """cad_areas 里 `import lucia`：测试时把沙箱目录放进 sys.path。"""
    sys.path.insert(0, str(SBX))
    yield
    if str(SBX) in sys.path:
        sys.path.remove(str(SBX))


def test_Word表格_合并单元格按网格重复(kit, tmp_path):
    import docx
    d = docx.Document()
    t = d.add_table(rows=3, cols=3)
    for i, row in enumerate([["产品", "数量", "单价"], ["甲", "2", "10"], ["乙", "5", "8"]]):
        for j, v in enumerate(row):
            t.cell(i, j).text = v
    p = tmp_path / "q.docx"
    d.save(p)
    assert kit.docx_tables(str(p)) == [[["产品", "数量", "单价"], ["甲", "2", "10"], ["乙", "5", "8"]]]


def test_工具包_只用标准库导入_不联网_不写家目录(kit):
    src = (SBX / "lucia_kit.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    top = {a.name.split(".")[0] for n in tree.body if isinstance(n, ast.Import) for a in n.names}
    top |= {n.module.split(".")[0] for n in tree.body if isinstance(n, ast.ImportFrom) and n.module}
    assert top <= {"__future__", "csv", "io", "math", "os", "re", "unicodedata", "collections", "datetime", "decimal",
                   "typing"}, top
    for bad in ("socket", "urllib", "requests", "http.client", "expanduser", '"HOME"', "subprocess"):
        assert bad not in src, bad
    assert set(kit.__all__) <= set(dir(kit)) and "WORK" not in kit.__all__
    public = {n.name for n in tree.body if isinstance(n, ast.FunctionDef) and not n.name.startswith("_")}
    assert public <= set(kit.__all__), public - set(kit.__all__)


def test_lucia整体转出工具包_描述里列的函数都在(lucia_mod):
    from poc_pharma.shared import compute_tool as ct
    d = ct.COMPUTE_SCHEMA["description"]
    for fn in ("read_table", "pdf_table_frames", "docx_table_frames", "sql", "forecast", "anomalies", "rfm", "churn_risk",
               "customer_value", "assoc_rules", "npv", "irr", "payback", "rmb_upper", "is_workday", "add_workdays",
               "top_words", "match_names", "split_address", "region_counts", "pinyin", "cad_areas", "route", "assign",
               "network_summary"):
        assert fn in d, fn
        assert callable(getattr(lucia_mod, fn)), fn
    assert "不画地图" in d and "没有网络" in d and '\\"' not in d


# ═══════════════ 图表：新类型 + 价格红线 ═══════════════
def test_图表规格_散点值不再被写成字符串_热力图甘特图嵌套值(lucia_mod, tmp_path):
    lucia_mod.save_chart_spec({"type": "scatter", "title": "散点", "x": [],
                               "series": [{"name": "点", "values": [[1, 2], [2, 3]]}]}, "散点")
    d = json.loads((tmp_path / "out" / "散点.chart.json").read_text(encoding="utf-8"))
    assert d["series"][0]["values"] == [[1, 2], [2, 3]]
    gs, _info = g.guard_chart(g.parse_spec(json.dumps(d).encode(), "chart"), NAMES)
    assert gs["series"][0]["values"] == [[1.0, 2.0], [2.0, 3.0]]
    lucia_mod.save_chart_spec({"type": "heatmap", "title": "h", "x": ["1月", "2月"], "y": ["华东", "华南"],
                               "series": [{"name": "数量", "values": [[1, 2], [3, None]]}]}, "热力")
    d = json.loads((tmp_path / "out" / "热力.chart.json").read_text(encoding="utf-8"))
    assert d["y"] == ["华东", "华南"] and d["series"][0]["values"] == [[1, 2], [3, None]]
    with pytest.raises(ValueError):
        lucia_mod.save_chart_spec({"type": "map", "series": [{"values": [1]}]}, "地图")


def test_价格红线_热力图钱类格子遇受管制名置空_数量放行():
    spec = {"kind": "chart", "type": "heatmap", "title": "x", "x": ["1月", "2月"], "y": ["管制品A", "维C"],
            "series": [{"name": "销售额", "unit": "元", "values": [[100, 200], [30, 40]]}]}
    gs, info = g.guard_chart(spec, NAMES)
    assert gs["series"][0]["values"] == [[None, None], [30.0, 40.0]] and info["values_hidden"] == 2
    spec["series"][0]["name"], spec["series"][0]["unit"] = "数量", "件"
    gs, info = g.guard_chart(spec, NAMES)
    assert gs["series"][0]["values"] == [[100.0, 200.0], [30.0, 40.0]] and info["values_hidden"] == 0
    spec["series"][0]["name"] = "金额"
    assert g.guard_chart(spec, None) == (None, {"withheld": "names_unavailable"})


def test_价格红线_漏斗钱类遇受管制名置空_甘特图只收日期或数字():
    f = {"kind": "chart", "type": "funnel", "x": ["管制品A", "维C"], "series": [{"name": "金额", "unit": "元", "values": [5, 6]}]}
    gs, info = g.guard_chart(f, NAMES)
    assert gs["series"][0]["values"] == [None, 6.0] and info["values_hidden"] == 1
    gt = {"kind": "chart", "type": "gantt", "x": ["设计", "施工", "管制品A 128元"],
          "series": [{"name": "工期", "values": [["2026-01-05", "2026-01-20"], [3, 9], ["管制品A", "x"]]}]}
    gs, _ = g.guard_chart(gt, NAMES)
    assert gs["series"][0]["values"] == [["2026-01-05", "2026-01-20"], [3.0, 9.0], None]
    assert "128" not in stable(gs, ensure_ascii=False)


def test_受信渲染器_新类型都有画法_不画地图():
    src = (SBX / "trusted" / "render_chart.py").read_text(encoding="utf-8")
    for fn in ("def _funnel", "def _heatmap", "def _gantt"):
        assert fn in src
    assert set(g.CHART_TYPES) == {"bar", "hbar", "line", "pie", "scatter", "funnel", "heatmap", "gantt"}
    lu = (SBX / "lucia.py").read_text(encoding="utf-8")
    assert 'CHART_TYPES = ("bar", "hbar", "line", "pie", "scatter", "funnel", "heatmap", "gantt")' in lu
    assert "basemap" not in src.lower() and "geopandas" not in src.lower()


# ═══════════════ 受信提取：老版 Excel / 编码（给受管制名扫描用）═══════════════
def _extract(tmp_path: pathlib.Path) -> dict:
    p = subprocess.run([sys.executable, "-I", "-B", str(SBX / "trusted" / "extract.py"), str(tmp_path)],
                       capture_output=True, timeout=60, check=False)
    return json.loads(p.stdout.decode("utf-8"))


def test_受信提取_Big5与UTF16与GBK都扫得到受管制名(tmp_path):
    big5 = "產品名稱,數量,備註\n管制品A,3,請於本週內出貨\n維他命丙,5,客戶要求分批交貨\n" * 3
    (tmp_path / "a.csv").write_bytes(big5.encode("big5"))
    (tmp_path / "b.csv").write_bytes("产品\t数量\n管制品A\t3\n".encode("utf-16"))
    (tmp_path / "c.csv").write_bytes("产品,数量\n管制品A,3\n".encode("gbk"))
    d = _extract(tmp_path)
    assert not d["failed"] and not d["truncated"]
    texts = d["texts"]
    assert sum("管制品A" in t for t in texts) == 3, texts


def test_受信提取_老版Excel走calamine_没装库就算读失败_不当没有(tmp_path):
    src = (SBX / "trusted" / "extract.py").read_text(encoding="utf-8")
    assert '".xls": _calamine' in src and '".xlsb": _calamine' in src and '".ods": _calamine' in src
    (tmp_path / "old.xls").write_bytes(b"\xd0\xcf\x11\xe0not really")
    d = _extract(tmp_path)
    assert d["failed"] == ["old.xls"]          # 读失败 → main 按「失败即拦」处理（原样图不放行）


def test_作业代理_新产出种类收得进_其余照旧拒(tmp_path):
    kinds = dict((suf, k) for suf, k in agent.OUT_KINDS)
    assert kinds[".report.json"] == "report" and kinds[".alerts.json"] == "alerts" and kinds[".insight.json"] == "insight"
    out = tmp_path / "out"
    out.mkdir()
    for n in ("r.report.json", "a.alerts.json", "i.insight.json", "evil.docx", "x.ledger.json"):
        (out / n).write_bytes(b"{}")
    files, rejected = agent.collect_outputs(str(tmp_path))
    assert sorted(f["kind"] for f in files) == ["alerts", "insight", "report"]
    assert {r["name"] for r in rejected} == {"evil.docx", "x.ledger.json"}


def test_异步不受影响():      # 工具包是同步函数：只在沙箱子进程里跑，不进 main 的事件循环
    src = (SBX / "lucia_kit.py").read_text(encoding="utf-8")
    assert "async def" not in src and "asyncio" not in src
    assert asyncio.iscoroutinefunction(g.restricted_names)
