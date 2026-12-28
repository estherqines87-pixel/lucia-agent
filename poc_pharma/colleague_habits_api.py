"""同事性格养成接口（shared/colleague_habits）。

挂法与 profile_api / capability_api 同款（main.py `app.router.routes.extend`）；鉴权复用 dashboard_api。
- 老板（设置页「同事性格」）：按同事列出公司级习惯（含依据、状态）+ 自己的个人级；删除 / 锁定·解锁 / 手动加 / 一键重置
  （某位同事或全部·只动公司级）。**员工的个人级一条都看不到**（与自动记忆个人条目同口径）。经理等其它角色 403。
- 本人（个人资料「同事记住的你的习惯」）：列出关于自己的个人级习惯、删除自己的；第一次用时的那句告知提示过没有。
  只作用于会话本人（请求体里没有「改谁」的字段）。
- 界面上不放开关；运维应急总闸 FF_COLLEAGUE_HABITS 只在服务器配置——关着时这里照样能看能删（只是不再学、不再带上）。
- 写操作全部 log_decision 留痕（只记谁、哪条、哪位同事——不记习惯原文）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import _auto_mem_eid, _boss_only, current_user
from poc_pharma.shared import colleague_habits as ch

router = APIRouter()


class HabitIdBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: int = 0


class HabitLockBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: int = 0
    locked: bool = True


class HabitAddBody(BaseModel):
    """老板手动加一条：哪位同事（或 '*' 全体）+ 类别 + 一句话（长度在端点里按人话校验）。"""
    model_config = ConfigDict(extra="ignore")
    agent: str = Field(default="", max_length=32)
    category: str = Field(default="", max_length=24)
    text: str = Field(default="", max_length=400)


class HabitResetBody(BaseModel):
    """一键重置回出厂：agent 留空 = 全部同事。"""
    model_config = ConfigDict(extra="ignore")
    agent: str = Field(default="", max_length=32)


def _log(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass


async def _boss_scope(user: dict[str, Any]) -> tuple[Any, list[str]]:
    """老板的范围 → (企业, 老板自己的个人级键)。企业解析与自动记忆设置页同一个函数（与捕获侧同口径）。"""
    from poc_pharma.shared import auto_memory
    return await _auto_mem_eid(user), await auto_memory.owner_keys_for_user(user)


async def _my_scope(user: dict[str, Any]) -> tuple[Any, list[str]]:
    from poc_pharma.shared import auto_memory
    if user.get("legacy") or user.get("user_id") is None:
        raise HTTPException(status_code=400, detail="请使用个人账号登录后再操作")
    return await _auto_mem_eid(user), await auto_memory.owner_keys_for_user(user)


# ── 老板：设置页「同事性格」──────────────────────────────────────────────────
@router.get("/api/dashboard/colleague-habits")
async def colleague_habits_list(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid, keys = await _boss_scope(user)
    try:
        return await ch.list_for_boss(eid, keys)
    except Exception as exc:  # noqa: BLE001 - 库没就绪：给空清单，界面照常
        print(f"[colleague_habits_api] 读取失败: {type(exc).__name__}")
        return {"enabled": ch.enabled(), "agents": [{"agent": k, "name": ch.AGENT_CN[k], "habits": []}
                                                    for k in (*ch.AGENTS, ch.ALL)],
                "categories": [{"key": c, "name": ch.CATEGORY_CN[c]} for c in ch.CATEGORIES if c != "address"],
                "limits": {"per_colleague": ch.CAP, "text_max": ch.TEXT_MAX, "trial_days": ch.TRIAL_DAYS,
                           "fade_days": ch.FADE_DAYS}, "error": "暂时读不到，请稍后再试"}


@router.post("/api/dashboard/colleague-habits/delete")
async def colleague_habits_delete(body: HabitIdBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid, keys = await _boss_scope(user)
    if not await ch.delete(int(body.id), eid, keys, company=True):
        raise HTTPException(status_code=404, detail="这条习惯已不存在")
    _log("colleague_habit_delete", habit_id=int(body.id), by=str(user.get("account") or ""))
    return {"ok": True}


@router.post("/api/dashboard/colleague-habits/lock")
async def colleague_habits_lock(body: HabitLockBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid, keys = await _boss_scope(user)
    if not await ch.set_locked(int(body.id), eid, keys, bool(body.locked)):
        raise HTTPException(status_code=404, detail="这条习惯已不存在，或还在观察中不能锁定")
    _log("colleague_habit_lock", habit_id=int(body.id), locked=bool(body.locked), by=str(user.get("account") or ""))
    return {"ok": True, "locked": bool(body.locked)}


@router.post("/api/dashboard/colleague-habits/add")
async def colleague_habits_add(body: HabitAddBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid, _ = await _boss_scope(user)
    text = (body.text or "").strip()
    if not text:
        raise HTTPException(status_code=400, detail="请写一句说话方式，比如「说话幽默一点」")
    if len(text) > ch.TEXT_MAX:
        raise HTTPException(status_code=400, detail=f"最多 {ch.TEXT_MAX} 个字")
    try:
        item = await ch.add(eid, body.agent.strip(), body.category.strip(), text, by=str(user.get("account") or ""))
    except ch.HabitError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    _log("colleague_habit_add", habit_id=int(item["id"]), agent=str(item.get("agent") or ""),
         category=str(item.get("category") or ""), by=str(user.get("account") or ""))
    return {"ok": True, "item": item}


@router.post("/api/dashboard/colleague-habits/reset")
async def colleague_habits_reset(body: HabitResetBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    eid, _ = await _boss_scope(user)
    agent = (body.agent or "").strip() or None
    try:
        n = await ch.reset_company(eid, agent)
    except ch.HabitError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    _log("colleague_habit_reset", agent=agent or "all", count=n, by=str(user.get("account") or ""))
    return {"ok": True, "reset": n}


# ── 本人：个人资料「同事记住的你的习惯」──────────────────────────────────────
@router.get("/api/dashboard/me/habits")
async def my_habits(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    eid, keys = await _my_scope(user)
    err = ""
    try:
        items = await ch.list_mine(eid, keys)
    except Exception as exc:  # noqa: BLE001
        print(f"[colleague_habits_api] 读取失败: {type(exc).__name__}")
        items, err = [], "暂时读不到，请稍后再试"   # 与老板那页同口径带 error——前端如实说读不到，不显示成「还没有记住什么」
    try:   # 和公司规矩冲突、已不再带上的那几条加标记（总闸 / 开关关 → 原样）
        from poc_pharma.shared import memory_guard
        if items and memory_guard.master_on():
            items = await memory_guard.annotate(eid, items, kind="habit")
    except Exception:  # noqa: BLE001
        pass
    out: dict[str, Any] = {"items": items, "notice": await ch.notice_pending(user.get("user_id")), "enabled": ch.enabled()}
    if err:
        out["error"] = err
    return out


@router.post("/api/dashboard/me/habits/delete")
async def my_habits_delete(body: HabitIdBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    eid, keys = await _my_scope(user)
    if not keys or not await ch.delete(int(body.id), eid, keys, company=False):
        raise HTTPException(status_code=404, detail="这条习惯已不存在")
    _log("colleague_habit_self_delete", habit_id=int(body.id))
    return {"ok": True}


@router.post("/api/dashboard/me/habits/notice-seen")
async def my_habits_notice_seen(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    eid, _ = await _my_scope(user)
    try:
        await ch.mark_notice_seen(user.get("user_id"), eid)
    except Exception:  # noqa: BLE001 - 记不上下次再提示一次，不报错
        pass
    return {"ok": True}
