"""桌面更新源签名通行证。

背景：/updates/ 原是全公开 StaticFiles——electron-updater 协议本身不带鉴权，停用客户理论上仍能拉到桌面壳新版。本模块给
**桌面件**发短时签名通行证：App 登录后向自己的后端要一个带 token 的更新地址（能登录=有效客户），停用客户登录被 402 挡
死、实例 token 已收回 → 一张通行证都拿不到。

正交边界（勿越界）：
- 只闸桌面壳（latest.yml(.sig)/exe/mac.zip/blockmap/dmg）；**server/* 服务端 OTA 不归
  这里管**——那条链已有网关实例 token + Ed25519 签名清单双闸。
- `FF_UPDATES_GATE` 默认关 = 行为零变化（向后兼容·存量 桌面照旧）。
- 与价格红线/权限/license 全部无关。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import time

_TOKEN_HEX = 40          # HMAC-SHA256 十六进制截 40 位（160bit·够抗伪造）


def gate_on() -> bool:
    """桌面更新闸总开关（默认关=公开路径照旧，配好中央再开）。"""
    return os.getenv("FF_UPDATES_GATE", "0") == "1"


def _secret() -> str:
    return (os.getenv("UPDATES_FEED_SECRET", "") or "").strip()


def _sig(exp: int) -> str:
    return hmac.new(_secret().encode(), f"desktop-feed:{exp}".encode(),
                    hashlib.sha256).hexdigest()[:_TOKEN_HEX]


def make_token(ttl_sec: int = 86400) -> str | None:
    """发一张通行证：`{过期时间戳}.{HMAC}`。未配密钥 → None（发不出=fail-closed）。"""
    if not _secret():
        return None
    exp = int(time.time()) + max(60, int(ttl_sec))
    return f"{exp}.{_sig(exp)}"


def verify_token(token: str) -> bool:
    """验通行证：格式/过期/HMAC 恒定时间比对。未配密钥一律拒（fail-closed）。

    严格 ASCII 校验：token 来自 URL 路径完全可控，
    ①`isdigit()` 对全角/印度-阿拉伯数字也为 True，②`compare_digest` 遇非 ASCII str 直接抛
    TypeError → 未鉴权即可打出 500 + traceback。故先用 ASCII 白名单卡死，形状不对一律 False。"""
    if not _secret() or not token or "." not in token:
        return False
    exp_s, _, sig = token.partition(".")
    # 只认纯 ASCII 数字 + 定长小写十六进制签名（形状不符=无效证，绝不进比对）
    if not (exp_s.isascii() and exp_s.isdigit() and 1 <= len(exp_s) <= 20):
        return False
    if len(sig) != _TOKEN_HEX or not all(c in "0123456789abcdef" for c in sig):
        return False
    try:
        exp = int(exp_s)
    except ValueError:
        return False
    if exp < int(time.time()):
        return False
    return hmac.compare_digest(sig, _sig(exp))


def signed_base(public_base: str, ttl_sec: int = 86400) -> str | None:
    """带通行证的更新源根地址（electron-updater 直接当 generic feed 用）。"""
    token = make_token(ttl_sec)
    if not token:
        return None
    return f"{public_base.rstrip('/')}/updates/d/{token}/"


# 桌面件白名单：只有这些后缀/文件名归本闸管；server/* 等其余路径一概不碰。
_DESKTOP_SUFFIXES = (".exe", ".dmg", ".blockmap", "-mac.zip")
# 清单 Ed25519 签名旁路文件（桌面端验签取它）与清单同闸
_DESKTOP_NAMES = ("latest.yml", "latest-mac.yml", "latest.yml.sig", "latest-mac.yml.sig")


def is_desktop_asset(path: str) -> bool:
    """path 是否桌面壳制品（以文件名判定；带子目录的如 server/ 不算）。"""
    name = (path or "").strip("/").rsplit("/", 1)
    if len(name) > 1:                 # 子目录（server/…）不归桌面闸
        return False
    fname = name[0].lower()
    return fname in _DESKTOP_NAMES or fname.endswith(_DESKTOP_SUFFIXES)
