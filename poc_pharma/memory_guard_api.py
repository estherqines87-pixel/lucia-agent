"""记忆把关接口（shared/memory_guard）。

挂法与 colleague_habits_api 同款（main.py `app.router.routes.extend`）；鉴权复用 dashboard_api。**只老板**（经理等其它角色 403）：
- GET  /api/dashboard/memory-review                    待处理的业务做法 + 最近处理过的 + 与公司规矩冲突的记忆
- POST /api/dashboard/memory-review/practice/decide    一条业务做法：定成公司规矩（可改写）/ 这样不对·纠正 / 忽略
- POST /api/dashboard/memory-review/conflict/dismiss   一条冲突：不算冲突，照常带上
企业解析与自动记忆设置页同一个函数（与捕获侧同口径）。写操作留痕只记谁、哪条、怎么处理——不记原文。
总闸 / 开关关着时这里照样能看能处理已有的（只是不再有新的进来）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import _auto_mem_eid, _boss_only
from poc_pharma.shared import memory_guard as mg

router = APIRouter()


class MemoryReviewDecideBody(BaseModel):
    """处理一条业务做法：action = adopt（定成公司规矩·text 可改写）/ correct（这样不对·纠正）/ ignore（忽略）。"""
    model_config = ConfigDict(extra="ignore")
    id: int = 0
    action: str = Field(default="", max_length=16)
    text: str = Field(default="", max_length=600)
    confirm: bool = False      # 规矩文字是「跳过某道流程」式的说法时，界面多问一句后带 True 重发


class MemoryReviewIdBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: int = 0


def _uid(user: dict[str, Any]) -> int | None:
    try:
        return int(user["user_id"]) if user.get("user_id") is not None else None
    except (TypeError, ValueError):
        return None


@router.get("/api/dashboard/memory-review")
async def memory_review_list(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid = await _auto_mem_eid(user)
    try:
        return await mg.list_for_boss(eid)
    except Exception as exc:  # noqa: BLE001 - 库没就绪：带 error，界面照实说读不到（不显示成「没有待处理的」）
        print(f"[memory_guard_api] 读取失败: {type(exc).__name__}")
        return {"enabled": {"practice": mg.flag_on(mg.FLAG_PRACTICE, eid), "skip_watch": mg.flag_on(mg.FLAG_SKIP, eid),
                            "conflict": mg.flag_on(mg.FLAG_CONFLICT, eid)},
                "practices": [], "decided": [], "conflicts": [],
                "limits": {"day_cap": mg.day_cap(), "text_max": mg.SUMMARY_MAX}, "error": "暂时读不到，请稍后再试"}


@router.post("/api/dashboard/memory-review/practice/decide")
async def memory_review_decide(body: MemoryReviewDecideBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid = await _auto_mem_eid(user)
    try:
        return await mg.decide_practice(eid, int(body.id), body.action.strip(), by_uid=_uid(user), text=body.text,
                                        confirm=bool(body.confirm))
    except ValueError as exc:      # GuardError / 规矩文字不能收：人话原样给界面
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.post("/api/dashboard/memory-review/conflict/dismiss")
async def memory_review_dismiss(body: MemoryReviewIdBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid = await _auto_mem_eid(user)
    if not await mg.dismiss_conflict(eid, int(body.id), by_uid=_uid(user)):
        raise HTTPException(status_code=404, detail="这条已经处理过了，或已不存在")
    return {"ok": True}
