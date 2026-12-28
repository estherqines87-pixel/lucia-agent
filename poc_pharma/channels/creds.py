"""授权连接的凭证仓（「用 Facebook 继续 / 粘贴 Telegram 令牌」一键开通）。

存法：Redis 哈希 `chanconn:{企业 eid}`，字段=通道，值=JSON 记录。令牌/PIN 等机密整块经
`shared/field_crypto`（Fernet·密钥 CONVO_ENC_KEY 只在 .env、不进库不进备份）加密成 `enc:v1:` 密文；
**本机没配加密密钥就拒存**（field_crypto 的「退化明文」口径适合聊天记录不丢数据，不适合平台令牌）。

生效：`refresh_overlay()` 解密后放进 base._OVERLAY（只在本进程内存）→ 各适配器按原 env 名取值。
只在**单企业实例**生效（中央多租户栈的通道层是全局一份配置，不能按企业切换——见 connect.py）。

机密纪律：任何函数的返回值里，只有 `load(...)["secrets"]` 带明文，且只在本模块与 connect.py 内用于
调平台接口；对外视图 `public_view` 一律不含机密。日志只打异常类型名。

发布连接：Facebook 主页 / Instagram / Threads 的「自动发布」授权与私信通道**分开登记**——另一张哈希 `chanpub:{企业
eid}`，键 PUBLISH_KEYS。它们不进覆盖层（refresh_overlay 只读私信表）、不进 base.CHANNELS、不进私信健康统计；加密口径与
私信完全相同（没加密密钥拒存）。
"""
from __future__ import annotations

import json
import time
from typing import Any

from poc_pharma.channels import base

_KEY = "chanconn:{eid}"
_PUB_KEY = "chanpub:{eid}"
# 发布连接键（与私信通道的 instagram 等键分开：同一个 IG 账号可以既收私信、又自动发帖，授权各管各的）
PUBLISH_KEYS: tuple[str, ...] = ("fb_publish", "ig_publish", "threads_publish", "tiktok_publish", "youtube_publish",
                                 # 国内平台：B站 / 快手（我方开放平台应用·客户授权）、微信公众号（客户自己的AppID/AppSecret·只存本机·不经中央）、企业微
                                 # 信客户朋友圈（复用本机企业微信应用·只存开关与范围）
                                 "bilibili_publish", "kuaishou_publish", "wechat_mp_publish", "wecom_moments_publish")
CHANNEL_ENV: dict[str, dict[str, str]] = {
    # 通道 → {env 名: 记录里的来源（secret:字段 / asset:字段 / const:值）}
    "whatsapp": {"WHATSAPP_ACCESS_TOKEN": "secret:token", "WHATSAPP_PHONE_NUMBER_ID": "asset:phone_number_id",
                 "WHATSAPP_BUSINESS_ACCOUNT_ID": "asset:waba_id"},
    "messenger": {"MESSENGER_PAGE_ACCESS_TOKEN": "secret:token", "MESSENGER_PAGE_ID": "asset:page_id",
                  "MESSENGER_API_HOST": "const:https://graph.facebook.com"},
    # Instagram 经 Facebook 登录接入=主页令牌 + 主页关联的专业账号；发送走 graph.facebook.com 的 /me/messages
    "instagram": {"INSTAGRAM_ACCESS_TOKEN": "secret:token", "INSTAGRAM_ACCOUNT_ID": "asset:ig_id",
                  "INSTAGRAM_API_HOST": "const:https://graph.facebook.com"},
    "telegram": {"TELEGRAM_BOT_TOKEN": "secret:token", "TELEGRAM_WEBHOOK_SECRET": "secret:webhook_secret",
                 "TELEGRAM_BOT_USERNAME": "asset:username"},
    # 粘贴凭证接入（connect_creds.py）。secret:=必填机密（加密存）；asset:=可选的非机密（编号 / 模式）
    "dingtalk": {"DINGTALK_CLIENT_ID": "secret:client_id", "DINGTALK_CLIENT_SECRET": "secret:client_secret",
                 "DINGTALK_ROBOT_CODE": "asset:robot_code"},
    "line": {"LINE_CHANNEL_ACCESS_TOKEN": "secret:token", "LINE_CHANNEL_SECRET": "secret:channel_secret",
             "LINE_BOT_USER_ID": "asset:bot_user_id"},
    "zalo": {"ZALO_APP_ID": "secret:app_id", "ZALO_APP_SECRET": "secret:app_secret",
             "ZALO_OA_SECRET_KEY": "secret:oa_secret", "ZALO_REFRESH_TOKEN": "secret:refresh_token",
             "ZALO_OA_ID": "asset:oa_id"},
    "slack": {"SLACK_BOT_TOKEN": "secret:token", "SLACK_SIGNING_SECRET": "secret:signing_secret",
              "SLACK_BOT_USER_ID": "asset:bot_user_id", "SLACK_TEAM_ID": "asset:team_id"},
    "teams": {"TEAMS_APP_ID": "secret:app_id", "TEAMS_APP_PASSWORD": "secret:app_password",
              "TEAMS_TENANT_ID": "asset:tenant_id"},
    # 邮件通道（email_api.py 接入·不是聊天通道、不进 base.CHANNELS）。只有密码是机密
    "email": {"EMAIL_PASSWORD": "secret:password", "EMAIL_IMAP_HOST": "asset:imap_host",
              "EMAIL_IMAP_PORT": "asset:imap_port", "EMAIL_IMAP_SECURITY": "asset:imap_security",
              "EMAIL_SMTP_HOST": "asset:smtp_host", "EMAIL_SMTP_PORT": "asset:smtp_port",
              "EMAIL_SMTP_SECURITY": "asset:smtp_security", "EMAIL_USER": "asset:user",
              "EMAIL_FROM": "asset:from", "EMAIL_FROM_NAME": "asset:from_name"},
}
_PUBLIC_FIELDS = ("channel", "method", "relay", "assets", "label", "connected_at", "connected_by",
                  "expires_at", "scopes", "status", "last_check", "refreshed_at")


