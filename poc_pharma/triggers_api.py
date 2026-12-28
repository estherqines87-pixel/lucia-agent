"""条件触发自动做事接口（逻辑在 shared/auto_triggers）。只老板和经理（经理只看自己建的）。

  GET  /api/dashboard/triggers                 列表 + 可选条件 / 动作 / 同事
  POST /api/dashboard/triggers                 新建
  POST /api/dashboard/triggers/{id}            修改
  POST /api/dashboard/triggers/{id}/status     暂停 / 启用
  POST /api/dashboard/triggers/{id}/run        现在跑一次（看看会命中什么·动作照样做）
  POST /api/dashboard/triggers/{id}/delete
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter()


def _biz() -> Any:
    from poc_pharma.dashboard_api import _biz_viewer
    return _biz_viewer


class RuleBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(default="", max_length=60)
    condition: str = ""
    days: int | None = None
    threshold: int | None = None
    category: str = Field(default="", max_length=60)
    vip_only: bool = False
    action: str = "notify"
    agent: str = "client"
    instruction: str = Field(default="", max_length=1000)
    check_hours: int | None = None
    cooldown_days: int | None = None


class TriggerStatusBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    status: str = "active"


def _bad(exc: Exception) -> HTTPException:
    from poc_pharma.shared import auto_triggers as at
    return HTTPException(status_code=404 if str(exc) == at.MSG["not_found"] else 400, detail=str(exc))


def _gate(user: dict[str, Any]) -> None:
    from poc_pharma.shared import auto_triggers as at
    from poc_pharma.shared import runtime_flags
    if not runtime_flags.is_on_for(user.get("enterprise_id"), at.FLAG):
        raise HTTPException(status_code=403, detail=at.MSG["off"])


def _body(b: RuleBody) -> dict[str, Any]:
    return {k: v for k, v in b.model_dump().items() if v is not None}


@router.get("/api/dashboard/triggers")
async def list_triggers(user: dict[str, Any] = Depends(_biz())) -> dict[str, Any]:
    from poc_pharma.shared import auto_triggers as at
    from poc_pharma.shared import runtime_flags
    return {"enabled": runtime_flags.is_on_for(user.get("enterprise_id"), at.FLAG), "items": await at.list_for(user),
            "conditions": at.CONDITIONS, "actions": at.ACTIONS, "agents": at.AGENTS}


@router.post("/api/dashboard/triggers")
async def create_trigger(body: RuleBody, user: dict[str, Any] = Depends(_biz())) -> dict[str, Any]:
    from poc_pharma.shared import auto_triggers as at
    _gate(user)
    try:
        return {"ok": True, "rule": await at.create(user, _body(body))}
    except at.TriggerError as exc:
        raise _bad(exc) from None


@router.post("/api/dashboard/triggers/{did}")
async def update_trigger(did: int, body: RuleBody, user: dict[str, Any] = Depends(_biz())) -> dict[str, Any]:
    from poc_pharma.shared import auto_triggers as at
    try:
        return {"ok": True, "rule": await at.update(user, did, _body(body))}
    except at.TriggerError as exc:
        raise _bad(exc) from None


@router.post("/api/dashboard/triggers/{did}/status")
async def trigger_status(did: int, body: TriggerStatusBody, user: dict[str, Any] = Depends(_biz())) -> dict[str, Any]:
    from poc_pharma.shared import auto_triggers as at
    try:
        await at.set_status(user, did, body.status)
    except at.TriggerError as exc:
        raise _bad(exc) from None
    return {"ok": True}


@router.post("/api/dashboard/triggers/{did}/run")
async def run_trigger(did: int, user: dict[str, Any] = Depends(_biz())) -> dict[str, Any]:
    from poc_pharma.shared import auto_triggers as at
    _gate(user)
    try:
        return {"ok": True, **await at.run_now(user, did)}
    except at.TriggerError as exc:
        raise _bad(exc) from None


@router.post("/api/dashboard/triggers/{did}/delete")
async def delete_trigger(did: int, user: dict[str, Any] = Depends(_biz())) -> dict[str, Any]:
    from poc_pharma.shared import auto_triggers as at
    try:
        await at.remove(user, did)
    except at.TriggerError as exc:
        raise _bad(exc) from None
    return {"ok": True}
