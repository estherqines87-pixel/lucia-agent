"""WhatsApp Business Cloud API 适配器（Meta Graph API）。

官方协议要点（2026-10 核对 developers.facebook.com/documentation/business-messaging/whatsapp）：
- 入站：object=whatsapp_business_account → entry[].changes[].value（field=messages）：
  metadata.phone_number_id（本方号）/ contacts[].wa_id + profile.name / messages[]（id=wamid·from·timestamp·type）；
  type ∈ text / image / audio(voice=true 为语音条) / video / document(filename) / sticker / location / button /
  interactive / reaction / unsupported …；statuses[] 是我方发出消息的送达回执（failed 带 errors）。
- 媒体：GET /{media-id} 取临时 url（5 分钟有效）→ 带 Bearer 令牌下载；平台上限 图 5MB / 音视频 16MB / 文档 100MB，
  本层另按 CHANNEL_MEDIA_MAX_MB（默认 20）截断。
- 出站：POST /{phone-number-id}/messages（messaging_product=whatsapp）；文本单条 4096 字。
- **24 小时客服窗口**：用户最后一次发来消息后 24 小时内可发任意服务消息；窗口外只能发**已审批模板**。
  窗口外的普通回复本层不硬发（平台会回 131047）：配了 WHATSAPP_REENGAGE_TEMPLATE 就发模板请对方回复一句、
  把原回复暂存到对方下次开口时补发；没配就不发并提醒老板。
- 正在输入：POST messages {status: read, message_id, typing_indicator: {type: text}}（顺带标已读·最长 25 秒）。

群消息（带 group_id）本层不接：群里没有可靠的「@机器人」信号，宁可不答也不刷屏。
"""
from __future__ import annotations

import time
from typing import Any

from poc_pharma.channels import base, meta
from poc_pharma.channels.base import InboundMessage, MediaItem

KEY = "whatsapp"
REQUIRED = ("META_APP_SECRET", "META_VERIFY_TOKEN", "WHATSAPP_ACCESS_TOKEN", "WHATSAPP_PHONE_NUMBER_ID")
TEXT_MAX = 4096
_MEDIA_TYPES = {"image": "image", "audio": "audio", "video": "video", "document": "file", "sticker": "image"}
_PENDING_TTL = 7 * 86400


# 经我方 Meta 应用一键授权接入（中继模式·connect.py）：回调由中央验签后转来，本机不持有应用密钥。
_RELAY_REQUIRED = ("WHATSAPP_ACCESS_TOKEN", "WHATSAPP_PHONE_NUMBER_ID")


def required() -> tuple[str, ...]:
    return _RELAY_REQUIRED if base.relay_mode(KEY) else REQUIRED


def configured() -> bool:
    return all(base.env(k) for k in required())


def missing() -> list[str]:
    return [k for k in required() if not base.env(k)]


def phone_ids() -> list[str]:
    """本方号（可多个·逗号分隔）——每个号的工作模式见 WHATSAPP_MODE_MAP。"""
    return [p.strip() for p in base.env("WHATSAPP_PHONE_NUMBER_ID").split(",") if p.strip()]


def _token() -> str:
    return base.env("WHATSAPP_ACCESS_TOKEN")


def _location_text(loc: dict[str, Any]) -> str:
    parts = [str(loc.get(k) or "").strip() for k in ("name", "address")]
    desc = "，".join(p for p in parts if p)
    lat, lng = loc.get("latitude"), loc.get("longitude")
    coord = f"（纬度 {lat}，经度 {lng}）" if lat is not None and lng is not None else ""
    return f"用户发来一个位置：{desc}{coord}".strip()


def parse(payload: dict[str, Any]) -> list[InboundMessage]:
    """平台载荷 → 统一消息列表；顺带把送达失败回执计进健康数。不认识的类型静默跳过。"""
    out: list[InboundMessage] = []
    mine = set(phone_ids())
    for entry in payload.get("entry") or []:
        for change in (entry or {}).get("changes") or []:
            if (change or {}).get("field") != "messages":
                continue
            value = change.get("value") or {}
            account = str(((value.get("metadata") or {}).get("phone_number_id")) or "")
            if mine and account not in mine:
                base.bump(KEY, "foreign")      # 不是本实例配置的号（同一应用挂了别的号/编号填错）→ 不接、亮异常
                continue
            for st in value.get("statuses") or []:
                if (st or {}).get("status") == "failed":
                    errs = st.get("errors") or [{}]
                    kind = meta.classify_error(200, {"error": errs[0]})
                    base.bump(KEY, kind)
            names = {str(c.get("wa_id") or ""): str(((c.get("profile") or {}).get("name")) or "")
                     for c in value.get("contacts") or [] if isinstance(c, dict)}
            for m in value.get("messages") or []:
                msg = _parse_one(m or {}, account, names)
                if msg is not None:
                    out.append(msg)
    return out


