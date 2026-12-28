# ruff: noqa: N802, N812, F811 - 测试名用中文写清楚锁的是什么；夹具从 compute_fakes_b3 导入后作参数（F811 是误报）
"""出厂预置分析模板。

- 八个模板程序都过静态检查（与 AI 写的程序同一道闸）、三语标题与说明齐全、工具说明里有清单；
- **本机起真作业代理**把每个模板跑一遍（CSV / xlsx / GBK / data:n 工具结果），逐个核对算出来的数；
- main 侧：use=tpl:编号 取出厂程序 + 参数文件、毛利模板只给老板 / 经理、code 与 use 二选一、来源记进运行记录；
- 价格红线：模板输出的表格照样过 compute_guard——受管制品那一行的金额列置空、出口带结构化标记。
"""
from __future__ import annotations

import base64
import io
import json
from typing import Any

import pytest

from poc_pharma.shared import compute_guard as g
from poc_pharma.shared import compute_insight as ci
from poc_pharma.shared import compute_templates as T
from poc_pharma.shared import compute_tool as ct
from poc_pharma.tests.unit.compute_fakes_b3 import (  # noqa: F401 - pytest 夹具
    cenv,
    cpipe,
    go,
    real_agent,
    res,
)


# ═══════════════ 模板本身 ═══════════════
def test_八个模板_都过静态检查_长度在上限内_三语齐全():
    assert set(T.TEMPLATES) == {"rfm", "abc", "safety_stock", "yoy_mom", "pareto", "margin", "aging", "funnel"}
    for tid, t in T.TEMPLATES.items():
        v = g.static_check(T.code(tid))
        assert v.ok, (tid, v.forbidden, v.unavailable, v.syntax_error)
        assert len(T.code(tid)) < g.MAX_CODE_CHARS
        assert set(t.title) == set(T.LANGS) and set(t.explain) == set(T.LANGS), tid
        assert t.version and t.summary and t.params
        assert T.is_template_code(T.sha(tid)) == tid
    assert T.is_template_code("0" * 64) is None
    assert [t.tid for t in T.TEMPLATES.values() if t.sensitive] == ["margin"]


def test_工具说明列出全部模板_schema加了use与params_code不再必填():
    d = ct.COMPUTE_SCHEMA["description"]
    for tid in T.TEMPLATES:
        assert f"tpl:{tid}" in d
    props = ct.COMPUTE_SCHEMA["input_schema"]["properties"]
    assert {"use", "params"} <= set(props) and ct.COMPUTE_SCHEMA["input_schema"]["required"] == ["purpose"]
    assert props["use"]["pattern"].startswith("^(tpl|algo):")


def test_参数只收登记过的键_值只许短文字数字短列表():
    t = T.TEMPLATES["abc"]
    got = T.clean_params(t, {"item": "产品" * 200, "a_pct": 70, "evil": "x", "b_pct": {"x": 1},
                             "value": ["a", {"b": 1}, 3]})
    assert set(got) == {"item", "a_pct", "value"} and len(got["item"]) == 120 and got["value"] == ["a", 3]
    assert T.clean_params(t, "not a dict") == {}


def test_怎么算的_三语_填进实际认到的列():
    zh = T.explain("rfm", {"customer": "客户名称", "date": "下单日期", "amount": "金额", "as_of": "2026-03-02"}, "zh")
    assert "「客户名称」" in zh and "2026-03-02" in zh and "8 个分层" in zh
    en = T.explain("abc", {"item": "SKU", "qty": "Qty", "unit_value": "Cost", "a_pct": 80, "b_pct": 95}, "en")
    assert "Qty × Cost" in en and "80%" in en
    assert "—" in T.explain("pareto", {}, "ms")         # 认不到的位置写「—」不报错
    assert T.explain("nope", {}, "zh") == ""


# ═══════════════ 本机真作业代理端到端 ═══════════════
def _params(**kw: Any) -> tuple[str, bytes]:
    return (T.PARAMS_FILE, json.dumps({"_lang": "zh", **kw}, ensure_ascii=False).encode())


