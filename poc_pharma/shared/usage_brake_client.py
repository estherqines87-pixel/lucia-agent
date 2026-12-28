"""用量异常刹车·客户端半场。

中央网关对某企业「本小时 AI 调用相对 7 天基线暴涨」时会限流，返回结构化 429（头 X-QK-Brake: usage·体内
qk=usage_brake）。客户端这边做三件事，保证**绝不静默拒绝**：
  1. 识别（is_brake_error）：重试层据此给用户人话，降级链据此不再换模型白打（换了也一样被限）；
  2. 通知老板（notify_boss_once）：每小时最多一次，走通知中心/秘书出站——只积分口径、不出现任何数字与技术词；
  3. 面板一键解除（status/release）：老板端点经实例令牌转到中央。中央/开发机（非投射）不受刹车，直接回未限流。
"""
from __future__ import annotations

import asyncio
import os
from typing import Any

BRAKE_MARK = "usage_brake"

# 老板看到的通知（只积分口径·无数字·无产品名·无技术词）
BOSS_TEXT = ("系统发现本企业的 AI 用量在短时间内异常激增，为保护贵司积分，已临时放缓 AI 同事的处理速度（约 1 小时后自动恢复）。"
             "如确认是正常的业务高峰，可在后台「系统」页一键解除；如不是本企业的正常操作，请检查账号安全。")

_TASKS: set[asyncio.Task[Any]] = set()


def is_brake_error(exc: BaseException) -> bool:
    """这次失败是不是被「用量异常刹车」限流（看响应头或错误体里的标识，不靠中文文案）。"""
    try:
        resp = getattr(exc, "response", None)
        hdrs = getattr(resp, "headers", None)
        if hdrs is not None and str(hdrs.get("x-qk-brake") or "").lower() == "usage":
            return True
        body = getattr(exc, "body", None)
        if isinstance(body, dict) and body.get("qk") == BRAKE_MARK:
            return True
        return f"[{BRAKE_MARK}]" in str(exc)
    except Exception:  # noqa: BLE001
        return False


def _is_instance() -> bool:
    from poc_pharma.shared import edition
    if edition.is_community():
        return False
    return bool((os.getenv("SOUL_REMOTE_URL") or "").strip())


async def notify_boss_once() -> bool:
    """每小时最多给老板发一次（Redis SET NX·锁拿不到就不发=宁漏勿刷屏）。"""
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        if not await r.set("ubrake:boss_notified", "1", nx=True, ex=3600):
            return False
        from poc_pharma.shared import tenant
        from poc_pharma.shared.secretary_outbox import notify_secretary
        eid = await tenant.own_eid()
        await notify_secretary(BOSS_TEXT, from_agent="secretary", eid=eid)
        return True
    except Exception:  # noqa: BLE001
        return False


def notify_boss_nowait() -> None:
    try:
        loop = asyncio.get_running_loop()
        t = loop.create_task(notify_boss_once())
        _TASKS.add(t)
        t.add_done_callback(_TASKS.discard)
    except Exception:  # noqa: BLE001
        pass


async def _central(method: str, path: str) -> dict[str, Any] | None:
    from poc_pharma.shared import edition
    if edition.is_community():
        return None
    base = (os.getenv("SOUL_REMOTE_URL") or "").rstrip("/")
    if not base:
        return None
    try:
        import httpx

        from poc_pharma.shared.central_headers import instance_headers
        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.request(method, f"{base}{path}", headers=instance_headers())
        if r.status_code != 200:
            return {"error": "中央暂时连不上，请稍后再试"}
        d = r.json()
        return d if isinstance(d, dict) else None
    except Exception:  # noqa: BLE001
        return {"error": "中央暂时连不上，请稍后再试"}


async def status() -> dict[str, Any]:
    """本企业是否正被限流。非投射（中央/开发机）恒为未限流。"""
    if not _is_instance():
        return {"active": False}
    d = await _central("GET", "/client/usage-brake")
    if not d or d.get("error"):
        return {"active": False, "unknown": True}
    return {"active": bool(d.get("active")), "until": d.get("until")}


async def release() -> dict[str, Any]:
    if not _is_instance():
        return {"ok": True, "released": False}
    d = await _central("POST", "/client/usage-brake/release")
    if not d or d.get("error"):
        return {"ok": False, "error": (d or {}).get("error") or "中央暂时连不上，请稍后再试"}
    try:
        from poc_pharma.shared.webauth import _get_redis
        await (await _get_redis()).delete("ubrake:boss_notified")
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "released": bool(d.get("released"))}
