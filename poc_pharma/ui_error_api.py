"""界面出错上报入口（M12＝B）：前端把一条界面出错的「位置与类型」报给本机后端，由 shared/ui_error_relay清洗、去重、按开关
决定发不发给服务方。请求体只有四个短字段（页面名 / 组件名 / 错误类型 / 版本号），时间由本机后端记；没有任何字段能放用
户输入、聊天内容、错误原文。要登录（认企业）；恒回 ok——上报成不成都不打扰界面。挂载：main.py
`app.router.routes.extend(ui_error_router.routes)`。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict

from poc_pharma.dashboard_api import current_user

router = APIRouter()


class UiErrorReportBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    page: str = ""
    comp: str = ""
    etype: str = ""
    ver: str = ""


@router.post("/api/dashboard/ui-error")
async def ui_error_report(body: UiErrorReportBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    try:
        from poc_pharma.shared import ui_error_relay
        await ui_error_relay.submit(user.get("enterprise_id"), body.page[:40], body.comp[:40], body.etype[:40],
                                    body.ver[:32])
    except Exception:  # noqa: BLE001 - 上报失败也不打扰客户
        pass
    return {"ok": True}
