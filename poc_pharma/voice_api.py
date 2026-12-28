"""AI 用语音回答·`POST /api/dashboard/tts` 把一段回复念成 wav。

本机合成（shared/tts）；本机没有这个语种的声音 /开关关着 → 503 + 人话，前端改用设备自带的朗读（在用户设备上合成·不经过
我们）。每人每 10 分钟最多 60 次（防刷）。只念调用方给的文字：文字本身来自已经过价格红线出口的回复，tts 里另过一遍
rx_scrub。
"""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import current_user

router = APIRouter()
_RATE: dict[int, list[float]] = {}
RATE_N, RATE_SEC = 60, 600
MSG_NO_VOICE = "本机还没有这个语种的声音（或语音回答已关闭），已改用设备自带的朗读。"
MSG_RATE = "朗读太频繁了，请稍后再试。"


class TtsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=4000)
    lang: str = Field(default="", max_length=8)


def _rate_ok(uid: int) -> bool:
    now = time.time()
    q = [t for t in _RATE.get(uid, []) if now - t < RATE_SEC]
    if len(q) >= RATE_N:
        _RATE[uid] = q
        return False
    q.append(now)
    _RATE[uid] = q
    if len(_RATE) > 5000:
        _RATE.clear()
    return True


@router.post("/api/dashboard/tts")
async def dashboard_tts(body: TtsBody, user: dict[str, Any] = Depends(current_user)) -> Response:
    if (user.get("role") or "") == "vendor":
        raise HTTPException(status_code=403, detail="厂商账号不能使用语音回答")
    if not _rate_ok(int(user.get("user_id") or 0)):
        raise HTTPException(status_code=429, detail=MSG_RATE)
    from poc_pharma.shared import tts
    r = await tts.synthesize(body.text, enterprise_id=user.get("enterprise_id"), lang=body.lang)
    if not r:
        raise HTTPException(status_code=503, detail=MSG_NO_VOICE)
    return Response(content=r["wav"], media_type="audio/wav",
                    headers={"Cache-Control": "no-store", "X-QK-Speech-Seconds": str(r["seconds"])})


@router.get("/api/dashboard/tts/status")
async def dashboard_tts_status(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """前端决定朗读按钮走本机声音还是设备自带朗读：开关 + 本机有哪些语种。"""
    from poc_pharma.shared import tts
    return {"enabled": tts.enabled(user.get("enterprise_id")), "local_langs": list(tts.LOCAL_LANGS),
            "cloud": tts.cloud_configured()}
