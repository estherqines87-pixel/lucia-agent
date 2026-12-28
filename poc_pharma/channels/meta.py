"""Meta 共用层：WhatsApp / Messenger / Instagram 同一个 webhook 入口、同一套签名机制。

官方协议（2026-10 核对 developers.facebook.com/documentation/business-messaging）：
- 回调验证：GET ?hub.mode=subscribe&hub.verify_token=<自定义>&hub.challenge=<随机> → 校验通过回 200 + challenge 原文，
  否则 4xx。
- 事件签名：POST 头 `X-Hub-Signature-256: sha256=<hex>`，= HMAC-SHA256(App Secret, **原始请求体字节**)。
  Messenger 文档注明签名对「转义 unicode 版」载荷计算——那正是线上发来的原始字节，所以只能对 raw body 算，
  绝不能先 json 解析再序列化。
- 一份载荷按 `object` 分发：whatsapp_business_account → WhatsApp；page → Messenger；instagram → Instagram。
- 平台要求 5 秒内回 200（Messenger 连续失败 1 小时会被自动取消订阅），所以验签后立即 200，处理放后台。
- 重投：WhatsApp 最长 7 天、Instagram 36 小时 → 去重在 router（按平台消息 id）。

Graph API 版本可配：META_GRAPH_VERSION（默认 v26.0）。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from typing import Any

from poc_pharma.channels import base

GRAPH_HOST = "https://graph.facebook.com"
_VER_RE = re.compile(r"^v\d{1,3}\.\d{1,2}$")
_CHALLENGE_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,256}$")
OBJECT_TO_CHANNEL = {"whatsapp_business_account": "whatsapp", "page": "messenger", "instagram": "instagram"}


def graph_version() -> str:
    v = base.env("META_GRAPH_VERSION") or "v26.0"
    return v if _VER_RE.match(v) else "v26.0"


def graph_url(path: str, host: str = GRAPH_HOST) -> str:
    return f"{host.rstrip('/')}/{graph_version()}/{path.lstrip('/')}"


def app_secrets() -> list[str]:
    """可接受的签名密钥：Meta 应用密钥；Instagram 若走「Instagram 登录」自有一把应用密钥，也认。"""
    return [s for s in (base.env("META_APP_SECRET"), base.env("INSTAGRAM_APP_SECRET")) if s]


def any_configured() -> bool:
    from poc_pharma.channels import messenger, whatsapp
    return whatsapp.configured() or messenger.MESSENGER.configured() or messenger.INSTAGRAM.configured()


def verify_signature(raw: bytes, header: str, secrets: list[str] | None = None) -> bool:
    """X-Hub-Signature-256 校验（常数时间比较）。缺头/格式不对/没配密钥 → False。"""
    h = (header or "").strip()
    if not h.lower().startswith("sha256="):
        return False
    given = h[7:].strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", given):
        return False
    for s in (secrets if secrets is not None else app_secrets()):
        calc = hmac.new(s.encode("utf-8"), raw or b"", hashlib.sha256).hexdigest()
        if hmac.compare_digest(calc, given):
            return True
    return False


def sign(raw: bytes, secret: str) -> str:
    """测试/自检用：算出平台会带的签名头值。"""
    return "sha256=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()


def verify_challenge(mode: str, token: str, challenge: str) -> str | None:
    """回调验证：mode=subscribe 且 verify_token 对得上 → 返回 challenge 原文；否则 None（调用方回 403）。
    challenge 只放字母数字（平台给的是数字串），防把任意内容反射回去。"""
    expected = base.env("META_VERIFY_TOKEN")
    if mode != "subscribe" or not expected or not token:
        return None
    if not hmac.compare_digest(token.encode("utf-8"), expected.encode("utf-8")):
        return None
    if not _CHALLENGE_RE.match(challenge or ""):
        return None
    return challenge


def first_configured() -> str:
    from poc_pharma.channels import messenger, whatsapp
    for key, ok in (("whatsapp", whatsapp.configured()), ("messenger", messenger.MESSENGER.configured()),
                    ("instagram", messenger.INSTAGRAM.configured())):
        if ok:
            return key
    return ""


def handle_verify(mode: str, token: str, challenge: str) -> tuple[int, str]:
    """GET /meta/webhook 的全部逻辑：对上 → (200, challenge)；对不上 → (403) 并计一次验签失败。"""
    ch = verify_challenge(mode, token, challenge)
    if ch is None:
        base.bump(first_configured() or "whatsapp", "verify_fail")
        return 403, "forbidden"
    return 200, ch


def channel_of(payload: dict[str, Any]) -> str:
    return OBJECT_TO_CHANNEL.get(str(payload.get("object") or ""), "")


def parse_body(raw: bytes) -> dict[str, Any] | None:
    try:
        d = json.loads((raw or b"").decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return d if isinstance(d, dict) else None


def classify_error(status: int, body: dict[str, Any]) -> str:
    """Graph 错误 → 健康计数种类：令牌失效（190/102/2500·401）/ 窗口已关 / 其它发送失败。"""
    err = (body or {}).get("error") or {}

    def _num(v: Any) -> int:
        return int(v) if str(v or "").isdigit() else 0

    code, sub = _num(err.get("code")), _num(err.get("error_subcode"))
    if status == 401 or code in (190, 102, 2500):
        return "token_fail"
    # WhatsApp 131047=超出 24 小时需重新开启会话；Messenger 标准窗口外 = 1545041 / 子码 2018278
    if code in (131047, 1545041) or sub in (2018278, 1545041):
        return "window_closed"
    return "send_fail"


async def graph_post(url: str, *, token: str, payload: dict[str, Any], timeout: float = 15.0,
                     ) -> tuple[int, dict[str, Any]]:
    """Graph POST（令牌放 Authorization 头·不进 URL·不进日志）。网络异常 → (0, {})。"""
    try:
        async with base.http_client(timeout=timeout) as c:
            r = await c.post(url, json=payload, headers={"Authorization": f"Bearer {token}"})
            try:
                body = r.json() or {}
            except ValueError:
                body = {}
            return r.status_code, body if isinstance(body, dict) else {}
    except Exception as exc:  # noqa: BLE001
        print(f"[channels] Graph 请求失败(忽略): {type(exc).__name__}")
        return 0, {}


async def graph_upload(url: str, *, token: str, data: dict[str, str], files: dict[str, Any],
                       timeout: float = 60.0) -> tuple[int, dict[str, Any]]:
    """Graph multipart 上传（WhatsApp 媒体上传用·令牌放 Authorization 头）。网络异常 → (0, {})。"""
    try:
        async with base.http_client(timeout=timeout) as c:
            r = await c.post(url, data=data, files=files, headers={"Authorization": f"Bearer {token}"})
            try:
                body = r.json() or {}
            except ValueError:
                body = {}
            return r.status_code, body if isinstance(body, dict) else {}
    except Exception as exc:  # noqa: BLE001
        print(f"[channels] Graph 上传失败(忽略): {type(exc).__name__}")
        return 0, {}


async def graph_get(url: str, *, token: str, timeout: float = 15.0) -> tuple[int, dict[str, Any]]:
    try:
        async with base.http_client(timeout=timeout) as c:
            r = await c.get(url, headers={"Authorization": f"Bearer {token}"})
            try:
                body = r.json() or {}
            except ValueError:
                body = {}
            return r.status_code, body if isinstance(body, dict) else {}
    except Exception as exc:  # noqa: BLE001
        print(f"[channels] Graph 请求失败(忽略): {type(exc).__name__}")
        return 0, {}


# Meta 媒体 CDN（下载只认这些域名·防被喂内网地址）
META_MEDIA_HOSTS = ("fbcdn.net", "fbsbx.com", "facebook.com", "whatsapp.net",
                    "cdninstagram.com", "instagram.com")


async def handle_webhook(raw: bytes, signature: str) -> tuple[int, str]:
    """POST /meta/webhook 的全部逻辑（main.py 只做一行转发）：验签 → 解析 → 分发到后台 → 立即 200。"""
    if not verify_signature(raw, signature):
        ch = channel_of(parse_body(raw) or {}) or first_configured() or "whatsapp"
        base.bump(ch, "verify_fail")     # 验签前的 object 不可信，只用来把计数归到大致的通道
        return 403, "bad signature"
    payload = parse_body(raw)
    if payload is None:
        return 400, "bad request"
    if dispatch_payload(payload) < 0:
        return 200, "ignored"
    return 200, "EVENT_RECEIVED"


def dispatch_payload(payload: dict[str, Any]) -> int:
    """已验明来源的载荷 → 解析 → 后台派发。返回派发条数；-1=不是本系统要处理的（其它产品/通道没配齐）。

    两个入口共用：本机回调（上面先验签）与中继（connect.relay_once：中央已用应用密钥验签，经实例令牌
    通道转来）。中继态下本机 /meta/webhook 因没有应用密钥恒验签失败——直连回调天然被封死。"""
    from poc_pharma.channels import router
    ch = channel_of(payload)
    if not ch:
        return -1                        # 其它产品（feed/comments 等）的订阅：收下不处理
    adapter = router.adapter(ch)
    if adapter is None or not adapter.configured():
        return -1                        # 该通道没配齐：收下（别让平台反复重投），不处理
    try:
        msgs = adapter.parse(payload)
    except Exception as exc:  # noqa: BLE001 - 解析失败绝不 500（平台会重投放大）
        print(f"[channels] {ch} 载荷解析失败(忽略): {type(exc).__name__}")
        msgs = []
    for m in msgs:
        router.dispatch(m)
    return len(msgs)
