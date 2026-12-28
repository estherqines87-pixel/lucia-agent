"""实例软停门（任务4A）：付费激活 / 远程停用——网页 + 飞书 bot 一起断。

"没付款就停掉系统"的另一半： 的企业停用只断了网页登录，飞书 bot 仍照常回话。本门是**实例级总闸**——不动容器，一个状态让
整套系统拒绝服务：
- **vendor 远程停用(欠费)**：Redis `settings:service_suspended=1` → 立即停（网页登不进 + bot 不干活，
  回一句暂停话术）。vendor 在总览一键开/关。
- **license 到期**：复用 Ed25519 签名 license / 时间锁（`agents/concierge/license.py`， 现成）。

校验"宁可误停不可误放"：任何坏值=不激活。**默认(没配 license + 没停用标志)=放行**——向后兼容，
未配置时零行为变化、自测不受影响。正交价格红线：本门只决定"系统对不对外服务"，绝不碰价格/审批。

计费只按积分：原来这里还有「AI 客服付费模块」远程激活标志（settings:concierge_activated·付款 ¥10000后厂商一键激活），
随对外客服不再单独收费一起删掉；对外客服只看 is_suspended()（不看 license_ok）。整实例的 license 门（is_active 里的
license_ok·默认不配=放行）不在那次范围，原样保留。
"""
from __future__ import annotations

import os

_SUSPEND_KEY = "settings:service_suspended"
_SUSPEND_MSG_KEY = "settings:service_suspend_msg"
_DEFAULT_MSG = "服务已暂停，请联系服务提供商。"

# 进程内缓存（刷新循环每 60s 拉一次；vendor 设置时即时更新本进程）=零延迟判定，不每条消息打 Redis。
_CACHE: dict[str, object] = {"suspended": False, "msg": _DEFAULT_MSG}


def license_ok() -> bool:
    """许可校验：配了 LICENSE_FILE → Ed25519 签名 license（正式）；否则时间锁 LICENSE_EXPIRES；
    都没配 → 看 LICENSE_REQUIRED（默认 0=放行，开发/自托管用）。任何坏值=不激活（宁可误停）。

    与 concierge/service.license_ok 同源逻辑（那边 import 本函数，单一真相）。
    """
    from poc_pharma.shared import edition
    if edition.is_community():   # 社区版没有许可这回事
        return True
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    from poc_pharma.agents.concierge.license import signed_license_ok

    signed = signed_license_ok()
    if signed is not None:                       # 配了签名 license → 以它为准
        return signed
    exp = os.getenv("LICENSE_EXPIRES", "").strip()
    if not exp:                                  # 啥都没配 → 默认放行（除非显式 LICENSE_REQUIRED=1）
        return os.getenv("LICENSE_REQUIRED", "0") != "1"
    try:
        tz = ZoneInfo("Asia/Kuala_Lumpur")
        return datetime.now(tz) < datetime.strptime(exp, "%Y-%m-%d").replace(tzinfo=tz) + timedelta(days=1)
    except ValueError:
        return False                             # 格式坏 = 不激活


def is_suspended() -> bool:
    """是否被 vendor 远程停用（欠费）——同步读进程缓存，零延迟。"""
    from poc_pharma.shared import edition
    if edition.is_community():   # 社区版没有远程停用
        return False
    return bool(_CACHE.get("suspended"))


def suspend_message() -> str:
    """停用时对用户/bot 的话术（vendor 可自定义；缺省通用话术）。"""
    return str(_CACHE.get("msg") or _DEFAULT_MSG)


def is_active() -> bool:
    """整套系统当前是否对外服务：未被远程停用 且 license 有效。"""
    return (not is_suspended()) and license_ok()


async def refresh() -> None:
    """从 Redis 拉远程停用标志进缓存（刷新循环每 60s 调）。失败保留旧值，绝不误停误放。"""
    try:
        from poc_pharma.shared.webauth import _get_redis
        r = await _get_redis()
        v = await r.get(_SUSPEND_KEY)
        _CACHE["suspended"] = (v == "1")
        msg = await r.get(_SUSPEND_MSG_KEY)
        if msg:
            _CACHE["msg"] = msg
    except Exception as exc:  # noqa: BLE001 - 刷新失败保留旧值
        print(f"[instance_gate] 刷新失败(保留旧值): {exc!r}")


async def set_suspended(on: bool, reason: str = "") -> dict[str, object]:
    """vendor 设远程停用：写 Redis（跨进程持久）+ 即时更新本进程缓存。"""
    from poc_pharma.shared.webauth import _get_redis
    r = await _get_redis()
    await r.set(_SUSPEND_KEY, "1" if on else "0")
    if reason:
        await r.set(_SUSPEND_MSG_KEY, reason)
        _CACHE["msg"] = reason
    _CACHE["suspended"] = on
    return {"ok": True, "suspended": on, "message": suspend_message()}


def status() -> dict[str, object]:
    """当前实例服务状态（给 vendor 总览显示）。"""
    return {"suspended": is_suspended(), "license_ok": license_ok(),
            "active": is_active(), "message": suspend_message()}
