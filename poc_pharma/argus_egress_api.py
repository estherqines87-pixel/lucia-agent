"""数据去向记录接口（Argus·只老板）。数据全部从已有记录现算（shared/argus_egress·不另建台账）。

GET /api/argus/egress?days=7|30          → 摘要 / 去了哪里 / 按数据类别 / 从未离开
GET /api/argus/egress/timeline?dest=&days= → 某个去向按天的次数
GET /api/argus/egress.csv?days=            → 导出 CSV（格子防公式）
窗口最长 400 天；中央多租户只算本企业。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from poc_pharma.dashboard_api import _boss_only
from poc_pharma.shared import argus_egress

router = APIRouter()


@router.get("/api/argus/egress")
async def egress_overview(days: int = Query(30, ge=1, le=argus_egress.MAX_DAYS),
                          user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    return await argus_egress.summary(user.get("enterprise_id"), days)


@router.get("/api/argus/egress/timeline")
async def egress_timeline(dest: str = Query(..., max_length=32),
                          days: int = Query(30, ge=1, le=argus_egress.MAX_DAYS),
                          user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    if dest not in argus_egress.DEST_KEYS:
        raise HTTPException(status_code=404, detail="没有这个去向")
    return await argus_egress.timeline(user.get("enterprise_id"), dest, days)


@router.get("/api/argus/egress.csv")
async def egress_csv(days: int = Query(30, ge=1, le=argus_egress.MAX_DAYS),
                     user: dict[str, Any] = Depends(_boss_only)) -> Response:
    text = await argus_egress.csv_text(user.get("enterprise_id"), days)
    fname = f"data-egress-{int(days)}d.csv"
    return Response(content="﻿" + text, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"'})
