# ruff: noqa: N802, F811 - 测试名用中文写清楚锁的是什么；夹具从 compute_fakes_b3 导入后作参数（F811 是误报）
"""「怎么算的」说明。

- 读程序语法树（不执行）认常见写法：读文件 / 本轮数据 / 图纸、筛选条件、去空去重、分组求和、透视表、两表对上、排序、取前几、存表画图；
- 链式调用按执行顺序说；认不出的不编；存表画图那几步不会被步数上限挤掉；中 / 英 / 马三语；
- 模板用模板说明（填进实际认到的列）；
- 主流程：成功的结果带 how_computed、记进运行记录；出口前照样过 scrub_text（受管制品名 + 价格不出去）。
"""
from __future__ import annotations

import ast

import pytest

from poc_pharma.shared import compute_explain as ce
from poc_pharma.tests.unit.compute_fakes_b3 import cenv, cpipe, go, res  # noqa: F401

PANDAS = '''
import pandas as pd, lucia
df = pd.read_csv(lucia.uploads()[0])
df = df[(df["状态"] == "已完成") & (df["金额"] > 0)]
df = df.dropna().drop_duplicates()
g = df.groupby(["区域", "月份"])["金额"].sum().reset_index()
g = g.sort_values("金额", ascending=False).head(10)
pv = pd.pivot_table(df, index="区域", columns="月份", values="金额", aggfunc="sum")
m = df.merge(other, on="客户编号")
lucia.save_table(g, "区域月度销售")
lucia.save_chart_spec({"type": "line", "title": "x", "x": [], "series": []}, "走势")
'''


def test_认得出常见写法_按执行顺序():
    steps = ce.explain_code(PANDAS, "zh")
    assert steps == ["读了CSV", "只算「状态」 = 「已完成」且「金额」 > 0的行", "去掉空着的行", "去掉重复的行",
                     "按「区域」 / 「月份」分组，对「金额」求和", "按「金额」从大到小排", "取前 10 个",
                     "做透视表：行是「区域」，列是「月份」，值是「金额」的求和",
                     "结果存成表「区域月度销售」", "画成折线图「走势」"]      # 第 9 步「两表对上」被 10 步上限挤掉·存表画图保住
    assert steps.index("按「金额」从大到小排") < steps.index("取前 10 个")       # 链式：先排再取


def test_英文马来文也说得出():
    en = ce.explain("code", PANDAS, None, "en")
    ms = ce.explain("code", PANDAS, None, "ms")
    assert en.startswith("How it was computed: read CSV;") and "grouped by “区域” / “月份” and took the sum of “金额”" in en
    assert ms.startswith("Cara pengiraan: membaca CSV;") and "jadual pangsi" in ms
    assert "line chart" in en and "carta garis" in ms


def test_步数多时存表画图那几步不会被挤掉():
    many = "import pandas as pd, lucia\n" + "".join(f'x{i} = df["c{i}"].sum()\n' for i in range(20)) + \
        'lucia.save_table(x, "结果表")\n'
    steps = ce.explain_code(many, "zh")
    assert len(steps) <= ce.MAX_STEPS and steps[-1] == "结果存成表「结果表」"


def test_图纸程序_块名认得出():
    cad = 'import lucia\ndoc, msp = lucia.read_cad(lucia.uploads()[0])\nr = msp.query("INSERT[name==\'R1\']")\n' \
          't = msp.query("TEXT MTEXT")\nlucia.save_plan({"base": "a.dxf", "markers": []}, "红点图")\n'
    assert ce.explain("code", cad, None, "zh") == "怎么算的：读了图纸；在图纸里找名为「R1」的块；在图纸里找文字；在图纸上标注「红点图」。"


@pytest.mark.parametrize("code", ["", "print(1)", "def f(:\n", "x = [1, 2]\nprint(sum(x))", "import lucia\nlucia.data(2)\n"])
def test_认不出就不编_坏程序不报错(code):
    out = ce.explain("code", code, None, "zh")
    assert out == "" or out.startswith("怎么算的：用了本轮查出的数据")


def test_模板用模板说明():
    out = ce.explain("tpl:pareto", "", {"item": "客户", "value": "金额", "cut": 80, "head_items": 2, "items": 3}, "zh")
    assert out.startswith("怎么算的：按「客户」把「金额」加总") and "3 个项目里头部有 2 个" in out


def test_说明模块只读程序_不执行():
    src = open(ce.__file__, encoding="utf-8").read()
    tree = ast.parse(src)
    names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
    assert not ({"exec", "eval", "compile", "__import__"} & names)


def test_主流程_成功结果带说明_记进运行记录_受管制品价格不出去(cpipe):
    cpipe["result"] = res("ok")
    code = 'import pandas as pd, lucia\ndf = pd.read_csv("a.csv")\ng = df.groupby("产品")["金额"].sum()\n' \
           'lucia.save_table(g, "按产品")\n'
    out = go(code=code)
    assert out["ok"] and out["how_computed"] == "怎么算的：读了「a.csv」；按「产品」分组，对「金额」求和；结果存成表「按产品」。"
    assert any("怎么算的" in n for n in out["notes"])
    row = next(iter(cpipe["env"]["mem"].rows.values()))
    assert row["outputs"]["explain"] == out["how_computed"]
    rx = 'import lucia\nx = df[df["产品"] == "管制品A 单价 128 元"]\n'
    out2 = go(code=rx)
    assert "128" not in out2.get("how_computed", "")


def test_同事侧_说明原样转给模型(monkeypatch):
    import asyncio

    from poc_pharma.shared import compute_tool as ct

    async def _post(path, payload, timeout):
        return {"ok": True, "run_id": "c_" + "1" * 20, "summary": "s", "how_computed": "怎么算的：读了CSV。", "files": []}
    monkeypatch.setattr(ct, "_post", _post)
    out = asyncio.run(ct.compute_sandbox(code="print(1)", purpose="x"))
    assert out["how_computed"] == "怎么算的：读了CSV。"
