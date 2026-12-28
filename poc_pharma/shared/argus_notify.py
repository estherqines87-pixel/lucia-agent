"""Argus 的推送：只给老板。

渠道（任一送达即 True·绝不抛）：
  1. Dashboard 通知中心 + 右上角轻提示：来源 argus、只进老板桶（`notify_secretary(..., audience="boss", boss_private=True)`）——
     **不进** WorkBuddy 拉取 / 秘书主动汇报 / 企微群机器人（那些渠道老板以外的人也可能看到）；
  2. 飞书私聊：Argus 自己的机器人（`argus_bot.send_to_boss`）；没配 → 借老板绑定所经的那个机器人发（`group_post.dm_user`），
     正文开头「【Argus · 安全值守】」；
  3. 企业微信私聊（老板账号上绑的 userid）、WhatsApp / Telegram / Messenger / Instagram 私聊（老板近 8 天在那条通道说过话才有回信地址）。
**不发**：值班群、Telegram 群、任何群。中央多租户：托管企业只进它自己的 Dashboard；中央自家企业才走即时通讯渠道。
文案只许积分口径，不出现模型名 / 厂商名 / 技术词（调用方给的就是人话）。
"""
from __future__ import annotations

from typing import Any

SIGN = "【Argus · 安全值守】"
# 即时通讯渠道的署名按老板跟 Argus 说话的语言出（argus_bot.boss_lang·没记录=中文）。提醒正文是巡查引擎的中文固定文字——
# 不机翻；英 / 马署名后面多一句说明「详情是中文，完整内容在 Lucia 的安全值守页」。Dashboard 里的通知照旧中文（界面按词典翻）。
SIGNS: dict[str, str] = {
    "zh": SIGN,
    "en": "[Argus · Security Watch] Security alert (details in Chinese below; full view on the Security Watch page in Lucia): ",
    "ms": "[Argus · Pengawal Keselamatan] Amaran keselamatan (butiran dalam bahasa Cina di bawah; paparan penuh di halaman "
          "Pengawal Keselamatan dalam Lucia): ",
}


def sign_for(lang: str) -> str:
    return SIGNS.get(lang) or SIGN


async def _dashboard(eid: Any, text: str) -> bool:
    try:
        from poc_pharma.shared import secretary_outbox, tenant
        target = eid
        if target is None and await tenant.is_multi_tenant():
            return False
        return bool(await secretary_outbox.notify_secretary(text, from_agent="argus", eid=target,
                                                            audience="boss", boss_private=True))
    except Exception:  # noqa: BLE001
        return False


async def _bosses(eid: Any) -> list[dict[str, Any]]:
    """本企业在职老板在各渠道的身份（自己的账号表·不调通讯录）+ user_id（按人取署名语言）。查不到 → []。"""
    try:
        from poc_pharma.db import db_client
        from poc_pharma.shared import tenant
        q = ("SELECT user_id, feishu_open_id, wecom_userid, whatsapp_id, telegram_id, messenger_psid, instagram_igsid "
             "FROM app_users WHERE role='boss' AND COALESCE(status,'active')='active'")
        async with db_client.get_connection() as conn:
            if await tenant.is_multi_tenant():
                if eid is None:
                    return []
                rows = await conn.fetch(q + " AND enterprise_id=$1", int(eid))
            else:
                rows = await conn.fetch(q)
        return [dict(r) for r in rows]
    except Exception:  # noqa: BLE001
        try:   # 老库少列：退回原来那份查询（不带 user_id·署名用中文）
            from poc_pharma.shared import ops_notify, tenant
            return await ops_notify._boss_contacts(eid if await tenant.is_multi_tenant() else None)
        except Exception:  # noqa: BLE001
            return []


async def _lang_of(boss: dict[str, Any]) -> str:
    try:
        from poc_pharma.shared import argus_bot
        return await argus_bot.boss_lang(boss["user_id"]) if boss.get("user_id") is not None else "zh"
    except Exception:  # noqa: BLE001
        return "zh"


async def deliver(eid: Any, text: str, *, severity: str = "", dashboard: bool = True) -> bool:
    """推一条给老板。eid=企业（单租户可 None）。返回是否至少一处送达。"""
    text = (text or "").strip()
    if not text:
        return False
    ok = await _dashboard(eid, text) if dashboard else False
    try:
        from poc_pharma.shared import secretary_outbox
        if not await secretary_outbox.global_channel_ok(eid):
            return ok          # 托管企业：只有它自己的 Dashboard
    except Exception:  # noqa: BLE001
        return ok
    sent: set[str] = set()

    async def _try(tag: str, make: Any) -> None:
        nonlocal ok
        if tag in sent:
            return
        try:
            if await make():
                sent.add(tag)
                ok = True
        except Exception:  # noqa: BLE001
            pass

    bosses = await _bosses(eid)
    # 飞书：Argus 自己的机器人优先（按老板的 union_id / 它记下的 open_id 发）；没配 → 借绑定机器人（署名 Argus）
    own_bot = False
    try:
        from poc_pharma.shared import argus_bot
        own_bot = await argus_bot.configured()
        if own_bot:
            n = await argus_bot.send_to_boss(eid, text, sign=sign_for)
            if n:
                ok = True
                sent.add("feishu")
    except Exception:  # noqa: BLE001
        own_bot = False
    for b in bosses:
        signed = sign_for(await _lang_of(b)) + text
        oid = str(b.get("feishu_open_id") or "").strip()
        if oid.startswith("ou_") and "feishu" not in sent:
            from poc_pharma.feishu.group_post import dm_user
            await _try(f"feishu:{oid}", lambda oid=oid: dm_user(oid, signed))
        wu = str(b.get("wecom_userid") or "").strip()
        if wu:
            try:
                from poc_pharma.wecom import service as _ws
                if _ws.configured():
                    from poc_pharma.wecom import client as _wc
                    await _try(f"wecom:{wu}", lambda wu=wu: _wc.send_text(wu, signed))
            except Exception:  # noqa: BLE001
                pass
        try:
            from poc_pharma.channels import base as _cb
            from poc_pharma.channels import router as _cr
            for ch, col in (("whatsapp", "whatsapp_id"), ("telegram", "telegram_id"),
                            ("messenger", "messenger_psid"), ("instagram", "instagram_igsid")):
                ext = str(b.get(col) or "").strip()
                if not ext:
                    continue
                ad = _cr.adapter(ch)
                if ad is None or not ad.configured():
                    continue
                if ch == "telegram":
                    from poc_pharma.channels import telegram as _tg
                    await _try(f"telegram:{ext}", lambda ext=ext: _tg.send_text_to(ext, signed))
                else:
                    cid = f"{ch}-{_cb.sender_hash(ch, ext)}"
                    await _try(f"{ch}:{ext}", lambda cid=cid: _cr.send_to_chat(cid, signed))
        except Exception:  # noqa: BLE001
            pass
    return ok


__all__ = ["SIGN", "SIGNS", "deliver", "sign_for"]
