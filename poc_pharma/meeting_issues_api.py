"""会议问题跟踪接口（逻辑在 shared/meeting_issues）。

  GET  /api/dashboard/meeting-issues                  列表（老板 / 经理看全部；其他人看派给自己的）
  POST /api/dashboard/meeting-issues                  手动加一条（老板 / 经理）
  POST /api/dashboard/meeting-issues/from-notes       贴会议记录挑问题（老板 / 经理·按积分）
  POST /api/dashboard/meeting-issues/{id}/assign      派负责人  ·  /{id}/resolve 标解决  ·  /{id}/reopen  ·  /{id}/delete（只老板）
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter()


def _cu() -> Any:
    from poc_pharma.dashboard_api import current_user
    return current_user


class AddBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    text: str = Field(default="", max_length=400)


class NotesBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    title: str = Field(default="", max_length=120)
    text: str = Field(default="", max_length=60_000)


class IssueAssignBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    user_id: int = 0


class ResolveBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    note: str = Field(default="", max_length=600)


def _gate(user: dict[str, Any]) -> None:
    from poc_pharma.shared import meeting_issues as mi
    from poc_pharma.shared import runtime_flags
    if not runtime_flags.is_on_for(user.get("enterprise_id"), mi.FLAG):
        raise HTTPException(status_code=403, detail=mi.MSG["off"])


def _bad(exc: Exception) -> HTTPException:
    from poc_pharma.shared import meeting_issues as mi
    code = 404 if str(exc) == mi.MSG["not_found"] else (403 if str(exc) == mi.MSG["role"] else 400)
    return HTTPException(status_code=code, detail=str(exc))


@router.get("/api/dashboard/meeting-issues")
async def list_issues(user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import meeting_issues as mi
    from poc_pharma.shared import runtime_flags
    manage = user.get("role") in ("boss", "manager")
    members = [{"user_id": k, "name": v} for k, v in (await mi._names(user.get("enterprise_id"))).items()] if manage else []
    return {"enabled": runtime_flags.is_on_for(user.get("enterprise_id"), mi.FLAG), "items": await mi.list_for(user),
            "can_manage": manage, "is_boss": user.get("role") == "boss", "members": members}


@router.post("/api/dashboard/meeting-issues")
async def add_issue(body: AddBody, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import meeting_issues as mi
    _gate(user)
    try:
        return {"ok": True, "id": await mi.add(user, body.text)}
    except mi.IssueError as exc:
        raise _bad(exc) from None


@router.post("/api/dashboard/meeting-issues/from-notes")
async def issues_from_notes(body: NotesBody, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import meeting_issues as mi
    _gate(user)
    if user.get("role") not in ("boss", "manager"):
        raise HTTPException(status_code=403, detail=mi.MSG["role"])
    await d._points_gate(user)
    d._set_billing_ctx(user)
    try:
        ids = await mi.from_notes(user, body.title, body.text)
    except mi.IssueError as exc:
        raise _bad(exc) from None
    return {"ok": True, "ids": ids, "count": len(ids)}


@router.post("/api/dashboard/meeting-issues/{did}/assign")
async def assign_issue(did: int, body: IssueAssignBody, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import meeting_issues as mi
    try:
        await mi.assign(user, did, body.user_id)
    except mi.IssueError as exc:
        raise _bad(exc) from None
    return {"ok": True}


@router.post("/api/dashboard/meeting-issues/{did}/resolve")
async def resolve_issue(did: int, body: ResolveBody, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import meeting_issues as mi
    try:
        await mi.resolve(user, did, body.note)
    except mi.IssueError as exc:
        raise _bad(exc) from None
    return {"ok": True}


@router.post("/api/dashboard/meeting-issues/{did}/reopen")
async def reopen_issue(did: int, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import meeting_issues as mi
    try:
        await mi.reopen(user, did)
    except mi.IssueError as exc:
        raise _bad(exc) from None
    return {"ok": True}


@router.post("/api/dashboard/meeting-issues/{did}/delete")
async def delete_issue(did: int, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import meeting_issues as mi
    try:
        await mi.remove(user, did)
    except mi.IssueError as exc:
        raise _bad(exc) from None
    return {"ok": True}
