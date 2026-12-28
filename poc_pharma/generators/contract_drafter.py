"""合同初稿生成器

Phase 4-B Tier 3 - 极简版
业界标准 ToB 销售合同初稿（5 大条款）
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt

from poc_pharma.shared import money

# ── 英文 / 马来语版────────────────────────────────────────────────────────────
# 条款是中文模板逐条对应的通用、中性商务表述，开头注明「仅供参考·以双方签署版本为准」。法律文字最终要律师看（交接第 7 节）。
LATIN_DOCX_FONT = "Arial"
EAST_ASIA_FONT = "Microsoft YaHei"   # 客户名 / 品名里的汉字仍由它显示（Word 按字自动换东亚字体·不出方块）


def latin_docx_font(doc: Any) -> None:
    """英 / 马文档的正文字体：拉丁字 Arial，东亚字 Microsoft YaHei。"""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    style = doc.styles["Normal"]
    style.font.name = LATIN_DOCX_FONT
    style.font.size = Pt(11)
    rpr = style.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.append(rfonts)
    rfonts.set(qn("w:eastAsia"), EAST_ASIA_FONT)


_C_TEXT: dict[str, dict[str, str]] = {
    "en": {
        "title": "Sales Contract",
        "draft": ("This is a draft for reference only. The version signed by both parties shall prevail."),
        "no": "Contract No.: ", "a": "Party A (Buyer): ", "b": "Party B (Seller): ",
        "art1": "Article 1  Products", "h_name": "Product", "h_spec": "Spec", "h_qty": "Quantity",
        "h_amount": "Amount",
        "art2": "Article 2  Total Contract Amount",
        "total": "The total amount of this contract is {amount} ({code})",
        "inc": "tax inclusive", "exc": "tax exclusive",
        "with_tax": "{head}, {kind}, at a tax rate of {rate}%.",
        "tax_line": "Tax amount {tax}; amount {other_kind} {other}.",
        "excl": "excluding tax", "incl": "including tax",
        "no_tax": "{head}, tax inclusive.",
        "art3": "Article 3  Delivery and Payment",
        "art3_body": ("1. Party B shall make the first delivery within 3 working days after this contract is signed.\n"
                      "2. Party A shall make payment within 30 days after receiving and accepting the goods.\n"
                      "3. Payment method: bank transfer; bank account details as stated on Party B's invoice."),
        "art4": "Article 4  Quality and After-sales Service",
        "art4_body": ("1. Party B warrants that the products supplied are genuine and come with complete "
                      "certificates and inspection reports.\n"
                      "2. After-sales response within 24 hours; returns or exchanges accepted within 7 days "
                      "without reason.\n"
                      "3. Professional consultation available 24/7."),
        "art5": "Article 5  Term",
        "art5_body": ("This contract takes effect on the date it is signed and sealed by both parties and remains "
                      "valid for {months} months, until {end}."),
        "sign_a": "Party A (signature & company stamp): ________________  Date: __________",
        "sign_b": "Party B (signature & company stamp): ________________  Date: __________",
        "sales": "Salesperson: ",
    },
    "ms": {
        "title": "Kontrak Jualan",
        "draft": ("Ini ialah draf untuk rujukan sahaja. Versi yang ditandatangani oleh kedua-dua pihak "
                  "hendaklah terpakai."),
        "no": "No. Kontrak: ", "a": "Pihak A (Pembeli): ", "b": "Pihak B (Penjual): ",
        "art1": "Perkara 1  Senarai Produk", "h_name": "Produk", "h_spec": "Spesifikasi", "h_qty": "Kuantiti",
        "h_amount": "Amaun",
        "art2": "Perkara 2  Jumlah Keseluruhan Kontrak",
        "total": "Jumlah keseluruhan kontrak ini ialah {amount} ({code})",
        "inc": "termasuk cukai", "exc": "tidak termasuk cukai",
        "with_tax": "{head}, {kind}, pada kadar cukai {rate}%.",
        "tax_line": "Amaun cukai {tax}; amaun {other_kind} {other}.",
        "excl": "tanpa cukai", "incl": "termasuk cukai",
        "no_tax": "{head}, termasuk cukai.",
        "art3": "Perkara 3  Penghantaran dan Pembayaran",
        "art3_body": ("1. Pihak B hendaklah membuat penghantaran pertama dalam tempoh 3 hari bekerja selepas kontrak "
                      "ini ditandatangani.\n"
                      "2. Pihak A hendaklah membuat pembayaran dalam tempoh 30 hari selepas menerima dan memeriksa "
                      "barangan.\n"
                      "3. Kaedah pembayaran: pindahan bank; butiran akaun bank adalah seperti yang dinyatakan dalam "
                      "invois Pihak B."),
        "art4": "Perkara 4  Kualiti dan Perkhidmatan Selepas Jualan",
        "art4_body": ("1. Pihak B menjamin bahawa produk yang dibekalkan adalah tulen dan disertakan dengan sijil "
                      "serta laporan pemeriksaan yang lengkap.\n"
                      "2. Maklum balas selepas jualan dalam tempoh 24 jam; pemulangan atau penukaran diterima dalam "
                      "tempoh 7 hari tanpa sebarang sebab.\n"
                      "3. Khidmat nasihat profesional tersedia 24/7."),
        "art5": "Perkara 5  Tempoh Kontrak",
        "art5_body": ("Kontrak ini berkuat kuasa pada tarikh ia ditandatangani dan dicop oleh kedua-dua pihak dan "
                      "sah selama {months} bulan, sehingga {end}."),
        "sign_a": "Pihak A (tandatangan & cop syarikat): ________________  Tarikh: __________",
        "sign_b": "Pihak B (tandatangan & cop syarikat): ________________  Tarikh: __________",
        "sales": "Jurujual: ",
    },
}


def _generate_latin(contract_data: dict[str, Any], output_path: Path, lang: str) -> Path:
    """英文 / 马来语合同：与中文版同样五条 + 落款；条款是通用中性的商务表述；开头注明以双方签署版本为准。
    没有「金额大写」（只在中文 + 人民币时有·原逻辑）。"""
    from docx.shared import RGBColor

    tx = _C_TEXT[lang]
    doc = Document()
    latin_docx_font(doc)
    title = doc.add_heading(tx["title"], level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    note = doc.add_paragraph()
    note.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = note.add_run(tx["draft"])
    run.italic = True
    run.font.size = Pt(9)
    run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)

    contract_no = contract_data.get("contract_no", "CONTRACT-" + datetime.now().strftime("%Y%m%d"))
    total = contract_data.get("total_amount", 0)
    months = contract_data.get("validity_months", 12)
    p = doc.add_paragraph(tx["no"] + str(contract_no))
    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    doc.add_paragraph(tx["a"] + str(contract_data["party_a"]))
    doc.add_paragraph(tx["b"] + str(contract_data["party_b"]))
    doc.add_paragraph()

    doc.add_heading(tx["art1"], level=1)
    products = contract_data.get("products", [])
    if products:
        from poc_pharma.shared import doc_lang
        table = doc.add_table(rows=1, cols=4)
        table.style = "Light Grid Accent 1"
        hdr = table.rows[0].cells
        hdr[0].text, hdr[1].text, hdr[2].text, hdr[3].text = tx["h_name"], tx["h_spec"], tx["h_qty"], tx["h_amount"]
        for prod in products:
            row = table.add_row().cells
            unit = doc_lang.unit_label(prod.get("unit"), lang, prod.get("qty", 0))   # E8-2：数量后的单位按语种（英文复数）
            tier_note = doc_lang.tier_note(prod.get("tier_note"), lang)
            row[0].text = str(prod.get("name", "")) + (f" ({tier_note})" if tier_note else "")
            row[1].text = str(prod.get("spec", "") or "")
            row[2].text = str(prod.get("qty", 0)) + (f" {unit}" if unit else "")
            amount = prod.get("amount", prod.get("total", 0))
            row[3].text = money.fmt(amount) or money.fmt(0)

    doc.add_heading(tx["art2"], level=1)
    tax = contract_data.get("tax") or {}
    head = tx["total"].format(amount=money.fmt(total) or money.fmt(0), code=money.currency())
    if tax.get("label"):
        inc = bool(tax.get("included", True))
        doc.add_paragraph(tx["with_tax"].format(head=head, kind=tx["inc"] if inc else tx["exc"],
                                               rate=f"{float(tax.get('tax_rate', 0)):g}"))
        other = money.fmt(tax.get("net") if inc else tax.get("gross"))
        doc.add_paragraph(tx["tax_line"].format(tax=money.fmt(tax.get("tax_amount")),
                                               other_kind=tx["excl"] if inc else tx["incl"], other=other))
    else:
        doc.add_paragraph(tx["no_tax"].format(head=head))

    doc.add_heading(tx["art3"], level=1)
    doc.add_paragraph(tx["art3_body"])
    doc.add_heading(tx["art4"], level=1)
    doc.add_paragraph(tx["art4_body"])
    doc.add_heading(tx["art5"], level=1)
    end_date = (datetime.now() + timedelta(days=30 * months)).strftime("%Y-%m-%d")
    doc.add_paragraph(tx["art5_body"].format(months=months, end=end_date))

    doc.add_paragraph()
    doc.add_paragraph()
    doc.add_paragraph().add_run(tx["sign_a"])
    doc.add_paragraph()
    doc.add_paragraph().add_run(tx["sign_b"])
    doc.add_paragraph()
    sales = doc.add_paragraph()
    sales.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    sales.add_run(tx["sales"] + str(contract_data.get("sales_person", "")))
    # 临时破例同样不印（P11＝B）
    doc.save(str(output_path))
    return output_path


def generate_contract_docx(
    contract_data: dict[str, Any],
    output_path: Path,
) -> Path:
    """生成销售合同初稿 Word

    Args:
        contract_data: 合同数据 dict，含:
            - contract_no: 合同编号
            - party_a: 甲方（采购方 - 客户）
            - party_b: 乙方（销售方 - 企业）
            - products: 产品清单
            - total_amount: 总金额
            - validity_months: 有效期（月）
            - sales_person: 销售员
            - lang: 可选 en / ms；没有 / 认不出 / zh = 下面原来那段中文版（逐字节不变）

    Returns:
        生成的 Word 路径
    """
    from poc_pharma.shared.doc_lang import norm as _norm_lang
    _lang = _norm_lang(contract_data.get("lang"))
    if _lang != "zh":
        return _generate_latin(contract_data, output_path, _lang)
    doc = Document()

    style = doc.styles["Normal"]
    style.font.name = "Microsoft YaHei"
    style.font.size = Pt(11)

    # 标题
    title = doc.add_heading(contract_data.get("contract_title", "销售合同"), level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER

    contract_no = contract_data.get("contract_no", "CONTRACT-" + datetime.now().strftime("%Y%m%d"))
    party_a = contract_data["party_a"]
    party_b = contract_data["party_b"]
    total = contract_data.get("total_amount", 0)
    months = contract_data.get("validity_months", 12)
    sales_person = contract_data.get("sales_person", "")

    # 合同编号
    p = doc.add_paragraph("合同编号：" + contract_no)
    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT

    # 甲乙方
    doc.add_paragraph("甲方（采购方）：" + party_a)
    doc.add_paragraph("乙方（销售方）：" + party_b)
    doc.add_paragraph()

    # 第一条：产品清单
    doc.add_heading("第一条 产品清单", level=1)
    products = contract_data.get("products", [])
    if products:
        table = doc.add_table(rows=1, cols=4)
        table.style = "Light Grid Accent 1"
        hdr = table.rows[0].cells
        hdr[0].text = "产品名称"
        hdr[1].text = "规格"
        hdr[2].text = "数量"
        hdr[3].text = "金额"
        for prod in products:
            row = table.add_row().cells
            unit = str(prod.get("unit") or "").strip()
            tier_note = str(prod.get("tier_note") or "").strip()
            row[0].text = str(prod.get("name", "")) + (f"（{tier_note}）" if tier_note else "")
            row[1].text = prod.get("spec", "")
            row[2].text = str(prod.get("qty", 0)) + (f" {unit}" if unit else "")
            # contract_gen 传的是 total（amount 是旧示例键）——两个都认，不再恒显示 0；币种走 money
            amount = prod.get("amount", prod.get("total", 0))
            row[3].text = money.fmt(amount) or money.fmt(0)

    # 第二条：总金额（默认 CNY 文案与原来逐字一样；#17 给了 tax 才多写税率与税额一行）
    doc.add_heading("第二条 合同总金额", level=1)
    tax = contract_data.get("tax") or {}
    if money.currency() in ("CNY", "RMB"):
        head = "本合同总金额为人民币 " + money.fmt(total) + " 元"
    else:
        head = f"本合同总金额为{money.name_cn()} {money.fmt(total)}"
    if tax.get("label"):
        inc = bool(tax.get("included", True))
        doc.add_paragraph(head + f"（{'含税' if inc else '不含税'}，税率 {float(tax.get('tax_rate', 0)):g}%）。")
        other = money.fmt(tax.get("net") if inc else tax.get("gross"))
        doc.add_paragraph(f"税额 {money.fmt(tax.get('tax_amount'))}，{'不含税' if inc else '含税'}金额 {other}。")
    else:
        doc.add_paragraph(head + "（含税）。")
    # 人民币单据多一行金额大写（开关 FF_AMOUNT_IN_WORDS·关了 / 外币 = 与原来一字不差）
    from poc_pharma.shared import cn_amount
    _up = cn_amount.upper_line(total)
    if _up:
        doc.add_paragraph(_up)

    # 第三条：交付与付款
    doc.add_heading("第三条 交付与付款", level=1)
    doc.add_paragraph(
        "1. 乙方应在合同签订后 3 个工作日内首批配送。\n"
        "2. 甲方应在收货验收后 30 天内付款。\n"
        "3. 付款方式：银行转账，账户信息以乙方开票时为准。"
    )

    # 第四条：质量与售后
    doc.add_heading("第四条 质量与售后", level=1)
    doc.add_paragraph(
        "1. 乙方保证所供产品为正品，附完整资质证明 + 检验报告。\n"
        "2. 24 小时售后响应，7 天无理由退换货。\n"
        "3. 专业顾问 7x24 咨询服务。"
    )

    # 第五条：合同有效期
    doc.add_heading("第五条 合同有效期", level=1)
    end_date = (datetime.now() + timedelta(days=30 * months)).strftime("%Y-%m-%d")
    doc.add_paragraph(
        "本合同自签字盖章之日起生效，有效期 " + str(months) + " 个月，"
        "至 " + end_date + " 止。"
    )

    # 落款
    doc.add_paragraph()
    doc.add_paragraph()
    sign = doc.add_paragraph()
    sign.add_run("甲方（盖章）：________________  日期：__________")
    doc.add_paragraph()
    sign2 = doc.add_paragraph()
    sign2.add_run("乙方（盖章）：________________  日期：__________")
    doc.add_paragraph()
    sales = doc.add_paragraph()
    sales.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    sales.add_run("销售员：" + sales_person)
    # （P11＝B）：临时破例不印在给客户的单据上——这里不再读 temp_note（传了也不印）

    doc.save(str(output_path))
    return output_path


if __name__ == "__main__":
    demo = {
        "contract_no": "DEMO-001",
        "party_a": "示例客户单位",
        "party_b": "演示集团",
        "products": [
            {"name": "演示产品A", "spec": "标准装*30", "qty": 100, "amount": 1850},
            {"name": "演示产品B", "spec": "标准装*7", "qty": 50, "amount": 1600},
        ],
        "total_amount": 3450.00,
        "validity_months": 12,
        "sales_person": "张销售",
    }

    out_dir = Path(__file__).parent.parent / "mock_data" / "demo_outputs"
    out_dir.mkdir(exist_ok=True, parents=True)
    out_path = out_dir / "demo_contract.docx"

    generate_contract_docx(demo, out_path)
    print("✅ 生成合同: " + str(out_path))
