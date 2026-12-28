"""Zalo Official Account 适配器——越南主流聊天工具，默认对外客服（品牌官方号）。

- 回调：请求头 `X-ZEvent-Signature: mac=<sha256 十六进制>`，mac = sha256(app_id + 原始请求体 + 请求体里的 timestamp + OA secret key)；
  对不上 403。事件 user_send_text / user_send_image / user_send_file / user_send_audio / user_send_video / user_send_location。
  身份只认事件里的 sender.id（OA 内的用户编号·绝不调资料接口）。只收发给本 OA（recipient.id = ZALO_OA_ID，配了才核）的。
- 访问令牌：用 refresh token 换（oauth.zaloapp.com/v4/oa/access_token·请求头 secret_key=App secret）。**refresh token 一次性、每次换都会给新的**
  → 新的那个立刻加密写回本机凭证仓（creds.py·老板面板接入的那一份）；只在环境变量里配的，换完会记一次「需要更新配置」提醒。
- 出站：openapi.zalo.me/v3.0/oa/message/cs（客服消息·请求头 access_token）；单条按 2000 字分段。
- 媒体：附件里的 url（Zalo 自己的 CDN·只认 zdn.vn / zadn.vn / zalo.me 域名）。
平台规则（按现行规则·上线前需在真平台核对）：客服消息只能回给最近与 OA 互动过的用户（超出平台时限会发送失败，面板显示异常）。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from typing import Any

from poc_pharma.channels import base
from poc_pharma.channels.base import InboundMessage, MediaItem

KEY = "zalo"
REQUIRED = ("ZALO_APP_ID", "ZALO_APP_SECRET", "ZALO_OA_SECRET_KEY", "ZALO_REFRESH_TOKEN")
OAUTH = "https://oauth.zaloapp.com/v4/oa/access_token"
API = "https://openapi.zalo.me/v3.0/oa"
TEXT_MAX = 2000
_MEDIA_HOSTS = ("zdn.vn", "zadn.vn", "zalo.me")
_tok: dict[str, Any] = {"access": "", "exp": 0.0, "refresh": ""}
_lock: asyncio.Lock | None = None
_KINDS = {"user_send_text": "text", "user_send_image": "image", "user_send_gif": "image", "user_send_file": "file",
          "user_send_audio": "audio", "user_send_video": "video", "user_send_location": "location",
          "user_send_sticker": "sticker"}


def configured() -> bool:
    return all(base.env(k) for k in REQUIRED)


def missing() -> list[str]:
    return [k for k in REQUIRED if not base.env(k)]


def enabled() -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on("FF_IM_MORE")
    except Exception:  # noqa: BLE001
        return True


def webhook_url() -> str:
    explicit = base.env("ZALO_WEBHOOK_URL")
    if explicit:
        return explicit
    pub = base.env("PUBLIC_BASE_URL").rstrip("/")
    return f"{pub}/zalo/webhook" if pub else ""


def mac_for(app_id: str, raw: bytes, timestamp: str, oa_secret: str) -> str:
    return hashlib.sha256(app_id.encode() + (raw or b"") + str(timestamp).encode() + oa_secret.encode()).hexdigest()


def verify(raw: bytes, header: str) -> bool:
    secret = base.env("ZALO_OA_SECRET_KEY")
    app_id = base.env("ZALO_APP_ID")
    sig = str(header or "").strip()
    if sig.startswith("mac="):
        sig = sig[4:]
    if not secret or not app_id or not sig:
        return False
    try:
        ts = str((json.loads((raw or b"").decode("utf-8")) or {}).get("timestamp") or "")
    except (ValueError, UnicodeDecodeError, AttributeError):
        return False
    return hmac.compare_digest(mac_for(app_id, raw, ts, secret).encode(), sig.encode())


# ── 访问令牌（refresh token 一次性·新的立刻写回）────────────────────────────────
def _lk() -> asyncio.Lock:
    global _lock
    if _lock is None:
        _lock = asyncio.Lock()
    return _lock


async def _exchange(app_id: str, app_secret: str, refresh: str) -> tuple[int, dict[str, Any]]:
    try:
        async with base.http_client(timeout=15.0) as c:
            r = await c.post(OAUTH, data={"refresh_token": refresh, "app_id": app_id, "grant_type": "refresh_token"},
                             headers={"secret_key": app_secret})
            try:
                d = r.json() or {}
            except ValueError:
                d = {}
    except Exception as exc:  # noqa: BLE001
        print(f"[zalo] 换令牌失败(忽略): {type(exc).__name__}")
        return 0, {}
    return r.status_code, d if isinstance(d, dict) else {}


async def _persist_refresh(new_refresh: str) -> bool:
    """新的 refresh token 加密写回本机凭证仓（老板面板接入的那一份）。只配在环境变量里的 → False（提醒更新配置）。"""
    try:
        from poc_pharma.channels import creds
        from poc_pharma.shared import tenant
        if tenant.is_multi_tenant_sync():
            return False
        eid = await tenant.own_eid()
        rec = await creds.load(int(eid), KEY) if eid else None
        if not rec or not rec.get("secrets"):
            return False
        sec = dict(rec["secrets"])
        sec["refresh_token"] = new_refresh
        record = {k: v for k, v in rec.items() if k != "secrets"}
        await creds.save(int(eid), KEY, record, sec)
        await creds.refresh_overlay()
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[zalo] 新令牌写回失败: {type(exc).__name__}")
        return False


async def access_token(force: bool = False) -> str:
    if not force and _tok["access"] and _tok["exp"] > time.time() + 300:
        return str(_tok["access"])
    async with _lk():
        if not force and _tok["access"] and _tok["exp"] > time.time() + 300:
            return str(_tok["access"])
        refresh = str(_tok["refresh"] or base.env("ZALO_REFRESH_TOKEN"))
        st, d = await _exchange(base.env("ZALO_APP_ID"), base.env("ZALO_APP_SECRET"), refresh)
        acc, new_refresh = str(d.get("access_token") or ""), str(d.get("refresh_token") or "")
        if st != 200 or not acc:
            base.bump(KEY, "token_fail")
            return ""
        _tok.update(access=acc, exp=time.time() + int(d.get("expires_in") or 3600))
        if new_refresh and new_refresh != refresh:
            _tok["refresh"] = new_refresh
            if not await _persist_refresh(new_refresh):
                base.bump(KEY, "token_fail")   # 只能活到这次进程重启：面板会显示「令牌需要更新」
        return acc


async def check_credentials(values: dict[str, str]) -> tuple[bool, int, dict[str, Any]]:
    """粘贴凭证时核对：用给的 refresh token 换一次（会换出新的 refresh token——connect_creds 用 secrets_from_check 存新的）。"""
    st, d = await _exchange(values.get("ZALO_APP_ID", ""), values.get("ZALO_APP_SECRET", ""),
                            values.get("ZALO_REFRESH_TOKEN", ""))
    ok = st == 200 and bool(d.get("access_token"))
    if ok:
        _tok.update(access=str(d["access_token"]), exp=time.time() + int(d.get("expires_in") or 3600),
                    refresh=str(d.get("refresh_token") or values.get("ZALO_REFRESH_TOKEN", "")))
    return ok, (st if ok or st != 200 else 400), d


def secrets_from_check(resp: dict[str, Any]) -> dict[str, str]:
    """核对时换出来的新 refresh token 替换掉粘贴的那一个（旧的已经作废）。"""
    new = str(resp.get("refresh_token") or "")
    return {"refresh_token": new} if new else {}


# ── 入站 ──────────────────────────────────────────────────────────────────────
def parse(payload: dict[str, Any]) -> list[InboundMessage]:
    if not isinstance(payload, dict):
        return []
    kind = _KINDS.get(str(payload.get("event_name") or ""))
    sender = str((payload.get("sender") or {}).get("id") or "")
    oa = str((payload.get("recipient") or {}).get("id") or "")
    if not kind or kind == "sticker" or not sender:
        return []
    want = base.env("ZALO_OA_ID")
    if want and oa and oa != want:
        base.bump(KEY, "foreign")
        return []
    msg = payload.get("message") or {}
    m = InboundMessage(channel=KEY, account=oa or want or "oa", sender_id=sender, conversation_id=sender,
                       ts=(float(payload.get("timestamp") or 0) / 1000) or time.time(),
                       msg_id=str(msg.get("msg_id") or ""), text=str(msg.get("text") or "").strip())
    for att in (msg.get("attachments") or [])[:5]:
        if not isinstance(att, dict):
            continue
        pl = att.get("payload") or {}
        atype = str(att.get("type") or "")
        if atype == "location":
            co = pl.get("coordinates") or {}
            m.text = m.text or f"用户发来一个位置：（纬度 {co.get('latitude')}，经度 {co.get('longitude')}）"
        elif pl.get("url"):
            mk = {"image": "image", "gif": "image", "audio": "audio", "voice": "voice", "video": "video"}.get(atype, "file")
            m.media.append(MediaItem(kind=mk, ref=str(pl["url"]), name=str(pl.get("name") or "")[:120],
                                     size=int(pl.get("size") or 0) if str(pl.get("size") or "").isdigit() else 0))
    if not m.text and not m.media:
        return []
    return [m]


# ── 出站 ──────────────────────────────────────────────────────────────────────
async def _send_one(user_id: str, text: str) -> bool:
    for attempt in range(2):
        tok = await access_token(force=attempt == 1)
        if not tok:
            return False
        try:
            async with base.http_client(timeout=15.0) as c:
                r = await c.post(f"{API}/message/cs", json={"recipient": {"user_id": user_id}, "message": {"text": text}},
                                 headers={"access_token": tok})
                d = r.json() if r.content else {}
        except Exception as exc:  # noqa: BLE001
            print(f"[zalo] 发送失败(忽略): {type(exc).__name__}")
            return False
        err = int((d or {}).get("error") or 0) if isinstance(d, dict) else -1
        if r.status_code == 200 and err == 0:
            return True
        if err in (-216, -124) and attempt == 0:        # 访问令牌失效：换一个再试一次
            continue
        return False
    return False


async def send_text(msg: InboundMessage, text: str) -> bool:
    segs = base.split_text(base.plain_text(text), max_chars=TEXT_MAX)
    if not segs:
        return False
    for seg in segs:
        if not await _send_one(msg.sender_id, seg):
            base.bump(KEY, "send_fail")
            return False
    base.bump(KEY, "send_ok")
    return True


async def fetch_media(item: MediaItem) -> tuple[bytes, str]:
    if not item.ref:
        return b"", ""
    raw, ctype = await base.download(item.ref, allowed_hosts=_MEDIA_HOSTS)
    if not raw:
        base.bump(KEY, "media_fail")
        return b"", ""
    name = (item.name or "").replace("/", "_").strip()
    if not name or "." not in name:
        name = f"{item.kind}{base.ext_for(ctype, item.kind)}"
    return raw, name


async def register() -> tuple[bool, str]:
    if not configured():
        return False, "还没配齐 Zalo 的 App ID、App secret、OA secret key 与 Refresh token"
    if not webhook_url().startswith("https://"):
        return False, "还没有本机公网地址（https），隧道配好后再把回调地址填到 Zalo 应用后台"
    return True, "凭证有效：请在 Zalo 应用后台把上面的回调地址填为 Webhook，并勾选用户发消息的事件"
