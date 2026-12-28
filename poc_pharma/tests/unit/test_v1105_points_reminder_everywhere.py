"""余额提醒发到所有已接入的渠道 + 只积分口径。

客户侧：积分低于 2000 → 群（飞书值班群/企业微信群/老板放行的 Telegram 群）+ 私聊老板（飞书/企业微信/海外通道）
+ Dashboard；什么都没接的企业只有 Dashboard。中央托管企业由中央扣分处进它自己的 Dashboard。
"""
from __future__ import annotations

import asyncio
from typing import Any

import pytest

from poc_pharma.shared import ops_notify


class _Ad:
    def __init__(self, ok: bool = True) -> None:
        self.ok = ok

    def configured(self) -> bool:
        return self.ok


@pytest.fixture
def chans(monkeypatch):
    """记录各渠道发了什么；默认单租户、全部渠道接通。"""
    rec: dict[str, list] = {"oncall": [], "feishu": [], "wecom": [], "tg": [], "im": []}

    async def _oncall(text, eid=None, *, audience=""):
        rec["oncall"].append((text, eid, audience))
        return True

    async def _glob(eid):
        return True

    async def _bosses(eid=None):
        return [{"feishu_open_id": "ou_boss", "wecom_userid": "wb", "telegram_id": "777",
                 "whatsapp_id": "60123", "messenger_psid": "", "instagram_igsid": ""}]

    async def _dm(persona, oid, text):
        rec["feishu"].append((persona, oid))
        return True

    async def _wsend(uid, text):
        rec["wecom"].append(uid)
        return True

    async def _tg(cid, text, reply_to=""):
        rec["tg"].append(cid)
        return True

    async def _im(cid, text, **k):
        rec["im"].append(cid)
        return True

    from poc_pharma.channels import router, telegram
    from poc_pharma.feishu import group_post
    from poc_pharma.shared import secretary_outbox
    from poc_pharma.wecom import client as wc
    from poc_pharma.wecom import service as ws
    monkeypatch.setattr(ops_notify, "notify_oncall", _oncall)
    monkeypatch.setattr(secretary_outbox, "global_channel_ok", _glob)
    monkeypatch.setattr(ops_notify, "_boss_contacts", _bosses)
    monkeypatch.setattr(group_post, "dm_as_persona", _dm)
    monkeypatch.setattr(ws, "configured", lambda: True)
    monkeypatch.setattr(wc, "send_text", _wsend)
    monkeypatch.setattr(telegram, "send_text_to", _tg)
    monkeypatch.setattr(router, "send_to_chat", _im)
    monkeypatch.setattr(router, "adapter", lambda ch: _Ad(True))
    monkeypatch.delenv("WECOM_BOSS_USERID", raising=False)
    monkeypatch.delenv("TELEGRAM_ALERT_CHATS", raising=False)
    monkeypatch.setenv("TELEGRAM_GROUP_REPLY_CHATS", "-100200")
    return rec


async def test_all_connected_channels_get_the_reminder(chans) -> None:
    """Dashboard + 群 + 私聊：飞书私聊老板、企业微信私聊、Telegram 私聊与放行群、WhatsApp 私聊都发。"""
    assert await ops_notify.notify_boss_everywhere("🪫 积分余额不足：当前剩余 1,500 积分。") is True
    assert chans["oncall"] and chans["oncall"][0][2] == "boss", "Dashboard 通知中心（只给老板）+ 值班群/企微群"
    assert chans["feishu"] == [("orchestrator", "ou_boss")]
    assert chans["wecom"] == ["wb"]
    assert chans["tg"] == ["777", "-100200"]
    from poc_pharma.channels import base
    assert chans["im"] == [f"whatsapp-{base.sender_hash('whatsapp', '60123')}"]


async def test_nothing_connected_only_dashboard(chans, monkeypatch) -> None:
    """什么都没接：只有 Dashboard（notify_oncall 里的通知中心）。"""
    from poc_pharma.channels import router
    from poc_pharma.wecom import service as ws

    async def _no_bosses(eid=None):
        return [{"feishu_open_id": "", "wecom_userid": "", "telegram_id": "", "whatsapp_id": ""}]
    monkeypatch.setattr(ops_notify, "_boss_contacts", _no_bosses)
    monkeypatch.setattr(ws, "configured", lambda: False)
    monkeypatch.setattr(router, "adapter", lambda ch: _Ad(False))
    assert await ops_notify.notify_boss_everywhere("🪫 积分余额不足") is True
    assert chans["oncall"] and not chans["feishu"] and not chans["wecom"] and not chans["tg"] and not chans["im"]


async def test_hosted_enterprise_only_its_dashboard(chans, monkeypatch) -> None:
    """中央多租户的托管企业：只进它自己的 Dashboard，不走中央的即时通讯渠道。"""
    from poc_pharma.shared import secretary_outbox

    async def _not_home(eid):
        return False
    monkeypatch.setattr(secretary_outbox, "global_channel_ok", _not_home)
    await ops_notify.notify_boss_everywhere("🪫 积分余额不足", eid=7)
    assert chans["oncall"][0][1] == 7 and not chans["feishu"] and not chans["tg"] and not chans["im"]


async def test_customer_reminder_uses_everywhere_and_points_only(monkeypatch) -> None:
    """客户机：低于 2000 积分 → 走全渠道出口；话术只积分口径。"""
    from poc_pharma.shared import points_reminder
    got: list[str] = []

    async def _fetch():
        return {"balance": 1500, "ok": True}

    class _R:
        async def set(self, *a, **k):
            return True

        async def delete(self, *a):
            return 1

    async def _r():
        return _R()

    async def _every(text, eid=None):
        got.append(text)
        return True
    monkeypatch.setattr(points_reminder, "_is_instance", lambda: True)
    monkeypatch.setattr(points_reminder, "fetch_balance", _fetch)
    monkeypatch.setattr(ops_notify, "notify_boss_everywhere", _every)
    from poc_pharma.shared import webauth
    monkeypatch.setattr(webauth, "_get_redis", _r)
    monkeypatch.delenv("POINTS_REMIND_LEVELS", raising=False)
    assert await points_reminder.check_and_remind() is True
    assert got and "1,500 积分" in got[0]
    for bad in ("$", "美元", "美金", "USD", "token"):
        assert bad not in got[0]


async def test_hosted_enterprise_low_points_notice_from_central(monkeypatch) -> None:
    """中央扣分处：托管企业跌破 2000 → 进它自己的 Dashboard（同一条积分话术）；单租户不在这里重复提醒。"""
    from poc_pharma.shared import points, tenant
    got: list[tuple[Any, str]] = []

    async def _every(text, eid=None):
        got.append((eid, text))
        return True

    class _R:
        async def set(self, *a, **k):
            return True

        async def delete(self, *a):
            return 1

    async def _r():
        return _R()

    async def _vendor(*a, **k):
        return None
    monkeypatch.setattr(ops_notify, "notify_boss_everywhere", _every)
    from poc_pharma.shared import webauth
    monkeypatch.setattr(webauth, "_get_redis", _r)
    monkeypatch.setattr(points, "_low_points_alert", _vendor)
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: True)
    monkeypatch.delenv("POINTS_REMIND_LEVELS", raising=False)
    points._low_points_watch(7, 2100, 1900)
    await asyncio.sleep(0.05)
    assert got and got[0][0] == 7 and "1,900 积分" in got[0][1]
    got.clear()
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: False)
    points._low_points_watch(7, 2100, 1900)
    await asyncio.sleep(0.05)
    assert not got, "客户机自己跑 points_reminder，中央这里不重复"
