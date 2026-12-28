"""电商平台客服：淘宝 / 天猫、抖店、拼多多、Shopee、Lazada——平台规则逐家写清 + 回复守卫 + 接入框架。

为什么没有直接接上：这几家的「买家消息」接口全都要**服务商 / 合作伙伴资质**，多数还要求程序部署在平台指定的云上（聚石塔 / 抖音云 / 指定环境），
客户或我方办下来之前调不了；**绝不做千牛 / 飞鸽 / 商家后台的模拟点击**（平台条款明令禁止，封的是客户的店）。所以这一版做的是：
  1. 规则表 `PLATFORMS`（界面直接显示）：要什么资质、消息接口在哪个开放平台、平台对客服回复的硬规矩、首次响应考核；
  2. **回复守卫 `guard_reply(platform, text)`**——平台一致明令禁止的内容在发出前抹掉：引导站外交易 / 留微信·QQ·手机号·邮箱 / 站外链接
     （淘宝、拼多多、抖店、Shopee、Lazada 都把「引导买家脱离平台」列为违规、会扣分甚至封店）。AI 客服（Ann 对外面）的回复以后接这些平台时一律先过它；
  3. 接入框架：`ADAPTERS`（每家实现统一通道层的适配器接口：解析买家消息 → InboundMessage、发回复）——资质办下来的那一家写适配器登记进来即可，
     入站之后走统一通道层的对外面（Ann·注入防护·价格红线 rx_scrub·刷量与预算闸），与 WhatsApp / LINE 同一条链路。
现在 `ADAPTERS` 为空：界面显示「即将开放」，不调任何平台。
"""
from __future__ import annotations

import re
from typing import Any

PLATFORMS: dict[str, dict[str, Any]] = {
    "taobao": {"name": "淘宝 / 天猫", "api": "淘宝开放平台（客服 / 消息类接口）",
               "qualify": "要入驻淘宝开放平台成为服务商、应用通过审核，程序部署在聚石塔（阿里云指定环境）；店铺在服务市场订购授权。",
               "rules": "不得引导买家站外交易，不得发微信 / QQ / 手机号等站外联系方式与站外链接；平台考核客服响应时长。"},
    "douyin": {"name": "抖店", "api": "抖店开放平台（飞鸽客服开放能力）",
               "qualify": "要成为抖店开放平台服务商、应用通过审核，按要求部署在抖音云或指定环境；商家授权后才能收发买家消息。",
               "rules": "不得引导站外交易或发站外联系方式 / 链接；平台考核 3 分钟回复率等服务指标。"},
    "pdd": {"name": "拼多多", "api": "拼多多开放平台（多多客服相关接口）",
            "qualify": "要在拼多多开放平台成为服务商（ISV）、应用通过审核，部署在平台指定的云环境；商家授权后使用。",
            "rules": "严禁引导买家脱离平台交易、发站外联系方式；客服响应时长纳入店铺考核。"},
    "shopee": {"name": "Shopee", "api": "Shopee Open Platform（卖家聊天接口）",
               "qualify": "要成为 Shopee Open Platform 合作伙伴（Partner）并开通聊天接口权限，店铺授权给应用后使用。",
               "rules": "禁止引导买家站外交易、发站外联系方式与链接；聊天回复率与回复时长计入卖家表现。"},
    "lazada": {"name": "Lazada", "api": "Lazada Open Platform（IM 接口）",
               "qualify": "要在 Lazada Open Platform 注册开发者、申请 IM 接口权限并通过审核，店铺授权给应用后使用。",
               "rules": "禁止引导买家站外交易、发站外联系方式与链接；回复率与回复时长计入店铺指标。"},
}

# 回复守卫（平台一致禁止的站外引导）。只抹不加：抹掉的位置换成一句中性提示。
_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"https?://\S+|www\.\S+", re.I),
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    re.compile(r"(?<!\d)(?:\+?\d{2,3}[\s-]?)?1[3-9]\d[\s-]?\d{4}[\s-]?\d{4}(?!\d)"),          # 中国手机号（含 +86）
    re.compile(r"\+\d{1,3}[\s-]?\d{2,4}[\s-]?\d{3,4}[\s-]?\d{3,4}(?!\d)"),                     # 其它国际号码（带 + 才算·纯数字串多半是订单号）
    re.compile(r"(加|添加|联系|私聊|搜)?\s*(微信|威信|VX|V信|wx|weixin|wechat|QQ|扣扣|whatsapp|line|telegram)\s*[号:：]?\s*[A-Za-z0-9_-]{5,}",
               re.I),
    re.compile(r"(加|添加|联系|私聊)\s*(我的?)?\s*(微信|威信|VX|V信|QQ|扣扣|whatsapp|line|telegram)", re.I),
    re.compile(r"(线下|私下|站外|平台外)\s*(交易|转账|付款|下单|联系)"),
)
PLACEHOLDER = {"zh": "（如需进一步沟通，请继续在本平台聊天窗口联系我们）",
               "en": "(For further help, please keep chatting with us here on the platform.)",
               "ms": "(Untuk bantuan lanjut, sila terus berbual dengan kami di platform ini.)"}

ADAPTERS: dict[str, Any] = {}


def guard_reply(platform: str, text: str, lang: str = "zh") -> tuple[str, bool]:
    """(处理后的回复, 有没有抹掉东西)。不是这几家电商平台 → 原样。"""
    if platform not in PLATFORMS or not text:
        return text, False
    out = text
    hit = False
    for p in _PATTERNS:
        out, n = p.subn("", out)
        hit = hit or n > 0
    if not hit:
        return text, False
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"\n{3,}", "\n\n", out).strip(" ，,。;；:：\n")
    tail = PLACEHOLDER.get(lang, PLACEHOLDER["zh"])
    return (f"{out}\n{tail}" if out else tail), True


def status() -> list[dict[str, Any]]:
    """各平台：规则 + 能不能用（现在全是「即将开放」·有了适配器且凭证齐才是可用）。"""
    out = []
    for key, p in PLATFORMS.items():
        ad = ADAPTERS.get(key)
        ready = bool(ad is not None and ad.configured())
        out.append({"key": key, **p, "available": ready, "coming_soon": not ready})
    return out
