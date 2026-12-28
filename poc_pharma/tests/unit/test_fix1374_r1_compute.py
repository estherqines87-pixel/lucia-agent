# ruff: noqa: N802, F811 - 测试名用中文写清楚锁的是什么；复用计算沙箱测试的假环境（fixture 按名字导入会被当成重定义）
"""每条对应审计原文的一个编号（价格红线的）：先复现审计场景（修复前红），修复后绿。
"""
from __future__ import annotations

import asyncio
import io
import json

from poc_pharma.shared import compute_guard as g
from poc_pharma.shared import compute_outputs as co

NAMES = {"管制品A", "GEN-A", "P0099", "国药准字H001", "受管制品类"}
USER = {"user_id": 7, "enterprise_id": 1, "role": "boss", "name": "老王", "conv": "main"}


def _docx_text(raw: bytes) -> str:
    import docx
    d = docx.Document(io.BytesIO(raw))
    return "\n".join(p.text for p in d.paragraphs)


def _pptx_text(raw: bytes) -> str:
    from pptx import Presentation
    return "\n".join(sh.text_frame.text for s in Presentation(io.BytesIO(raw)).slides for sh in s.shapes
                     if sh.has_text_frame)


def _report(spec: dict, names, monkeypatch) -> dict:
    monkeypatch.setattr(co, "report_on", lambda eid: True)
    d = {"kind": "report", "title": "月度分析", "format": "both", "summary": "", "sections": []}
    d.update(spec)
    blob = json.dumps(d, ensure_ascii=False).encode()
    return asyncio.run(co.build_reports(USER, "dash:1:7:main", [("r.report.json", blob)], {}, {}, names, True, 0))


def _texts(rep: dict) -> list[str]:
    return [(_docx_text(raw) if fn.endswith(".docx") else _pptx_text(raw)) for fn, raw, _m in rep["files"]]


# ═══════════════ 报告 Word / PPT 跨栏目泄价 ═══════════════
def test_a1红1_节标题写品名_正文写价格_两种成品都不出价(monkeypatch):
    rep = _report({"sections": [{"heading": "管制品A", "text": "单价：128 元/盒，环比 +5%"},
                                {"heading": "说明", "text": "管制品A 的价格是 256"}]}, NAMES, monkeypatch)
    assert len(rep["files"]) == 2
    for txt in _texts(rep):
        assert "128" not in txt and "256" not in txt, txt
        assert "管制品A" in txt          # 品名照常出现，只隐藏数字


def test_a1红1_标题写品名_别的节正文写价格和裸数字也不出(monkeypatch):
    rep = _report({"title": "管制品A 月报", "summary": "本月 96 盒",
                   "sections": [{"heading": "说明", "text": "价格是 128，环比 3%"}]}, NAMES, monkeypatch)
    for txt in _texts(rep):
        assert "128" not in txt and "96" not in txt, txt


def test_a1红1_一节提到受管制_另一节的价格写法也抹_普通数字照常(monkeypatch):
    rep = _report({"sections": [{"heading": "管制品A", "text": "库存 3"},
                                {"heading": "维C", "text": "单价 50 元，销量 77"}]}, NAMES, monkeypatch)
    for txt in _texts(rep):
        assert "50 元" not in txt and "库存 3" not in txt
        assert "77" in txt               # 普通品的裸数量照常


def test_a1红1_没有受管制名_逐字不变(monkeypatch):
    rep = _report({"title": "维C 月报", "sections": [{"heading": "维C", "text": "单价 12 元，卖了 30 盒"}]}, NAMES,
                  monkeypatch)
    for txt in _texts(rep):
        assert "单价 12 元，卖了 30 盒" in txt


def test_a1红1_名单读不到_文字有数字_整份不出_没数字照出(monkeypatch):
    rep = _report({"sections": [{"heading": "说明", "text": "价格是 128"}]}, None, monkeypatch)
    assert rep["files"] == [] and rep["withheld"] == [{"name": "r.report.json", "why": "names_unavailable"}]
    assert any("读不到受管制品名单" in n for n in rep["notes"])
    rep = _report({"sections": [{"heading": "说明", "text": "整体平稳"}]}, None, monkeypatch)
    assert len(rep["files"]) == 2


def test_a1红1_mask_numbers_品名里的数字不动():
    assert g.mask_numbers("P0099 共 3 盒 128", NAMES) == f"P0099 共 {g.PLACEHOLDER} 盒 {g.PLACEHOLDER}"
    assert g.mask_numbers("共 3 盒", None) == f"共 {g.PLACEHOLDER} 盒"


# ═══════════════ 写回台账带出厂价 / 底价 / 成本列 ═══════════════
from poc_pharma.shared import compute_ledger as cl  # noqa: E402
from poc_pharma.tests.unit.test_compute_ledger_1115 import _card, led  # noqa: E402,F401

