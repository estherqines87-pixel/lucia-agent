"""小应用接口（逻辑在 shared/mini_apps）。只在 Lucia 里用：没有任何导出成独立应用的接口。

  GET  /api/dashboard/mini-apps                     列表（老板 / 经理看全部；其他人看开着、自己能填的）+ 等我审批的条数
  POST /api/dashboard/mini-apps                     新建（老板 / 经理）
  POST /api/dashboard/mini-apps/draft               用一句话生成草稿（只返回描述给老板预览·不保存·按积分）
  POST /api/dashboard/mini-apps/{id}                修改  ·  /{id}/status 停用启用  ·  /{id}/delete 删除
  GET  /api/dashboard/mini-apps/{id}/records        记录（提交人看自己的；老板 / 经理 / 审批人看相关的）
  POST /api/dashboard/mini-apps/{id}/records        填一条
  GET  /api/dashboard/mini-apps/inbox               等我审批的
  POST /api/dashboard/mini-records/{rid}/decide     批准 / 驳回
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter()


def _cu() -> Any:
    from poc_pharma.dashboard_api import current_user
    return current_user


class AppBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(default="", max_length=60)
    kind: str = "form"
    desc: str = Field(default="", max_length=400)
    fields: list[dict[str, Any]] = Field(default_factory=list, max_length=60)
    steps: list[Any] = Field(default_factory=list, max_length=10)
    roles: list[str] = Field(default_factory=list, max_length=8)


class DraftBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    sentence: str = Field(default="", max_length=1000)


class MiniAppStatusBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    status: str = "active"


class RecordBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    values: dict[str, Any] = Field(default_factory=dict)


class MiniAppDecideBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    action: str = "approve"
    comment: str = Field(default="", max_length=500)


def _gate(user: dict[str, Any]) -> None:
    from poc_pharma.shared import mini_apps as ma
    from poc_pharma.shared import runtime_flags
    if not runtime_flags.is_on_for(user.get("enterprise_id"), ma.FLAG):
        raise HTTPException(status_code=403, detail=ma.MSG["off"])


def _bad(exc: Exception) -> HTTPException:
    from poc_pharma.shared import mini_apps as ma
    code = 404 if str(exc) in (ma.MSG["not_found"], ma.MSG["rec_nf"]) else (
        403 if str(exc) in (ma.MSG["role"], ma.MSG["no_fill"], ma.MSG["not_yours"]) else 400)
    return HTTPException(status_code=code, detail=str(exc))


@router.get("/api/dashboard/mini-apps")
async def list_apps(user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import mini_apps as ma
    from poc_pharma.shared import runtime_flags
    return {"enabled": runtime_flags.is_on_for(user.get("enterprise_id"), ma.FLAG), "items": await ma.list_for(user),
            "inbox": len(await ma.inbox(user)), "can_build": user.get("role") in ("boss", "manager"),
            "types": ma.TYPE_CN, "kinds": ma.KIND_CN}


@router.get("/api/dashboard/mini-apps/inbox")
async def app_inbox(user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import mini_apps as ma
    return {"items": await ma.inbox(user)}


@router.post("/api/dashboard/mini-apps")
async def create_app(body: AppBody, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import mini_apps as ma
    _gate(user)
    try:
        return {"ok": True, "app": await ma.create(user, body.model_dump())}
    except ma.MiniAppError as exc:
        raise _bad(exc) from None


@router.post("/api/dashboard/mini-apps/draft")
async def draft_app(body: DraftBody, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import mini_apps as ma
    _gate(user)
    if user.get("role") not in ("boss", "manager"):
        raise HTTPException(status_code=403, detail=ma.MSG["role"])
    await d._points_gate(user)
    d._set_billing_ctx(user)
    try:
        return {"ok": True, "draft": await ma.draft_from_sentence(user, body.sentence)}
    except ma.MiniAppError as exc:
        raise _bad(exc) from None


@router.post("/api/dashboard/mini-apps/{app_id}")
async def update_app(app_id: int, body: AppBody, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import mini_apps as ma
    try:
        return {"ok": True, "app": await ma.update(user, app_id, body.model_dump())}
    except ma.MiniAppError as exc:
        raise _bad(exc) from None


@router.post("/api/dashboard/mini-apps/{app_id}/status")
async def app_status(app_id: int, body: MiniAppStatusBody, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import mini_apps as ma
    try:
        await ma.set_status(user, app_id, body.status)
    except ma.MiniAppError as exc:
        raise _bad(exc) from None
    return {"ok": True}


@router.post("/api/dashboard/mini-apps/{app_id}/delete")
async def delete_app(app_id: int, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import mini_apps as ma
    try:
        await ma.remove(user, app_id)
    except ma.MiniAppError as exc:
        raise _bad(exc) from None
    return {"ok": True}


@router.get("/api/dashboard/mini-apps/{app_id}/records")
async def app_records(app_id: int, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import mini_apps as ma
    try:
        return {"items": await ma.records(user, app_id)}
    except ma.MiniAppError as exc:
        raise _bad(exc) from None


@router.post("/api/dashboard/mini-apps/{app_id}/records")
async def submit_record(app_id: int, body: RecordBody, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import mini_apps as ma
    _gate(user)
    try:
        return {"ok": True, **await ma.submit(user, app_id, body.values)}
    except ma.MiniAppError as exc:
        raise _bad(exc) from None


@router.post("/api/dashboard/mini-records/{rec_id}/decide")
async def decide_record(rec_id: int, body: MiniAppDecideBody, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import mini_apps as ma
    try:
        return {"ok": True, **await ma.decide(user, rec_id, body.action, body.comment)}
    except ma.MiniAppError as exc:
        raise _bad(exc) from None
