"""数据中枢接口（集成板块成熟度）：字段映射 / 企业自定义属性 / 跨系统报表 / 数据质量体检。

全部建在业务视图（shared/bizview·C1）上，只读调用；bizview 导入不到 → 各接口回「业务全景暂不可用」（status 接口如实报）。
权限：
  · 字段映射清单：老板 / 经理 / 有「导入」授权的管理员能看；**确认（生效）只有老板与有「导入」授权的管理员**，要再验身；
  · 自定义属性 / 报表 / 体检：经营数据，老板 + 经理（ay58）；体检里「以某来源为准」改企业规矩只老板 + 再验身；运行时认
人只用自己的账号表与组织缓存，绝不调任何通讯录接口。
"""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict

from poc_pharma.dashboard_api import _biz_viewer, _boss_only_stepup, current_user
from poc_pharma.shared import stepup as _stepup

router = APIRouter()

MSG = {
    "no_ent": "当前账号没有绑定企业",
    "denied": "无权访问此功能",
    "unavailable": "业务全景暂不可用（服务端还没装上这一块，或这会儿读不到）",
    "disabled": "业务全景在这家企业是关着的（老板可在「员工与权限」的功能开关里打开）",
    "suggest_off": "字段映射建议是关着的（老板可在功能开关或「成本与用量」里打开）",
    "read_fail": "暂时读不到，请稍后再试",
}


def _eid(user: dict[str, Any]) -> int:
    eid = user.get("enterprise_id")
    if eid is None:
        raise HTTPException(status_code=400, detail=MSG["no_ent"])
    return int(eid)


async def _admin_can_import(user: dict[str, Any]) -> bool:
    """有「导入」授权的管理员（组织架构·老板指定·收回 / 停用即失效）。读不到 → False。"""
    try:
        from poc_pharma.shared import org_grants as og
        await og.maybe_refresh()
        adm = og.admin_row(int(user["enterprise_id"]), int(user["user_id"]))
        return bool(adm and adm["scope"].get("can_import"))
    except Exception:  # noqa: BLE001
        return False


async def can_edit_mapping(user: dict[str, Any]) -> bool:
    if user.get("role") == "boss":
        return True
    if user.get("enterprise_id") is None or user.get("user_id") is None:
        return False
    return await _admin_can_import(user)


