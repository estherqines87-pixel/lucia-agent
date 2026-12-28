"""自动化流程试跑接口（shared/flow_trial·老板 / 经理·与流程看板同口径·只读）。

- `GET  /api/dashboard/flow-trial/templates`：有哪些流程模板；
- `POST /api/dashboard/flow-trial/run`：{template, scenario:{customer_profile, customer_agreement, first_order}, confirm_manual}
  用假单子从头跑一遍，回每一步会怎么推进、会做什么（一行真数据都不写）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import _biz_viewer
from poc_pharma.shared import flow_trial, isolation_center

router = APIRouter()


class FlowTrialBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    template: str = Field(default="", max_length=40)
    scenario: dict[str, bool] = Field(default_factory=dict)
    confirm_manual: bool = True


@router.get("/api/dashboard/flow-trial/templates")
async def flow_trial_templates(user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    from poc_pharma.shared import flow_engine
    return {"templates": flow_engine.list_templates()}


@router.post("/api/dashboard/flow-trial/run")
async def flow_trial_run(body: FlowTrialBody, user: dict[str, Any] = Depends(_biz_viewer)) -> dict[str, Any]:
    isolation_center.require(user)
    try:
        return await flow_trial.run(body.template, body.scenario, confirm_manual=body.confirm_manual,
                                    eid=user.get("enterprise_id"), by=str(user.get("account") or "")[:80])
    except flow_trial.TrialError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None
