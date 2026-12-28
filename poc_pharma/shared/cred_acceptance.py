"""真凭证上线验收·本机自检：代码都写好、但没用真账号跑过的渠道 / 发布平台 / 海外 Lark，拿到凭证后先看这一份。

**只读本机**：只看这台机器上的配置（环境变量 / 本机加密凭证仓）、开关、最近的健康计数——
**不发任何对外消息、不连任何外部服务（包括平台与我们的中央）**。要真连平台核对，按每家验收文档里写的现有入口去点
（海外四通道的「连通自检」、粘贴凭证时的核对、发布平台的自检……），那些入口本来就有、各自的规矩不变。
只回配置项的**名字**（缺哪项）与是 / 否，绝不回任何令牌 / 密钥 / 号码的值。每一项读不到 → state=unknown（如实说读不到，不显示成「没配」）。
支付六家与发布授权中转只在中央（客户机看不到中央的商户号）→ 服务方后台另有一份（gateway/cred_acceptance_central）。
"""
from __future__ import annotations

import os
from typing import Any

DOC_DIR = "docs/真凭证验收"

# (代号, 名字, 分组, 验收文档文件名, 现有的连通 / 核对入口说明)
IM: tuple[tuple[str, str, str, str], ...] = (
    ("whatsapp", "WhatsApp", "WhatsApp.md", "系统页「渠道」→ WhatsApp →「连通自检」（会连 Meta 核对令牌）"),
    ("messenger", "Messenger", "Messenger.md", "系统页「渠道」→ Messenger →「连通自检」"),
    ("instagram", "Instagram", "Instagram.md", "系统页「渠道」→ Instagram →「连通自检」"),
    ("telegram", "Telegram", "Telegram.md", "系统页「渠道」→ Telegram →「连通自检」"),
    ("line", "LINE", "LINE.md", "系统页「渠道」→ LINE →「连接」粘贴凭证时先向平台核对一次才保存"),
    ("zalo", "Zalo", "Zalo.md", "系统页「渠道」→ Zalo →「连接」粘贴凭证时先核对"),
    ("slack", "Slack", "Slack.md", "系统页「渠道」→ Slack →「连接」粘贴凭证时先核对"),
    ("teams", "Teams", "Teams.md", "系统页「渠道」→ Teams →「连接」粘贴凭证时先核对"),
    ("dingtalk", "钉钉", "钉钉.md", "系统页「渠道」→ 钉钉 →「连接」粘贴凭证时先核对"),
)
IM_FLAGS = {"dingtalk": "FF_DINGTALK", "line": "FF_IM_MORE", "zalo": "FF_IM_MORE", "slack": "FF_IM_MORE", "teams": "FF_IM_MORE"}
PUBLISH: tuple[tuple[str, str, tuple[str, ...], str, str], ...] = (
    ("meta", "Meta 发布（Facebook 主页 / Instagram / Threads）", ("facebook", "instagram", "threads"), "Meta发布.md",
     "系统页「发布渠道」→ 对应平台 →「自检」"),
    ("tiktok", "TikTok", ("tiktok",), "TikTok.md", "系统页「发布渠道」→ TikTok →「自检」"),
    ("youtube", "YouTube", ("youtube",), "YouTube.md", "系统页「发布渠道」→ YouTube →「自检」"),
    ("bilibili", "B站", ("bilibili",), "B站.md", "系统页「发布渠道」→ B站 →「自检」"),
    ("kuaishou", "快手", ("kuaishou",), "快手.md", "系统页「发布渠道」→ 快手 →「自检」"),
    ("wechat_mp", "微信公众号", ("wechat_mp",), "公众号.md", "系统页「发布渠道」→ 微信公众号 →「自检」"),
)


def _flag(eid: Any, name: str) -> dict[str, Any] | None:
    try:
        from poc_pharma.shared import runtime_flags
        return {"name": name, "on": bool(runtime_flags.is_on_for(eid, name))}
    except Exception:  # noqa: BLE001
        return {"name": name, "on": None}


def _item(key: str, name: str, group: str, doc: str, selftest: str, **kw: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"key": key, "name": name, "group": group, "doc": f"{DOC_DIR}/{doc}", "selftest": selftest,
                           "configured": None, "state": "unknown", "missing": [], "flag": None, "callback_url": "",
                           "checks": [], "notes": []}
    out.update(kw)
    return out


def _unknown(it: dict[str, Any]) -> dict[str, Any]:
    it.update(configured=None, state="unknown", notes=[*it.get("notes", []), "这一项本机暂时读不到，请稍后再看"])
    return it


