"""服务端镜像签名通行证（中央 `/updates/server/*` 不再匿名可下）。

背景：`/updates/server/<镜像包>` 原是公开 StaticFiles 直发——文件名可预测、版本号由公开
`/api/version` 给出，任何人不带令牌就能把整套产品镜像（加固 .so、识别栈、自编 FFmpeg）拉走
离线逆向；停用/封禁的企业也照拿。桌面件早有签名通道（shared/update_feed），服务端镜像现在
走**同款机制、不同签名域**：

- 网关 `/update/manifest` 给已验明身份的实例附「限时取货地址」（签名区外·可选）：`{base}/updates/d/{token}/server/<文
  件名>`——主镜像放 `url_direct`（存量 –更新器本就优先用它），识别/渲染镜像放 `kbv_url_direct` / `render_url_direct`
  /`render_amd_url_direct`（更新器才认·旧更新器这两样本轮拿不到、自更新后下一轮补装）。
- 中央 main 的公开路径 `server/*` 闸开即 403；签名通道只发 `server/` 目录下白名单文件名。
- 通行证与桌面件**不同签名域**（`server-feed:` vs `desktop-feed:`）：员工登录应用端拿到的
  桌面证不能顺手下服务端镜像，反之亦然。

开关（全部读 env·默认跟随桌面闸）：
- `FF_UPDATES_GATE=1` 且 `UPDATES_FEED_SECRET` 已配 → 本闸生效；`FF_UPDATES_SERVER_GATE=0` 单独关
  本闸（应急：网关没一起 rebuild、清单没附取货地址时一行退回公开直发）。
- `UPDATES_SERVER_OPEN_UNTIL`（时间戳或 YYYY-MM-DD）：「过渡放行窗口」——到期前公开路径仍放行
  但每次都记告警（给旧更新器裸下载留的后门·出厂默认不开=关）。

正交边界：只管访问控制；包完整性仍由中央签名清单里的 sha256 兜底；与价格红线/计费无关。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import os
import re
import time

from poc_pharma.shared import update_feed

_TOKEN_HEX = 40
_DOMAIN = "server-feed"
# 只认我们自己发布的镜像包文件名（服务方后台 publish 写进清单的就是这几种）——别的名字签名通道也不发
_ASSET_RE = re.compile(
    r"^(lucia-agent|lucia-agent|lucia-kbvision|lucia-render|lucia-compute)-\d+\.\d+\.\d+-(amd64|arm64)(-amd)?\.tar\.gz$")
_PUBLIC_SEG = "/updates/server/"


def gate_on() -> bool:
    """服务端镜像闸：跟随桌面闸（FF_UPDATES_GATE=1）且密钥已配；FF_UPDATES_SERVER_GATE=0 可单独关。
    密钥没配时绝不开闸——开了就是「谁都下不到」（签不出证=全网客户升不了级）。"""
    if os.getenv("FF_UPDATES_SERVER_GATE", "1").strip() == "0":
        return False
    return update_feed.gate_on() and bool(update_feed._secret())


def is_server_asset(name: str) -> bool:
    """文件名（不含目录）是否我方服务端镜像包。"""
    n = (name or "").strip()
    return bool(n) and "/" not in n and bool(_ASSET_RE.match(n))


def _sig(exp: int) -> str:
    return hmac.new(update_feed._secret().encode(), f"{_DOMAIN}:{exp}".encode(),
                    hashlib.sha256).hexdigest()[:_TOKEN_HEX]


def default_ttl() -> int:
    """取货证有效期（秒）。默认 6 小时：更新器每 30 分钟重拉清单=重拿新证，续传跨轮也不怕过期；
    请求一旦被接受就整段发完（有效期只在请求开始时核）。"""
    try:
        return max(60, int(os.getenv("UPDATES_SERVER_TOKEN_TTL_SEC", str(6 * 3600))))
    except ValueError:
        return 6 * 3600


def make_token(ttl_sec: int | None = None) -> str | None:
    """发一张服务端取货证 `{过期时间戳}.{HMAC}`；未配密钥 → None（发不出=fail-closed）。"""
    if not update_feed._secret():
        return None
    exp = int(time.time()) + max(60, int(ttl_sec or default_ttl()))
    return f"{exp}.{_sig(exp)}"


def verify_token(token: str) -> bool:
    """验取货证：形状严格 ASCII（token 来自 URL 路径·形状不对绝不进比对）/ 过期 / HMAC 恒定时间比对。
    未配密钥一律拒；桌面域的证在这里恒 False（签名域不同）。"""
    if not update_feed._secret() or not token or "." not in token:
        return False
    exp_s, _, sig = token.partition(".")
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


def signed_url(public_url: str, ttl_sec: int | None = None) -> str | None:
    """把清单里的公开地址 `…/updates/server/<文件名>` 换成带取货证的 `…/updates/d/{token}/server/<文件名>`。
    不是这个形状（自定义 CDN 等）/ 文件名不在白名单 / 签不出证 → None（调用方不附·客户走原地址）。"""
    u = str(public_url or "").strip()
    i = u.find(_PUBLIC_SEG)
    if i < 0:
        return None
    base, fname = u[:i], u[i + len(_PUBLIC_SEG):]
    if not is_server_asset(fname):
        return None
    tok = make_token(ttl_sec)
    if not tok:
        return None
    return f"{base}/updates/d/{tok}/server/{fname}"


def open_window_until() -> int:
    """过渡放行窗口截止时间戳（0=没开）。env 可写时间戳或 YYYY-MM-DD（当天 24:00 本地时区止）。"""
    raw = os.getenv("UPDATES_SERVER_OPEN_UNTIL", "").strip()
    if not raw:
        return 0
    if raw.isdigit():
        return int(raw)
    try:
        d = _dt.datetime.strptime(raw, "%Y-%m-%d")
    except ValueError:
        return 0
    return int((d + _dt.timedelta(days=1)).timestamp())


def open_window_active(now_ts: float | None = None) -> bool:
    """过渡放行窗口是否仍开着（开着=公开路径放行但记告警）。"""
    until = open_window_until()
    return until > 0 and (now_ts if now_ts is not None else time.time()) < until
