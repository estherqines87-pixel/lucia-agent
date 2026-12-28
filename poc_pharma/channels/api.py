"""老板面板「接入通道」：WhatsApp / Messenger / Instagram / Telegram 的真状态 + 一键登记回调。

状态三态（绝不摆设）：off=凭证没配齐（灰·未开通）/ ok=已接通 / error=最近令牌失效·发送失败·验签连败（异常）。
只回 env **名字**（给安装同事看缺哪项）与回调地址，绝不回任何令牌/密钥的值。
挂法与 price_api 同款（main.py `app.router.routes.extend`）；鉴权复用 dashboard_api 的老板专属依赖。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from poc_pharma.channels import base
from poc_pharma.channels import router as chrouter
from poc_pharma.dashboard_api import _boss_only

router = APIRouter()

_DOCS = {
    "whatsapp": "Meta 开发者后台 → 应用 → WhatsApp → API 设置",
    "messenger": "Meta 开发者后台 → 应用 → Messenger → Messenger API 设置",
    "instagram": "Meta 开发者后台 → 应用 → Instagram → 使用 Instagram 登录的 API 设置",
    "telegram": "Telegram 里找 @BotFather → /newbot",
    "dingtalk": "钉钉开发者后台 → 应用开发 → 企业内部应用 → 创建应用 → 添加「机器人」能力（消息接收模式选 Stream 模式）",
    "line": "LINE Developers → Provider → Messaging API channel",
    "zalo": "Zalo for Developers → 应用 → Official Account API",
    "slack": "api.slack.com/apps → Create New App → Event Subscriptions + OAuth & Permissions",
    "teams": "Azure 门户 → Azure Bot → 配置（Microsoft App ID / 客户端密码）+ Teams 频道",
}


async def _connections() -> dict[str, dict[str, Any]]:
    """一键授权的连接（creds.py·不含令牌）。多租户/查不到企业 → 空。"""
    try:
        from poc_pharma.channels import creds
        from poc_pharma.shared import tenant
        if tenant.is_multi_tenant_sync():
            return {}
        eid = await tenant.own_eid()
        return await creds.load_all_public(int(eid)) if eid else {}
    except Exception:  # noqa: BLE001
        return {}


async def _trial(key: str) -> dict[str, Any]:
    from poc_pharma.channels.connect import trial_view
    return await trial_view(key)


async def channel_status(key: str, conns: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    ad = chrouter.adapter(key)
    configured = bool(ad and ad.configured())
    relay = base.relay_mode(key)
    snap = await base.health_snapshot(key)
    state, reason = base.judge_state(configured, snap["counts"], snap["last_err"], snap["last_ok"])
    accounts = ad.accounts() if (ad and configured) else []
    modes = {a: base.mode_for(key, a) for a in accounts} or {"": base.mode_for(key)}
    warnings: list[str] = []
    if configured and "public" in modes.values() and not base.env("CHANNEL_HUMAN_CONTACT"):
        warnings.append("还没设置人工联系方式——平台要求自动回复要给客户找真人的途径，现在只能请客户留电话或邮箱")
    if key == "whatsapp" and configured and "staff" in modes.values():
        warnings.append("WhatsApp 现在是对内模式：平台条款不允许把通用 AI 助手当号码的主要功能，号码有被限制的风险；"
                        "团队派活建议改用 Telegram，WhatsApp 留给客户咨询")
    # 计费只按积分：对外客服不再单独开通，原来「对外模式要先开通客服」那条提示随付费开通门一起删了
    if configured and not relay and getattr(ad, "needs_callback", True) and not ad.callback_url():
        warnings.append("还没有本机公网地址，平台回调地址暂时生成不了")
    if key == "whatsapp" and configured and not base.env("WHATSAPP_REENGAGE_TEMPLATE"):
        warnings.append("未设置跟进模板：客户超过 24 小时没说话后，AI 的回复会发不出去（会提醒你）")
    counts = {k: int(v) for k, v in snap["counts"].items() if k in base.HEALTH_KINDS}
    return {
        "key": key, "name": base.CHANNEL_NAMES[key], "configured": configured, "state": state,
        "reason": reason, "modes": modes, "missing": ad.missing() if ad else [],
        # 一键授权（中继）接入：平台回调落在服务商中心，本机不需要也不展示回调地址
        "callback_url": (ad.callback_url() if ad and not relay else ""), "counts_24h": counts,
        "last_ok_at": snap["last_ok"], "warnings": warnings, "where": _DOCS.get(key, ""),
        "unbound_policy": base.unbound_policy(key),
        "connection": (conns if conns is not None else await _connections()).get(key),
        # 试运行状态（前端渠道行显示「试运行中·真客户暂不回复」）
        "trial": await _trial(key),
        # 钉钉 Stream 连接状态等（适配器自带·不含凭证）
        **(ad.extra_status() if ad is not None and hasattr(ad, "extra_status") else {}),
    }


@router.get("/api/dashboard/channels")
async def channels_status(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """全部 IM 通道的状态（老板专属）：海外四通道 + 的钉钉 / LINE / Zalo / Slack / Teams。"""
    conns = await _connections()
    return {"channels": [await channel_status(k, conns) for k in base.CHANNELS]}


@router.post("/api/dashboard/channels/{key}/register")
async def channels_register(key: str, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """一键登记回调：Telegram=setWebhook；WhatsApp/Messenger/Instagram=订阅应用到号/主页的消息事件。
    确定性按钮（不经 AI）；没配齐 → 409 人话。"""
    if key not in base.CHANNELS:
        raise HTTPException(status_code=404, detail="没有这个通道")
    ad = chrouter.adapter(key)
    if ad is None or not ad.configured():
        raise HTTPException(status_code=409, detail="这个通道的凭证还没配齐，请先按「怎么开通」填好再点")
    ok, note = await ad.register()
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("channel_register", channel=key, ok=ok)
    except Exception:  # noqa: BLE001
        pass
    return {"ok": ok, "note": note}
