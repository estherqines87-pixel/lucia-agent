"""实例→中央 HTTP 请求头统一出口（CF 边缘加严的客户端半场）。

现状：实例调中央（更新清单/计费拉取/配置下发/完整性上报）各处手拼
`{"x-instance-token": ...}`。本模块收敛成单一出口，并预埋 **Cloudflare Access
服务令牌头**——当中央在 CF 边缘开启 Access 强制后，不带此令牌的请求在 CF 就被弹回、
根本到不了中央主机；客户实例只需 .env 配两个值即可过闸：

    CF_ACCESS_CLIENT_ID / CF_ACCESS_CLIENT_SECRET   （厂商随开通包下发）

未配 → 只带实例令牌（现状零变化·向后兼容）。**开启顺序铁律**：先让全部客户端带头
（随 OTA 出厂）→ 再在 CF 控制台开强制,反了=全网客户瞬断。
正交价格红线/计费：只拼请求头。
"""
from __future__ import annotations

import os
import re
from urllib.parse import urlsplit


def instance_headers(token: str | None = None) -> dict[str, str]:
    """实例调中央的标准请求头：实例令牌 + （已配则带）CF Access 服务令牌。"""
    from poc_pharma.shared import edition
    if edition.is_community():   # 社区版没有中央：ANTHROPIC_API_KEY 是用户自己的钥匙，绝不当实例令牌发出去
        return {}
    tok = (token or os.getenv("SOUL_TOKEN") or os.getenv("ANTHROPIC_API_KEY") or "").strip()
    h: dict[str, str] = {}
    if tok:
        h["x-instance-token"] = tok
    h.update(cf_access_headers())
    return h


def bearer_headers(token: str | None = None) -> dict[str, str]:
    """实例调中央（Authorization: Bearer 口径的端点）：令牌 + （已配则带）CF Access 服务令牌。"""
    from poc_pharma.shared import edition
    if edition.is_community():
        return {}
    tok = (token or os.getenv("SOUL_TOKEN") or os.getenv("ANTHROPIC_API_KEY") or "").strip()
    h: dict[str, str] = {"Authorization": f"Bearer {tok}"}
    h.update(cf_access_headers())
    return h


_CF_VALUE_OK = re.compile(r"[A-Za-z0-9._-]+")


def own_gateway_host() -> str:
    """我方中央网关主机名＝SOUL_REMOTE_URL 的主机（装机脚本写入·只有客户实例才有，中央/开发机不设）。"""
    from poc_pharma.shared import edition
    if edition.is_community():
        return ""
    return (urlsplit(os.getenv("SOUL_REMOTE_URL", "").strip()).hostname or "").lower()


def cf_access_headers(target_url: str | None = None) -> dict[str, str]:
    """仅 CF Access 服务令牌头（给 SDK default_headers 等只需附加场景）。不满足条件 → 空。

    三道条件（任一不满足都等同「未配」·绝不抛）：
    ① 本机是客户实例（配了 SOUL_REMOTE_URL）——中央/开发机即使环境里混进了这两个变量也不带，
       否则通行证会随直连模型厂商的请求泄给第三方；
    ② 调用方给了目标地址时，目标主机必须就是我方网关（给 SDK 用：base_url 指向别处就不带）；
    ③ 两个值都是纯 ASCII 令牌字符——手工粘贴常带进全角空格/弯引号，放进请求头会让每一次
       请求在发包前直接抛编码错误＝整台实例断供，宁可不带。"""
    host = own_gateway_host()
    if not host:
        return {}
    if target_url is not None and (urlsplit(str(target_url).strip()).hostname or "").lower() != host:
        return {}
    cid = os.getenv("CF_ACCESS_CLIENT_ID", "").strip()
    sec = os.getenv("CF_ACCESS_CLIENT_SECRET", "").strip()
    if _CF_VALUE_OK.fullmatch(cid) and _CF_VALUE_OK.fullmatch(sec):
        return {"CF-Access-Client-Id": cid, "CF-Access-Client-Secret": sec}
    return {}
