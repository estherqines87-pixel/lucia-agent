"""安全层回归锁：登录限流真实 IP、body 上限。

新安全层零专属测试。这里钉死关键契约：
- 登录限流按【账号】始终生效，按【IP】只在拿到头里真实 per-user IP 时生效（防隧道常量 IP 全公司连累）；
- body 上限 concierge/gateway/worker 值对齐自家多模态上限（防发图/扫描件误伤）。
"""
from __future__ import annotations

from unittest.mock import MagicMock

from poc_pharma import dashboard_api
from poc_pharma.shared import body_limit


# ── 登录限流：真实 IP 提取 ──
def _req(headers: dict | None = None, client_host: str = "127.0.0.1"):
    r = MagicMock()
    r.headers = headers or {}
    r.client = MagicMock()
    r.client.host = client_host
    return r


def test_real_login_ip_prefers_cf_header():
    # 经隧道来的真实源 IP 在 cf-connecting-ip
    r = _req({"cf-connecting-ip": "1.2.3.4"}, client_host="10.0.0.1")
    assert dashboard_api._real_login_ip(r) == "1.2.3.4"


def test_real_login_ip_forwarded_for_first_hop():
    r = _req({"x-forwarded-for": "5.6.7.8, 10.0.0.1"}, client_host="10.0.0.1")
    assert dashboard_api._real_login_ip(r) == "5.6.7.8"


def test_real_login_ip_empty_when_only_socket_peer():
    # 核心：没有可信头 → 返回空（绝不用隧道常量 socket 对端 IP，否则全公司一把锁）
    r = _req({}, client_host="172.18.0.5")
    assert dashboard_api._real_login_ip(r) == ""


# ── 登录限流：键构造 ──
async def test_login_keys_account_always_ip_only_when_present():
    # 有账号无 IP → 只有账号键（隧道常量 IP 场景，不按 IP 锁全公司）
    ks = await dashboard_api._login_keys("boss@x.com", "")
    assert any("acct:" in k for k in ks)
    assert not any("ip:" in k for k in ks)
    # 有真实 IP → 账号键 + IP 键都在
    ks2 = await dashboard_api._login_keys("boss@x.com", "1.2.3.4")
    assert any("acct:" in k for k in ks2) and any("ip:" in k for k in ks2)


async def test_login_keys_empty_account_no_acct_key():
    ks = await dashboard_api._login_keys("   ", "")
    assert ks == []


# ── body 上限：值对齐多模态，防误伤 ──
def test_body_limits_aligned_with_multimodal():
    # 网关/worker ≥ 自家 31MB PDF 的 base64 膨胀(~41MB)——扫描件/多图不被中央挡掉
    assert body_limit.GATEWAY_BODY_BYTES >= 41 * 1024 * 1024
    assert body_limit.WORKER_BODY_BYTES >= 41 * 1024 * 1024
    # Ann：公网 /chat 收回小上限（防大 body 缓冲打满），/ask（转发多模态）单独放 42MB
    assert body_limit.CONCIERGE_BODY_BYTES <= 1 * 1024 * 1024        # 公网面小
    assert body_limit.CONCIERGE_ASK_BODY_BYTES >= 41 * 1024 * 1024   # /ask 发图不被 413
