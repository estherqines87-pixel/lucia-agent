"""CF 隧道自动化：未配→None(回退手工)；配齐+API 成功→返回连接器令牌。"""
from __future__ import annotations

import asyncio

from poc_pharma.shared import cf_tunnel


def test_not_configured_returns_none(monkeypatch):
    for k in ("CF_API_TOKEN", "CF_ACCOUNT_ID", "CF_ZONE_ID"):
        monkeypatch.delenv(k, raising=False)
    assert cf_tunnel.configured() is False
    assert asyncio.run(cf_tunnel.provision_tunnel("demo1")) is None


class _Resp:
    def __init__(self, d):
        self._d = d

    def json(self):
        return self._d


class _Cli:
    async def post(self, url, headers=None, json=None, timeout=None):  # noqa: A002
        if url.endswith("/cfd_tunnel"):
            return _Resp({"success": True, "result": {"id": "TID", "token": "CONNTOK"}})
        return _Resp({"success": True, "result": {}})    # dns_records

    async def put(self, url, headers=None, json=None, timeout=None):  # noqa: A002
        return _Resp({"success": True})


class _CliIngressFail:
    async def post(self, url, headers=None, json=None, timeout=None):  # noqa: A002
        return _Resp({"success": True, "result": {"id": "TID", "token": "CONNTOK"}})

    async def put(self, url, headers=None, json=None, timeout=None):  # noqa: A002
        return _Resp({"success": False, "errors": [{"message": "no perm"}]})   # ingress 失败


def test_ingress_fail_returns_none(monkeypatch):
    """ingress/DNS 步骤失败 → 返回 None 回退手工（不报半成品成功）。"""
    monkeypatch.setenv("CF_API_TOKEN", "t")
    monkeypatch.setenv("CF_ACCOUNT_ID", "a")
    monkeypatch.setenv("CF_ZONE_ID", "z")
    from poc_pharma.shared import http_client
    monkeypatch.setattr(http_client, "get_client", lambda: _CliIngressFail())
    assert asyncio.run(cf_tunnel.provision_tunnel("demo1")) is None


def test_success_returns_connector(monkeypatch):
    monkeypatch.setenv("CF_API_TOKEN", "t")
    monkeypatch.setenv("CF_ACCOUNT_ID", "a")
    monkeypatch.setenv("CF_ZONE_ID", "z")
    monkeypatch.setenv("BASE_DOMAIN", "example.com")
    from poc_pharma.shared import http_client
    monkeypatch.setattr(http_client, "get_client", lambda: _Cli())
    out = asyncio.run(cf_tunnel.provision_tunnel("demo1"))
    assert out["connector_token"] == "CONNTOK"
    assert out["hostname"] == "demo1.example.com"
    assert out["tunnel_id"] == "TID"
