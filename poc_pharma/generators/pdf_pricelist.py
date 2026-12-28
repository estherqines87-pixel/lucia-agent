"""价目表 PDF 生成器（价格补充 #31）——与报价单 pdf_quotation 同款 reportlab 技术。

分工：数据由调用方（agents/sales/capabilities/price_list_gen）**已过价格红线**——受管制品类一律不进
items、出厂价一律不进 items；本文件只负责排版，不查库、不判定、不碰任何价格逻辑。
页脚每页都有：生成日期 + 「价格以系统为准」+ 页码。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from poc_pharma.generators.pdf_quotation import CHINESE_FONT, LATIN_BOLD, LATIN_FONT, mixed
from poc_pharma.shared.money import fmt

# ── 英文 / 马来语版────────────────────────────────────────────────────────────
_P_TEXT: dict[str, dict[str, str]] = {
    "en": {
        "title": "{company} Price List ({tier})", "generated": "Generated on:", "tier": "Price tier:",
        "customer": "Customer:", "no": "No.", "product": "Product", "spec": "Spec", "price": "Unit price",
        "from": "Effective from", "note": "Notes", "empty": "(No products on sale to list)",
        "count": "{n} item(s) in total. Prices are as per our system.",
        "footer": ("Generated on {d} · Prices are as per our system; if prices change, the system price on that day "
                   "applies · Page {p}"),
        "promo": "Promo until {d}", "agreed": "Agreed price", "agreed_until": "Agreed price · until {d}",
    },
    "ms": {
        "title": "Senarai Harga {company} ({tier})", "generated": "Tarikh dijana:", "tier": "Tahap harga:",
        "customer": "Pelanggan:", "no": "No.", "product": "Produk", "spec": "Spesifikasi", "price": "Harga seunit",
        "from": "Berkuat kuasa", "note": "Catatan", "empty": "(Tiada produk yang sedang dijual untuk disenaraikan)",
        "count": "Sejumlah {n} item. Harga adalah mengikut sistem kami.",
        "footer": ("Dijana pada {d} · Harga adalah mengikut sistem kami; jika harga berubah, harga sistem pada hari "
                   "tersebut terpakai · Halaman {p}"),
        "promo": "Promosi hingga {d}", "agreed": "Harga perjanjian", "agreed_until": "Harga perjanjian · hingga {d}",
    },
}
_NOTE_PROMO = re.compile(r"^活动至\s*(.+)$")
_NOTE_AGREED_UNTIL = re.compile(r"^协议价·至\s*(.+)$")


def _note_latin(note: str, tx: dict[str, str]) -> str:
    """price_list_gen.collect_items 写的备注（活动至 X / 协议价 / 协议价·至 X）按语种；认不出原样。"""
    s = str(note or "").strip()
    if s == "协议价":
        return tx["agreed"]
    m = _NOTE_AGREED_UNTIL.match(s)
    if m:
        return tx["agreed_until"].format(d=m.group(1).strip())
    m = _NOTE_PROMO.match(s)
    if m:
        return tx["promo"].format(d=m.group(1).strip())
    return s


def _generate_latin(data: dict[str, Any], output_path: Path, lang: str) -> Path:
    """英文 / 马来语价目表：版式与中文版同一套，文字全换（数据由调用方已过价格红线·本函数只排版）。"""
    tx = _P_TEXT[lang]
    doc = SimpleDocTemplate(str(output_path), pagesize=A4,
                            topMargin=2 * cm, bottomMargin=2.2 * cm, leftMargin=2 * cm, rightMargin=2 * cm)
    styles = getSampleStyleSheet()
    body = ParagraphStyle("PLatin", parent=styles["Normal"], fontName=LATIN_FONT, fontSize=9, leading=11)
    info_style = ParagraphStyle("PLatinInfo", parent=body, fontSize=10, leading=13)
    head = ParagraphStyle("PLatinHead", parent=body, fontName=LATIN_BOLD, textColor=colors.white, alignment=1)
    right = ParagraphStyle("PLatinRight", parent=body, alignment=2)
    title_style = ParagraphStyle("PLatinTitle", parent=styles["Title"], fontName=LATIN_BOLD, fontSize=18,
                                 leading=22, alignment=1)
    generated_on = str(data.get("generated_on") or "")

    def _footer(canvas: Any, _doc: Any) -> None:
        canvas.saveState()
        canvas.setFont(LATIN_FONT, 8)
        canvas.setFillColor(colors.grey)
        canvas.drawCentredString(A4[0] / 2, 1.2 * cm, tx["footer"].format(d=generated_on, p=_doc.page))
        canvas.restoreState()

    tier = str(data.get("tier_label") or "")
    story: list[Any] = [
        Paragraph(mixed(tx["title"].format(company=data.get("company_name", ""), tier=tier), LATIN_BOLD), title_style),
        Spacer(1, 0.4 * cm),
    ]
    info = [(tx["generated"], generated_on), (tx["tier"], tier)]
    if data.get("customer_name"):
        info.append((tx["customer"], str(data["customer_name"])))
    info_table = Table([[Paragraph(mixed(a), info_style), Paragraph(mixed(b), info_style)] for a, b in info],
                       colWidths=[3.6 * cm, 13.4 * cm])
    info_table.setStyle(TableStyle([("BOTTOMPADDING", (0, 0), (-1, -1), 3), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story += [info_table, Spacer(1, 0.4 * cm)]

    rows: list[list[Any]] = [[Paragraph(mixed(h, LATIN_BOLD), head) for h in (
        tx["no"], tx["product"], tx["spec"], tx["price"], tx["from"], tx["note"])]]
    for idx, it in enumerate(data.get("items", []), 1):
        rows.append([
            Paragraph(str(idx), body),
            Paragraph(mixed(it.get("product_name", "")), body),
            Paragraph(mixed(it.get("spec", "") or ""), body),
            Paragraph(mixed(fmt(it.get("price"))), right),
            Paragraph(mixed(it.get("effective_from", "") or ""), right),
            Paragraph(mixed(_note_latin(str(it.get("note", "") or ""), tx)), body),
        ])
    if len(rows) == 1:
        rows.append(["", Paragraph(mixed(tx["empty"]), body), "", "", "", ""])
    table = Table(rows, colWidths=[1.0 * cm, 5.6 * cm, 2.8 * cm, 2.6 * cm, 2.4 * cm, 2.6 * cm], repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#4F81BD")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F2F2F2")]),
    ]))
    story += [table, Spacer(1, 0.6 * cm),
              Paragraph(mixed(tx["count"].format(n=len(data.get("items", [])))),
                        ParagraphStyle("PLatinNote", parent=body, fontSize=8, textColor=colors.grey))]
    # 临时破例同样不印（P11＝B）
    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)
    return output_path


def generate_price_list_pdf(data: dict[str, Any], output_path: Path) -> Path:
    """生成价目表 PDF。

    data:
        - company_name: 企业名（抬头）
        - tier_label: 档位名（批发价/零售价/会员价）
        - customer_name: 给某客户出的单时带（可空）
        - generated_on: 生成日期 'YYYY-MM-DD'
        - items: [{"product_name", "spec", "price", "effective_from", "note"}]（price 为数字）
        - lang: 可选 en / ms；没有 / 认不出 / zh = 下面原来那段中文版（逐字节不变）
    """
    from poc_pharma.shared.doc_lang import norm as _norm_lang
    _lang = _norm_lang(data.get("lang"))
    if _lang != "zh":
        return _generate_latin(data, output_path, _lang)
    doc = SimpleDocTemplate(
        str(output_path), pagesize=A4,
        topMargin=2 * cm, bottomMargin=2.2 * cm, leftMargin=2 * cm, rightMargin=2 * cm,
    )
    styles = getSampleStyleSheet()
    cn = ParagraphStyle("Chinese", parent=styles["Normal"], fontName=CHINESE_FONT, fontSize=9)
    title_style = ParagraphStyle("ChineseTitle", parent=styles["Title"], fontName=CHINESE_FONT,
                                 fontSize=18, alignment=1)
    generated_on = str(data.get("generated_on") or "")

    def _footer(canvas: Any, _doc: Any) -> None:
        canvas.saveState()
        canvas.setFont(CHINESE_FONT, 8)
        canvas.setFillColor(colors.grey)
        canvas.drawCentredString(
            A4[0] / 2, 1.2 * cm,
            f"生成日期 {generated_on} · 价格以系统为准，如有变动以系统当日价格为准 · 第 {_doc.page} 页")
        canvas.restoreState()

    story: list[Any] = []
    story.append(Paragraph(f"{data.get('company_name', '')} 价目表（{data.get('tier_label', '')}）",
                           title_style))
    story.append(Spacer(1, 0.4 * cm))
    info = [["生成日期:", generated_on], ["价格档位:", str(data.get("tier_label") or "")]]
    if data.get("customer_name"):
        info.append(["客户:", str(data["customer_name"])])
    info_table = Table(info, colWidths=[3 * cm, 12 * cm])
    info_table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), CHINESE_FONT),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(info_table)
    story.append(Spacer(1, 0.4 * cm))

    rows: list[list[Any]] = [["序号", "品名", "规格", "单价", "生效日", "备注"]]
    for idx, it in enumerate(data.get("items", []), 1):
        rows.append([
            str(idx),
            Paragraph(str(it.get("product_name", "")), cn),
            Paragraph(str(it.get("spec", "") or ""), cn),
            fmt(it.get("price")),
            str(it.get("effective_from", "") or ""),
            Paragraph(str(it.get("note", "") or ""), cn),
        ])
    if len(rows) == 1:
        rows.append(["", Paragraph("（暂无可列的在售产品）", cn), "", "", "", ""])
    table = Table(rows, colWidths=[1.2 * cm, 6 * cm, 3 * cm, 2.6 * cm, 2.4 * cm, 2.6 * cm],
                  repeatRows=1)
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), CHINESE_FONT),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#4F81BD")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("ALIGN", (0, 0), (-1, 0), "CENTER"),
        ("ALIGN", (3, 1), (4, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F2F2F2")]),
    ]))
    story.append(table)
    story.append(Spacer(1, 0.6 * cm))
    story.append(Paragraph(
        f"共 {len(data.get('items', []))} 项。价格以系统为准。",
        ParagraphStyle("Note", parent=cn, fontSize=8, textColor=colors.grey)))
    # （P11＝B）：临时破例不印在给客户的单据上——这里不再读 temp_note（传了也不印）
    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)
    return output_path
