"""AI 买家前台·老板设置接口（C7·逻辑在 shared/agent_storefront·对外接口在 agents/concierge/storefront_api·只老板）。

  GET  /api/dashboard/agent-storefront                     开关 / 设置 / 今日用量 / 钥匙 / 最近调用 / 对外地址
  GET  /api/dashboard/agent-storefront/products?q=         选「对外公开」商品用的列表（标出受管制品）
  POST /api/dashboard/agent-storefront/config              改设置（公开哪些商品 / 字段·匿名·三项能力·每日预算）
  POST /api/dashboard/agent-storefront/keys                发一把访问钥匙（明文只在这一次回包里）
  POST /api/dashboard/agent-storefront/keys/{kid}/revoke   停用钥匙（最多 15 秒内生效）

总开关 FF_AGENT_STOREFRONT 走原有的开关接口（/api/dashboard/flags·白名单 runtime_flags.TOGGLEABLE）。
托管环境（中央多租户栈）不开放：查看只回「托管环境暂不开放」，修改一律 403（与对外客服每日预算同口径）。
"""
from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter()

MANAGED_NOTE = "托管环境暂不开放 AI 买家前台（只在企业自己的独立部署上可用）"


def _boss() -> Any:
    from poc_pharma.dashboard_api import _boss_only
    return _boss_only


class AgentSfConfigBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    products: list[str] = Field(default_factory=list, max_length=500)
    fields: list[str] = Field(default_factory=list, max_length=20)
    anonymous: bool = True
    allow_ask: bool = True
    allow_inquiry: bool = True
    allow_booking: bool = True
    points_cap: int | None = Field(default=None, ge=0, le=100_000_000)
    calls_cap: int | None = Field(default=None, ge=0, le=100_000_000)


class AgentSfKeyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(default="", max_length=40)
    rpm: int | None = Field(default=None, ge=1, le=600)


async def _managed() -> bool:
    from poc_pharma.shared import tenant
    return await tenant.is_multi_tenant()


def _bad(exc: Exception) -> HTTPException:
    msg = str(exc)
    code = 403 if msg.startswith("只有老板") else (404 if msg.startswith("没有这把") else 400)
    return HTTPException(status_code=code, detail=msg)


def _endpoints() -> dict[str, str]:
    base = (os.getenv("PUBLIC_KEFU_URL") or "").strip().rstrip("/")
    return {"base": f"{base}/agent/v1" if base else "", "mcp": f"{base}/agent/mcp" if base else "",
            "path_base": "/agent/v1", "path_mcp": "/agent/mcp"}


@router.get("/api/dashboard/agent-storefront")
async def get_storefront(user: dict[str, Any] = Depends(_boss())) -> dict[str, Any]:
    from poc_pharma.shared import agent_storefront as sf
    if await _managed():
        return {"managed": True, "note": MANAGED_NOTE}
    eid = user.get("enterprise_id")
    cfg = await sf.get_cfg(eid, fresh=True)
    recent = await sf.recent_calls(eid, 100)
    try:
        usage: dict[str, Any] | None = await sf.usage(eid)
    except Exception:  # noqa: BLE001
        usage = None
    return {"managed": False, "enabled": sf.enabled(eid), "config": sf.public_cfg(cfg),
            "caps": sf.effective_caps(cfg), "defaults": sf.default_caps(), "limits": sf.limits(),
            "usage": usage, "keys": await sf.list_keys(eid), "recent": recent, "recent_ok": recent is not None,
            "fields": list(sf.FIELD_CHOICES), "booking_ready": await sf.booking_kinds(eid) is not None,
            "endpoints": _endpoints()}


@router.get("/api/dashboard/agent-storefront/products")
async def storefront_products(q: str = "", user: dict[str, Any] = Depends(_boss())) -> dict[str, Any]:
    """选商品用：本企业库里的商品（最多 1000 个·按编号）+ 是否受管制（受管制的勾上了也永远不带价格）。"""
    if await _managed():
        raise HTTPException(status_code=403, detail=MANAGED_NOTE)
    from poc_pharma.db.db_client import get_connection
    from poc_pharma.shared import compute_guard
    from poc_pharma.shared.rx_categories import refresh_extra, sensitive_categories
    await refresh_extra()
    cats = {c for c in sensitive_categories() if c}
    names = await compute_guard.restricted_names()
    qq = str(q or "").strip()[:60]
    async with get_connection() as conn:
        if qq:
            rows = await conn.fetch(
                "SELECT product_id, product_name, category, status FROM products WHERE product_name ILIKE $1 "
                "OR product_id ILIKE $1 ORDER BY product_id LIMIT 1000", f"%{qq}%")
        else:
            rows = await conn.fetch("SELECT product_id, product_name, category, status FROM products "
                                    "ORDER BY product_id LIMIT 1000")
    from poc_pharma.shared.agent_storefront import _is_restricted
    items = [{"id": str(r["product_id"]), "name": str(r["product_name"] or ""), "category": str(r["category"] or ""),
              "status": str(r["status"] or ""), "regulated": _is_restricted(dict(r), cats, names)} for r in rows]
    return {"items": items, "regulated_unknown": names is None}


@router.post("/api/dashboard/agent-storefront/config")
async def set_storefront_config(body: AgentSfConfigBody, user: dict[str, Any] = Depends(_boss())) -> dict[str, Any]:
    from poc_pharma.shared import agent_storefront as sf
    if await _managed():
        raise HTTPException(status_code=403, detail=MANAGED_NOTE)
    try:
        cfg = await sf.save_cfg(user, body.model_dump())
    except sf.StorefrontError as exc:
        raise _bad(exc) from None
    return {"ok": True, "config": cfg, "caps": sf.effective_caps(cfg)}


@router.post("/api/dashboard/agent-storefront/keys")
async def create_storefront_key(body: AgentSfKeyBody, user: dict[str, Any] = Depends(_boss())) -> dict[str, Any]:
    from poc_pharma.shared import agent_storefront as sf
    if await _managed():
        raise HTTPException(status_code=403, detail=MANAGED_NOTE)
    try:
        view, raw = await sf.create_key(user, body.name, body.rpm)
    except sf.StorefrontError as exc:
        raise _bad(exc) from None
    return {"ok": True, "key": view, "secret": raw,
            "note": "钥匙只显示这一次，请复制后交给对方；丢了就停用再发一把新的。"}


@router.post("/api/dashboard/agent-storefront/keys/{kid}/revoke")
async def revoke_storefront_key(kid: int, user: dict[str, Any] = Depends(_boss())) -> dict[str, Any]:
    from poc_pharma.shared import agent_storefront as sf
    if await _managed():
        raise HTTPException(status_code=403, detail=MANAGED_NOTE)
    try:
        await sf.revoke_key(user, kid)
    except sf.StorefrontError as exc:
        raise _bad(exc) from None
    return {"ok": True}
