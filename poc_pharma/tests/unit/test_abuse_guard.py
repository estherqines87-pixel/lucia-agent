# ruff: noqa: N802
"""安全巡检 S3：攻击与滥用检测（abuse_guard）行为锁——阈值封禁、自动解封、白名单不封、429 执行、计数口径。"""
from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from poc_pharma.shared import abuse_guard, error_signatures
from poc_pharma.tests.unit.patrol_fake_redis import FakeRedis

PUBLIC_IP = "101.32.18.7"   # 必须是真公网段（203.0.113.0/24 等文档段在 ipaddress 里算私网）


@pytest.fixture()
def r(monkeypatch):
    fake = FakeRedis()

    async def _get():
        return fake

    monkeypatch.setattr(abuse_guard, "_get_redis", _get)
    monkeypatch.setattr(error_signatures, "_get_redis", _get)
    monkeypatch.delenv("FF_ABUSE_GUARD", raising=False)
    monkeypatch.delenv("ABUSE_WHITELIST_IPS", raising=False)
    abuse_guard._cache.clear()
    sent: list[tuple[str, str]] = []

    async def _alert(title, detail, key):
        sent.append((title, detail))

    monkeypatch.setattr(abuse_guard, "_alert", _alert)
    fake.sent = sent
    return fake


async def test_同一公网IP登录失败达阈值即临时封禁(r):
    now = 1_000_000.0
    for _ in range(29):
        out = await abuse_guard.note("login_fail", ip=PUBLIC_IP, now=now)
        assert not out["banned_ip"]
    out = await abuse_guard.note("login_fail", ip=PUBLIC_IP, now=now)
    assert out["banned_ip"] is True
    assert await abuse_guard.is_banned(ip=PUBLIC_IP)
    ttl = await r.ttl(f"abuse:ban:ip:{PUBLIC_IP}")
    assert 0 < ttl <= 1800, "封禁必须带 TTL（到点自动解封）"
    assert r.sent and r.sent[0][0].startswith("🔴 安全｜"), "封禁要即时告警（安全最高优先级）"
    assert PUBLIC_IP not in r.sent[0][1], "告警里的 IP 必须打码"


async def test_封禁到期自动解封(r):
    assert await abuse_guard.ban_ip(PUBLIC_IP, 1800, "login_fail")
    assert await abuse_guard.is_banned(ip=PUBLIC_IP)
    r.exp[f"abuse:ban:ip:{PUBLIC_IP}"] = time.time() - 1      # 模拟 TTL 到点
    abuse_guard._cache.clear()
    assert not await abuse_guard.is_banned(ip=PUBLIC_IP)


@pytest.mark.parametrize("ip", ["127.0.0.1", "::1", "10.1.2.3", "172.18.0.1", "192.168.1.9", "", "unknown"])
async def test_回环私网空IP永不被封(r, ip):
    for _ in range(200):
        await abuse_guard.note("login_fail", ip=ip)
        await abuse_guard.note("unauth_scan", ip=ip)
    assert not await abuse_guard.ban_ip(ip, 60, "unauth_scan")
    assert not await abuse_guard.is_banned(ip=ip)
    assert not [k for k in r.kv if k.startswith("abuse:ban:ip:")]


async def test_运维白名单IP永不被封(r, monkeypatch):
    monkeypatch.setenv("ABUSE_WHITELIST_IPS", "198.51.100.20, 198.51.100.21")
    for _ in range(100):
        await abuse_guard.note("unauth_scan", ip="198.51.100.21")
    assert not await abuse_guard.is_banned(ip="198.51.100.21")


async def test_账号被爆破达阈值临时锁定且只存哈希(r):
    acct = "13800138000"
    for _ in range(20):
        await abuse_guard.note("login_fail", account=acct)
    assert await abuse_guard.is_banned(account=acct)
    assert not any(acct in k for k in r.kv), "Redis 键里不得出现账号明文"
    assert all(acct not in d for _t, d in r.sent), "告警里账号要打码"


async def test_计数只认固定种类(r):
    await abuse_guard.note("whatever_kind", ip=PUBLIC_IP)
    await abuse_guard.note("inj_hit")
    hour_keys = [k for k in r.kv if k.startswith("abuse:cnt:")]
    assert hour_keys
    for k in hour_keys:
        assert set(r.kv[k]) <= set(error_signatures.SEC_KINDS)
    assert "whatever_kind" not in str(r.kv)


async def test_导出到限流线后限流且只告警不封号(r):
    acct = "boss@example.com"
    now = 2_000_000.0
    for _ in range(5):
        assert not await abuse_guard.over_limit("export_bulk", account=acct, now=now)
        await abuse_guard.note("export_bulk", account=acct, now=now)
    assert await abuse_guard.over_limit("export_bulk", account=acct, now=now)
    assert not await abuse_guard.is_banned(account=acct)
    assert len(r.sent) == 1


async def test_关闭总开关后不计数不封(r, monkeypatch):
    monkeypatch.setenv("FF_ABUSE_GUARD", "0")
    for _ in range(100):
        await abuse_guard.note("login_fail", ip=PUBLIC_IP)
    assert not await abuse_guard.is_banned(ip=PUBLIC_IP)


