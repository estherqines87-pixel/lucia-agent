"""报价单 PDF 生成器

Phase 4-B Step 2
业界标准 ToB 报价单生成（含企业 Logo / 客户信息 / 产品明细 / 总价）

使用 reportlab（业界 Python PDF 标准库）
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from poc_pharma.shared import money

# 中文字体配置（系统自带 DejaVu 不支持中文，用 ReportLab 自带 STSong-Light）
try:
    from reportlab.pdfbase.cidfonts import UnicodeCIDFont
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    CHINESE_FONT = "STSong-Light"
except Exception:
    CHINESE_FONT = "Helvetica"


def _esc(t: str) -> str:
    return t.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ── 英文 / 马来语版：拉丁字体 Helvetica，客户名 / 品名 / 单位里的汉字等回落到中文字体（不出方块）──────
LATIN_FONT = "Helvetica"
LATIN_BOLD = "Helvetica-Bold"


def _latin_ok(ch: str) -> bool:
    """Helvetica（WinAnsi 编码）画得出的字：cp1252 能编码的都算；其余（汉字等）交中文字体。"""
    try:
        ch.encode("cp1252")
        return True
    except UnicodeEncodeError:
        return False


def mixed(text: Any, font: str = LATIN_FONT) -> str:
    """Paragraph 标记：拉丁字用段落字体，画不出的连续一段包进中文字体（CHINESE_FONT 没注册上时原样）。已转义。
    font 只是调用方标明这一段用的拉丁字体（粗体段也一样回落中文字体）。"""
    s = str(text if text is not None else "")
    if CHINESE_FONT == "Helvetica":
        return _esc(s).replace("\n", "<br/>")
    out: list[str] = []
    buf: list[str] = []

    def _flush() -> None:
        if buf:
            out.append(f'<font name="{CHINESE_FONT}">{_esc("".join(buf))}</font>')
            buf.clear()

    for ch in s:
        if ch == "\n":
            _flush()
            out.append("<br/>")
        elif _latin_ok(ch):
            _flush()
            out.append(_esc(ch))
        else:
            buf.append(ch)
    _flush()
    return "".join(out)


_Q_LABELS: dict[str, dict[str, str]] = {
    "en": {
        "title": "{company} Product Quotation",
        "customer": "Customer:", "tier": "Customer tier:", "date": "Quotation date:",
        "valid": "Valid until:", "sales": "Salesperson:", "valid_default": "Within 30 days",
        "new_customer": "New customer",
        "no": "No.", "product": "Product", "spec": "Spec", "qty": "Qty",
        "unit_price": "Unit price ({sym})", "subtotal": "Subtotal ({sym})",
        "total": "Total amount: {amount}",
        "orig_total": "Original total: {amount}",
        "discount": "Special discount ({pct}%): -{amount}",
        "total_after": "Total after discount: {amount}",
        "footer": ("This quotation was generated automatically by the AI sales assistant of {company}"
                   " | For any questions, please contact your salesperson"),
    },
    "ms": {
        "title": "Sebut Harga Produk {company}",
        "customer": "Pelanggan:", "tier": "Tahap pelanggan:", "date": "Tarikh sebut harga:",
        "valid": "Sah sehingga:", "sales": "Jurujual:", "valid_default": "Dalam tempoh 30 hari",
        "new_customer": "Pelanggan baharu",
        "no": "No.", "product": "Produk", "spec": "Spesifikasi", "qty": "Kuantiti",
        "unit_price": "Harga seunit ({sym})", "subtotal": "Jumlah kecil ({sym})",
        "total": "Jumlah keseluruhan: {amount}",
        "orig_total": "Jumlah asal: {amount}",
        "discount": "Diskaun khas ({pct}%): -{amount}",
        "total_after": "Jumlah selepas diskaun: {amount}",
        "footer": ("Sebut harga ini dijana secara automatik oleh pembantu jualan AI {company}"
                   " | Sila hubungi jurujual anda jika ada sebarang pertanyaan"),
    },
}
NEW_CUSTOMER_ZH = "新客户"   # quotation_gen 给新客户填的分级（中文版原样印·英马版换成上面那句）
# 本单特批折扣：合计处三行（原价合计 / 本单特批折扣 N% / 折后合计）；没有 special_discount 键 = 与改前逐字节一样
_DISC_ZH = {"orig_total": "原价合计: {amount}", "discount": "本单特批折扣 {pct}%: -{amount}", "total_after": "折后合计"}


def _special_discount(quotation_data: dict[str, Any]) -> dict[str, Any] | None:
    """报价单数据里的本单特批折扣（quotation_gen 放的 {pct, original_total, discount_amount, total}）；没有 / 形状不对 → None。"""
    d = quotation_data.get("special_discount")
    if not isinstance(d, dict):
        return None
    try:
        if float(d.get("pct") or 0) <= 0:
            return None
        float(d.get("original_total"))
        float(d.get("discount_amount"))
    except (TypeError, ValueError):
        return None
    return d


def _generate_latin(quotation_data: dict[str, Any], output_path: Path, lang: str) -> Path:
    """英文 / 马来语报价单：版式与中文版同一套（标题 / 客户信息 / 明细表 / 合计 / 税行 / 页脚），文字全换。
    没有「金额大写」（那一行只在中文 + 人民币时有·原逻辑）。"""
    from poc_pharma.shared import doc_lang

    tx = _Q_LABELS[lang]
    doc = SimpleDocTemplate(str(output_path), pagesize=A4, topMargin=2 * cm, bottomMargin=2 * cm,
                            leftMargin=2 * cm, rightMargin=2 * cm)
    styles = getSampleStyleSheet()
    body = ParagraphStyle("Latin", parent=styles["Normal"], fontName=LATIN_FONT, fontSize=10, leading=13)
    cell = ParagraphStyle("LatinCell", parent=body, fontSize=9, leading=11, alignment=1)
    cell_left = ParagraphStyle("LatinCellLeft", parent=cell, alignment=0)
    head = ParagraphStyle("LatinHead", parent=cell, fontName=LATIN_BOLD, textColor=colors.white)
    title_style = ParagraphStyle("LatinTitle", parent=styles["Title"], fontName=LATIN_BOLD, fontSize=18,
                                 leading=22, alignment=1)
    company = str(quotation_data.get("company_name", ""))
    story: list[Any] = []
    story.append(Paragraph(mixed(tx["title"].format(company=company), LATIN_BOLD), title_style))
    story.append(Spacer(1, 0.5 * cm))

    tier = str(quotation_data.get("customer_tier", "C"))
    if tier == NEW_CUSTOMER_ZH:
        tier = tx["new_customer"]
    today = datetime.now().strftime("%Y-%m-%d")
    rows = [
        (tx["customer"], quotation_data.get("customer_name", "")),
        (tx["tier"], tier),
        (tx["date"], today),
        (tx["valid"], quotation_data.get("valid_until") or tx["valid_default"]),
        (tx["sales"], quotation_data.get("sales_person", "")),
    ]
    info_table = Table([[Paragraph(mixed(a), body), Paragraph(mixed(b), body)] for a, b in rows],
                       colWidths=[4 * cm, 13 * cm])
    info_table.setStyle(TableStyle([("BOTTOMPADDING", (0, 0), (-1, -1), 4), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story.append(info_table)
    story.append(Spacer(1, 0.5 * cm))

    sym = money.symbol().strip()
    item_data: list[list[Any]] = [[Paragraph(mixed(h, LATIN_BOLD), head) for h in (
        tx["no"], tx["product"], tx["spec"], tx["qty"], tx["unit_price"].format(sym=sym), tx["subtotal"].format(sym=sym))]]
    for idx, item in enumerate(quotation_data.get("items", []), 1):
        unit = doc_lang.unit_label(item.get("unit"), lang)   # E8-2：「/件」→「/piece」·「/unit」（认不出原样）
        note = doc_lang.tier_note(item.get("tier_note"), lang)
        name = mixed(item.get("product_name", "")) + (f"<br/>({mixed(note)})" if note else "")
        try:
            price = f"{float(item.get('unit_price', 0)):,.2f}"
            subtotal = f"{float(item.get('total', 0)):,.2f}"
        except (TypeError, ValueError):
            price, subtotal = str(item.get("unit_price", "")), str(item.get("total", ""))
        item_data.append([
            Paragraph(str(idx), cell),
            Paragraph(name, cell_left),
            Paragraph(mixed(item.get("spec", "")), cell),
            Paragraph(mixed(item.get("qty", 0)), cell),
            Paragraph(mixed(price + (f"/{unit}" if unit else "")), cell),
            Paragraph(mixed(subtotal), cell),
        ])
    items_table = Table(item_data, colWidths=[1.0 * cm, 5.4 * cm, 2.8 * cm, 1.8 * cm, 2.8 * cm, 2.8 * cm],
                        repeatRows=1)
    items_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#4F81BD")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F2F2F2")]),
    ]))
    story.append(items_table)
    story.append(Spacer(1, 0.5 * cm))

    total = quotation_data.get("total_amount", 0)
    sd = _special_discount(quotation_data)
    total_label = tx["total"]
    if sd is not None:   # E7 本单特批折扣：原价合计 / 特批折扣 N% / 折后合计（没折扣 = 原来那一行）
        disc_style = ParagraphStyle("LatinDisc", parent=body, fontSize=11, leading=14, alignment=2)
        story.append(Paragraph(mixed(tx["orig_total"].format(amount=money.fmt(sd["original_total"]))), disc_style))
        story.append(Paragraph(mixed(tx["discount"].format(pct=f"{float(sd['pct']):g}",
                                                           amount=money.fmt(sd["discount_amount"]))), disc_style))
        total_label = tx["total_after"]
    story.append(Paragraph(mixed(total_label.format(amount=money.fmt(total)), LATIN_BOLD),
                           ParagraphStyle("LatinTotal", parent=body, fontName=LATIN_BOLD, fontSize=14,
                                          leading=18, alignment=2)))
    tax = quotation_data.get("tax") or {}
    tl = doc_lang.tax_label(tax, lang) if tax.get("label") else ""
    if tl:
        story.append(Paragraph(mixed(tl), ParagraphStyle("LatinTax", parent=body, fontSize=9, alignment=2)))
    story.append(Spacer(1, 1 * cm))
    story.append(Paragraph(
        mixed(tx["footer"].format(company=company)),
        ParagraphStyle("LatinFooter", parent=body, fontSize=8, leading=10, textColor=colors.grey, alignment=1)))
    # 临时破例同样不印（P11＝B）
    doc.build(story)
    return output_path


def generate_quotation_pdf(
    quotation_data: dict[str, Any],
    output_path: Path,
) -> Path:
    """生成报价单 PDF

    Args:
        quotation_data: 报价单数据 dict，含:
            - company_name: 企业名
            - customer_name: 客户名
            - customer_tier: 客户分级
            - items: [{"product_name", "spec", "qty", "unit_price", "total"}]
            - total_amount: 总金额
            - valid_until: 有效期
            - sales_person: 销售员
            - lang: 可选 en / ms；没有 / 认不出 / zh = 下面原来那段中文版（逐字节不变）output_path: PDF 输出路径

    Returns:
        生成的 PDF 路径
    """
    from poc_pharma.shared.doc_lang import norm as _norm_lang
    _lang = _norm_lang(quotation_data.get("lang"))
    if _lang != "zh":
        return _generate_latin(quotation_data, output_path, _lang)
    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=A4,
        topMargin=2 * cm,
        bottomMargin=2 * cm,
        leftMargin=2 * cm,
        rightMargin=2 * cm,
    )

    styles = getSampleStyleSheet()
    cn_style = ParagraphStyle(
        "Chinese",
        parent=styles["Normal"],
        fontName=CHINESE_FONT,
        fontSize=10,
    )
    title_style = ParagraphStyle(
        "ChineseTitle",
        parent=styles["Title"],
        fontName=CHINESE_FONT,
        fontSize=18,
        alignment=1,  # center
    )

    story: list[Any] = []

    # 标题
    story.append(Paragraph(f"{quotation_data['company_name']} 产品报价单", title_style))
    story.append(Spacer(1, 0.5 * cm))

    # 客户信息
    today = datetime.now().strftime("%Y-%m-%d")
    info_data = [
        ["客户名称:", quotation_data.get("customer_name", "")],
        ["客户分级:", quotation_data.get("customer_tier", "C")],
        ["报价日期:", today],
        ["有效期至:", quotation_data.get("valid_until", "30 天内")],
        ["销售员:", quotation_data.get("sales_person", "")],
    ]
    info_table = Table(info_data, colWidths=[3 * cm, 12 * cm])
    info_table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), CHINESE_FONT),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(info_table)
    story.append(Spacer(1, 0.5 * cm))

    # 产品明细表头 + 数据（币种符号走 money·默认 ¥ 与原来逐字一样；#18 单价带「/盒」·#15 行注阶梯）
    sym = money.symbol().strip()
    item_data: list[list[Any]] = [["序号", "产品名称", "规格", "数量", f"单价({sym})", f"小计({sym})"]]
    for idx, item in enumerate(quotation_data.get("items", []), 1):
        unit = str(item.get("unit") or "").strip()
        tier_note = str(item.get("tier_note") or "").strip()
        name = str(item.get("product_name", "")) + (f"\n（{tier_note}）" if tier_note else "")
        item_data.append([
            str(idx),
            name,
            item.get("spec", ""),
            str(item.get("qty", 0)),
            f"{item.get('unit_price', 0):.2f}" + (f"/{unit}" if unit else ""),
            f"{item.get('total', 0):.2f}",
        ])

    items_table = Table(item_data, colWidths=[1.2 * cm, 5 * cm, 3 * cm, 2 * cm, 2.5 * cm, 2.5 * cm])
    items_table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, -1), CHINESE_FONT),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#4F81BD")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F2F2F2")]),
    ]))
    story.append(items_table)
    story.append(Spacer(1, 0.5 * cm))

    # 总金额
    total = quotation_data.get("total_amount", 0)
    total_label = "合计金额"
    sd = _special_discount(quotation_data)
    if sd is not None:   # E7 本单特批折扣：原价合计 / 本单特批折扣 N% / 折后合计（没折扣 = 原来那一行·逐字节不变）
        disc_style = ParagraphStyle("Disc", parent=cn_style, fontSize=11, alignment=2)
        story.append(Paragraph(_DISC_ZH["orig_total"].format(amount=money.fmt(sd["original_total"])), disc_style))
        story.append(Paragraph(_DISC_ZH["discount"].format(pct=f"{float(sd['pct']):g}",
                                                           amount=money.fmt(sd["discount_amount"])), disc_style))
        total_label = _DISC_ZH["total_after"]
    total_p = Paragraph(
        f"<b>{total_label}: {money.fmt(total)}</b>",
        ParagraphStyle("Total", parent=cn_style, fontSize=14, alignment=2),
    )
    story.append(total_p)
    # 人民币报价单合计下面多一行金额大写（开关 FF_AMOUNT_IN_WORDS·关了 / 外币 = 与原来一字不差）
    from poc_pharma.shared import cn_amount
    _up = cn_amount.upper_line(total)
    if _up:
        story.append(Paragraph(_up, ParagraphStyle("TotalUpper", parent=cn_style, fontSize=10, alignment=2)))
    # #17 含税/不含税：只有调用方给了 tax（税率>0）才多这一行；没给=文档与原来一字不差
    tax = quotation_data.get("tax") or {}
    if tax.get("label"):
        story.append(Paragraph(str(tax["label"]),
                               ParagraphStyle("Tax", parent=cn_style, fontSize=9, alignment=2)))
    story.append(Spacer(1, 1 * cm))

    # 页脚
    footer = Paragraph(
        f"本报价单由 {quotation_data['company_name']} AI 销售助理自动生成 | 如有疑问请联系销售员",
        ParagraphStyle("Footer", parent=cn_style, fontSize=8, textColor=colors.grey, alignment=1),
    )
    story.append(footer)
    # （P11＝B）：临时破例不印在给客户的单据上——这里不再读 temp_note（传了也不印·锁 test_d4_ui_small）

    doc.build(story)
    return output_path


if __name__ == "__main__":
    # Demo: 生成示例报价单
    demo_data = {
        "company_name": "演示集团",
        "customer_name": "示例客户单位",
        "customer_tier": "A",
        "valid_until": "2026-06-30",
        "sales_person": "张销售",
        "items": [
            {"product_name": "演示产品A", "spec": "标准装*24", "qty": 100, "unit_price": 18.50, "total": 1850.00},
            {"product_name": "演示产品B", "spec": "标准装*30", "qty": 50, "unit_price": 32.00, "total": 1600.00},
            {"product_name": "演示产品C", "spec": "标准装/瓶", "qty": 30, "unit_price": 45.00, "total": 1350.00},
        ],
        "total_amount": 4800.00,
    }

    out_dir = Path(__file__).parent.parent / "mock_data" / "demo_outputs"
    out_dir.mkdir(exist_ok=True, parents=True)
    out_path = out_dir / "demo_quotation.pdf"

    generate_quotation_pdf(demo_data, out_path)
    print(f"✅ 生成报价单: {out_path}")
    print(f"  大小: {out_path.stat().st_size} bytes")