MANAGER = {"user_id": 7, "enterprise_id": 1, "role": "manager", "name": "李经理", "account": "u7"}


def test_a1红5_经理写回台账_出厂价底价成本毛利整列去掉_卡上写明(led):
    gt = {"columns": ["产品", "批发价", "出厂价", "factory_price", "数量", "毛利", "单位成本"],
          "rows": [["维C", 12.0, 8.0, 8.0, 5, 20.0, 7.5]], "fmt": "xlsx"}
    msg = asyncio.run(cl.propose(MANAGER, "dash:1:7:main", "价格", gt, 0))
    assert "不会写进台账" in msg
    card = _card(led["r"])
    line = next(x for x in card["lines"] if "内部价格" in x)
    for c in ("出厂价", "factory_price", "毛利", "单位成本"):
        assert c in line
    snap = json.loads(led["r"].kv[f"compute:ledger:{card['params']['snap']}"])
    assert snap["columns"] == ["产品", "批发价", "数量"] and snap["rows"] == [["维C", 12.0, 5]]
    res = asyncio.run(cl.write(MANAGER, card["params"]))
    assert res["ok"] and led["fc"].writes == [[{"产品": "维C", "批发价": 12.0, "数量": 5}]]
    assert {f["field_name"] for f in led["fc"].created[0][1]} == {"产品", "批发价", "数量"}


def test_a1红5_修复前弹出的旧快照_真写前再去一遍(led):
    snap = {"eid": 1, "uid": 7, "name": "旧", "columns": ["产品", "底价", "数量"], "rows": [["维C", 6.0, 5]]}
    led["r"].kv["compute:ledger:oldsnap12345"] = json.dumps(snap, ensure_ascii=False)
    res = asyncio.run(cl.write(MANAGER, {"snap": "oldsnap12345", "name": "旧"}))
    assert res["ok"] and led["fc"].writes == [[{"产品": "维C", "数量": 5}]] and "底价" in res["note"]


def test_a1红5_只有内部价格列_不弹卡_没有这类列逐字不变(led):
    msg = asyncio.run(cl.propose(MANAGER, "dash:1:7:main", "x", {"columns": ["出厂价"], "rows": [[8.0]]}, 0))
    assert "内部价格列" in msg and "sysact:turn:dash:1:7:main" not in led["r"].lists
    cols, rows, dropped = cl.drop_internal(["产品", "数量", "金额"], [["维C", 5, 60.0]])
    assert (cols, rows, dropped) == (["产品", "数量", "金额"], [["维C", 5, 60.0]], [])


# ═══════════════ guard_chart 标题 / 轴名含受管制名 ═══════════════
def _chart(**k):
    d = {"type": "line", "title": "月度走势", "x": ["1月", "2月"], "series": [{"name": "单价", "unit": "元", "values": [128, 130]}]}
    d.update(k)
    return d


def test_a1黄7_标题写受管制名_钱类系列整条置空_数量照常():
    out, info = g.guard_chart(_chart(title="管制品A 月度单价走势", series=[
        {"name": "单价", "unit": "元", "values": [128, 130]}, {"name": "销量", "unit": "盒", "values": [3, 4]}]), NAMES)
    assert out["series"][0]["values"] == [None, None] and out["series"][1]["values"] == [3, 4]
    assert info["values_hidden"] == 2


def test_a1黄7_轴名写受管制名_热力图与散点同样置空():
    out, _ = g.guard_chart(_chart(type="heatmap", y_label="管制品A", y=["门店1"], x=["1月", "2月"],
                                  series=[{"name": "金额", "unit": "元", "values": [[10, 20]]}]), NAMES)
    assert out["series"][0]["values"] == [[None, None]]
    out, _ = g.guard_chart(_chart(type="scatter", x_label="管制品A 价格",
                                  series=[{"name": "金额", "unit": "元", "values": [[1, 2], [3, 4]]}]), NAMES)
    assert out["series"][0]["values"] == []


def test_a1黄7_标题说钱且含受管制名_系列名不像钱也置空():
    out, _ = g.guard_chart(_chart(title="管制品A 单价（元）", series=[{"name": "1号店", "unit": "", "values": [128, 130]}]),
                           NAMES)
    assert out["series"][0]["values"] == [None, None]


def test_a1黄7_标题不含受管制名_逐字不变_名单读不到标题说钱也扣下():
    spec = _chart(title="维C 月度单价走势")
    out, info = g.guard_chart(spec, NAMES)
    assert out["series"][0]["values"] == [128, 130] and info["values_hidden"] == 0
    out, info = g.guard_chart(_chart(title="单价走势", series=[{"name": "1号店", "unit": "", "values": [1, 2]}]), None)
    assert out is None and info == {"withheld": "names_unavailable"}


