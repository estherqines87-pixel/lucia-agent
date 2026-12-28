# ruff: noqa: N802, F811 - 测试名用中文写清楚锁的是什么；夹具从 compute_fakes_b3 导入后作参数（F811 是误报）
"""合计自检（只对能和系统数据对上的做）。

- 结果表某一列合计 vs 本轮系统数据（data:n）里同名列合计（「金额」对「金额合计」「total_amount」对「amount」…）：对得上说一句、
  对不上照实说差多少；程序有筛选 / 取前几 / 去重 / 循环里的 if 时不比（本来就该不一样）；这一列有受管制品被置空的格时不比；
- 涉及受管制品类时只说差百分之几、不写金额；合计 / 小计行不算进合计；
- 出厂模板自己打的核对（LUCIA_CHECK）只在程序就是出厂模板时才算；AI 写的程序打这行不算；
- 上传的表格不是系统数据，不比。
"""
from __future__ import annotations

import json

import pytest

from poc_pharma.shared import compute_explain as ce
from poc_pharma.shared import compute_insight as ci
from poc_pharma.tests.unit.compute_fakes_b3 import cenv, cpipe, go, res, table_bytes  # noqa: F401

ROWS = [{"区域": "东", "金额": 100, "数量": 3}, {"区域": "西", "金额": "50.5", "数量": 1}, {"区域": "东", "金额": 20, "数量": 2}]


def _d(rows=ROWS, n=1):
    return {"n": n, "tool": "analyze_sales", "raw": json.dumps({"rows": rows}, ensure_ascii=False).encode()}


def test_系统数据合计_过半是数字才算数字列_数字字符串也认():
    tot, n = ci.data_totals(_d()["raw"])
    assert n == 3 and tot == {"金额": 170.5, "数量": 6.0}
    tot, _n = ci.data_totals(json.dumps([{"a": "x"}, {"a": 1}, {"a": "y"}]).encode())
    assert tot == {}


def test_结果表合计_合计行不算_有置空格要标出来():
    t = {"columns": ["区域", "金额"], "rows": [["东", 120], ["西", None], ["合计", 170.5]]}
    assert ci.table_totals(t) == {"金额": (120.0, True)}


def test_对得上_对不上_受管制品只说百分比():
    good = {"columns": ["区域", "金额合计"], "rows": [["东", 120], ["西", 50.5]]}
    out = ci.self_check([_d()], [("按区域", good)], {}, trusted_template=False, filtered=False, rx=False)
    assert [c["ok"] for c in out] == [True] and "对得上" in out[0]["text"] and "「金额合计」" in out[0]["text"]
    bad = {"columns": ["区域", "金额"], "rows": [["东", 100], ["西", 50.5]]}
    out = ci.self_check([_d()], [("按区域", bad)], {}, trusted_template=False, filtered=False, rx=False)
    assert out[0]["ok"] is False and "150.5" in out[0]["text"] and "170.5" in out[0]["text"] and "-20" in out[0]["text"]
    out = ci.self_check([_d()], [("按区域", bad)], {}, trusted_template=False, filtered=False, rx=True)
    assert "150.5" not in out[0]["text"] and "170.5" not in out[0]["text"] and "-11.7%" in out[0]["text"]


def test_有筛选或置空格或列名对不上_不比():
    t = {"columns": ["区域", "金额"], "rows": [["东", 1]]}
    assert ci.self_check([_d()], [("x", t)], {}, trusted_template=False, filtered=True, rx=False) == []
    hid = {"columns": ["区域", "金额"], "rows": [["东", None], ["西", 50.5]]}
    assert ci.self_check([_d()], [("x", hid)], {}, trusted_template=False, filtered=False, rx=False) == []
    other = {"columns": ["区域", "利润"], "rows": [["东", 1]]}
    assert ci.self_check([_d()], [("x", other)], {}, trusted_template=False, filtered=False, rx=False) == []


