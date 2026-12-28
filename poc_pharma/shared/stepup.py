"""高危操作再验身（step-up·之一）。

规矩：删除账户 / 改权限开关与团队管理 / 老板直办的改价与价格导入 / 审批批准 / 积分·CDK 写操作 /
服务方后台封禁停用与充值发码 / 受信任设备「移出」——这些端点在真正做之前，要求**最近 10 分钟内验过身**：
开了二次验证的账号输验证器码（或恢复码），没开的重输登录密码；验过的时刻记进会话 `reauth_at`
（webauth.update_session），本模块只比时间。没验过 → 428 + `X-QK-Reauth: 1`（`X-QK-Reauth-Mode` 告诉前端该问码还是问密码），
前端 `withReauth()` 弹一个小框验完自动重放原请求。

不适用（放行）：legacy 共享令牌 / VENDOR_TOKEN 这类没有「人」的凭证（没有密码可重输·它们本身就是服务端密钥）。
"""
from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Depends, HTTPException

REAUTH_TTL = 10 * 60
HEADER = "X-QK-Reauth"
HEADER_MODE = "X-QK-Reauth-Mode"
MSG_REAUTH = "这是高风险操作，请再验证一次身份"
MSG_NEED_PERSONAL = "请使用个人账号登录后再操作"
MSG_CODE_NEEDED = "请输入验证器 App 里的 6 位验证码（或一个恢复码）"
MSG_PASSWORD_NEEDED = "请输入登录密码"
MSG_PASSWORD_WRONG = "密码不正确"


def applicable(user: dict[str, Any]) -> bool:
    """有「人」的会话才要求再验身；legacy 共享令牌 / VENDOR_TOKEN（无 user_id）放行。"""
    return not user.get("legacy") and user.get("user_id") is not None


def fresh(user: dict[str, Any], now: float | None = None) -> bool:
    """最近 10 分钟内验过身？"""
    try:
        at = float(user.get("reauth_at") or 0)
    except (TypeError, ValueError):
        return False
    return at > 0 and ((time.time() if now is None else now) - at) <= REAUTH_TTL


async def mode_for(user: dict[str, Any]) -> str:
    """该问验证器码还是密码：开了二次验证 → code；否则 password。判不了按 password。"""
    uid = user.get("user_id")
    if uid is None:
        return "password"
    try:
        from poc_pharma.shared import second_factor
        return "code" if await second_factor.is_enabled(int(uid)) else "password"
    except Exception:  # noqa: BLE001
        return "password"


async def require_recent(user: dict[str, Any]) -> None:
    """没在 10 分钟内验过身 → 428（带模式头）。"""
    if not applicable(user) or fresh(user):
        return
    raise HTTPException(status_code=428, detail=MSG_REAUTH,
                        headers={HEADER: "1", HEADER_MODE: await mode_for(user)})


def guarded(inner: Callable[..., Awaitable[dict[str, Any]]],
            only_if: Callable[[dict[str, Any]], bool] | None = None,
            ) -> Callable[..., Awaitable[dict[str, Any]]]:
    """把一个鉴权依赖（current_user / _boss_only / _biz_viewer / current_vendor）包成「还要再验身」版本。
    only_if：只有满足条件才要求（价格页：老板直办那条要、经理落审批单的不要）。"""
    async def _dep(user: dict[str, Any] = Depends(inner)) -> dict[str, Any]:
        if only_if is None or only_if(user):
            await require_recent(user)
        return user
    return _dep