def test_a1黄7_chart_restore走同一闸_标题含品名不出单价():
    from poc_pharma.shared import chart_restore as cr
    spec = cr.normalize({"chart_type": "line", "title": "管制品A 月度单价走势", "unit": "元", "x_labels": ["1月", "2月"],
                         "series": [{"name": "单价", "values": [128, 130]}]})
    spec = cr.cross_check(spec, "")
    out, hidden = cr.guard(spec, NAMES)
    # 调用方直接把受管制格子置空（比「原值留着交给下游」更保险），hidden 标记照给
    assert hidden == 2 and out["series"][0]["values"] == [None, None]
    assert out["hidden"] == {(0, 0), (0, 1)}


# ═══════════════ 静态检查：duckdb 未签名扩展 / LOAD / INSTALL、pandas .query 的 SQL 例外 ═══════════════
import pytest  # noqa: E402


@pytest.mark.parametrize("code", [
    # 审计原样：未签名扩展 + LOAD 本地扩展文件
    "import duckdb\ncon = duckdb.connect(config={'allow_unsigned_extensions': True})\ncon.execute(\"LOAD '/work/in/x.duckdb_extension'\")",
    "import duckdb\ncon = duckdb.connect()\ncon.execute(\"INSTALL '/work/in/x.duckdb_extension'\")",
    "import duckdb\ncon = duckdb.connect()\ncon.sql(f\"FORCE INSTALL {'x'}\")",
    "import lucia\ncon = lucia.duck()\ncon.load_extension('x')",
    "import duckdb\nduckdb.connect().install_extension('x')",
    "import duckdb\nc = duckdb.connect()\nc.execute('select 1; LOAD x')",
    # 审计原样：pandas 的 query 冒充 SQL（以 show 开头）走表达式求值
    "import pandas as pd\ndf = pd.DataFrame()\ndf.query(\"show and @df.eval('1')\", engine='python')",
    "import pandas as pd\ndf = pd.DataFrame()\ndf.query('select > 1')",
    "import pandas as pd\ndf = pd.DataFrame()\ndf.query(\"A or a.to_csv('x')\")",
    "import pandas as pd\ndf = pd.DataFrame()\ndf.query('LINE', engine='python')",
])
def test_a5黄6_绊线_扩展与query冒充(code):
    v = g.static_check(code)
    assert not v.ok and v.forbidden, (code, v.forbidden, v.unavailable)


@pytest.mark.parametrize("code", [
    "import duckdb\ncon = duckdb.connect()\nprint(con.query('select 1').fetchall())",
    "import duckdb\nprint(duckdb.query(\"select 42\").fetchall())",
    "import duckdb as ddb\nc = ddb.connect(config={'threads': 2, 'memory_limit': '512MB'})\nprint(c.query('select 1'))",
    "import lucia\nprint(lucia.duck().query('select 1'))",
    "import duckdb\nwith duckdb.connect() as c:\n    print(c.query('with t as (select 1) select * from t'))",
    "import lucia\nprint(lucia.sql('select 区域, sum(数量) from t group by 1', t=None))",
    "import lucia\ndoc, msp = lucia.read_cad(lucia.uploads()[0])\nprint(len(msp.query(\"LWPOLYLINE[layer=='ROOM']\")))",
    "import lucia\ndoc, msp = lucia.read_cad(lucia.uploads()[0])\nprint(len(msp.query('TEXT MTEXT')))",
    "import lucia\ndoc, msp = lucia.read_cad(lucia.uploads()[0])\nprint(len(msp.query('*')))",
    "print('load the file first, then install')",
])
def test_a5黄6_正常写法零误杀(code):
    v = g.static_check(code)
    assert v.ok, (code, v.forbidden, v.unavailable)


def test_a5黄6_duckdb_connect_自定义config_改用lucia_duck_不算绊线():
    v = g.static_check("import duckdb\ncfg = {'threads': 2}\nc = duckdb.connect(config=cfg)")
    assert not v.ok and not v.forbidden and any("lucia.duck()" in x for x in v.unavailable)
    v = g.static_check("import duckdb\nc = duckdb.connect(config={'max_expression_depth': 9})")
    assert not v.ok and not v.forbidden and v.unavailable


def test_a5黄6_lucia_duck_锁配置_不收未签名扩展():
    from pathlib import Path
    src = (Path(g.__file__).resolve().parents[1] / "compute_sandbox" / "lucia_kit.py").read_text(encoding="utf-8")
    assert '"allow_unsigned_extensions": False, "lock_configuration": True' in src


# ═══════════════ 数据快照导出 / payload / get_payload 按此刻名单重滤 ═══════════════
from datetime import date  # noqa: E402

