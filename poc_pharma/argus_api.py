"""Argus（安全与隐私值守·只老板）接口——总览 / 动态 / 问答 / 设置 / 立即巡查 / 体检报告。

挂法与 price_api 同款（main.py `app.router.routes.extend`）。**全部只老板**（dashboard_api._boss_only·经理与员工 403）。
紧急锁定 / 定点下线 / 一键删除走确认卡（argus_actions_api）；数据去向在 argus_egress_api；个人信息请求在 argus_privacy_api。
中央多租户：每家企业只看自己的（巡查按企业隔离）；托管企业没有飞书机器人，只有这里。
"""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import _boss_only
from poc_pharma.shared import argus

router = APIRouter()

STAFF_WATCH_NOTICE = ("按法律要求，开启前需要告知员工：系统会记录他们深夜查看客户资料、短时间大量导出等操作的次数"
                      "（只记次数和时间，不记聊天内容），用于发现异常。")


class AskBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    question: str = Field(default="", max_length=1000)


class SettingsBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    staff_watch: bool | None = None
    acknowledged: bool = False      # 开员工异常时：老板确认已知晓「需告知员工」


def _eid(user: dict[str, Any]) -> Any:
    return user.get("enterprise_id")


async def _bot_state() -> dict[str, Any]:
    try:
        from poc_pharma.shared import argus_bot, tenant
        if await tenant.is_multi_tenant():
            return {"configured": False, "hosted": True}
        return {"configured": await argus_bot.configured(), "hosted": False}
    except Exception:  # noqa: BLE001
        return {"configured": False, "hosted": False}