def _run(agent: Any, tid: str, data: tuple[str, bytes], **params: Any) -> tuple[Any, dict[str, Any], dict[str, Any]]:
    r = agent.run(T.code(tid), [data, _params(**params)])
    text, proto = ci.parse_protocol(str(r.header.get("stdout") or ""))
    files = {f["name"]: json.loads(b.decode()) for f, b in r.files}
    return r, proto, files


def _table(files: dict[str, Any], stem: str) -> list[list[Any]]:
    return files[f"{stem}.table.json"]["rows"]


RFM_CSV = ("客户,日期,金额\n华康,2026-01-05,100\n华康,2026-03-01,\"1,200\"\n仁和,2025-12-01,50\n"
           "仁和,2026-02-01,abc\n同心,2026-03-02,¥900\n").encode()


def test_端到端_客户分层_千分位与货币符号能认_坏值跳过并报出来(real_agent):
    r, proto, files = _run(real_agent, "rfm", ("sales.csv", RFM_CSV))
    assert r.header["rc"] == 0, r.header.get("stdout")
    rows = _table(files, "客户分层明细")
    assert rows[0][:5] == ["华康", "2026-03-01", 1, 2, 1300.0] and rows[0][5] == "重要价值客户"
    assert [x[0] for x in rows] == ["华康", "同心", "仁和"]
    assert proto["CHECK"][0]["ok"] is True and proto["CHECK"][0]["expected"] == 2250.0
    warn = {w["kind"]: w for w in proto["WARN"]}
    assert warn["bad_values"]["cols"]["金额"]["samples"] == [[5, "abc"]] and warn["skipped_rows"]["n"] == 1
    assert ci.used_cols(proto)["amount"] == "金额"
    assert "客户分层图.chart.json" in {f"{k}" for k in files}


def test_端到端_ABC分类_界线80_95(real_agent):
    csv = "产品,库存金额\nA1,500\nB2,300\nC3,100\nD4,60\nE5,40\n".encode()
    r, proto, files = _run(real_agent, "abc", ("stock.csv", csv))
    assert r.header["rc"] == 0, r.header.get("stdout")
    assert [x[4] for x in _table(files, "ABC分类明细")] == ["A", "A", "B", "B", "C"]
    summ = _table(files, "ABC分类汇总")
    assert summ[0][:2] == ["A", 2] and summ[0][3] == 800.0 and proto["CHECK"][0]["ok"]


def test_端到端_ABC_没有金额列时用数量乘单价_英文表头(real_agent):
    csv = b"sku,qty,unit price\nX,10,5\nY,1,5\n"
    r = real_agent.run(T.code("abc"), [("s.csv", csv), (T.PARAMS_FILE, b'{"_lang":"en"}')])
    _t, proto = ci.parse_protocol(r.header["stdout"])
    files = {f["name"]: json.loads(b) for f, b in r.files}
    assert files["ABC_detail.table.json"]["columns"][:2] == ["Item", "Amount"]
    assert files["ABC_detail.table.json"]["rows"][0][:2] == ["X", 50.0]
    assert ci.used_cols(proto)["qty"] == "qty"


def test_端到端_安全库存_按天补零_z乘标准差乘根号补货天数(real_agent):
    csv = "产品,日期,数量,当前库存\nX,2026-03-01,10,70\nX,2026-03-03,20,60\nX,2026-03-04,10,50\n".encode()
    r, proto, files = _run(real_agent, "safety_stock", ("out.csv", csv), lead_time_days=4, service_level=0.95)
    assert r.header["rc"] == 0, r.header.get("stdout")
    row = _table(files, "安全库存")[0]
    # 4 天：10,0,20,10 → 均值 10、总体标准差 √50≈7.07；安全库存 ⌈1.65×7.07×2⌉=24；再订货点 ⌈40+24⌉=64；库存 50 ≤ 64 → 要补货
    assert row[:6] == ["X", 4, 10.0, 7.07, 24, 64] and row[6:] == [50.0, "是"]
    assert proto["CHECK"][0]["ok"]


