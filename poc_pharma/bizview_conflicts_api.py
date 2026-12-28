"""业务全景·信息不一致接口（逻辑在 shared/bizview_conflicts / bizview_actions / bizview_trust）。

  GET  /api/dashboard/bizview/conflicts?box=open|done|all     列表（老板 / 经理看全部·其他人只看派给自己的）
  GET  /api/dashboard/bizview/conflicts/{id}                   一条（各来源原话 / 时间 / 出处 / 处理状态）
  POST /api/dashboard/bizview/conflicts/{id}/propose           负责人回复：以某来源为准 / 实际是… / 不是一回事 → 确认卡
  POST /api/dashboard/bizview/conflicts/{id}/confirm           点确认（高风险只老板 / 经理·要再验身份）→ 记一条人工确认
  POST /api/dashboard/bizview/conflicts/{id}/cancel            撤回确认卡
  POST /api/dashboard/bizview/conflicts/{id}/dismiss           一键「不是一回事 / 不用处理」（高风险只老板 / 经理·再验身份）
  GET  /api/dashboard/bizview/conflicts-digest?days=7          周报汇总（老板 / 经理）
  GET  /api/dashboard/bizview/conflict-settings                阈值（老板 / 经理看）
  POST /api/dashboard/bizview/conflict-settings                改阈值（只老板·再验身份·只能更严）
  GET  /api/dashboard/bizview/trust                            来源可信度统计 + 建议（老板 / 经理看）
  POST /api/dashboard/bizview/trust/suggestions/{id}/accept    采纳建议 → 成为公司规矩（只老板·再验身份）
  POST /api/dashboard/bizview/trust/suggestions/{id}/decline   先不用（只老板·90 天内不再提）
业务全景没打开 / 没就绪：读接口回 enabled=false（界面如实说「没打开」，不显示成「没有不一致」）、写接口 403。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter()


def _cu() -> Any:
    from poc_pharma.dashboard_api import current_user
    return current_user


def _biz() -> Any:
    from poc_pharma.dashboard_api import _biz_viewer
    return _biz_viewer


def _boss_stepup() -> Any:
    from poc_pharma.dashboard_api import _boss_only_stepup
    return _boss_only_stepup


def _boss() -> Any:
    from poc_pharma.dashboard_api import _boss_only
    return _boss_only


class BvConflictProposeBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    choice: str = Field(default="", max_length=20)
    source: str = Field(default="", max_length=80)
    value: str = Field(default="", max_length=600)
    note: str = Field(default="", max_length=600)


class BvConflictConfirmBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    card_id: str = Field(default="", max_length=64)


class BvConflictDismissBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    note: str = Field(default="", max_length=600)


class BvConflictSettingsBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    money_abs_tol: float | None = None
    money_pct_tol: float | None = None
    qty_tol: float | None = None
    date_tol_days: float | None = None
    important_money_min: float | None = None
    important_fields: list[str] = Field(default_factory=list, max_length=60)


_CODE_HTTP = {"not_found": 404, "forbidden": 403, "boss_only": 403, "off": 403, "record_failed": 503,
              "not_live": 409, "card_gone": 409}


def _http(exc: Exception) -> HTTPException:
    code = getattr(exc, "code", "")
    return HTTPException(status_code=_CODE_HTTP.get(code, 400), detail=str(exc))


def _on(user: dict[str, Any]) -> bool:
    from poc_pharma.shared import bizview_conflicts as bvc
    return bvc.enabled(user.get("enterprise_id"))


def _gate(user: dict[str, Any]) -> None:
    from poc_pharma.shared import bizview_conflicts as bvc
    if not _on(user):
        raise HTTPException(status_code=403, detail=bvc.MSG["off"])


async def _stepup_if_high(user: dict[str, Any], cid: int) -> None:
    """高风险（钱 / 价格 / 合同 / 承诺 / 受管制品）的确认要 10 分钟内验过身份（与改价同口径·前端 withReauth 统一弹）。"""
    from poc_pharma.shared import bizview_conflicts as bvc
    from poc_pharma.shared import stepup
    try:
        doc = await bvc._doc(user.get("enterprise_id"), cid)
    except bvc.ConflictError as exc:
        raise _http(exc) from None
    doc = (await bvc.as_of_now(user, [doc]))[0]      # 员工按对象此刻的负责人判（换了负责人的旧负责人 = 没有这条）
    if not bvc.can_see(user, doc):      # （F2·authz ⚪4）：先判看不看得到——否则看不到的人对高风险单得 428、低风险得 404，能探出单号与风险级别
        raise _http(bvc.ConflictError("not_found"))
    if (doc.get("data") or {}).get("risk") == "high":
        await stepup.require_recent(user)


@router.get("/api/dashboard/bizview/conflicts")
async def bv_conflicts(box: str = Query(default="open", max_length=8),
                       user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import bizview_conflicts as bvc
    if not _on(user):
        return {"enabled": False, "items": []}
    items = await bvc.list_for(user, box=box if box in ("open", "done", "all") else "open")
    return {"enabled": True, "items": items, "can_settings": user.get("role") == "boss",
            "can_digest": user.get("role") in ("boss", "manager")}


@router.get("/api/dashboard/bizview/conflicts-digest")
async def bv_conflicts_digest(days: int = Query(default=7, ge=1, le=90),
                              user: dict[str, Any] = Depends(_biz())) -> dict[str, Any]:
    from poc_pharma.shared import bizview_conflicts as bvc
    if not _on(user):
        return {"enabled": False}
    return {"enabled": True, **await bvc.digest(user.get("enterprise_id"), days=days)}


@router.get("/api/dashboard/bizview/conflict-settings")
async def bv_conflict_settings(user: dict[str, Any] = Depends(_biz())) -> dict[str, Any]:
    from poc_pharma.shared import bizview_actions as bva
    from poc_pharma.shared import bizview_conflicts as bvc
    from poc_pharma.shared import runtime_flags
    eid = user.get("enterprise_id")
    return {"enabled": _on(user), "settings": await bvc.settings(eid), "platform": bvc.PLATFORM,
            "ask_customer": runtime_flags.is_on_for(eid, bva.ASK_FLAG), "editable": user.get("role") == "boss"}


@router.post("/api/dashboard/bizview/conflict-settings")
async def bv_conflict_settings_save(body: BvConflictSettingsBody,
                                    user: dict[str, Any] = Depends(_boss_stepup())) -> dict[str, Any]:
    from poc_pharma.shared import bizview_conflicts as bvc
    try:
        return {"ok": True, "settings": await bvc.save_settings(user, body.model_dump())}
    except bvc.ConflictError as exc:
        raise _http(exc) from None


@router.get("/api/dashboard/bizview/trust")
async def bv_trust(user: dict[str, Any] = Depends(_biz())) -> dict[str, Any]:
    from poc_pharma.shared import bizview_trust
    if not _on(user):
        return {"enabled": False, "stats": [], "suggestions": []}
    eid = user.get("enterprise_id")
    return {"enabled": True, "stats": await bizview_trust.stats(eid), "suggestions": await bizview_trust.suggestions(eid),
            "hints_on": bizview_trust.hints_on(eid), "can_accept": user.get("role") == "boss"}


@router.post("/api/dashboard/bizview/trust/suggestions/{sid}/accept")
async def bv_trust_accept(sid: int, user: dict[str, Any] = Depends(_boss_stepup())) -> dict[str, Any]:
    from poc_pharma.shared import bizview_trust
    _gate(user)
    try:
        return {"ok": True, "suggestion": await bizview_trust.accept(user, sid)}
    except bizview_trust.TrustError as exc:
        raise _http(exc) from None


@router.post("/api/dashboard/bizview/trust/suggestions/{sid}/decline")
async def bv_trust_decline(sid: int, user: dict[str, Any] = Depends(_boss())) -> dict[str, Any]:
    from poc_pharma.shared import bizview_trust
    _gate(user)
    try:
        return {"ok": True, "suggestion": await bizview_trust.decline(user, sid)}
    except bizview_trust.TrustError as exc:
        raise _http(exc) from None


@router.get("/api/dashboard/bizview/conflicts/{cid}")
async def bv_conflict(cid: int, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import bizview_conflicts as bvc
    _gate(user)
    try:
        return {"item": await bvc.get_for(user, cid)}
    except bvc.ConflictError as exc:
        raise _http(exc) from None


@router.post("/api/dashboard/bizview/conflicts/{cid}/propose")
async def bv_conflict_propose(cid: int, body: BvConflictProposeBody,
                              user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import bizview_actions as bva
    from poc_pharma.shared import bizview_conflicts as bvc
    _gate(user)
    try:
        return {"ok": True, "item": await bva.propose(user, cid, choice=body.choice, source=body.source,
                                                       value=body.value, note=body.note)}
    except bvc.ConflictError as exc:
        raise _http(exc) from None


@router.post("/api/dashboard/bizview/conflicts/{cid}/confirm")
async def bv_conflict_confirm(cid: int, body: BvConflictConfirmBody,
                              user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import bizview_actions as bva
    from poc_pharma.shared import bizview_conflicts as bvc
    _gate(user)
    await _stepup_if_high(user, cid)
    try:
        return {"ok": True, "item": await bva.confirm(user, cid, body.card_id)}
    except bvc.ConflictError as exc:
        raise _http(exc) from None


@router.post("/api/dashboard/bizview/conflicts/{cid}/cancel")
async def bv_conflict_cancel(cid: int, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import bizview_actions as bva
    from poc_pharma.shared import bizview_conflicts as bvc
    _gate(user)
    try:
        return {"ok": True, "item": await bva.cancel(user, cid)}
    except bvc.ConflictError as exc:
        raise _http(exc) from None


@router.post("/api/dashboard/bizview/conflicts/{cid}/dismiss")
async def bv_conflict_dismiss(cid: int, body: BvConflictDismissBody,
                              user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import bizview_actions as bva
    from poc_pharma.shared import bizview_conflicts as bvc
    _gate(user)
    await _stepup_if_high(user, cid)
    try:
        return {"ok": True, "item": await bva.dismiss(user, cid, body.note)}
    except bvc.ConflictError as exc:
        raise _http(exc) from None