def test_真实来源IP优先取隧道头():
    req = SimpleNamespace(headers={"cf-connecting-ip": PUBLIC_IP}, client=SimpleNamespace(host="172.18.0.1"))
    assert abuse_guard.client_ip(req) == PUBLIC_IP
    req2 = SimpleNamespace(headers={}, client=SimpleNamespace(host="172.18.0.1"))
    assert abuse_guard.client_ip(req2) == "172.18.0.1"


class _Req:
    def __init__(self, path: str, ip: str = PUBLIC_IP, cf: bool = True):
        self.headers = {"cf-connecting-ip": ip} if cf else {}
        self.client = SimpleNamespace(host="172.18.0.1")
        self.url = SimpleNamespace(path=path)


async def test_被封IP访问主服务直接429(r):
    import poc_pharma.main as m
    await abuse_guard.ban_ip(PUBLIC_IP, 600, "unauth_scan")
    called = []

    async def _next(_req):
        called.append(1)
        return SimpleNamespace(status_code=200)

    resp = await m._abuse_guard_mw(_Req("/api/version"), _next)
    assert resp.status_code == 429
    assert not called, "被封来源不得进入业务路由"
    assert "访问过于频繁" in resp.body.decode()


async def test_公网扫描404计数而内部调用不计(r):
    import poc_pharma.main as m

    async def _404(_req):
        return SimpleNamespace(status_code=404)

    await m._abuse_guard_mw(_Req("/wp-login.php"), _404)
    await m._abuse_guard_mw(_Req("/wp-login.php", cf=False), _404)
    import asyncio
    await asyncio.sleep(0.05)
    keys = [k for k in r.kv if k.startswith("abuse:w:unauth_scan:ip:")]
    assert keys and all(PUBLIC_IP in k for k in keys), "只数公网（带隧道头）的扫描请求"


async def test_会话过期的401不算扫描(r):
    import poc_pharma.main as m

    async def _401(_req):
        return SimpleNamespace(status_code=401)

    await m._abuse_guard_mw(_Req("/api/dashboard/notify-center"), _401)
    import asyncio
    await asyncio.sleep(0.05)
    assert not [k for k in r.kv if k.startswith("abuse:w:unauth_scan")]


async def test_登录对被封账号返回429且不验密码(r, monkeypatch):
    from fastapi import HTTPException

    from poc_pharma import dashboard_api as d

    async def _not_locked(*_a):
        return False

    async def _never(*_a, **_k):
        raise AssertionError("被封账号不应再去验密码")

    monkeypatch.setattr(d, "_login_locked", _not_locked)
    monkeypatch.setattr(d.webauth, "authenticate", _never)
    await abuse_guard.ban_account("victim@example.com", 600, "login_fail")
    req = SimpleNamespace(headers={}, client=SimpleNamespace(host="172.18.0.1"))
    body = d.AuthLoginBody(account="victim@example.com", password="x" * 8)
    with pytest.raises(HTTPException) as ei:
        await d.auth_login(req, SimpleNamespace(), body)
    assert ei.value.status_code == 429


async def test_对外客服被封来源429(r):
    from poc_pharma.agents.concierge import service as cs
    await abuse_guard.ban_ip(PUBLIC_IP, 600, "ann_probe")

    async def _next(_req):
        raise AssertionError("被封来源不得进入客服")

    resp = await cs._abuse_ban(_Req("/chat"), _next)
    assert resp.status_code == 429


# ══════════ 对外通道（WhatsApp/Messenger/Instagram/Telegram 公共模式）══════════
async def test_对外通道同一发信人刷量被屏蔽且只存哈希(r):
    raw_id = "+60123456789"
    hits = [await abuse_guard.channel_inbound("whatsapp", raw_id, now=3_000_000.0) for _ in range(40)]
    assert hits[0] is False and any(hits), "刷量超阈值后应拦（不进 AI）"
    abuse_guard._cache.clear()
    assert await abuse_guard.channel_inbound("whatsapp", raw_id, now=3_000_000.0)
    blob = str(r.kv) + str(r.sent)
    assert raw_id not in blob and "60123456789" not in blob, "绝不存原始手机号/用户名"
    assert r.sent and "对外通道" in r.sent[-1][0]


async def test_不同发信人互不连坐(r):
    for _ in range(40):
        await abuse_guard.channel_inbound("telegram", "user_a", now=3_000_000.0)
    assert not await abuse_guard.channel_inbound("telegram", "user_b", now=3_000_000.0)


async def test_通道名不合规或种类不对一律不计(r):
    assert abuse_guard.sender_key("Whats App", "x") == ""
    assert not await abuse_guard.channel_inbound("../evil", "x")
    out = await abuse_guard.note_channel("whatsapp", "login_fail", "x")
    assert out["acct_n"] == 0
    assert not [k for k in r.kv if k.startswith("abuse:w:")]


async def test_对外通道套话超阈值屏蔽该发信人(r):
    for _ in range(8):
        await abuse_guard.note_channel("messenger", "ann_probe", "psid-1")
    assert await abuse_guard.channel_inbound("messenger", "psid-1")
    assert not any("psid-1" in k for k in r.kv)
