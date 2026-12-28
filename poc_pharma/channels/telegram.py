"""Telegram Bot API 适配器（2026-10 核对 core.telegram.org/bots/api·Bot API 10.3）。

- 回调：setWebhook(url, secret_token) 后，平台每次 POST 都带头 `X-Telegram-Bot-Api-Secret-Token: <secret>`
  （1-256 位，只许 A-Z a-z 0-9 _ -）→ 本层常数时间比对，不对 403。非 2xx 平台会重试 → 按 update_id 去重。
- 入站：update.message（私聊/群/超级群；频道帖不接）：text 或 caption；photo（取最大一张）/ voice / audio /
  video / video_note / document / location；entities 里 mention=@用户名、text_mention=点名、bot_command。
- **群里只在被叫时接话**（与飞书群「不 @ 不抢话」同一思路）：@本机器人、回复本机器人的消息、
  /命令@本机器人。其余群消息静默（隐私模式开着时平台本来也只推这些）。
- 出站：sendMessage 单条 1-4096 字 → 超长分段；不用 parse_mode（Agent 回复里的符号不会被当排版指令吃掉）；
  429 按 retry_after 等一次再发。正在输入：sendChatAction(typing) 只持续 5 秒 → router 每 4.5 秒续一次。
- 媒体：getFile → file_path → https://api.telegram.org/file/bot<token>/<file_path>（平台上限 20MB）。
令牌在 URL 路径里（平台协议如此）→ 本模块任何日志只打异常类型名，绝不打 URL。
"""
from __future__ import annotations

import asyncio
import hmac
import re
import time
from typing import Any

from poc_pharma.channels import base
from poc_pharma.channels.base import InboundMessage, MediaItem

KEY = "telegram"
REQUIRED = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_WEBHOOK_SECRET")
API = "https://api.telegram.org"
TEXT_MAX = 4096
_SECRET_RE = re.compile(r"^[A-Za-z0-9_-]{1,256}$")
_TG_FILE_MAX = 20 * 1024 * 1024
_me_cache: dict[str, Any] = {}


def configured() -> bool:
    return all(base.env(k) for k in REQUIRED) and bool(_SECRET_RE.match(base.env("TELEGRAM_WEBHOOK_SECRET")))


def missing() -> list[str]:
    out = [k for k in REQUIRED if not base.env(k)]
    if base.env("TELEGRAM_WEBHOOK_SECRET") and not _SECRET_RE.match(base.env("TELEGRAM_WEBHOOK_SECRET")):
        out.append("TELEGRAM_WEBHOOK_SECRET")      # 有值但含平台不接受的字符
    return out


def _token() -> str:
    return base.env("TELEGRAM_BOT_TOKEN")


def bot_id() -> str:
    """令牌形如 <bot id>:<密钥> → 机器人自己的 user id（判「回复的是不是我」用）。"""
    head = _token().split(":", 1)[0]
    return head if head.isdigit() else ""


def bot_username() -> str:
    return (base.env("TELEGRAM_BOT_USERNAME") or str(_me_cache.get("username") or "")).lstrip("@")


def verify_secret(header: str) -> bool:
    expected = base.env("TELEGRAM_WEBHOOK_SECRET")
    if not expected or not header:
        return False
    return hmac.compare_digest(header.encode("utf-8"), expected.encode("utf-8"))


def _method_url(method: str) -> str:
    return f"{API}/bot{_token()}/{method}"


async def call(method: str, payload: dict[str, Any], *, timeout: float = 20.0) -> tuple[bool, dict[str, Any]]:
    """调 Bot API。返回 (ok, 响应体)。401/404=令牌失效；429 等 retry_after（≤5 秒）重试一次。"""
    for attempt in range(2):
        try:
            async with base.http_client(timeout=timeout) as c:
                r = await c.post(_method_url(method), json=payload)
                try:
                    body = r.json() or {}
                except ValueError:
                    body = {}
        except Exception as exc:  # noqa: BLE001 - 只打类型名（异常文本可能带含令牌的 URL）
            print(f"[telegram] {method} 失败(忽略): {type(exc).__name__}")
            return False, {}
        if r.status_code == 200 and body.get("ok"):
            return True, body
        if r.status_code == 429 and attempt == 0:
            wait = int(((body.get("parameters") or {}).get("retry_after")) or 1)
            await asyncio.sleep(min(max(wait, 1), 5))
            continue
        if r.status_code in (401, 404):
            base.bump(KEY, "token_fail")
        return False, body if isinstance(body, dict) else {}
    return False, {}


