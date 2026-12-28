"""文件服务器更多来源·连接信息接口（shared/mcp_sources·只老板·写要再验身）。

- `GET  /api/dashboard/mcp/sources`：NAS（WebDAV）/ SharePoint / 钉钉网盘各自填没填、非机密字段、密钥尾巴；
- `POST /api/dashboard/mcp/sources/{kind}`：保存连接信息（密钥加密后才落库·没开加密钥匙拒存）；
- `POST /api/dashboard/mcp/sources/{kind}/clear`：清掉。
连通不连通、能不能用，照旧看「已接入的 MCP」列表（`/api/dashboard/mcp/servers`·同一个框架的探测）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import _boss_only, _boss_only_stepup
from poc_pharma.shared import mcp_sources as ms

router = APIRouter()


class SourceBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    config: dict[str, str] = Field(default_factory=dict)


def _eid(user: dict[str, Any]) -> int:
    if user.get("enterprise_id") is None:
        raise HTTPException(status_code=400, detail="没有企业信息")
    return int(user["enterprise_id"])


@router.get("/api/dashboard/mcp/sources")
async def mcp_sources_view(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.shared import mcp_gateway as gw
    return {"items": await ms.overview(_eid(user)), "encryption": gw.encryption_ready(), "enabled": gw.globally_on()}


@router.post("/api/dashboard/mcp/sources/{kind}")
async def mcp_sources_save(kind: str, body: SourceBody, user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    try:
        rec = await ms.save(_eid(user), kind, body.config, str(user.get("account") or "")[:60])
    except ms.SourceError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("mcp_source_saved", enterprise_id=_eid(user), kind=kind)
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "config": rec}


@router.post("/api/dashboard/mcp/sources/{kind}/clear")
async def mcp_sources_clear(kind: str, user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    if kind not in ms.KINDS:
        raise HTTPException(status_code=400, detail=ms.MSG["bad_kind"])
    await ms.clear(_eid(user), kind)
    return {"ok": True}
