"""深度研究报告 Word 生成器（深度研究 2.0）。

把一次深度研究的结果（问题 + 综合答案 + 来源清单）排成一份可以拿去开会的 Word 报告。
纯排版转换层：不改内容、不加数字——答案进来前已过价格红线(filter_rx_price)+数字落地核对，
这里只负责好看。生成到内存(BytesIO)，不落盘（无清理负担）。
"""
from __future__ import annotations

import re
from datetime import datetime
from io import BytesIO

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt, RGBColor

_INK = RGBColor(0x33, 0x33, 0x33)
_MUTE = RGBColor(0x88, 0x88, 0x88)
_MD_BOLD = re.compile(r"\*\*(.+?)\*\*")


def _add_body_line(doc: Document, line: str) -> None:
    """一行答案 → 段落。认最常见的轻量 markdown（#标题/− 列表/**粗体**），其余按原样。"""
    s = line.rstrip()
    if not s.strip():
        return
    if s.startswith("### "):
        doc.add_heading(s[4:].strip(), level=3)
        return
    if s.startswith("## "):
        doc.add_heading(s[3:].strip(), level=2)
        return
    if s.startswith("# "):
        doc.add_heading(s[2:].strip(), level=1)
        return
    style = None
    if s.lstrip().startswith(("- ", "• ", "* ")):
        s = s.lstrip()[2:]
        style = "List Bullet"
    p = doc.add_paragraph(style=style)
    # **粗体** 切段：奇数段落是粗体内容
    pieces = _MD_BOLD.split(s)
    for i, piece in enumerate(pieces):
        if not piece:
            continue
        run = p.add_run(piece)
        run.bold = i % 2 == 1
        run.font.color.rgb = _INK


# ── 英文 / 马来语版：版式与中文版同一套，固定字样换语种；研究答案 / 来源是内容本身，原样排。
_R_TEXT: dict[str, dict[str, str]] = {
    "en": {"title": "Research Report", "untitled": "(Untitled research)", "meta": "{d} · AI deep research",
           "findings": "Findings", "empty": "(This research produced no content)", "sources": "Sources",
           "web": "Web source "},
    "ms": {"title": "Laporan Penyelidikan", "untitled": "(Penyelidikan tanpa tajuk)",
           "meta": "{d} · Penyelidikan mendalam AI", "findings": "Dapatan", "empty": "(Penyelidikan ini tidak menghasilkan kandungan)",
           "sources": "Sumber Rujukan", "web": "Sumber web "},
}
_SRC_TAILS = ("📚 来源", "📚 Sources", "📚 Sumber")   # 深度研究在答案末尾附的来源清单（单独成节·正文不重复）
_WEB_PREFIX = "网络来源 "                            # deep_research 给联网来源加的前缀


def _build_latin(query: str, answer: str, sources: list[str], lang: str) -> bytes:
    from poc_pharma.generators.contract_drafter import latin_docx_font
    tx = _R_TEXT[lang]
    doc = Document()
    latin_docx_font(doc)                     # 拉丁字 Arial·东亚字 Microsoft YaHei（与英马合同同一对）
    title = doc.add_heading(tx["title"], level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    sub = doc.add_paragraph()
    sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = sub.add_run((query or "").strip() or tx["untitled"])
    r.font.size = Pt(13)
    r.bold = True
    meta = doc.add_paragraph()
    meta.alignment = WD_ALIGN_PARAGRAPH.CENTER
    mr = meta.add_run(tx["meta"].format(d=datetime.now().strftime("%Y-%m-%d")))
    mr.font.size = Pt(9)
    mr.font.color.rgb = _MUTE
    doc.add_heading(tx["findings"], level=1)
    body = (answer or "").strip() or tx["empty"]
    for tail in _SRC_TAILS:
        if tail in body:
            body = body.split(tail)[0].rstrip()
    for line in body.splitlines():
        _add_body_line(doc, line)
    if sources:
        doc.add_heading(tx["sources"], level=1)
        for s in sources:
            s = str(s)
            if s.startswith(_WEB_PREFIX):
                s = tx["web"] + s[len(_WEB_PREFIX):]
            doc.add_paragraph(style="List Number").add_run(s)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def report_lang(query: str, answer: str) -> str:
    """导出用哪种语言：研究问题判得出 → 它；判不出 → 研究答案（用户看到的那份）的语种；都判不出 → 中文。
    （导出接口不在对话轮次里，读不到本轮语种·判定口径同 doc_lang.detect：含汉字 = 中文。）"""
    from poc_pharma.shared import doc_lang
    return doc_lang.detect(query) or doc_lang.detect(answer) or "zh"


def build_research_docx(query: str, answer: str, sources: list[str], lang: str = "zh") -> bytes:
    """研究结果 → Word 字节流。空答案也出结构完整的报告（不崩）。lang：en / ms（E8-4）；其余 = 中文原来那段。"""
    from poc_pharma.shared.doc_lang import norm as _norm_lang
    _lang = _norm_lang(lang)
    if _lang != "zh":
        return _build_latin(query, answer, sources, _lang)
    doc = Document()
    style = doc.styles["Normal"]
    style.font.name = "Microsoft YaHei"
    style.font.size = Pt(11)

    title = doc.add_heading("研究报告", level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    sub = doc.add_paragraph()
    sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = sub.add_run((query or "").strip() or "（未命名研究）")
    r.font.size = Pt(13)
    r.bold = True
    meta = doc.add_paragraph()
    meta.alignment = WD_ALIGN_PARAGRAPH.CENTER
    mr = meta.add_run(datetime.now().strftime("%Y-%m-%d") + " · AI 深度研究")
    mr.font.size = Pt(9)
    mr.font.color.rgb = _MUTE

    doc.add_heading("研究结论", level=1)
    body = (answer or "").strip() or "（本次研究没有得到内容）"
    # 答案里如带「📚 来源」尾巴，正文只排到它之前（来源单独成节，不重复）
    if "📚 来源" in body:
        body = body.split("📚 来源")[0].rstrip()
    for line in body.splitlines():
        _add_body_line(doc, line)

    if sources:
        doc.add_heading("引用来源", level=1)
        for s in sources:
            doc.add_paragraph(style="List Number").add_run(str(s))

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()
