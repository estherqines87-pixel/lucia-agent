"""组织架构· 的接口：上级 / 管理员下发、管理员、一键收回、代批、临时破例。

权限（全部按企业隔离·写操作都要再验身）：
- 下发（上级 / 管理员给某人设**个人级**能力与额度）：`/api/dashboard/grants*`——老板也能用（等于老板设）；
  上级要老板打开「上级可给下属开关能力 / 设额度」（出厂关）且对象在他团队里、值不超过他自己此刻有的；管理员只在老板划的范围里；
  老板直接设过的那一项改不了（「老板设定」锁）。**角色级与老板那一层（capability_api / quota_api 原来那几个端点）一字没动、仍只老板**
  ——和设计稿写的「扩展原端点」不同：这样老板原来的接口逐字节不变（锁照旧），上级 / 管理员走自己的一组端点；
- 管理员指定 / 改范围 / 收回、一键收回：只老板（永不下放·shared/org_policy）；
- 代批：老板给任何有审批职责的人建；上级在老板打开「上级可自己指定代批人」（出厂关）时只能给自己建；改时间 / 收回 = 老板或委托人；
- 临时破例：只能在审批步上开（approvals/decide 的 approve_exception）；这里只有清单与收回（老板全部 / 开的人自己开的）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import _boss_only, _boss_only_stepup, _user_stepup, current_user
from poc_pharma.shared import delegation as dg
from poc_pharma.shared import org_grants as og
from poc_pharma.shared import stepup as _stepup
from poc_pharma.shared import temp_exceptions as te

router = APIRouter()


class GrantCapBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    user_id: int = 0
    group: str = Field(default="", max_length=40)
    allowed: bool | None = None      # None = 清掉这一条（回到老板设定 / 角色）


class GrantQuotaBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    user_id: int = 0
    item: str = Field(default="", max_length=32)
    limit: float | None = None       # None = 清掉这一条


class AdminScopeBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    dept_ids: list[int] = Field(default_factory=list)
    can_edit_org: bool = False
    can_import: bool = False
    cap_groups: list[str] = Field(default_factory=list)
    quota_caps: dict[str, float] = Field(default_factory=dict)


class AdminBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    user_id: int = 0
    scope: AdminScopeBody | None = None
    revoke: bool = False             # True = 收回这位管理员


class RevokeBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    kind: str = ""                   # granted_by / granted_to / admin
    user_id: int = 0


class DelegationBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    delegator_uid: int = 0
    delegate_uid: int = 0
    starts_at: str | None = None     # 不填 = 现在
    ends_at: str | None = None       # 不填 = 开始 + 30 天（最长 90 天）
    caps: dict[str, float | None] = Field(default_factory=dict)
    allow_unmeasured: bool = False   # 能不能代批没有数字的单（特批 / 返点类·8 默认不能）


class ExtendBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    ends_at: str = ""


class EmptyBody(BaseModel):
    model_config = ConfigDict(extra="ignore")


def _eid(user: dict[str, Any]) -> int:
    eid = user.get("enterprise_id")
    if eid is None:
        raise HTTPException(status_code=400, detail=og.MSG["no_enterprise"])
    return int(eid)


def _uid(user: dict[str, Any]) -> int | None:
    try:
        return int(user["user_id"]) if user.get("user_id") is not None else None
    except (TypeError, ValueError):
        return None


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, (og.GrantError, dg.DelegationError, te.ExceptionError)):
        return HTTPException(status_code=exc.status, detail=exc.message)
    raise exc


# ── 下发：上级 / 管理员给某人设个人级能力与额度 ─────────────────────────────────────────────
async def _granter_view(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """下发页的门：老板；或总闸开着时的管理员 / 打开了开关且有团队的上级。其他人 403（与 _boss_only 逐字相同）。"""
    try:
        await og.maybe_refresh()
        from poc_pharma.shared import org
        await org.maybe_refresh()
        if og.can_enter(user):
            return user
    except Exception:  # noqa: BLE001
        pass
    raise HTTPException(status_code=403, detail="无权访问此功能")


_granter_stepup = _stepup.guarded(_granter_view)


@router.get("/api/dashboard/grants")
async def grants_view(user: dict[str, Any] = Depends(_granter_view)) -> dict[str, Any]:
    """我能给哪些人设什么：团队 / 范围里的人、每人每项现在的设置与来源（老板设定 = 锁）、我能开的能力、我能给的额度上限。"""
    from poc_pharma.shared import capability_policy as cp
    from poc_pharma.shared import quota_items as qi
    from poc_pharma.shared import quota_policy as qp
    eid = _eid(user)
    uid = _uid(user)
    boss = user.get("role") == "boss"
    a = await og.authority(user)
    snap = a["snap"]
    await cp.refresh()
    await qp.refresh()
    people: dict[int, dict[str, Any]] = {}

    def add(u: int, via: str) -> None:
        if u == uid or (snap and u in snap["boss_uids"]):
            return
        p = people.setdefault(u, {"user_id": u, "name": og.name_of(u) if not snap else
                                  (snap["user_names"].get(u) or og.name_of(u)), "via": []})
        if via not in p["via"]:
            p["via"].append(via)
    if snap:
        if boss:
            for u in snap["user_names"]:
                if u not in snap["disabled_uids"]:
                    add(u, "boss")
        if a["admin"] is not None:
            for u in snap["user_names"]:
                if og.uid_in_scope(snap, a["admin"]["scope"], u) and u not in snap["disabled_uids"]:
                    add(u, "admin")
        if a["superior"]:
            for u in a["team"]:
                add(u, "superior")
    pol = cp._CACHE.get(eid) or {}
    granted = cp._GRANTED.get(eid) or {}
    qpol = qp._CACHE.get(eid) or {}
    def nm(u: Any) -> str:
        if u is None:
            return "老板"
        return (snap["user_names"].get(int(u)) if snap else "") or og.name_of(int(u))
    out_people = []
    for u, p in sorted(people.items(), key=lambda kv: kv[1]["name"]):
        caps: dict[str, Any] = {}
        for g in cp.GROUPS:
            k = ("user", str(u), g)
            if k in pol:
                by = granted.get(k)
                caps[g] = {"allowed": pol[k], "source": "granted" if by is not None else "boss",
                           "granted_by": by, "by_name": nm(by),
                           "locked": by is None and not boss}
        quotas: dict[str, Any] = {}
        for it in qi.WIRED:
            got = qpol.get(("user", str(u), it))
            d = qp.detail(u, it, eid=eid)
            if got is not None or d is not None:
                by = got[1] if got is not None else None
                quotas[it] = {"set": got[0] if got is not None else None,
                              "effective": None if d is None else (None if d["limit"] == float("inf") else d["limit"]),
                              "source": (d or {}).get("source"), "granted_by": by,
                              "by_name": nm(by) if (by is not None or got is not None) else "",
                              "locked": got is not None and by is None and not boss}
        out_people.append({**p, "role": og.role_of_uid(u), "capabilities": caps, "quotas": quotas})
    groups = []
    for g, (n, d_, _t) in cp.GROUPS.items():
        allow = boss or bool(a["admin"] and g in a["admin"]["scope"].get("cap_groups", [])) \
            or bool(a["superior"] and uid is not None and og.granter_has_group(eid, uid, g))
        groups.append({"key": g, "name": n, "desc": d_, "can_allow": allow})
    items = []
    for it in qi.WIRED:
        caps_: list[float] = []
        if a["admin"] is not None and it in a["admin"]["scope"].get("quota_caps", {}):
            caps_.append(float(a["admin"]["scope"]["quota_caps"][it]))
        if a["superior"] and uid is not None:
            own = qp.effective(uid, it, eid=eid)
            if own is not None:
                caps_.append(float(own))
        top = None if boss else (max(caps_) if caps_ else 0.0)
        if top is not None and top == float("inf"):
            top = None
        items.append({"key": it, "name": qi.ITEMS[it]["name"], "unit": qi.ITEMS[it]["unit"], "desc": qi.ITEMS[it]["desc"],
                      "my_cap": top, "max": qi.upper(it)})
    return {"enabled": og.policy_on(), "is_boss": boss, "admin": a["admin"]["scope"] if a["admin"] else None,
            "superior": a["superior"], "switch": a["switch"], "people": out_people, "groups": groups, "items": items}


@router.post("/api/dashboard/grants/capability")
async def grants_set_capability(body: GrantCapBody, user: dict[str, Any] = Depends(_granter_stepup)) -> dict[str, Any]:
    if user.get("role") == "boss":
        from poc_pharma import capability_api
        return await capability_api.set_person_capability(
            capability_api.PersonCapBody(user_id=body.user_id, group=body.group, allowed=body.allowed), user)
    try:
        return await og.set_capability(user, int(body.user_id), body.group, body.allowed)
    except og.GrantError as exc:
        raise _http(exc) from None


@router.post("/api/dashboard/grants/quota")
async def grants_set_quota(body: GrantQuotaBody, user: dict[str, Any] = Depends(_granter_stepup)) -> dict[str, Any]:
    from poc_pharma.shared import quota_policy as qp
    if user.get("role") == "boss":
        from poc_pharma import quota_api
        return await quota_api.quota_set_person(
            quota_api.QuotaPersonBody(user_id=body.user_id, item=body.item, limit=body.limit), user)
    try:
        return await og.set_quota(user, int(body.user_id), body.item, body.limit)
    except og.GrantError as exc:
        raise _http(exc) from None
    except qp.QuotaError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None


# ── 管理员 / 一键收回（只老板·再验身）─────────────────────────────────────────────────────
@router.get("/api/dashboard/org/admins")
async def admins_list(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    return {"items": await og.list_admins(_eid(user)), "enabled": og.policy_on()}


@router.post("/api/dashboard/org/admins")
async def admins_set(body: AdminBody, user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    eid = _eid(user)
    try:
        if body.revoke:
            ok = await og.revoke_admin(eid, _uid(user), int(body.user_id))
            if not ok:
                raise og.GrantError("no_admin", 404)
            return {"ok": True, "revoked": True}
        return await og.assign_admin(eid, _uid(user), int(body.user_id),
                                     (body.scope or AdminScopeBody()).model_dump())
    except og.GrantError as exc:
        raise _http(exc) from None


@router.post("/api/dashboard/org/revoke")
async def org_revoke(body: RevokeBody, user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    """一键收回三种（第 10 节）：granted_by 某人给出去的一切 / granted_to 某人身上的一切临时与下发 / admin 某位管理员。"""
    eid = _eid(user)
    try:
        await og._target(eid, int(body.user_id))
        out = await og.revoke_all(eid, _uid(user), body.kind, int(body.user_id))
    except og.GrantError as exc:
        raise _http(exc) from None
    return {"ok": True, "revoked": out}


# ── 代批 ─────────────────────────────────────────────────────────────────────────────────
@router.get("/api/dashboard/delegations")
async def delegations_list(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """代批清单（老板看全企业；其他人看跟自己有关的）+ 我能不能给自己建（上级·开关开着）。"""
    eid = _eid(user)
    uid = _uid(user)
    boss = user.get("role") == "boss"
    can_self = False
    snap = await og._fresh_snap(eid) if og.policy_on() else None
    from poc_pharma.shared import org
    if not boss and snap and bool((snap.get("settings") or {}).get("superiors_can_delegate")):
        pid = snap["uid_pid"].get(uid) if uid is not None else None
        can_self = bool(pid is not None and org.team_of(snap, pid))
    # 建代批时能选的人（只给姓名·不出账号）：老板 = 本企业在职的人；上级 = 自己团队 + 往上的上级链（不含老板）
    delegators: list[dict[str, Any]] = []
    people: list[dict[str, Any]] = []
    if snap and (boss or can_self):
        names = snap["user_names"]
        if boss:
            pool = [u for u in names if u not in snap["disabled_uids"]]
            duty = [u for u in pool if u in snap["boss_uids"] or (
                snap["uid_pid"].get(u) is not None and org.team_of(snap, snap["uid_pid"][u]))]
            delegators = [{"user_id": u, "name": names.get(u) or og.name_of(u)} for u in sorted(duty)]
        else:
            pid = snap["uid_pid"].get(uid) if uid is not None else None
            near: set[int] = set()
            if pid is not None:
                near = {int(snap["people"][x]["user_id"]) for x in org.team_of(snap, pid) if org.counts_in_chain(snap, x)}
                near |= {int(snap["people"][x]["user_id"]) for x in org.effective_chain(snap, pid)}
            pool = [u for u in sorted(near) if u not in snap["boss_uids"]]
            delegators = [{"user_id": int(uid), "name": names.get(int(uid)) or og.name_of(int(uid))}] if uid is not None else []
        people = [{"user_id": u, "name": names.get(u) or og.name_of(u)} for u in sorted(pool) if u != uid or boss]
    return {"items": await dg.list_for(user), "can_create": boss or can_self, "self_only": not boss,
            "default_days": dg.DEFAULT_DAYS, "max_days": dg.MAX_DAYS, "enabled": og.policy_on(),
            "delegators": delegators, "people": people}


@router.post("/api/dashboard/delegations")
async def delegations_create(body: DelegationBody, user: dict[str, Any] = Depends(_user_stepup)) -> dict[str, Any]:
    _eid(user)
    try:
        out = await dg.create(user, delegator_uid=int(body.delegator_uid), delegate_uid=int(body.delegate_uid),
                              starts_at=body.starts_at, ends_at=body.ends_at, caps=body.caps,
                              allow_unmeasured=bool(body.allow_unmeasured))
    except dg.DelegationError as exc:
        raise _http(exc) from None
    try:
        from poc_pharma.shared import approval_chain
        await approval_chain.notify_delegate_pending(_eid(user), int(body.delegator_uid), int(body.delegate_uid))
    except Exception:  # noqa: BLE001
        pass
    return out


@router.post("/api/dashboard/delegations/{delegation_id}/extend")
async def delegations_extend(delegation_id: int, body: ExtendBody,
                             user: dict[str, Any] = Depends(_user_stepup)) -> dict[str, Any]:
    """改结束时间（延长 / 缩短）：新的结束时间仍 ≤ 开始 + 90 天。"""
    _eid(user)
    try:
        return await dg.extend(user, int(delegation_id), body.ends_at)
    except dg.DelegationError as exc:
        raise _http(exc) from None


@router.post("/api/dashboard/delegations/{delegation_id}/revoke")
async def delegations_revoke(delegation_id: int, body: EmptyBody | None = None,
                             user: dict[str, Any] = Depends(_user_stepup)) -> dict[str, Any]:
    _eid(user)
    try:
        return await dg.revoke(user, int(delegation_id))
    except dg.DelegationError as exc:
        raise _http(exc) from None


# ── 临时破例：清单与收回（开在 approvals/decide 的 approve_exception）─────────────────────────────
@router.get("/api/dashboard/exceptions")
async def exceptions_list(active: int = Query(0, ge=0, le=1),
                          user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """老板看全企业；其他人看自己开的与开给自己的。不出会话号。"""
    return {"items": await te.list_for(_eid(user), user, active_only=bool(active)), "enabled": og.policy_on(),
            "max_hours": te.MAX_HOURS}


@router.post("/api/dashboard/exceptions/{exception_id}/revoke")
async def exceptions_revoke(exception_id: int, body: EmptyBody | None = None,
                            user: dict[str, Any] = Depends(_user_stepup)) -> dict[str, Any]:
    try:
        return await te.revoke(_eid(user), user, int(exception_id))
    except te.ExceptionError as exc:
        raise _http(exc) from None
