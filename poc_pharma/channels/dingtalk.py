"""钉钉适配器——企业内部应用机器人，优先 Stream 模式。

为什么 Stream 优先：Stream 模式是本机主动连钉钉（WebSocket 长连接），**不需要公网回调地址**——国内中小企业的
私有化机器大多没有 https 公网入口。HTTP 回调模式留作备选（`DINGTALK_TRANSPORT=http`·需要公网地址）。

Stream 协议（按钉钉开放平台 Stream 模式文档自己实现，没引第三方 SDK——只用镜像里已有的 websockets·BSD-3）：
  1. POST https://api.dingtalk.com/v1.0/gateway/connections/open
     {clientId, clientSecret, subscriptions:[{type:"CALLBACK", topic:"/v1.0/im/bot/messages/get"}], ua}
     → {endpoint, ticket}
  2. 连 `{endpoint}?ticket={ticket}`；每帧 JSON {specVersion, type: SYSTEM/EVENT/CALLBACK, headers:{messageId, topic, …}, data}
  3. SYSTEM/ping → 原样回；SYSTEM/disconnect → 等对方断开后重连；CALLBACK → 立刻回 ACK（code 200 + 同一 messageId），
     处理丢后台（与 webhook 立即 200 同一思路·平台超时会重投 → 按 msgId 去重）。
HTTP 回调模式验签：请求头 timestamp（毫秒）+ sign = base64(HmacSHA256(key=AppSecret, msg=timestamp+"\\n"+AppSecret))，
时间差超过 1 小时拒收。

入站（机器人收到的消息·只在单聊或群里被 @ 时推过来）：msgtype = text / richText / picture / audio（自带 recognition 转写）
/ video / file。身份只认事件里带的 senderStaffId（本企业员工编号；没有时退 senderId）——**绝不调通讯录接口**。
别的企业的人（senderCorpId 与机器人所在企业不同）一律不接（同飞书「外部租户不接」）。

出站：会话 Webhook（sessionWebhook·事件自带·过期前优先用·只认钉钉域名）→ 过期了走开放接口：单聊 oToMessages/batchSend、
群 groupMessages/send（都要机器人「企业内机器人发送消息」权限）。单条按 3000 字分段。钉钉没有「正在输入」提示。
令牌只在请求体 / 请求头里，任何日志只打异常类型名。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import time
from typing import Any
from urllib.parse import quote

from poc_pharma.channels import base
from poc_pharma.channels.base import InboundMessage, MediaItem

KEY = "dingtalk"
REQUIRED = ("DINGTALK_CLIENT_ID", "DINGTALK_CLIENT_SECRET")
API = "https://api.dingtalk.com"
BOT_TOPIC = "/v1.0/im/bot/messages/get"
TEXT_MAX = 3000
SIGN_WINDOW_MS = 3600 * 1000
_HOOK_HOSTS = ("dingtalk.com",)
# 机器人文件下载地址：钉钉自己的下载域名或其对象存储（开放接口回给的，不是用户给的）
_MEDIA_HOSTS = ("dingtalk.com", "aliyuncs.com", "dingtalkapps.com")

_token: dict[str, Any] = {"value": "", "exp": 0.0, "for": ""}
_hooks: dict[str, tuple[str, float]] = {}       # conversationId → (sessionWebhook, 过期时刻)
_stream: dict[str, Any] = {"connected": False, "since": 0.0, "last_error": "", "sig": ""}


# ── 配置 ──────────────────────────────────────────────────────────────────────
def configured() -> bool:
    return all(base.env(k) for k in REQUIRED)


def missing() -> list[str]:
    return [k for k in REQUIRED if not base.env(k)]


def client_id() -> str:
    return base.env("DINGTALK_CLIENT_ID")


def robot_code() -> str:
    """机器人编码：企业内部应用机器人默认就是应用的 Client ID（AppKey）；钉钉后台另显示了就填 DINGTALK_ROBOT_CODE。"""
    return base.env("DINGTALK_ROBOT_CODE") or client_id()


def transport() -> str:
    """stream（默认·不要公网地址）/ http（要公网 https 回调）。"""
    return "http" if base.env("DINGTALK_TRANSPORT").lower() == "http" else "stream"


def enabled() -> bool:
    """企业级总开关 FF_DINGTALK（出厂开·凭证没配齐时本来就不点亮）。"""
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on("FF_DINGTALK")
    except Exception:  # noqa: BLE001
        return True


def webhook_url() -> str:
    explicit = base.env("DINGTALK_WEBHOOK_URL")
    if explicit:
        return explicit
    pub = base.env("PUBLIC_BASE_URL").rstrip("/")
    return f"{pub}/dingtalk/webhook" if pub else ""


def stream_status() -> dict[str, Any]:
    """给面板看的 Stream 连接状态（不含任何凭证）。"""
    return {"transport": transport(), "connected": bool(_stream["connected"]),
            "since": float(_stream["since"] or 0), "last_error": str(_stream["last_error"] or "")}


# ── HTTP 回调验签 ─────────────────────────────────────────────────────────────
def sign_for(timestamp: str, secret: str) -> str:
    mac = hmac.new(secret.encode("utf-8"), f"{timestamp}\n{secret}".encode(), hashlib.sha256).digest()
    return base64.b64encode(mac).decode()


def verify_sign(timestamp: str, sign: str, now_ms: float | None = None) -> bool:
    secret = base.env("DINGTALK_CLIENT_SECRET")
    ts = str(timestamp or "").strip()
    if not secret or not sign or not ts.isdigit():
        return False
    now = now_ms if now_ms is not None else time.time() * 1000
    if abs(now - int(ts)) > SIGN_WINDOW_MS:
        return False
    return hmac.compare_digest(sign_for(ts, secret).encode(), str(sign).encode())


# ── 访问令牌 ──────────────────────────────────────────────────────────────────
async def _post(url: str, body: dict[str, Any], *, token: str = "", timeout: float = 15.0
                ) -> tuple[int, dict[str, Any]]:
    headers = {"x-acs-dingtalk-access-token": token} if token else {}
    try:
        async with base.http_client(timeout=timeout) as c:
            r = await c.post(url, json=body, headers=headers)
            try:
                d = r.json() or {}
            except ValueError:
                d = {}
            return r.status_code, d if isinstance(d, dict) else {}
    except Exception as exc:  # noqa: BLE001 - 只打类型名
        print(f"[dingtalk] 请求失败(忽略): {type(exc).__name__}")
        return 0, {}


async def access_token(force: bool = False) -> str:
    """应用访问令牌（7200 秒·提前 5 分钟换）。拿不到 → 空串（并记一次令牌失败）。"""
    cid = client_id()
    if not force and _token["value"] and _token["for"] == cid and _token["exp"] > time.time() + 300:
        return str(_token["value"])
    st, d = await _post(f"{API}/v1.0/oauth2/accessToken",
                        {"appKey": cid, "appSecret": base.env("DINGTALK_CLIENT_SECRET")})
    tok = str(d.get("accessToken") or "")
    if st != 200 or not tok:
        if st:
            base.bump(KEY, "token_fail")
        _token.update({"value": "", "exp": 0.0, "for": ""})
        return ""
    _token.update({"value": tok, "exp": time.time() + int(d.get("expireIn") or 7200), "for": cid})
    return tok


async def check_credentials(values: dict[str, str]) -> tuple[bool, int, dict[str, Any]]:
    """连通自检（粘贴凭证接入时用）：用给定的 Client ID / Secret 换一次令牌。不改任何缓存。"""
    st, d = await _post(f"{API}/v1.0/oauth2/accessToken",
                        {"appKey": values.get("DINGTALK_CLIENT_ID", ""),
                         "appSecret": values.get("DINGTALK_CLIENT_SECRET", "")})
    return (st == 200 and bool(d.get("accessToken"))), st, d


# ── 入站 ──────────────────────────────────────────────────────────────────────
def _content(data: dict[str, Any]) -> dict[str, Any]:
    c = data.get("content")
    if isinstance(c, str):
        try:
            c = json.loads(c)
        except ValueError:
            c = {}
    return c if isinstance(c, dict) else {}


def parse(data: dict[str, Any]) -> list[InboundMessage]:
    """一条机器人消息 → 统一消息。别的企业的人 / 机器人自己 / 空消息 → []。"""
    if not isinstance(data, dict):
        return []
    sender = str(data.get("senderStaffId") or data.get("senderId") or "").strip()
    conv = str(data.get("conversationId") or "").strip()
    if not sender or not conv:
        return []
    bot_corp = str(data.get("chatbotCorpId") or "")
    sender_corp = str(data.get("senderCorpId") or "")
    if bot_corp and sender_corp and bot_corp != sender_corp:
        base.bump(KEY, "foreign")            # 外部企业的人：不接（同飞书「外部租户不接」）
        return []
    if sender == str(data.get("chatbotUserId") or "\x00"):
        return []
    is_group = str(data.get("conversationType") or "1") == "2"
    msgtype = str(data.get("msgtype") or "text")
    out = InboundMessage(channel=KEY, account=str(data.get("robotCode") or robot_code() or "bot"),
                         sender_id=sender, conversation_id=conv,
                         ts=(float(data.get("createAt") or 0) / 1000.0) or time.time(),
                         msg_id=str(data.get("msgId") or ""), is_group=is_group, addressed=True,
                         sender_name=str(data.get("senderNick") or "")[:60])
    c = _content(data)
    if msgtype == "text":
        out.text = str((data.get("text") or {}).get("content") or "").strip()
    elif msgtype == "richText":
        parts: list[str] = []
        for seg in (c.get("richText") or []):
            if not isinstance(seg, dict):
                continue
            if seg.get("text"):
                parts.append(str(seg["text"]))
            code = seg.get("downloadCode") or seg.get("pictureDownloadCode")
            if code and (seg.get("type") == "picture" or seg.get("pictureDownloadCode")):
                out.media.append(MediaItem(kind="image", ref=str(code), mime="image/jpeg"))
        out.text = "".join(parts).strip()
    elif msgtype == "picture":
        code = c.get("downloadCode") or c.get("pictureDownloadCode")
        if code:
            out.media.append(MediaItem(kind="image", ref=str(code), mime="image/jpeg"))
    elif msgtype == "audio":
        rec = str(c.get("recognition") or "").strip()
        if rec:                               # 钉钉已转写：直接用文字（省一次本机识别）
            out.text = f"（语音转写）{rec}"
        elif c.get("downloadCode"):
            out.media.append(MediaItem(kind="voice", ref=str(c["downloadCode"]), mime=""))
    elif msgtype in ("video", "file"):
        if c.get("downloadCode"):
            out.media.append(MediaItem(kind=msgtype, ref=str(c["downloadCode"]),
                                       name=str(c.get("fileName") or "")[:120]))
    hook = str(data.get("sessionWebhook") or "")
    exp = float(data.get("sessionWebhookExpiredTime") or 0) / 1000.0
    if hook and exp > time.time() and base.host_allowed(hook, _HOOK_HOSTS):
        if len(_hooks) > 2000:
            for k in [k for k, (_, e) in _hooks.items() if e < time.time()]:
                _hooks.pop(k, None)
        _hooks[conv] = (hook, exp)
    if not out.text.strip() and not out.media:
        return []
    return [out]


# ── 出站 ──────────────────────────────────────────────────────────────────────
async def _send_hook(conv: str, text: str) -> bool | None:
    """有没过期的会话 Webhook → 用它发（True/False）；没有 → None（改走开放接口）。"""
    hook, exp = _hooks.get(conv, ("", 0.0))
    if not hook or exp < time.time() + 5:
        return None
    st, d = await _post(hook, {"msgtype": "text", "text": {"content": text}})
    if st == 200 and int(d.get("errcode") or 0) == 0:
        return True
    _hooks.pop(conv, None)                    # 失效了：这一段及以后都改走开放接口
    return None


async def _send_api(msg: InboundMessage, text: str) -> bool:
    tok = await access_token()
    if not tok:
        return False
    param = json.dumps({"content": text}, ensure_ascii=False)
    if msg.is_group:
        st, d = await _post(f"{API}/v1.0/robot/groupMessages/send",
                            {"robotCode": robot_code(), "openConversationId": msg.conversation_id,
                             "msgKey": "sampleText", "msgParam": param}, token=tok)
    else:
        st, d = await _post(f"{API}/v1.0/robot/oToMessages/batchSend",
                            {"robotCode": robot_code(), "userIds": [msg.sender_id],
                             "msgKey": "sampleText", "msgParam": param}, token=tok)
    if st in (401, 403):
        base.bump(KEY, "token_fail")
        _token.update(value="", exp=0.0)
    return st == 200 and not d.get("code")


async def send_text(msg: InboundMessage, text: str) -> bool:
    segs = base.split_text(base.plain_text(text), max_chars=TEXT_MAX)
    if not segs:
        return False
    for seg in segs:
        ok = await _send_hook(msg.conversation_id, seg)
        if ok is None:
            ok = await _send_api(msg, seg)
        if not ok:
            base.bump(KEY, "send_fail")
            return False
    base.bump(KEY, "send_ok")
    return True


async def fetch_media(item: MediaItem) -> tuple[bytes, str]:
    if not item.ref:
        return b"", ""
    tok = await access_token()
    if not tok:
        base.bump(KEY, "media_fail")
        return b"", ""
    st, d = await _post(f"{API}/v1.0/robot/messageFiles/download",
                        {"downloadCode": item.ref, "robotCode": robot_code()}, token=tok)
    url = str(d.get("downloadUrl") or "")
    if st != 200 or not url:
        base.bump(KEY, "media_fail")
        return b"", ""
    raw, ctype = await base.download(url, allowed_hosts=_MEDIA_HOSTS)
    if not raw:
        base.bump(KEY, "media_fail")
        return b"", ""
    name = (item.name or "").replace("/", "_").strip()
    if not name or "." not in name:
        name = f"{item.kind}{base.ext_for(ctype or item.mime, item.kind)}"
    return raw, name


# ── Stream 模式 ───────────────────────────────────────────────────────────────
def ack_frame(headers: dict[str, Any], data: Any = None, *, code: int = 200, message: str = "OK") -> str:
    """回给钉钉的确认帧（同一个 messageId）。"""
    h = {"contentType": "application/json", "messageId": str((headers or {}).get("messageId") or "")}
    body = data if isinstance(data, str) else json.dumps(data if data is not None else {"response": None})
    return json.dumps({"code": code, "headers": h, "message": message, "data": body}, ensure_ascii=False)


def handle_frame(raw: str | bytes) -> tuple[str | None, dict[str, Any] | None, bool]:
    """一帧 → (要回的帧, 要处理的机器人消息, 对方要求断开吗)。纯函数（除了去重留给 router）。"""
    try:
        frame = json.loads(raw)
    except (TypeError, ValueError):
        return None, None, False
    if not isinstance(frame, dict):
        return None, None, False
    typ = str(frame.get("type") or "")
    headers = frame.get("headers") if isinstance(frame.get("headers"), dict) else {}
    topic = str(headers.get("topic") or "")
    if typ == "SYSTEM":
        if topic == "ping":
            return ack_frame(headers, frame.get("data")), None, False
        if topic == "disconnect":
            return None, None, True
        return None, None, False
    if typ == "CALLBACK" and topic == BOT_TOPIC:
        try:
            data = json.loads(frame.get("data") or "{}")
        except (TypeError, ValueError):
            data = {}
        return ack_frame(headers), (data if isinstance(data, dict) else None), False
    if typ in ("CALLBACK", "EVENT"):           # 没订阅的话题：照样确认，别让平台反复重投
        return ack_frame(headers, {"status": "SUCCESS", "message": "success"}), None, False
    return None, None, False


async def open_connection() -> tuple[str, str]:
    """注册一次 Stream 连接 → (endpoint, ticket)。失败 → ("", "")。"""
    st, d = await _post(f"{API}/v1.0/gateway/connections/open",
                        {"clientId": client_id(), "clientSecret": base.env("DINGTALK_CLIENT_SECRET"),
                         "subscriptions": [{"type": "CALLBACK", "topic": BOT_TOPIC}],
                         "ua": "lucia-channels/1.0"})
    ep, ticket = str(d.get("endpoint") or ""), str(d.get("ticket") or "")
    if st != 200 or not ep.startswith("wss://") or not ticket:
        if st in (400, 401, 403):
            base.bump(KEY, "token_fail")
        return "", ""
    return ep, ticket


def _cred_sig() -> str:
    """凭证 / 开关 / 模式的指纹：变了就断开重连（老板在面板里换了凭证不用重启）。"""
    raw = f"{client_id()}|{base.env('DINGTALK_CLIENT_SECRET')}|{transport()}|{enabled()}"
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _should_run() -> bool:
    return configured() and transport() == "stream" and enabled()


async def _run_once(on_message: Any) -> None:
    import websockets
    ep, ticket = await open_connection()
    if not ep:
        _stream["last_error"] = "register_failed"
        return
    sig = _cred_sig()
    async with websockets.connect(f"{ep}?ticket={quote(ticket)}", open_timeout=15, max_size=4 * 1024 * 1024,
                                  ping_interval=30, ping_timeout=30) as ws:
        _stream.update(connected=True, since=time.time(), last_error="", sig=sig)
        while True:
            if _cred_sig() != sig or not _should_run():
                return                        # 换了凭证 / 关了开关 / 改成 HTTP：主动断开，外层按新配置重来
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=30)
            except TimeoutError:
                continue
            reply, data, bye = handle_frame(raw)
            if reply:
                await ws.send(reply)
            if data is not None:
                for m in parse(data):
                    on_message(m)
            if bye:
                return


async def stream_loop(on_message: Any) -> None:
    """main 生命周期里的后台循环：没配齐 / 不是 Stream 模式 / 关着 → 每 30 秒看一眼；连着 → 断了退避重连（最长 60 秒）。"""
    backoff = 2.0
    while True:
        if not _should_run():
            _stream.update(connected=False)
            await asyncio.sleep(30)
            continue
        try:
            await _run_once(on_message)
            backoff = 2.0
        except asyncio.CancelledError:
            _stream.update(connected=False)
            raise
        except Exception as exc:  # noqa: BLE001 - 只记类型名
            _stream["last_error"] = type(exc).__name__
            print(f"[dingtalk] Stream 连接中断(稍后重连): {type(exc).__name__}")
        _stream.update(connected=False)
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 60.0)


async def register() -> tuple[bool, str]:
    """「一键登记」：Stream 模式不用登记回调——试注册一次连接看凭证对不对；HTTP 模式给出要填到钉钉后台的地址。"""
    if not configured():
        return False, "还没配齐钉钉应用的 Client ID 与 Client Secret"
    if transport() == "http":
        url = webhook_url()
        if not url.startswith("https://"):
            return False, "HTTP 模式需要本机公网地址（https）；没有公网地址请改用 Stream 模式（默认）"
        return True, "请到钉钉开发者后台 → 应用 → 机器人 → 消息接收模式选「HTTP 模式」，把消息接收地址填成上面的回调地址"
    ep, _ = await open_connection()
    if not ep:
        return False, "钉钉没有接受这组凭证，请核对 Client ID / Client Secret，并确认应用里已添加机器人、消息接收模式选了 Stream 模式"
    return True, "凭证有效：本机会主动连上钉钉（Stream 模式·不需要公网地址），员工在钉钉里单聊机器人或在群里 @ 它即可"
