"""查毒状态与查毒记录（外来文件查病毒·shared/file_guard）。

- `GET /api/dashboard/file-scan/status`：任何登录的人都能看——查毒开没开、引擎在不在、病毒库哪天更新的、本公司近 30 天
  查了几个 / 拦了几个。没配引擎如实回 state=not_configured（界面「未启用查毒」）。
- `GET /api/dashboard/file-scan/records`：老板看本企业全部；其他人只看自己上传 / 发来的（scope=all 对非老板无效）。
只读、按会话里的企业号隔离；不涉及任何价格。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from poc_pharma.dashboard_api import current_user
from poc_pharma.shared import file_guard

router = APIRouter()


@router.get("/api/dashboard/file-scan/status")
async def file_scan_status(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    out = await file_guard.status()
    out["last30"] = await file_guard.stats(user.get("enterprise_id"), 30)
    return out


@router.get("/api/dashboard/file-scan/records")
async def file_scan_records(scope: str = "mine", limit: int = 100,
                            user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    boss = str(user.get("role") or "") == "boss"
    mine = not (boss and scope == "all")
    uid = user.get("user_id") if mine else None
    if mine and uid is None:
        return {"items": [], "scope": "mine"}
    items = await file_guard.records(user.get("enterprise_id"), user_id=uid, limit=limit)
    if mine:
        for it in items:
            it.pop("user_id", None)
    return {"items": items, "scope": "mine" if mine else "all", "is_boss": boss}
