"""经营汇报 PPT 生成器

Phase 4-B Tier 2 Step 2
业界标准 ToB 经营汇报 PPT（8 页 - 给老板看）
"""

# mypy: disable-error-code="no-untyped-call"

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches

# 主题色
COLOR_PRIMARY = RGBColor(0x1F, 0x4E, 0x79)
COLOR_ACCENT = RGBColor(0x4F, 0x81, 0xBD)
COLOR_GOOD = RGBColor(0x00, 0xB0, 0x50)        # 绿（正向）
COLOR_WARN = RGBColor(0xFF, 0xC0, 0x00)        # 黄（警示）
COLOR_BAD = RGBColor(0xC0, 0x00, 0x00)         # 红（负向）


def _add_title_slide(prs: Any, title: str, subtitle: str) -> None:
    """封面"""
    layout = prs.slide_layouts[0]
    slide = prs.slides.add_slide(layout)
    slide.shapes.title.text = title
    if len(slide.placeholders) > 1:
        slide.placeholders[1].text = subtitle


def _add_kpi_slide(prs: Any, title: str, kpis: list[dict[str, Any]]) -> None:
    """KPI 关键数据页"""
    layout = prs.slide_layouts[1]
    slide = prs.slides.add_slide(layout)
    slide.shapes.title.text = title

    body = slide.placeholders[1].text_frame
    body.text = ""
    for i, kpi in enumerate(kpis):
        para = body.paragraphs[0] if i == 0 else body.add_paragraph()
        name = kpi.get("name", "")
        value = kpi.get("value", "")
        trend = kpi.get("trend", "")
        para.text = name + ": " + str(value) + "  " + trend


def _add_section_slide(prs: Any, title: str, content: str) -> None:
    """标题 + 内容页"""
    layout = prs.slide_layouts[1]
    slide = prs.slides.add_slide(layout)
    slide.shapes.title.text = title
    if len(slide.placeholders) > 1:
        slide.placeholders[1].text = content


def _add_alerts_slide(prs: Any, title: str, alerts: list[dict[str, Any]]) -> None:
    """风险预警页（红黄绿 3 级）"""
    layout = prs.slide_layouts[1]
    slide = prs.slides.add_slide(layout)
    slide.shapes.title.text = title

    body = slide.placeholders[1].text_frame
    body.text = ""
    for i, alert in enumerate(alerts):
        para = body.paragraphs[0] if i == 0 else body.add_paragraph()
        level = alert.get("level", "low")
        icon = {"high": "🔴", "medium": "🟡", "low": "🟢"}.get(level, "⚪")
        para.text = icon + " [" + level.upper() + "] " + alert.get("message", "")


def generate_report_pptx(
    report_data: dict[str, Any],
    output_path: Path,
) -> Path:
    """生成经营汇报 PPT (8 页)

    Args:
        report_data: 报告数据 dict，含:
            - company_name: 企业名
            - period: 报告期（如 '2026 年第 1 季度'）
            - summary: 摘要
            - sales_kpis: 销售关键指标
            - customer_data: 客户运营
            - inventory_status: 库存状态
            - risk_alerts: 风险预警
            - recommendations: 决策建议
            - next_plan: 下期计划

    Returns:
        生成的 PPT 路径
    """
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    company_name = report_data["company_name"]
    period = report_data["period"]

    # 1. 封面
    _add_title_slide(
        prs,
        title=company_name + " 经营汇报",
        subtitle=period + "\n" + datetime.now().strftime("%Y-%m-%d") + " 由 AI 经营驾驶舱生成",
    )

    # 2. 本期摘要
    _add_section_slide(
        prs,
        title="一、本期摘要",
        content=report_data.get("summary", ""),
    )

    # 3. 销售业绩
    _add_kpi_slide(
        prs,
        title="二、销售业绩",
        kpis=report_data.get("sales_kpis", []),
    )

    # 4. 客户运营
    _add_section_slide(
        prs,
        title="三、客户运营",
        content=report_data.get("customer_data", ""),
    )

    # 5. 库存与采购
    _add_section_slide(
        prs,
        title="四、库存与采购",
        content=report_data.get("inventory_status", ""),
    )

    # 6. 风险预警
    _add_alerts_slide(
        prs,
        title="五、风险预警",
        alerts=report_data.get("risk_alerts", []),
    )

    # 7. 决策建议
    _add_section_slide(
        prs,
        title="六、决策建议",
        content=report_data.get("recommendations", ""),
    )

    # 8. 下期计划
    _add_section_slide(
        prs,
        title="七、下期计划",
        content=report_data.get("next_plan", ""),
    )

    prs.save(str(output_path))
    return output_path


if __name__ == "__main__":
    demo_data = {
        "company_name": "演示集团",
        "period": "2026 年 1 月",
        "summary": (
            "本期销售总额 ¥1,256 万，同比 +18.5%。\n"
            "客户活跃度 92%，VIP 续约率 95%。\n"
            "库存周转率 4.2，处于健康水平。\n"
            "整体经营状况良好，3 个风险点需关注。"
        ),
        "sales_kpis": [
            {"name": "销售总额", "value": "¥1,256 万", "trend": "↑ +18.5%"},
            {"name": "订单数", "value": "1,234 单", "trend": "↑ +12.0%"},
            {"name": "客单价", "value": "¥10,180", "trend": "↑ +5.8%"},
            {"name": "毛利率", "value": "32.5%", "trend": "↑ +2.1pp"},
            {"name": "Top 客户贡献", "value": "TOP10 = 45%", "trend": "→ 稳定"},
        ],
        "customer_data": (
            "活跃客户 184 个（92% 活跃度）\n"
            "  - A 类客户 48 / 50 活跃\n"
            "  - B 类客户 92 / 100 活跃\n"
            "  - C 类客户 44 / 50 活跃\n"
            "新客户 12 个（环比 +20%）\n"
            "流失客户 3 个（关注客户 X 已 60 天无下单）"
        ),
        "inventory_status": (
            "库存周转率: 4.2（健康）\n"
            "缺货预警: 3 个 SKU（已下补货单）\n"
            "滞销品: 8 个 SKU（建议促销或下架）\n"
            "总库存价值: ¥845 万"
        ),
        "risk_alerts": [
            {"level": "high", "message": "重点客户 60 天未下单，营收损失风险 ¥120 万"},
            {"level": "medium", "message": "畅销品库存 < 7 天用量，需紧急补货"},
            {"level": "low", "message": "8 个 SKU 滞销 90+ 天，建议清仓促销"},
        ],
        "recommendations": (
            "1. 立即拜访重点客户，了解流失原因并制定挽回方案\n"
            "2. 加快畅销品采购，避免缺货影响 VIP 客户\n"
            "3. 针对滞销 SKU 启动 8 折促销，回收库存资金\n"
            "4. VIP 客户季度回访，巩固 95% 续约率\n"
            "5. 评估新增 2 家重点客户的开发机会"
        ),
        "next_plan": (
            "销售目标: ¥1,400 万（环比 +11.5%）\n"
            "客户开发: 新增 5 家 A 级客户\n"
            "产品策略: 重点推广核心品类\n"
            "重大动作: Q1 度客户答谢会（VIP 30 家）"
        ),
    }

    out_dir = Path(__file__).parent.parent / "mock_data" / "demo_outputs"
    out_dir.mkdir(exist_ok=True, parents=True)
    out_path = out_dir / "demo_report.pptx"

    generate_report_pptx(demo_data, out_path)
    print("✅ 生成经营汇报 PPT: " + str(out_path))
    print("  大小: " + str(out_path.stat().st_size) + " bytes")
