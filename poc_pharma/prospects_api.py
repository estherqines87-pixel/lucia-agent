"""整理潜在客户名单接口（逻辑在 shared/prospects·只老板·出厂默认关·启用前请自行确认当地合规要求）。

  GET  /api/dashboard/prospects            名单（开关关着只回 enabled=false）
  POST /api/dashboard/prospects/import     导入公开名录（CSV 文本·只留公司层面七个字段）
  POST /api/dashboard/prospects/search     联网查公开信息（按积分）
  POST /api/dashboard/prospects/{id}/delete  ·  POST /api/dashboard/prospects/clear
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter()


def _boss() -> Any:
    from poc_pharma.dashboard_api import _boss_only
    return _boss_only


class ProspectImportBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    text: str = Field(default="", max_length=1_000_000)
    source: str = Field(default="", max_length=120)


class SearchBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    industry: str = Field(default="", max_length=60)
    region: str = Field(default="", max_length=60)
    size: str = Field(default="", max_length=60)


def _on(user: dict[str, Any]) -> bool:
    from poc_pharma.shared import prospects as pr
    from poc_pharma.shared import runtime_flags
    return runtime_flags.is_on_for(user.get("enterprise_id"), pr.FLAG)


def _gate(user: dict[str, Any]) -> None:
    from poc_pharma.shared import prospects as pr
    if not _on(user):
        raise HTTPException(status_code=403, detail=pr.MSG["off"])


def _bad(exc: Exception) -> HTTPException:
    from poc_pharma.shared import prospects as pr
    return HTTPException(status_code=404 if str(exc) == pr.MSG["not_found"] else 400, detail=str(exc))


@router.get("/api/dashboard/prospects")
async def list_prospects(user: dict[str, Any] = Depends(_boss())) -> dict[str, Any]:
    from poc_pharma.shared import prospects as pr
    if not _on(user):
        return {"enabled": False, "items": [], "fields": pr.FIELD_CN}
    return {"enabled": True, "items": await pr.list_for(user), "fields": pr.FIELD_CN}


@router.post("/api/dashboard/prospects/import")
async def import_prospects(body: ProspectImportBody, user: dict[str, Any] = Depends(_boss())) -> dict[str, Any]:
    from poc_pharma.shared import prospects as pr
    _gate(user)
    try:
        return {"ok": True, **await pr.import_csv(user, body.text, body.source)}
    except pr.ProspectError as exc:
        raise _bad(exc) from None


@router.post("/api/dashboard/prospects/search")
async def search_prospects(body: SearchBody, user: dict[str, Any] = Depends(_boss())) -> dict[str, Any]:
    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import prospects as pr
    _gate(user)
    await d._points_gate(user)
    d._set_billing_ctx(user)
    try:
        return {"ok": True, **await pr.search_public(user, industry=body.industry, region=body.region, size=body.size)}
    except pr.ProspectError as exc:
        raise _bad(exc) from None


@router.post("/api/dashboard/prospects/clear")
async def clear_prospects(user: dict[str, Any] = Depends(_boss())) -> dict[str, Any]:
    from poc_pharma.shared import prospects as pr
    return {"ok": True, "deleted": await pr.clear(user)}


@router.post("/api/dashboard/prospects/{did}/delete")
async def delete_prospect(did: int, user: dict[str, Any] = Depends(_boss())) -> dict[str, Any]:
    from poc_pharma.shared import prospects as pr
    try:
        await pr.remove(user, did)
    except pr.ProspectError as exc:
        raise _bad(exc) from None
    return {"ok": True}
