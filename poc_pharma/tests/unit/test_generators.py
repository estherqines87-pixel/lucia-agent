"""文档生成器测试

Phase 4-B Step 5
验证 PDF + Word 生成器能正常输出文件
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from poc_pharma.generators.docx_proposal import generate_proposal_docx
from poc_pharma.generators.pdf_quotation import generate_quotation_pdf


@pytest.fixture
def quotation_data() -> dict[str, Any]:
    """报价单测试数据"""
    return {
        "company_name": "测试药业",
        "customer_name": "测试医院",
        "customer_tier": "A",
        "valid_until": "2026-12-31",
        "sales_person": "测试销售",
        "items": [
            {"product_name": "测试药品", "spec": "10mg", "qty": 10,
             "unit_price": 100.0, "total": 1000.0},
        ],
        "total_amount": 1000.0,
    }


@pytest.fixture
def proposal_data() -> dict[str, Any]:
    """方案测试数据"""
    return {
        "company_name": "测试药业",
        "customer_name": "测试医院",
        "customer_type": "hospital",
        "title": "测试方案标题",
        "executive_summary": "测试执行摘要",
        "products": [
            {"name": "产品1", "spec": "10mg", "indication": "测试", "advantage": "优势"},
        ],
        "pricing_summary": "测试价格",
        "implementation": "测试实施",
        "service_commitment": "测试承诺",
        "sales_person": "测试销售",
    }


def test_pdf_quotation_generates_file(
    quotation_data: dict[str, Any], tmp_path: Path
) -> None:
    """PDF 报价单成功生成文件"""
    out = tmp_path / "test_quote.pdf"
    result = generate_quotation_pdf(quotation_data, out)
    assert result == out
    assert out.exists()
    assert out.stat().st_size > 1000  # 至少 1KB


def test_pdf_quotation_is_valid_pdf(
    quotation_data: dict[str, Any], tmp_path: Path
) -> None:
    """生成的 PDF 文件格式正确"""
    out = tmp_path / "test_quote.pdf"
    generate_quotation_pdf(quotation_data, out)
    # PDF 文件头是 %PDF
    with open(out, "rb") as f:
        header = f.read(4)
    assert header == b"%PDF"


def test_pdf_quotation_handles_multiple_items(tmp_path: Path) -> None:
    """PDF 处理多个产品项"""
    data = {
        "company_name": "测试",
        "customer_name": "客户",
        "customer_tier": "B",
        "items": [
            {"product_name": f"产品{i}", "spec": "spec", "qty": 1,
             "unit_price": 10.0, "total": 10.0}
            for i in range(20)
        ],
        "total_amount": 200.0,
    }
    out = tmp_path / "multi.pdf"
    generate_quotation_pdf(data, out)
    assert out.exists()


def test_docx_proposal_generates_file(
    proposal_data: dict[str, Any], tmp_path: Path
) -> None:
    """Word 方案成功生成文件"""
    out = tmp_path / "test_proposal.docx"
    result = generate_proposal_docx(proposal_data, out)
    assert result == out
    assert out.exists()
    assert out.stat().st_size > 5000  # 至少 5KB


def test_docx_proposal_is_valid_docx(
    proposal_data: dict[str, Any], tmp_path: Path
) -> None:
    """生成的 docx 文件格式正确（zip 格式开头 PK）"""
    out = tmp_path / "test_proposal.docx"
    generate_proposal_docx(proposal_data, out)
    with open(out, "rb") as f:
        header = f.read(2)
    assert header == b"PK"  # docx 是 zip 格式


def test_docx_proposal_handles_empty_products(tmp_path: Path) -> None:
    """Word 处理空产品列表"""
    data: dict[str, Any] = {
        "company_name": "测试",
        "customer_name": "客户",
        "customer_type": "hospital",
        "title": "测试",
        "executive_summary": "摘要",
        "products": [],
        "pricing_summary": "价格",
        "implementation": "实施",
        "service_commitment": "承诺",
    }
    out = tmp_path / "empty.docx"
    generate_proposal_docx(data, out)
    assert out.exists()