def test_端到端_同比环比_月度(real_agent):
    csv = "月份,销售额\n2025-01,100\n2025-02,120\n2026-01,150\n2026-02,90\n".encode()
    r, proto, files = _run(real_agent, "yoy_mom", ("m.csv", csv))
    rows = {x[0]: x for x in _table(files, "同比环比")}
    assert rows["2026-02"][1:] == [90.0, 150.0, -40.0, 120.0, -25.0]
    assert rows["2025-01"][2] is None and rows["2025-01"][3] is None    # 没有对比期 → 留空
    assert files["走势图.chart.json"]["type"] == "line" and proto["CHECK"][0]["ok"]


def test_端到端_同比环比_按季度_分组(real_agent):
    csv = "日期,区域,金额\n2025-01-15,东,10\n2025-02-01,东,10\n2025-04-01,东,5\n2026-01-03,西,7\n".encode()
    r, proto, files = _run(real_agent, "yoy_mom", ("q.csv", csv), group="区域", granularity="quarter")
    rows = _table(files, "同比环比")
    assert ["东", "2025Q1", 20.0] == rows[0][:3] and rows[1][:2] == ["东", "2025Q2"] and rows[1][4] == -75.0
    assert files["同比环比.table.json"]["columns"][0] == "区域"


def test_端到端_二八分析(real_agent):
    r, proto, files = _run(real_agent, "pareto", ("s.csv", RFM_CSV), item="客户", value="金额")
    rows = _table(files, "二八分析")
    assert [x[5] for x in rows] == ["是", "是", "否"] and ci.used_cols(proto)["head_items"] == 2


def test_端到端_毛利_数量乘单价与单位成本(real_agent):
    csv = "产品,数量,单价,成本价\n甲,10,20,12\n乙,5,10,9\n甲,1,20,12\n".encode()
    r, proto, files = _run(real_agent, "margin", ("m.csv", csv))
    rows = _table(files, "毛利分析")
    assert rows[0] == ["甲", 220.0, 132.0, 88.0, 40.0] and rows[1] == ["乙", 50.0, 45.0, 5.0, 10.0]
    assert files["毛利分析.table.json"]["columns"][1:] == ["销售额", "成本", "毛利", "毛利率(%)"]
    assert all(c["ok"] for c in proto["CHECK"])


def test_端到端_账龄_扣已收_按天数分段(real_agent):
    csv = ("客户,开票日期,应收金额,已收\n华康,2026-03-01,100,0\n华康,2026-01-01,200,50\n仁和,2025-10-01,80,80\n"
           "仁和,2025-11-15,60,\n").encode()
    r, proto, files = _run(real_agent, "aging", ("ar.csv", csv), as_of="2026-03-10", paid="已收")
    rows = {x[0]: x for x in _table(files, "账龄分析")}
    # 华康：3-01 → 9 天（0-30）100；1-01 → 68 天（61-90）150。仁和：已收完的跳过；115 天（>90）60
    assert rows["华康"][1:] == [100.0, 0.0, 150.0, 0.0, 250.0] and rows["仁和"][1:] == [0.0, 0.0, 0.0, 60.0, 60.0]
    assert files["账龄分析.table.json"]["columns"][1] == "0-30天金额" and proto["CHECK"][0]["ok"]


def test_端到端_漏斗_最远一步口径与指定顺序(real_agent):
    csv = "客户,阶段\na,询价\nb,询价\nc,报价\nd,成交\ne,报价\n".encode()
    r, proto, files = _run(real_agent, "funnel", ("f.csv", csv), stages=["询价", "报价", "成交"])
    rows = _table(files, "漏斗分析")
    assert rows == [["询价", 5.0, 100.0, None], ["报价", 3.0, 60.0, 60.0], ["成交", 1.0, 20.0, 33.33]]


