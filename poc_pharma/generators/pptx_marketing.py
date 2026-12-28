"""营销 PPT 生成器

Phase 4-B Tier 2 Step 1
业界标准 ToB 营销 PPT（10 页）

使用 python-pptx（业界 Python PPT 标准库）
"""

# mypy: disable-error-code="no-untyped-call"

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches

# 主题色（业界配色）
COLOR_PRIMARY = RGBColor(0x1F, 0x4E, 0x79)    # 深蓝（标题）
COLOR_ACCENT = RGBColor(0x4F, 0x81, 0xBD)     # 蓝（强调）
COLOR_TEXT = RGBColor(0x33, 0x33, 0x33)        # 深灰（正文）
COLOR_LIGHT = RGBColor(0xF2, 0xF2, 0xF2)       # 浅灰（背景）


def _add_title_slide(prs: Any, title: str, subtitle: str) -> None:
    """添加封面"""
    layout = prs.slide_layouts[0]  # Title Slide
    slide = prs.slides.add_slide(layout)
    slide.shapes.title.text = title
    if len(slide.placeholders) > 1:
        slide.placeholders[1].text = subtitle


def _add_section_slide(prs: Any, title: str, content: str) -> None:
    """添加标题 + 内容页"""
    layout = prs.slide_layouts[1]  # Title and Content
    slide = prs.slides.add_slide(layout)
    slide.shapes.title.text = title
    if len(slide.placeholders) > 1:
        slide.placeholders[1].text = content


def _add_product_slide(prs: Any, product: dict[str, Any]) -> None:
    """添加产品介绍页"""
    layout = prs.slide_layouts[1]
    slide = prs.slides.add_slide(layout)
    slide.shapes.title.text = product.get("name", "产品")

    body = slide.placeholders[1].text_frame
    body.text = "规格: " + product.get("spec", "")
    body.add_paragraph().text = "适应症: " + product.get("indication", "")
    body.add_paragraph().text = "核心优势: " + product.get("advantage", "")
    if "price_note" in product:
        body.add_paragraph().text = "价格: " + product["price_note"]


def generate_marketing_pptx(
    marketing_data: dict[str, Any],
    output_path: Path,
) -> Path:
    """生成营销 PPT

    Args:
        marketing_data: 营销数据 dict，含:
            - company_name: 企业名
            - customer_name: 客户名
            - title: PPT 标题
            - company_intro: 公司介绍
            - product_categories: 5 大类介绍
            - featured_products: 3 个重点产品
            - pricing_advantage: 价格优势
            - service_commitment: 服务承诺
            - case_study: 客户案例
            - contact_info: 联系方式
        output_path: PPT 输出路径

    Returns:
        生成的 PPT 路径
    """
    prs = Presentation()
    # 16:9 宽屏
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    company_name = marketing_data["company_name"]
    customer_name = marketing_data["customer_name"]
    title = marketing_data["title"]

    # 1. 封面
    _add_title_slide(
        prs,
        title=title,
        subtitle=company_name + "\n致: " + customer_name + "\n" + datetime.now().strftime("%Y-%m-%d"),
    )

    # 2. 公司介绍
    _add_section_slide(
        prs,
        title="关于我们 - " + company_name,
        content=marketing_data.get("company_intro", ""),
    )

    # 3. 产品矩阵
    categories_text = marketing_data.get("product_categories", "")
    _add_section_slide(prs, title="产品矩阵 - 5 大类全覆盖", content=categories_text)

    # 4-6. 3 个重点产品
    for product in marketing_data.get("featured_products", [])[:3]:
        _add_product_slide(prs, product)

    # 7. 价格优势
    _add_section_slide(
        prs,
        title="价格优势 - VIP 协议价",
        content=marketing_data.get("pricing_advantage", ""),
    )

    # 8. 服务承诺
    _add_section_slide(
        prs,
        title="服务承诺 - 24/7 守护",
        content=marketing_data.get("service_commitment", ""),
    )

    # 9. 客户案例
    _add_section_slide(
        prs,
        title="成功案例",
        content=marketing_data.get("case_study", ""),
    )

    # 10. 联系方式
    _add_section_slide(
        prs,
        title="联系我们",
        content=marketing_data.get("contact_info", ""),
    )

    prs.save(str(output_path))
    return output_path


if __name__ == "__main__":
    demo_data = {
        "company_name": "演示集团",
        "customer_name": "华东演示连锁客户",
        "title": "重点品类营销方案",
        "company_intro": (
            "演示集团成立于 2010 年，是产品供应与服务领域的领先企业。\n"
            "覆盖 4 个省份，服务 200+ 机构客户，331 个 SKU。\n"
            "24/7 配送，专业顾问咨询，正品保证。"
        ),
        "product_categories": (
            "A 系列 / B 系列 / C 系列 / 配套服务\n"
            "覆盖 12 个重点应用场景。"
        ),
        "featured_products": [
            {
                "name": "A系列产品·标准装",
                "spec": "标准规格*30",
                "indication": "日常高频场景",
                "advantage": "品质稳定 / 复购率高",
                "price_note": "VIP 协议价 ¥18.50 / 件",
            },
            {
                "name": "B系列产品·加强装",
                "spec": "加强规格*7",
                "indication": "重点客户场景",
                "advantage": "口碑款 / 行业推荐",
                "price_note": "VIP 协议价 ¥32.00 / 件",
            },
            {
                "name": "C系列产品·家庭装",
                "spec": "家庭规格*30",
                "indication": "家庭常备场景",
                "advantage": "性价比高 / 适用面广",
                "price_note": "VIP 协议价 ¥8.50 / 件",
            },
        ],
        "pricing_advantage": (
            "贵司作为 VIP 大客户，享有专属协议价。\n"
            "比市场零售价节省 35-45%。\n"
            "年度合同锁定价格，免受市场波动影响。"
        ),
        "service_commitment": (
            "1. 24 小时应急配送通道（2 大区域仓库）\n"
            "2. 专业顾问 7x24 在线咨询\n"
            "3. 季度库存盘点 + 滞销调换\n"
            "4. 年度合同价格锁定 + 季度回访"
        ),
        "case_study": (
            "✓ 某大型机构客户 - 合作 5 年，节省采购成本 22%\n"
            "✓ 某连锁客户 - 单店日均订单 +35%\n"
            "✓ 某区域客户 - 缺货率从 8% 降至 0.5%"
        ),
        "contact_info": (
            "服务热线: 400-888-0001\n"
            "邮箱: service@example.com\n"
            "地址: 高新区演示大道 1000 号\n"
            "营业时间: 周一至周日 9:00-21:00"
        ),
    }

    out_dir = Path(__file__).parent.parent / "mock_data" / "demo_outputs"
    out_dir.mkdir(exist_ok=True, parents=True)
    out_path = out_dir / "demo_marketing.pptx"

    generate_marketing_pptx(demo_data, out_path)
    print("✅ 生成营销 PPT: " + str(out_path))
    print("  大小: " + str(out_path.stat().st_size) + " bytes")
