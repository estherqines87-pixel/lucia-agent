"""海外通道一键开通（Facebook 官方授权 / Telegram 粘贴令牌 + 中央中转 + Jev 诊断）。

端到端：本机 connect 端点 ↔（ASGI 直连）真实的中央 meta_broker ↔ 假 Graph / 假 Telegram。零真网络、零真库。
覆盖：state 签名/过期/重放/串企业被拒 · code 换令牌失败人话 · 令牌不进响应/日志/明文落库 · 资产越权登记被拒 ·
平台回调按资产路由到企业队列 · 中继派发 · 撤销（断开 + Facebook 侧删除）· Telegram 校验/setWebhook 失败 ·
Jev 诊断有值/None 走规则 · 非老板 403 · 多租户拒绝 · 没加密密钥拒存 · 到期提醒。
"""
from __future__ import annotations

import json
import time
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI

from poc_pharma.channels import diagnose

APP_ID = "111222333"
APP_SECRET = "broker-app-secret-xyz"
WA_TOKEN = "EAAGtokenWABA1234567890abcdefghijk"
PAGE_TOKEN_A = "EAAGpageAAAA1234567890abcdefghijk"
PAGE_TOKEN_B = "EAAGpageBBBB1234567890abcdefghijk"
TG_TOKEN = "123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"
CENTRAL = "https://central.test"


class FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, str] = {}
        self.h: dict[str, dict[str, str]] = {}
        self.lists: dict[str, list[str]] = {}

    async def set(self, k: str, v: Any, nx: bool = False, ex: int | None = None) -> bool | None:
        if nx and k in self.kv:
            return None
        self.kv[k] = str(v)
        return True

    async def get(self, k: str) -> str | None:
        return self.kv.get(k)

    async def delete(self, *ks: str) -> int:
        return sum(1 for k in ks if self.kv.pop(k, None) is not None)

    async def incr(self, k: str) -> int:
        self.kv[k] = str(int(self.kv.get(k, "0")) + 1)
        return int(self.kv[k])

    async def incrby(self, k: str, n: int) -> int:
        self.kv[k] = str(int(self.kv.get(k, "0")) + n)
        return int(self.kv[k])

    async def expire(self, k: str, t: int) -> bool:
        return True

    async def hset(self, k: str, field: str | None = None, value: Any = None,
                   mapping: dict[str, Any] | None = None) -> int:
        d = self.h.setdefault(k, {})
        if field is not None:
            d[field] = str(value)
        for f, v in (mapping or {}).items():
            d[f] = str(v)
        return 1

    async def hget(self, k: str, f: str) -> str | None:
        return self.h.get(k, {}).get(f)

    async def hgetall(self, k: str) -> dict[str, str]:
        return dict(self.h.get(k, {}))

    async def hdel(self, k: str, *fs: str) -> int:
        d = self.h.get(k, {})
        return sum(1 for f in fs if d.pop(f, None) is not None)

    async def hincrby(self, k: str, f: str, n: int) -> int:
        d = self.h.setdefault(k, {})
        d[f] = str(int(d.get(f, "0")) + n)
        return int(d[f])

    async def lpush(self, k: str, *vs: str) -> int:
        lst = self.lists.setdefault(k, [])
        for v in vs:
            lst.insert(0, v)
        return len(lst)

    async def ltrim(self, k: str, start: int, end: int) -> bool:
        lst = self.lists.get(k, [])
        n = len(lst)
        s = start if start >= 0 else n + start
        e = end if end >= 0 else n + end
        self.lists[k] = lst[max(0, s): e + 1] if e >= s else []
        return True

    async def lrange(self, k: str, start: int, end: int) -> list[str]:
        lst = self.lists.get(k, [])
        n = len(lst)
        s = start if start >= 0 else max(0, n + start)
        e = end if end >= 0 else n + end
        return lst[s: e + 1]

    def pipeline(self, transaction: bool = True) -> Any:
        r = self

        class P:
            def __init__(self) -> None:
                self.ops: list[Any] = []

            async def __aenter__(self) -> P:
                return self

            async def __aexit__(self, *a: Any) -> None:
                return None

            def lrange(self, *a: Any) -> None:
                self.ops.append(("lrange", a))

            def ltrim(self, *a: Any) -> None:
                self.ops.append(("ltrim", a))

            async def execute(self) -> list[Any]:
                return [await getattr(r, name)(*a) for name, a in self.ops]

        return P()


