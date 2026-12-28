"""Microsoft Teams 适配器——Azure Bot（Bot Framework 连接器），默认对内（团队）。

- 回调：Bot Framework 每个请求都带 `Authorization: Bearer <JWT>`（RS256）。本机自己验（不引第三方库·只用镜像里已有的 cryptography）：
  公钥从 https://login.botframework.com/v1/.well-known/keys 取（按 kid·缓存 24 小时·刷新失败续用旧钥匙）；
  iss = https://api.botframework.com、aud = 本应用 App ID、exp / nbf 允许 5 分钟时钟误差、令牌里的 serviceUrl 要与活动里的一致。
  验不过 403。
- 入站：type=message；个人聊天（personal）直接接，群聊 / 频道只在 @ 机器人时接（entities 里 mention 指向 recipient.id）；
  身份只认事件里的 from.aadObjectId（没有时退 from.id）——绝不调 Graph 通讯录。**`TEAMS_TENANT_ID` 必填**（原来选填、不
  填就谁家租户都接——Azure 多租户机器人被别家公司装上也能对话）：活动里的租户号要与它一致，没带租户号的也不接。
- 出站：{serviceUrl}/v3/conversations/{会话}/activities（Bearer：client credentials 换的连接器令牌·提前 5 分钟换）；
  serviceUrl 只认 Bot Framework / Teams 的域名（防被伪造的活动把令牌带去别处）。群里叫的、群没放行 → 私聊本人（先建 1 对 1 会话）。
- 文件：个人聊天发来的文件给的是预签名下载地址（只认 sharepoint.com）。
"""
from __future__ import annotations

import base64
import json
import re
import time
from typing import Any
from urllib.parse import quote

from poc_pharma.channels import base
from poc_pharma.channels.base import InboundMessage, MediaItem

KEY = "teams"
REQUIRED = ("TEAMS_APP_ID", "TEAMS_APP_PASSWORD", "TEAMS_TENANT_ID")
OPENID_KEYS = "https://login.botframework.com/v1/.well-known/keys"
ISSUER = "https://api.botframework.com"
SCOPE = "https://api.botframework.com/.default"
SKEW = 300
TEXT_MAX = 20000
_SERVICE_HOSTS = ("botframework.com", "trafficmanager.net", "teams.microsoft.com")
_FILE_HOSTS = ("sharepoint.com",)
_jwks: dict[str, Any] = {"keys": {}, "at": 0.0}
_tok: dict[str, Any] = {"value": "", "exp": 0.0}
_ctx: dict[str, dict[str, str]] = {}     # 会话号 / 发送方 → {service_url, tenant, bot_id}（回复与私聊要用）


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
    explicit = base.env("TEAMS_WEBHOOK_URL")
    if explicit:
        return explicit
    pub = base.env("PUBLIC_BASE_URL").rstrip("/")
    return f"{pub}/teams/messages" if pub else ""


def service_url_ok(url: str) -> bool:
    return base.host_allowed(str(url or ""), _SERVICE_HOSTS)


# ── JWT 验证（RS256·只用 cryptography）────────────────────────────────────────
def _b64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


async def _keys(force: bool = False) -> dict[str, Any]:
    if not force and _jwks["keys"] and time.time() - float(_jwks["at"]) < 86400:
        return dict(_jwks["keys"])
    try:
        async with base.http_client(timeout=10.0) as c:
            r = await c.get(OPENID_KEYS)
            d = r.json() if r.status_code == 200 else {}
        keys = {str(k.get("kid")): k for k in (d.get("keys") or []) if isinstance(k, dict) and k.get("kid")}
        if keys:
            _jwks.update(keys=keys, at=time.time())
    except Exception as exc:  # noqa: BLE001 - 刷新失败：续用旧钥匙
        print(f"[teams] 取公钥失败(续用旧的): {type(exc).__name__}")
    return dict(_jwks["keys"])


def verify_rs256(token: str, jwk: dict[str, Any]) -> dict[str, Any] | None:
    """验签名（纯函数·不验声明）。成功 → 声明 dict。"""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, rsa
    try:
        head_b, body_b, sig_b = token.split(".")
        head = json.loads(_b64(head_b))
        if head.get("alg") != "RS256":
            return None
        pub = rsa.RSAPublicNumbers(int.from_bytes(_b64(jwk["e"]), "big"), int.from_bytes(_b64(jwk["n"]), "big")).public_key()
        pub.verify(_b64(sig_b), f"{head_b}.{body_b}".encode(), padding.PKCS1v15(), hashes.SHA256())
        claims = json.loads(_b64(body_b))
        return claims if isinstance(claims, dict) else None
    except (ValueError, KeyError, InvalidSignature, TypeError):
        return None


