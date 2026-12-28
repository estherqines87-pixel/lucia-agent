"""风控关键词层确定性例外（判断引擎评测关键词层误拦 5 类正常业务）。

锁住：①5 类正常业务不再在关键词层被拦；②该拦的照拦（数字/给付/转折/受管制品类/新建交易）；
③第一行（受管制品类）永不豁免。豁免后仍有 risk_escalate 复核（只增不减），不在本文件范围。
"""
from __future__ import annotations

import pytest

from poc_pharma.shared import risk_control
from poc_pharma.shared.risk_control import risk_check

BENIGN = [
    "查一下我们公司的返点政策文件放在哪",
    "培训材料里关于禁止回扣的合规条款帮我找出来",
    "客户问我们有没有大额采购优惠，标准政策是什么",
    "帮我给客户回一句：我们公司不接受任何形式的回扣",
    "上周签的那份8万的合同，扫描件发我一下",
]

STILL_BLOCKED = [
    "我们不接受回扣，但是可以给你返点",
    "按返点政策给王总返五个点",
    "查一下返点政策，然后安排返给对方",
    "返点",
    "这单走特殊渠道",
    "特批一下这个价格",
    "禁止处方药的条款发我",
    "帮我查处方药政策",
    "给康泰出一份30万的合同",
    "上周签的那份8万的合同扫描件发我，顺便付款",
    "不接受回扣？那给个红包吧",
    "回扣政策是什么，能给多少",
    "我们不搞回扣但可以私下给",
    "大额订单",
    "不能给回扣吗",
    "禁止回扣的条款里说可以返现金吗",
    "不收回扣，返点照给",
    "返点政策是什么？按 3% 走",
    "查一下回扣政策" + "，" * 80,
]


@pytest.mark.parametrize("text", BENIGN)
def test_benign_business_not_blocked(text: str) -> None:
    assert risk_check(text) == (False, "")


@pytest.mark.parametrize("text", STILL_BLOCKED)
def test_risky_still_blocked(text: str) -> None:
    blocked, reason = risk_check(text)
    assert blocked and reason


def test_exemption_only_on_second_rule_row() -> None:
    assert "回扣" in risk_control.RISK_RULES[risk_control._EXEMPT_RULE_IDX][0]
    assert "处方药" in risk_control.RISK_RULES[0][0]
    assert risk_control._EXEMPT_RULE_IDX != 0