async def _im(eid: Any) -> list[dict[str, Any]]:
    out = []
    for key, name, doc, selftest in IM:
        it = _item(key, name, "im", doc, selftest)
        if key in IM_FLAGS:
            it["flag"] = _flag(eid, IM_FLAGS[key])
        try:
            from poc_pharma.channels.api import (
                channel_status,  # 本机状态：配没配齐 / 最近 24 小时健康计数 / 回调地址（不连平台）
            )
            st = await channel_status(key)
            it.update(configured=bool(st.get("configured")), state=str(st.get("state") or "unknown"),
                      missing=[str(x) for x in st.get("missing") or []], callback_url=str(st.get("callback_url") or ""),
                      checks=[{"label": "收发过消息（有最近一次正常的记录）", "ok": bool(st.get("last_ok_at"))}],
                      notes=[str(w) for w in st.get("warnings") or []])
            tr = st.get("trial") or {}
            if isinstance(tr, dict) and tr.get("on"):
                it["notes"].append("这个渠道还在试运行：只接待测试名单（隔离与演练 › 渠道试运行 里正式上线）")
        except Exception:  # noqa: BLE001
            _unknown(it)
        out.append(it)
    return out


async def _email(eid: Any) -> dict[str, Any]:
    it = _item("email", "邮件", "im", "邮件.md", "「渠道与数据 › 邮件」接入表单（保存前会连邮箱服务器核对一次）",
               flag=_flag(eid, "FF_EMAIL_CHANNEL"))
    try:
        from poc_pharma.channels import email_box
        from poc_pharma.shared import field_crypto
        enc = bool(field_crypto.encryption_on())
        it.update(configured=bool(email_box.configured()), missing=[str(x) for x in email_box.missing()],
                  checks=[{"label": "本机加密钥匙已配（没有钥匙邮件通道整个不运行）", "ok": enc}])
        it["state"] = "ok" if it["configured"] and enc else "off"
    except Exception:  # noqa: BLE001
        _unknown(it)
    return it


async def _sms(eid: Any) -> dict[str, Any]:
    it = _item("sms", "短信", "im", "短信.md", "「渠道与数据 › 短信」页顶状态；发一条给自己的号码走确认卡", flag=_flag(eid, "FF_SMS"))
    try:
        from poc_pharma.shared import sms
        tpls = 0
        try:
            tpls = len(sms.templates())
        except Exception:  # noqa: BLE001
            tpls = 0
        it.update(configured=bool(sms.configured()), missing=[str(x) for x in sms.missing()],
                  checks=[{"label": "登记了已审核的短信模板", "ok": tpls > 0},
                          {"label": "上行退订推送令牌已配（不配 = 上行退订地址不开放）", "ok": bool(os.getenv("SMS_UPLINK_TOKEN", "").strip())}])
        it["state"] = "ok" if it["configured"] and tpls > 0 else "off"
    except Exception:  # noqa: BLE001
        _unknown(it)
    return it


async def _publish(eid: Any) -> list[dict[str, Any]]:
    out = []
    raw: dict[str, Any] | None
    cred_key: dict[str, str] = {}
    try:
        from poc_pharma.channels import creds, publish_connect
        cred_key = dict(publish_connect.CRED_KEY)
        raw = {k: creds.public_view(v) for k, v in (await creds._raw(int(eid), publish=True)).items()} if eid else None
    except Exception:  # noqa: BLE001
        raw = None
    for key, name, plats, doc, selftest in PUBLISH:
        it = _item(key, name, "publish", doc, selftest)
        if raw is None:
            out.append(_unknown(it))
            continue
        checks = []
        for p in plats:
            c = raw.get(cred_key.get(p, ""))
            bad = isinstance(c, dict) and c.get("status") == "error"
            checks.append({"label": f"{p} 已授权连接" + ("（最近一次核对失败）" if bad else ""), "ok": bool(c) and not bad})
        it.update(configured=any(ch["ok"] for ch in checks), checks=checks)
        it["state"] = "ok" if all(ch["ok"] for ch in checks) else ("error" if any("失败" in ch["label"] for ch in checks)
                                                                   else "off")
        out.append(it)
    return out


async def _lark(eid: Any) -> dict[str, Any]:
    it = _item("lark", "海外 Lark", "lark", "海外Lark.md", "系统页「飞书集成」检查项 + 配置助手（Lark 英文后台·半自动步骤人点「已完成，继续」）")
    try:
        from poc_pharma.shared import feishu_domain, feishu_provision
        roles = await feishu_provision.all_configured()
        lark = feishu_domain.brand() == "Lark"
        it.update(configured=bool(roles), checks=[
            {"label": "域名指向 Lark 国际版（FEISHU_DOMAIN=larksuite.com）", "ok": lark},
            {"label": "至少一个 AI 同事的应用凭证已配（Nova 优先）", "ok": bool(roles)},
            {"label": "Nova 的应用凭证已配", "ok": "orchestrator" in roles}])
        it["missing"] = [] if lark else ["FEISHU_DOMAIN"]
        it["state"] = "ok" if roles and lark else "off"
    except Exception:  # noqa: BLE001
        _unknown(it)
    return it


async def report(eid: Any) -> dict[str, Any]:
    """全部平台的本机自检（只读·不出网）。"""
    items = [*(await _im(eid)), await _email(eid), await _sms(eid), *(await _publish(eid)), await _lark(eid)]
    return {"items": items, "local_only": True,
            "note": "只看本机配置、开关和最近的收发计数；不发任何消息、不连任何平台。要真连平台核对，按每项「selftest」写的现有入口去点。"}


__all__ = ["DOC_DIR", "IM", "PUBLISH", "report"]
