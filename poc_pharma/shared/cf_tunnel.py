"""Cloudflare 隧道自动化（私有化·自助开通🥉）：开通时程序化建隧道 + 配子域 + 拿连接器令牌。

省掉「手工在 CF 后台给每家建隧道」。开通时调 `provision_tunnel("demo1")` →
建 cfd_tunnel + 配 ingress(hostname→localhost:8000) + 建 DNS CNAME → 返回连接器令牌；
客户机 install.sh 拿这令牌起隧道，`demo1.example.com` 即通到他本地。

**默认关**：没配 CF_API_TOKEN → 返回 None → 回退手工流（向后兼容·零行为变化）。
需 env：CF_API_TOKEN（含 Cloudflare Tunnel + DNS 编辑权）/ CF_ACCOUNT_ID / CF_ZONE_ID / BASE_DOMAIN。
正交价格红线：只管网络入口，绝不碰价格/合规。
"""

from __future__ import annotations

import base64
import os
import secrets
from typing import Any

_API = "https://api.cloudflare.com/client/v4"


def configured() -> bool:
    """CF 自动化是否就绪（缺任一凭证=未配=走手工）。"""
    from poc_pharma.shared import edition
    if edition.is_community():   # 社区版不代建隧道（自己用反向代理 / 自己的隧道）
        return False
    return bool(os.getenv("CF_API_TOKEN") and os.getenv("CF_ACCOUNT_ID") and os.getenv("CF_ZONE_ID"))


async def provision_tunnel(subdomain: str) -> dict[str, Any] | None:
    """给该客户建隧道+子域，返回 {connector_token, hostname, tunnel_id}。未配/失败→None（回退手工）。"""
    if not (configured() and subdomain):
        return None
    token = os.getenv("CF_API_TOKEN", "")
    acct = os.getenv("CF_ACCOUNT_ID", "")
    zone = os.getenv("CF_ZONE_ID", "")
    base = os.getenv("BASE_DOMAIN", "example.com")
    hostname = f"{subdomain}.{base}"
    headers = {"Authorization": f"Bearer {token}", "content-type": "application/json"}
    try:
        from poc_pharma.shared.http_client import get_client
        cli = get_client()
        # 1) 建 cfd_tunnel（返回连接器令牌）
        tsecret = base64.b64encode(bytes.fromhex(secrets.token_hex(32))).decode()
        r = await cli.post(f"{_API}/accounts/{acct}/cfd_tunnel", headers=headers,
                           json={"name": subdomain, "tunnel_secret": tsecret}, timeout=20.0)
        d = r.json()
        if not d.get("success"):
            print(f"[cf_tunnel] 建隧道未成功(回退手工): {d.get('errors')}")
            return None
        tid = d["result"]["id"]
        conn_token = d["result"].get("token")
        # 2) 配 ingress：hostname → 客户机本地 8000（必须查成功·否则半成品=隧道连上但路由不到→404）
        ing = await cli.put(f"{_API}/accounts/{acct}/cfd_tunnel/{tid}/configurations", headers=headers,
                            json={"config": {"ingress": [
                                {"hostname": hostname, "service": "http://localhost:8000"},
                                {"service": "http_status:404"}]}}, timeout=20.0)
        if not (ing.json() or {}).get("success"):
            print(f"[cf_tunnel] 配 ingress 未成功(回退手工): {ing.json().get('errors')}")
            return None
        # 3) 建 DNS CNAME：subdomain → <tid>.cfargotunnel.com（代理）
        dns = await cli.post(f"{_API}/zones/{zone}/dns_records", headers=headers,
                             json={"type": "CNAME", "name": subdomain,
                                   "content": f"{tid}.cfargotunnel.com", "proxied": True}, timeout=20.0)
        if not (dns.json() or {}).get("success"):
            print(f"[cf_tunnel] 建 DNS 未成功(回退手工): {dns.json().get('errors')}")
            return None
        return {"connector_token": conn_token, "hostname": hostname, "tunnel_id": tid}
    except Exception as e:  # noqa: BLE001 - 建隧道失败回退手工，绝不阻断开通
        print(f"[cf_tunnel] 建隧道异常(回退手工): {type(e).__name__}")
        return None