class NotEncryptedError(RuntimeError):
    """本机没配加密密钥：拒绝保存平台令牌。"""


def encryption_ready() -> bool:
    try:
        from poc_pharma.shared import field_crypto
        return bool(field_crypto.encryption_on())
    except Exception:  # noqa: BLE001
        return False


async def _r() -> Any:
    return await base.redis()


def _hkey(eid: int, channel: str) -> str:
    """私信通道 → chanconn:{eid}；发布连接 → chanpub:{eid}。"""
    return (_PUB_KEY if channel in PUBLISH_KEYS else _KEY).format(eid=int(eid))


async def save(eid: int, channel: str, record: dict[str, Any], secrets: dict[str, str]) -> None:
    """存一条连接（覆盖同通道旧记录）。没加密密钥 → NotEncryptedError；Redis 失败 → 原样抛（调用方如实报错）。"""
    if channel not in CHANNEL_ENV and channel not in PUBLISH_KEYS:
        raise ValueError("unknown channel")
    if not encryption_ready():
        raise NotEncryptedError()
    from poc_pharma.shared import field_crypto
    blob = field_crypto.encrypt(json.dumps(secrets, ensure_ascii=False))
    if not blob.startswith("enc:"):          # 双保险：加密失败退化成明文 → 绝不落盘
        raise NotEncryptedError()
    rec = {k: record.get(k) for k in _PUBLIC_FIELDS if k in record}
    rec["channel"] = channel
    rec.setdefault("connected_at", int(time.time()))
    rec["secret"] = blob
    r = await _r()
    await r.hset(_hkey(eid, channel), mapping={channel: json.dumps(rec, ensure_ascii=False)})


async def _raw(eid: int, *, publish: bool = False) -> dict[str, dict[str, Any]]:
    r = await _r()
    raw = await r.hgetall((_PUB_KEY if publish else _KEY).format(eid=int(eid))) or {}
    allowed = PUBLISH_KEYS if publish else tuple(CHANNEL_ENV)
    out: dict[str, dict[str, Any]] = {}
    for ch, blob in raw.items():
        try:
            d = json.loads(blob)
        except (TypeError, ValueError):
            continue
        if isinstance(d, dict) and str(ch) in allowed:
            out[str(ch)] = d
    return out


def _decrypt(rec: dict[str, Any]) -> dict[str, str] | None:
    """解开机密块；密钥换了/数据坏了 → None（调用方按「需要重新连接」处理）。"""
    from poc_pharma.shared import field_crypto
    blob = str(rec.get("secret") or "")
    if not blob.startswith("enc:") or not field_crypto.encryption_on():
        return None
    try:
        d = json.loads(field_crypto.decrypt(blob))
    except (TypeError, ValueError):
        return None
    return {str(k): str(v) for k, v in d.items()} if isinstance(d, dict) else None


