"""电商订单·面板接口——「渠道与数据」页的「电商订单」页签。老板 + 经理（订单金额 = 经营数据）。

导入两步：上传导出文件 → 预览（认到几单、认到哪些列、坏金额几行、前 5 单样子）→ 确认导入（同一订单号覆盖更新、不重复）。
预览结果暂存 15 分钟（买家信息加密；没加密密钥就不带买家信息）；确认时只认发起预览的那个人。
"""
from __future__ import annotations

import json
import secrets
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from poc_pharma.dashboard_api import _biz_viewer, _boss_only, _scan_or_422
from poc_pharma.shared import ecom_orders, tabular

router = APIRouter()
MSG = {
    "multi": "当前是多企业共享部署，需要在企业自己的独立实例上使用电商订单",
    "off": "电商订单同步已被关闭（企业总开关）。老板可以对 Nova 或 Esther 说「打开电商订单同步」重新打开。",
    "no_platform": "没有这个平台",
    "too_large": "文件太大（最多 10MB），请分几次导出",
    "bad_format": "认不出这个文件：请用平台后台导出的 CSV 或 Excel（.xlsx），老的 .xls 请先另存为 .xlsx；要有「订单编号」这一列",
    "empty": "文件是空的",
    "too_many_rows": "一次最多导入 2 万行，请分几次导出",
    "expired": "预览已过期，请重新上传",
    "nothing": "文件里没有认出任何订单",
    "not_configured": "还没有配好自动同步的平台",
    "synced": "已同步",
}


async def _eid() -> int:
    from poc_pharma.shared import tenant
    if tenant.is_multi_tenant_sync():
        raise HTTPException(status_code=409, detail=MSG["multi"])
    if not ecom_orders.enabled():
        raise HTTPException(status_code=409, detail=MSG["off"])
    return int(await tenant.own_eid() or 0)


async def _names() -> set[str] | None:
    try:
        return await ecom_orders.rx_names()
    except Exception:  # noqa: BLE001 - 名单读不到 → 从严（金额一律不显示）
        return None


@router.get("/api/dashboard/ecom/platforms")
async def ecom_platforms(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    return {"platforms": [{"key": k, **v, "configured": bool(ecom_orders.ADAPTERS.get(k) and ecom_orders.ADAPTERS[k].configured())}
                          for k, v in ecom_orders.PLATFORMS.items()],
            "sync": dict(ecom_orders._STATE), "enabled": ecom_orders.enabled()}


def _imp_key(token: str) -> str:
    return f"ecom:imp:{token}"


@router.post("/api/dashboard/ecom/import/preview")
async def ecom_import_preview(platform: str = Form(...), file: UploadFile = File(...),
                              user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    eid = await _eid()
    if platform not in ecom_orders.PLATFORMS:
        raise HTTPException(status_code=400, detail=MSG["no_platform"])
    raw = await file.read(tabular.MAX_BYTES + 1)
    if raw and len(raw) <= tabular.MAX_BYTES:   # 识别之前先查毒（拦下 422·不解析不暂存）；空 / 超限照原样由下面报
        await _scan_or_422(file.filename or "orders", raw, "ecom", user)
    try:
        orders, info = ecom_orders.parse_import(platform, file.filename or "", raw)
    except tabular.TableError as exc:
        raise HTTPException(status_code=400, detail=MSG.get(str(exc.args[0]), MSG["bad_format"])) from exc
    if not orders:
        raise HTTPException(status_code=400, detail=MSG["nothing"])
    from poc_pharma.channels import base
    from poc_pharma.shared import field_crypto
    blob = json.dumps(orders, ensure_ascii=False, default=str)
    if field_crypto.encryption_on():
        blob = field_crypto.encrypt(blob)
    else:   # 没加密密钥：暂存里不带买家信息
        blob = json.dumps([{**o, "buyer": "", "phone": ""} for o in orders], ensure_ascii=False, default=str)
    token = secrets.token_urlsafe(18)
    await (await base.redis()).set(_imp_key(token), json.dumps({"uid": user.get("user_id"), "eid": eid, "platform": platform,
                                                                 "blob": blob}), ex=900)
    names = await _names()
    sample = [ecom_orders.view({**o, "platform": platform, "created_pf": o.get("created_pf"), "paid_at": o.get("paid_at")}, names)
              for o in orders[:5]]
    return {"token": token, "orders": len(orders), "info": info, "sample": sample}


class CommitBody(BaseModel):
    token: str = Field(max_length=60)


@router.post("/api/dashboard/ecom/import/commit")
async def ecom_import_commit(body: CommitBody, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    eid = await _eid()
    from poc_pharma.channels import base
    r = await base.redis()
    raw = await r.get(_imp_key(body.token))
    if not raw:
        raise HTTPException(status_code=409, detail=MSG["expired"])
    d = json.loads(raw)
    if d.get("uid") != user.get("user_id") or int(d.get("eid") or 0) != eid:
        raise HTTPException(status_code=409, detail=MSG["expired"])
    await r.delete(_imp_key(body.token))
    blob = str(d.get("blob") or "")
    if blob.startswith("enc:"):
        from poc_pharma.shared import field_crypto
        blob = field_crypto.decrypt(blob)
    orders = json.loads(blob)
    for o in orders:
        if o.get("amount") is not None:
            o["amount"] = tabular.money(o["amount"])
    res = await ecom_orders.upsert(eid, str(d.get("platform")), orders, "import")
    _log("ecom_import", operator=str(user.get("account") or ""), platform=str(d.get("platform")), **res)
    return {"ok": True, **res}


@router.get("/api/dashboard/ecom/orders")
async def ecom_list(platform: str = "", status: str = "", user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    eid = await _eid()
    rows = await ecom_orders.list_orders(eid, platform if platform in ecom_orders.PLATFORMS else "",
                                         status if status in ecom_orders.STATUSES else "")
    names = await _names()
    return {"items": [ecom_orders.view(r, names) for r in rows]}


@router.post("/api/dashboard/ecom/orders/{oid}/delete")
async def ecom_delete(oid: int, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """老板按条删整条订单（买家的个人信息删除请求）。幂等：没有这条也回 ok（deleted=0）。"""
    eid = await _eid()
    n = await ecom_orders.delete_order(eid, int(oid))
    _log("ecom_order_deleted", operator=str(user.get("account") or ""), id=int(oid), n=n)
    # C11-5：以这张订单为出处的业务视图断言一起删
    from poc_pharma.shared import omni_link
    omni_link.forget_ref_nowait(eid, f"ecom:{int(oid)}:", by="ecom_order_deleted")
    return {"ok": True, "deleted": n}


@router.post("/api/dashboard/ecom/sync")
async def ecom_sync_now(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid = await _eid()
    if not any(a.configured() for a in ecom_orders.ADAPTERS.values()):
        raise HTTPException(status_code=409, detail=MSG["not_configured"])
    n = await ecom_orders.sync_once(eid)
    return {"ok": True, "count": n, "note": MSG["synced"]}


@router.get("/api/dashboard/ecom-kefu/platforms")
async def ecom_kefu_platforms(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """电商平台客服：各平台规则 + 能不能用（资质办下来、适配器登记前一律「即将开放」·不调任何平台）。"""
    from poc_pharma.shared import ecom_kefu
    return {"platforms": ecom_kefu.status()}


def _log(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass
