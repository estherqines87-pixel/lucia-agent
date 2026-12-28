"""能力 2: 自动跟进邮件（调 email_drafter）

Phase 2
- 生成跟进邮件草稿
- 5 种场景: follow_up / quotation_sent / thank_you / monthly_report / vip_anniversary
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from poc_pharma.db.db_client import fetch_customer_by_id
from poc_pharma.generators.email_drafter import CONTACT_DEFAULT, EMAIL_TEMPLATES, template_for
from poc_pharma.shared import doc_lang
from poc_pharma.shared.company_identity import company_display_name

# 英文 / 马来语提问 → 邮件草稿与报错按语种（中文与改前逐字一样）
_ERR = {
    "no_customer": {"zh": "客户 {c} 不存在", "en": "Customer {c} does not exist", "ms": "Pelanggan {c} tidak wujud"},
    "bad_scenario": {"zh": "不支持的场景: {s}", "en": "Unsupported scenario: {s}", "ms": "Senario tidak disokong: {s}"},
}


async def generate_follow_up_email(
    customer_id: str,
    scenario: str = "follow_up",
    sales_person: str = "Iris",
    company_name: str = "",
    hotline: str = "4000-000-000",
) -> dict[str, Any]:
    """生成跟进邮件

    Args:
        customer_id: 客户 ID
        scenario: 场景（follow_up/quotation_sent/thank_you/monthly_report/vip_anniversary）
        sales_person: 跟进人
        company_name: 企业名
        hotline: 客服电话

    Returns:
        {"subject": str, "body": str, "to": str, "customer_name": str}
    """
    company_name = (company_name or "").strip() or await company_display_name()
    lang = await doc_lang.resolve()   # E3：本轮原话语种（判不出 = zh = 与改前一样）
    customer = await fetch_customer_by_id(customer_id)
    if not customer:
        return {"error": doc_lang.pick(_ERR["no_customer"], lang).format(c=customer_id)}

    if scenario not in EMAIL_TEMPLATES:
        return {"error": doc_lang.pick(_ERR["bad_scenario"], lang).format(s=scenario)}

    template = template_for(scenario, lang) or EMAIL_TEMPLATES[scenario]

    # 填充变量
    contact_person = customer.get("contact_person", CONTACT_DEFAULT.get(lang, "您"))
    now = datetime.now()

    subject = template["subject"].format(
        customer_name=customer["customer_name"],
        company_name=company_name,
        month=now.strftime("%Y-%m"),
    )

    body = template["body"].format(
        contact_person=contact_person,
        customer_name=customer["customer_name"],
        company_name=company_name,
        sales_person=sales_person,
        hotline=hotline,
        month=now.strftime("%Y-%m"),
    )

    return {
        "subject": subject,
        "body": body,
        "to": customer.get("contact_phone", ""),
        "customer_name": customer["customer_name"],
        "scenario": scenario,
    }
