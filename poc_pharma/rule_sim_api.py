"""规则试算接口（shared/rule_simulate·只老板·只读）。

- `GET  /api/dashboard/rules/options`：试算面板要的选项（角色 / 本企业成员 / 能力组 / 额度项 / 现在的审批设置）；
- `POST /api/dashboard/rules/simulate`：拿近 30 天的单子按「现在」与「改完」各算一遍，回「哪些单会变、怎么变」。
不写任何东西（真要改，去「员工与权限」那几个原有页面改——那里照旧要再验身）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import _boss_only
from poc_pharma.shared import isolation_center
from poc_pharma.shared import rule_simulate as rs

router = APIRouter()


class SimBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    changes: list[dict[str, Any]] = Field(default_factory=list)
    days: int = Field(default=rs.WINDOW_DAYS, ge=1, le=90)


def _eid(user: dict[str, Any]) -> int:
    if user.get("enterprise_id") is None:
        raise HTTPException(status_code=400, detail=rs.MSG["no_enterprise"])
    return int(user["enterprise_id"])


@router.get("/api/dashboard/rules/options")
async def rules_options(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.db import db_client
    from poc_pharma.shared import capability_policy, org_route, quota_items
    isolation_center.require(user)
    eid = _eid(user)
    async with db_client.get_connection() as conn:
        rows = await conn.fetch("SELECT user_id, name, role FROM app_users WHERE enterprise_id=$1 AND role <> 'boss'"
                                " AND COALESCE(status, 'active') <> 'disabled' ORDER BY user_id LIMIT 500", eid)
    await org_route.refresh()
    snap = org_route.snap_for(eid)
    settings = dict((snap or {}).get("settings") or {})
    return {"roles": [{"key": k, "name": v} for k, v in capability_policy.ROLE_CN.items()],
            "users": [{"user_id": int(r["user_id"]), "name": str(r["name"] or ""), "role": str(r["role"] or "")} for r in rows],
            "groups": [{"key": k, "name": v[0]} for k, v in capability_policy.GROUPS.items()],
            "quota_items": [{"key": k, "name": quota_items.ITEMS[k]["name"], "unit": quota_items.ITEMS[k]["unit"]}
                            for k in quota_items.WIRED],
            "settings": {"route_mode": str(settings.get("route_mode") or "stepwise"),
                         "self_quota_autopass": bool(settings.get("self_quota_autopass"))},
            "has_org": org_route.has_org(eid), "window_days": rs.WINDOW_DAYS}


@router.post("/api/dashboard/rules/simulate")
async def rules_simulate(body: SimBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    isolation_center.require(user)
    try:
        return await rs.simulate(_eid(user), body.changes, days=body.days)
    except rs.SimError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None