def test_端到端_xlsx输入与data工具结果输入(real_agent):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["产品", "金额"])
    ws.append(["P1", 30])
    ws.append(["P2", 70])
    buf = io.BytesIO()
    wb.save(buf)
    r, _p, files = _run(real_agent, "pareto", ("x.xlsx", buf.getvalue()))
    assert _table(files, "二八分析")[0][1:3] == ["P2", 70.0]
    data = json.dumps({"tool": "analyze_sales", "result": {"rows": [{"product": "P1", "amount": 5}, {"product": "P2", "amount": 1}]}})
    r, _p, files = _run(real_agent, "pareto", ("data_1.json", data.encode()))
    assert _table(files, "二八分析")[0][1:3] == ["P1", 5.0]


def test_端到端_GBK编码的csv能读_多出来的格子会提醒(real_agent):
    csv = "产品,金额\n甲,1,2\n乙,3\n".encode("gb18030")
    r, proto, files = _run(real_agent, "pareto", ("g.csv", csv))
    assert r.header["rc"] == 0 and {w["kind"] for w in proto["WARN"]} >= {"extra_fields"}
    assert proto["WARN"][0]["rows"] == [2]


def test_端到端_列名对不上_退出码2_报现有的列_变成人话(real_agent):
    r, proto, _f = _run(real_agent, "rfm", ("s.csv", RFM_CSV), customer="客户编号")
    assert r.header["rc"] == 2 and proto["ERR"][0]["kind"] == "col_missing"
    msg = ci.err_text(proto)
    assert "「客户编号」" in msg and "「客户」" in msg and "「金额」" in msg and "哪一列" in msg


def test_端到端_英文与马来文界面_表头与分层名跟着变(real_agent):
    for lang, stem, head, seg in (("en", "RFM_detail", "Customer", "Important value"),
                                  ("ms", "Segmen_pelanggan", "Pelanggan", "Nilai penting")):
        r = real_agent.run(T.code("rfm"), [("s.csv", RFM_CSV), (T.PARAMS_FILE, json.dumps({"_lang": lang}).encode())])
        files = {f["name"]: json.loads(b) for f, b in r.files}
        detail = files[f"{stem}.table.json"]
        assert detail["columns"][0] == head and detail["rows"][0][5] == seg


# ═══════════════ main 侧：use=tpl:编号 ═══════════════
def test_main_用模板_程序取出厂那份_参数写成文件带界面语言_来源记进运行记录(cpipe):
    cpipe["result"] = res("customers 3")
    out = go(use="tpl:rfm", params={"customer": "客户", "evil": 1}, inputs=["data:1"],
             data={"1": {"tool": "analyze_sales", "result": [{"客户": "a"}]}}, purpose="")
    assert out["ok"], out
    job = cpipe["jobs"][0]
    assert job["code"] == T.code("rfm").encode()
    names = [n for n, _b in job["inputs"]]
    assert names == ["data_1.json", T.PARAMS_FILE]
    params = json.loads(job["inputs"][1][1])
    assert params == {"customer": "客户", "_lang": "zh"}
    row = next(iter(cpipe["env"]["mem"].rows.values()))
    assert row["outputs"]["source"] == "tpl:rfm" and row["outputs"]["source_version"] == "1.0"
    assert row["outputs"]["params"] == {"customer": "客户"}


def test_main_毛利模板只给老板经理_销售拒_经理可以(cpipe):
    cpipe["result"] = res("ok")
    data = {"1": {"tool": "x", "result": [{"a": 1}]}}
    bad = go("dash:1:9:main", use="tpl:margin", inputs=["data:1"], data=data)
    assert bad["ok"] is False and bad["code"] in ("tpl_sensitive", "no_capability")
    cpipe["env"]["caps"][(1, "user:9")] = True                 # 老板给这位销售开了算数能力，毛利模板照样不给
    bad = go("dash:1:9:main", use="tpl:margin", inputs=["data:1"], data=data)
    assert bad["code"] == "tpl_sensitive" and "老板和经理" in bad["message"]
    assert go("dash:1:8:main", use="tpl:margin", inputs=["data:1"], data=data)["ok"]


