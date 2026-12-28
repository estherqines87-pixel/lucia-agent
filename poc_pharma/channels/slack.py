"""Slack 适配器——Events API + Web API（chat.postMessage），默认对内（团队工作区）。

- 回调：X-Slack-Request-Timestamp + X-Slack-Signature = "v0=" + hex(HMAC-SHA256(signing secret, "v0:{ts}:{原始请求体}"))；
  时间差超过 5 分钟拒（防重放）。url_verification 验签过了才回 challenge。平台重试（X-Slack-Retry-Num）按 event_id 去重。
- 入站：私聊（message·channel_type=im）直接接；频道里只认 app_mention（被 @ 才接话）；机器人自己 / 别的机器人 / 编辑删
  除等子类型一律不接。只接本工作区的人：外层 team_id 要是本工作区（`SLACK_TEAM_ID`·粘贴接入时由 auth.test 自动取），**
  发消息的人所属工作区**（event.user_team / source_team·Slack Connect 共享频道 / 外部组织私信会带）也要是本工作区。身
  份只认事件里的 user（绝不调 users.info 之类的资料接口）。
- 出站：chat.postMessage（Bearer 令牌·频道里回在原消息的话题里）；单条按 3500 字分段。频道里叫的、频道没放行
  （`SLACK_GROUP_REPLY_CHATS`）→ 结果私聊本人（channel=用户编号·Slack 会自动开私聊）。
- 文件：files[].url_private_download（Bearer·只认 files.slack.com）。
"""
from __future__ import annotations

import hashlib
import hmac
import re
import time
from typing import Any

from poc_pharma.channels import base
from poc_pharma.channels.base import InboundMessage, MediaItem

KEY = "slack"
REQUIRED = ("SLACK_BOT_TOKEN", "SLACK_SIGNING_SECRET")
API = "https://slack.com/api"
TEXT_MAX = 3500
SKEW = 300
_me: dict[str, Any] = {"user_id": "", "team_id": "", "tried": 0.0}
_IGNORED_SUBTYPES = {"bot_message", "message_changed", "message_deleted", "channel_join", "channel_leave",
                     "thread_broadcast", "me_message"}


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
    explicit = base.env("SLACK_WEBHOOK_URL")
    if explicit:
        return explicit
    pub = base.env("PUBLIC_BASE_URL").rstrip("/")
    return f"{pub}/slack/events" if pub else ""


def sign(ts: str, raw: bytes, secret: str) -> str:
    return "v0=" + hmac.new(secret.encode(), b"v0:" + ts.encode() + b":" + (raw or b""), hashlib.sha256).hexdigest()


def verify(raw: bytes, ts: str, sig: str, now: float | None = None) -> bool:
    secret = base.env("SLACK_SIGNING_SECRET")
    t = str(ts or "").strip()
    if not secret or not sig or not t.isdigit():
        return False
    if abs((now if now is not None else time.time()) - int(t)) > SKEW:
        return False
    return hmac.compare_digest(sign(t, raw, secret).encode(), str(sig).encode())


def bot_user_id() -> str:
    return base.env("SLACK_BOT_USER_ID") or str(_me.get("user_id") or "")


async def _api(method: str, body: dict[str, Any], *, token: str = "", timeout: float = 15.0) -> tuple[int, dict[str, Any]]:
    tok = token or base.env("SLACK_BOT_TOKEN")
    try:
        async with base.http_client(timeout=timeout) as c:
            r = await c.post(f"{API}/{method}", json=body, headers={"Authorization": f"Bearer {tok}"})
            try:
                d = r.json() or {}
            except ValueError:
                d = {}
    except Exception as exc:  # noqa: BLE001
        print(f"[slack] {method} 失败(忽略): {type(exc).__name__}")
        return 0, {}
    d = d if isinstance(d, dict) else {}
    if str(d.get("error") or "") in ("invalid_auth", "token_revoked", "account_inactive", "not_authed"):
        base.bump(KEY, "token_fail")
    return r.status_code, d


async def check_credentials(values: dict[str, str]) -> tuple[bool, int, dict[str, Any]]:
    st, d = await _api("auth.test", {}, token=values.get("SLACK_BOT_TOKEN", ""))
    if st == 200 and not d.get("ok"):
        return False, 401 if "auth" in str(d.get("error") or "") else 400, d
    return (st == 200 and bool(d.get("ok"))), st, d


def assets_from_check(resp: dict[str, Any]) -> dict[str, str]:
    return {"bot_user_id": str(resp.get("user_id") or ""), "team_id": str(resp.get("team_id") or "")}