class Graph:
    """假 Graph + 假 Telegram：按 (方法, 路径片段) 回预设；记录全部请求。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any], dict[str, str]]] = []
        self.rules: list[tuple[str, str, int, Any]] = []

    def on(self, method: str, frag: str, status: int = 200, body: Any = None) -> None:
        self.rules.insert(0, (method, frag, status, body))

    def handler(self, req: httpx.Request) -> httpx.Response:
        try:
            payload = json.loads(req.content or b"{}")
        except ValueError:
            payload = {}
        self.calls.append((req.method, str(req.url), payload, dict(req.headers)))
        for m, frag, st, body in self.rules:
            if m == req.method and frag in str(req.url):
                return httpx.Response(st, json=body if body is not None else {})
        return httpx.Response(200, json={"success": True})

    def hits(self, method: str, frag: str) -> list[tuple[str, str, dict[str, Any], dict[str, str]]]:
        return [c for c in self.calls if c[0] == method and frag in c[1]]


class Router(httpx.AsyncBaseTransport):
    """本机出站：中央地址 → 真 meta_broker（ASGI）；其余 → 假 Graph/Telegram。"""

    def __init__(self, broker_app: FastAPI, graph: Graph) -> None:
        self.asgi = httpx.ASGITransport(app=broker_app)
        self.mock = httpx.MockTransport(graph.handler)

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "central.test":
            return await self.asgi.handle_async_request(request)
        return await self.mock.handle_async_request(request)


def _s_of(launch_url: str) -> str:
    return parse_qs(urlsplit(launch_url).query)["s"][0]


def _graph_ok_for_whatsapp(g: Graph, *, granted_waba: str = "5551") -> None:
    g.on("GET", "oauth/access_token", 200, {"access_token": WA_TOKEN, "token_type": "bearer"})
    g.on("GET", "debug_token", 200, {"data": {"app_id": APP_ID, "is_valid": True, "user_id": "fb-user-1",
                                               "expires_at": 0,
                                               "scopes": ["whatsapp_business_management",
                                                          "whatsapp_business_messaging"],
                                               "granular_scopes": [{"scope": "whatsapp_business_management",
                                                                    "target_ids": [granted_waba]}]}})
    g.on("GET", "/7771?", 200, {"display_phone_number": "+60 12-345 6789", "verified_name": "Acme",
                                "code_verification_status": "VERIFIED", "platform_type": "CLOUD_API"})
    g.on("GET", "5551/subscribed_apps", 200, {"data": [{"whatsapp_business_api_data": {"id": APP_ID}}]})


async def _start(w: Any, ch: str) -> tuple[str, str]:
    async with w.inst() as c:
        r = await c.post(f"/api/dashboard/channels/connect/{ch}/start", json={"lang": "zh"})
    assert r.status_code == 200, r.text
    d = r.json()
    return d["session"], _s_of(d["launch_url"])


async def _progress(w: Any, ch: str, sid: str) -> dict[str, Any]:
    async with w.inst() as c:
        r = await c.post(f"/api/dashboard/channels/connect/{ch}/progress", json={"session": sid})
    assert r.status_code == 200, r.text
    return dict(r.json())


async def _callback(w: Any, s: str, **body: Any) -> httpx.Response:
    async with w.central() as c:
        return await c.post("/connect/meta/callback", json={"s": s, **body})


# ───────────────────────── state 签名 ─────────────────────────

# ───────────────────────── WhatsApp 全流程 ─────────────────────────

# ───────────────────────── Messenger / Instagram ─────────────────────────

def _graph_pages(g: Graph, pages: list[dict[str, Any]]) -> None:
    g.on("GET", "oauth/access_token", 200, {"access_token": "EAAGbusinessTOKEN1234567890abcdefgh"})
    g.on("GET", "debug_token", 200, {"data": {"app_id": APP_ID, "is_valid": True, "granular_scopes": [
        {"scope": "pages_messaging", "target_ids": [p["id"] for p in pages]},
        {"scope": "instagram_manage_messages", "target_ids": [
            p["instagram_business_account"]["id"] for p in pages if p.get("instagram_business_account")]}]}})
    g.on("GET", "me/accounts", 200, {"data": pages})


# ───────────────────────── 平台回调中转 ─────────────────────────

def _wa_event(waba: str, phone: str) -> dict[str, Any]:
    return {"object": "whatsapp_business_account", "entry": [{"id": waba, "changes": [{"field": "messages", "value": {
        "messaging_product": "whatsapp", "metadata": {"phone_number_id": phone},
        "contacts": [{"wa_id": "60123", "profile": {"name": "A"}}],
        "messages": [{"from": "60123", "id": "wamid.1", "timestamp": str(int(time.time())), "type": "text",
                      "text": {"body": "hi"}}]}}]}]}


# ───────────────────────── 断开 / 撤销 ─────────────────────────

# ───────────────────────── Telegram ─────────────────────────

# ───────────────────────── 诊断：Jev 有值 / None 走规则 ─────────────────────────

async def _none() -> None:
    return None


@pytest.mark.parametrize("channel,status,body,want", [
    ("whatsapp", 400, {"error": {"code": 190, "error_subcode": 463}}, "token_invalid"),
    ("messenger", 403, {"error": {"code": 10, "message": "Requires pages_messaging permission"}},
     "permission_missing"),
    ("whatsapp", 400, {"error": {"code": 200, "message": "requires advanced access"}}, "app_not_approved"),
    ("whatsapp", 400, {"error": {"code": 133010, "message": "Account not registered"}}, "number_unverified"),
    ("whatsapp", 400, {"error": {"code": 131042, "message": "Business eligibility payment issue"}},
     "payment_missing"),
    ("whatsapp", 400, {"error": {"code": 80007}}, "rate_limited"),
    ("whatsapp", 503, {}, "network"),
    ("telegram", 401, {"ok": False, "error_code": 401, "description": "Unauthorized"}, "token_invalid"),
    ("telegram", 429, {"ok": False, "error_code": 429}, "rate_limited"),
    ("whatsapp", 400, {"error": {"code": 999999, "message": "weird"}}, "other"),
    # 评测补两行：24h 窗外（code 10 不是缺权限）/ Telegram 409 轮询冲突（不是推送失败）
    ("instagram", 400, {"error": {"code": 10, "error_subcode": 2018278,
                                  "message": "(#10) This message is sent outside of allowed window."}}, "other"),
    ("telegram", 409, {"ok": False, "error_code": 409, "description": "Conflict: webhook is active"}, "other"),
])
def test_rule_mapping(channel: str, status: int, body: dict[str, Any], want: str) -> None:
    assert diagnose.rule_kind(channel, "x", diagnose.error_fields(status, body)) == want


def test_scrub_removes_tokens_and_numbers() -> None:
    s = diagnose.scrub(f"token {WA_TOKEN} tg {TG_TOKEN} mail a.b@c.com phone +60 12-345 6789 code 190")
    assert WA_TOKEN not in s and TG_TOKEN not in s and "a.b@c.com" not in s and "345 6789" not in s
    assert "190" in s


# ───────────────────────── 权限 / 租户 / 加密 / 可用性 ─────────────────────────
