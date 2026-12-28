# ruff: noqa: N802 - 测试名用中文写清楚锁的是什么
"""人民币金额大写行为锁。

- shared/cn_amount.rmb_upper 与计算沙箱里的 lucia_kit.rmb_upper 两份实现逐条对拍（沙箱库不进主镜像，只能各一份）；
- 合同（docx）/ 报价单（PDF）在人民币单据上多一行「金额大写」；开关关了、外币单据 → 与原来一字不差；
- 价格红线回归：受管制品类进不了合同（0 价·单列交人工），大写那一行只按真正进合同的金额写，不会把受管制品的价写出来。
"""
from __future__ import annotations

import pathlib
import sys
from unittest.mock import AsyncMock

import pytest

from poc_pharma.shared import cn_amount

ROOT = pathlib.Path(__file__).resolve().parents[3]
CASES = [0, 0.5, 0.05, 1.05, 1, 10, 100, 1001, 10010, 100000, 1010000, 20000000, 100000001, 1234.56, 1000000000000,
         3005.07, 60036, -12.3, "1,234.50", 0.125, 99999999.99, 1000001, 10000000000, 101010101.01]


def _kit():
    sys.path.insert(0, str(ROOT / "poc_pharma" / "compute_sandbox"))
    try:
        import lucia_kit
        return lucia_kit
    finally:
        sys.path.remove(str(ROOT / "poc_pharma" / "compute_sandbox"))


@pytest.mark.parametrize("amount", CASES)
def test_两份实现逐条一致(amount):
    assert cn_amount.rmb_upper(amount) == _kit().rmb_upper(amount)


def test_几个关键写法():
    assert cn_amount.rmb_upper(1234.56) == "壹仟贰佰叁拾肆元伍角陆分"
    assert cn_amount.rmb_upper(10010) == "壹万零壹拾元整"
    assert cn_amount.rmb_upper(1.05) == "壹元零伍分"
    assert cn_amount.rmb_upper("¥3,005.07") == "叁仟零伍元零柒分"
    for bad in ("abc", "nan", 10 ** 17):
        with pytest.raises(ValueError):
            cn_amount.rmb_upper(bad)


def _docx_text(p: pathlib.Path) -> str:
    import docx
    return "\n".join(par.text for par in docx.Document(str(p)).paragraphs)


def _contract(tmp_path, total=3450.0, name="c.docx"):
    from poc_pharma.generators.contract_drafter import generate_contract_docx
    p = tmp_path / name
    generate_contract_docx({"contract_no": "X1", "party_a": "甲公司", "party_b": "乙公司", "total_amount": total,
                            "products": [{"name": "维C", "spec": "盒", "qty": 3, "total": total}]}, p)
    return _docx_text(p)


def test_合同_人民币多一行大写_关了或外币就没有(tmp_path, monkeypatch):
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    monkeypatch.setattr(cn_amount, "enabled", lambda: True)
    assert "金额大写：人民币叁仟肆佰伍拾元整" in _contract(tmp_path)
    monkeypatch.setattr(cn_amount, "enabled", lambda: False)
    assert "金额大写" not in _contract(tmp_path, name="d.docx")
    monkeypatch.setattr(cn_amount, "enabled", lambda: True)
    monkeypatch.setenv("PRICE_CURRENCY", "MYR")
    assert "金额大写" not in _contract(tmp_path, name="e.docx")


def test_报价单_人民币合计下面多一行大写(tmp_path, monkeypatch):
    from pypdf import PdfReader

    from poc_pharma.generators.pdf_quotation import generate_quotation_pdf
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    data = {"company_name": "乙公司", "customer_name": "甲公司", "customer_tier": "A", "valid_until": "2026-12-31",
            "sales_person": "Aria", "total_amount": 30.0,
            "items": [{"product_name": "维C", "spec": "盒", "qty": 3, "unit_price": 10.0, "total": 30.0}]}

    def _text(on: bool, name: str) -> str:
        monkeypatch.setattr(cn_amount, "enabled", lambda: on)
        p = generate_quotation_pdf(data, tmp_path / name)
        return "".join(pg.extract_text() or "" for pg in PdfReader(str(p)).pages)
    assert "叁拾元整" in _text(True, "a.pdf")
    assert "叁拾元整" not in _text(False, "b.pdf")


@pytest.mark.asyncio
async def test_价格红线回归_受管制品进不了合同_大写只按进合同的金额(tmp_path, monkeypatch):
    import poc_pharma.agents.sales.capabilities.contract_gen as cg
    import poc_pharma.db.db_client as dbc
    monkeypatch.delenv("PRICE_CURRENCY", raising=False)
    monkeypatch.setattr(cn_amount, "enabled", lambda: True)
    monkeypatch.setattr(dbc, "resolve_customer_ref", AsyncMock(return_value=({"customer_id": "C1", "customer_name": "测试客户",
                                                                               "tier": "A"}, "")))
    prods = {"P1": {"product_name": "管制品A", "spec": "盒"}, "P2": {"product_name": "维C", "spec": "盒"}}
    prices = {"P1": {"applicable_price": None, "is_prescription": True, "compliance_note": "x"},
              "P2": {"applicable_price": 10.0, "factory_price": 5.0}}
    monkeypatch.setattr(cg, "fetch_product_by_id", AsyncMock(side_effect=lambda pid: prods[pid]))
    monkeypatch.setattr(cg, "lookup_price", AsyncMock(side_effect=lambda pid, cid: prices[pid]))

    async def _line(p, price_info, qty, cid):
        return {"unit_price": price_info["applicable_price"], "notes": [], "unit": "盒", "tier_note": ""}
    monkeypatch.setattr(cg, "resolve_line", _line)
    import poc_pharma.shared.margin_gate as mg
    import poc_pharma.shared.quota_gate as qg
    monkeypatch.setattr(mg, "margin_gate", AsyncMock(return_value=(None, [])))
    monkeypatch.setattr(qg, "doc_gate", AsyncMock(return_value=None))
    seen: dict[str, object] = {}
    real = cg.generate_contract_docx

    def _spy(data, path):
        seen["data"] = data
        return real(data, path)
    monkeypatch.setattr(cg, "generate_contract_docx", _spy)
    out = await cg.generate_contract("C1", ["P1", "P2"], [100, 3], output_dir=tmp_path)
    assert out.get("rx_excluded") == ["管制品A"] and out["total_amount"] == 30.0
    text = _docx_text(next(tmp_path.glob("*.docx")))
    assert "金额大写：人民币叁拾元整" in text and "管制品A" not in text
    assert "壹仟" not in text                       # 受管制品 100 件的任何金额都没进大写
