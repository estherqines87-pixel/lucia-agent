"""运维通知小件：发一条文本到 on-call 群。

复用 Alertmanager 告警桥同一个自定义机器人 webhook（FEISHU_ONCALL_WEBHOOK），
给「业务侧主动喊人」的场景用：台账死信入队、新审批单等。
总 fail-open：未配/网络炸 → 返回 False 绝不抛——通知失败不能反噬业务链路。
"""

from __future__ import annotations

import os
from typing import Any


async def notify_oncall(text: str, eid: object = None, *, audience: str = "") -> bool:
    """发文本到 on-call 群。任一渠道送达 → True；全渠道失败/异常 → False（不抛）。

    同时把告警推给 WorkBuddy 秘书（team→老板·独立于飞书 oncall webhook）。应用端队列入队成功也算「已送达」——原来只认
    webhook，没配 webhook 的客户（最常见配置）永远返回 False，调用方（如积分提醒）判「发送失败」删当日锁 → 同一条提醒
    一天重复弹最多 4 次。eid=多租户下的企业归属（单租户不用传）。FEISHU_ONCALL_WEBHOOK 是本机的值班群——中央多租户下只
    有中央自家企业的才发进去，托管企业的、归属不明的只进它自己的通知中心。audience 透传给通知中心（boss=只给老板·不传
    按类型判）。
    """
    if not text:
        return False
    sec_ok = False
    try:   # 推 WorkBuddy 秘书出站队列（即便没配飞书 oncall webhook 也推）
        from poc_pharma.shared import secretary_outbox
        _kw = {"audience": audience} if audience else {}   # 不传就不带（调用形状与原来一致）
        sec_ok = bool(await secretary_outbox.notify_secretary(text, "运维", eid=eid, **_kw))
    except Exception:  # noqa: BLE001
        pass
    hook = os.environ.get("FEISHU_ONCALL_WEBHOOK", "").strip()
    if not hook:
        return sec_ok
    try:
        from poc_pharma.shared import secretary_outbox
        if not await secretary_outbox.global_channel_ok(eid):
            return sec_ok
    except Exception:  # noqa: BLE001 - 判不了 = 不发进值班群（宁可少一条，绝不抄送别家）
        return sec_ok
    try:
        from poc_pharma.shared.http_client import get_client

        resp = await get_client().post(
            hook,
            json={"msg_type": "text", "content": {"text": text[:1800]}},
            timeout=6.0,
        )
        return (resp.status_code == 200) or sec_ok
    except Exception as exc:  # noqa: BLE001 - 通知挂了只记一行，绝不打断调用方
        print(f"[ops-notify] on-call 通知失败(忽略): {type(exc).__name__}")
        return sec_ok


async def _boss_contacts(eid: object = None) -> list[dict[str, Any]]:
    """本企业在职老板在各渠道的身份（自己的账号表·不调通讯录）。单租户 eid=None → 本机那一家。查不到 → []。"""
    try:
        from poc_pharma.db import db_client
        q = ("SELECT feishu_open_id, wecom_userid, whatsapp_id, telegram_id, messenger_psid, instagram_igsid "
             "FROM app_users WHERE role='boss' AND COALESCE(status,'active')='active'")
        async with db_client.get_connection() as conn:
            if eid is not None:
                rows = await conn.fetch(q + " AND enterprise_id=$1", int(eid))   # type: ignore[call-overload]
            else:
                rows = await conn.fetch(q)
        return [dict(r) for r in rows]
    except Exception:  # noqa: BLE001
        return []