@router.get("/api/argus/overview")
async def argus_overview(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """八类状态 + 还没处理的问题 + 设置 + 飞书机器人状态。"""
    snap = await argus.snapshot(_eid(user))
    open_rows = [_row(o) for o in snap["open"]]
    return {"categories": snap["categories"], "open": open_rows, "last_round": snap.get("last_round"),
            "settings": {"staff_watch": snap["settings"].get("staff_watch") == "1",
                         "activity_log": _activity_on(_eid(user))},
            "staff_watch_notice": STAFF_WATCH_NOTICE, "bot": await _bot_state(),
            "instance": bool(snap.get("instance", True)), "unknown": snap.get("unknown") or []}


def _row(d: dict[str, Any]) -> dict[str, Any]:
    keep = ("code", "key", "severity", "title", "detail", "category", "first", "last", "count", "target", "params")
    out = {k: d.get(k) for k in keep}
    out["ts"] = d.get("ts") or d.get("last")
    out["type"] = d.get("type") or "open"
    return out


@router.get("/api/argus/feed")
async def argus_feed(days: int = Query(30, ge=1, le=35), limit: int = Query(100, ge=1, le=500),
                     category: str = Query("", max_length=16),
                     user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    rows = await argus.feed(_eid(user), limit=limit if not category else 1000, days=days)
    if category:
        rows = [r for r in rows if r.get("category") == category][:limit]
    return {"items": [_row(r) for r in rows]}


@router.post("/api/argus/ask")
async def argus_ask(body: AskBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """和 Argus 对话（大模型·只读工具·按积分扣在本企业·积分明细用途「安全值守」）。每分钟有上限。"""
    from poc_pharma.agents.argus import agent as argus_agent
    from poc_pharma.shared import argus_bot
    if not await argus_bot.rate_ok(f"dash:{user.get('user_id')}"):
        raise HTTPException(status_code=429, detail="问得太快了，稍等一分钟")
    res = await argus_agent.ask(body.question, user=user, channel="dashboard")
    return {"answer": str(res.get("answer") or ""), "cards": list(res.get("cards") or [])}


ACTIVITY_STILL_ON = "员工活跃度记录仍开着（不是这里打开的），可以在「员工与权限」的功能开关里关闭。"


def _activity_on(eid: Any) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags.is_on_for(eid, "FF_ACTIVITY_LOG"))
    except Exception:  # noqa: BLE001
        return False


@router.post("/api/argus/settings")
async def argus_settings(body: SettingsBody, user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """员工异常（深夜大量查看客户资料 / 短时间大量导出）默认关；老板打开前要确认已知晓「需告知员工」，并再验一次身份。
    打开时一并打开「员工活跃度记录」（这项检查的数据来源），并记下「是 Argus 打开的」；
    关掉时：是 Argus 打开的 → 一并恢复成没设过（出厂关）；不是 → 不动它，回一句「活跃度记录仍开着，可在哪里关」。"""
    eid = _eid(user)
    if body.staff_watch is None:
        st0 = await argus.get_settings(eid)
        return {"settings": {"staff_watch": st0.get("staff_watch") == "1", "activity_log": _activity_on(eid)}}
    from poc_pharma.shared import runtime_flags, tenant
    fe = eid if await tenant.is_multi_tenant() else None
    by = str(user.get("user_id") or "")
    note = ""
    if body.staff_watch:
        if not body.acknowledged:
            raise HTTPException(status_code=400, detail=STAFF_WATCH_NOTICE)
        from poc_pharma.shared import stepup
        await stepup.require_recent(user)
        try:
            if not runtime_flags.is_on_for(eid, "FF_ACTIVITY_LOG"):
                await runtime_flags.set_flag("FF_ACTIVITY_LOG", True, eid=fe, by=by)
                await argus.set_setting(eid, "activity_by_argus", True, by=by)
        except Exception:  # noqa: BLE001 - 活跃度记录开不了：照样开 Argus 的开关（检查会诚实地查不到）
            pass
    else:
        try:
            cur = await argus.get_settings(eid)
            if cur.get("activity_by_argus") == "1":
                await runtime_flags.set_flag("FF_ACTIVITY_LOG", None, eid=fe, by=by)   # 回到没设过（出厂关）
                await argus.set_setting(eid, "activity_by_argus", False, by=by)
            elif _activity_on(eid):
                note = ACTIVITY_STILL_ON
        except Exception:  # noqa: BLE001
            pass
    try:
        st = await argus.set_setting(eid, "staff_watch", bool(body.staff_watch), by=by)
    except ValueError:
        raise HTTPException(status_code=400, detail="无法确认所属企业") from None
    return {"settings": {"staff_watch": st.get("staff_watch") == "1", "activity_log": _activity_on(eid)},
            "notice": STAFF_WATCH_NOTICE, "note": note}


@router.post("/api/argus/recheck")
async def argus_recheck(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """立刻巡查一遍：按企业跨进程限速（缓存库·每分钟最多一次）+ 轮次锁（正在巡查时不重复跑）。"""
    sfx = await argus.sfx_for(_eid(user))
    if sfx is None:
        raise HTTPException(status_code=400, detail="无法确认所属企业")
    try:
        r = await argus.redis()
        ok = await r.set(f"argus{sfx}:recheck", "1", nx=True, ex=60)
    except Exception:  # noqa: BLE001 - 缓存库不通：巡查本身也做不了，如实说
        raise HTTPException(status_code=503, detail="暂时巡查不了，请稍后再试") from None
    if not ok:
        raise HTTPException(status_code=429, detail="刚刚巡查过，稍等一分钟")
    await argus.process_inbox()
    res = await argus.run_round(_eid(user), force=True)
    if res.get("busy"):
        raise HTTPException(status_code=429, detail="正在巡查中，稍等一分钟")
    return {"ok": True, "found": res.get("found", 0), "resolved": res.get("resolved", 0)}


@router.get("/api/argus/report.pdf")
async def argus_report(user: dict[str, Any] = Depends(_boss_only)) -> Response:
    """安全与隐私体检报告（PDF·客户看得懂的话·可以拿给自己的客户或审计看）。"""
    from poc_pharma.generators import pdf_argus_report
    data = await pdf_argus_report.collect(_eid(user))
    pdf = pdf_argus_report.render(data)
    fname = f"security-privacy-report-{time.strftime('%Y%m%d')}.pdf"
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{fname}"', "Cache-Control": "no-store"})
