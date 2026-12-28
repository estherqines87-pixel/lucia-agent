"""客户侧调中央「商业化」接口的统一出口（在线充值 / 开票 / 工单 / 帮助中心 / 健康上报）。

两种部署两条路（与意见反馈 `feedback_relay` 同一判定）：
  · 客户实例（配了 SOUL_REMOTE_URL＝投射客户端·不是中央多租户栈）→ 经中央（实例令牌 + 边缘通行证头·`instance_headers`）；
  · 中央托管 / 开发机 → 本进程直接调中央模块（`poc_pharma.gateway.*`·客户镜像里没有这些模块＝`local()` 返回 None）。
只发调用方给的字段；不带账号原值、聊天记录。绝不抛（失败返回状态 0）。
"""
from __future__ import annotations

import hashlib
import importlib
import os
from typing import Any


def _base() -> str:
    from poc_pharma.shared import edition
    if edition.is_community():
        return ""
    return (os.getenv("SOUL_REMOTE_URL") or "").strip().rstrip("/")


def relays() -> bool:
    try:
        from poc_pharma.shared import tenant
        if tenant.is_multi_tenant_sync():
            return False
    except Exception:  # noqa: BLE001
        pass
    return _base().startswith("http")


def local(module: str) -> Any:
    """中央 / 开发机：取中央模块（`pay_core` 这类短名）；客户镜像里已剥离 → None。"""
    from poc_pharma.shared import edition
    if edition.is_community():
        return None
    try:
        return importlib.import_module(f"poc_pharma.gateway.{module}")
    except Exception:  # noqa: BLE001
        return None


_FP_PURPOSE = "commerce-op-fingerprint"


def op_fingerprint(eid: Any, uid: Any) -> str:
    """下单人 / 提交人指纹（企业 + 账号号）：中央能看出「同一个人」，看不出是谁。

    原来是无盐 sha256(企业:账号号)——企业号、账号号都是小整数，中央（或拿到上报的人）几秒就能穷举出是哪家第几号账号。现
    在配了 CONVO_ENC_KEY → 用它派生的专用子钥匙做 HMAC（field_crypto.subkey·这台机器以外算不出来）；没配 → 与原来一样
    （残差写在交接里）。"""
    raw = f"{eid}:{uid}".encode("utf-8", "surrogatepass")
    try:
        from poc_pharma.shared import field_crypto
        key = field_crypto.subkey(_FP_PURPOSE)
    except Exception:  # noqa: BLE001
        key = None
    if key:
        import hmac
        return hmac.new(key, raw, hashlib.sha256).hexdigest()[:16]
    return hashlib.sha256(raw).hexdigest()[:16]


async def call(method: str, path: str, *, json: Any = None, params: dict[str, Any] | None = None,
               timeout: float = 12.0) -> tuple[int, Any]:
    """调中央：返回 (HTTP 状态, JSON 体)；连不上 / 没配地址 → (0, None)。"""
    base = _base()
    if not base.startswith("http"):
        return 0, None
    try:
        import httpx

        from poc_pharma.shared.central_headers import instance_headers
        async with httpx.AsyncClient(timeout=timeout) as c:
            r = await c.request(method, f"{base}{path}", json=json, params=params or None, headers=instance_headers())
        try:
            data = r.json() if r.content else None
        except ValueError:
            data = None
        return int(r.status_code), data
    except Exception:  # noqa: BLE001
        return 0, None


def err_text(data: Any, default: str) -> str:
    if isinstance(data, dict):
        e = data.get("error") or data.get("detail")
        if isinstance(e, str) and e and not e.isascii():
            return e[:200]
    return default
