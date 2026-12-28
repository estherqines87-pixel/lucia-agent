"""上级看团队（组织架构）：只看**工作元数据**，绝不看聊天原文。

- 团队 = 主上级关系的下属树（直属 + 间接·不含自己·不含平级 / 别的部门 / 上级 / 老板）——与审批链同一份组织架构缓存；
- 数据只来自 `audit_log`（谁 / 何时 / 用了什么 AI 能力 / 放行还是拦截 / 碰了哪条红线 / 发起了几张审批），
  复用 `employee_monitor.aggregate` 同一个 SQL 口径，只是按团队成员的身份键过滤；**本模块不读任何聊天正文表**（锁）；
- 越界（不在你团队里的人）一律 404；没有组织架构 / 总闸关 → 没有团队；
- 返回里没有账号（手机 / 邮箱）、没有飞书编号——只有姓名、职务、部门、计数；
- 正向活跃度要老板开「员工活跃度记录」（FF_ACTIVITY_LOG）才有，没开就如实说。
老板也能用（团队 = 组织里所有在职员工），但老板的监控页不变。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from poc_pharma.dashboard_api import current_user
from poc_pharma.shared import org, org_route

router = APIRouter()

SQL_MEMBERS = ("SELECT user_id, name, account, feishu_open_id, wecom_userid, role, status, enterprise_id "
               "FROM app_users WHERE user_id = ANY($1::bigint[])")
SQL_APPROVALS = ("SELECT COALESCE(fields->>'operator','') AS op, COUNT(*) AS cnt FROM audit_log "
                 "WHERE event = 'approval_submitted' AND ts >= NOW() - ($1 * INTERVAL '1 day') "
                 "AND COALESCE(fields->>'operator','') = ANY($2::text[]) GROUP BY op")

MSG: dict[str, str] = {
    "not_found": "你的团队里没有这个人",
    "note": "只看工作记录（用了哪些 AI 能力、次数、拦截与审批），看不到任何人和 AI 的聊天原文。",
    "activity_off": "活跃度记录没开（老板在「功能开关」里打开「员工活跃度记录」后才有数据），现在只显示拦截与审批。",
}


class TeamNotFoundError(Exception):
    pass


def _team(snap: dict[str, Any], uid: int | None, boss: bool) -> set[int]:
    if boss:
        return {int(p["user_id"]) for pid, p in snap["people"].items()
                if org.counts_in_chain(snap, pid) and int(p["user_id"]) not in snap["boss_uids"]}
    if uid is None:
        return set()
    pid = snap["uid_pid"].get(int(uid))
    if pid is None:
        return set()
    return {int(snap["people"][x]["user_id"]) for x in org.team_of(snap, pid) if org.counts_in_chain(snap, x)}


def team_for(user: dict[str, Any]) -> set[int]:
    """这个人的团队成员账号（同步·只读缓存）。没有组织架构 / 总闸关 / 不在组织里 → 空集。"""
    snap = org_route.snap_for(user.get("enterprise_id"))
    if not snap or not (snap.get("people") or snap.get("depts")):
        return set()
    uid = int(user["user_id"]) if user.get("user_id") is not None else None
    return _team(snap, uid, user.get("role") == "boss")


async def overview_for(user: dict[str, Any], days: int = 7, user_id: int | None = None) -> dict[str, Any]:
    """团队工作元数据。user_id 给了且不在团队里 → TeamNotFoundError（接口转 404）。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import employee_monitor as em
    days = max(1, min(int(days or 7), 90))
    await org_route.refresh()
    eid = user.get("enterprise_id")
    snap = org_route.snap_for(eid)
    team = team_for(user)
    base: dict[str, Any] = {"enabled": org_route.policy_on(), "window_days": days, "activity_enabled": em._activity_enabled(),
                            "note": MSG["note"], "members": []}
    if not base["activity_enabled"]:
        base["activity_note"] = MSG["activity_off"]
    if user_id is not None:
        if int(user_id) not in team:
            raise TeamNotFoundError()
        team = {int(user_id)}
    base["has_team"] = bool(team_for(user))
    if not team:
        return base
    async with db_client.get_connection() as conn:
        rows = await conn.fetch(SQL_MEMBERS, sorted(team))
        members = {int(r["user_id"]): dict(r) for r in rows
                   if eid is None or r["enterprise_id"] is None or int(r["enterprise_id"]) == int(eid)}
        key_uid: dict[str, int] = {}
        for u, r in members.items():
            for k in (str(r.get("feishu_open_id") or ""), str(r.get("account") or ""), f"web:{u}",
                      f"wecom:{r['wecom_userid']}" if r.get("wecom_userid") else ""):
                if k.strip():
                    key_uid[k] = u
        board = await em.aggregate(conn, days=days, eid=eid, operators=set(key_uid))
        try:
            appr = await conn.fetch(SQL_APPROVALS, days, sorted(key_uid)) if key_uid else []
        except Exception:  # noqa: BLE001 - 留痕表还没建：审批数按 0
            appr = []
    out: dict[int, dict[str, Any]] = {}
    for u in sorted(members):
        pid = snap["uid_pid"].get(u) if snap else None
        p = snap["people"].get(pid) if (snap and pid is not None) else None
        out[u] = {"user_id": u, "name": str(members[u].get("name") or "") or org_route.name_of(snap, u),
                  "title": str((p or {}).get("title") or ""),
                  "dept": " / ".join(org.dept_path(snap, (p or {}).get("dept_id"))) if (snap and p) else "",
                  "risk_total": 0, "risk": [], "max_severity": "low", "activity_count": 0, "active_days": 0,
                  "approvals_submitted": 0}
    for person in board.get("people") or []:
        pu = key_uid.get(str(person.get("open_id") or ""))
        if pu is None or pu not in out:
            continue
        m = out[pu]
        m["risk_total"] += int(person.get("risk_total") or 0)
        m["activity_count"] += int(person.get("activity_count") or 0)
        m["active_days"] = max(m["active_days"], int(person.get("active_days") or 0))
        for f in person.get("findings") or []:
            m["risk"].append({"category": str(f.get("category") or ""), "count": int(f.get("count") or 0),
                              "severity": str(f.get("severity") or "low"), "last_seen": str(f.get("last_seen") or "")})
            if em.SEVERITY_ORDER.get(str(f.get("severity")), 0) > em.SEVERITY_ORDER[m["max_severity"]]:
                m["max_severity"] = str(f.get("severity"))
    for r in appr:
        au = key_uid.get(str(r["op"] or ""))
        if au is not None and au in out:
            out[au]["approvals_submitted"] += int(r["cnt"] or 0)
    base["members"] = sorted(out.values(), key=lambda m: (-em.SEVERITY_ORDER[m["max_severity"]], -m["risk_total"],
                                                         -m["activity_count"], m["name"]))
    if board.get("error"):
        base["error"] = board["error"]
    return base


