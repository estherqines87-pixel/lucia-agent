"""全渠道客户身份接口（逻辑在 shared/omni_link）——「渠道与数据」页的「客户身份」页签。

  GET  /api/dashboard/omni/identity/pending           中把握的渠道身份（待确认）：渠道 / 打码的称呼 / 候选客户 / 把握（老板 + 经理）
  POST /api/dashboard/omni/identity/{id}/decide       认 / 不是（老板 + 经理·认只能选这条的候选之一）
  POST /api/dashboard/omni/customers/{entity_id}/forget  删客户（个人信息删除请求）：这位客户在业务视图里的往来 / 事实 / 事件 /
                                                      渠道身份 / 负责人关系一起删（只老板 + 再验身）

不出任何号码 / 邮箱 / 外部平台编号（表里本来就只有指纹）；运行时认人只用本系统的账号表，绝不调任何平台的通讯录接口。
业务视图地基没开 / 不在 → enabled=false（界面照实说「业务视图还没开」，不显示成「没有待确认」）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict

router = APIRouter()

MSG = {
    "gone": "这一条已经处理过了，刷新看看",
    "bad_entity": "只能从这一条列出的候选客户里选",
    "off": "业务视图还没开，暂时不能处理客户身份",
}


def _viewer() -> Any:
    from poc_pharma.dashboard_api import _biz_viewer
    return _biz_viewer


def _boss_stepup() -> Any:
    from poc_pharma.dashboard_api import _boss_only_stepup
    return _boss_only_stepup


class OmniLinkDecideBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    approve: bool = False
    entity_id: int | None = None


def _eid(user: dict[str, Any]) -> int:
    eid = user.get("enterprise_id")
    if eid is None:
        raise HTTPException(status_code=409, detail=MSG["off"])
    return int(eid)


@router.get("/api/dashboard/omni/identity/pending")
async def omni_pending(user: dict[str, Any] = Depends(_viewer())) -> dict[str, Any]:
    from poc_pharma.shared import omni_link
    eid = _eid(user)
    if not omni_link.active(eid):
        return {"enabled": False, "items": []}
    return {"enabled": True, "items": await omni_link.pending_view(eid), "thresholds": list(omni_link.thresholds())}


@router.post("/api/dashboard/omni/identity/{lid}/decide")
async def omni_decide(lid: int, body: OmniLinkDecideBody, user: dict[str, Any] = Depends(_viewer())) -> dict[str, Any]:
    from poc_pharma.shared import omni_link
    eid = _eid(user)
    if not omni_link.active(eid):
        raise HTTPException(status_code=409, detail=MSG["off"])
    uid = user.get("user_id")
    res = await omni_link.decide_link(eid, int(lid), approve=bool(body.approve), entity_id=body.entity_id,
                                      by_uid=int(uid) if uid is not None else None)
    if not res.get("ok"):
        raise HTTPException(status_code=409, detail=MSG.get(str(res.get("error")), MSG["gone"]))
    _log("omni_identity_decided", operator=str(user.get("account") or "")[:60], id=int(lid),
         status=res.get("status"))
    return {"ok": True, "status": res.get("status")}


@router.post("/api/dashboard/omni/customers/{entity_id}/forget")
async def omni_forget_customer(entity_id: int, user: dict[str, Any] = Depends(_boss_stepup())) -> dict[str, Any]:
    from poc_pharma.shared import omni_link
    eid = _eid(user)
    res = await omni_link.forget_customer(eid, int(entity_id), by=str(user.get("account") or "")[:60])
    return {"ok": True, **res}


def _log(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass
