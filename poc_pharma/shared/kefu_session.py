"""对外客服公网会话号：`/chat` 的 `session_id` 原来访客自报、任何形状直接当 chat_id——写成 `dash:{eid}:x` 就能借「可信企业
派生」把访客的话写进别家企业的会话底账 / 自动记忆。

现在公网只认**服务端自己签发**的形状：`pub:<随机 22 位>.<HMAC 前 16 位>`。
- 签发：随机 16 字节（urlsafe）+ HMAC-SHA256(密钥, 随机段) 前 16 位；
- 核验：形状 + 常数时间比对 HMAC；不合格一律视为无会话 → 换一个新号回给页面（页面存下来下次带上）；
- 密钥：env `KEFU_SESSION_SECRET` > 本实例已有的稳定密钥（SOUL_TOKEN / ANTHROPIC_API_KEY / CONVO_ENC_KEY 之一·
  经 SHA-256 派生·不直接当 HMAC 密钥）> 进程随机（重启后老会话作废=只丢对话记忆，不影响功能）。
- `dash:` / `relay:` / `sales::` / `wecom-` / `standup` 等内部前缀在公网面硬拒（形状本身就过不了，这里再点名）。
海外四通道的会话号由 channels 层服务端生成（`<通道>:<16 位哈希>`），走 `/channel/ask`，用 `is_channel_sid` 核对。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets

PREFIX = "pub:"
_SHAPE = re.compile(r"^pub:([A-Za-z0-9_-]{22})\.([A-Za-z0-9_-]{16})$")
# IM 通道名单统一从 im_channels 取（新增钉钉 / LINE / Zalo / Slack / Teams·邮件对外会话 email）
from poc_pharma.shared.im_channels import ALL as _IM_ALL  # noqa: E402

INTERNAL_PREFIXES: tuple[str, ...] = ("dash:", "relay:", "sales::", "wecom-", "standup", "workbuddy", "concierge",
                                       *(f"{c}:" for c in _IM_ALL), "email:")
_CHANNEL_SID = re.compile(rf"^(?:{'|'.join(_IM_ALL)}|email):[0-9a-f]{{16}}$")
_proc_secret = secrets.token_bytes(32)


def _secret() -> bytes:
    explicit = (os.getenv("KEFU_SESSION_SECRET") or "").strip()
    if explicit:
        return hashlib.sha256(b"kefu-sid:" + explicit.encode()).digest()
    for name in ("SOUL_TOKEN", "ANTHROPIC_API_KEY", "CONVO_ENC_KEY"):
        v = (os.getenv(name) or "").strip()
        if v and not v.startswith("sk-mock"):
            return hashlib.sha256(b"kefu-sid:" + v.encode()).digest()
    return _proc_secret


def _mac(rand: str) -> str:
    return hmac.new(_secret(), rand.encode(), hashlib.sha256).hexdigest()[:16]


def issue() -> str:
    rand = secrets.token_urlsafe(16)[:22]
    while len(rand) < 22:   # token_urlsafe(16) 恒 22 位；防御性补齐
        rand += secrets.token_urlsafe(4)
        rand = rand[:22]
    return f"{PREFIX}{rand}.{_mac(rand)}"


def is_valid(sid: str | None) -> bool:
    """服务端签发的形状且 HMAC 对得上才算有效；内部前缀 / 任意自报形状一律 False。"""
    s = str(sid or "")
    if not s or any(s.startswith(p) for p in INTERNAL_PREFIXES):
        return False
    m = _SHAPE.match(s)
    if not m:
        return False
    return hmac.compare_digest(m.group(2).encode(), _mac(m.group(1)).encode())


def accept(sid: str | None) -> tuple[str, bool]:
    """公网入口用：返回 (本轮使用的会话号, 是否沿用了请求里的那个)。不合格 → 签发新号。"""
    if is_valid(sid):
        return str(sid), True
    return issue(), False


def is_channel_sid(sid: str | None) -> bool:
    """海外通道服务端生成的会话号形状（channels/router.py：`<通道>:<sender_hash 16 位十六进制>`）。"""
    return bool(_CHANNEL_SID.match(str(sid or "")))