def _parse_one(m: dict[str, Any], account: str, names: dict[str, str]) -> InboundMessage | None:
    sender = str(m.get("from") or "")
    mid = str(m.get("id") or "")
    if not sender or not mid or m.get("group_id"):
        return None
    try:
        ts = float(m.get("timestamp") or 0)
    except (TypeError, ValueError):
        ts = 0.0
    typ = str(m.get("type") or "")
    msg = InboundMessage(channel=KEY, account=account, sender_id=sender, conversation_id=sender,
                         ts=ts or time.time(), msg_id=mid, sender_name=names.get(sender, ""))
    if typ == "system":
        # 用户换号（平台系统消息 user_changed_number）：旧号码上的员工绑定要解除——旧号日后可能被回收给别人
        if str((m.get("system") or {}).get("type") or "") == "user_changed_number":
            msg.system = "number_changed"
            return msg
        return None
    if typ == "text":
        msg.text = str((m.get("text") or {}).get("body") or "")
    elif typ in _MEDIA_TYPES:
        obj = m.get(typ) or {}
        kind = _MEDIA_TYPES[typ]
        if typ == "audio" and obj.get("voice"):
            kind = "voice"
        msg.media.append(MediaItem(kind=kind, ref=str(obj.get("id") or ""), mime=str(obj.get("mime_type") or ""),
                                   name=str(obj.get("filename") or ""), caption=str(obj.get("caption") or "")))
        msg.text = str(obj.get("caption") or "")
    elif typ == "location":
        msg.text = _location_text(m.get("location") or {})
    elif typ == "button":
        msg.text = str((m.get("button") or {}).get("text") or "")
    elif typ == "interactive":
        it = m.get("interactive") or {}
        msg.text = str((it.get("button_reply") or it.get("list_reply") or {}).get("title") or "")
    else:
        return None                            # reaction / unsupported / system / order …
    if not msg.text.strip() and not msg.media:
        return None
    return msg


# ── 出站 ──

def _messages_url(account: str) -> str:
    return meta.graph_url(f"{account}/messages")


async def _post(account: str, payload: dict[str, Any]) -> tuple[bool, str]:
    status, body = await meta.graph_post(_messages_url(account), token=_token(),
                                         payload={"messaging_product": "whatsapp", **payload})
    if status == 200 and (body.get("messages") or body.get("success")):
        return True, ""
    kind = meta.classify_error(status, body) if status else "send_fail"
    return False, kind


async def send_text_to(account: str, to: str, text: str, *, check_window: bool = True) -> bool:
    """发文本（自动分段）。窗口外 → 转模板/提醒老板（见模块说明），绝不硬发。"""
    segs = base.split_text(base.plain_text(text, whatsapp=True), max_chars=TEXT_MAX)
    if not (account and to and segs):
        return False
    if check_window:
        last = await base.last_inbound(KEY, account, to)
        if not base.window_open(last):
            return await _outside_window(account, to, "\n\n".join(segs))
    for seg in segs:
        ok, kind = await _post(account, {"recipient_type": "individual", "to": to, "type": "text",
                                         "text": {"preview_url": False, "body": seg}})
        if not ok:
            base.bump(KEY, kind or "send_fail")
            if kind == "window_closed":
                return await _outside_window(account, to, "\n\n".join(segs))
            return False
    base.bump(KEY, "send_ok")
    return True


async def send_media_to(account: str, to: str, kind: str, link: str = "", media_id: str = "",
                        caption: str = "", filename: str = "") -> bool:
    """发图片/语音/视频/文件（link 或已上传的 media_id 二选一）。窗口外同样不硬发。"""
    typ = {"image": "image", "audio": "audio", "voice": "audio", "video": "video", "file": "document"}.get(kind)
    if not typ or not (link or media_id):
        return False
    last = await base.last_inbound(KEY, account, to)
    if not base.window_open(last):
        base.bump(KEY, "window_closed")
        return False
    obj: dict[str, Any] = {"id": media_id} if media_id else {"link": link}
    if caption and typ in ("image", "video", "document"):
        obj["caption"] = caption[:1024]
    if filename and typ == "document":
        obj["filename"] = filename[:240]
    ok, err = await _post(account, {"recipient_type": "individual", "to": to, "type": typ, typ: obj})
    base.bump(KEY, "send_ok" if ok else (err or "send_fail"))
    return ok


async def send_document_bytes(account: str, to: str, name: str, data: bytes, mime: str = "") -> bool:
    """把本机生成的文件发过去：先上传到平台拿媒体 id（POST /{号}/media·multipart），再按文档发（带文件名）。
    平台文档上限 100MB；窗口外同样不硬发（send_media_to 里判）。"""
    if not (account and to and data) or len(data) > 100 * 1024 * 1024:
        return False
    ctype = mime or "application/octet-stream"
    status, body = await meta.graph_upload(meta.graph_url(f"{account}/media"), token=_token(),
                                           data={"messaging_product": "whatsapp", "type": ctype},
                                           files={"file": (name or "file", data, ctype)})
    media_id = str(body.get("id") or "")
    if status != 200 or not media_id:
        base.bump(KEY, meta.classify_error(status, body) if status else "send_fail")
        return False
    kind = "image" if ctype.startswith("image/") and ctype in ("image/jpeg", "image/png") else "file"
    return await send_media_to(account, to, kind, media_id=media_id,
                               filename=name if kind == "file" else "")