from poc_pharma.shared import compute_datasets as cds  # noqa: E402
from poc_pharma.shared import data_snapshots as dsn  # noqa: E402
from poc_pharma.tests.unit.test_data_snapshots_1115 import snaps  # noqa: E402,F401


@pytest.fixture
def now_list(monkeypatch):
    st: dict = {"cats": frozenset({"受管制品类"}), "names": {"受管制品类"}}

    async def _noop():
        return None

    async def _names():
        return st["names"]
    monkeypatch.setattr("poc_pharma.shared.rx_categories.refresh_extra", _noop)
    monkeypatch.setattr(cds, "_rx_categories", lambda: st["cats"])
    monkeypatch.setattr(g, "restricted_names", _names)
    return st


def _take_prices(snaps):
    snaps["state"]["rows"]["prices"] = [
        {"product_id": "P1", "product_name": "维C", "category": "保健品", "retail_price": 12.0, "factory_price": 8.0},
        {"product_id": "P7", "product_name": "某药", "category": "普通药", "retail_price": 30.0, "factory_price": 20.0}]
    asyncio.run(dsn.take(1, date(2026, 11, 14)))


def test_a5红2_后来列入受管制的品类_老快照导出与交进计算都置空(snaps, now_list):
    _take_prices(snaps)
    now_list["cats"] = frozenset({"受管制品类", "普通药"})                 # 存快照之后「普通药」被列入受管制
    p = asyncio.run(dsn.payload(1, "prices", "latest"))
    p7 = next(r for r in p["rows"] if r["product_id"] == "P7")
    assert p7["retail_price"] is None and p7["factory_price"] is None and p7["is_prescription"] is True
    assert next(r for r in p["rows"] if r["product_id"] == "P1")["retail_price"] == 12.0 and p["rx_hidden"] == 1
    sid = next(r["snap_id"] for r in snaps["be"].rows if r["dataset"] == "prices")
    content, v = asyncio.run(dsn.get_payload(1, sid))
    csv = dsn.to_csv(content).decode("utf-8-sig")
    assert "30.0" not in csv and "20.0" not in csv and "12.0" in csv and v["dataset"] == "prices"


def test_a5红2_产品后来改进受管制品类_按编号认出来(snaps, now_list):
    _take_prices(snaps)
    now_list["names"] = {"受管制品类", "P7"}                              # P7 现在属于受管制品类（快照里记的还是旧品类）
    p = asyncio.run(dsn.payload(1, "prices", "2026-11-14"))
    assert next(r for r in p["rows"] if r["product_id"] == "P7")["retail_price"] is None


def test_a5红2_名单读不到_价格全部置空_别的数据集不动(snaps, now_list):
    _take_prices(snaps)
    now_list["names"] = None
    p = asyncio.run(dsn.payload(1, "prices", "latest"))
    assert all(r["retail_price"] is None and r["is_prescription"] for r in p["rows"])
    inv = asyncio.run(dsn.payload(1, "inventory", "latest"))
    assert inv["rows"] == [{"product_id": "P1", "stock": 5}]


def test_a5红2_名单没变_价格照常_快照本身不改(snaps, now_list):
    _take_prices(snaps)
    before = [dict(r) for r in snaps["be"].rows]
    p = asyncio.run(dsn.payload(1, "prices", "latest"))
    assert [r["retail_price"] for r in p["rows"]] == [12.0, 30.0]
    assert snaps["be"].rows == before and asyncio.run(dsn.verify(1))["ok"]


# ═══════════════ team_insight：文字去金额 / 角色收窄 / 归能力组 ═══════════════
from poc_pharma.shared import compute_insights as cins  # noqa: E402


def test_a1黄10_流失原因与品名里的金额写法_存之前换成金额略():
    got, _ = cins.guard("churn", [{"customer": "甲药房", "risk": "高",
                                   "why": "去年消费 12 万，累计 8,600 元，最近 90 天没下单，以前每 30 天一单"}], NAMES)
    why = got[0]["why"]
    assert "12" not in why and "8,600" not in why and "8600" not in why and cins.AMOUNT_MARK in why
    assert "90 天" in why and "30 天" in why and got[0]["customer"] == "甲药房"
    got, _ = cins.guard("cross_sell", [{"if_buy": "维C ¥12 装", "also_buy": "钙片 RM30", "confidence": 0.7}], NAMES)
    assert "12" not in got[0]["if_buy"] and "30" not in got[0]["also_buy"] and got[0]["confidence"] == 0.7


def test_a1黄10_没有金额的文字逐字不变():
    got, _ = cins.guard("churn", [{"customer": "乙", "why": "最近 90 天没下单，以前每月 3 单"}], NAMES)
    assert got[0]["why"] == "最近 90 天没下单，以前每月 3 单"


def test_a9黄5_只给销售运营经理_HR与只读员工拿不到_归客户资料与跟进(monkeypatch):
    from poc_pharma.shared import capability_policy as cp
    from poc_pharma.shared import rbac
    assert "team_insight" not in rbac._READONLY and "team_insight" not in rbac._STRANGER_TOOLS
    for role in ("sales", "ops", "manager"):
        assert "team_insight" in rbac.ROLE_TOOLS[role], role
    for role in ("hr", "default"):
        assert "team_insight" not in rbac.ROLE_TOOLS[role], role
    assert rbac.ROLE_TOOLS["boss"] == rbac._ALL
    assert cp.group_of("team_insight") == "customers"
    # 老板把「客户资料与跟进」对销售关掉 → 销售用不了（原来不在任何能力组，关不掉）
    monkeypatch.setattr(rbac, "_enabled", lambda: True)
    monkeypatch.setattr(rbac, "subject_key", lambda: "web:9")
    monkeypatch.setattr(rbac, "role_of", lambda k: "sales")
    monkeypatch.setattr(rbac, "subject_disabled", lambda: False)
    monkeypatch.setattr(cp, "decide", lambda key, role, tool: False if cp.group_of(tool) == "customers" else None)
    assert rbac.can_use("team_insight") is False
    monkeypatch.setattr(cp, "decide", lambda key, role, tool: None)
    assert rbac.can_use("team_insight") is True
    monkeypatch.setattr(rbac, "role_of", lambda k: "hr")
    assert rbac.can_use("team_insight") is False


# ═══════════════ 「我的计算记录」非老板看程序原文要清洗 ═══════════════
from poc_pharma import compute_lib_api as clapi  # noqa: E402
from poc_pharma.shared import compute_runs as cruns  # noqa: E402

RX_CODE = "a = ('管制品A', 128, 3)\nb = ('维C', 12, 5)\nprint('管制品A 单价 128 元')\nprint('维C', 12)"


@pytest.fixture
def my_runs(monkeypatch):
    from cryptography.fernet import Fernet

    from poc_pharma.shared import field_crypto
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    be = cruns.MemBackend()
    monkeypatch.setattr(cruns, "_backend", be)
    st: dict = {"names": NAMES}

    async def _names():
        return st["names"]
    monkeypatch.setattr(g, "restricted_names", _names)
    ids = {}
    for uid in (7, 9):
        rid = cruns.new_run_id()
        asyncio.run(be.insert(cruns.make_row(run_id=rid, eid=1, uid=uid, agent="cockpit", conv_hash="h", status="ok",
                                             purpose="算管制品A 128 元那批", code=RX_CODE, code_sha256="x", inputs=[],
                                             outputs={}, static_hits=[], rx_context=True, names_available=True, res={})))
        ids[uid] = rid
    return {"ids": ids, "st": st}


def test_a1黄11_非老板看自己的程序原文_受管制价格隐藏_普通品照常(my_runs):
    got = asyncio.run(clapi.compute_runs_mine_code(my_runs["ids"][9], {"user_id": 9, "role": "sales", "enterprise_id": 1}))
    assert "128" not in got["code"] and "128" not in got["purpose"] and got.get("rx_hidden") is True
    # 品名与价格可能写在不同行（逐行抹不住）→ 程序涉及受管制品时非老板看到的裸数字一律抹（规格 / 编号保留）；普通品的程序照
    # 常显示（见下一条）、老板看原样
    assert "管制品A" in got["code"] and "维C" in got["code"] and "12" not in got["code"]


def test_a1黄11_合并后_品名与价格分两行也藏_不涉及受管制品的程序照常(my_runs):
    rid = cruns.new_run_id()
    be = cruns._backend
    two_lines = "name = '管制品A'\nprice = 128\nprint(name, price)"
    asyncio.run(be.insert(cruns.make_row(run_id=rid, eid=1, uid=9, agent="cockpit", conv_hash="h", status="ok", purpose="算一下",
                                         code=two_lines, code_sha256="y", inputs=[], outputs={}, static_hits=[],
                                         rx_context=True, names_available=True, res={})))
    got = asyncio.run(clapi.compute_runs_mine_code(rid, {"user_id": 9, "role": "sales", "enterprise_id": 1}))
    assert "128" not in got["code"] and "管制品A" in got["code"]
    rid2 = cruns.new_run_id()
    plain = "a = ('维C', 12, 5)\nprint('维C', 12)"
    asyncio.run(be.insert(cruns.make_row(run_id=rid2, eid=1, uid=9, agent="cockpit", conv_hash="h", status="ok", purpose="算维C",
                                         code=plain, code_sha256="z", inputs=[], outputs={}, static_hits=[],
                                         rx_context=False, names_available=True, res={})))
    got2 = asyncio.run(clapi.compute_runs_mine_code(rid2, {"user_id": 9, "role": "sales", "enterprise_id": 1}))
    assert got2["code"] == plain


