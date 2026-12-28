"""Argus（安全与隐私值守）· 个人信息与授权接口。

全部只老板（dashboard_api._boss_only·经理和员工 403）；挂法与 price_api 同款（main.py `app.router.routes.extend`）。
  GET  /api/argus/privacy                       → 个人信息请求 / 到期的个人信息 / 公开分享 / 钥匙年龄 / 备份试恢复
  POST /api/argus/privacy/requests/{rid}/done   → 老板标「已处理」
一键删除到期个人信息不在这里：走确认卡（sys_actions_api 执行 argus_retention.purge）。
只回人话与计数：没有原话、没有钥匙、没有文件路径；联系方式打码。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict

from poc_pharma.dashboard_api import _boss_only

router = APIRouter()


class RequestDoneBody(BaseModel):
    """标「已处理」可带一句备注（不存原话·只记谁什么时候处理的）。"""
    model_config = ConfigDict(extra="ignore")
    note: str | None = None


@router.get("/api/argus/privacy")
async def argus_privacy(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid = user.get("enterprise_id")
    from poc_pharma.shared import (
        argus_keys,
        argus_retention,
        backup_verify,
        privacy_requests,
        share_audit,
        tenant,
    )
    out: dict[str, Any] = {"requests": [], "retention": {}, "share": {"missing_scope": None, "public_docs": []},
                           "keys": [], "backup_verify": {"ran": False}}
    try:
        out["requests"] = await privacy_requests.list_requests(eid)
    except Exception:  # noqa: BLE001
        pass
    try:
        out["retention"] = await argus_retention.summary(eid)
    except Exception:  # noqa: BLE001
        pass
    try:
        sh = await share_audit.status(eid)
        out["share"] = {"missing_scope": sh.get("missing_scope"), "public_docs": sh.get("public_docs") or [],
                        "checked": sh.get("checked", 0)}
    except Exception:  # noqa: BLE001
        pass
    try:
        out["keys"] = await argus_keys.status(eid)
    except Exception:  # noqa: BLE001
        pass
    try:   # 备份试恢复是本机级：中央托管企业不显示（中央有自己的恢复演练）
        if not await tenant.is_multi_tenant() or tenant.is_home(eid):
            out["backup_verify"] = await backup_verify.status(eid)
    except Exception:  # noqa: BLE001
        pass
    return out


@router.post("/api/argus/privacy/requests/{rid}/done")
async def argus_privacy_request_done(rid: str, body: RequestDoneBody = RequestDoneBody(),
                                     user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.shared import privacy_requests
    who = str(user.get("name") or user.get("account") or user.get("user_id") or "")
    if not await privacy_requests.mark_done(user.get("enterprise_id"), rid, by=who):
        raise HTTPException(status_code=404, detail="没找到这条请求（可能已经过期）")
    return {"ok": True}
