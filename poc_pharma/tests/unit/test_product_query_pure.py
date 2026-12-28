"""product_query 纯函数测试（不连数据库）：_extract_stem / _group_stems。

这两个函数是"维C 命中多品类→反问"判定的底层依据，纯字符串处理，值得单测守护。
"""

from __future__ import annotations

from poc_pharma.agents.sales.capabilities.product_query import _extract_stem, _group_stems

# ── _extract_stem：去掉末尾 (优品)/（经典) 等括号修饰，取产品主干 ──

def test_extract_stem_removes_trailing_halfwidth_paren() -> None:
    assert _extract_stem("维生素C片 (优品)") == "维生素C片"
    assert _extract_stem("维C银翘片 (特惠)") == "维C银翘片"


def test_extract_stem_removes_trailing_fullwidth_paren() -> None:
    assert _extract_stem("维生素C片（经典）") == "维生素C片"


def test_extract_stem_no_paren_unchanged() -> None:
    assert _extract_stem("阿莫西林胶囊") == "阿莫西林胶囊"


def test_extract_stem_midstring_paren_not_removed() -> None:
    """只去【末尾】括号；中间的括号不动（锚定行尾）。"""
    assert _extract_stem("维C(优品)片") == "维C(优品)片"


def test_extract_stem_empty_and_none_safe() -> None:
    assert _extract_stem("") == ""
    assert _extract_stem(None) == ""  # type: ignore[arg-type]


# ── _group_stems：统计有几种不同主干，保序去重 ──

def test_group_stems_dedups_variants_to_two_groups() -> None:
    products = [
        {"product_name": "维生素C片 (优品)"},
        {"product_name": "维生素C片 (特惠)"},
        {"product_name": "维C银翘片"},
        {"product_name": "维C银翘片 (经典)"},
    ]
    assert _group_stems(products) == ["维生素C片", "维C银翘片"]


def test_group_stems_single_group() -> None:
    products = [
        {"product_name": "阿莫西林胶囊 (优品)"},
        {"product_name": "阿莫西林胶囊 (特惠)"},
    ]
    assert _group_stems(products) == ["阿莫西林胶囊"]


def test_group_stems_empty_list() -> None:
    assert _group_stems([]) == []


def test_group_stems_skips_empty_and_missing_names() -> None:
    products = [
        {"product_name": ""},
        {"product_name": "   "},
        {"other_key": "no name here"},
        {"product_name": "维生素C片"},
    ]
    assert _group_stems(products) == ["维生素C片"]


def test_group_stems_preserves_first_seen_order() -> None:
    products = [
        {"product_name": "乙药"},
        {"product_name": "甲药"},
        {"product_name": "乙药 (优品)"},
    ]
    assert _group_stems(products) == ["乙药", "甲药"]
