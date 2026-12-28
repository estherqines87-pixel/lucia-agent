# ruff: noqa: N802, F811 - 测试名用中文写清楚锁的是什么；复用计算沙箱测试的假环境（fixture 按名字导入会被当成重定义）
"""计算沙箱·带图表的 Word / PPT 报告行为锁。

- 成品由 main 侧受信生成器（generators/compute_report）出，沙箱只交规格；表格用检查过的那份、图用受信渲染器出过的那张；
- 价格红线：受管制品类的金额在报告表格里是空的、文字里「品名 + 价格」被抹掉、涉及受管制品类时报告里写明；
- 引用不存在的表 / 图 → 报告里注明没出成；一次最多 2 份；开关关了只给表格和图。
"""
from __future__ import annotations

import asyncio
import base64
import io
import json

from poc_pharma import compute_api as ca
from poc_pharma.generators import compute_report as gen
from poc_pharma.shared import compute_guard as g
from poc_pharma.shared import compute_outputs as co
from poc_pharma.tests.unit.test_compute_sandbox_1107 import (  # noqa: F401
    NAMES,
    _live,
    _png_with_text_chunk,
    _res,
    _table_bytes,
    env,
    pipeline,
)

USER = {"user_id": 7, "enterprise_id": 1, "role": "boss", "name": "老王", "conv": "main"}


def _png() -> bytes:
    return g.rebuild_png(_png_with_text_chunk())


def _docx_text(raw: bytes) -> str:
    import docx
    d = docx.Document(io.BytesIO(raw))
    parts = [p.text for p in d.paragraphs]
    for t in d.tables:
        for r in t.rows:
            parts.append(" | ".join(c.text for c in r.cells))
    return "\n".join(parts)


def _pptx_text(raw: bytes) -> str:
    from pptx import Presentation
    out = []
    for s in Presentation(io.BytesIO(raw)).slides:
        for sh in s.shapes:
            if sh.has_text_frame:
                out.append(sh.text_frame.text)
            if getattr(sh, "has_table", False) and sh.has_table:
                for r in sh.table.rows:
                    out.append(" | ".join(c.text for c in r.cells))
    return "\n".join(out)


def _spec(**k):
    d = {"kind": "report", "title": "月度销售分析", "format": "both", "summary": "整体上升",
         "sections": [{"heading": "各产品", "text": "维C 卖得最好", "table": "汇总", "chart": "柱状"}]}
    d.update(k)
    return json.dumps(d, ensure_ascii=False).encode()


def test_生成器_docx与pptx_表格图片文字都在_带核对提醒():
    t = {"columns": ["产品", "数量", "金额"], "rows": [["维C", 3, 117.0], ["钙片", 5, None]]}
    spec = {"title": "报告", "summary": "摘要", "sections": [{"heading": "一", "text": "第一段\n第二段", "table": "t",
                                                               "chart": "c"}, {"heading": "二", "text": "", "table": "缺",
                                                                               "chart": ""}]}
    d = gen.build_docx(spec, {"t": t}, {"c": _png()}, ["受管制品类的价格与金额依规不显示。"])
    txt = _docx_text(d)
    assert "报告" in txt and "第二段" in txt and "维C | 3 | 117" in txt and "这张表这次没有出成" in txt
    assert "AI 同事可能会出错" in txt and "依规不显示" in txt
    import docx
    assert len(docx.Document(io.BytesIO(d)).inline_shapes) == 1
    p = gen.build_pptx(spec, {"t": t}, {"c": _png()}, [])
    pt = _pptx_text(p)
    assert "报告" in pt and "第一段" in pt and "AI 同事可能会出错" in pt


def test_生成器_表格只放前50行12列_注明看附件():
    t = {"columns": [f"c{i}" for i in range(20)], "rows": [[i] * 20 for i in range(80)]}
    txt = _docx_text(gen.build_docx({"title": "x", "sections": [{"table": "t"}]}, {"t": t}, {}, []))
    assert "前 50 行、前 12 列" in txt and "c12" not in txt


