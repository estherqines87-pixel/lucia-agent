"""ERP 之上的经营增值（C8）·界面接口：「经营提醒」页（异常 / 补货 / 应收 / 比价四栏 + 导入导出文件 + 阈值）。

权限：经营数据只给老板 + 经理（`_biz_viewer`）；改阈值也是老板 + 经理（D3-1·留痕并告诉老板）。所有判定在 shared/insights_core（确定性），本文件只做接线。
**只提建议、只起草**：不下采购单、不改价格 / 金额、不往任何会计 / 进销存软件写东西。
  GET  /api/dashboard/insights/overview            四栏总览 + 已记下的提醒 + 数据来源
  POST /api/dashboard/insights/run                 立即检查一遍（AI 讲解在后台跑）
  POST /api/dashboard/insights/alerts/{id}/status  标「已处理 / 忽略 / 重新打开」
  GET  /api/dashboard/insights/config              阈值（平台范围 + 本企业值）
  POST /api/dashboard/insights/config              改阈值（老板 / 经理·夹到平台范围内·留痕·经理改的告诉老板）
  POST /api/dashboard/insights/import              导入一份导出文件（销售明细 / 应收余额 / 库存 / 采购记录）
  GET  /api/dashboard/insights/imports             导入过的批次
  POST /api/dashboard/insights/imports/{id}/delete 删一批导入
  POST /api/dashboard/insights/dunning/draft       给一位客户起草催收稿（AI·按积分·失败用模板）
  GET/POST /api/dashboard/insights/dunning/{id}[/edit|/preview|/send|/mark-sent|/discard]  看 / 改 / 确认卡 / 发出 / 自己发后标记 / 放弃
「凭证草稿」页（能力「凭证起草」·出厂老板 + 经理）：
  GET  /api/dashboard/vouchers                     草稿列表 + 科目对照 + 导出格式（各家标明是否待真实样本验证）
  POST /api/dashboard/vouchers/draft               按来源与日期起草（同一张单据只起草一次）
  GET/POST /api/dashboard/vouchers/item/{id}[/edit|/discard]  看 / 改（必须借贷平衡）/ 放弃
  POST /api/dashboard/vouchers/suggest             AI 在固定费用科目里选（按积分）
  POST /api/dashboard/vouchers/export              导出文件（只生成文件·不写任何会计软件）
  POST /api/dashboard/vouchers/config              科目对照（科目体系 / 编码 / DATEV 顾问号客户号）
"""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import (
    _biz_viewer,
    _rate_limit,
    _scan_or_422,
    current_user,
)

router = APIRouter()
MAX_IMPORT = 10 * 1024 * 1024        # 与 tabular.MAX_BYTES 同（main._SIZED_UPLOAD_PATHS 登记了这个路径）
_TASKS: set[Any] = set()

MSG = {
    "off": "经营提醒已关闭（老板可在「员工与权限」的开关里打开）",
    "no_eid": "这个账号不属于任何企业",
    "too_large": "文件太大（最多 10MB），请分几次导出",
    "not_found": "没有这条记录",
    "busy": "操作得太快了，请稍后再试。",
}


def _eid(user: dict[str, Any]) -> int:
    eid = user.get("enterprise_id")
    if eid is None:
        raise HTTPException(status_code=403, detail=MSG["no_eid"])
    return int(eid)


def _on(eid: int) -> None:
    from poc_pharma.shared import insights
    if not insights.enabled(eid):
        raise HTTPException(status_code=409, detail=MSG["off"])


def _spawn(coro: Any) -> None:
    t = asyncio.get_running_loop().create_task(coro)
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)


ERR_CN = {"lucia_orders": "订单", "ecom_orders": "电商订单", "imported_sales": "导入的销售明细", "recon": "收款对账",
          "imported_receivables": "导入的应收余额", "stock": "库存", "imported_purchases": "导入的采购记录",
          "doc_records": "单据识别记录", "db": "数据库"}


