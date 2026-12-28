"""渠道试运行接口（shared/channel_trial·只老板）。

- `GET  /api/dashboard/channel-trial`：四个海外通道各自接没接、在不在试运行、测试码、测试名单人数、试运行期间没回的真实消息数；
- `POST /api/dashboard/channel-trial`：{channel, on}——开始试运行（发测试码·**要再验身**：一开真客户就没人回）/ 结束试运行＝正式上线（**要再验身**）；
- `POST /api/dashboard/channel-trial/code`：{channel}——换一个新测试码。试运行状态存在本机缓存库、键不带企业号——只在客
户独立实例上能用：中央多企业共享部署一律 409，本机企业号核对不上 403（与 channels/connect._eid_for 同口径）；「开始试
运行」也要再验身。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import _boss_only, _boss_only_stepup
from poc_pharma.shared import channel_trial as ct

router = APIRouter()


class TrialSetBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    channel: str = Field(default="", max_length=20)
    on: bool = True


class TrialCodeBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    channel: str = Field(default="", max_length=20)


def _who(user: dict[str, Any]) -> str:
    return str(user.get("account") or user.get("name") or "")[:80]


async def _own(user: dict[str, Any]) -> int:
    """只在单企业实例上（渠道层与试运行状态都是本机全局一份·不能按企业切）。"""
    from poc_pharma.channels.connect import _eid_for
    return await _eid_for(user)


@router.get("/api/dashboard/channel-trial")
async def channel_trial_view(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    await _own(user)
    from poc_pharma.channels import base
    from poc_pharma.channels import router as ch_router
    out = []
    for ch in ct.channels():
        ad = ch_router.adapter(ch)
        out.append({"channel": ch, "name": base.CHANNEL_NAMES.get(ch, ch),
                    "configured": bool(ad is not None and ad.configured()), **await ct.state(ch)})
    return {"items": out, "code_hours": ct.CODE_TTL // 3600, "on_connect_default": ct.on_connect_default()}


async def _set(body: TrialSetBody, user: dict[str, Any]) -> dict[str, Any]:
    await _own(user)
    try:
        st = await (ct.start(body.channel, by=_who(user)) if body.on else ct.stop(body.channel, by=_who(user)))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"ok": True, **st}


@router.post("/api/dashboard/channel-trial")
async def channel_trial_set(body: TrialSetBody, user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    if not body.on:   # 结束试运行 = 真客户开始收到 AI 回复：要再验身
        raise HTTPException(status_code=400, detail="结束试运行请用「正式上线」")
    return await _set(body, user)


@router.post("/api/dashboard/channel-trial/go-live")
async def channel_trial_go_live(body: TrialCodeBody, user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    return await _set(TrialSetBody(channel=body.channel, on=False), user)


@router.post("/api/dashboard/channel-trial/code")
async def channel_trial_code(body: TrialCodeBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    await _own(user)
    try:
        return {"ok": True, **await ct.new_test_code(body.channel)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
