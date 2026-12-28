"""知识库加载器测试：verified/shareable_external/example 门控 + 文档渲染 + 结构性省略。"""

from __future__ import annotations

import pytest

import poc_pharma.jinnang.product_knowledge as pk
from poc_pharma.jinnang.product_knowledge import (
    _DOC_PLACEHOLDER,
    get_product_knowledge,
    has_clinical,
    knowledge_for_doc,
    render_facts_block,
)

# ── 用受控数据测门控逻辑（不依赖 YAML 内容）──

@pytest.fixture
def kb(monkeypatch: pytest.MonkeyPatch):
    data = {
        "甲药": {  # 已核实 + 可外露 + 有临床
            "verified": True, "shareable_external": True,
            "selling_points": ["卖点A"], "indications": ["适应症A"],
            "clinical_data": [{"claim": "有效率高", "source": "说明书"}],
            "brand_story": "品牌故事A",
        },
        "乙药": {  # 已核实 + 可外露 + 无临床（演示结构性省略）
            "verified": True, "shareable_external": True,
            "selling_points": ["卖点B"], "indications": [], "clinical_data": [],
        },
        "丙处方药": {  # 已核实 但 不可外露（处方药）
            "verified": True, "shareable_external": False,
            "selling_points": ["须资质采购"], "clinical_data": [{"claim": "x", "source": "y"}],
        },
        "丁未核实": {  # 未核实
            "verified": False, "shareable_external": True, "selling_points": ["不该被用"],
        },
    }
    monkeypatch.setattr(pk, "_cache", data)
    return data


def test_verified_shareable_returns_entry(kb) -> None:
    assert get_product_knowledge("甲药", external=True) is not None


def test_unverified_returns_none(kb) -> None:
    assert get_product_knowledge("丁未核实", external=True) is None


def test_rx_not_shareable_external_gated(kb) -> None:
    """处方药 shareable_external=false：对外调用→None（价格红线安全默认，不外露临床）。"""
    assert get_product_knowledge("丙处方药", external=True) is None
    # 内部调用可见
    assert get_product_knowledge("丙处方药", external=False) is not None


def test_unknown_returns_none(kb) -> None:
    assert get_product_knowledge("不存在", external=True) is None


def test_normalize_strips_suffix(kb) -> None:
    assert get_product_knowledge("甲药 (优品)", external=True) is not None


def test_render_facts_omits_empty_clinical(kb) -> None:
    """结构性省略：无临床数据→事实块里【没有临床小标题】，杜绝诱导补全。"""
    block = render_facts_block(kb["乙药"])
    assert "卖点B" in block
    assert "临床" not in block  # 无临床数据 → 整段省略


def test_render_facts_no_price(kb) -> None:
    """合规：事实块永不含价格符号/字样。"""
    block = render_facts_block(kb["甲药"])
    for tok in ("¥", "￥", "元", "批发价", "出厂价"):
        assert tok not in block


def test_has_clinical(kb) -> None:
    assert has_clinical(kb["甲药"]) is True
    assert has_clinical(kb["乙药"]) is False


def test_knowledge_for_doc_found(kb) -> None:
    d = knowledge_for_doc("甲药", external=True)
    assert d["selling"] == "卖点A"
    assert d["indication"] == "适应症A"


def test_knowledge_for_doc_missing_uses_placeholder(kb) -> None:
    """无核实知识→占位'—（待药企核实）'，绝不空白伪装、绝不编。"""
    d = knowledge_for_doc("不存在", external=True)
    assert d["selling"] == _DOC_PLACEHOLDER
    assert d["indication"] == _DOC_PLACEHOLDER


def test_knowledge_for_doc_rx_external_placeholder(kb) -> None:
    """处方药对外→门控→占位（不外露临床/卖点）。"""
    d = knowledge_for_doc("丙处方药", external=True)
    assert d["selling"] == _DOC_PLACEHOLDER


# ── 针对随仓库发布的样例 YAML 的冒烟（确认样例确实安全）──