@router.get("/api/dashboard/insights/overview")
async def insights_overview(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import insights, insights_data
    eid = _eid(user)
    _on(eid)
    await insights.ensure_scheduled(eid)
    snap = await insights.snapshot(eid)
    last = await insights.last_run_at(eid)
    if not last:
        _spawn(insights.run(eid))          # 第一次打开：后台先跑一轮（AI 讲解在后台·页面先显示四栏）
    # （frontend Y2）：催收状态读不到 → 回 null（原来回空对象·界面据此写成「没接邮箱」「没有催收稿」，引人重复起草 / 重复催）。
    # 界面看到 null 写「催收状态暂时读不到」、不出起草按钮。
    dunning: dict[str, Any] | None
    try:
        from poc_pharma.shared import insights_dunning
        dunning = await insights_dunning.state_for(eid, snap["aging"], snap.get("ar"))
    except Exception as exc:  # noqa: BLE001 - 催收部分出错不影响四栏
        print(f"[经营提醒] 催收状态读取失败: {type(exc).__name__}")
        dunning = None
    unread = sorted({ERR_CN.get(e.split(":", 1)[0], e.split(":", 1)[0]) for e in snap["errors"]})
    return {"enabled": True, "today": snap["today"], "last_run_at": last, "names_ok": snap["names_ok"],
            "sources": snap["sources"], "unreadable": unread,
            "alerts": await insights.list_alerts(eid), "restock": snap["restock"], "aging": snap["aging"],
            "purchases": snap["purchases"], "dunning": dunning, "batches": await insights_data.list_batches(eid),
            "auto_send": insights._auto_send_on(eid), "can_edit_cfg": insights.can_edit_cfg(user)}


@router.post("/api/dashboard/insights/run")
async def insights_run(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import insights
    eid = _eid(user)
    _on(eid)
    await _rate_limit(f"insights:run:{eid}", 3, MSG["busy"])
    _spawn(insights.run(eid, force=True))
    return {"ok": True, "note": "已开始检查，结果一会儿出现在「异常」栏"}


class InsightsAlertStatusBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    status: str = Field(default="done", max_length=16)


@router.post("/api/dashboard/insights/alerts/{alert_id}/status")
async def insights_alert_status(alert_id: int, body: InsightsAlertStatusBody,
                                user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import insights
    eid = _eid(user)
    try:
        return {"ok": True, "alert": await insights.set_alert_status(eid, user, alert_id, body.status)}
    except LookupError:
        raise HTTPException(status_code=404, detail=insights.MSG["not_found"]) from None
    except ValueError:
        raise HTTPException(status_code=400, detail=insights.MSG["bad_status"]) from None


@router.get("/api/dashboard/insights/config")
async def insights_config(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import insights
    eid = _eid(user)
    return {"params": insights.cfg_view(await insights.get_cfg(eid)), "can_edit": insights.can_edit_cfg(user),
            "log": await insights.cfg_log(eid)}


class InsightsConfigBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    params: dict[str, float | None] = Field(default_factory=dict)


@router.post("/api/dashboard/insights/config")
async def insights_config_set(body: InsightsConfigBody, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """经理都能改；每次改动留痕，经理改的另外告诉老板（shared/insights.set_cfg）。"""
    from poc_pharma.shared import insights
    eid = _eid(user)
    await _rate_limit(f"insights:cfg:{eid}:{user.get('user_id')}", 10, MSG["busy"])
    try:
        cfg = await insights.set_cfg(eid, user, dict(body.params or {}))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None
    return {"ok": True, "params": insights.cfg_view(cfg), "log": await insights.cfg_log(eid)}


@router.post("/api/dashboard/insights/import")
async def insights_import(dataset: str = Form("auto"), file: UploadFile = File(...),
                          date_format: str = Form("auto"),
                          user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """date_format（D2-4）：auto / dmy（日/月/年）/ mdy（月/日/年）。自动判不出「01/02/2026」这种写法时回 409，请人选了再传。"""
    from poc_pharma.shared import insights_data
    eid = _eid(user)
    _on(eid)
    await _rate_limit(f"insights:import:{eid}:{user.get('user_id')}", 10, MSG["busy"])
    raw = await file.read(MAX_IMPORT + 1)
    if len(raw) > MAX_IMPORT:
        raise HTTPException(status_code=413, detail=MSG["too_large"])
    if raw:
        await _scan_or_422(str(file.filename or "export.xlsx"), raw, "insights", user)   # 识别之前先查毒（拦下不解析不入库）
    try:
        return await insights_data.import_file(eid, user, str(dataset or "auto"), str(file.filename or "export.xlsx"), raw,
                                               date_format=str(date_format or "auto")[:8])
    except insights_data.InsightDateFormatError as exc:
        raise HTTPException(status_code=409, detail=str(exc), headers={"X-QK-Need": "date_format"}) from None
    except insights_data.InsightImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/api/dashboard/insights/imports")
async def insights_imports(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import insights_data
    return {"batches": await insights_data.list_batches(_eid(user))}


@router.post("/api/dashboard/insights/imports/{batch_id}/delete")
async def insights_import_delete(batch_id: int, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import insights_data
    n = await insights_data.delete_batch(_eid(user), int(batch_id))
    if n < 0:
        raise HTTPException(status_code=404, detail=MSG["not_found"])
    return {"ok": True, "deleted_rows": n}


# ═══════════════ C8-3 催收：起草（AI·按积分）→ 确认卡 → 价格红线 + 风控审批 → 邮箱发出 / 自己发后标记 ═══════════════
class InsightsDunningDraftBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    customer_key: str = Field(..., min_length=1, max_length=200)
    lang: str = Field(default="", max_length=4)


class InsightsDunningEditBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    subject: str = Field(default="", max_length=200)
    text: str = Field(default="", max_length=4000)


class InsightsDunningToBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    to: str = Field(default="", max_length=260)
    token: str = Field(default="", max_length=80)


def _dun_err(exc: Any) -> HTTPException:
    return HTTPException(status_code=int(getattr(exc, "status", 400)), detail=str(getattr(exc, "message", exc)))


@router.post("/api/dashboard/insights/dunning/draft")
async def insights_dunning_draft(body: InsightsDunningDraftBody, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.dashboard_api import _points_gate, _set_billing_ctx
    from poc_pharma.shared import insights_dunning as dn
    eid = _eid(user)
    _on(eid)
    await _rate_limit(f"insights:dunning:{eid}:{user.get('user_id')}", 10, MSG["busy"])
    await _points_gate(user)
    _set_billing_ctx(user)
    try:
        return {"ok": True, "draft": await dn.draft(eid, user, body.customer_key, lang=body.lang),
                "channel_ready": dn.channel_ready()}
    except dn.DunningError as exc:
        raise _dun_err(exc) from None


@router.get("/api/dashboard/insights/dunning/{did}")
async def insights_dunning_get(did: int, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import insights_dunning as dn
    try:
        return {"draft": await dn.shown(dn.view(await dn.get(_eid(user), did))), "channel_ready": dn.channel_ready()}
    except dn.DunningError as exc:
        raise _dun_err(exc) from None


@router.post("/api/dashboard/insights/dunning/{did}/edit")
async def insights_dunning_edit(did: int, body: InsightsDunningEditBody,
                                user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import insights_dunning as dn
    try:
        return {"ok": True, "draft": await dn.edit(_eid(user), user, did, body.subject, body.text)}
    except dn.DunningError as exc:
        raise _dun_err(exc) from None


@router.post("/api/dashboard/insights/dunning/{did}/preview")
async def insights_dunning_preview(did: int, body: InsightsDunningToBody,
                                   user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import insights_dunning as dn
    try:
        return await dn.preview(_eid(user), user, did, body.to)
    except dn.DunningError as exc:
        raise _dun_err(exc) from None


@router.post("/api/dashboard/insights/dunning/{did}/send")
async def insights_dunning_send(did: int, body: InsightsDunningToBody,
                                user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import insights_dunning as dn
    eid = _eid(user)
    _on(eid)
    try:
        return await dn.send(eid, user, did, body.to, body.token)
    except dn.DunningError as exc:
        raise _dun_err(exc) from None


@router.post("/api/dashboard/insights/dunning/{did}/mark-sent")
async def insights_dunning_mark_sent(did: int, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import insights_dunning as dn
    try:
        return {"ok": True, "draft": await dn.mark_sent(_eid(user), user, did)}
    except dn.DunningError as exc:
        raise _dun_err(exc) from None


@router.post("/api/dashboard/insights/dunning/{did}/discard")
async def insights_dunning_discard(did: int, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import insights_dunning as dn
    try:
        await dn.discard(_eid(user), did)
    except dn.DunningError as exc:
        raise _dun_err(exc) from None
    return {"ok": True}


# ═══════════════ C8-5 凭证草稿：只起草不记账·导出文件给会计导入·永远不写任何会计软件 ═══════════════
async def _voucher_user(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """能力「凭证起草」：出厂老板 + 经理；老板可按人 / 按角色开（capability_policy）；权限管控关着时只老板 + 经理。"""
    from poc_pharma.shared import voucher_draft as vd
    if user.get("enterprise_id") is None or not vd.can_use(user):
        raise HTTPException(status_code=403, detail=vd.MSG["perm"])
    if not vd.enabled(int(user["enterprise_id"])):
        raise HTTPException(status_code=409, detail=vd.MSG["off"])
    return user


class VoucherDraftBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    sources: list[str] = Field(default_factory=lambda: ["invoices", "receipts"], max_length=3)
    since: str = Field(default="", max_length=10)
    until: str = Field(default="", max_length=10)


class VoucherEditBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    lines: list[dict[str, Any]] = Field(default_factory=list, max_length=40)
    summary: str | None = Field(default=None, max_length=120)


class VoucherIdsBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    ids: list[int] = Field(default_factory=list, max_length=500)
    fmt: str = Field(default="", max_length=20)


class VoucherConfigBody(BaseModel):
    model_config = ConfigDict(extra="allow")
    standard: str = Field(default="", max_length=20)


def _day(s: str) -> Any:
    from datetime import date
    try:
        return date.fromisoformat(s.strip()[:10]) if s and s.strip() else None
    except ValueError:
        raise HTTPException(status_code=400, detail="日期格式应为 YYYY-MM-DD") from None


@router.get("/api/dashboard/vouchers")
async def vouchers_list(status: str = "", user: dict[str, Any] = Depends(_voucher_user)) -> dict[str, Any]:
    from poc_pharma.shared import voucher_draft as vd
    from poc_pharma.shared import voucher_export as vx
    eid = _eid(user)
    cfg = await vd.get_cfg(eid)
    cfg.pop("_id", None)
    return {"vouchers": await vd.list_vouchers(eid, status), "config": cfg, "formats": vx.formats_view(),
            "standards": [{"key": k, "name": v["name"]} for k, v in vd.STANDARDS.items()],
            "accounts": [{"key": k, "name": v[0]} for k, v in vd.ACCOUNTS.items()],
            "sources": [{"key": k, "name": v} for k, v in vd.SOURCE_CN.items()]}


@router.post("/api/dashboard/vouchers/draft")
async def vouchers_draft(body: VoucherDraftBody, user: dict[str, Any] = Depends(_voucher_user)) -> dict[str, Any]:
    from poc_pharma.shared import voucher_draft as vd
    eid = _eid(user)
    await _rate_limit(f"vouchers:draft:{eid}", 6, MSG["busy"])
    return {"ok": True, **await vd.draft_from_sources(eid, user, sources=tuple(body.sources), since=_day(body.since),
                                                      until=_day(body.until))}


@router.get("/api/dashboard/vouchers/item/{vid}")
async def vouchers_get(vid: int, user: dict[str, Any] = Depends(_voucher_user)) -> dict[str, Any]:
    from poc_pharma.shared import voucher_draft as vd
    try:
        return {"voucher": await vd.shown(vd.view(await vd.get(_eid(user), vid)))}
    except LookupError:
        raise HTTPException(status_code=404, detail=vd.MSG["not_found"]) from None


@router.post("/api/dashboard/vouchers/item/{vid}/edit")
async def vouchers_edit(vid: int, body: VoucherEditBody, user: dict[str, Any] = Depends(_voucher_user)) -> dict[str, Any]:
    from poc_pharma.shared import voucher_draft as vd
    try:
        return {"ok": True, "voucher": await vd.edit(_eid(user), user, vid, list(body.lines), body.summary)}
    except LookupError:
        raise HTTPException(status_code=404, detail=vd.MSG["not_found"]) from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.post("/api/dashboard/vouchers/item/{vid}/discard")
async def vouchers_discard(vid: int, user: dict[str, Any] = Depends(_voucher_user)) -> dict[str, Any]:
    from poc_pharma.shared import voucher_draft as vd
    try:
        await vd.discard(_eid(user), vid)
    except LookupError:
        raise HTTPException(status_code=404, detail=vd.MSG["not_found"]) from None
    return {"ok": True}


@router.post("/api/dashboard/vouchers/suggest")
async def vouchers_suggest(body: VoucherIdsBody, user: dict[str, Any] = Depends(_voucher_user)) -> dict[str, Any]:
    from poc_pharma.dashboard_api import _points_gate, _set_billing_ctx
    from poc_pharma.shared import voucher_draft as vd
    eid = _eid(user)
    await _rate_limit(f"vouchers:suggest:{eid}", 6, MSG["busy"])
    await _points_gate(user)
    _set_billing_ctx(user)
    return {"ok": True, **await vd.suggest(eid, list(body.ids))}


@router.post("/api/dashboard/vouchers/export")
async def vouchers_export(body: VoucherIdsBody, user: dict[str, Any] = Depends(_voucher_user)) -> dict[str, Any]:
    from poc_pharma.shared import voucher_export as vx
    try:
        return {"ok": True, **await vx.export(_eid(user), list(body.ids), body.fmt)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.post("/api/dashboard/vouchers/config")
async def vouchers_config(body: VoucherConfigBody, user: dict[str, Any] = Depends(_voucher_user)) -> dict[str, Any]:
    from poc_pharma.shared import voucher_draft as vd
    try:
        cfg = await vd.set_cfg(_eid(user), user, body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    cfg.pop("_id", None)
    return {"ok": True, "config": cfg}
