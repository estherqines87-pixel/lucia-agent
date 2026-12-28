"""AI 同事月度表现报告接口：老板与经理看（经营数据可见范围＝boss + manager）。只读、只有次数与积分。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from poc_pharma.dashboard_api import _biz_viewer
from poc_pharma.shared import ai_report

router = APIRouter()

MSG = {"no_ent": "当前账号未绑定企业", "month": "月份格式不对（例：2026-11）",
       "off": "AI 同事月度报告已关闭（老板可在「员工与权限 → 权限开关」或本页打开）"}


@router.get("/api/dashboard/ai-report")
async def ai_report_get(month: str = "", user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    eid = user.get("enterprise_id")
    if eid is None:
        raise HTTPException(status_code=400, detail=MSG["no_ent"])
    m = (month or "").strip() or ai_report.month_of()
    if not ai_report.valid_month(m):
        raise HTTPException(status_code=400, detail=MSG["month"])
    if not ai_report.enabled_for(int(eid)):
        return {"month": m, "off": True, "note": MSG["off"], "agents": [], "totals": None, "unavailable": []}
    rep = await ai_report.build(int(eid), m)
    rep.pop("enterprise_id", None)
    rep["can_toggle"] = user.get("role") == "boss"
    return rep
