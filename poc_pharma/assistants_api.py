"""专项小助手接口（逻辑在 shared/custom_assistants）。

  GET  /api/dashboard/assistants                列表（老板看全部；其他人只看开着、自己角色能用的）+ 老板的建助手选项
  POST /api/dashboard/assistants                新建（只老板）
  POST /api/dashboard/assistants/{id}           修改（只老板）
  POST /api/dashboard/assistants/{id}/status    停用 / 启用（只老板）
  POST /api/dashboard/assistants/{id}/delete    删除（只老板）
  POST /api/dashboard/assistants/{id}/ask       跟助手说话：转给托管同事走对话中枢同一条路（会话号 a{助手号}x…）
同一套增删改也接在对话确认卡上（shared/biz_actions），两边调的是同一组函数。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter()


def _cu() -> Any:
    from poc_pharma.dashboard_api import current_user
    return current_user


def _boss() -> Any:
    from poc_pharma.dashboard_api import _boss_only
    return _boss_only


class AssistantBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = Field(default="", max_length=60)
    purpose: str = Field(default="", max_length=3000)
    groups: list[str] = Field(default_factory=list, max_length=30)
    kb_mode: str = "none"
    kb_sources: list[str] = Field(default_factory=list, max_length=200)
    roles: list[str] = Field(default_factory=list, max_length=8)


class AssistantStatusBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    status: str = "active"


class AssistantAskBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    message: str = Field(default="", max_length=20_000)
    conv: str = Field(default="", max_length=40)


def _on(user: dict[str, Any]) -> bool:
    from poc_pharma.shared import custom_assistants as ca
    from poc_pharma.shared import runtime_flags
    return runtime_flags.is_on_for(user.get("enterprise_id"), ca.FLAG)


def _err(exc: Exception) -> HTTPException:
    return HTTPException(status_code=400, detail=str(exc))


@router.get("/api/dashboard/assistants")
async def list_assistants(user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import biz_store
    from poc_pharma.shared import custom_assistants as ca
    role = str(user.get("role") or "default")
    docs = await biz_store.store().list(ca.KIND, user.get("enterprise_id"), limit=200)
    items = [ca.view(d) for d in docs]
    if role != "boss":
        items = [it for it in items if it["status"] == "active" and ca.visible_to(it, role)]
        for it in items:   # 员工只看名字与职责（挂了哪些资料 / 工具不必给）
            for k in ("tools", "kb_sources", "roles", "purpose_flagged"):
                it.pop(k, None)
    out: dict[str, Any] = {"enabled": _on(user), "items": items, "is_boss": role == "boss"}
    if role == "boss":
        out["catalog"] = ca.catalog()
        out["kb_files"] = await ca.kb_source_names(user.get("enterprise_id"))
        out["roles"] = [{"key": r, "name": ca.ROLE_CN[r]} for r in ca.ROLES]
        out["hosts"] = ca.HOSTS
    return out


@router.post("/api/dashboard/assistants")
async def create_assistant(body: AssistantBody, user: dict[str, Any] = Depends(_boss())) -> dict[str, Any]:
    from poc_pharma.shared import custom_assistants as ca
    if not _on(user):
        raise HTTPException(status_code=403, detail=ca.MSG["off"])
    try:
        return {"ok": True, "assistant": await ca.create(user, body.model_dump())}
    except ca.AssistantError as exc:
        raise _err(exc) from None


@router.post("/api/dashboard/assistants/{doc_id}")
async def update_assistant(doc_id: int, body: AssistantBody,
                           user: dict[str, Any] = Depends(_boss())) -> dict[str, Any]:
    from poc_pharma.shared import custom_assistants as ca
    try:
        return {"ok": True, "assistant": await ca.update(user, doc_id, body.model_dump())}
    except ca.AssistantError as exc:
        raise _err(exc) from None


@router.post("/api/dashboard/assistants/{doc_id}/status")
async def assistant_status(doc_id: int, body: AssistantStatusBody, user: dict[str, Any] = Depends(_boss())) -> dict[str, Any]:
    from poc_pharma.shared import custom_assistants as ca
    try:
        return await ca.set_status(user, doc_id, body.status)
    except ca.AssistantError as exc:
        raise _err(exc) from None


@router.post("/api/dashboard/assistants/{doc_id}/delete")
async def delete_assistant(doc_id: int, user: dict[str, Any] = Depends(_boss())) -> dict[str, Any]:
    from poc_pharma.shared import custom_assistants as ca
    try:
        return await ca.remove(user, doc_id)
    except ca.AssistantError as exc:
        raise _err(exc) from None


@router.post("/api/dashboard/assistants/{doc_id}/ask")
async def ask_assistant(doc_id: int, body: AssistantAskBody, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    """跟助手说话：先核助手开着、这个人能用，再交给对话中枢同一条路（限流 / 积分 / 对话记录 / 文件留存都照旧）。
    同事那边按会话号再核一遍并收窄（不在这里信任任何前端给的助手设置）。"""
    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import biz_store
    from poc_pharma.shared import custom_assistants as ca
    if not _on(user):
        raise HTTPException(status_code=403, detail=ca.MSG["off"])
    doc = await biz_store.store().get(ca.KIND, user.get("enterprise_id"), int(doc_id))
    if not doc:
        raise HTTPException(status_code=404, detail=ca.MSG["not_found"])
    spec = doc.get("data") or {}
    if doc.get("status") != "active" or not ca.visible_to(spec, str(user.get("role") or "default")):
        raise HTTPException(status_code=403, detail=ca.MSG["no_use"])
    msg = str(body.message or "").strip()
    if not msg:
        return {"reply": ca.MSG["empty"], "attachments": []}
    conv = ca.new_conv(int(doc_id), body.conv)
    res = await d.dashboard_ask(d.DashboardAskBody(message=msg, agent=str(spec.get("host") or "client"),
                                                   conv=conv, keep_files=True), user=user, x_ask_retry=None)
    return {**res, "conv": conv}