async def notify_boss_everywhere(text: str, eid: object = None) -> bool:
    """给老板的提醒（积分不足 / 到期）发到**所有已接入的渠道**：
    - Dashboard 通知中心（一定有·只给老板）+ 飞书值班群 + 企业微信群机器人 / 私信（`notify_oncall` 原有那几路）；
    - 飞书私聊老板（Nova）、企业微信私聊（按账号绑定）、Telegram 私聊与老板放行过的 Telegram 群
      （`TELEGRAM_ALERT_CHATS`，没配用 `TELEGRAM_GROUP_REPLY_CHATS`）、WhatsApp / Messenger / Instagram 私聊
      （老板近 8 天在那条通道说过话才有回信地址；WhatsApp 超出 24 小时窗口时平台可能不让发）。
    什么都没接的企业只有 Dashboard。中央多租户：只有中央自家企业走这些即时通讯渠道，托管企业只进它自己的 Dashboard。
    文案由调用方给（只许积分口径）。任一处送达 → True；绝不抛。"""
    if not text:
        return False
    try:
        ok = bool(await notify_oncall(text, eid=eid, audience="boss"))
    except Exception:  # noqa: BLE001 - 绝不抛
        ok = False
    try:
        from poc_pharma.shared import secretary_outbox
        if not await secretary_outbox.global_channel_ok(eid):
            return ok
    except Exception:  # noqa: BLE001 - 判不了 = 不发即时通讯渠道（宁可少一条，绝不发错企业）
        return ok
    bosses = await _boss_contacts(eid)
    sent: set[str] = set()

    async def _try(tag: str, make: Any) -> None:
        """make=不带参数、返回协程的函数：判重之后才造协程（判重跳过的不留「从没 await」的协程）。"""
        nonlocal ok
        if tag in sent:
            return
        try:
            if await make():
                sent.add(tag)
                ok = True
        except Exception:  # noqa: BLE001
            pass

    wecom_dm_env = os.getenv("WECOM_BOSS_USERID", "").strip()   # notify_oncall 里已私信过这个人
    for b in bosses:
        oid = str(b.get("feishu_open_id") or "").strip()
        if oid.startswith("ou_"):
            from poc_pharma.feishu.group_post import dm_user  # 用他绑定所经的那个机器人发
            await _try(f"feishu:{oid}", lambda oid=oid: dm_user(oid, text))
        wu = str(b.get("wecom_userid") or "").strip()
        if wu and wu != wecom_dm_env:
            try:
                from poc_pharma.wecom import service as _ws
                if _ws.configured():
                    from poc_pharma.wecom import client as _wc
                    await _try(f"wecom:{wu}", lambda wu=wu: _wc.send_text(wu, text))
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
                if ch == "telegram":   # Telegram 私聊会话号就是用户 id，直接发
                    from poc_pharma.channels import telegram as _tg
                    await _try(f"telegram:{ext}", lambda ext=ext: _tg.send_text_to(ext, text))
                else:
                    cid = f"{ch}-{_cb.sender_hash(ch, ext)}"
                    await _try(f"{ch}:{ext}", lambda cid=cid: _cr.send_to_chat(cid, text))
        except Exception:  # noqa: BLE001
            pass
    try:   # Telegram 群：老板指定的提醒群；没指定就用老板放行过结果的群
        from poc_pharma.channels import router as _cr2
        ad = _cr2.adapter("telegram")
        if ad is not None and ad.configured():
            from poc_pharma.channels import telegram as _tg2
            raw = os.getenv("TELEGRAM_ALERT_CHATS", "").strip() or os.getenv("TELEGRAM_GROUP_REPLY_CHATS", "")
            for gid in [x.strip() for x in raw.split(",") if x.strip()]:
                await _try(f"telegram-group:{gid}", lambda gid=gid: _tg2.send_text_to(gid, text))
    except Exception:  # noqa: BLE001
        pass
    return ok