def claims_ok(claims: dict[str, Any], service_url: str, now: float | None = None) -> bool:
    t = now if now is not None else time.time()
    aud = claims.get("aud")
    auds = [str(a) for a in aud] if isinstance(aud, list) else [str(aud or "")]
    app_id = base.env("TEAMS_APP_ID")
    if claims.get("iss") != ISSUER or not app_id or app_id not in auds:
        return False
    if float(claims.get("exp") or 0) + SKEW < t or float(claims.get("nbf") or 0) - SKEW > t:
        return False
    su = str(claims.get("serviceurl") or claims.get("serviceUrl") or "")
    return not su or su.rstrip("/") == str(service_url or "").rstrip("/")


async def verify_request(auth_header: str, activity: dict[str, Any]) -> bool:
    tok = str(auth_header or "")
    if not tok.lower().startswith("bearer ") or not base.env("TEAMS_APP_ID"):
        return False
    tok = tok[7:].strip()
    try:
        kid = str(json.loads(_b64(tok.split(".")[0])).get("kid") or "")
    except (ValueError, IndexError):
        return False
    keys = await _keys()
    if kid not in keys:
        keys = await _keys(force=True)       # 平台轮换了钥匙
    jwk = keys.get(kid)
    if not jwk:
        return False
    claims = verify_rs256(tok, jwk)
    return bool(claims) and claims_ok(claims, str(activity.get("serviceUrl") or ""))


# ── 连接器令牌 ────────────────────────────────────────────────────────────────
def _token_url(tenant: str = "") -> str:
    t = tenant or base.env("TEAMS_TENANT_ID") or "botframework.com"
    return f"https://login.microsoftonline.com/{quote(t, safe='')}/oauth2/v2.0/token"


async def _fetch_token(app_id: str, password: str, tenant: str = "") -> tuple[int, dict[str, Any]]:
    try:
        async with base.http_client(timeout=15.0) as c:
            r = await c.post(_token_url(tenant), data={"grant_type": "client_credentials", "client_id": app_id,
                                                       "client_secret": password, "scope": SCOPE})
            try:
                d = r.json() or {}
            except ValueError:
                d = {}
    except Exception as exc:  # noqa: BLE001
        print(f"[teams] 换令牌失败(忽略): {type(exc).__name__}")
        return 0, {}
    return r.status_code, d if isinstance(d, dict) else {}


async def access_token() -> str:
    if _tok["value"] and _tok["exp"] > time.time() + 300:
        return str(_tok["value"])
    st, d = await _fetch_token(base.env("TEAMS_APP_ID"), base.env("TEAMS_APP_PASSWORD"))
    if st != 200 or not d.get("access_token"):
        base.bump(KEY, "token_fail")
        return ""
    _tok.update(value=str(d["access_token"]), exp=time.time() + int(d.get("expires_in") or 3600))
    return str(_tok["value"])


async def check_credentials(values: dict[str, str]) -> tuple[bool, int, dict[str, Any]]:
    st, d = await _fetch_token(values.get("TEAMS_APP_ID", ""), values.get("TEAMS_APP_PASSWORD", ""),
                               values.get("TEAMS_TENANT_ID", ""))
    return (st == 200 and bool(d.get("access_token"))), st, {"error": d.get("error", "")}