async def ensure_me() -> None:
    """没配 TELEGRAM_BOT_USERNAME 时，getMe 取一次机器人用户名（群里判 @ 用）。"""
    if bot_username() or _me_cache.get("tried_at", 0) > time.time() - 600:
        return
    _me_cache["tried_at"] = time.time()
    ok, body = await call("getMe", {}, timeout=8.0)
    if ok:
        _me_cache["username"] = str((body.get("result") or {}).get("username") or "")


# ── 入站 ──

def _entity_text(text: str, ent: dict[str, Any]) -> str:
    """Telegram 的 offset/length 按 UTF-16 码元计 → 换算回 Python 字符串切片。"""
    try:
        off, ln = int(ent.get("offset", 0)), int(ent.get("length", 0))
    except (TypeError, ValueError):
        return ""
    u16 = text.encode("utf-16-le")
    return u16[off * 2:(off + ln) * 2].decode("utf-16-le", errors="ignore")


def _addressed(msg: dict[str, Any], text: str, username: str, me: str) -> tuple[bool, str]:
    """群里是不是在叫我 → (是否, 去掉 @我 之后的正文)。"""
    uname = username.lower()
    hit = False
    cleaned = text
    for ent in (msg.get("entities") or msg.get("caption_entities") or []):
        typ = str((ent or {}).get("type") or "")
        seg = _entity_text(text, ent)
        if typ == "mention" and uname and seg.lower() == f"@{uname}":
            hit = True
            cleaned = cleaned.replace(seg, " ")
        elif typ == "text_mention" and me and str(((ent.get("user") or {}).get("id")) or "") == me:
            hit = True
        elif typ == "bot_command" and uname and seg.lower().endswith(f"@{uname}"):
            hit = True
            cleaned = cleaned.replace(seg, seg.split("@", 1)[0])
    rt = msg.get("reply_to_message") or {}
    if me and str(((rt.get("from") or {}).get("id")) or "") == me:
        hit = True
    return hit, re.sub(r"\s+", " ", cleaned).strip()


def parse(update: dict[str, Any]) -> InboundMessage | None:
    """一个 update → 统一消息；不是消息 / 机器人发的 / 频道帖 → None。群里没叫我 → addressed=False。"""
    msg = update.get("message")
    if not isinstance(msg, dict):
        return None
    chat = msg.get("chat") or {}
    frm = msg.get("from") or {}
    ctype = str(chat.get("type") or "")
    if ctype not in ("private", "group", "supergroup") or frm.get("is_bot"):
        return None
    sender = str(frm.get("id") or "")
    chat_id = str(chat.get("id") or "")
    if not sender or not chat_id:
        return None
    text = str(msg.get("text") or msg.get("caption") or "")
    is_group = ctype != "private"
    addressed, cleaned = (True, text.strip())
    if is_group:
        addressed, cleaned = _addressed(msg, text, bot_username(), bot_id())
    name = " ".join(x for x in (str(frm.get("first_name") or ""), str(frm.get("last_name") or "")) if x)
    out = InboundMessage(channel=KEY, account=bot_id() or "bot", sender_id=sender, conversation_id=chat_id,
                         text=cleaned, ts=float(msg.get("date") or 0) or time.time(),
                         msg_id=f"{chat_id}:{msg.get('message_id')}", is_group=is_group, addressed=addressed,
                         sender_name=name, reply_to_msg=str(msg.get("message_id") or ""),
                         group_key=str(msg.get("media_group_id") or "")[:64])
    photos = msg.get("photo") or []
    if isinstance(photos, list) and photos:
        best = max(photos, key=lambda p: int((p or {}).get("file_size") or 0) or int((p or {}).get("width") or 0))
        out.media.append(MediaItem(kind="image", ref=str(best.get("file_id") or ""),
                                   size=int(best.get("file_size") or 0), mime="image/jpeg"))
    for field, kind in (("voice", "voice"), ("audio", "audio"), ("video", "video"),
                        ("video_note", "video"), ("document", "file")):
        obj = msg.get(field)
        if isinstance(obj, dict) and obj.get("file_id"):
            out.media.append(MediaItem(kind=kind, ref=str(obj["file_id"]), mime=str(obj.get("mime_type") or ""),
                                       name=str(obj.get("file_name") or ""), size=int(obj.get("file_size") or 0)))
    loc = msg.get("location")
    if isinstance(loc, dict) and not out.text:
        out.text = f"用户发来一个位置：（纬度 {loc.get('latitude')}，经度 {loc.get('longitude')}）"
    if not out.text.strip() and not out.media:
        return None
    return out


# ── 出站 ──

