"""权限设置接口（c·shared/capability_policy）：老板按角色、按人勾选能用哪些功能。

全部只给老板；改动要先再验身份（与「权限开关」同口径）。对话里的确认卡执行的也是这两个函数。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict

from poc_pharma.dashboard_api import _boss_only, _boss_only_stepup
from poc_pharma.shared import capability_policy as cp

router = APIRouter()


class RoleCapBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    role: str = ""
    group: str = ""
    allowed: bool | None = None      # None = 恢复出厂


class PersonCapBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    user_id: int = 0
    group: str = ""
    allowed: bool | None = None      # None = 跟随角色


def _eid(user: dict[str, Any]) -> int:
    eid = user.get("enterprise_id")
    if eid is None:
        raise HTTPException(status_code=400, detail="当前账号未绑定企业")
    return int(eid)


def _log(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass


@router.get("/api/dashboard/capabilities")
async def get_capabilities(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.shared import runtime_flags
    out = await cp.view(_eid(user))
    out["rbac_on"] = runtime_flags.is_on_for(_eid(user), "FF_RBAC")
    return out


@router.post("/api/dashboard/capabilities/role")
async def set_role_capability(body: RoleCapBody, user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    try:
        await cp.set_rule(_eid(user), f"role:{body.role}", body.group, body.allowed,
                          by=str(user.get("account") or ""))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    _log("capability_role_set", role=body.role, group=body.group, allowed=body.allowed)
    return {"ok": True}


@router.post("/api/dashboard/capabilities/person")
async def set_person_capability(body: PersonCapBody, user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    eid = _eid(user)
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        row = await conn.fetchrow("SELECT role FROM app_users WHERE user_id=$1 AND enterprise_id=$2",
                                  int(body.user_id), eid)
    if not row:
        raise HTTPException(status_code=404, detail="没有这位员工")
    if row["role"] == "boss":
        raise HTTPException(status_code=400, detail="老板永远全部能用，不用单独设置")
    try:
        await cp.set_rule(eid, f"user:{int(body.user_id)}", body.group, body.allowed,
                          by=str(user.get("account") or ""))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    _log("capability_person_set", target=int(body.user_id), group=body.group, allowed=body.allowed)
    return {"ok": True}