# ── 入站 ──────────────────────────────────────────────────────────────────────
def parse(activity: dict[str, Any]) -> list[InboundMessage]:
    if not isinstance(activity, dict) or activity.get("type") != "message":
        return []
    frm = activity.get("from") or {}
    conv = activity.get("conversation") or {}
    rec = activity.get("recipient") or {}
    sender = str(frm.get("aadObjectId") or frm.get("id") or "")
    cid = str(conv.get("id") or "")
    su = str(activity.get("serviceUrl") or "")
    if not sender or not cid or not service_url_ok(su):
        return []
    tenant = str(conv.get("tenantId") or ((activity.get("channelData") or {}).get("tenant") or {}).get("id") or "")
    want = base.env("TEAMS_TENANT_ID")
    if not want or tenant != want:
        base.bump(KEY, "foreign")            # 别的租户 / 没带租户号 / 本机没配租户号：不接
        return []
    is_group = str(conv.get("conversationType") or "personal") != "personal"
    text = str(activity.get("text") or "")
    addressed = True
    if is_group:
        addressed = any(isinstance(e, dict) and e.get("type") == "mention" and
                        str((e.get("mentioned") or {}).get("id") or "") == str(rec.get("id") or "")
                        for e in (activity.get("entities") or []))
    text = re.sub(r"<at>.*?</at>", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    m = InboundMessage(channel=KEY, account=str(rec.get("id") or "bot"), sender_id=sender, conversation_id=cid, text=text,
                       ts=time.time(), msg_id=str(activity.get("id") or ""), is_group=is_group, addressed=addressed,
                       sender_name=str(frm.get("name") or "")[:60], reply_to_msg=str(activity.get("id") or ""))
    for att in (activity.get("attachments") or [])[:5]:
        if not isinstance(att, dict):
            continue
        if att.get("contentType") == "application/vnd.microsoft.teams.file.download.info":
            dl = str((att.get("content") or {}).get("downloadUrl") or "")
            if dl:
                m.media.append(MediaItem(kind="file", ref=dl, name=str(att.get("name") or "")[:120]))
    if len(_ctx) > 5000:
        _ctx.clear()
    info = {"service_url": su.rstrip("/"), "tenant": tenant, "bot_id": str(rec.get("id") or "")}
    _ctx[cid] = info
    _ctx[f"user:{sender}"] = {**info, "member_id": str(frm.get("id") or "")}
    if not m.text and not m.media:
        return []
    return [m]


# ── 出站 ──────────────────────────────────────────────────────────────────────
async def _post(url: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    tok = await access_token()
    if not tok:
        return 0, {}
    try:
        async with base.http_client(timeout=15.0) as c:
            r = await c.post(url, json=body, headers={"Authorization": f"Bearer {tok}"})
            try:
                d = r.json() or {}
            except ValueError:
                d = {}
    except Exception as exc:  # noqa: BLE001
        print(f"[teams] 发送失败(忽略): {type(exc).__name__}")
        return 0, {}
    if r.status_code in (401, 403):
        base.bump(KEY, "token_fail")
        _tok.update(value="", exp=0.0)
    return r.status_code, d if isinstance(d, dict) else {}


async def _private_conversation(sender: str) -> tuple[str, str]:
    """群里叫的、群没放行 → 先建 1 对 1 会话（同一个租户里的同一个机器人）。返回 (会话号, serviceUrl)。"""
    info = _ctx.get(f"user:{sender}")
    if not info or not service_url_ok(info.get("service_url", "")):
        return "", ""
    st, d = await _post(f"{info['service_url']}/v3/conversations",
                        {"bot": {"id": info.get("bot_id", "")}, "members": [{"id": info.get("member_id") or sender}],
                         "tenantId": info.get("tenant", ""), "isGroup": False,
                         "channelData": {"tenant": {"id": info.get("tenant", "")}}})
    return (str(d.get("id") or ""), info["service_url"]) if st in (200, 201) else ("", "")


async def send_text(msg: InboundMessage, text: str) -> bool:
    segs = base.split_text(base.plain_text(text), max_chars=TEXT_MAX)
    if not segs:
        return False
    cid = msg.conversation_id
    info = _ctx.get(cid)
    su = (info or {}).get("service_url", "")
    if not info and not msg.is_group and cid == msg.sender_id:
        cid, su = await _private_conversation(msg.sender_id)
    if not cid or not service_url_ok(su):
        base.bump(KEY, "send_fail")
        return False
    for seg in segs:
        st, _ = await _post(f"{su}/v3/conversations/{quote(cid, safe='')}/activities",
                            {"type": "message", "text": seg, "textFormat": "plain"})
        if st not in (200, 201):
            base.bump(KEY, "send_fail")
            return False
    base.bump(KEY, "send_ok")
    return True


async def typing(msg: InboundMessage) -> None:
    info = _ctx.get(msg.conversation_id)
    if info and service_url_ok(info.get("service_url", "")):
        await _post(f"{info['service_url']}/v3/conversations/{quote(msg.conversation_id, safe='')}/activities",
                    {"type": "typing"})


async def fetch_media(item: MediaItem) -> tuple[bytes, str]:
    if not item.ref:
        return b"", ""
    raw, ctype = await base.download(item.ref, allowed_hosts=_FILE_HOSTS)
    if not raw:
        base.bump(KEY, "media_fail")
        return b"", ""
    name = (item.name or "").replace("/", "_").strip() or f"file{base.ext_for(ctype, 'file')}"
    return raw, name


async def register() -> tuple[bool, str]:
    if not configured():
        return False, "还没配齐 Teams 机器人的 App ID 与客户端密码"
    if not webhook_url().startswith("https://"):
        return False, "还没有本机公网地址（https），隧道配好后再把回调地址填到 Azure Bot 的消息传送终结点"
    return True, "凭证有效：请在 Azure Bot 的「配置」里把上面的回调地址填为消息传送终结点，并在「频道」里打开 Microsoft Teams"
