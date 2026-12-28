"""进销存 / 财务软件对接的界面接口（只读·逻辑在 shared/erp_*.py）。

导出文件（老板 / 经理·开关 FF_ERP_IMPORT 出厂开）：
  GET  /api/dashboard/erp/vendors              各家 / 各版本 / 表种类与统一字段 / 本地软件「怎么导出」指引
  （POST /api/dashboard/erp/preview 在 recognition_api：上传 → 认家认表 → 预览 + 暂存 token）
  POST /api/dashboard/erp/remap                改表种类 / 是哪家 / 列对应 → 用暂存的表重新出预览（不用再传文件）
  POST /api/dashboard/erp/import               确认导入 → 建批次 → 后台逐行记进业务全景（参考层·不覆盖 Lucia 自己的表）
  GET  /api/dashboard/erp/batches              导入批次（新→旧）
  POST /api/dashboard/erp/batches/{id}/revoke  撤销一批（作废标记·不删）：老板任何批次、经理只能撤自己导入的
  POST /api/dashboard/erp/batches/{id}/resume  一键续跑（被打断的从断点接着导）/ 重跑记不进的那几条
官方接口（只读·凭证没配 = 即将开放·一个请求都不发·逻辑在 shared/erp_connect.py）：
  GET  /api/dashboard/erp/api                       各家状态
  POST /api/dashboard/erp/api/{key}/start           授权中转（Xero / QuickBooks Online / NetSuite）开授权窗口（老板）
  POST /api/dashboard/erp/api/{key}/progress        取授权结果（老板）
  POST /api/dashboard/erp/api/{key}/direct          填客户自己的接口凭证 / 内网地址（老板·再验身）
  POST /api/dashboard/erp/api/{key}/sync            同步一次进业务全景（老板 / 经理）
  POST /api/dashboard/erp/api/{key}/disconnect      断开（老板）
认人只认登录会话；按企业隔离；绝不往对方软件写任何东西。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import _biz_viewer, _boss_only, _boss_only_stepup, _rate_limit

router = APIRouter()


def _eid(user: dict[str, Any]) -> int:
    eid = user.get("enterprise_id")
    if eid is None or str(user.get("role") or "") == "vendor" or user.get("user_id") is None:
        raise HTTPException(status_code=403, detail="这个账号不能使用进销存 / 财务软件对接。")
    return int(eid)


def _flag(eid: int) -> None:
    from poc_pharma.shared import runtime_flags
    if not runtime_flags.is_on_for(eid, "FF_ERP_IMPORT", default=True):
        raise HTTPException(status_code=403, detail="进销存 / 财务软件导入没有打开（老板可以在「功能开关」里打开）。")


def _need_key() -> None:
    """D2-3（B13=A）：没配加密钥匙就不能导入导出文件（与官方接口令牌「没钥匙拒存」同口径·409 + 人话）。"""
    from poc_pharma.shared import erp_import as ei
    if not ei.encryption_ready():
        raise HTTPException(status_code=409, detail=ei.NO_KEY_MSG, headers={"X-QK-Need": "enc_key"})


class ErpRemapBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    token: str = Field(default="", max_length=80)
    kind: str = Field(default="", max_length=20)
    vendor: str = Field(default="", max_length=40)
    mapping: dict[str, Any] = {}
    date_format: str = Field(default="auto", max_length=8)   # D2-4：auto / dmy（日/月/年）/ mdy（月/日/年）


class ErpImportBody(ErpRemapBody):
    edition: str = Field(default="", max_length=40)
    legal_entity: str = Field(default="", max_length=80)     # 集团多主体：这份数据属于哪个主体（可空）


@router.get("/api/dashboard/erp/vendors")
async def erp_vendors(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import erp_import as ei
    from poc_pharma.shared import erp_vendors as ev
    _eid(user)
    return {"vendors": ev.vendor_options(),
            "kinds": [{"key": k, "name": ei.KIND_CN[k],
                       "fields": [{"key": f, "name": n, "money": f in ei.MONEY_FIELDS, "pii": f in ei.PII_FIELDS}
                                  for f, n in ei.FIELD_CN[k].items()]} for k in ei.KINDS],
            "guides": [{"key": k, **g} for k, g in ev.GUIDES.items()], "max_rows": ei.import_max_rows(),
            # D2-3：没配加密钥匙 → 界面一进来就说清楚、不让选文件（不等传完才被拒）
            "can_import": ei.encryption_ready(), "no_key_note": "" if ei.encryption_ready() else ei.NO_KEY_MSG}


@router.post("/api/dashboard/erp/remap")
async def erp_remap(body: ErpRemapBody, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """改表种类 / 是哪家 / 列对应 → 用暂存的那张表重新出预览（钱类字段照旧按价格红线隐藏）。"""
    from poc_pharma.shared import erp_import as ei
    eid = _eid(user)
    _flag(eid)
    _need_key()
    await _rate_limit(f"erp:remap:{eid}:{user.get('user_id')}", 60, "操作得太快了，请稍后再试。")
    st = await ei.load_stage(body.token, eid, user.get("user_id"))
    if not st:
        raise HTTPException(status_code=409, detail="这份预览已经过期（或不是你上传的），请重新上传文件。")
    out = await ei.preview(st["name"], b"", kind=body.kind, vendor=body.vendor, mapping=body.mapping or None,
                           path=st["path"], date_format=body.date_format)
    out.pop("_rows_total", None)
    out["token"] = body.token
    return out


@router.post("/api/dashboard/erp/import")
async def erp_import_commit(body: ErpImportBody, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """确认导入（老板 / 经理）：按人确认的列对应建批次，后台逐行记进业务全景。没打开业务全景 / 名单读不到 → 不导、照实说。"""
    from poc_pharma.shared import erp_batches as eb
    eid = _eid(user)
    _flag(eid)
    _need_key()
    await _rate_limit(f"erp:import:{eid}:{user.get('user_id')}", 6, "操作得太快了，请稍后再试。")
    try:
        return await eb.start_file_import(user, token=body.token, kind=body.kind, vendor=body.vendor,
                                          edition=body.edition, mapping=body.mapping or None,
                                          legal_entity=body.legal_entity.strip(), date_format=body.date_format)
    except eb.ErpImportError as exc:
        code = {"expired": 409, "bizview_off": 409, "names": 503, "too_many": 413, "no_key": 409,
                "date_format": 409}.get(exc.code, 400)
        need = {"no_key": "enc_key", "date_format": "date_format"}.get(exc.code)
        raise HTTPException(status_code=code, detail=exc.message,
                            headers={"X-QK-Need": need} if need else None) from None


@router.get("/api/dashboard/erp/batches")
async def erp_batches_list(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import erp_batches as eb
    return {"items": await eb.list_batches(_eid(user))}


@router.post("/api/dashboard/erp/batches/{bid}/revoke")
async def erp_batch_revoke(bid: int, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import erp_batches as eb
    _eid(user)
    try:
        return await eb.revoke(user, bid)
    except eb.ErpImportError as exc:
        code = {"not_found": 404, "not_yours": 403, "running": 409}.get(exc.code, 400)
        raise HTTPException(status_code=code, detail=exc.message) from None


@router.post("/api/dashboard/erp/batches/{bid}/resume")
async def erp_batch_resume(bid: int, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """一键续跑 / 重跑：被打断的从断点接着导；导完但有记不进的，只重记那几条（不重复记已经记进去的）。"""
    from poc_pharma.shared import erp_batches as eb
    eid = _eid(user)
    _flag(eid)
    _need_key()
    await _rate_limit(f"erp:import:{eid}:{user.get('user_id')}", 6, "操作得太快了，请稍后再试。")
    try:
        return await eb.resume(user, bid)
    except eb.ErpImportError as exc:
        code = {"not_found": 404, "not_yours": 403, "running": 409, "file_gone": 410, "no_key": 409}.get(exc.code, 400)
        raise HTTPException(status_code=code, detail=exc.message) from None


# ═══════════════ 官方接口（只读·凭证没配 = 即将开放）═══════════════
class ErpApiStartBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    lang: str = Field(default="zh", max_length=8)
    account_id: str = Field(default="", max_length=40)     # NetSuite 账户号（例 1234567 / 1234567_SB1）


class ErpApiSessionBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    session: str = Field(default="", max_length=80)


class ErpApiDirectBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    values: dict[str, str] = {}


class ErpApiSyncBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    kinds: list[str] = []


def _key(key: str) -> str:
    from poc_pharma.shared import erp_connect as ec
    if key not in ec.SPECS:
        raise HTTPException(status_code=404, detail="没有这一家")
    return key


@router.get("/api/dashboard/erp/api")
async def erp_api_status(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import erp_connect as ec
    return {"items": await ec.status(_eid(user)), "pilot": ec.pilot_on()}


@router.post("/api/dashboard/erp/api/{key}/start")
async def erp_api_start(key: str, body: ErpApiStartBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """授权中转（Xero / QuickBooks Online / NetSuite）：开官方授权窗口（老板）。中央没配这家 → 即将开放。"""
    from poc_pharma.shared import erp_connect as ec
    eid = _eid(user)
    _flag(eid)
    k = _key(key)
    if ec.SPECS[k].mode != "broker":
        raise HTTPException(status_code=404, detail="这一家不是官方授权方式")
    ok, why = ec.available_state(k, await ec.broker_available())
    if not ok:
        raise HTTPException(status_code=409, detail=why)
    await _rate_limit(f"erp:api:{eid}", 10, "操作得太快了，请稍后再试。")
    try:
        return await ec.broker_start(eid, k, str(user.get("account") or user.get("user_id")), lang=body.lang,
                                     account_id=body.account_id.strip())
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    except LookupError:
        raise HTTPException(status_code=409, detail="即将开放：服务方正在完成这家平台的开发者审核") from None
    except ValueError:
        raise HTTPException(status_code=400, detail="NetSuite 账户号格式不对（例：1234567 或 1234567_SB1）") from None
    except ConnectionError:
        raise HTTPException(status_code=502, detail="暂时连不上服务方的授权中转，请稍后再试") from None


@router.post("/api/dashboard/erp/api/{key}/progress")
async def erp_api_progress(key: str, body: ErpApiSessionBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.shared import erp_connect as ec
    eid = _eid(user)
    try:
        return await ec.broker_progress(eid, _key(key), body.session)
    except PermissionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None


@router.post("/api/dashboard/erp/api/{key}/direct")
async def erp_api_direct(key: str, body: ErpApiDirectBody,
                         user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    """填客户自己的接口凭证 / 内网地址（老板·再验身）：只存本机（加密）·先试登录一次核对·不取数。"""
    from poc_pharma.shared import erp_connect as ec
    eid = _eid(user)
    _flag(eid)
    await _rate_limit(f"erp:api:{eid}", 10, "操作得太快了，请稍后再试。")
    try:
        return await ec.save_direct(eid, _key(key), body.values, str(user.get("account") or user.get("user_id")))
    except LookupError as exc:
        raise HTTPException(status_code=409, detail=str(exc) if str(exc) != "unsupported" else "这一家不是填凭证的方式") from None
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    except PermissionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


_SYNC_MSG = {"coming_soon": (409, "即将开放"), "not_connected": (409, "还没连接这一家"),
             "needs_reauth": (409, "授权已失效，请老板重新连接"), "bizview_off": (409, "业务全景没有打开（或这一版还没有），同步的数据要进业务全景"),
             "names": (503, "现在读不到受管制品名单，为了不把受管制品的价格记进去，这次先不同步"),
             "running": (409, "这一家正在同步，等这一轮完了再点"), "unsupported": (404, "这一家还不能同步"),
             "broker_down": (502, "暂时连不上服务方的授权中转，请稍后再试")}


@router.post("/api/dashboard/erp/api/{key}/sync")
async def erp_api_sync(key: str, body: ErpApiSyncBody, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    """立即同步 / 失败一键重跑（老板 / 经理）：从断点 / 水位线接着增量拉，后台跑；进度与结果看批次列表。"""
    import asyncio

    from poc_pharma.shared import erp_batches as eb
    from poc_pharma.shared import erp_connect as ec
    eid = _eid(user)
    _flag(eid)
    k = _key(key)
    await _rate_limit(f"erp:sync:{eid}", 6, "操作得太快了，请稍后再试。")
    # 先把会被拒的情况当场说清楚（不进后台）
    got = await ec.load_conn(eid, k)
    ok, why = ec.available_state(k, await ec.broker_available() if ec.SPECS[k].mode == "broker" else None)
    if not ok:
        raise HTTPException(status_code=409, detail=why)
    if not got:
        raise HTTPException(status_code=409, detail=_SYNC_MSG["not_connected"][1])
    if not eb.bizview_ready(eid):
        raise HTTPException(status_code=409, detail=_SYNC_MSG["bizview_off"][1])

    async def _go() -> None:
        try:
            await ec.sync(eid, user.get("user_id"), k, [x for x in body.kinds if x in ec.KIND_SET] or None)
        except ec.SyncError as exc:
            print(f"[erp_api] 同步没跑：{exc.code}")
    eb._spawn(_go())
    await asyncio.sleep(0)
    return {"ok": True, "started": True}


@router.post("/api/dashboard/erp/api/{key}/disconnect")
async def erp_api_disconnect(key: str, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.shared import erp_connect as ec
    return await ec.disconnect(_eid(user), _key(key))


__all__ = ["router"]