@pytest.mark.parametrize("kw,code", [
    ({"use": "tpl:rfm", "code": "print(1)"}, "use_or_code"),
    ({}, "use_or_code"),
    ({"use": "tpl:nope"}, "tpl_unknown"),
    ({"use": "shell:rm"}, "bad_use"),
    ({"use": "tpl:rfm"}, "tpl_needs_input"),
])
def test_main_用法不对_给能改的说明(cpipe, kw, code):
    out = go(**kw)
    assert out["ok"] is False and out["code"] == code and out["fixable"] is True, out
    assert not cpipe["jobs"]


def test_main_模板报错_变成人话_协议行不进给同事的文字(cpipe):
    cpipe["result"] = res('LUCIA_ERR {"kind": "col_unknown", "role": "date", "have": ["客户", "金额"]}\n', rc=2)
    out = go(use="tpl:rfm", inputs=["data:1"], data={"1": {"tool": "x", "result": [{"a": 1}]}})
    assert out["ok"] is False and "认不出哪一列是日期" in out["message"] and "「金额」" in out["message"]
    assert "LUCIA_ERR" not in out.get("output_tail", "")


# ═══════════════ 价格红线：模板输出照样过出口闸 ═══════════════
def test_价格红线_毛利模板真跑出的表_受管制品那一行金额全部置空_带结构化标记(cpipe, real_agent):
    csv = "产品,销售额,成本\n管制品A,1000,600\n维C泡腾片,500,300\n".encode()
    real = real_agent.run(T.code("margin"), [("m.csv", csv), (T.PARAMS_FILE, b'{"_lang":"zh"}')])
    assert real.header["rc"] == 0
    cpipe["result"] = real
    out = go(use="tpl:margin", inputs=["data:1"], data={"1": {"tool": "x", "result": [{"a": 1}]}})
    assert out["ok"] and out["is_prescription"] is True and "compliance_note" in out
    import openpyxl
    f = next(x for x in out["files"] if x["name"] == "毛利分析.xlsx")
    ws = openpyxl.load_workbook(io.BytesIO(base64.b64decode(f["b64"]))).active
    vals = {r[0]: r[1:] for r in ws.iter_rows(values_only=True) if r and r[0]}
    assert vals["管制品A"] == (None, None, None, None)                 # 销售额 / 成本 / 毛利 / 毛利率 全空
    assert vals["维C泡腾片"] == (500, 300, 200, 40)
    assert "1000" not in out["summary"] and "600" not in out["summary"]


def test_价格红线_马来文表头也认得出是钱(cpipe):
    tb = json.dumps({"kind": "table", "fmt": "xlsx", "columns": ["Produk", "Jualan", "Kos", "Untung kasar", "Kuantiti"],
                     "rows": [["管制品A", 100, 60, 40, 3]]}, ensure_ascii=False).encode()
    cpipe["result"] = res("ok", [({"name": "t.table.json", "kind": "table", "size": len(tb)}, tb)])
    out = go(code="import lucia\nprint(1)")
    import openpyxl
    ws = openpyxl.load_workbook(io.BytesIO(base64.b64decode(out["files"][0]["b64"]))).active
    row = list(ws.iter_rows(min_row=2, max_row=2, values_only=True))[0]
    assert row == ("管制品A", None, None, None, 3)                       # 钱类列置空、数量放行


def test_价格红线_同一张表里有受管制行被置空时_合计行的金额也置空_防减法倒推():
    t = {"columns": ["产品", "数量", "金额"], "rows": [["管制品A", 3, 384.0], ["维C", 5, 195.0], ["合计", 8, 579.0]],
         "fmt": "xlsx"}
    gt, info = g.guard_table(t, set(g.__dict__.get("_TEST_NAMES", set())) | {"管制品A"})
    assert gt["rows"][0] == ["管制品A", 3, None] and gt["rows"][1] == ["维C", 5, 195.0]
    assert gt["rows"][2] == ["合计", 8, None] and info["cells_hidden"] == 2       # 数量合计照常给
    clean = {"columns": ["产品", "金额"], "rows": [["维C", 195.0], ["Total", 195.0]], "fmt": "xlsx"}
    assert g.guard_table(clean, {"管制品A"})[0]["rows"][1] == ["Total", 195.0]   # 没有受管制行 → 合计照常