async def notify_vendor(text: str) -> bool:
    """发文本到【厂商】渠道（VENDOR_ONCALL_WEBHOOK）——【企业→厂商】的跨方消息专用。

    与 notify_oncall 的本质区别：
    - notify_oncall 发到【企业自己】的 on-call 群 + 老板私人秘书（实例内喊自己人）。
    - notify_vendor 发到【厂商】自己的 webhook，**绝不推给企业自己的飞书/秘书**——
      续费/充值申请是企业向厂商的请求，不能在企业内部打转（否则老板收到「请厂商跟进」=荒谬）。
    未配 VENDOR_ONCALL_WEBHOOK → 返回 False（调用方仍已 log_decision 留痕、可在审计/服务方后台看到）。
    总 fail-open：任何异常 → False，绝不抛。
    """
    if not text:
        return False
    # 中央配了运维值守应用 → 先由它发进飞书「运维告警」群；没配 / 找不到群 / 发不出 → 下面原路（逐字节照旧）。该模块只在中
    # 央（客户镜像出厂剥离）→ 客户机上导入不到 = 恒走原路。
    ops = _ops_bot()
    if ops is not None and ops.configured():
        try:
            if await ops.send(text):
                return True
        except Exception:  # noqa: BLE001
            pass
    hook = os.environ.get("VENDOR_ONCALL_WEBHOOK", "").strip()
    if hook:
        try:
            from poc_pharma.shared.http_client import get_client

            resp = await get_client().post(
                hook, json={"msg_type": "text", "content": {"text": text[:1800]}}, timeout=6.0)
            # 飞书自定义机器人令牌失效时也回 HTTP 200、正文 {"code":19001}（失效整月没人发现）→ 只有 HTTP 200 且正文 code==0 才算送
            # 达；正文不是 JSON 的（别家 webhook）按 HTTP 200 算。
            if resp.status_code == 200 and _webhook_body_ok(resp):
                return True
        except Exception as exc:  # noqa: BLE001
            print(f"[ops-notify] 厂商通知失败(忽略): {type(exc).__name__}")
    return await dm_ceo(text)




def _ops_bot() -> Any:
    """运维值守模块（只在中央·经中性接入点 shared/ops_watch）→ 模块；导入不到 → None。"""
    return None


def _webhook_body_ok(resp: Any) -> bool:
    try:
        body = resp.json()
    except Exception:  # noqa: BLE001
        return True
    return not isinstance(body, dict) or body.get("code", 0) in (0, "0", None)


async def dm_ceo(text: str) -> bool:
    """厂商告警的第二条路：不建自定义机器人，用配置助手里已配好的飞书应用，以机器人身份**私信**厂商本人（open_id）。

    只在 env `VENDOR_ONCALL_FEISHU_OPEN_ID` 配了才走（**只配在中央这台**：中央的企业#1 就是厂商本人；
    客户机绝不配——notify_vendor「绝不推给企业自己的飞书」的边界靠这一条守住，.env.example 不列它）。
    凭证走 FeishuClient 的回退链（env 没配 → 配置助手存的主应用凭证）。任何异常 → False，绝不抛。
    """
    # 借 Nova 身份私信 这条临时通道默认关——厂商告警平时只在服务方后台看，紧急的等运维值守应用建好后进私密运维群。要临时恢复：
    # 中央 .env 设 VENDOR_ALERT_DM=1。
    if os.environ.get("VENDOR_ALERT_DM", "0").strip() != "1":
        return False
    oid = os.environ.get("VENDOR_ONCALL_FEISHU_OPEN_ID", "").strip()
    if not oid.startswith("ou_") or not text:
        return False
    try:
        import json as _json

        from poc_pharma.feishu.client import FeishuClient

        fc = FeishuClient(mock_mode=False)
        r = await fc.call_api(
            "POST", "/im/v1/messages?receive_id_type=open_id",
            {"receive_id": oid, "msg_type": "text",
             "content": _json.dumps({"text": text[:1800]}, ensure_ascii=False)})
        ok = isinstance(r, dict) and r.get("code") == 0   # 别写 `or -1`：成功码 0 是假值
        if not ok:
            print(f"[ops-notify] 厂商飞书私信被拒(忽略): code={r.get('code') if isinstance(r, dict) else '?'}")
        return ok
    except Exception as exc:  # noqa: BLE001
        print(f"[ops-notify] 厂商飞书私信失败(忽略): {type(exc).__name__}")
        return False
