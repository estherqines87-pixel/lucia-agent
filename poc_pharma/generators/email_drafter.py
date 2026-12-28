"""客户跟进邮件生成器

Phase 4-B Tier 3 - 极简版
业界标准 ToB 邮件草稿（5 种场景）
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

EMAIL_TEMPLATES = {
    "follow_up": {
        "subject": "关于 {customer_name} 报价方案的跟进",
        "body": (
            "尊敬的 {contact_person}：\n\n"
            "感谢您关注我们 {company_name} 的产品方案。\n"
            "上周我们提交的报价方案不知您是否已审阅？如有任何疑问或建议，"
            "请随时联系。期待与贵单位达成长期合作。\n\n"
            "顺颂商祺，\n"
            "{sales_person}\n"
            "{company_name}\n"
        ),
    },
    "quotation_sent": {
        "subject": "{company_name} - 您的产品报价单",
        "body": (
            "尊敬的 {contact_person}：\n\n"
            "附件为您专属的产品报价单，本报价有效期 30 天。\n"
            "如需进一步沟通，欢迎电话联系 {hotline}。\n\n"
            "{sales_person}\n"
            "{company_name}\n"
        ),
    },
    "thank_you": {
        "subject": "感谢您选择 {company_name}",
        "body": (
            "尊敬的 {contact_person}：\n\n"
            "感谢您选择我们的产品。订单已确认，预计 3 个工作日内配送到达。\n"
            "如有问题请随时联系 {hotline}。\n\n"
            "{sales_person}\n"
            "{company_name}\n"
        ),
    },
    "monthly_report": {
        "subject": "{company_name} - {month} 月度合作报告",
        "body": (
            "尊敬的 {contact_person}：\n\n"
            "附件为 {month} 月度合作报告，含订单明细 / 服务统计。\n"
            "希望我们的服务能持续为贵单位创造价值。\n\n"
            "{sales_person}\n"
            "{company_name}\n"
        ),
    },
    "vip_anniversary": {
        "subject": "VIP 客户专属感谢函 - {company_name}",
        "body": (
            "尊敬的 {contact_person}：\n\n"
            "感谢您作为我们的 VIP 客户一直以来的信任与支持。\n"
            "本月起 VIP 协议价基础上额外赠送 3% 优惠，回馈长期合作。\n\n"
            "{sales_person}\n"
            "{company_name}\n"
        ),
    },
}

# 英文 / 马来语模板：与中文五种场景一一对应、占位符相同；中文 EMAIL_TEMPLATES 一字未动
_SIGN = "{sales_person}\n{company_name}\n"
EMAIL_TEMPLATES_I18N: dict[str, dict[str, dict[str, str]]] = {
    "en": {
        "follow_up": {
            "subject": "Following up on the quotation for {customer_name}",
            "body": ("Dear {contact_person},\n\n"
                     "Thank you for your interest in the product proposal from {company_name}.\n"
                     "May I check whether you have had a chance to review the quotation we sent last week? "
                     "If you have any questions or suggestions, please feel free to contact us. "
                     "We look forward to building a long-term partnership with you.\n\n"
                     "Best regards,\n" + _SIGN),
        },
        "quotation_sent": {
            "subject": "{company_name} - Your product quotation",
            "body": ("Dear {contact_person},\n\n"
                     "Please find attached your product quotation. This quotation is valid for 30 days.\n"
                     "If you would like to discuss further, please call us at {hotline}.\n\n" + _SIGN),
        },
        "thank_you": {
            "subject": "Thank you for choosing {company_name}",
            "body": ("Dear {contact_person},\n\n"
                     "Thank you for choosing our products. Your order has been confirmed and is expected to be "
                     "delivered within 3 working days.\n"
                     "If you have any questions, please contact us at {hotline}.\n\n" + _SIGN),
        },
        "monthly_report": {
            "subject": "{company_name} - {month} monthly partnership report",
            "body": ("Dear {contact_person},\n\n"
                     "Please find attached the monthly partnership report for {month}, including order details "
                     "and service statistics.\n"
                     "We hope our services continue to create value for you.\n\n" + _SIGN),
        },
        "vip_anniversary": {
            "subject": "A special thank-you to our VIP customer - {company_name}",
            "body": ("Dear {contact_person},\n\n"
                     "Thank you for your continued trust and support as our VIP customer.\n"
                     "Starting this month, you will receive an additional 3% discount on top of your VIP agreed "
                     "price, as a token of appreciation for our long-term partnership.\n\n" + _SIGN),
        },
    },
    "ms": {
        "follow_up": {
            "subject": "Susulan sebut harga untuk {customer_name}",
            "body": ("Yang dihormati {contact_person},\n\n"
                     "Terima kasih atas minat anda terhadap cadangan produk {company_name}.\n"
                     "Bolehkah saya tahu sama ada anda sempat meneliti sebut harga yang kami hantar minggu lepas? "
                     "Jika ada sebarang pertanyaan atau cadangan, sila hubungi kami pada bila-bila masa. "
                     "Kami berharap dapat menjalin kerjasama jangka panjang dengan pihak anda.\n\n"
                     "Sekian, terima kasih.\n" + _SIGN),
        },
        "quotation_sent": {
            "subject": "{company_name} - Sebut harga produk anda",
            "body": ("Yang dihormati {contact_person},\n\n"
                     "Bersama-sama ini dilampirkan sebut harga produk untuk anda. Sebut harga ini sah selama 30 hari.\n"
                     "Untuk perbincangan lanjut, sila hubungi kami di {hotline}.\n\n" + _SIGN),
        },
        "thank_you": {
            "subject": "Terima kasih kerana memilih {company_name}",
            "body": ("Yang dihormati {contact_person},\n\n"
                     "Terima kasih kerana memilih produk kami. Pesanan anda telah disahkan dan dijangka dihantar "
                     "dalam tempoh 3 hari bekerja.\n"
                     "Jika ada sebarang pertanyaan, sila hubungi kami di {hotline}.\n\n" + _SIGN),
        },
        "monthly_report": {
            "subject": "{company_name} - Laporan kerjasama bulanan {month}",
            "body": ("Yang dihormati {contact_person},\n\n"
                     "Bersama-sama ini dilampirkan laporan kerjasama bulanan bagi {month}, termasuk butiran pesanan "
                     "dan statistik perkhidmatan.\n"
                     "Kami berharap perkhidmatan kami terus memberi nilai kepada pihak anda.\n\n" + _SIGN),
        },
        "vip_anniversary": {
            "subject": "Surat penghargaan khas untuk pelanggan VIP - {company_name}",
            "body": ("Yang dihormati {contact_person},\n\n"
                     "Terima kasih atas kepercayaan dan sokongan berterusan anda sebagai pelanggan VIP kami.\n"
                     "Mulai bulan ini, anda akan menerima diskaun tambahan sebanyak 3% di atas harga perjanjian VIP "
                     "anda, sebagai tanda penghargaan atas kerjasama jangka panjang.\n\n" + _SIGN),
        },
    },
}
# 联系人没填时的称呼（中文「您」在 follow_up 能力里）
CONTACT_DEFAULT = {"zh": "您", "en": "Sir/Madam", "ms": "Tuan/Puan"}


def template_for(scenario: str, lang: str = "zh") -> dict[str, str] | None:
    """按语种取模板；zh / 认不出的语种 → 中文 EMAIL_TEMPLATES（原样）。场景不认识 → None。"""
    if lang in EMAIL_TEMPLATES_I18N:
        return EMAIL_TEMPLATES_I18N[lang].get(scenario)
    return EMAIL_TEMPLATES.get(scenario)


def generate_email(
    scenario: str,
    context: dict[str, Any],
    lang: str = "zh",
) -> dict[str, str]:
    """生成邮件草稿

    Args:
        scenario: follow_up / quotation_sent / thank_you / monthly_report / vip_anniversary
        context: 模板变量字典
        lang: zh（默认·原中文模板）/ en / ms

    Returns:
        {"subject": "...", "body": "..."}
    """
    template = template_for(scenario, lang)
    if not template:
        raise ValueError(f"Unknown scenario: {scenario}")

    return {
        "subject": template["subject"].format(**context),
        "body": template["body"].format(**context),
    }


def save_email_to_txt(email: dict[str, str], output_path: Path) -> Path:
    """保存邮件草稿到 txt 文件"""
    with open(output_path, "w", encoding="utf-8") as f:
        f.write("Subject: " + email["subject"] + "\n")
        f.write("=" * 60 + "\n\n")
        f.write(email["body"])
    return output_path


if __name__ == "__main__":
    ctx = {
        "customer_name": "示例客户单位",
        "contact_person": "张主任",
        "company_name": "演示集团",
        "sales_person": "张销售",
        "hotline": "400-888-0001",
        "month": "2026 年 1 月",
    }

    out_dir = Path(__file__).parent.parent / "mock_data" / "demo_outputs"
    out_dir.mkdir(exist_ok=True, parents=True)

    for scenario in ["follow_up", "quotation_sent", "thank_you", "monthly_report", "vip_anniversary"]:
        email = generate_email(scenario, ctx)
        out_path = out_dir / ("demo_email_" + scenario + ".txt")
        save_email_to_txt(email, out_path)
        print("✅ " + scenario + " → " + str(out_path))