async def load(eid: int, channel: str) -> dict[str, Any] | None:
    """读一条（含解密后的 secrets）。读不到 → None；解不开 → secrets=None。"""
    try:
        rec = (await _raw(eid, publish=channel in PUBLISH_KEYS)).get(channel)
    except Exception:  # noqa: BLE001
        return None
    if rec is None:
        return None
    out = public_view(rec)
    out["secrets"] = _decrypt(rec)
    return out


async def load_all_public(eid: int) -> dict[str, dict[str, Any]]:
    """私信通道的全部连接（对外视图）。发布连接不在这里——见 load_all_publish_public。"""
    try:
        return {ch: public_view(rec) for ch, rec in (await _raw(eid)).items()}
    except Exception:  # noqa: BLE001
        return {}


async def load_all_publish_public(eid: int) -> dict[str, dict[str, Any]]:
    """发布连接（Facebook 主页 / Instagram / Threads 自动发布）的对外视图。"""
    try:
        return {ch: public_view(rec) for ch, rec in (await _raw(eid, publish=True)).items()}
    except Exception:  # noqa: BLE001
        return {}


def public_view(rec: dict[str, Any]) -> dict[str, Any]:
    """对外视图：绝不含机密块。"""
    return {k: rec.get(k) for k in _PUBLIC_FIELDS if k in rec}


async def update_public(eid: int, channel: str, **fields: Any) -> None:
    """只改公开字段（自检结果/状态），机密块原样保留。读不到 → 不建新记录。"""
    try:
        r = await _r()
        key = _hkey(eid, channel)
        blob = await r.hget(key, channel)
        if not blob:
            return
        rec = json.loads(blob)
        for k, v in fields.items():
            if k in _PUBLIC_FIELDS and k != "channel":
                rec[k] = v
        await r.hset(key, mapping={channel: json.dumps(rec, ensure_ascii=False)})
    except Exception as exc:  # noqa: BLE001
        print(f"[channels] 连接状态回写失败(忽略): {type(exc).__name__}")


async def delete(eid: int, channel: str) -> bool:
    r = await _r()
    return bool(await r.hdel(_hkey(eid, channel), channel))


def overlay_for(channel: str, rec: dict[str, Any], secrets: dict[str, str]) -> dict[str, str]:
    """一条连接 → 该通道的 env 覆盖值（纯函数）。缺任一必需值 → 空（宁可不点亮也不半配）。"""
    out: dict[str, str] = {}
    assets = rec.get("assets") or {}
    for env_name, src in CHANNEL_ENV.get(channel, {}).items():
        kind, _, field = src.partition(":")
        if kind == "secret":
            v = secrets.get(field, "")
        elif kind == "asset":
            v = str(assets.get(field) or "")
        else:
            v = field
        if v:
            out[env_name] = v
    required = [n for n, s in CHANNEL_ENV.get(channel, {}).items()
                if s.startswith("secret:") or n.endswith(("_PHONE_NUMBER_ID", "_PAGE_ID", "_ACCOUNT_ID"))]
    if any(n not in out for n in required):
        return {}
    if rec.get("relay"):
        out[f"LUCIA_RELAY_{channel.upper()}"] = "1"
    return out


_STATE: dict[str, Any] = {"loaded_at": 0.0, "channels": [], "relay": [], "broken": []}


async def refresh_overlay() -> dict[str, Any]:
    """把本企业已授权的连接解密进本进程覆盖层。多租户/查不到企业 → 覆盖层清空。

    返回 {channels: 已点亮, relay: 走中继的, broken: 解不开的}（供后台循环与面板用·不含机密）。"""
    values: dict[str, str] = {}
    lit: list[str] = []
    relay: list[str] = []
    broken: list[str] = []
    try:
        from poc_pharma.shared import tenant
        eid = None if tenant.is_multi_tenant_sync() else await tenant.own_eid()
        if eid:
            for ch, rec in (await _raw(int(eid))).items():
                sec = _decrypt(rec)
                if sec is None:
                    broken.append(ch)
                    continue
                ov = overlay_for(ch, rec, sec)
                if ov:
                    values.update(ov)
                    lit.append(ch)
                    if rec.get("relay"):
                        relay.append(ch)
    except Exception as exc:  # noqa: BLE001 - Redis 抖动：保留上一次的覆盖层（别把在用的通道打灭）
        print(f"[channels] 授权连接刷新失败(沿用上次): {type(exc).__name__}")
        return dict(_STATE)
    base.set_overlay(values)
    _STATE.update({"loaded_at": time.time(), "channels": lit, "relay": relay, "broken": broken})
    return dict(_STATE)


def relay_channels() -> list[str]:
    return list(_STATE.get("relay") or [])
