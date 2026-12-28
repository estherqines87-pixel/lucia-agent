"""开功能前算成本（shared/cost_estimate·只老板·只读）。

- `GET /api/dashboard/cost-estimate?feature=FF_X`：打开这个开关估计每月多用多少积分（员工与权限页打开开关前先问它）；
- `GET /api/dashboard/cost-estimate/all`：估算表里每个开关的现状（开 / 关）与每月积分估算。
只按积分口径；算不出就 known=false + 原因。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from poc_pharma.dashboard_api import _boss_only
from poc_pharma.shared import cost_estimate as ce
from poc_pharma.shared import isolation_center

router = APIRouter()


def _eid(user: dict[str, Any]) -> int:
    if user.get("enterprise_id") is None:
        raise HTTPException(status_code=400, detail="没有企业信息")
    return int(user["enterprise_id"])


def _state(eid: int, flag: str) -> bool | None:
    try:
        from poc_pharma.shared import runtime_flags
        if flag in runtime_flags.TOGGLEABLE:
            return bool(runtime_flags.is_on_for(eid, flag))
    except Exception:  # noqa: BLE001
        pass
    return None


@router.get("/api/dashboard/cost-estimate")
async def cost_estimate_one(feature: str, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid = _eid(user)
    await ce.refresh_stats(eid)
    out = ce.estimate_monthly_points(feature, enterprise_id=eid)
    return {"feature": feature, "name": ce.name_of(feature), "on": _state(eid, feature), **out}


@router.get("/api/dashboard/cost-estimate/all")
async def cost_estimate_all(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    isolation_center.require(user)
    eid = _eid(user)
    await ce.refresh_stats(eid)
    items = [{"feature": f, "name": ce.name_of(f), "on": _state(eid, f), **ce.estimate_monthly_points(f, enterprise_id=eid)}
             for f in ce.FEATURES]
    return {"items": items, "window_days": ce.WINDOW_DAYS}
