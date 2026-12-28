# ruff: noqa: N802, F811 - 测试名用中文写清楚锁的是什么；夹具从 compute_fakes_b3 导入后作参数（F811 是误报）
"""图表跟界面语言（英文、马来文界面的图表不再是中文）。

- 前端每轮把界面语言带给 /ask、/ask-multi；对话中枢入口登记到这一轮（只认 zh / en / ms·只认个人会话）；
- 本轮工具说明告诉同事：图表标题、轴、系列名、表头、文件名用界面语言写（中文界面不加·工具说明逐字节不变）；
- 出厂模板的表头 / 分层名、「怎么算的」、受信渲染器上的「依规不显示」、导出表格的表尾说明与工作表名都跟着界面语言；
- 马来文钱类表头照样认得出（价格红线·已加）。
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import pathlib

from poc_pharma import compute_api as ca
from poc_pharma.shared import compute_guard as g
from poc_pharma.tests.unit.compute_fakes_b3 import cenv, cpipe, go, res, table_bytes  # noqa: F401

ROOT = pathlib.Path(__file__).resolve().parents[3]
PKG = ROOT / "poc_pharma"


def test_入口登记界面语言_只认三种_只认个人会话(cenv):
    asyncio.run(ca.note_live_turn("dash:1:7:main", lang="en"))
    assert asyncio.run(ca.ui_lang("dash:1:7:main")) == "en"
    asyncio.run(ca.note_live_turn("dash:1:8:main", lang="fr"))
    assert asyncio.run(ca.ui_lang("dash:1:8:main")) == "zh"
    asyncio.run(ca.note_live_turn("oc_group", lang="ms"))
    assert asyncio.run(ca.ui_lang("oc_group")) == "zh" and "compute:lang:oc_group" not in cenv["r"].kv


def test_工具说明里的语言提示_中文界面不加(cenv):
    user = {"user_id": 7, "role": "boss", "enterprise_id": 1}
    cenv["r"].kv["compute:lang:dash:1:7:main"] = "ms"
    txt, _m = asyncio.run(ca.brief_for(user, "dash:1:7:main"))
    assert "马来文" in txt and "不要翻译" in txt
    cenv["r"].kv["compute:lang:dash:1:7:main"] = "zh"
    txt, _m = asyncio.run(ca.brief_for(user, "dash:1:7:main"))
    assert "界面语言" not in txt


def test_模板参数带界面语言_怎么算的用界面语言(cpipe):
    cpipe["env"]["r"].kv["compute:lang:dash:1:7:main"] = "en"
    cpipe["result"] = res("ok")
    out = go(use="tpl:pareto", inputs=["data:1"], data={"1": {"tool": "x", "result": [{"a": 1}]}})
    params = json.loads(cpipe["jobs"][-1]["inputs"][-1][1])
    assert params["_lang"] == "en" and out["how_computed"].startswith("How it was computed: ")
    row = next(iter(cpipe["env"]["mem"].rows.values()))
    assert row["outputs"]["lang"] == "en"


def test_受信渲染器拿到界面语言_导出表格固定字跟着走(cpipe):
    cpipe["env"]["r"].kv["compute:lang:dash:1:7:main"] = "ms"
    spec = json.dumps({"kind": "chart", "type": "bar", "title": "x", "x": ["管制品A", "B"],
                       "series": [{"name": "Jualan", "unit": "RM", "values": [1, 2]}]}, ensure_ascii=False).encode()
    tb = table_bytes(["Produk", "Jualan"], [["管制品A", 9], ["B", 3]])
    cpipe["result"] = res("ok", [({"name": "c.chart.json", "kind": "chart", "size": len(spec)}, spec),
                                 ({"name": "t.table.json", "kind": "table", "size": len(tb)}, tb)])
    out = go(code="import lucia\nprint(1)")
    sent = json.loads(next(j for j in cpipe["jobs"] if j.get("trusted"))["inputs"][0][1])
    assert sent["lang"] == "ms" and sent["series"][0]["values"] == [None, 2.0]     # 马来文「Jualan」也当钱
    import openpyxl
    f = next(x for x in out["files"] if x["name"] == "t.xlsx")
    wb = openpyxl.load_workbook(io.BytesIO(base64.b64decode(f["b64"])))
    ws = wb.active
    assert ws.title == "Hasil"
    cells = [c for row in ws.iter_rows(values_only=True) for c in row if isinstance(c, str)]
    assert g.NOTE_L["ms"] in cells and g.NOTE not in cells


def test_导出表格里的文字占位按语言换():
    t = {"columns": ["备注"], "rows": [["管制品A 价格【依规不显示】"]], "fmt": "csv"}
    assert "[withheld]" in g.build_csv(t, True, "en").decode("utf-8-sig")
    assert g.PLACEHOLDER in g.build_csv(t, True, "zh").decode("utf-8-sig")
    assert g.NOTE in g.build_csv(t, True).decode("utf-8-sig")                 # 不给语言 = 中文（原样）


def test_受信渲染器源码_固定字三语_单位括号按语言():
    src = (PKG / "compute_sandbox/trusted/render_chart.py").read_text(encoding="utf-8")
    assert 'HIDDEN_L = {"zh": HIDDEN, "en": "Withheld", "ms": "Disembunyikan"}' in src
    assert 'spec.get("lang") if spec.get("lang") in HIDDEN_L else "zh"' in src
    assert "ax.annotate(HIDDEN," not in src                               # 不再写死中文
