"""PPT 生成器测试

Phase 4-B Tier 2 Step 4
验证 营销 PPT + 经营汇报 PPT 生成器
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from poc_pharma.generators.pptx_marketing import generate_marketing_pptx
from poc_pharma.generators.pptx_report import generate_report_pptx


@pytest.fixture
def marketing_data() -> dict[str, Any]:
    """营销 PPT 测试数据"""
    return {
        "company_name": "测试药业",
        "customer_name": "测试医院",
        "title": "测试营销方案",
        "company_intro": "测试公司介绍",
        "product_categories": "5 大类",
        "featured_products": [
            {"name": "产品 A", "spec": "10mg", "indication": "测试", "advantage": "优势"},
        ],
        "pricing_advantage": "价格优势",
        "service_commitment": "服务承诺",
        "case_study": "案例",
        "contact_info": "联系方式",
    }


@pytest.fixture
def report_data() -> dict[str, Any]:
    """经营汇报测试数据"""
    return {
        "company_name": "测试药业",
        "period": "2026 Q1",
        "summary": "本期摘要",
        "sales_kpis": [
            {"name": "销售额", "value": "¥100 万", "trend": "↑"},
        ],
        "customer_data": "客户数据",
        "inventory_status": "库存状态",
        "risk_alerts": [
            {"level": "high", "message": "高风险"},
            {"level": "medium", "message": "中风险"},
            {"level": "low", "message": "低风险"},
        ],
        "recommendations": "建议",
        "next_plan": "下期计划",
    }


def test_marketing_pptx_generates_file(
    marketing_data: dict[str, Any], tmp_path: Path
) -> None:
    """营销 PPT 成功生成文件"""
    out = tmp_path / "marketing.pptx"
    result = generate_marketing_pptx(marketing_data, out)
    assert result == out
    assert out.exists()
    assert out.stat().st_size > 10000  # 至少 10KB


def test_marketing_pptx_is_valid_pptx(
    marketing_data: dict[str, Any], tmp_path: Path
) -> None:
    """生成的 pptx 文件格式正确（zip 格式开头 PK）"""
    out = tmp_path / "marketing.pptx"
    generate_marketing_pptx(marketing_data, out)
    with open(out, "rb") as f:
        header = f.read(2)
    assert header == b"PK"


def test_marketing_pptx_handles_three_products(tmp_path: Path) -> None:
    """营销 PPT 处理 3 个重点产品"""
    data: dict[str, Any] = {
        "company_name": "测试",
        "customer_name": "客户",
        "title": "测试",
        "company_intro": "",
        "product_categories": "",
        "featured_products": [
            {"name": f"产品{i}", "spec": "spec", "indication": "ind", "advantage": "adv"}
            for i in range(3)
        ],
        "pricing_advantage": "",
        "service_commitment": "",
        "case_study": "",
        "contact_info": "",
    }
    out = tmp_path / "multi.pptx"
    generate_marketing_pptx(data, out)
    assert out.exists()


def test_report_pptx_generates_file(
    report_data: dict[str, Any], tmp_path: Path
) -> None:
    """经营汇报 PPT 成功生成"""
    out = tmp_path / "report.pptx"
    result = generate_report_pptx(report_data, out)
    assert result == out
    assert out.exists()
    assert out.stat().st_size > 10000


def test_report_pptx_is_valid_pptx(
    report_data: dict[str, Any], tmp_path: Path
) -> None:
    """生成的 pptx 文件格式正确"""
    out = tmp_path / "report.pptx"
    generate_report_pptx(report_data, out)
    with open(out, "rb") as f:
        header = f.read(2)
    assert header == b"PK"


def test_report_pptx_handles_risk_levels(tmp_path: Path) -> None:
    """汇报 PPT 处理红黄绿 3 级风险"""
    data: dict[str, Any] = {
        "company_name": "测试",
        "period": "Q1",
        "summary": "",
        "sales_kpis": [],
        "customer_data": "",
        "inventory_status": "",
        "risk_alerts": [
            {"level": "high", "message": "高"},
            {"level": "medium", "message": "中"},
            {"level": "low", "message": "低"},
        ],
        "recommendations": "",
        "next_plan": "",
    }
    out = tmp_path / "risk.pptx"
    generate_report_pptx(data, out)
    assert out.exists()
