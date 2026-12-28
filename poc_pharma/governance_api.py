"""自动化治理的界面接口（「员工与权限」里「自动化分级」「审批规则」两块 + 通知中心「可撤销的自动操作」）。

- 读：自动化分级 / 熔断 / 大额线总览（只老板）；AI 工作日志（老板 / 经理看全公司·其他人只看与自己有关的）；
- 写：动作分级调严、大额线调低、熔断上限调小 / 一键恢复、审批规则增改停——**只老板 + 再验身**（与能力 / 额度设置同口径
  `_boss_only_stepup`·登记进 org_policy.NEVER_ENDPOINTS）；撤销自动操作：老板或这条的负责人（模块里按条核）。
全部按企业隔离（只认会话里的企业号）。业务错误 → 400 / 404 / 409 人话。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from poc_pharma.dashboard_api import _boss_only, _boss_only_stepup, current_user

router = APIRouter()


class GovActionRiskBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    key: str = Field(default="", max_length=48)
    level: str | None = None          # low / medium / high；None / "default" = 回平台默认


class GovRiskLineBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    line: float | None = None         # None = 回 env 默认；只能 ≤ env


class GovBreakerBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    category: str = Field(default="", max_length=24)
    per_hour: int | None = None
    per_day: int | None = None


class GovBreakerResumeBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    category: str = Field(default="", max_length=24)


def _eid(user: dict[str, Any]) -> int:
    eid = user.get("enterprise_id")
    if eid is None:
        raise HTTPException(status_code=400, detail="没有企业信息")
    return int(eid)


def _uid(user: dict[str, Any]) -> int | None:
    try:
        return int(user["user_id"]) if user.get("user_id") is not None else None
    except (TypeError, ValueError):
        return None


def _http(exc: Exception) -> HTTPException:
    return HTTPException(status_code=int(getattr(exc, "status", 400)), detail=str(getattr(exc, "message", "") or exc))


async def _fresh() -> None:
    try:
        from poc_pharma.shared import governance
        await governance.maybe_refresh()
    except Exception:  # noqa: BLE001
        pass


@router.get("/api/dashboard/governance/overview")
async def gov_overview(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    """自动化分级（每个动作的平台默认 / 此刻级别）+ 熔断（每类上限 / 暂停）+ 大额线。"""
    from poc_pharma.shared import action_risk, auto_breaker, lockdown, risk_line
    await _fresh()
    eid = _eid(user)
    try:
        locked = bool(await lockdown.is_locked(eid))
    except Exception:  # noqa: BLE001
        locked = False
    return {"actions": action_risk.view(eid), "breaker": auto_breaker.status(eid), "risk_line": risk_line.view(eid),
            "locked": locked}


@router.post("/api/dashboard/governance/action-risk")
async def gov_action_risk(body: GovActionRiskBody, user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    from poc_pharma.shared import action_risk
    from poc_pharma.shared.governance import GovError
    try:
        return {"ok": True, "item": await action_risk.set_level(_eid(user), body.key, body.level, by_uid=_uid(user))}
    except GovError as exc:
        raise _http(exc) from None


@router.post("/api/dashboard/governance/risk-line")
async def gov_risk_line(body: GovRiskLineBody, user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    from poc_pharma.shared import risk_line
    from poc_pharma.shared.governance import GovError
    try:
        return {"ok": True, "risk_line": await risk_line.set_line(_eid(user), body.line, by_uid=_uid(user))}
    except GovError as exc:
        raise _http(exc) from None


@router.post("/api/dashboard/governance/breaker")
async def gov_breaker(body: GovBreakerBody, user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    from poc_pharma.shared import auto_breaker
    from poc_pharma.shared.governance import GovError
    try:
        return {"ok": True, "breaker": await auto_breaker.set_caps(_eid(user), body.category, body.per_hour,
                                                                  body.per_day, by_uid=_uid(user))}
    except GovError as exc:
        raise _http(exc) from None


@router.post("/api/dashboard/governance/breaker/resume")
async def gov_breaker_resume(body: GovBreakerResumeBody,
                             user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    from poc_pharma.shared import auto_breaker
    from poc_pharma.shared.governance import GovError
    try:
        return {"ok": True, "breaker": await auto_breaker.resume(_eid(user), body.category, by_uid=_uid(user))}
    except GovError as exc:
        raise _http(exc) from None


@router.get("/api/dashboard/ai-worklog")
async def ai_worklog_list(days: int = Query(7, ge=1, le=180), uid: int | None = Query(None),
                          category: str | None = Query(None, max_length=24), undoable: bool = Query(False),
                          user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """AI 工作日志：老板 / 经理看本企业全部（可按人 / 类别筛）；其他人只看替自己办的 / 自己负责的。
    undoable=true = 通知中心「可撤销的自动操作」（只列还能撤的）。"""
    from poc_pharma.shared import ai_worklog
    if not ai_worklog.enabled():
        return {"items": [], "enabled": False}
    try:
        items = await ai_worklog.list_for(user, days=days, uid=uid, category=category, undoable=undoable)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail="AI 工作日志暂时读不到，请稍后再试") from exc
    return {"items": items, "enabled": True, "can_filter": str(user.get("role") or "") in ("boss", "manager")}


@router.post("/api/dashboard/ai-worklog/{log_id}/undo")
async def ai_worklog_undo(log_id: int, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    from poc_pharma.shared import ai_worklog
    try:
        return await ai_worklog.undo(user, int(log_id))
    except ai_worklog.WorklogError as exc:
        raise _http(exc) from None


@router.get("/api/dashboard/ai-worklog/value")
async def ai_worklog_value(days: int = Query(7, ge=1, le=90),
                           user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    """价值报告（老板 / 经理）：只有计数与估算公式，写明估算。"""
    from datetime import UTC, datetime, timedelta

    from poc_pharma.shared import ai_worklog
    if str(user.get("role") or "") not in ("boss", "manager"):
        raise HTTPException(status_code=403, detail="无权访问此功能")
    now = datetime.now(UTC)
    try:
        return await ai_worklog.value_report(_eid(user), since=now - timedelta(days=days), until=now)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=503, detail="价值报告暂时算不出来，请稍后再试") from exc


# ── C6-4 审批规则积木 ─────────────────────────────────────────────────────────────────────
class GovRuleBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    rule_id: int | None = None        # 不填 = 新增；填了 = 改这条
    name: str = Field(default="", max_length=120)
    cond: dict[str, Any] = Field(default_factory=dict)
    action: str = Field(default="", max_length=16)
    approver_uids: list[int] = Field(default_factory=list)
    sort_no: int = 0
    enabled: bool = True


async def _rule_snap(eid: int) -> Any:
    from poc_pharma.shared import org_route
    await org_route.refresh()
    return org_route.snap_for(eid)


async def _rule_options(eid: int, snap: Any) -> dict[str, Any]:
    """新增规则面板的选项：本企业在组织里的人 / 部门 / 单子类型 / 库里已有的客户类别与产品类别（只取类别名·不出客户名）。"""
    from poc_pharma.shared import approval_rules, org
    people = []
    depts = []
    if snap:
        for uid, pid in sorted(snap["uid_pid"].items()):
            if org.counts_in_chain(snap, pid) or int(uid) in snap["boss_uids"]:
                people.append({"user_id": int(uid), "name": snap["user_names"].get(int(uid)) or org.person_name(snap, pid),
                               "boss": int(uid) in snap["boss_uids"]})
        for did, d in sorted(snap["depts"].items()):
            if d.get("archived_at") is None:
                depts.append({"dept_id": int(did), "name": "·".join(org.dept_path(snap, int(did)))})
    cust: set[str] = set()
    prod: set[str] = set()
    try:
        from poc_pharma.db import db_client
        from poc_pharma.shared.tenant import tenant_and
        async with db_client.get_connection() as conn:
            p1: list[Any] = []
            f1 = tenant_and(eid, p1)
            for r in await conn.fetch(f"SELECT DISTINCT customer_type, tier FROM customers WHERE TRUE{f1} LIMIT 200", *p1):
                cust.update(str(v).strip() for v in (r["customer_type"], r["tier"]) if v)
            p2: list[Any] = []
            f2 = tenant_and(eid, p2)
            for r in await conn.fetch(f"SELECT DISTINCT category FROM products WHERE TRUE{f2} LIMIT 200", *p2):
                if r["category"]:
                    prod.add(str(r["category"]).strip())
    except Exception:  # noqa: BLE001 - 读不到就让老板手填类别
        pass
    if cust:
        cust.add("VIP")
    return {"people": people, "depts": depts, "kinds": [{"key": k, "name": v} for k, v in approval_rules.KINDS.items()],
            "actions": [{"key": k, "name": v} for k, v in approval_rules.ACTIONS.items()],
            "customer_classes": sorted(cust), "product_classes": sorted(prod)}


@router.get("/api/dashboard/governance/rules")
async def gov_rules(user: dict[str, Any] = Depends(_boss_only)) -> dict[str, Any]:
    from poc_pharma.shared import approval_rules, governance
    await _fresh()
    eid = _eid(user)
    snap = await _rule_snap(eid)
    items = [{**r, "created_at": None, "updated_at": None, "text": approval_rules.describe(r, snap)}
             for r in governance.rules(eid)]
    return {"items": items, "has_org": bool(snap and (snap.get("people") or snap.get("depts"))),
            "enabled": approval_rules.policy_on(), "options": await _rule_options(eid, snap)}


@router.post("/api/dashboard/governance/rules")
async def gov_rule_save(body: GovRuleBody, user: dict[str, Any] = Depends(_boss_only_stepup)) -> dict[str, Any]:
    """新增 / 修改 / 停用一条规则（停用 = enabled=false）。保存后在途单按新规则重算一遍。"""
    from poc_pharma.shared import approval_rules, governance
    from poc_pharma.shared.governance import GovError
    eid = _eid(user)
    snap = await _rule_snap(eid)
    try:
        rule = approval_rules.validate(body.model_dump(), snap)
        if body.rule_id is None:
            rid = await governance.insert_rule(eid, rule, by_uid=_uid(user))
        else:
            rid = int(body.rule_id)
            if not await governance.update_rule(eid, rid, rule, by_uid=_uid(user)):
                raise GovError(approval_rules.MSG["no_rule"], 404)
    except GovError as exc:
        raise _http(exc) from None
    rerouted = 0
    try:
        from poc_pharma.shared import approval_chain
        rerouted = await approval_chain.reconcile(eid)
    except Exception:  # noqa: BLE001
        pass
    return {"ok": True, "rule_id": rid, "text": approval_rules.describe(rule, snap), "rerouted": rerouted}
