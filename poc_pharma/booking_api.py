"""客服帮客户预约接口（逻辑在 shared/booking·约是 Ann 在对外客服里约的）。

  GET  /api/dashboard/booking              设置（老板 / 经理）+ 预约列表（老板 / 经理 / 通知名单里的人）
  POST /api/dashboard/booking/config       改设置（老板 / 经理）
  POST /api/dashboard/booking/{id}/status  完成 / 取消
  POST /api/dashboard/booking/{id}/delete  按条删除（只老板·联系方式 + 需求原话整条删）
"""
from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter()


def _cu() -> Any:
    from poc_pharma.dashboard_api import current_user
    return current_user


class BookingCfgBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    enabled: bool = False
    kinds: list[dict[str, Any]] = Field(default_factory=list, max_length=10)
    weekdays: list[int] = Field(default_factory=list, max_length=7)
    start: str = "09:00"
    end: str = "18:00"
    days_ahead: int = 14
    notify: list[int] = Field(default_factory=list, max_length=40)
    calendar: bool = False
    address: str = Field(default="", max_length=400)


class BookingStatusBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    status: str = ""


def _bad(exc: Exception) -> HTTPException:
    from poc_pharma.shared import booking as bk
    code = 404 if str(exc) == bk.MSG["not_found"] else (403 if str(exc) in (bk.MSG["role"], bk.MSG["boss_only"]) else 400)
    return HTTPException(status_code=code, detail=str(exc))


@router.get("/api/dashboard/booking")
async def get_booking(user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import booking as bk
    from poc_pharma.shared import runtime_flags, webauth
    eid = user.get("enterprise_id")
    manage = user.get("role") in ("boss", "manager")
    out: dict[str, Any] = {"enabled": runtime_flags.is_on_for(eid, bk.FLAG), "can_manage": manage,
                           "items": await bk.list_for(user)}
    if manage:
        cfg, _ = await bk.get_cfg(eid, fresh=True)
        out["config"] = {k: v for k, v in cfg.items() if not k.startswith("_")}
        out["members"] = [{"user_id": int(m["user_id"]), "name": str(m.get("display_name") or m.get("name") or m.get("account") or "")}
                          for m in (await webauth.list_enterprise_members(int(eid)) if eid is not None else [])
                          if str(m.get("status") or "") == "active"]
        out["feishu"] = bool(os.getenv("FEISHU_APP_ID"))
    return out


@router.post("/api/dashboard/booking/config")
async def set_config(body: BookingCfgBody, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import booking as bk
    from poc_pharma.shared import runtime_flags
    if not runtime_flags.is_on_for(user.get("enterprise_id"), bk.FLAG):
        raise HTTPException(status_code=403, detail=bk.MSG["off"])
    try:
        return {"ok": True, "config": await bk.save_cfg(user, body.model_dump())}
    except bk.BookingError as exc:
        raise _bad(exc) from None


@router.post("/api/dashboard/booking/{rid}/status")
async def booking_status(rid: int, body: BookingStatusBody, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import booking as bk
    try:
        await bk.set_status(user, rid, body.status)
    except bk.BookingError as exc:
        raise _bad(exc) from None
    return {"ok": True}


@router.post("/api/dashboard/booking/{rid}/delete")
async def booking_delete(rid: int, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    """老板按条删除（个人信息删除请求走这里·非老板 403）。"""
    from poc_pharma.shared import booking as bk
    try:
        await bk.remove(user, rid)
    except bk.BookingError as exc:
        raise _bad(exc) from None
    return {"ok": True}