def test_a1黄11_老板看原样_名单读不到非老板价格写法全抹(my_runs):
    got = asyncio.run(clapi.compute_runs_mine_code(my_runs["ids"][7], {"user_id": 7, "role": "boss", "enterprise_id": 1}))
    assert got["code"] == RX_CODE and "rx_hidden" not in got
    my_runs["st"]["names"] = None
    got = asyncio.run(clapi.compute_runs_mine_code(my_runs["ids"][9], {"user_id": 9, "role": "manager", "enterprise_id": 1}))
    assert "128 元" not in got["code"]


def test_a1黄11_同类_算法库看原文_非老板同样清洗(my_runs, monkeypatch):
    from poc_pharma.shared import compute_algos

    async def _code_of(user, algo_id):
        return {"id": algo_id, "name": "x", "version": 1, "code": RX_CODE}
    monkeypatch.setattr(compute_algos, "code_of", _code_of)
    got = asyncio.run(clapi.compute_algos_code("a_1", {"user_id": 9, "role": "sales", "enterprise_id": 1}))
    assert "128" not in got["code"] and got["rx_hidden"] is True
    got = asyncio.run(clapi.compute_algos_code("a_1", {"user_id": 7, "role": "boss", "enterprise_id": 1}))
    assert got["code"] == RX_CODE


# ═══════════════ 定时重算：跑前积分闸 + 刷新托管开关 + 紧急锁定暂停 ═══════════════
from datetime import UTC, datetime, timedelta  # noqa: E402

from poc_pharma.shared import compute_schedules as csch  # noqa: E402
from poc_pharma.shared import lockdown as lkd  # noqa: E402
from poc_pharma.shared import sandbox_billing as sbill  # noqa: E402
from poc_pharma.tests.unit.compute_fakes_b3 import cenv, cpipe, res  # noqa: E402,F401
from poc_pharma.tests.unit.test_compute_schedule_1115 import MGR, _create, sched  # noqa: E402,F401


def test_a3黄1_积分不够_定时重算暂停并通知本人_不跑(sched, monkeypatch):
    s = _create(MGR)
    sched["pipe"]["result"] = res("ok")

    async def _no(eid):
        return False
    monkeypatch.setattr(sbill, "allowed", _no)
    st = asyncio.run(csch.run_one(sched["be"].rows[s["id"]]))
    row = sched["be"].rows[s["id"]]
    assert st == "paused" and row["status"] == "paused" and "积分不足" in row["paused_reason"]
    assert not sched["pipe"]["jobs"] and sched["notes"][-1]["to_uid"] == 8 and "积分不足" in sched["notes"][-1]["text"]


def test_a3黄1_跑前先刷新托管开关缓存(sched, monkeypatch):
    s = _create(MGR)
    sched["pipe"]["result"] = res("ok")
    st = {"fresh": False}

    async def _refresh(force=False):
        st["fresh"] = True
    monkeypatch.setattr(sbill, "refresh", _refresh)
    from poc_pharma import compute_api as ca
    monkeypatch.setattr(ca, "_hosted_closed", lambda eid: not st["fresh"])   # 不刷新就是旧缓存「暂未开放」
    assert asyncio.run(csch.run_one(sched["be"].rows[s["id"]])) == "ok"


def test_a2黄8_紧急锁定期间_这一轮跳过不改状态_tick不取(sched, monkeypatch):
    s = _create(MGR)
    sched["pipe"]["result"] = res("ok")

    async def _locked(eid=None):
        return True

    async def _paused(job):
        return True
    monkeypatch.setattr(lkd, "is_locked", _locked)
    monkeypatch.setattr(lkd, "background_paused", _paused)
    row = sched["be"].rows[s["id"]]
    assert asyncio.run(csch.run_one(row)) == "skipped"
    assert row["status"] == "active" and row["last_status"] == "skipped_locked" and not sched["pipe"]["jobs"]
    due = datetime.now(UTC) - timedelta(minutes=1)
    row["next_run_at"] = due
    assert asyncio.run(csch.tick()) == 0 and row["next_run_at"] == due          # 没被取走：解锁后到点的接着跑

    async def _off(*a, **k):
        return False
    monkeypatch.setattr(lkd, "is_locked", _off)
    monkeypatch.setattr(lkd, "background_paused", _off)
    assert asyncio.run(csch.tick()) == 1 and row["last_status"] == "ok"


# ═══════════════ 托管计算记录显示「不扣积分」实际在扣 ═══════════════
from poc_pharma.shared import compute_cost as ccost  # noqa: E402
from poc_pharma.tests.unit.compute_fakes_b3 import go  # noqa: E402


