"""额度设置接口（组织架构·shared/quota_policy）。

本阶段只有老板能设（角色级 + 个人级·改动要先再验身份，与「能力权限」同口径 `_boss_only_stepup`）；管理员 / 上级下发是。
全部按企业隔离（只认会话里的企业号）；个人级只能给本企业、非老板的账号设（老板不受额度限制）。改完：跳
`capability:ver`（各进程几秒内跟上）+ 本进程立刻重算在途的按上级走的审批单（额度变了，谁能终审跟着变）。留痕 quota_set
（只记企业号 / 对象 / 额度项 / 数 / 谁设的）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import _boss_only, _boss_only_stepup
from poc_pharma.shared import quota_policy as qp

router = APIRouter()


class QuotaRoleBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    role: str = Field(default="", max_length=32)
    item: str = Field(default="", max_length=32)
    limit: float | None = None       # None = 删掉（这个角色这一项不设额度）


class QuotaPersonBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    user_id: int = 0
    item: str = Field(default="", max_length=32)
    limit: float | None = None       # None = 删掉（跟随角色）


def _eid(user: dict[str, Any]) -> int:
    eid = user.get("enterprise_id")
    if eid is None:
        raise HTTPException(status_code=400, detail=qp.MSG["no_enterprise"])
    return int(eid)


def _uid(user: dict[str, Any]) -> int | None:
    try:
        return int(user["user_id"]) if user.get("user_id") is not None else None
    except (TypeError, ValueError):
        return None


async def _after(eid: int) -> None:
    """额度变了：按上级走的在途单重算一遍（谁能终审跟着变）。绝不抛。"""
    try:
        from poc_pharma.shared import approval_chain
        await approval_chain.after_org_change(eid)
    except Exception:  # noqa: BLE001
        pass


@router.get("/api/dashboard/quota")
async def quota_get(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    out = await qp.view(_eid(user))
    try:
        from poc_pharma.shared import org
        out["autopass"] = bool((await org.get_settings(_eid(user))).get("self_quota_autopass"))
    except Exception:  # noqa: BLE001
        out["autopass"] = False
    return out


@router.post("/api/dashboard/quota/role")
async def quota_set_role(body: QuotaRoleBody, user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    eid = _eid(user)
    try:
        v = await qp.set_limit(eid, f"role:{body.role}", body.item, body.limit, by_uid=_uid(user))
    except qp.QuotaError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None
    await _after(eid)
    return {"ok": True, "limit": v}


@router.post("/api/dashboard/quota/person")
async def quota_set_person(body: QuotaPersonBody, user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    eid = _eid(user)
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        row = await conn.fetchrow(qp.SQL_USER_OF, int(body.user_id), eid)
    if not row:
        raise HTTPException(status_code=404, detail=qp.MSG["no_user"])
    if str(row["role"] or "") == "boss":
        raise HTTPException(status_code=400, detail=qp.MSG["boss_unlimited"])
    try:
        v = await qp.set_limit(eid, f"user:{int(body.user_id)}", body.item, body.limit, by_uid=_uid(user))
    except qp.QuotaError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None
    await _after(eid)
    return {"ok": True, "limit": v}
