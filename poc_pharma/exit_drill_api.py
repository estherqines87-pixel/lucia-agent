"""客户退订演练接口（shared/exit_drill）。

- 厂商：`POST /api/vendor/exit-drill/{eid}`——对演示 / 练习企业完整演练（导出 → 清单 → 真删 → 核对 → 重建）·**再验身**；
- 老板：`GET /api/dashboard/exit-drill/plan`——自己企业的删除预演（只读·绝不删除）；
  `GET /api/dashboard/drills?kind=exit|attack|flow`——本企业的演练记录（退订 / 攻防 / 流程试跑共用）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from poc_pharma.dashboard_api import _boss_only
from poc_pharma.shared import drill_runs, exit_drill, isolation_center

router = APIRouter()          # 老板（客户机也挂）
@router.get("/api/dashboard/exit-drill/plan")
async def boss_exit_plan(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    isolation_center.require(user)
    if user.get("enterprise_id") is None:
        raise HTTPException(status_code=400, detail="没有企业信息")
    return await exit_drill.plan_only(int(user["enterprise_id"]), by=str(user.get("account") or "")[:80])


@router.get("/api/dashboard/drills")
async def boss_drills(kind: str = "", limit: int = 30, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    if user.get("enterprise_id") is None:
        raise HTTPException(status_code=400, detail="没有企业信息")
    return {"items": await drill_runs.list_runs(int(user["enterprise_id"]), kind or None, limit)}