def test_模板自检只在程序就是出厂模板时才算():
    proto = {"CHECK": [{"what": "segments_total", "ok": True, "expected": 1, "actual": 1}]}
    assert ci.self_check([], [], proto, trusted_template=False, filtered=False, rx=False) == []
    out = ci.self_check([], [], proto, trusted_template=True, filtered=True, rx=False)
    assert out[0]["kind"] == "template" and out[0]["ok"] and "对得上" in out[0]["text"]
    proto = {"CHECK": [{"what": "x", "ok": False}]}
    assert "没对上" in ci.self_check([], [], proto, trusted_template=True, filtered=False, rx=False)[0]["text"]


@pytest.mark.parametrize("code,cut", [
    ('g = df.groupby("区域")["金额"].sum()', False),
    ('x = df[df["金额"] > 0]', True),
    ('x = df.dropna()', True),
    ('x = df.head(5)', True),
    ('x = df.iloc[:10]', True),
    ('x = rows[1:]', True),
    ('x = [r for r in rows if r["a"]]', True),
    ('for r in rows:\n    if r["a"]:\n        t += 1', True),
    ('for r in rows:\n    t += r["a"]', False),
    ('def f(:', True),
])
def test_认得出程序有没有筛掉行(code, cut):
    assert ce.cuts_rows(code) is cut


def _table_res(cols, rows, stdout="ok"):
    tb = table_bytes(cols, rows)
    return res(stdout, [({"name": "按区域.table.json", "kind": "table", "size": len(tb)}, tb)])


GROUP = 'import pandas as pd, lucia\ndf = pd.DataFrame(lucia.data(1)["rows"])\ng = df.groupby("区域")["金额"].sum()\nlucia.save_table(g, "按区域")\n'


def test_主流程_系统数据对得上_带自检结果与提示_记进运行记录(cpipe):
    cpipe["result"] = _table_res(["区域", "金额"], [["东", 120], ["西", 50.5]])
    out = go(code=GROUP, inputs=["data:1"], data={"1": {"tool": "analyze_sales", "result": {"rows": ROWS}}})
    assert out["ok"] and len(out["self_check"]) == 1 and "对得上" in out["self_check"][0]
    assert any("已自动核对一致" in n for n in out["notes"])
    row = next(iter(cpipe["env"]["mem"].rows.values()))
    assert row["outputs"]["checks"] == [{"kind": "system", "ok": True, "what": "按区域/金额", "diff_pct": 0.0}]


def test_主流程_对不上照实说_有筛选就不比_上传的表格不比(cpipe):
    cpipe["result"] = _table_res(["区域", "金额"], [["东", 100], ["西", 50.5]])
    data = {"1": {"tool": "analyze_sales", "result": {"rows": ROWS}}}
    out = go(code=GROUP, inputs=["data:1"], data=data)
    assert "没对上" in out["self_check"][0] and any("别说「已核对无误」" in n for n in out["notes"])
    out = go(code=GROUP.replace('g = df', 'df = df[df["金额"] > 0]\ng = df'), inputs=["data:1"], data=data)
    assert "self_check" not in out
    out = go(code=GROUP)                                                   # 没有系统数据 → 不比
    assert "self_check" not in out


def test_主流程_受管制品那一列被置空_不比(cpipe):
    rows = [{"产品": "管制品A", "金额": 100}, {"产品": "维C", "金额": 50}]
    cpipe["result"] = _table_res(["产品", "金额"], [["管制品A", 100], ["维C", 50]])
    out = go(code=GROUP, inputs=["data:1"], data={"1": {"tool": "x", "result": rows}})
    assert out["is_prescription"] is True and "self_check" not in out


def test_主流程_出厂模板自检算数_AI程序打同样的行不算(cpipe):
    line = 'LUCIA_CHECK {"what": "items_total", "expected": 1.0, "actual": 1.0, "ok": true}'
    cpipe["result"] = res(line)
    out = go(code="import lucia\nprint(1)")
    assert "self_check" not in out
    cpipe["result"] = res(line)
    out = go(use="tpl:pareto", inputs=["data:1"], data={"1": {"tool": "x", "result": [{"a": 1}]}})
    assert out["self_check"] == ["模板自检：各部分加起来等于输入合计，对得上。"]
