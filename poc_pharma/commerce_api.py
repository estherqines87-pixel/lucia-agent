"""客户侧「我的积分 → 在线充值 / 充值记录 / 申请开票」接口。只给老板。

积分权威在中央：私有化客户机经中央下单、查单（实例令牌只看得到自己那家）；托管企业在中央本进程直接调。
金额与积分一律以中央服务端档位表为准——这里只把老板选的「档位编号 + 支付方式」转过去。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict

from poc_pharma.dashboard_api import _boss_only, _boss_only_stepup
from poc_pharma.shared import commerce_client as cc
from poc_pharma.shared import edition

router = APIRouter(dependencies=[Depends(edition.require_commercial)])   # 充值 / 开票：社区版整组回「社区版没有这项」

MSG = {
    "off": "在线充值暂未开放，请先用兑换码或联系服务方",
    "down": "暂时连不上服务方，请稍后再试",
    "no_ent": "当前账号未绑定企业",
    "not_found": "订单不存在",
    "region_bad": "不认识这个国家 / 地区，请从列表里选",
}


class PayOrderBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    package_id: str = ""
    channel: str = ""
    currency: str = ""


class PayRegionBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    region: str = ""


async def _region(eid: int) -> str:
    """这家企业充值按哪个国家 / 地区的当地货币（D5·C7）：读不到 / 没设 → 空串（中央回「请先选」·绝不默认成某一国）。"""
    try:
        from poc_pharma.shared import billing_region
        return await billing_region.get(eid)
    except Exception:  # noqa: BLE001
        return ""


def _with_region_names(view: dict[str, Any], region: str) -> dict[str, Any]:
    """中央回的是地区代码；这里补上中文名（前端再按界面语言翻）。旧版中央不认 region 参数 → 回包没有这些键，原样返回。"""
    try:
        from poc_pharma.shared import billing_region
        if view.get("region"):
            view = {**view, "region_name": billing_region.label(str(view["region"]))}
        if view.get("need_region"):
            names = {c["code"]: c["name"] for c in billing_region.choices()}
            view = {**view, "regions": [{**r, "name": names.get(str(r.get("code")), str(r.get("code")))}
                                        for r in view.get("regions") or [] if isinstance(r, dict)]}
    except Exception:  # noqa: BLE001
        pass
    return view


def _eid(user: dict[str, Any]) -> int:
    eid = user.get("enterprise_id")
    if eid is None:
        raise HTTPException(status_code=400, detail=MSG["no_ent"])
    return int(eid)


def _off_view() -> dict[str, Any]:
    """哪条路都走不通（客户镜像又没配中央地址）：所有渠道显示「即将开放」。"""
    return {"enabled": False, "channels": [], "packages": [], "note": MSG["off"]}


@router.get("/api/dashboard/pay/channels")
async def pay_channels(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid = _eid(user)
    region = await _region(eid)      # D5（C7）：按公司所在国家 / 地区只给当地货币；还没设 → 中央回「请先选」
    if cc.relays():
        code, data = await cc.call("GET", "/pay/channels", params={"region": region})
        if code == 200 and isinstance(data, dict):
            return _with_region_names(data, region)
        if code == 404:
            return _off_view()
        raise HTTPException(status_code=503, detail=MSG["down"])
    core = cc.local("pay_core")
    if core is None:
        return _off_view()
    return _with_region_names(await core.options_view(region), region)


@router.post("/api/dashboard/pay/region")
async def pay_set_region(body: PayRegionBody, user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    """老板在充值浮层里选「公司所在国家 / 地区」（决定用哪种当地货币·只老板 + 再验身·留痕）。只存在本机，不上报。"""
    eid = _eid(user)
    from poc_pharma.shared import billing_region
    try:
        code = await billing_region.set_region(eid, body.region)
    except ValueError:
        raise HTTPException(status_code=400, detail=MSG["region_bad"]) from None
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=MSG["down"]) from None
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("pay_region_set", enterprise_id=eid, region=code, by=str(user.get("user_id") or ""))
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "region": code, "region_name": billing_region.label(code)}


@router.post("/api/dashboard/pay/orders")
async def pay_create(body: PayOrderBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid = _eid(user)
    op = cc.op_fingerprint(eid, user.get("user_id") or user.get("account"))
    req = {"package_id": body.package_id[:40], "channel": body.channel[:20], "currency": body.currency[:3], "op": op,
           "region": await _region(eid)}     # D5（C7）：中央只许按这个地区的当地货币下单（地区以本机存的为准·不信前端传的）
    if cc.relays():
        code, data = await cc.call("POST", "/pay/orders", json=req, timeout=20)
        if code == 200 and isinstance(data, dict):
            res = data
        elif code == 404:
            raise HTTPException(status_code=400, detail=MSG["off"])
        elif code == 0 or code >= 500 and code != 502:
            raise HTTPException(status_code=503, detail=MSG["down"])
        else:
            raise HTTPException(status_code=429 if code == 429 else 400,
                                detail=cc.err_text(data, MSG["off"]))
    else:
        core = cc.local("pay_core")
        if core is None:
            raise HTTPException(status_code=400, detail=MSG["off"])
        res = await core.create_order(eid, package_id=req["package_id"], channel=req["channel"],
                                      currency=req["currency"], operator=op, source="hosted", region=req["region"])
        if "error" in res:
            raise HTTPException(status_code=429 if res.get("code") in ("rate", "too_many") else 400,
                                detail=res["error"])
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("pay_order_request", enterprise_id=eid, channel=req["channel"], package_id=req["package_id"])
    except Exception:  # noqa: BLE001
        pass
    return res


@router.get("/api/dashboard/pay/orders")
async def pay_list(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid = _eid(user)
    if cc.relays():
        code, data = await cc.call("GET", "/pay/orders")
        if code == 200 and isinstance(data, dict):
            return data
        if code == 404:
            return {"orders": [], "outdated": True}
        raise HTTPException(status_code=503, detail=MSG["down"])
    core = cc.local("pay_core")
    if core is None:
        return {"orders": [], "outdated": True}
    return {"orders": await core.orders_for(eid)}


@router.get("/api/dashboard/pay/orders/{order_no}")
async def pay_get(order_no: str, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid = _eid(user)
    order_no = order_no.strip()[:40]
    if cc.relays():
        code, data = await cc.call("GET", f"/pay/orders/{order_no}")
        if code == 200 and isinstance(data, dict):
            return data
        if code == 404:
            raise HTTPException(status_code=404, detail=MSG["not_found"])
        raise HTTPException(status_code=503, detail=MSG["down"])
    core = cc.local("pay_core")
    o = await core.order_for(eid, order_no) if core is not None else None
    if o is None:
        raise HTTPException(status_code=404, detail=MSG["not_found"])
    return o


# ───────────────────────── 申请开票 ─────────────────────────
INV_MSG = {"down": "暂时连不上服务方，请稍后再试", "off": "开票功能暂未开放，请联系服务方", "not_found": "发票文件不存在或还没开出来"}


class InvoiceBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    order_no: str = ""
    title: str = ""
    tax_no: str = ""
    kind: str = "normal"
    email: str = ""
    note: str = ""


class InvoiceProfileBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    title: str = ""
    tax_no: str = ""
    kind: str = "normal"
    email: str = ""
    auto_request: bool = False


async def _inv_call(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    code, data = await cc.call(method, path, json=body)
    if code == 200 and isinstance(data, dict):
        return data
    if code == 404:
        return None
    if code == 400:
        raise HTTPException(status_code=400, detail=cc.err_text(data, INV_MSG["off"]))
    raise HTTPException(status_code=503, detail=INV_MSG["down"])


@router.get("/api/dashboard/invoices")
async def invoice_list(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid = _eid(user)
    if cc.relays():
        d = await _inv_call("GET", "/commerce/invoices")
        return d if d is not None else {"invoices": [], "outdated": True}
    inv = cc.local("invoices")
    if inv is None:
        return {"invoices": [], "outdated": True}
    return {"invoices": [inv.public_invoice(r) for r in await inv.list_invoices(eid=eid, limit=100)]}


@router.post("/api/dashboard/invoices")
async def invoice_request(body: InvoiceBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid = _eid(user)
    req = body.model_dump()
    if cc.relays():
        d = await _inv_call("POST", "/commerce/invoices", req)
        if d is None:
            raise HTTPException(status_code=400, detail=INV_MSG["off"])
        return d
    inv = cc.local("invoices")
    if inv is None:
        raise HTTPException(status_code=400, detail=INV_MSG["off"])
    res = await inv.request_invoice(eid, body.order_no.strip()[:40], req)
    if "error" in res:
        raise HTTPException(status_code=400, detail=res["error"])
    return res


@router.get("/api/dashboard/invoice-profile")
async def invoice_profile(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid = _eid(user)
    if cc.relays():
        d = await _inv_call("GET", "/commerce/invoice-profile")
        return d if d is not None else {"outdated": True}
    inv = cc.local("invoices")
    return await inv.get_profile(eid) if inv is not None else {"outdated": True}


@router.post("/api/dashboard/invoice-profile")
async def invoice_profile_save(body: InvoiceProfileBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid = _eid(user)
    if cc.relays():
        d = await _inv_call("POST", "/commerce/invoice-profile", body.model_dump())
        if d is None:
            raise HTTPException(status_code=400, detail=INV_MSG["off"])
        return d
    inv = cc.local("invoices")
    if inv is None:
        raise HTTPException(status_code=400, detail=INV_MSG["off"])
    res = await inv.save_profile(eid, body.model_dump())
    if "error" in res:
        raise HTTPException(status_code=400, detail=res["error"])
    return res


@router.get("/api/dashboard/invoices/{inv_id}/file")
async def invoice_file(inv_id: int, user: dict[str, Any] = Depends(_boss_only)) -> Any:
    from fastapi.responses import Response
    eid = _eid(user)
    if cc.relays():
        try:
            import httpx

            from poc_pharma.shared.central_headers import instance_headers
            async with httpx.AsyncClient(timeout=30) as c:
                r = await c.get(f"{cc._base()}/commerce/invoices/{int(inv_id)}/file", headers=instance_headers())
        except Exception:  # noqa: BLE001
            raise HTTPException(status_code=503, detail=INV_MSG["down"]) from None
        if r.status_code != 200:
            raise HTTPException(status_code=404, detail=INV_MSG["not_found"])
        mime = r.headers.get("content-type") or "application/octet-stream"
        data = r.content
    else:
        inv = cc.local("invoices")
        f = await inv.invoice_file(int(inv_id), eid=eid) if inv is not None else None
        if f is None:
            raise HTTPException(status_code=404, detail=INV_MSG["not_found"])
        mime, data = f["mime"], f["data"]
    ext = {"application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg"}.get(mime.split(";")[0], "")
    return Response(content=data, media_type=mime,
                    headers={"Content-Disposition": f'attachment; filename="invoice-{int(inv_id)}{ext}"'})