async def send_text_to(chat_id: str, text: str, reply_to: str = "") -> bool:
    segs = base.split_text(base.plain_text(text), max_chars=TEXT_MAX)
    if not (chat_id and segs):
        return False
    for i, seg in enumerate(segs):
        payload: dict[str, Any] = {"chat_id": chat_id, "text": seg,
                                   "link_preview_options": {"is_disabled": True}}
        if reply_to and i == 0:
            payload["reply_parameters"] = {"message_id": int(reply_to) if reply_to.isdigit() else reply_to,
                                           "allow_sending_without_reply": True}
        ok, _ = await call("sendMessage", payload)
        if not ok:
            base.bump(KEY, "send_fail")
            return False
    base.bump(KEY, "send_ok")
    return True


async def send_media_to(chat_id: str, kind: str, url_or_file_id: str, caption: str = "") -> bool:
    method, field = {"image": ("sendPhoto", "photo"), "voice": ("sendVoice", "voice"),
                     "audio": ("sendAudio", "audio"), "video": ("sendVideo", "video"),
                     "file": ("sendDocument", "document")}.get(kind, ("", ""))
    if not method or not url_or_file_id:
        return False
    payload: dict[str, Any] = {"chat_id": chat_id, field: url_or_file_id}
    if caption:
        payload["caption"] = caption[:1024]
    ok, _ = await call(method, payload, timeout=60.0)
    base.bump(KEY, "send_ok" if ok else "send_fail")
    return ok


async def send_document_bytes(chat_id: str, name: str, data: bytes, mime: str = "") -> bool:
    """把本机生成的文件（报价单 / 合同 / PPT / 图）作为文档发出去（sendDocument·multipart 上传·平台上限 50MB）。"""
    if not (chat_id and data):
        return False
    if len(data) > 50 * 1024 * 1024:
        return False
    try:
        async with base.http_client(timeout=120.0) as c:
            r = await c.post(_method_url("sendDocument"), data={"chat_id": chat_id},
                             files={"document": (name or "file", data, mime or "application/octet-stream")})
            try:
                body = r.json() or {}
            except ValueError:
                body = {}
    except Exception as exc:  # noqa: BLE001 - 只打类型名（异常文本可能带含令牌的 URL）
        print(f"[telegram] sendDocument 失败(忽略): {type(exc).__name__}")
        base.bump(KEY, "send_fail")
        return False
    ok = r.status_code == 200 and bool(body.get("ok"))
    if r.status_code in (401, 404):
        base.bump(KEY, "token_fail")
    base.bump(KEY, "send_ok" if ok else "send_fail")
    return ok


async def typing(chat_id: str) -> None:
    if chat_id:
        await call("sendChatAction", {"chat_id": chat_id, "action": "typing"}, timeout=8.0)


async def fetch_media(item: MediaItem) -> tuple[bytes, str]:
    cap = min(base.media_max_bytes(), _TG_FILE_MAX)
    if not item.ref or (item.size and item.size > cap) or not base.mime_allowed(item.mime):
        return b"", ""
    ok, body = await call("getFile", {"file_id": item.ref}, timeout=15.0)
    res = body.get("result") or {}
    path = str(res.get("file_path") or "")
    if not ok or not path or ".." in path:
        base.bump(KEY, "media_fail")
        return b"", ""
    raw, ctype = await base.download(f"{API}/file/bot{_token()}/{path}", allowed_hosts=("api.telegram.org",),
                                     max_bytes=cap)
    if not raw:
        base.bump(KEY, "media_fail")
        return b"", ""
    name = (item.name or path.rsplit("/", 1)[-1] or "").replace("/", "_").strip()
    if not name or "." not in name:
        name = f"{item.kind}{base.ext_for(ctype or item.mime, item.kind)}"
    return raw, name


def webhook_url() -> str:
    """回调地址：TELEGRAM_WEBHOOK_URL 显式优先，其次本机公网地址 PUBLIC_BASE_URL + /telegram/webhook。"""
    explicit = base.env("TELEGRAM_WEBHOOK_URL")
    if explicit:
        return explicit
    pub = base.env("PUBLIC_BASE_URL").rstrip("/")
    return f"{pub}/telegram/webhook" if pub else ""


async def set_webhook() -> tuple[bool, str]:
    """一键登记回调（带 secret_token·只收 message 更新）。"""
    url = webhook_url()
    if not configured():
        return False, "还没配齐机器人令牌与回调密钥"
    if not url.startswith("https://"):
        return False, "还没有本机公网地址（需要 https），隧道配好后再点"
    ok, body = await call("setWebhook", {"url": url, "secret_token": base.env("TELEGRAM_WEBHOOK_SECRET"),
                                         "allowed_updates": ["message"], "max_connections": 10})
    if ok:
        return True, "已登记：Telegram 新消息会推到本系统"
    return False, "登记没成功：请确认机器人令牌正确"
