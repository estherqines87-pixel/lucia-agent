"""Facebook Messenger 与 Instagram 私信适配器（Meta Messenger Platform / Instagram Messaging API）。

两者是同一套协议（2026-10 核对 developers.facebook.com/documentation/business-messaging/messenger-platform
与 instagram-platform）：
- 入站：object=page（Messenger）/ instagram → entry[]（id=本方主页/IG 账号）.messaging[]：
  sender.id（Messenger=PSID·IG=IGSID）/ recipient.id / timestamp（毫秒）/ message{mid, text, attachments[
  {type: image|video|audio|file|…, payload.url}], is_echo, is_deleted} / postback{title, payload}。
- 出站：Messenger POST /{page-id}/messages；Instagram POST /me/messages（Instagram 登录走 graph.instagram.com，
  主页关联走 graph.facebook.com，INSTAGRAM_API_HOST 可切）；body = recipient + messaging_type + message。
  文本上限：Messenger 2000 字；Instagram 1000 字节（UTF-8）。
- **24 小时标准消息窗口**：用户最后一次发来消息后 24 小时内可回复（messaging_type=RESPONSE）。
- 窗口外只能带「消息标签」：其中 CONFIRMED_EVENT_UPDATE / ACCOUNT_UPDATE / POST_PURCHASE_UPDATE 三个已废弃（请求直接报
  错 100）；剩下的 **HUMAN_AGENT（人工客服）标签只允许真人手工回复**，7 天内有效，且应用要先过「Human Agent」权限审核。
  所以：**AI 回复一律不带标签**（结构上没有这条路径），窗口外 AI 不发、提醒老板由真人处理；`send_human_text` 留给将来
  的人工回复界面，须显式开 META_HUMAN_AGENT_ENABLED。
- 机器人须对用户每条输入都回应、30 秒内回应（Messenger 自动化体验政策）→ router 先发「正在输入」，
  慢于 CHANNEL_ACK_AFTER_SEC 先回一句「收到，正在处理」。
"""
from __future__ import annotations

import time
from typing import Any

from poc_pharma.channels import base, meta
from poc_pharma.channels.base import InboundMessage, MediaItem

_ATT_KIND = {"image": "image", "video": "video", "audio": "audio", "file": "file"}


