"""说明见下方代码。"""
from __future__ import annotations

import pytest

from poc_pharma.shared import output_reviewer as orv


@pytest.mark.parametrize("reply,out", [
    ("这款单价 12 元，库存充足。", "这款单价为 12 元，库存充足。"),
    ("报价 1200，含税。", "报价：1,200，含税。"),
    ("price 12 per box", "The price is 12 per box."),
    ("协议价：12,345.50", "协议价 12345.5"),
    ("单价 ¥88.00", "单价 ¥88"),
])
def test_reviewer_rewording_price_not_added(reply: str, out: str) -> None:
    # E11 后价格红线认「价格用语 + 只写数字」整段，审查员只改措辞时整段文字不同、数没变 → 不能判成新加价格作废审查稿
    assert not (orv._price_marks(out) - orv._price_marks(reply))


@pytest.mark.parametrize("reply,out", [
    ("这款库存充足。", "这款单价 12 元，库存充足。"),
    ("单价 12 元", "单价 15 元"),
    ("报价 1200", "报价 1200，批量价 1100"),
    ("price 12", "price 120"),
])
def test_reviewer_real_new_price_still_caught(reply: str, out: str) -> None:
    assert orv._price_marks(out) - orv._price_marks(reply)


def test_price_keys_grouping_and_decimals() -> None:
    assert orv._price_keys("¥1,200") == {"1200"}
    assert orv._price_keys("€1.500,00") == {"1500"}
    assert orv._price_keys("₹1,20,000") == {"120000"}
    assert orv._price_keys("12.50 元") == {"12.5"}
    assert orv._price_keys("１２００元") == {"1200"}


def test_reviewer_removing_price_still_sensitive() -> None:
    # 尊重审查员删价格（只会更严）：改成比数以后，删掉价格依旧被认出
    assert orv._price_marks("单价 12 元，库存充足") - orv._price_marks("库存充足")
