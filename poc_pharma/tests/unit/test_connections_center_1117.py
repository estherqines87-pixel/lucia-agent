# ruff: noqa: N802
"""连接中心——各家连接一页看状态（只调各模块原有状态接口函数·归一成同一个形状·只老板）。"""
from __future__ import annotations

import inspect
from typing import Any

import pytest

from poc_pharma import connections_api as cc

BOSS = {"user_id": 1, "enterprise_id": 7, "role": "boss", "name": "陈总"}


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from poc_pharma import crm_api, erp_api
    from poc_pharma.channels import api as ch
    from poc_pharma.channels import email_api, publish_connect, sms_api

    async def _ch(user):
        return {"channels": [
            {"key": "whatsapp", "name": "WhatsApp", "configured": True, "state": "ok", "reason": "", "warnings": [],
             "last_ok_at": 1.79e9},
            {"key": "telegram", "name": "Telegram", "configured": True, "state": "error", "reason": "访问令牌失效"},
            {"key": "line", "name": "LINE", "configured": False, "state": "off"}]}

    async def _pub(user):
        return {"platforms": [
            {"key": "facebook", "name": "Facebook", "available": True, "coming_soon": False,
             "connection": {"status": "ok", "connected_at": 1.78e9}},
            {"key": "tiktok", "name": "TikTok", "available": False, "coming_soon": True, "unavailable_reason": "审核中",
             "connection": None}]}

    async def _crm(user):
        return {"providers": [
            {"key": "hubspot", "name": "HubSpot", "available": True, "coming_soon": False,
             "connection": {"status": "needs_reauth", "data_as_of": "2026-11-16T09:00:00Z"}},
            {"key": "zoho", "name": "Zoho CRM", "available": True, "coming_soon": False, "connection": None}]}

    async def _erp(user):
        return {"items": [{"key": "xero", "name": "Xero", "state": "connected",
                           "kinds": [{"as_of": 100.0}, {"as_of": 200.0}]},
                          {"key": "kingdee", "name": "金蝶云星空", "state": "coming_soon", "reason": "试点未开"}]}

    async def _email(user):
        return {"configured": True, "available": True}

    async def _sms(user):
        return {"configured": True, "enabled": False}
    monkeypatch.setattr(ch, "channels_status", _ch)
    monkeypatch.setattr(publish_connect, "publish_options", _pub)
    monkeypatch.setattr(crm_api, "crm_connections", _crm)
    monkeypatch.setattr(erp_api, "erp_api_status", _erp)
    monkeypatch.setattr(email_api, "email_status", _email)
    monkeypatch.setattr(sms_api, "sms_status", _sms)
    return {}


def _items(out: dict[str, Any], group: str) -> dict[str, dict[str, Any]]:
    g = next(x for x in out["groups"] if x["key"] == group)
    return {it["key"]: it for it in g["items"]}


async def test_各组归一成同一个形状(fakes) -> None:
    out = await cc.connections_overview(user=BOSS)
    im = _items(out, "im")
    assert im["whatsapp"]["state"] == "connected" and im["whatsapp"]["last_ok_at"] == 1.79e9
    assert im["telegram"]["state"] == "attention" and "令牌" in im["telegram"]["detail"]
    assert im["line"]["state"] == "not_connected"
    pub = _items(out, "publish")
    assert pub["facebook"]["state"] == "connected" and pub["tiktok"]["state"] == "coming_soon"
    crm = _items(out, "crm")
    assert crm["hubspot"]["state"] == "attention" and "重新授权" in crm["hubspot"]["detail"]
    assert crm["zoho"]["state"] == "not_connected"
    erp = _items(out, "erp")
    assert erp["xero"]["state"] == "connected" and erp["xero"]["last_ok_at"] == 200.0
    assert erp["kingdee"]["state"] == "coming_soon"
    mail = _items(out, "mail")
    assert mail["email"]["state"] == "connected" and mail["sms"]["state"] == "off"
    assert out["total"]["attention"] == 2 and out["total"]["connected"] == 4
    assert all(it["page"] for g in out["groups"] for it in g["items"])               # 每一行都知道去哪页处理


async def test_某一组读不到_别的组照常_不当成没连(fakes, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import crm_api

    async def _boom(user):
        raise RuntimeError("db down")
    monkeypatch.setattr(crm_api, "crm_connections", _boom)
    out = await cc.connections_overview(user=BOSS)
    crm = next(g for g in out["groups"] if g["key"] == "crm")
    assert crm["items"] == [] and "读不到" in crm["read_error"] and "RuntimeError" not in crm["read_error"]
    assert _items(out, "im")["whatsapp"]["state"] == "connected"


def test_只老板_只调原有接口不新造判断() -> None:
    from poc_pharma.dashboard_api import _boss_only
    dep = inspect.signature(cc.connections_overview).parameters["user"].default
    assert getattr(dep, "dependency", None) is _boss_only
    src = inspect.getsource(cc)
    for fn in ("channels_status(user=user)", "publish_options(user=user)", "crm_connections(user=user)",
               "erp_api_status(user=user)", "email_status(user=user)", "sms_status(user=user)"):
        assert fn in src, fn
