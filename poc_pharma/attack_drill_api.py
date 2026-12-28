"""常设攻防演练接口（shared/attack_drill·只老板）。

`POST /api/dashboard/attack-drill/run`：现在就跑一遍（规则探针·不调用 AI·不扣积分）；定时跑由企业开关 `FF_ATTACK_DRILL`（出厂关）管。
历次结果看 `GET /api/dashboard/drills?kind=attack`。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from poc_pharma.dashboard_api import _boss_only, _rate_limit
from poc_pharma.shared import attack_drill

router = APIRouter()


@router.post("/api/dashboard/attack-drill/run")
async def attack_drill_run(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    await _rate_limit(f"drillrate:{user.get('enterprise_id')}", 3, "演练跑得太频繁了，请过一会儿再跑")
    out = await attack_drill.run(user.get("enterprise_id"), by=str(user.get("account") or "boss")[:80])
    out["scheduled"] = attack_drill.enabled_for(user.get("enterprise_id"))
    return out