async def send_template(account: str, to: str, name: str, lang: str = "en",
                        body_params: list[str] | None = None) -> bool:
    """发已审批模板（窗口内外都可）。模板名/语言须与 WhatsApp 管理器里审批通过的一致。"""
    tpl: dict[str, Any] = {"name": name, "language": {"code": lang or "en"}}
    if body_params:
        tpl["components"] = [{"type": "body", "parameters": [{"type": "text", "text": str(p)[:1000]}
                                                             for p in body_params]}]
    ok, err = await _post(account, {"to": to, "type": "template", "template": tpl})
    base.bump(KEY, "send_ok" if ok else (err or "send_fail"))
    return ok


def reengage_template() -> tuple[str, str] | None:
    """WHATSAPP_REENGAGE_TEMPLATE=模板名[:语言代码]（如 follow_up:zh_CN）。未配 → None。"""
    raw = base.env("WHATSAPP_REENGAGE_TEMPLATE")
    if not raw:
        return None
    name, _, lang = raw.partition(":")
    return (name.strip(), (lang.strip() or "en")) if name.strip() else None


def _pending_key(account: str, to: str) -> str:
    return f"chan:pending:{KEY}:{account}:{base.sender_hash(KEY, to)}"


async def _outside_window(account: str, to: str, text: str) -> bool:
    """窗口外：有模板 → 发模板 + 暂存原回复（对方一回话就补发）；没模板 → 不发、提醒老板。"""
    base.bump(KEY, "window_closed")
    tpl = reengage_template()
    sent = False
    if tpl:
        sent = await send_template(account, to, tpl[0], tpl[1])
        if sent:
            await base.kv_set(_pending_key(account, to), text[:8000], _PENDING_TTL)
    try:
        from poc_pharma.shared import ops_notify
        who = base.mask_id(to)
        if sent:
            note = (f"WhatsApp 客户 {who} 已超过 24 小时没有发消息，按平台规则只能发已审批模板："
                    "已发模板请对方回复，对方一回复就会把原回复补发过去。")
        else:
            note = (f"WhatsApp 客户 {who} 已超过 24 小时没有发消息，按平台规则普通回复发不出去，"
                    "这条没有发送。需要联系对方请用已审批的模板消息，或在系统设置里配置跟进模板。")
        await ops_notify.notify_oncall(note)
    except Exception:  # noqa: BLE001
        pass
    return sent


async def pop_pending(account: str, to: str) -> str | None:
    """对方重新开口（窗口重开）→ 取出窗口外暂存的回复补发。"""
    return await base.kv_pop(_pending_key(account, to))


async def typing(account: str, message_id: str) -> None:
    if not (account and message_id):
        return
    await meta.graph_post(_messages_url(account), token=_token(), timeout=8.0,
                          payload={"messaging_product": "whatsapp", "status": "read",
                                   "message_id": message_id, "typing_indicator": {"type": "text"}})


# ── 媒体 ──

async def fetch_media(item: MediaItem) -> tuple[bytes, str]:
    """media id → 临时 url → 带令牌下载（限大小/类型/超时/只认 Meta 域名）。失败 → (b"", "")。"""
    if not item.ref.isdigit():          # 媒体 id 是纯数字；别让载荷里的怪值拼进 Graph 路径
        return b"", ""
    status, info = await meta.graph_get(meta.graph_url(item.ref), token=_token())
    url = str(info.get("url") or "")
    mime = str(info.get("mime_type") or item.mime or "")
    size = int(info.get("file_size") or 0) if str(info.get("file_size") or "").isdigit() else 0
    if status != 200 or not url:
        base.bump(KEY, meta.classify_error(status, info) if status else "media_fail")
        return b"", ""
    if size > base.media_max_bytes() or not base.mime_allowed(mime):
        return b"", ""
    raw, ctype = await base.download(url, allowed_hosts=meta.META_MEDIA_HOSTS,
                                     headers={"Authorization": f"Bearer {_token()}"})
    if not raw:
        base.bump(KEY, "media_fail")
        return b"", ""
    name = (item.name or "").replace("/", "_").strip()
    if not name or "." not in name:
        name = f"{item.kind}{base.ext_for(ctype or mime, item.kind)}"
    return raw, name


async def subscribe_app() -> tuple[bool, str]:
    """一键登记：把本应用订阅到 WhatsApp 商业账号（需 WHATSAPP_BUSINESS_ACCOUNT_ID）。"""
    waba = base.env("WHATSAPP_BUSINESS_ACCOUNT_ID")
    if not (configured() and waba):
        return False, "还缺 WhatsApp 商业账号编号（WHATSAPP_BUSINESS_ACCOUNT_ID）"
    status, body = await meta.graph_post(meta.graph_url(f"{waba}/subscribed_apps"), token=_token(), payload={})
    if status == 200 and body.get("success"):
        return True, "已登记：WhatsApp 新消息会推到本系统"
    kind = meta.classify_error(status, body) if status else "send_fail"
    base.bump(KEY, kind if kind != "window_closed" else "send_fail")
    return False, "登记没成功：请确认访问令牌有该商业账号的管理权限"
