"""询盘自动评级和分配接口（逻辑在 shared/inquiry_router）。

  GET  /api/dashboard/inquiries               列表（老板 / 经理看全部；其他人只看派给自己的）
  POST /api/dashboard/inquiries               手动录一条（同样打分 + 分配）
  POST /api/dashboard/inquiries/{id}/status   跟进状态（已联系 / 成交 / 关闭 / 无效）
  POST /api/dashboard/inquiries/{id}/assign   改派（老板 / 经理）
  POST /api/dashboard/inquiries/{id}/delete   按条删除（只老板·客户原话 + 联系方式整条删）
  GET  /api/dashboard/inquiries/config        分配规则（只老板·附本公司在岗成员供选择）
  POST /api/dashboard/inquiries/config        改分配规则（只老板）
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


class ManualBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    text: str = Field(default="", max_length=2000)
    contact: str = Field(default="", max_length=120)
    name: str = Field(default="", max_length=60)
    company: str = Field(default="", max_length=120)
    region: str = Field(default="", max_length=60)


class InquiryStatusBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    status: str = ""


class InquiryAssignBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    user_id: int = 0


class InquiryCfgBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    rules: list[dict[str, Any]] = Field(default_factory=list, max_length=60)
    pool: list[int] = Field(default_factory=list, max_length=100)
    grade_a: int = 70
    grade_b: int = 40
    remind_hours: dict[str, int] = Field(default_factory=dict)


def _bad(exc: Exception) -> HTTPException:
    from poc_pharma.shared import inquiry_router as ir
    return HTTPException(status_code=404 if str(exc) == ir.MSG["not_found"] else 400, detail=str(exc))


async def _member_rows(eid: Any) -> list[dict[str, Any]]:
    """本公司在岗成员（改派 / 分配规则可选的人）：[{user_id, name, role}]。"""
    from poc_pharma.shared import inquiry_router as ir
    return [{"user_id": uid, "name": str(m.get("display_name") or m.get("name") or m.get("account") or ""),
             "role": m.get("role")} for uid, m in (await ir._members(eid)).items()]


@router.get("/api/dashboard/inquiries")
async def list_inquiries(status: str = "", user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import inquiry_router as ir
    from poc_pharma.shared import runtime_flags
    can_assign = user.get("role") in ("boss", "manager")
    out: dict[str, Any] = {"enabled": runtime_flags.is_on_for(user.get("enterprise_id"), ir.FLAG),
                           "items": await ir.list_for(user, status=status),
                           "can_assign": can_assign, "is_boss": user.get("role") == "boss"}
    if can_assign:   # （需求）：改派下拉的名单＝后端 assign 认的同一份（全企业在岗）；读不到不带（前端有兜底）
        try:
            out["members"] = await _member_rows(user.get("enterprise_id"))
        except Exception:  # noqa: BLE001
            pass
    return out


@router.post("/api/dashboard/inquiries")
async def add_inquiry(body: ManualBody, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import inquiry_router as ir
    try:
        return {"ok": True, "id": await ir.manual(user, body.model_dump())}
    except ir.InquiryError as exc:
        raise _bad(exc) from None


@router.post("/api/dashboard/inquiries/{did}/status")
async def inquiry_status(did: int, body: InquiryStatusBody, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import inquiry_router as ir
    try:
        await ir.set_status(user, did, body.status)
    except ir.InquiryError as exc:
        raise _bad(exc) from None
    return {"ok": True}


@router.post("/api/dashboard/inquiries/{did}/assign")
async def inquiry_assign(did: int, body: InquiryAssignBody, user: dict[str, Any] = Depends(_cu())) -> dict[str, Any]:
    from poc_pharma.shared import inquiry_router as ir
    if user.get("role") not in ("boss", "manager"):
        raise HTTPException(status_code=403, detail="无权访问此功能")
    try:
        res = await ir.assign(user, did, body.user_id)
    except ir.InquiryError as exc:
        raise _bad(exc) from None
    # 这条询盘对上的是老客户（或拿不准）时，带一句回执给经理——改派成了，但被派的人暂时看不到这位客户的金额
    note = str((res or {}).get("note") or "") if isinstance(res, dict) else ""
    return {"ok": True, **({"note": note} if note else {})}


@router.post("/api/dashboard/inquiries/{did}/delete")
async def inquiry_delete(did: int, user: dict[str, Any] = Depends(_boss())) -> dict[str, Any]:
    """老板按条删除（个人信息删除请求走这里）。"""
    from poc_pharma.shared import inquiry_router as ir
    try:
        await ir.remove(user, did)
    except ir.InquiryError as exc:
        raise _bad(exc) from None
    return {"ok": True}


@router.get("/api/dashboard/inquiries/config")
async def get_config(user: dict[str, Any] = Depends(_boss())) -> dict[str, Any]:
    from poc_pharma.shared import inquiry_router as ir
    cfg, _ = await ir.get_cfg(user.get("enterprise_id"))
    return {"config": cfg, "members": await _member_rows(user.get("enterprise_id")), "sources": ir.SOURCE_CN}


@router.post("/api/dashboard/inquiries/config")
async def set_config(body: InquiryCfgBody, user: dict[str, Any] = Depends(_boss())) -> dict[str, Any]:
    from poc_pharma.shared import inquiry_router as ir
    try:
        return {"ok": True, "config": await ir.save_cfg(user, body.model_dump())}
    except ir.InquiryError as exc:
        raise _bad(exc) from None
