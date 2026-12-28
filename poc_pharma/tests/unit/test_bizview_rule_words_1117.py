# ruff: noqa: N802
"""老板原话词 → 业务视图的机器字段 / 来源（C6「一句话改规矩」送来的是原话）。

原来 C6 把「针对验收状态·以客户签字的验收单为准」原样交给 C1：来源词一律「不认识这个来源」（规矩立不起来），
字段词被归成「文字说明」类（按错的类别判底线）。现在 validate_rule / authority_for 先翻词；底线照旧：
客户聊天当不了金额 / 状态的依据、价格只认系统与进销存。
"""
from __future__ import annotations

import pytest

from poc_pharma.shared import bizview_policy as p


@pytest.mark.parametrize(("word", "field", "cls"), [
    ("验收状态", "accepted_at", "status"), ("验收标准", "acceptance_criteria", "terms"),
    ("开票金额", "invoice_amount", "money"), ("开票", "invoiced_at", "status"), ("回款金额", "payment_amount", "money"),
    ("回款", "paid_at", "status"), ("单价", "price", "price"), ("合同金额", "amount", "money"), ("库存", "stock", "qty"),
    ("项目进度", "status", "status"), ("账期", "payment_terms", "terms"),
    ("status", "status", "status"), ("unit_price", "unit_price", "price"),   # 已是机器名 → 原样
])
def test_字段词(word, field, cls):
    assert p.field_from_words(word) == field and p.field_class(p.field_from_words(word)) == cls


def test_类别名原样():
    assert p.field_from_words("money") == "money" and "money" in p.PLATFORM_AUTHORITY   # validate_rule 按类别名处理


@pytest.mark.parametrize(("word", "src"), [
    ("客户签字的验收单", "doc"), ("盖章的合同", "doc"), ("金蝶里的出库单", "erp:kingdee"), ("用友", "erp:yonyou"),
    ("AutoCount", "erp:autocount"), ("SQL Account", "erp:sqlaccount"), ("ERP", "erp:*"), ("财务软件", "erp:*"),
    ("Salesforce", "crm:salesforce"), ("纷享销客", "crm:fxiaoke"), ("CRM", "crm:*"), ("Shopee 后台", "ecom:shopee"),
    ("我们系统里的记录", "lucia"), ("负责人确认", "human"), ("客户在微信里说的", "chat:*"),
    ("doc", "doc"), ("erp:*", "erp:*"),                                       # 已合规 → 原样
])
def test_来源词(word, src):
    assert p.source_from_words(word) == src


def test_一句话规矩能立起来_老板原话存进note():
    r = p.validate_rule({"type": "authority", "field": "验收状态", "prefer": "客户签字的验收单", "order": ["客户签字的验收单"],
                         "text": "以后验收都以客户签字为准", "origin": "chat"})
    assert r["field"] == "accepted_at" and r["class"] == "status" and r["prefer"] == ["doc"]
    assert r["order"] == ["doc"] and r["note"] == "以后验收都以客户签字为准"


@pytest.mark.parametrize(("field", "src", "why"), [
    ("金额", "客户在微信里说的", "客户聊天"), ("项目进度", "客户说的", "客户聊天"), ("单价", "盖章的合同", "价格只认"),
])
def test_底线照旧_翻了词也抬不上去(field, src, why):
    with pytest.raises(p.RuleError) as ei:
        p.validate_rule({"type": "authority", "field": field, "prefer": src})
    assert why in str(ei.value)


def test_认不出的词照旧人话报错():
    with pytest.raises(p.RuleError) as ei:
        p.validate_rule({"type": "authority", "field": "金额", "prefer": "隔壁老王"})
    assert "不认识这个来源" in str(ei.value)


def test_整族来源显示不带星号():
    assert p.source_label("erp:*") == "进销存 / 财务" and p.source_label("erp:kingdee") == "进销存 / 财务（金蝶）"