class MetaDM:
    """Messenger / Instagram 共用实现（差异只在 env 名、发送主机/路径与文本上限）。"""

    def __init__(self, key: str, *, token_env: str, account_env: str, host_env: str, host_default: str,
                 send_path: str, text_max_chars: int = 0, text_max_bytes: int = 0,
                 extra_secret_env: str = "", strict_account: bool = True) -> None:
        self.key = key
        self.token_env = token_env
        self.account_env = account_env
        self.host_env = host_env
        self.host_default = host_default
        self.send_path = send_path
        self.text_max_chars = text_max_chars
        self.text_max_bytes = text_max_bytes
        self.extra_secret_env = extra_secret_env
        self.strict_account = strict_account

    # ── 配置 ──
    def missing(self) -> list[str]:
        if base.relay_mode(self.key):      # 一键授权接入：回调由中央验签转来，本机不需要应用密钥/校验串
            return [k for k in (self.token_env, self.account_env) if not base.env(k)]
        out = [k for k in ("META_VERIFY_TOKEN", self.token_env, self.account_env) if not base.env(k)]
        secrets = ("META_APP_SECRET",) + ((self.extra_secret_env,) if self.extra_secret_env else ())
        if not any(base.env(s) for s in secrets):
            out.insert(0, "META_APP_SECRET")
        return out

    def configured(self) -> bool:
        return not self.missing()

    def accounts(self) -> list[str]:
        return [a.strip() for a in base.env(self.account_env).split(",") if a.strip()]

    def host(self) -> str:
        h = base.env(self.host_env) or self.host_default
        return h if base.host_allowed(h + "/", ("facebook.com", "instagram.com")) else self.host_default

    def _token(self) -> str:
        return base.env(self.token_env)

    def _send_url(self, account: str) -> str:
        return meta.graph_url(self.send_path.format(account=account), host=self.host())

    # ── 入站 ──
    def parse(self, payload: dict[str, Any]) -> list[InboundMessage]:
        out: list[InboundMessage] = []
        mine = set(self.accounts())
        for entry in payload.get("entry") or []:
            account = str((entry or {}).get("id") or "")
            if self.strict_account and mine and account not in mine:
                base.bump(self.key, "foreign")              # 别的主页的消息（同一应用挂了多个主页/编号填错）
                continue
            for ev in entry.get("messaging") or []:
                msg = self._parse_event(ev or {}, account)
                if msg is not None:
                    out.append(msg)
        return out

    def _parse_event(self, ev: dict[str, Any], account: str) -> InboundMessage | None:
        sender = str(((ev.get("sender") or {}).get("id")) or "")
        if not sender or sender == account:
            return None                                     # 本方自己发的（回显）
        try:
            ts = float(ev.get("timestamp") or 0) / 1000.0
        except (TypeError, ValueError):
            ts = 0.0
        msg = InboundMessage(channel=self.key, account=account, sender_id=sender, conversation_id=sender,
                             ts=ts or time.time())
        m = ev.get("message")
        if isinstance(m, dict):
            if m.get("is_echo") or m.get("is_deleted"):
                return None
            msg.msg_id = str(m.get("mid") or "")
            msg.text = str(m.get("text") or "")
            for att in m.get("attachments") or []:
                kind = _ATT_KIND.get(str((att or {}).get("type") or ""))
                url = str(((att or {}).get("payload") or {}).get("url") or "")
                if kind and url:
                    msg.media.append(MediaItem(kind=kind, ref=url))
        elif isinstance(ev.get("postback"), dict):
            pb = ev["postback"]
            msg.msg_id = str(pb.get("mid") or f"pb:{sender}:{ev.get('timestamp')}")
            msg.text = str(pb.get("title") or pb.get("payload") or "")
        else:
            return None                                     # 已读/送达/表情回应/optin 等
        if not msg.msg_id or (not msg.text.strip() and not msg.media):
            return None
        return msg

    # ── 出站 ──
    async def _post(self, account: str, payload: dict[str, Any]) -> tuple[bool, str]:
        status, body = await meta.graph_post(self._send_url(account), token=self._token(), payload=payload)
        if status == 200 and (body.get("message_id") or body.get("recipient_id")):
            return True, ""
        return False, (meta.classify_error(status, body) if status else "send_fail")

    async def send_text_to(self, account: str, recipient: str, text: str) -> bool:
        """AI/系统回复：只在 24 小时标准窗口内发（messaging_type=RESPONSE·绝不带消息标签）。"""
        segs = base.split_text(base.plain_text(text), max_chars=self.text_max_chars,
                               max_bytes=self.text_max_bytes)
        if not (account and recipient and segs):
            return False
        last = await base.last_inbound(self.key, account, recipient)
        if not base.window_open(last):
            await self._outside_window(recipient)
            return False
        for seg in segs:
            ok, kind = await self._post(account, {"recipient": {"id": recipient}, "messaging_type": "RESPONSE",
                                                  "message": {"text": seg}})
            if not ok:
                base.bump(self.key, kind or "send_fail")
                if kind == "window_closed":
                    await self._outside_window(recipient)
                return False
        base.bump(self.key, "send_ok")
        return True

    async def send_human_text(self, account: str, recipient: str, text: str) -> bool:
        """**真人**手工回复（将来的人工回复界面用）：窗口内照常；24h~7 天带 HUMAN_AGENT 标签；超 7 天不发。
        须 META_HUMAN_AGENT_ENABLED=1（应用已过 Human Agent 权限审核）。AI 路径从不调用本函数。"""
        segs = base.split_text(base.plain_text(text), max_chars=self.text_max_chars,
                               max_bytes=self.text_max_bytes)
        if not segs:
            return False
        last = await base.last_inbound(self.key, account, recipient)
        if base.window_open(last):
            extra: dict[str, Any] = {"messaging_type": "RESPONSE"}
        elif (base.env("META_HUMAN_AGENT_ENABLED") == "1"
              and base.window_open(last, span=base.HUMAN_AGENT_SEC)):
            extra = {"messaging_type": "MESSAGE_TAG", "tag": "HUMAN_AGENT"}
        else:
            base.bump(self.key, "window_closed")
            return False
        for seg in segs:
            ok, kind = await self._post(account, {"recipient": {"id": recipient}, **extra,
                                                  "message": {"text": seg}})
            if not ok:
                base.bump(self.key, kind or "send_fail")
                return False
        base.bump(self.key, "send_ok")
        return True

    async def send_attachment_to(self, account: str, recipient: str, kind: str, url: str) -> bool:
        """发图片/语音/视频/文件（公网可访问的 https 链接）。窗口外不发。"""
        typ = {"image": "image", "audio": "audio", "voice": "audio", "video": "video", "file": "file"}.get(kind)
        if not typ or not url.startswith("https://"):
            return False
        last = await base.last_inbound(self.key, account, recipient)
        if not base.window_open(last):
            base.bump(self.key, "window_closed")
            return False
        att = {"type": typ, "payload": {"url": url, "is_reusable": True}}
        message: dict[str, Any] = ({"attachments": [att]} if (self.key == "instagram" and typ == "image")
                                   else {"attachment": att})
        ok, err = await self._post(account, {"recipient": {"id": recipient}, "messaging_type": "RESPONSE",
                                             "message": message})
        base.bump(self.key, "send_ok" if ok else (err or "send_fail"))
        return ok

    async def typing(self, account: str, recipient: str) -> None:
        if account and recipient:
            await meta.graph_post(self._send_url(account), token=self._token(), timeout=8.0,
                                  payload={"recipient": {"id": recipient}, "sender_action": "typing_on"})

    async def _outside_window(self, recipient: str) -> None:
        base.bump(self.key, "window_closed")
        try:
            from poc_pharma.shared import ops_notify
            name = base.CHANNEL_NAMES.get(self.key, self.key)
            await ops_notify.notify_oncall(
                f"{name} 客户 {base.mask_id(recipient)} 已超过 24 小时没有发消息，按平台规则 AI 不能再主动回复，"
                "这条没有发送。如需跟进，请由同事在 Meta Business Suite 收件箱里人工回复（7 天内可用）。")
        except Exception:  # noqa: BLE001
            pass

    # ── 媒体 ──
    async def fetch_media(self, item: MediaItem) -> tuple[bytes, str]:
        """附件 CDN 链接直下（只认 Meta 域名·限大小/类型/超时）。"""
        raw, ctype = await base.download(item.ref, allowed_hosts=meta.META_MEDIA_HOSTS)
        if not raw:
            base.bump(self.key, "media_fail")
            return b"", ""
        return raw, f"{item.kind}{base.ext_for(ctype, item.kind)}"

    async def subscribe_app(self) -> tuple[bool, str]:
        """一键登记：把应用订阅到主页 / IG 账号的私信事件。"""
        if not self.configured():
            return False, "还没配齐"
        acct = self.accounts()[0]
        path = f"{acct}/subscribed_apps" if self.key == "messenger" else "me/subscribed_apps"
        fields = "messages,messaging_postbacks"
        status, body = await meta.graph_post(meta.graph_url(path, host=self.host()), token=self._token(),
                                             payload={"subscribed_fields": fields})
        if status == 200 and body.get("success"):
            return True, "已登记：新私信会推到本系统"
        base.bump(self.key, "token_fail" if meta.classify_error(status, body) == "token_fail" else "send_fail")
        return False, "登记没成功：请确认访问令牌有私信管理权限"


MESSENGER = MetaDM("messenger", token_env="MESSENGER_PAGE_ACCESS_TOKEN", account_env="MESSENGER_PAGE_ID",
                   host_env="MESSENGER_API_HOST", host_default="https://graph.facebook.com",
                   send_path="{account}/messages", text_max_chars=2000)
INSTAGRAM = MetaDM("instagram", token_env="INSTAGRAM_ACCESS_TOKEN", account_env="INSTAGRAM_ACCOUNT_ID",
                   host_env="INSTAGRAM_API_HOST", host_default="https://graph.instagram.com",
                   send_path="me/messages", text_max_bytes=1000, extra_secret_env="INSTAGRAM_APP_SECRET",
                   # Instagram 登录体系里账号有两种编号（应用内编号 / 专业账号编号），回调里给的是后者，老板很容易
                   # 填成前者 → 严格比对会把消息全丢。验签已证明事件发给的是本应用，访问令牌本就只绑一个账号。
                   strict_account=False)
