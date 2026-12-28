"""LINE Messaging API 适配器——照 Telegram 那条路：粘贴凭证接入、回调验签、统一通道层处理。

- 回调：POST 带头 `x-line-signature` = base64(HMAC-SHA256(channel secret, 原始请求体)) → 常数时间比对，不对 403。
  平台重投（deliveryContext.isRedelivery）按 webhookEventId 去重。
- 入站：message 事件（text / image / video / audio / file / location；贴图当作没内容）；来源 user / group / room。
  **群里只在被 @ 机器人时接话**（mention.mentionees 里 isSelf=true）。身份只认事件里的 userId（绝不调资料接口）。
- 出站：先用回复令牌（replyToken·免费·只能在收到后很短时间内用一次）→ 过期 / 用过 → push（计入当月推送额度）；单条 5000 字，一次最多 5 段。
  1 对 1 聊天有「正在输入」（chat/loading/start）。
- 媒体：api-data.line.me/v2/bot/message/{id}/content（Bearer 令牌·只认 LINE 域名）。
默认对外客服（品牌官方号）；`LINE_MODE=staff` 可改对内。令牌只放请求头，日志只打异常类型名。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import time
from typing import Any

from poc_pharma.channels import base
from poc_pharma.channels.base import InboundMessage, MediaItem

KEY = "line"
REQUIRED = ("LINE_CHANNEL_ACCESS_TOKEN", "LINE_CHANNEL_SECRET")
API = "https://api.line.me"
DATA_API = "https://api-data.line.me"
TEXT_MAX = 5000
REPLY_TTL = 50.0              # 回复令牌：留余量，50 秒内才用
_replies: dict[str, tuple[str, float]] = {}      # 会话号 → (最近一个没用过的回复令牌, 收到时刻)
_me: dict[str, Any] = {"user_id": "", "tried": 0.0}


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
    explicit = base.env("LINE_WEBHOOK_URL")
    if explicit:
        return explicit
    pub = base.env("PUBLIC_BASE_URL").rstrip("/")
    return f"{pub}/line/webhook" if pub else ""


def sign(raw: bytes, secret: str) -> str:
    return base64.b64encode(hmac.new(secret.encode(), raw, hashlib.sha256).digest()).decode()


def verify(raw: bytes, header: str) -> bool:
    secret = base.env("LINE_CHANNEL_SECRET")
    if not secret or not header:
        return False
    return hmac.compare_digest(sign(raw or b"", secret).encode(), str(header).encode())


def bot_user_id() -> str:
    return base.env("LINE_BOT_USER_ID") or str(_me.get("user_id") or "")


async def _call(method: str, url: str, body: dict[str, Any] | None = None, *, token: str = "",
                timeout: float = 15.0) -> tuple[int, dict[str, Any]]:
    tok = token or base.env("LINE_CHANNEL_ACCESS_TOKEN")
    try:
        async with base.http_client(timeout=timeout) as c:
            r = await c.request(method, url, json=body, headers={"Authorization": f"Bearer {tok}"})
            try:
                d = r.json() or {}
            except ValueError:
                d = {}
    except Exception as exc:  # noqa: BLE001
        print(f"[line] 请求失败(忽略): {type(exc).__name__}")
        return 0, {}
    if r.status_code == 401:
        base.bump(KEY, "token_fail")
    return r.status_code, d if isinstance(d, dict) else {}


async def check_credentials(values: dict[str, str]) -> tuple[bool, int, dict[str, Any]]:
    st, d = await _call("GET", f"{API}/v2/bot/info", token=values.get("LINE_CHANNEL_ACCESS_TOKEN", ""))
    return (st == 200 and bool(d.get("userId"))), st, d


def assets_from_check(resp: dict[str, Any]) -> dict[str, str]:
    return {"bot_user_id": str(resp.get("userId") or "")}


async def ensure_me() -> None:
    if bot_user_id() or _me["tried"] > time.time() - 600:
        return
    _me["tried"] = time.time()
    st, d = await _call("GET", f"{API}/v2/bot/info", timeout=8.0)
    if st == 200:
        _me["user_id"] = str(d.get("userId") or "")


# ── 入站 ──────────────────────────────────────────────────────────────────────
def _conv(src: dict[str, Any]) -> tuple[str, bool]:
    typ = str(src.get("type") or "user")
    if typ == "group":
        return str(src.get("groupId") or ""), True
    if typ == "room":
        return str(src.get("roomId") or ""), True
    return str(src.get("userId") or ""), False


def parse(payload: dict[str, Any]) -> list[InboundMessage]:
    out: list[InboundMessage] = []
    for ev in (payload.get("events") or []) if isinstance(payload, dict) else []:
        if not isinstance(ev, dict) or ev.get("type") != "message":
            continue
        src = ev.get("source") or {}
        sender = str(src.get("userId") or "")
        conv, is_group = _conv(src)
        msg = ev.get("message") or {}
        if not sender or not conv or not isinstance(msg, dict):
            continue
        mtype = str(msg.get("type") or "")
        m = InboundMessage(channel=KEY, account=str(payload.get("destination") or bot_user_id() or "bot"),
                           sender_id=sender, conversation_id=conv, ts=(float(ev.get("timestamp") or 0) / 1000) or time.time(),
                           msg_id=str(ev.get("webhookEventId") or msg.get("id") or ""), is_group=is_group)
        if mtype == "text":
            text = str(msg.get("text") or "")
            if is_group:
                mentions = ((msg.get("mention") or {}).get("mentionees") or [])
                me = [x for x in mentions if isinstance(x, dict) and (x.get("isSelf") or
                                                                       (bot_user_id() and x.get("userId") == bot_user_id()))]
                m.addressed = bool(me)
                for x in sorted(me, key=lambda x: -int(x.get("index") or 0)):     # 从后往前删「@机器人」那一段
                    i, n = int(x.get("index") or 0), int(x.get("length") or 0)
                    text = text[:i] + text[i + n:]
            m.text = text.strip()
        elif mtype in ("image", "video", "audio", "file"):
            kind = {"audio": "audio", "file": "file", "video": "video"}.get(mtype, "image")
            m.media.append(MediaItem(kind=kind, ref=str(msg.get("id") or ""), name=str(msg.get("fileName") or "")[:120],
                                     size=int(msg.get("fileSize") or 0)))
            m.addressed = not is_group          # 群里发图没法 @，不接
        elif mtype == "location":
            m.text = f"用户发来一个位置：{msg.get('address') or ''}（纬度 {msg.get('latitude')}，经度 {msg.get('longitude')}）"
            m.addressed = not is_group
        else:
            continue
        if not m.text and not m.media:
            continue
        tok = str(ev.get("replyToken") or "")
        if tok:
            if len(_replies) > 2000:
                _replies.clear()
            _replies[conv] = (tok, time.time())
        out.append(m)
    return out


# ── 出站 ──────────────────────────────────────────────────────────────────────
async def send_text(msg: InboundMessage, text: str) -> bool:
    segs = base.split_text(base.plain_text(text), max_chars=TEXT_MAX)
    if not segs:
        return False
    conv = msg.conversation_id
    ok = True
    for i in range(0, len(segs), 5):
        batch = [{"type": "text", "text": s} for s in segs[i:i + 5]]
        tok, at = _replies.pop(conv, ("", 0.0))
        if tok and time.time() - at < REPLY_TTL:
            st, _ = await _call("POST", f"{API}/v2/bot/message/reply", {"replyToken": tok, "messages": batch})
            if st == 200:
                continue
        st, _ = await _call("POST", f"{API}/v2/bot/message/push", {"to": conv, "messages": batch})
        if st != 200:
            ok = False
            break
    base.bump(KEY, "send_ok" if ok else "send_fail")
    return ok


async def typing(msg: InboundMessage) -> None:
    if not msg.is_group:
        await _call("POST", f"{API}/v2/bot/chat/loading/start", {"chatId": msg.conversation_id, "loadingSeconds": 20},
                    timeout=8.0)


async def fetch_media(item: MediaItem) -> tuple[bytes, str]:
    if not item.ref or not item.ref.isdigit():
        return b"", ""
    raw, ctype = await base.download(f"{DATA_API}/v2/bot/message/{item.ref}/content", allowed_hosts=("line.me",),
                                     headers={"Authorization": f"Bearer {base.env('LINE_CHANNEL_ACCESS_TOKEN')}"})
    if not raw:
        base.bump(KEY, "media_fail")
        return b"", ""
    name = (item.name or "").replace("/", "_").strip()
    if not name or "." not in name:
        name = f"{item.kind}{base.ext_for(ctype, item.kind)}"
    return raw, name


async def register() -> tuple[bool, str]:
    """一键登记回调：把本机回调地址设成频道的 Webhook URL。"""
    url = webhook_url()
    if not configured():
        return False, "还没配齐 LINE 的令牌与 Channel secret"
    if not url.startswith("https://"):
        return False, "还没有本机公网地址（https），隧道配好后再点"
    st, _ = await _call("PUT", f"{API}/v2/bot/channel/webhook/endpoint", {"endpoint": url})
    if st == 200:
        return True, "已登记：LINE 新消息会推到本系统（请确认频道后台已打开「Use webhook」）"
    return False, "登记没成功：请确认令牌正确，或到 LINE Developers 手动填写 Webhook URL"
