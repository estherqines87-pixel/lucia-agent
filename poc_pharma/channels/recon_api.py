"""收款对账·面板接口——「渠道与数据」页的「收款对账」页签。老板 + 经理（资金流水 = 财务数据）。

导入一份银行流水 / 微信账单 / 支付宝账单 → 当场和近 180 天的订单对一遍（规则见 shared/recon）→ 列表按结果分栏；
「建议配对」和「有多个候选」要人点确认，配错了可以取消。同一份文件重复导入不会重复记（按交易单号 / 内容指纹去重）。
不直连银行、不调任何支付平台接口。
"""
from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from poc_pharma.dashboard_api import _biz_viewer, _boss_only, _scan_or_422
from poc_pharma.shared import recon, tabular

router = APIRouter()
MSG = {
    "multi": "当前是多企业共享部署，需要在企业自己的独立实例上使用收款对账",
    "off": "收款对账已被关闭（企业总开关）。老板可以对 Nova 或 Esther 说「打开收款对账」重新打开。",
    "no_source": "请选择是银行流水、微信账单还是支付宝账单",
    "too_large": "文件太大（最多 10MB），请分几次导出",
    "bad_format": "认不出这个文件：请用银行 / 微信 / 支付宝导出的 CSV 或 Excel（.xlsx），要有「交易时间」和「金额」（或收入 / 支出）这两列",
    "empty": "文件是空的",
    "too_many_rows": "一次最多导入 2 万行，请分几次导出",
    "nothing": "文件里没有认出任何流水",
    "taken": "这个订单已经配给了别的流水",
    "not_found": "这条流水不存在",
}


async def _eid() -> int:
    from poc_pharma.shared import tenant
    if tenant.is_multi_tenant_sync():
        raise HTTPException(status_code=409, detail=MSG["multi"])
    if not recon.enabled():
        raise HTTPException(status_code=409, detail=MSG["off"])
    return int(await tenant.own_eid() or 0)


@router.post("/api/dashboard/recon/import")
async def recon_import(source: str = Form(...), file: UploadFile = File(...),
                       user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    eid = await _eid()
    if source not in recon.SOURCES:
        raise HTTPException(status_code=400, detail=MSG["no_source"])
    raw = await file.read(tabular.MAX_BYTES + 1)
    if raw and len(raw) <= tabular.MAX_BYTES:   # 识别之前先查毒（拦下 422·不解析不入库）；空 / 超限照原样由下面报
        await _scan_or_422(file.filename or "txns", raw, "recon", user)
    try:
        txns, info = recon.parse_txns(file.filename or "", raw)
    except tabular.TableError as exc:
        raise HTTPException(status_code=400, detail=MSG.get(str(exc.args[0]), MSG["bad_format"])) from exc
    if not txns:
        raise HTTPException(status_code=400, detail=MSG["nothing"])
    orders = await recon.load_orders(eid, recon.since_default())
    days = max(0, min(30, int(os.getenv("RECON_DAYS", "3") or 3))) if str(os.getenv("RECON_DAYS", "3")).isdigit() else 3
    results = recon.match(txns, orders, days=days)
    counts = await recon.save(eid, source, txns, results)
    _log("recon_import", operator=str(user.get("account") or ""), source=source, n=len(txns), **counts)
    # C11-4：配上的回款 → 业务视图（含受管制品的电商订单不带金额·丢后台）
    from poc_pharma.shared import omni_events
    omni_events.recon_import_nowait(eid, source, txns, results, orders, by_uid=user.get("user_id"))
    return {"ok": True, "txns": len(txns), "counts": counts, "info": info}


@router.get("/api/dashboard/recon/txns")
async def recon_list(status: str = "", user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    eid = await _eid()
    rows = await recon.list_txns(eid, status if status in recon.STATUSES else "")
    refs = sorted(recon.linked_refs(rows))       # 配上的 + 候选里的订单（候选的流水金额 = 候选订单金额）
    try:
        names: set[str] | None = await _rx_names()
    except Exception:  # noqa: BLE001
        names = None
    hidden = recon.rx_refs(await recon.ecom_items_for(eid, refs), names)
    return {"items": [recon.view(r, hidden) for r in rows]}


async def _rx_names() -> set[str] | None:
    """宽名单（原来 kb_tool._rx_product_names 失败返回空集 → 从严分支不生效）。读不到 → None。"""
    from poc_pharma.shared import compute_guard
    return await compute_guard.restricted_names()


class MatchBody(BaseModel):
    order_ref: str = Field(default="", max_length=120)


@router.post("/api/dashboard/recon/txns/{txn_id}/match")
async def recon_match(txn_id: int, body: MatchBody, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    eid = await _eid()
    ok = await recon.set_match(eid, txn_id, body.order_ref.strip(), user.get("user_id"))
    if not ok:
        raise HTTPException(status_code=409, detail=MSG["taken"] if body.order_ref.strip() else MSG["not_found"])
    _log("recon_manual", operator=str(user.get("account") or ""), txn=int(txn_id), cleared=not body.order_ref.strip())
    # C11-4：人工确认 / 改配 / 取消 → 业务视图里这笔回款跟着改
    from poc_pharma.shared import omni_events
    omni_events.recon_manual_nowait(eid, int(txn_id), body.order_ref.strip(), by_uid=user.get("user_id"))
    return {"ok": True}


@router.post("/api/dashboard/recon/txns/{txn_id}/delete")
async def recon_delete(txn_id: int, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """老板按条删一笔流水（对方户名的个人信息删除请求）。幂等：没有这条也回 ok（deleted=0）。"""
    eid = await _eid()
    n = await recon.delete_txn(eid, int(txn_id))
    _log("recon_txn_deleted", operator=str(user.get("account") or ""), txn=int(txn_id), n=n)
    # C11-5：以这笔流水为出处的业务视图断言一起删
    from poc_pharma.shared import omni_link
    omni_link.forget_ref_nowait(eid, f"recon:{int(txn_id)}:", by="recon_deleted")
    return {"ok": True, "deleted": n}


def _log(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass
