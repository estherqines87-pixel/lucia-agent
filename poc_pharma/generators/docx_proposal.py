"""产品方案 Word 生成器

Phase 4-B Step 3
业界标准 ToB 产品方案生成
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Pt, RGBColor


def _set_cell_bg(cell: Any, hex_color: str) -> None:
    """设置单元格背景色"""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:fill"), hex_color)
    tc_pr.append(shd)


# ── 英文 / 马来语版────────────────────────────────────────────────────────────
_PR_TEXT: dict[str, dict[str, str]] = {
    "en": {"to": "To: ", "s1": "1. Executive Summary", "s2": "2. Recommended Products",
           "h_name": "Product", "h_spec": "Spec", "h_use": "Use", "h_adv": "Key advantages",
           "s3": "3. Pricing Summary", "s4": "4. Implementation Plan", "s5": "5. Service Commitment",
           "sales": "Salesperson: "},
    "ms": {"to": "Kepada: ", "s1": "1. Ringkasan Eksekutif", "s2": "2. Produk Disyorkan",
           "h_name": "Produk", "h_spec": "Spesifikasi", "h_use": "Kegunaan", "h_adv": "Kelebihan utama",
           "s3": "3. Ringkasan Harga", "s4": "4. Pelan Pelaksanaan", "s5": "5. Komitmen Perkhidmatan",
           "sales": "Jurujual: "},
}


def _generate_latin(proposal_data: dict[str, Any], output_path: Path, lang: str) -> Path:
    """英文 / 马来语组合方案：与中文版同样封面 + 五章 + 落款，固定字样全换（标题由调用方按语种拼好传进来）。"""
    from poc_pharma.generators.contract_drafter import latin_docx_font

    tx = _PR_TEXT[lang]
    doc = Document()
    latin_docx_font(doc)
    company_name = str(proposal_data["company_name"])
    title = doc.add_heading(str(proposal_data["title"]), level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    company_p = doc.add_paragraph()
    company_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = company_p.add_run(company_name)
    run.font.size = Pt(14)
    run.font.bold = True
    customer_p = doc.add_paragraph()
    customer_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    customer_p.add_run(tx["to"] + str(proposal_data["customer_name"]))
    date_p = doc.add_paragraph()
    date_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    date_p.add_run(datetime.now().strftime("%Y-%m-%d"))
    doc.add_page_break()  # type: ignore[no-untyped-call]

    doc.add_heading(tx["s1"], level=1)
    doc.add_paragraph(str(proposal_data.get("executive_summary", "")))
    doc.add_heading(tx["s2"], level=1)
    products = proposal_data.get("products", [])
    if products:
        table = doc.add_table(rows=1, cols=4)
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.style = "Light Grid Accent 1"
        hdr_cells = table.rows[0].cells
        for cell, text in zip(hdr_cells, (tx["h_name"], tx["h_spec"], tx["h_use"], tx["h_adv"])):
            cell.text = text
            _set_cell_bg(cell, "4F81BD")
            for p in cell.paragraphs:
                for r in p.runs:
                    r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
                    r.font.bold = True
        for prod in products:
            row = table.add_row().cells
            row[0].text = str(prod.get("name", ""))
            row[1].text = str(prod.get("spec", ""))
            row[2].text = str(prod.get("indication", ""))
            row[3].text = str(prod.get("advantage", ""))
    doc.add_heading(tx["s3"], level=1)
    doc.add_paragraph(str(proposal_data.get("pricing_summary", "")))
    doc.add_heading(tx["s4"], level=1)
    doc.add_paragraph(str(proposal_data.get("implementation", "")))
    doc.add_heading(tx["s5"], level=1)
    doc.add_paragraph(str(proposal_data.get("service_commitment", "")))

    doc.add_paragraph()
    sign_p = doc.add_paragraph()
    sign_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    sign_p.add_run(tx["sales"] + str(proposal_data.get("sales_person", "")))
    company_sign = doc.add_paragraph()
    company_sign.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    company_sign.add_run(company_name)
    doc.save(str(output_path))
    return output_path


def generate_proposal_docx(
    proposal_data: dict[str, Any],
    output_path: Path,
) -> Path:
    """生成产品方案 Word（proposal_data 可带 lang=en / ms·没有 / zh = 下面原来那段中文版·逐字节不变）"""
    from poc_pharma.shared.doc_lang import norm as _norm_lang
    _lang = _norm_lang(proposal_data.get("lang"))
    if _lang != "zh":
        return _generate_latin(proposal_data, output_path, _lang)
    doc = Document()

    # 默认字体
    style = doc.styles["Normal"]
    style.font.name = "Microsoft YaHei"
    style.font.size = Pt(11)

    # 变量提取（避免 f-string 内引号转义）
    company_name = proposal_data["company_name"]
    customer_name = proposal_data["customer_name"]
    title_text = proposal_data["title"]
    sales_person = proposal_data.get("sales_person", "")

    # ===== 封面 =====
    title = doc.add_heading(title_text, level=0)
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER

    company_p = doc.add_paragraph()
    company_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = company_p.add_run(company_name)
    run.font.size = Pt(14)
    run.font.bold = True

    customer_p = doc.add_paragraph()
    customer_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    customer_p.add_run("致: " + customer_name)

    date_p = doc.add_paragraph()
    date_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    date_p.add_run(datetime.now().strftime("%Y-%m-%d"))

    doc.add_page_break()  # type: ignore[no-untyped-call]

    # ===== 第 1 章: 执行摘要 =====
    doc.add_heading("一、执行摘要", level=1)
    doc.add_paragraph(proposal_data.get("executive_summary", ""))

    # ===== 第 2 章: 产品方案 =====
    doc.add_heading("二、推荐产品", level=1)
    products = proposal_data.get("products", [])
    if products:
        table = doc.add_table(rows=1, cols=4)
        table.alignment = WD_TABLE_ALIGNMENT.CENTER
        table.style = "Light Grid Accent 1"
        hdr_cells = table.rows[0].cells
        hdr_cells[0].text = "产品名称"
        hdr_cells[1].text = "规格"
        hdr_cells[2].text = "适用说明"
        hdr_cells[3].text = "核心优势"
        for hdr in hdr_cells:
            _set_cell_bg(hdr, "4F81BD")
            for p in hdr.paragraphs:
                for r in p.runs:
                    r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
                    r.font.bold = True

        for prod in products:
            row = table.add_row().cells
            row[0].text = prod.get("name", "")
            row[1].text = prod.get("spec", "")
            row[2].text = prod.get("indication", "")
            row[3].text = prod.get("advantage", "")

    # ===== 第 3 章: 价格汇总 =====
    doc.add_heading("三、价格汇总", level=1)
    doc.add_paragraph(proposal_data.get("pricing_summary", ""))

    # ===== 第 4 章: 实施计划 =====
    doc.add_heading("四、实施计划", level=1)
    doc.add_paragraph(proposal_data.get("implementation", ""))

    # ===== 第 5 章: 服务承诺 =====
    doc.add_heading("五、服务承诺", level=1)
    doc.add_paragraph(proposal_data.get("service_commitment", ""))

    # ===== 落款 =====
    doc.add_paragraph()
    sign_p = doc.add_paragraph()
    sign_p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    sign_p.add_run("销售员: " + sales_person)
    company_sign = doc.add_paragraph()
    company_sign.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    company_sign.add_run(company_name)

    doc.save(str(output_path))
    return output_path


if __name__ == "__main__":
    demo_data = {
        "company_name": "演示集团",
        "customer_name": "华东演示连锁客户",
        "customer_type": "chain",
        "title": "重点品类采购方案",
        "executive_summary": (
            "本方案针对贵司重点品类的采购需求量身定制，"
            "包含 3 类核心产品共 12 个单品。预计可为贵司节省采购成本 15%，"
            "并提供 24 小时配送 + 专业顾问咨询服务。"
        ),
        "products": [
            {
                "name": "A系列产品·标准装",
                "spec": "标准规格*30",
                "indication": "日常高频场景",
                "advantage": "品质稳定 / 复购率高",
            },
            {
                "name": "B系列产品·加强装",
                "spec": "加强规格*7",
                "indication": "重点客户场景",
                "advantage": "口碑款 / 行业推荐",
            },
            {
                "name": "C系列产品·家庭装",
                "spec": "家庭规格*30",
                "indication": "家庭常备场景",
                "advantage": "性价比高 / 适用面广",
            },
        ],
        "pricing_summary": (
            "贵司作为我们的 VIP 客户，享有 A 级协议价。"
            "本方案产品总金额预计 ¥125,000，相比市场价节省 ¥18,750。"
        ),
        "implementation": (
            "签约后 3 个工作日内首批配送，后续按月配送。"
            "首批配送数量根据贵司月度用量预估，可灵活调整。"
        ),
        "service_commitment": (
            "1. 24 小时应急配送通道\n"
            "2. 专业顾问 7x24 咨询\n"
            "3. 季度库存盘点 + 滞销调换\n"
            "4. 年度合同价格锁定"
        ),
        "sales_person": "张销售",
    }

    out_dir = Path(__file__).parent.parent / "mock_data" / "demo_outputs"
    out_dir.mkdir(exist_ok=True, parents=True)
    out_path = out_dir / "demo_proposal.docx"

    generate_proposal_docx(demo_data, out_path)
    print("✅ 生成产品方案: " + str(out_path))
    print("  大小: " + str(out_path.stat().st_size) + " bytes")
