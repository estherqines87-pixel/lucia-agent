"""「设置 → 开放接口」的后台接口——只老板。

钥匙的建 / 作废 / 轮换都要再验身（`_boss_only_stepup`·与能力权限、额度同口径）；改名、看列表与用量只要老板身份。
逻辑在 shared/open_api_keys（认钥匙 / 存哈希 / 上限 / 留痕）；外部系统调用的 `/v1` 接口在 poc_pharma/open_api.py。
开关 `FF_OPEN_API`（企业级·出厂关）：关着时列表照看（老板能看到已有钥匙并作废），新建拒绝；托管栈本批不开放。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict

from poc_pharma.dashboard_api import _boss_only, _boss_only_stepup
from poc_pharma.shared import open_api_keys as ok

router = APIRouter()


class OpenApiKeyCreateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = ""
    subject_uid: int | None = None          # 不传 = 老板自己
    scopes: list[str] = []
    per_min: int | None = None
    per_day: int | None = None
    ip_allow: list[str] | str | None = None
    expires_days: int | None = None


class OpenApiKeyRotateBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    grace_hours: int = 0


class OpenApiKeyRenameBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    name: str = ""


def _eid(user: dict[str, Any]) -> int:
    eid = user.get("enterprise_id")
    if eid is None:
        raise HTTPException(status_code=403, detail="当前账号未绑定企业")
    return int(eid)


def _http(exc: ok.KeyAuthError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.message)


def _usable(eid: int) -> None:
    if not ok.enabled_here():
        raise HTTPException(status_code=403, detail=ok.MSG["hosted"])
    if not ok.flag_on(eid):
        raise HTTPException(status_code=403, detail=ok.MSG["off"])


@router.get("/api/dashboard/open-api")
async def open_api_overview(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """钥匙页：开没开、能不能用回调、能力清单、钥匙列表（不含任何密钥）、可以代表的账号、上限范围。"""
    eid = _eid(user)
    out: dict[str, Any] = {"available": ok.enabled_here(), "enabled": ok.flag_on(eid),
                           "callbacks_available": ok.callbacks_available(), "scopes": ok.scopes_view(),
                           "limits": {"defaults": dict(ok.LIMIT_DEFAULTS),
                                      "ranges": {k: list(v) for k, v in ok.LIMIT_RANGES.items()},
                                      "expire_days_max": ok.EXPIRE_DAYS_MAX, "max_keys": ok.MAX_ACTIVE_KEYS,
                                      "rotate_grace_max_h": ok.ROTATE_GRACE_MAX_H},
                           "me": int(user.get("user_id") or 0)}
    if not out["available"]:
        out.update(keys=[], accounts=[])
        return out
    try:
        out["keys"] = await ok.list_keys(eid)
        out["accounts"] = await ok.list_accounts(eid)
    except Exception as exc:  # noqa: BLE001 - 读不到 → 500 人话（界面显示「暂时读不到」+ 重试，不显示成「没有钥匙」）
        print(f"[open-api] 钥匙列表读失败: {type(exc).__name__}")
        raise HTTPException(status_code=503, detail="暂时读不到接口钥匙，请稍后再试") from None
    return out


@router.post("/api/dashboard/open-api/keys")
async def open_api_key_create(body: OpenApiKeyCreateBody,
                              user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    """新建钥匙：明文钥匙与回调签名密钥只在这次回包里出现一次（之后谁都看不到·库里只存哈希）。"""
    eid = _eid(user)
    _usable(eid)
    try:
        return await ok.create(eid, user, name=body.name,
                               subject_uid=body.subject_uid if body.subject_uid is not None else user.get("user_id"),
                               scopes=body.scopes, per_min=body.per_min, per_day=body.per_day,
                               ip_allow=body.ip_allow, expires_days=body.expires_days)
    except ok.KeyAuthError as exc:
        raise _http(exc) from None


@router.post("/api/dashboard/open-api/keys/{key_id}/revoke")
async def open_api_key_revoke(key_id: str, user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    """作废：立刻生效（开关关着也能作废·防泄露后关不掉）。"""
    try:
        return {"ok": True, "item": await ok.revoke(_eid(user), key_id, user)}
    except ok.KeyAuthError as exc:
        raise _http(exc) from None


@router.post("/api/dashboard/open-api/keys/{key_id}/rotate")
async def open_api_key_rotate(key_id: str, body: OpenApiKeyRotateBody,
                              user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    """轮换：换一把新钥匙（设置照旧）；旧钥匙立刻作废，或再用 grace_hours（≤72）小时。新钥匙明文只显示这一次。"""
    eid = _eid(user)
    _usable(eid)
    try:
        return await ok.rotate(eid, key_id, user, grace_hours=body.grace_hours)
    except ok.KeyAuthError as exc:
        raise _http(exc) from None


@router.post("/api/dashboard/open-api/keys/{key_id}/rename")
async def open_api_key_rename(key_id: str, body: OpenApiKeyRenameBody,
                              user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    try:
        return {"ok": True, "item": await ok.rename(_eid(user), key_id, body.name)}
    except ok.KeyAuthError as exc:
        raise _http(exc) from None


@router.get("/api/dashboard/open-api/usage")
async def open_api_usage(days: int = Query(7, ge=1, le=30),
                         user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """近 N 天每把钥匙的调用次数 / 失败 / 平均耗时 / 计费调用 / 约用积分（积分统计不到时 points=None）。"""
    try:
        return await ok.usage(_eid(user), days)
    except Exception as exc:  # noqa: BLE001
        print(f"[open-api] 用量读失败: {type(exc).__name__}")
        raise HTTPException(status_code=503, detail="暂时读不到接口用量，请稍后再试") from None


@router.get("/api/dashboard/open-api/docs")
async def open_api_docs(request: Request, lang: str = Query("zh", max_length=4),
                        user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """产品内的接口说明（三语·接口清单 / 计费 / 错误码 / curl 与 Python 示例·示例地址用这台服务器自己的网址）。"""
    from poc_pharma.shared import open_api_catalog
    scheme = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
    base = f"{scheme}://{request.url.netloc}" if request.url.netloc else ""
    return open_api_catalog.view(lang, base)
