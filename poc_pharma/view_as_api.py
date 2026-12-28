"""以某人的视角看（shared/view_as·只老板·只读）。

`GET /api/dashboard/view-as?user_id=N`：这个人能看哪些页面、能让 AI 做哪些事（能力组全部 / 部分 / 不能）、额度、他发起的审批谁来批、能看哪些数据。
不登录成他、不显示他的聊天原文与个人指令内容。不带 user_id → 只回本企业成员名单（选人用）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from poc_pharma.dashboard_api import _boss_only
from poc_pharma.shared import isolation_center, view_as

router = APIRouter()


@router.get("/api/dashboard/view-as")
async def view_as_get(user_id: int | None = None, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    isolation_center.require(user)
    eid = user.get("enterprise_id")
    if eid is None:
        raise HTTPException(status_code=400, detail="没有企业信息")
    if user_id is None:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            rows = await conn.fetch("SELECT user_id, name, role, status FROM app_users WHERE enterprise_id=$1"
                                    " ORDER BY user_id LIMIT 500", int(eid))
        return {"users": [{"user_id": int(r["user_id"]), "name": str(r["name"] or ""), "role": str(r["role"] or ""),
                           "status": str(r["status"] or "")} for r in rows]}
    try:
        return await view_as.view(int(eid), int(user_id), viewer=user)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from None