async def _mapping_view(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    if user.get("role") in ("boss", "manager") or await can_edit_mapping(user):
        return user
    raise HTTPException(status_code=403, detail=MSG["denied"])


async def _mapping_editor(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    if await can_edit_mapping(user):
        return user
    raise HTTPException(status_code=403, detail=MSG["denied"])


_mapping_editor_stepup = _stepup.guarded(_mapping_editor)


def _need_bizview(eid: int) -> None:
    from poc_pharma.shared import datahub_common as dc
    if not dc.available():
        raise HTTPException(status_code=503, detail=MSG["unavailable"])
    if not dc.enabled(eid):
        raise HTTPException(status_code=409, detail=MSG["disabled"])


@router.get("/api/dashboard/datahub/status")
async def datahub_status(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """三态：业务视图在不在 / 企业开没开 + 两个开关现值 + 这个人能做什么。"""
    from poc_pharma.shared import datahub_common as dc
    from poc_pharma.shared import field_mapping as fm
    eid = _eid(user)
    try:
        from poc_pharma.shared import data_health as dh
        health_on = dh.flag_on(eid)
    except Exception:  # noqa: BLE001
        health_on = False
    role = str(user.get("role") or "")
    return {"bizview": dc.status(eid), "suggest_on": fm.suggest_on(eid), "health_on": health_on,
            "can_view_biz": role in ("boss", "manager"), "can_edit_mapping": await can_edit_mapping(user),
            "is_boss": role == "boss"}


# ── C12-1 字段映射 ───────────────────────────────────────────────────────────
class DatahubFieldDecideBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    action: str = ""
    target: str | None = None
    label: str | None = None


def _map_http(exc: Any) -> HTTPException:
    return HTTPException(status_code=int(getattr(exc, "status", 400)), detail=str(getattr(exc, "message", MSG["read_fail"])))


@router.get("/api/dashboard/datahub/fields")
async def datahub_fields(user: dict[str, Any] = Depends(_mapping_view)) -> dict[str, Any]:
    from poc_pharma.shared import field_mapping as fm
    eid = _eid(user)
    _need_bizview(eid)
    try:
        out = await fm.listing(eid)
    except Exception as exc:  # noqa: BLE001
        print(f"[datahub] 字段映射读取失败: {type(exc).__name__}")
        raise HTTPException(status_code=503, detail=MSG["read_fail"]) from None
    return {**out, "can_edit": await can_edit_mapping(user), "suggest_on": fm.suggest_on(eid)}


@router.post("/api/dashboard/datahub/fields/{doc_id}/decide")
async def datahub_field_decide(doc_id: int, body: DatahubFieldDecideBody,
                               user: dict[str, Any] = Depends(_mapping_editor_stepup)) -> dict[str, Any]:
    """确认映射 = 唯一让映射生效的地方（老板 / 有导入授权的管理员·再验身）。"""
    from poc_pharma.shared import field_mapping as fm
    eid = _eid(user)
    _need_bizview(eid)
    try:
        item = await fm.decide(eid, int(doc_id), action=str(body.action or ""), target=body.target, label=body.label,
                               by_uid=user.get("user_id"))
    except fm.MappingError as exc:
        raise _map_http(exc) from None
    return {"ok": True, "item": item}


_BG: set[Any] = set()


@router.post("/api/dashboard/datahub/fields/suggest")
async def datahub_fields_suggest(user: dict[str, Any] = Depends(_mapping_editor)) -> dict[str, Any]:
    """「现在整理一遍」：后台扫一遍业务视图里的自建字段并出建议（按积分·记后台·每天封顶照旧）。不等结果。"""
    from poc_pharma.shared import field_mapping as fm
    eid = _eid(user)
    _need_bizview(eid)
    if not fm.suggest_on(eid):
        return {"ok": False, "started": False, "message": MSG["suggest_off"]}

    async def _run() -> None:
        try:
            await fm.discover(eid)
            await fm.suggest(eid)
        except Exception as exc:  # noqa: BLE001
            print(f"[datahub] 字段整理失败: {type(exc).__name__}")
    task = asyncio.create_task(_run())
    _BG.add(task)
    task.add_done_callback(_BG.discard)
    return {"ok": True, "started": True}


@router.get("/api/dashboard/datahub/custom-attrs")
async def datahub_custom_attrs(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import field_mapping as fm
    eid = _eid(user)
    _need_bizview(eid)
    try:
        return {"items": await fm.custom_attributes(eid)}
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=MSG["read_fail"]) from None


@router.get("/api/dashboard/datahub/custom-attrs/{doc_id}/values")
async def datahub_custom_attr_values(doc_id: int, value: str = "",
                                     user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """按企业自定义属性筛选：不带 value → 各取值有几条；带 value → 取值里含这几个字的实体（最多 200 条）。"""
    from poc_pharma.shared import field_mapping as fm
    eid = _eid(user)
    _need_bizview(eid)
    got = await fm.filter_values(eid, int(doc_id), value=value[:60], viewer=_viewer(user))
    if got is None:
        raise HTTPException(status_code=404, detail="这个自定义属性不在了")
    return got


def _viewer(user: dict[str, Any]) -> dict[str, Any]:
    return {"user_id": user.get("user_id"), "role": user.get("role"), "enterprise_id": user.get("enterprise_id")}


# ── C12-3 跨系统报表 ─────────────────────────────────────────────────────────
@router.get("/api/dashboard/datahub/reports")
async def datahub_reports(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import bizreports
    eid = _eid(user)
    _need_bizview(eid)
    return {"items": bizreports.catalog()}


@router.get("/api/dashboard/datahub/reports/{rid}")
async def datahub_report(rid: str, legal_entity: str = "", user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import bizreports
    eid = _eid(user)
    _need_bizview(eid)
    try:
        rep = await bizreports.build(rid, eid, user, legal_entity)
    except Exception as exc:  # noqa: BLE001
        print(f"[datahub] 报表失败: {type(exc).__name__}")
        raise HTTPException(status_code=503, detail=MSG["read_fail"]) from None
    if rep is None:
        raise HTTPException(status_code=404, detail=bizreports.MSG["unknown"])
    return rep


@router.get("/api/dashboard/datahub/reports/{rid}/export")
async def datahub_report_export(rid: str, fmt: str = "xlsx", legal_entity: str = "", mask: str = "", lang: str = "zh",
                                user: dict[str, Any] = Depends(_biz_viewer)) -> Response:
    """导出：再过一遍受信表格闸（钱类列 + 受管制行）与导出打码（mask=phone,id_card·或企业「导出的表默认打码」）。"""
    from urllib.parse import quote

    from poc_pharma.shared import bizreports
    eid = _eid(user)
    _need_bizview(eid)
    try:
        got = await bizreports.export(rid, eid, user, fmt="csv" if fmt == "csv" else "xlsx", legal_entity=legal_entity,
                                      mask=[x for x in mask.split(",") if x][:2], lang=lang)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    if got is None:
        raise HTTPException(status_code=404, detail=bizreports.MSG["unknown"])
    name, data, mime = got
    _audit("datahub_report_export", eid=eid, uid=user.get("user_id"), report=rid, fmt=fmt, size=len(data))
    return Response(content=data, media_type=mime,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}", "Cache-Control": "no-store"})


@router.post("/api/dashboard/datahub/scan")
async def datahub_scan_now(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """「现在统计」：后台扫一遍业务视图（不花积分）。同一家企业同时只跑一趟。"""
    eid = _eid(user)
    _need_bizview(eid)
    from poc_pharma.shared import bizscan
    if not await bizscan.try_lock(eid):
        return {"ok": True, "started": False, "running": True}

    async def _run() -> None:
        try:
            await _run_scan(eid)
        except Exception as exc:  # noqa: BLE001
            print(f"[datahub] 统计失败: {type(exc).__name__}")
        finally:
            await bizscan.unlock(eid)
    task = asyncio.create_task(_run())
    _BG.add(task)
    task.add_done_callback(_BG.discard)
    return {"ok": True, "started": True}


async def _run_scan(eid: int) -> None:
    """体检开着 → 体检一次（同一趟扫描顺带出报表用的统计）；关着 → 只统计（报表用）。"""
    from poc_pharma.shared import bizscan, data_health
    if data_health.flag_on(eid):
        await data_health.run_one(eid)
    else:
        await bizscan.scan(eid)


def _audit(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass


# ── C12-4 数据质量体检 ───────────────────────────────────────────────────────
class DatahubHealthPairBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    decision: str = ""


class DatahubHealthRuleBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    source: str = ""


_biz_viewer_stepup = _stepup.guarded(_biz_viewer)


def _health_http(exc: Any) -> HTTPException:
    return HTTPException(status_code=int(getattr(exc, "status", 400)), detail=str(getattr(exc, "message", MSG["read_fail"])))


@router.get("/api/dashboard/datahub/health")
async def datahub_health(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """页面一栏：最近一次体检（只读检查·不自动改任何数据）。"""
    from poc_pharma.shared import data_health as dh
    eid = _eid(user)
    _need_bizview(eid)
    try:
        out = await dh.view(eid)
    except Exception as exc:  # noqa: BLE001
        print(f"[datahub] 体检读取失败: {type(exc).__name__}")
        raise HTTPException(status_code=503, detail=MSG["read_fail"]) from None
    return {**out, "enabled": dh.flag_on(eid), "is_boss": user.get("role") == "boss"}


@router.post("/api/dashboard/datahub/health/{fid}/ignore")
async def datahub_health_ignore(fid: str, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import data_health as dh
    eid = _eid(user)
    _need_bizview(eid)
    try:
        return await dh.act(eid, fid[:40], "ignore", user=user)
    except dh.HealthError as exc:
        raise _health_http(exc) from None


@router.post("/api/dashboard/datahub/health/{fid}/pair")
async def datahub_health_pair(fid: str, body: DatahubHealthPairBody,
                              user: dict[str, Any] = Depends(_biz_viewer_stepup)) -> dict[str, Any]:
    """可能重复的客户：确认合并 / 拆开——人点了才交给业务视图办（再验身）。"""
    from poc_pharma.shared import data_health as dh
    eid = _eid(user)
    _need_bizview(eid)
    if body.decision not in ("merge", "split"):
        raise HTTPException(status_code=400, detail=dh.MSG["bad_action"])
    try:
        return await dh.act(eid, fid[:40], body.decision, user=user)
    except dh.HealthError as exc:
        raise _health_http(exc) from None


@router.post("/api/dashboard/datahub/health/{fid}/rule")
async def datahub_health_rule(fid: str, body: DatahubHealthRuleBody,
                              user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    """长期对不上的字段：「以某来源为准」写成企业规矩（只老板·再验身·聊天来源不能当权威）。"""
    from poc_pharma.shared import data_health as dh
    eid = _eid(user)
    _need_bizview(eid)
    try:
        return await dh.act(eid, fid[:40], "rule", user=user, source=body.source)
    except dh.HealthError as exc:
        raise _health_http(exc) from None