@router.get("/api/dashboard/team/me")
async def team_me(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """前端决定要不要显示「我的团队」「审批中心」：本企业有没有组织架构、我在不在里面、我有没有下属。只读缓存。"""
    await org_route.refresh()
    eid = user.get("enterprise_id")
    snap = org_route.snap_for(eid)
    has = bool(snap and (snap.get("people") or snap.get("depts")))
    uid = int(user["user_id"]) if user.get("user_id") is not None else None
    team = team_for(user) if has else set()
    out: dict[str, Any] = {"enabled": org_route.policy_on(), "org": has, "is_boss": user.get("role") == "boss",
                           "in_org": bool(has and snap and uid is not None and uid in snap["uid_pid"]),
                           "has_team": bool(team), "team_size": len(team)}
    # 组织架构：管理员 / 上级可下发 / 上级可给自己指定代批人 / 我此刻替人代批——只在成立时多带（没有 = 返回逐字段同原来）
    try:
        from poc_pharma.shared import delegation, org_grants
        eid0 = int(eid) if eid is not None else None
        if uid is not None and org_grants.admin_row(eid0, uid) is not None:
            out["is_admin"] = True
        sett = (snap or {}).get("settings") or {}
        if team and bool(sett.get("superiors_can_grant")) and org_route.policy_on():
            out["can_grant"] = True
        if team and bool(sett.get("superiors_can_delegate")) and org_route.policy_on():
            out["can_delegate"] = True
        if uid is not None and (delegation.delegators_of(eid0, uid) or delegation.boss_acting(eid0, uid)):
            out["is_delegate"] = True
            out["org"] = True             # 老板的代批人：企业没设组织架构也要看到「审批中心」
    except Exception:  # noqa: BLE001
        pass
    # 按能力出现的侧栏页——「凭证草稿」＝能力「凭证起草」。与接口准入同一个判定（voucher_draft.can_use），只在结果与出厂角色
    # 口径（老板 + 经理）不同时多带（老板开给了员工 / 老板关掉了经理）；一样 = 返回逐字段同原来
    try:
        from poc_pharma.shared import voucher_draft
        can = bool(voucher_draft.can_use(user))
        if can != (str(user.get("role") or "") in voucher_draft.ROLE_DEFAULT):
            out["nav_caps"] = {"voucher": can}
    except Exception:  # noqa: BLE001
        pass
    return out


@router.get("/api/dashboard/team/overview")
async def team_overview(days: int = Query(7, ge=1, le=90), user_id: int | None = Query(None),
                        user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """我的团队（下属树）的工作元数据；user_id 只看其中一人。不在你团队里（平级 / 别的部门 / 上级 / 老板）→ 404。"""
    try:
        return await overview_for(user, days, user_id)
    except TeamNotFoundError:
        raise HTTPException(status_code=404, detail=MSG["not_found"]) from None
