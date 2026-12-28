"""老板面板「对外客服每日预算」：看今天用了多少、改本企业的每日积分 / 次数上限。

挂法与 channels/api.py 同款（main.py `app.router.routes.extend`）；鉴权复用 dashboard_api 的老板专属依赖。
客户可见面只有积分与次数口径。0 = 不限。

托管模式（中央 FF_MULTI_TENANT=1）：中央上跑的公网客服是中央自己的（访客会话不带任何企业），托管企业在这里没有自己的对
外客服——改了也永远不会生效。所以托管下**界面明说「由服务商统一管理」**：查看只回这句话（不回中央的用量），修改一律 403。
单租户（客户机）一切照旧。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import _boss_only
from poc_pharma.shared import kefu_budget

router = APIRouter()


class KefuBudgetBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    points_cap: int | None = Field(default=None, ge=0, le=100_000_000)
    calls_cap: int | None = Field(default=None, ge=0, le=100_000_000)


MANAGED_NOTE = "托管环境下对外客服每日预算由服务商统一管理，如需调整请联系服务商"


async def _eid_of(user: dict[str, Any]) -> str:
    eid = user.get("enterprise_id")
    if eid is not None and str(eid).isdigit():
        return str(int(eid))
    return await kefu_budget.enterprise_key()


@router.get("/api/dashboard/kefu-budget")
async def get_kefu_budget(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.shared import tenant
    if await tenant.is_multi_tenant():
        return {"managed": True, "note": MANAGED_NOTE}
    eid = await _eid_of(user)
    return {"caps": await kefu_budget.caps(eid), "usage": await kefu_budget.usage(eid),
            "defaults": kefu_budget.default_caps()}


@router.post("/api/dashboard/kefu-budget")
async def set_kefu_budget(body: KefuBudgetBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.shared import tenant
    if await tenant.is_multi_tenant():
        raise HTTPException(status_code=403, detail=MANAGED_NOTE)
    eid = await _eid_of(user)
    try:
        caps = await kefu_budget.set_caps(eid, points_cap=body.points_cap, calls_cap=body.calls_cap)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - 缓存库写不进
        raise HTTPException(status_code=503, detail="设置暂时保存不了，请稍后再试") from exc
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("kefu_budget_set", points_cap=caps["points_cap"], calls_cap=caps["calls_cap"])
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "caps": caps, "usage": await kefu_budget.usage(eid)}