def test_价格红线_报告文字抹价_受管制行金额为空_写明不含(monkeypatch):
    gt, info = g.guard_table({"columns": ["产品", "数量", "金额"], "rows": [["管制品A", 3, 384.0], ["维C", 5, 195.0]],
                              "fmt": "xlsx"}, NAMES)
    rep = asyncio.run(co.build_reports(USER, "dash:1:7:main", [("报告.report.json", _spec(
        summary="管制品A 单价 128 元，合计 384 元", sections=[{"heading": "汇总", "text": "管制品A 卖了 384 元", "table": "汇总"}]))],
        {"汇总": gt}, {}, NAMES, True, info["cells_hidden"]))
    names = [f[0] for f in rep["files"]]
    assert names == ["报告.docx", "报告.pptx"]
    for fn, raw, _mime in rep["files"]:
        txt = _docx_text(raw) if fn.endswith(".docx") else _pptx_text(raw)
        assert "128" not in txt and "384" not in txt, fn
        assert "195" in txt and "涉及受管制 / 敏感品类" in txt


def test_报告_引用没出成的图_注明_最多两份_开关关了不出(monkeypatch):
    monkeypatch.setattr(co, "report_on", lambda eid: True)
    bad = asyncio.run(co.build_reports(USER, "c", [("r.report.json", b"{}")], {}, {}, NAMES, False, 0))
    assert bad["withheld"] == [{"name": "r.report.json", "why": "bad_report"}] and bad["files"] == []
    rep = asyncio.run(co.build_reports(USER, "c", [(f"r{i}.report.json", _spec(format="docx")) for i in range(3)],
                                       {}, {}, NAMES, False, 0))
    assert [f[0] for f in rep["files"]] == ["r0.docx", "r1.docx"] and any("最多出 2 份" in n for n in rep["notes"])
    assert any("没出成" in n for n in rep["notes"])
    monkeypatch.setattr(co, "report_on", lambda eid: False)
    rep = asyncio.run(co.build_reports(USER, "c", [("r.report.json", _spec())], {}, {}, NAMES, False, 0))
    assert rep["files"] == [] and any("关了" in n for n in rep["notes"])


def test_主流程_表格加图表加报告_报告作为附件(pipeline, monkeypatch):
    monkeypatch.setattr(co, "report_on", lambda eid: True)
    tb = _table_bytes(["产品", "数量"], [["维C", 3]])
    spec = json.dumps({"kind": "chart", "type": "bar", "title": "x", "x": ["维C"],
                       "series": [{"name": "数量", "unit": "件", "values": [3]}]}, ensure_ascii=False).encode()
    rp = _spec(format="docx")
    pipeline["result"] = _res("ok", [({"name": "汇总.table.json", "kind": "table", "size": len(tb)}, tb),
                                     ({"name": "柱状.chart.json", "kind": "chart", "size": len(spec)}, spec),
                                     ({"name": "报告.report.json", "kind": "report", "size": len(rp)}, rp)])
    png = _png_with_text_chunk()
    pipeline["render"] = [({"name": "柱状.png", "kind": "png", "size": len(png)}, png)]
    out = asyncio.run(ca.run_compute(ca._Body(chat_id="dash:1:7:main", agent="cockpit", code="import lucia\nprint(1)",
                                              purpose="出报告")))
    names = [f["name"] for f in out["files"]]
    assert names == ["汇总.xlsx", "柱状.png", "报告.docx"]
    f = out["files"][-1]
    assert f["mime"].endswith("wordprocessingml.document") and f["kind"] == "report"
    raw = base64.b64decode(f["b64"])
    import docx
    assert len(docx.Document(io.BytesIO(raw)).inline_shapes) == 1 and "维C | 3" in _docx_text(raw)


def test_描述与开关():
    from poc_pharma import sys_actions_api as sa
    from poc_pharma.shared import compute_tool as ct
    from poc_pharma.shared import runtime_flags as rf
    assert "lucia.save_report" in ct.COMPUTE_SCHEMA["description"]
    assert co.FLAG_REPORT in rf.TOGGLEABLE and co.FLAG_REPORT in rf._DEFAULT_ON
    assert sa.FLAG_NAMES["计算出报告"] == co.FLAG_REPORT
    assert "claude" not in gen.FOOT.lower() and "AI 同事可能会出错" in gen.FOOT
