"""带图表的计算报告：Word / PPT 成品由这里出——受信代码，不在计算沙箱里。

沙箱只交报告规格（lucia.save_report：标题 / 摘要 / 各节的文字、引用哪张表、哪张图）；表格用 main 检查过的那份
（受管制品类的价格与金额已置空）、图用受信渲染器出过并从像素重建过的那张；文字在调用方已过抹价与注入中和。
这里只负责排版，不做任何判断；一份报告的表格最多放 50 行 × 12 列（完整数据看附件表格）。
"""

# mypy: disable-error-code="no-untyped-call"

from __future__ import annotations

import io
from typing import Any

TABLE_ROWS = 50
TABLE_COLS = 12
PPT_ROWS = 12
PPT_COLS = 8
FOOT = "本报告由 AI 同事根据计算结果生成，数字以附件表格为准；AI 同事可能会出错，重要信息请核对。"


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:,.2f}".rstrip("0").rstrip(".") if abs(v) < 1e15 else str(v)
    return str(v)[:200]


def build_docx(spec: dict[str, Any], tables: dict[str, dict[str, Any]], images: dict[str, bytes],
               notes: list[str]) -> bytes:
    """spec = {title, summary, sections:[{heading, text, table, chart}]}（文字已清洗）。"""
    import docx
    from docx.shared import Cm, Pt
    d = docx.Document()
    st = d.styles["Normal"]
    st.font.name = "Microsoft YaHei"
    st.font.size = Pt(10.5)
    d.core_properties.author = ""
    d.core_properties.comments = ""
    d.add_heading(str(spec.get("title") or "计算报告"), level=0)
    if spec.get("summary"):
        d.add_paragraph(str(spec["summary"]))
    for sec in spec.get("sections") or []:
        if sec.get("heading"):
            d.add_heading(str(sec["heading"]), level=1)
        for para in str(sec.get("text") or "").split("\n"):
            if para.strip():
                d.add_paragraph(para.strip())
        t = tables.get(str(sec.get("table") or ""))
        if t:
            cols = list(t.get("columns") or [])[:TABLE_COLS]
            rows = [list(r)[:TABLE_COLS] for r in (t.get("rows") or [])[:TABLE_ROWS]]
            width = max([len(cols)] + [len(r) for r in rows] + [1])
            tb = d.add_table(rows=1 + len(rows), cols=width)
            tb.style = "Light Grid Accent 1"
            for j in range(width):
                tb.cell(0, j).text = str(cols[j]) if j < len(cols) else ""
            for i, r in enumerate(rows, start=1):
                for j in range(width):
                    tb.cell(i, j).text = _cell(r[j]) if j < len(r) else ""
            if len(t.get("rows") or []) > TABLE_ROWS or len(t.get("columns") or []) > TABLE_COLS:
                d.add_paragraph(f"（这里只列前 {TABLE_ROWS} 行、前 {TABLE_COLS} 列，完整数据见附件表格）")
        elif sec.get("table"):
            d.add_paragraph("（这张表这次没有出成，见对话里的说明）")
        img = images.get(str(sec.get("chart") or ""))
        if img:
            d.add_picture(io.BytesIO(img), width=Cm(16))
        elif sec.get("chart"):
            d.add_paragraph("（这张图这次没有出成，见对话里的说明）")
    d.add_paragraph()
    for n in notes:
        d.add_paragraph(n)
    d.add_paragraph(FOOT)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def build_pptx(spec: dict[str, Any], tables: dict[str, dict[str, Any]], images: dict[str, bytes],
               notes: list[str]) -> bytes:
    from pptx import Presentation
    from pptx.util import Inches, Pt
    prs = Presentation()
    prs.core_properties.author = ""
    s0 = prs.slides.add_slide(prs.slide_layouts[0])
    s0.shapes.title.text = str(spec.get("title") or "计算报告")
    if len(s0.placeholders) > 1:
        s0.placeholders[1].text = str(spec.get("summary") or "")[:300]
    for sec in spec.get("sections") or []:
        slide = prs.slides.add_slide(prs.slide_layouts[5])      # 只有标题的版式
        slide.shapes.title.text = str(sec.get("heading") or "")[:80]
        top = Inches(1.4)
        text = str(sec.get("text") or "").strip()
        if text:
            box = slide.shapes.add_textbox(Inches(0.5), top, Inches(9), Inches(1.2))
            tf = box.text_frame
            tf.word_wrap = True
            first = True
            for line in text.split("\n")[:6]:
                p = tf.paragraphs[0] if first else tf.add_paragraph()
                p.text = line.strip()[:200]
                p.font.size = Pt(14)
                first = False
            top = Inches(2.7)
        img = images.get(str(sec.get("chart") or ""))
        t = tables.get(str(sec.get("table") or ""))
        if img:
            slide.shapes.add_picture(io.BytesIO(img), Inches(1), top, height=Inches(4.3) if text else Inches(5.4))
        elif t:
            cols = list(t.get("columns") or [])[:PPT_COLS]
            rows = [list(r)[:PPT_COLS] for r in (t.get("rows") or [])[:PPT_ROWS]]
            width = max([len(cols)] + [len(r) for r in rows] + [1])
            shape = slide.shapes.add_table(1 + len(rows), width, Inches(0.5), top, Inches(9), Inches(0.3) * (1 + len(rows)))
            tb = shape.table
            for j in range(width):
                tb.cell(0, j).text = str(cols[j]) if j < len(cols) else ""
            for i, r in enumerate(rows, start=1):
                for j in range(width):
                    tb.cell(i, j).text = _cell(r[j]) if j < len(r) else ""
            for row in tb.rows:
                for c in row.cells:
                    for p in c.text_frame.paragraphs:
                        p.font.size = Pt(10)
    last = prs.slides.add_slide(prs.slide_layouts[5])
    last.shapes.title.text = "说明"
    box = last.shapes.add_textbox(Inches(0.5), Inches(1.4), Inches(9), Inches(4))
    tf = box.text_frame
    tf.word_wrap = True
    for i, line in enumerate([*notes, FOOT]):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.text = line
        p.font.size = Pt(12)
    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue()