@pytest.fixture
def hosted_charge(cpipe, monkeypatch):
    from poc_pharma.shared import hosting
    monkeypatch.setattr(hosting, "is_hosted", lambda: True)
    st: dict = {"charge": 4, "billable": True, "calls": []}

    async def _charge(eid, *, usage):
        st["calls"].append((eid, [dict(u) for u in usage]))
        return st["charge"]

    async def _billable(eid):
        return st["billable"]

    async def _yes(eid):
        return True

    async def _slot(eid, ttl):
        return "free"

    async def _rel(eid, tok):
        return None
    monkeypatch.setattr(sbill, "charge", _charge)
    monkeypatch.setattr(sbill, "billable", _billable)
    monkeypatch.setattr(sbill, "allowed", _yes)
    monkeypatch.setattr(sbill, "take_slot", _slot)
    monkeypatch.setattr(sbill, "release_slot", _rel)
    monkeypatch.setattr("poc_pharma.compute_api._hosted_closed", lambda eid: False)
    ccost.set_pricer(None)                       # 出厂：没人接显示规则
    return st


def _last_run(cpipe):
    from poc_pharma.shared import compute_runs as cr
    rows = sorted(cpipe["env"]["mem"].rows.values(), key=lambda r: r["created_at"])
    return cr.view(rows[-1])


def test_a3黄2_托管真扣了几分_记录与回复就写几分(cpipe, hosted_charge):
    cpipe["result"] = res("ok")
    out = go(code="import lucia\nprint(1)")
    assert out["ok"] and out["cost"]["points"] == 4 and any("4 积分" in n for n in out["notes"])
    v = _last_run(cpipe)
    assert v["points"] == 4 and v["billed"] is True                 # 原来恒 0 → 界面显示「不扣积分」
    assert len(hosted_charge["calls"]) == 1                        # 只扣一次（不再在 execute 里另扣）


def test_a3黄2_不足1分先累计_记录标按算力计费_回复不说不扣(cpipe, hosted_charge):
    hosted_charge["charge"] = 0
    cpipe["result"] = res("ok")
    out = go(code="import lucia\nprint(1)")
    assert out["cost"]["points"] == 0 and out["cost"]["billed"] is True
    assert any("不足 1 分先累计" in n for n in out["notes"])
    v = _last_run(cpipe)
    assert v["points"] == 0 and v["billed"] is True


def test_a3黄2_报错的运行也按真扣数记(cpipe, hosted_charge):
    hosted_charge["charge"] = 2
    cpipe["result"] = res("Traceback\nKeyError: 'x'", rc=1)
    go(code="import lucia\nprint(1)")
    v = _last_run(cpipe)
    assert v["points"] == 2 and v["billed"] is True and len(hosted_charge["calls"]) == 1


def test_a3黄2_私有化_不扣_不标计费_结果逐字同原来(cpipe):
    cpipe["result"] = res("ok")
    out = go(code="import lucia\nprint(1)")
    assert out["cost"] == {"points": 0, "seconds": 1.2, "cpu_seconds": 1.0, "memory_mb": 120.0, "local": True}
    v = _last_run(cpipe)
    assert v["points"] == 0 and v["billed"] is False


# ═══════════════ a7 附注 compute_queue 等待中被取消，槽位永久占住 ═══════════════
from poc_pharma.shared import compute_queue as cq  # noqa: E402


def test_a7附注_排队中被取消_不占槽位_后来的人照样排得上(monkeypatch):
    cq.reset_for_test()
    monkeypatch.setattr(cq, "capacity", lambda: 1)

    async def main():
        q = cq.QUEUE
        s = await q.acquire("A", 5)
        waiting = asyncio.create_task(q.acquire("B", 30))
        await asyncio.sleep(0.05)
        waiting.cancel()                              # 外层超时 / 请求断开
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert q.queued() == 0
        q.release(s)                                  # 原来：这一步把槽位分给已被取消的 B，没人还 → 永久占住
        st = q.stats()
        assert st["running"] == 0 and st["queued"] == 0
        assert await q.acquire("C", 0.5) == 0         # 后来的人立刻拿到
    asyncio.run(main())
    cq.reset_for_test()


def test_a7附注_刚分到槽位那一刻被取消_槽位还回去(monkeypatch):
    cq.reset_for_test()
    monkeypatch.setattr(cq, "capacity", lambda: 1)

    async def main():
        q = cq.QUEUE
        s = await q.acquire("A", 5)
        waiting = asyncio.create_task(q.acquire("B", 30))
        await asyncio.sleep(0.05)
        q.release(s)                                  # B 的 future 被分到槽位 0（任务还没醒）
        waiting.cancel()                              # 醒之前被取消
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert q.stats()["running"] == 0 and await q.acquire("C", 0.5) == 0
    asyncio.run(main())
    cq.reset_for_test()


