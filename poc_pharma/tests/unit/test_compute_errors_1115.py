# ruff: noqa: N802, F811 - 测试名用中文写清楚锁的是什么；夹具从 compute_fakes_b3 导入后作参数（F811 是误报）
"""算错说人话——告诉用户哪一列格式不对、怎么改。

- 程序报错：认 pandas / Python 常见报错（列名不对·列出现有的列 / 数字里带逗号或文字 / 行多出格子 / 编码不对 / 空文件 /
  不是真的 xlsx / 日期认不出 / 文件路径写死 / 分母为 0 / 文字数字混在一起 / 图纸读不了），给一段人话 user_hint；认不出不编；
- 现有的列从本轮数据、数据集字段名、受信提取出的 CSV 第一行里来；
- 算成功了但模板 / 算法报了数据问题（认不出的格子、多出的格子、跳过的行）→ 也告诉用户；
- 人话出口前照样过 scrub_text（受管制品名 + 价格不出去）；同事侧把 user_hint 转给模型。
"""
from __future__ import annotations

import asyncio
import json

import pytest

from poc_pharma.shared import compute_insight as ci
from poc_pharma.tests.unit.compute_fakes_b3 import cenv, cpipe, go, res  # noqa: F401

TB = "Traceback (most recent call last):\n  File \"/work/main.py\", line 3, in <module>\n"


@pytest.mark.parametrize("err,want", [
    (TB + "KeyError: '区域'", "表里没有「区域」这一列。现有的列：「客户」、「金额」"),
    (TB + "KeyError: \"None of [Index(['区域', '月份'], dtype='object')] are in the [columns]\"", "表里没有「区域、月份」这一列"),
    (TB + "ValueError: could not convert string to float: '1,234'", "不是纯数字的格子（比如「1,234」）"),
    (TB + "ValueError: invalid literal for int() with base 10: '十二'", "不是纯数字的格子（比如「十二」）"),
    (TB + "pandas.errors.ParserError: Error tokenizing data. C error: Expected 5 fields in line 12, saw 6",
     "第 12 行多出了格子（应该是 5 列，这一行有 6 列）"),
    (TB + "UnicodeDecodeError: 'utf-8' codec can't decode byte 0xb2", "GBK"),
    (TB + "pandas.errors.EmptyDataError: No columns to parse from file", "文件是空的"),
    (TB + "zipfile.BadZipFile: File is not a zip file", "不是真正的 xlsx"),
    (TB + "dateutil.parser._parser.ParserError: Unknown string format: 2026/13/01", "日期格式认不出"),
    (TB + "ValueError: time data '13/45/2026' does not match format '%d/%m/%Y'", "日期格式认不出（比如「13/45/2026」）"),
    (TB + "FileNotFoundError: [Errno 2] No such file or directory: 'sales.csv'", "lucia.uploads()"),
    (TB + "ZeroDivisionError: division by zero", "分母是 0"),
    (TB + "TypeError: unsupported operand type(s) for +: 'int' and 'str'", "数字里混了文字"),
    (TB + "ezdxf.lldxf.const.DXFStructureError: bad", "另存为 DXF"),
    (TB + "NameError: name 'dff' is not defined", "没定义的名字「dff」"),
])
def test_常见报错_变成人话(err, want):
    datas = [{"raw": json.dumps([{"客户": "a", "金额": 1}]).encode()}]
    assert want in ci.error_hint(err, None, datas)


def test_现有的列_也从受信提取的CSV第一行来_认不出不编():
    h = ci.error_hint(TB + "KeyError: '区域'", ["s.csv", "日期,产品,数量\n2026-01-01,甲,3", "x.xlsx", "表1\n一\n二"], [])
    assert "「日期」、「产品」、「数量」" in h and "表1" not in h
    assert ci.error_hint(TB + "RuntimeError: something odd", None, []) == ""


def test_算成功但有数据问题_说人话():
    proto = {"WARN": [{"kind": "bad_values", "cols": {"金额": {"n": 2, "samples": [[5, "abc"], [9, "n/a"]]}}},
                      {"kind": "extra_fields", "rows": [3, 7]}, {"kind": "skipped_rows", "n": 4}]}
    out = ci.warn_text(proto)
    assert out[0].startswith("「金额」这一列有 2 个格子认不出（第 5 行「abc」、第 9 行「n/a」）") and "已跳过" in out[0]
    assert "第 3、7 行比表头多出格子" in out[1] and "有 4 行缺了要用的列" in out[2]


def test_主流程_报错带user_hint_过scrub_模板报错不重复(cpipe):
    cpipe["result"] = res(TB + "KeyError: '区域'", rc=1, extracted=["s.csv", "客户,金额\na,1"])
    out = go(code="import pandas as pd\nprint(1)")
    assert out["code"] == "error" and "「客户」、「金额」" in out["user_hint"] and "user_hint" in out["note"]
    cpipe["result"] = res(TB + "ValueError: could not convert string to float: '管制品A 单价 128 元'", rc=1)
    out = go(code="import pandas as pd\nprint(2)")
    assert "128" not in out.get("user_hint", "")
    cpipe["result"] = res('LUCIA_ERR {"kind": "no_rows"}\n', rc=2)
    out = go(use="tpl:pareto", inputs=["data:1"], data={"1": {"tool": "x", "result": [{"a": 1}]}})
    assert "user_hint" not in out and "没有一行能用的数据" in out["message"]


def test_主流程_成功但模板报了坏格子_写进notes(cpipe):
    w = 'LUCIA_WARN {"kind": "bad_values", "cols": {"金额": {"n": 1, "samples": [[5, "abc"]]}}}'
    cpipe["result"] = res("items 3\n" + w)
    out = go(use="tpl:pareto", inputs=["data:1"], data={"1": {"tool": "x", "result": [{"a": 1}]}})
    assert out["ok"] and any("「金额」这一列有 1 个格子认不出" in n for n in out["notes"]) and "LUCIA_WARN" not in out["summary"]


def test_同事侧_把user_hint转给模型(monkeypatch):
    from poc_pharma.shared import compute_tool as ct

    async def _post(path, payload, timeout):
        return {"ok": False, "code": "error", "message": "m", "fixable": True, "user_hint": "表里没有「区域」这一列。"}
    monkeypatch.setattr(ct, "_post", _post)
    out = asyncio.run(ct.compute_sandbox(code="print(1)", purpose="x"))
    assert out["user_hint"] == "表里没有「区域」这一列。"
