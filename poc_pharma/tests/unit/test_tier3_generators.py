"""Tier 3 生成器测试（email + contract + image）

Phase 4-B Tier 3 Step 3
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from poc_pharma.generators.contract_drafter import generate_contract_docx
from poc_pharma.generators.email_drafter import (
    EMAIL_TEMPLATES,
    generate_email,
    save_email_to_txt,
)
from poc_pharma.generators.image_designer import generate_product_card


# ===== Email 测试 =====
def test_email_follow_up() -> None:
    """跟进邮件生成"""
    email = generate_email("follow_up", {
        "customer_name": "客户A",
        "contact_person": "张主任",
        "company_name": "测试药业",
        "sales_person": "李销售",
        "hotline": "400-000-0001",
    })
    assert "客户A" in email["subject"]
    assert "张主任" in email["body"]


def test_email_all_scenarios() -> None:
    """5 种场景全部支持"""
    expected = {"follow_up", "quotation_sent", "thank_you", "monthly_report", "vip_anniversary"}
    assert set(EMAIL_TEMPLATES.keys()) == expected


def test_email_invalid_scenario() -> None:
    """未知场景报错"""
    with pytest.raises(ValueError):
        generate_email("unknown", {})


def test_email_save_to_txt(tmp_path: Path) -> None:
    """邮件保存为 txt"""
    email = {"subject": "测试主题", "body": "测试正文"}
    out = tmp_path / "email.txt"
    save_email_to_txt(email, out)
    assert out.exists()
    content = out.read_text(encoding="utf-8")
    assert "测试主题" in content
    assert "测试正文" in content


# ===== Contract 测试 =====
def test_contract_generates_file(tmp_path: Path) -> None:
    """合同 Word 生成"""
    data: dict[str, Any] = {
        "contract_no": "TEST-001",
        "party_a": "甲方",
        "party_b": "乙方",
        "products": [{"name": "P1", "spec": "10mg", "qty": 10, "amount": 100}],
        "total_amount": 100.0,
        "validity_months": 12,
        "sales_person": "测试",
    }
    out = tmp_path / "contract.docx"
    generate_contract_docx(data, out)
    assert out.exists()
    assert out.stat().st_size > 5000


def test_contract_is_valid_docx(tmp_path: Path) -> None:
    """合同 docx 格式正确（zip PK 头）"""
    data: dict[str, Any] = {
        "contract_no": "T-001",
        "party_a": "A",
        "party_b": "B",
        "products": [],
        "total_amount": 0.0,
        "validity_months": 6,
    }
    out = tmp_path / "c.docx"
    generate_contract_docx(data, out)
    with open(out, "rb") as f:
        assert f.read(2) == b"PK"


# ===== Image 测试 =====
def test_product_card_generates_png(tmp_path: Path) -> None:
    """产品卡片 PNG 生成"""
    data: dict[str, Any] = {
        "company_name": "Test Co",
        "product_name": "Test Drug",
        "spec": "10mg",
        "indication": "Test",
        "advantage": "Good drug",
        "price": "10",
    }
    out = tmp_path / "card.png"
    generate_product_card(data, out)
    assert out.exists()
    assert out.stat().st_size > 1000


def test_product_card_is_valid_png(tmp_path: Path) -> None:
    """PNG 文件格式正确（89 50 4E 47 头）"""
    data: dict[str, Any] = {
        "company_name": "Co",
        "product_name": "P",
        "spec": "s",
        "indication": "i",
        "advantage": "a",
    }
    out = tmp_path / "c.png"
    generate_product_card(data, out)
    with open(out, "rb") as f:
        header = f.read(4)
    assert header == b"\x89PNG"