def test_a7附注_等内存余量时被取消_槽位还回去(monkeypatch):
    from poc_pharma import compute_api as ca
    cq.reset_for_test()
    monkeypatch.setattr(ca, "_queue", cq)
    monkeypatch.setattr(cq, "capacity", lambda: 1)
    monkeypatch.setattr(ca, "_mem_available_mb", lambda: 1)      # 内存一直不够 → 在 _admit 里等
    monkeypatch.setenv("COMPUTE_MIN_FREE_MB", "1024")

    async def main():
        t = asyncio.create_task(ca._admit("A", 30))
        await asyncio.sleep(0.05)
        assert cq.QUEUE.stats()["running"] == 1
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        assert cq.QUEUE.stats()["running"] == 0
    asyncio.run(main())
    cq.reset_for_test()


# ═══════════════ 工作日函数的 region：说明写清 + 按公司所在地区给默认 ═══════════════
import importlib  # noqa: E402
import sys  # noqa: E402
import types  # noqa: E402
from pathlib import Path  # noqa: E402

SBX = Path(g.__file__).resolve().parents[1] / "compute_sandbox"


@pytest.fixture
def kit_mod(tmp_path, monkeypatch):
    monkeypatch.setenv("LUCIA_WORK", str(tmp_path))
    (tmp_path / "in").mkdir()
    sys.path.insert(0, str(SBX))
    try:
        import lucia_kit
        importlib.reload(lucia_kit)
        yield lucia_kit, tmp_path
    finally:
        sys.path.remove(str(SBX))
        sys.modules.pop("lucia_kit", None)


def test_a9黄8_不写region_按运行参数里的公司地区_没有就按CN(kit_mod, monkeypatch):
    kit, work = kit_mod
    assert kit._default_region() == "CN"
    kit._REGION.clear()
    (work / "in" / "_lucia_params.json").write_text(json.dumps({"_region": "MY"}), encoding="utf-8")
    assert kit._default_region() == "MY"
    seen = []
    fake = types.ModuleType("holidays")

    def _country(code, years):
        seen.append(code)
        return {date(2026, 8, 31): "Hari Merdeka"} if code == "MY" else {}
    fake.country_holidays = _country
    monkeypatch.setitem(sys.modules, "holidays", fake)
    monkeypatch.setattr(kit, "_cn_calendar", lambda: None)
    assert kit.is_workday("2026-08-31") is False and seen[-1] == "MY"       # 马来西亚国庆（星期一）
    assert kit.is_workday("2026-08-31", "SG") is True and seen[-1] == "SG"  # 写了就按写的
    assert kit.holiday_name("2026-08-31") == "Hari Merdeka"
    kit._REGION.clear()
    (work / "in" / "_lucia_params.json").write_text(json.dumps({"_region": "my; rm -rf"}), encoding="utf-8")
    assert kit._default_region() == "CN"                                      # 坏值不认


def test_a9黄8_运行参数文件不混进上传清单(tmp_path, monkeypatch):
    monkeypatch.setenv("LUCIA_WORK", str(tmp_path))
    (tmp_path / "in").mkdir()
    for n in ("a.csv", "_lucia_params.json", "data_1.json", "dataset_orders.json"):
        (tmp_path / "in" / n).write_text("{}", encoding="utf-8")
    sys.path.insert(0, str(SBX))
    try:
        import lucia
        importlib.reload(lucia)
        assert [Path(p).name for p in lucia.uploads()] == ["a.csv"]
    finally:
        sys.path.remove(str(SBX))
        sys.modules.pop("lucia", None)


@pytest.mark.parametrize("ent_region,lang,want", [
    ("MY", "zh", "MY"), ("SG", "en", "SG"), ("CN", "ms", None), (None, "ms", "MY"), (None, "zh", None), ("GLOBAL", "zh", None),
])
def test_a9黄8_main按公司所在地区给计算环境默认_没设过逐字同原来(cpipe, monkeypatch, ent_region, lang, want):
    from poc_pharma import compute_api as ca
    from poc_pharma.shared import market_region

    async def _reg(eid):
        return ent_region

    async def _lang(chat_id):
        return lang
    monkeypatch.setattr(market_region, "enterprise_region", _reg)
    monkeypatch.setattr(ca, "ui_lang", _lang)
    cpipe["result"] = res("ok")
    out = go(code="import lucia\nprint(lucia.add_workdays('2026-08-28', 1))")
    assert out["ok"]
    files = dict(cpipe["jobs"][-1]["inputs"])
    if want is None:
        assert "_lucia_params.json" not in files
    else:
        assert json.loads(files["_lucia_params.json"]) == {"_region": want}
