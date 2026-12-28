# ruff: noqa: N802, F811 - 测试名用中文写清楚锁的是什么；夹具从 compute_fakes_b3 导入后作参数（F811 是误报）
"""和上次比——这次和上次差多少、为什么差。

- 只和「可比的上一次」比：同一个人、同一个来源（自己写的还要同一段程序）、同样参数；定时重算只和同一个定时的上一次比；
- 说差多少：每张表行数、各数字列合计（受管制品涉及时只说百分比）；表多了少了；一样就说一样；
- 说为什么：输入行数 / 文件变了、程序变了、模板升级、计算环境工具升级、公司口径改过；都没变就说可能跟日期有关；
- 摘要加密存进运行记录（没钥匙不存不比·记录里只留「上一次是哪次 / 有没有变化」，不留金额）。
"""
from __future__ import annotations

import pytest

from poc_pharma.shared import compute_insight as ci
from poc_pharma.tests.unit.compute_fakes_b3 import cenv, cpipe, go, res, table_bytes  # noqa: F401


def _dg(rows=2, total=150.0, in_rows=10, sha="a" * 64, sv="", tv=None, metrics=None):
    t = {"columns": ["区域", "金额"], "rows": [["东", total - 50], ["西", 50]][:rows] if rows <= 2 else
         [["东", total]] + [["x", 0]] * (rows - 1)}
    return ci.digest([("按区域", t)], [{"kind": "dataset", "ref": "live:orders", "rows": in_rows, "size": 100}],
                     {"source_version": sv, "tool_versions": tv or {"pandas": "2.2.3"}, "metrics": metrics or {}}, sha)


def test_一样就说一样():
    lines, changed = ci.compare_runs(_dg(), _dg(), prev_label="11-08 14:20", rx=False)
    assert lines == ["和上次（11-08 14:20）算出来一样。"] and changed is False


def test_差多少与为什么_输入行数变了():
    lines, changed = ci.compare_runs(_dg(total=150, in_rows=10), _dg(total=200, in_rows=12), prev_label="上次", rx=False)
    assert changed and "「金额」合计 150 → 200（+33.3%）" in lines[0]
    assert "数据集 live:orders从 10 行变成 12 行" in lines[1]


def test_受管制品涉及时只说百分比():
    lines, _c = ci.compare_runs(_dg(total=150), _dg(total=200), prev_label="上次", rx=True)
    assert "+33.3%" in lines[0] and "150" not in lines[0] and "200" not in lines[0]


def test_为什么_程序_模板_工具_口径():
    lines, _c = ci.compare_runs(_dg(sha="a" * 64, sv="1.0", tv={"pandas": "2.2.3"}, metrics={"sales": 1}),
                                _dg(total=160, sha="b" * 64, sv="1.1", tv={"pandas": "2.3.0"}, metrics={"sales": 2}),
                                prev_label="上次", rx=False)
    why = lines[1]
    assert "程序变了" in why and "模板升级了（1.0 → 1.1）" in why and "pandas 2.2.3 → 2.3.0" in why and "公司口径改过（sales）" in why


def test_都没变就说可能跟日期有关_表多了少了():
    lines, _c = ci.compare_runs(_dg(total=150), _dg(total=151), prev_label="上次", rx=False)
    assert "跟日期有关" in lines[1]
    a = _dg()
    b = dict(a, tables={"新表": {"rows": 1, "totals": {}}})
    lines, changed = ci.compare_runs(a, b, prev_label="上次", rx=False)
    assert changed and "这次多了表「新表」" in lines[0] and "这次少了表「按区域」" in lines[0]


@pytest.fixture
def keyed(monkeypatch):
    from cryptography.fernet import Fernet

    from poc_pharma.shared import field_crypto
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()


def _res_total(v):
    tb = table_bytes(["区域", "金额"], [["东", v], ["西", 50]])
    return res("ok", [({"name": "按区域.table.json", "kind": "table", "size": len(tb)}, tb)])


CODE = 'import lucia\nprint(1)\nlucia.save_table([], "按区域")\n'


def test_主流程_同一段程序再算一次_带对比_记录里不留金额(cpipe, keyed):
    cpipe["result"] = _res_total(100)
    first = go(code=CODE)
    assert first["ok"] and "compare" not in first
    cpipe["result"] = _res_total(130)
    second = go(code=CODE)
    assert second["compare"][0].startswith("和上次（") and "「金额」合计 150 → 180（+20.0%）" in second["compare"][0]
    assert any("compare" in n for n in second["notes"])
    rows = sorted(cpipe["env"]["mem"].rows.values(), key=lambda r: r["created_at"])
    o = rows[-1]["outputs"]
    assert o["compare"] == {"prev_run": rows[0]["run_id"], "changed": True}
    assert o["digest_enc"].startswith("enc:") and "180" not in o["digest_enc"]
    cpipe["result"] = _res_total(130)
    third = go(code=CODE)
    assert third["compare"] == [third["compare"][0]] and "算出来一样" in third["compare"][0]


def test_主流程_不同程序或不同参数不比_没钥匙不比(cpipe, keyed, monkeypatch):
    cpipe["result"] = _res_total(100)
    go(code=CODE)
    out = go(code=CODE + "# 改了一行\n")
    assert "compare" not in out                                             # 不同程序
    data = {"1": {"tool": "x", "result": [{"a": 1}]}}
    go(use="tpl:pareto", params={"item": "客户"}, inputs=["data:1"], data=data)
    out = go(use="tpl:pareto", params={"item": "产品"}, inputs=["data:1"], data=data)
    assert "compare" not in out                                             # 参数不一样 = 不是同一个分析
    out = go(use="tpl:pareto", params={"item": "产品"}, inputs=["data:1"], data=data)
    assert "compare" in out
    from poc_pharma.shared import field_crypto
    monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
    field_crypto._reset_for_test()
    out = go(code=CODE)
    assert "compare" not in out
