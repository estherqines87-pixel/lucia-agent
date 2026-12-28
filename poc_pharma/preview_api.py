"""群发预演 / 知识库影响预演接口（只老板·只读·不调用 AI）。

- `POST /api/dashboard/preview/broadcast`：群发前看 3 个真实客户各自收到的样子（shared/broadcast_preview）；
- `POST /api/dashboard/preview/kb-impact`：上传新资料前，看它会改变 AI 哪些回答（shared/kb_impact）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import _boss_only
from poc_pharma.shared import broadcast_preview as bp
from poc_pharma.shared import isolation_center

router = APIRouter()


class BroadcastBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    kind: str = Field(default="回访", max_length=10)
    template: str = Field(default="", max_length=4000)
    sample: int = Field(default=3, ge=1, le=bp.SAMPLE_MAX)


@router.post("/api/dashboard/preview/broadcast")
async def preview_broadcast(body: BroadcastBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    isolation_center.require(user)
    try:
        return await bp.preview(user.get("enterprise_id"), body.kind, body.template, sample=body.sample)
    except bp.PreviewError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None


class KbImpactBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(default="", max_length=200)
    text: str = Field(default="", max_length=400_000)
    questions: list[str] = Field(default_factory=list, max_length=20)
    sensitivity: str = Field(default="internal", max_length=16)


@router.post("/api/dashboard/preview/kb-impact")
async def preview_kb_impact(body: KbImpactBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    isolation_center.require(user)
    from poc_pharma.dashboard_api import _kb_scope
    from poc_pharma.shared import kb_impact
    scope = await _kb_scope("", user)
    try:
        return await kb_impact.preview(scope, body.name, body.text, body.questions, eid=user.get("enterprise_id"),
                                       sensitivity=body.sensitivity if body.sensitivity in ("public", "internal", "confidential")
                                       else "internal")
    except kb_impact.ImpactError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None


@router.get("/api/dashboard/zones")
async def isolation_zones(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """隔离区状态（系统页一张卡·只读·只问各区自己的健康接口）。"""
    from poc_pharma.shared import isolation_zones as iz
    return {"zones": await iz.overview(user.get("enterprise_id"))}
