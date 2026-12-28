"""电商平台客服（淘宝 / 天猫、抖店、拼多多、Shopee、Lazada）——规则逐家写清 + 回复守卫 + 接入框架。

覆盖：五家规则齐全（资质 / 接口 / 平台硬规矩）/ 没有适配器 → 全部「即将开放」·不调任何平台 /
回复守卫：站外链接、邮箱、手机号（含 +86 / 国际号码）、微信 / QQ / WhatsApp 号、「加我微信」「线下交易」一律抹掉并补一句留在平台内沟通（三语）；
订单号这类纯数字串不误伤；不是这几家平台原样返回 / 文案三语。
"""
from __future__ import annotations

from poc_pharma.shared import ecom_kefu


def test_platform_rules_complete_and_coming_soon() -> None:
    st = {p["key"]: p for p in ecom_kefu.status()}
    assert set(st) == {"taobao", "douyin", "pdd", "shopee", "lazada"}
    for p in st.values():
        assert p["name"] and p["api"] and p["qualify"] and p["rules"]
        assert p["coming_soon"] and not p["available"]                                # 资质没办下来前不调任何平台


def test_guard_strips_offsite_contact() -> None:
    cases = [
        "有问题加我微信 abc_12345 详聊",
        "可以打我电话 138 0013 8000",
        "请联系 +86 13800138000",
        "联系 +60 12-345 6789 也行",
        "邮箱 sales@acme.example",
        "详情见 https://acme.example/item?id=1",
        "加QQ 123456789",
        "我们可以线下交易更便宜",
        "加我微信吧",
    ]
    for c in cases:
        out, hit = ecom_kefu.guard_reply("taobao", f"您好！{c}。谢谢")
        assert hit, c
        for bad in ("abc_12345", "13800138000", "138 0013 8000", "12-345", "sales@", "https://", "123456789", "线下交易", "加我微信"):
            assert bad not in out, (c, out)
        assert out.endswith(ecom_kefu.PLACEHOLDER["zh"])


def test_guard_keeps_normal_replies_and_order_numbers() -> None:
    text = "您的订单 202611150001 已发货，快递单号 YT1234567890，预计 2 天到。"
    assert ecom_kefu.guard_reply("pdd", text) == (text, False)
    assert ecom_kefu.guard_reply("whatsapp", "加我微信 abc12345") == ("加我微信 abc12345", False)   # 不是电商平台：不管
    out, hit = ecom_kefu.guard_reply("shopee", "Add me on WhatsApp +60 12-345 6789", lang="en")
    assert hit and out.endswith(ecom_kefu.PLACEHOLDER["en"]) and "345" not in out


def test_texts_have_en_ms() -> None:
    from poc_pharma.tests.unit.test_i18n_coverage_1013 import _cjk, _keys
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    texts = [v for p in ecom_kefu.PLATFORMS.values() for v in p.values()]
    miss = [m for m in dict.fromkeys(texts) if _cjk(m) and (m not in en or m not in ms)]
    assert not miss, miss