async def ensure_me() -> None:
    if bot_user_id() or _me["tried"] > time.time() - 600:
        return
    _me["tried"] = time.time()
    st, d = await _api("auth.test", {}, timeout=8.0)
    if st == 200 and d.get("ok"):
        _me["user_id"] = str(d.get("user_id") or "")
        _me["team_id"] = str(d.get("team_id") or "")


# ── 入站 ──────────────────────────────────────────────────────────────────────
def parse(payload: dict[str, Any]) -> list[InboundMessage]:
    if not isinstance(payload, dict) or payload.get("type") != "event_callback":
        return []
    team = base.env("SLACK_TEAM_ID") or str(_me.get("team_id") or "")
    if team and str(payload.get("team_id") or "") != team:
        base.bump(KEY, "foreign")            # 别的工作区的事件：不接
        return []
    ev = payload.get("event") or {}
    if not isinstance(ev, dict):
        return []
    own = team or str(payload.get("team_id") or "")
    for k in ("user_team", "source_team"):   # Slack Connect：外部组织的人在共享频道 / 私信里发的（外层 team_id 仍是本工作区）
        v = str(ev.get(k) or "")
        if v and own and v != own:
            base.bump(KEY, "foreign")
            return []
    etype = str(ev.get("type") or "")
    if ev.get("bot_id") or str(ev.get("subtype") or "") in _IGNORED_SUBTYPES:
        return []
    user = str(ev.get("user") or "")
    channel = str(ev.get("channel") or "")
    if not user or not channel or user == bot_user_id():
        return []
    ctype = str(ev.get("channel_type") or ("im" if channel.startswith("D") else "channel"))
    if etype == "message" and ctype != "im":
        return []                            # 频道里的普通消息：只接 app_mention（被 @）
    if etype not in ("message", "app_mention"):
        return []
    text = re.sub(r"<@[A-Z0-9]+>", " ", str(ev.get("text") or ""))
    text = re.sub(r"\s+", " ", text).strip()
    m = InboundMessage(channel=KEY, account=str(payload.get("team_id") or "slack"), sender_id=user,
                       conversation_id=channel, text=text, ts=float(str(ev.get("ts") or "0").split(".")[0] or 0) or time.time(),
                       msg_id=str(payload.get("event_id") or ev.get("ts") or ""), is_group=ctype != "im", addressed=True,
                       reply_to_msg=str(ev.get("thread_ts") or ev.get("ts") or ""))
    for f in (ev.get("files") or [])[:5]:
        if isinstance(f, dict) and f.get("url_private_download"):
            m.media.append(MediaItem(kind="image" if str(f.get("mimetype") or "").startswith("image/") else "file",
                                     ref=str(f["url_private_download"]), mime=str(f.get("mimetype") or ""),
                                     name=str(f.get("name") or "")[:120], size=int(f.get("size") or 0)))
    if not m.text and not m.media:
        return []
    return [m]


# ── 出站 ──────────────────────────────────────────────────────────────────────
async def send_text(msg: InboundMessage, text: str) -> bool:
    segs = base.split_text(base.plain_text(text), max_chars=TEXT_MAX)
    if not segs:
        return False
    for seg in segs:
        body: dict[str, Any] = {"channel": msg.conversation_id, "text": seg, "unfurl_links": False, "unfurl_media": False}
        if msg.is_group and msg.reply_to_msg:
            body["thread_ts"] = msg.reply_to_msg
        st, d = await _api("chat.postMessage", body)
        if st == 429:
            base.bump(KEY, "send_fail")
            return False
        if st != 200 or not d.get("ok"):
            base.bump(KEY, "send_fail")
            return False
    base.bump(KEY, "send_ok")
    return True


async def fetch_media(item: MediaItem) -> tuple[bytes, str]:
    if not item.ref or (item.size and item.size > base.media_max_bytes()) or not base.mime_allowed(item.mime):
        return b"", ""
    raw, ctype = await base.download(item.ref, allowed_hosts=("files.slack.com",),
                                     headers={"Authorization": f"Bearer {base.env('SLACK_BOT_TOKEN')}"})
    if not raw:
        base.bump(KEY, "media_fail")
        return b"", ""
    name = (item.name or "").replace("/", "_").strip() or f"{item.kind}{base.ext_for(ctype or item.mime, item.kind)}"
    return raw, name


async def register() -> tuple[bool, str]:
    """Slack 不允许用接口替应用登记事件地址：给出要填到应用后台的说明。"""
    if not configured():
        return False, "还没配齐 Slack 的 Bot Token 与 Signing Secret"
    if not webhook_url().startswith("https://"):
        return False, "还没有本机公网地址（https），隧道配好后再把回调地址填到 Slack 应用后台"
    return True, "凭证有效：请在 Slack 应用后台 Event Subscriptions 里填上面的回调地址，订阅 message.im 与 app_mention"
