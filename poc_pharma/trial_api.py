"""AI 同事调教试验场接口（shared/trial_bench·只老板）。

`POST /api/dashboard/trial/ask`：同一个问题按「现在」与「改完（带草稿）」各问一遍同事，回两份回答。
试问只放行查询（与「先出方案」同一道工具闸）、按积分扣（积分用尽 402）、每人每分钟最多 6 次。
「正式生效」不在这里：界面调原来的接口（个人指令保存 / 同事性格添加 / 知识库上传），各自的校验与权限照旧。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import _boss_only, _points_gate, _rate_limit, _set_billing_ctx
from poc_pharma.shared import trial_bench as tb

router = APIRouter()


class TrialBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    question: str = Field(default="", max_length=4000)
    drafts: list[dict[str, Any]] = Field(default_factory=list)
    agent: str = Field(default="orchestrator", max_length=20)


@router.get("/api/dashboard/trial/info")
async def trial_info(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.shared import colleague_habits as ch
    return {"enabled": tb.enabled(user.get("enterprise_id")), "agents": list(tb.AGENTS), "kinds": list(tb.KINDS),
            "habit_agents": list(ch.AGENTS), "habit_categories": list(ch.CATEGORIES), "habit_max": ch.TEXT_MAX,
            "kb_max": tb.KB_MAX}


@router.post("/api/dashboard/trial/ask")
async def trial_ask(body: TrialBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    if not tb.enabled(user.get("enterprise_id")):
        raise HTTPException(status_code=403, detail=tb.MSG["off"])
    await _points_gate(user)
    await _rate_limit(f"trialrate:{user.get('enterprise_id')}:{user.get('user_id')}", 6, "试得太快了，请稍等一会儿再试")
    _set_billing_ctx(user)
    try:
        return await tb.run(user, body.question, body.drafts, agent=body.agent)
    except tb.TrialError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None
