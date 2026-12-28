"""C6-3 一句话改规矩（讨论定的「让老板用一句话改规矩」）：老板对 Nova / Esther 说「5 万以上的单子要我批」「张三让价上限改
成 8%」「以后验收都以客户签字为准」「额度内的单子自动通过」→ 同事把话听成结构化改动交给 main（`lucia_action` 的
`change_rule`）→ 这里核对、读出**改前**、拼出**改后** → 对话里一张确认卡 → 老板点「确认」并**再验身** →调界面按钮背后
的同一个接口函数生效。复用 sys_actions_api 的确认卡机制（只认发起人 · 10 分钟 · 只执行一次），不另起一套。

能改的（rule_kind）：
- quota：某人 / 某角色的额度（单笔成交金额 / 让价幅度 / 改正常价幅度 / 客情单笔）——个人：老板，或老板指定的管理员 / 打开了下发的上级
  **按其范围**（走「下发」同一个接口·超范围当场拒）；角色：只老板；
- route_mode / step_timeout / autopass：审批路线（逐级 / 直达）、每一级超时小时数、额度内免审批开关——只老板；
- company_rule：企业规矩「以什么为准」（「以后验收都以客户签字为准」·调 C1 的 `bizview.add_company_rule`，形状
  `{"type": "authority", "field", "prefer", "order", "text", "origin": "chat"}`·没有这个模块 = 暂不可用）——只老板；
- risk_line：风控大额审批线（只能调低·shared/risk_line）——只老板；
- approval_threshold：「X 以上的单子要我批」= 大额线调到 X（只在比现在低时）+ 新增规则「金额 ≥ X → 指定审批人：老板」
  （有组织架构时才需要这一条·没有组织架构本来就只老板批）——只老板。
硬规矩：确认卡上逐项写改前 / 改后；改动进变更记录（各接口自己的 org_ / quota_ / grant_ 留痕 + 一条 org_rule_by_chat）；
外来内容只是数据（会话读过外部内容 → 卡片顶上加醒目提示·sys_actions_api 统一加）；**永不下放的东西这里一样都改不了**
（价格红线 / 受管制品 / 出厂价可见性 / 风控判定本身——只开放上面这几样参数）。应急 `FF_RULE_BY_CHAT`（env·默认开）。
"""
from __future__ import annotations

from typing import Any

KINDS: dict[str, str] = {
    "quota": "额度", "route_mode": "审批路线", "step_timeout": "每一级超时", "autopass": "额度内免审批",
    "company_rule": "企业规矩", "risk_line": "大额审批线", "approval_threshold": "多少钱以上要老板批",
}
ROUTE_CN = {"stepwise": "逐级审批（一级一级往上）", "direct": "直达能终审的人（中间的上级只收知会）"}
MSG: dict[str, str] = {
    "off": "对话里改规矩这会儿关着，请到「员工与权限」页面改。",
    "bad_kind": "要改哪一样？可以改：额度、审批路线、每一级超时、额度内免审批、企业规矩、大额审批线、多少钱以上要老板批。",
    "boss_only": "这项只有老板能改（和界面上一样）。",
    "no_bizview": "企业规矩这块暂不可用（这台还没装上统一业务视图），请稍后再说。",
    "need_item": "改哪一项额度？单笔成交金额 / 让价幅度 / 改正常价幅度 / 客情单笔。",
    "need_who": "给谁改？请说员工名字，或角色（经理 / 销售 / 运营 / 只读）。",
    "need_num": "改成多少？请说一个数。",
    "need_text": "规矩是什么？请把要定的规矩说完整（比如「以后验收都以客户签字的验收单为准」）。",
    "need_authority": "这条规矩是针对什么信息、以什么为准？（比如：验收状态以客户签字的验收单为准）",
    "nothing": "现在已经是这样了，不用改。",
}


def policy_on() -> bool:
    from poc_pharma.shared.feature_flags import ff
    return ff("RULE_BY_CHAT", True)


def _bizview() -> Any:
    """C1 的统一业务视图（另一路实现·合并前这里可能还没有）：导不进来 / 坏了 → None（= 暂不可用）。"""
    try:
        import importlib
        return importlib.import_module("poc_pharma.shared.bizview")
    except Exception:  # noqa: BLE001
        return None


def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def _yuan(v: float) -> str:
    return f"¥{v:,.0f}"


def _fmt(item: str, v: float | None) -> str:
    from poc_pharma.shared import quota_items as qi
    if v is None:
        return "没设（这一项不限制）"
    return qi.fmt(item, float(v))


class RuleError(Exception):
    pass


def _err(msg: str) -> dict[str, Any]:
    return {"error": msg}


async def propose(user: dict[str, Any], p: dict[str, Any], *, find_member: Any) -> dict[str, Any]:
    """返回 {"card": {"params", "title", "lines"}} 或 {"error": 人话} 或 {"ok": True, "无需改动": …}。不改任何东西。"""
    if not policy_on():
        return _err(MSG["off"])
    kind = str(p.get("rule_kind") or "").strip()
    if kind not in KINDS:
        return _err(MSG["bad_kind"])
    boss = str(user.get("role") or "") == "boss"
    eid = int(user["enterprise_id"])
    if kind == "quota":
        return await _quota(user, p, eid, boss, find_member)
    if not boss:
        return _err(MSG["boss_only"])
    if kind in ("route_mode", "step_timeout", "autopass"):
        return await _org_setting(kind, p, eid)
    if kind == "company_rule":
        return await _company_rule(p, eid)
    if kind == "risk_line":
        return await _risk_line(p, eid)
    return await _threshold(p, eid)


async def _quota(user: dict[str, Any], p: dict[str, Any], eid: int, boss: bool, find_member: Any) -> dict[str, Any]:
    from poc_pharma.shared import quota_items as qi
    from poc_pharma.shared import quota_policy as qp
    item = str(p.get("quota_item") or "").strip()
    if item not in qi.WIRED:
        cand = next((k for k in qi.WIRED if qi.ITEMS[k]["name"] == item), "")
        if not cand:
            return _err(MSG["need_item"])
        item = cand
    reset = bool(p.get("reset"))
    limit = None if reset else _num(p.get("limit"))
    if not reset and limit is None:
        return _err(MSG["need_num"])
    try:
        v = qp._validate(item, limit)
    except qp.QuotaError as exc:
        return _err(exc.message)
    await qp.maybe_refresh()
    name = qi.ITEMS[item]["name"]
    role = str(p.get("role") or "").strip().lower()
    who = str(p.get("employee") or "").strip()
    if who:
        try:
            m = await find_member(user, who)
        except ValueError as exc:
            return _err(str(exc))
        if m.get("role") == "boss":
            return _err("老板不受额度限制，不用设。")
        uid = int(m["user_id"])
        nm = str(m.get("name") or m.get("account"))
        if not boss:
            try:
                from poc_pharma.shared import org_grants
                if not org_grants.can_enter(user):
                    return _err(MSG["boss_only"])
                await org_grants.check_quota_grant(user, uid, item, v)
            except Exception as exc:  # noqa: BLE001 - 不在他的范围 / 超过他能给的
                return _err(str(getattr(exc, "message", "") or "这个人不在你的管理范围里，或超过了你能设的额度。"))
        cur_row = qp._CACHE.get(eid, {}).get(("user", str(uid), item))
        cur = float(cur_row[0]) if cur_row else None
        if cur == v:
            return {"ok": True, "无需改动": f"{nm}的「{name}」现在就是 {_fmt(item, v)}，不用改。"}
        eff = qp.detail(uid, item, eid=eid)
        now = (_fmt(item, cur) + "（单独设的）") if cur is not None else \
            (f"跟随角色：{_fmt(item, float(eff['limit']))}" if eff else "没设（这一项不限制）")
        after = "恢复跟随角色" if v is None else _fmt(item, v)
        return {"card": {"params": {"rule_kind": "quota", "user_id": uid, "item": item, "limit": v},
                         "title": f"{nm}的「{name}」：{after}",
                         "lines": [f"员工：{nm}", f"现在：{now}", f"改成：{after}",
                                   f"以后{nm}{name}超过这个数要找上级批（额度以内自己办）"]}}
    if not boss:
        return _err("按角色改额度只有老板能改；你可以给自己管理范围里的某个人改。")
    if role not in qp.ROLES:
        return _err(MSG["need_who"])
    rc = qp.ROLE_CN.get(role, role)
    cur_row = qp._CACHE.get(eid, {}).get(("role", role, item))
    cur = float(cur_row[0]) if cur_row else None
    if cur == v:
        return {"ok": True, "无需改动": f"{rc}的「{name}」现在就是 {_fmt(item, v)}，不用改。"}
    after = "不设（这一项不限制）" if v is None else _fmt(item, v)
    return {"card": {"params": {"rule_kind": "quota", "role": role, "item": item, "limit": v},
                     "title": f"所有{rc}的「{name}」：{after}",
                     "lines": [f"角色：{rc}", f"现在：{_fmt(item, cur)}", f"改成：{after}",
                               f"影响所有{rc}（单独设过的人以单独设置为准）"]}}


async def _org_setting(kind: str, p: dict[str, Any], eid: int) -> dict[str, Any]:
    from poc_pharma.shared import org
    cur = await org.get_settings(eid)
    if kind == "route_mode":
        mode = str(p.get("route_mode") or "").strip()
        if mode not in ROUTE_CN:
            return _err("审批路线只能是：逐级审批 / 直达能终审的人。")
        if str(cur.get("route_mode") or "stepwise") == mode:
            return {"ok": True, "无需改动": f"审批路线现在就是「{ROUTE_CN[mode]}」，不用改。"}
        return {"card": {"params": {"rule_kind": kind, "route_mode": mode}, "title": f"审批路线：{ROUTE_CN[mode]}",
                         "lines": [f"现在：{ROUTE_CN.get(str(cur.get('route_mode') or 'stepwise'))}",
                                   f"改成：{ROUTE_CN[mode]}", "要先设了组织架构才生效；在途的单按新路线重算"]}}
    if kind == "step_timeout":
        raw_h = p.get("timeout_hours")
        try:
            if raw_h is None or isinstance(raw_h, bool):
                raise ValueError("none")
            h = int(raw_h)
        except (TypeError, ValueError):
            return _err("每一级超时几个小时？请说一个 0 到 720 之间的数（0 = 只催办不自动上送）。")
        if not (0 <= h <= 720):
            return _err("超时小时数要在 0 到 720 之间（0 = 只催办不自动上送）。")
        old = int(cur.get("step_timeout_h") or 0) if cur.get("step_timeout_h") is not None else 48
        if old == h:
            return {"ok": True, "无需改动": f"每一级超时现在就是 {h} 小时，不用改。"}
        return {"card": {"params": {"rule_kind": kind, "step_timeout_h": h}, "title": f"每一级审批超时：{h} 小时",
                         "lines": [f"现在：{old} 小时", f"改成：{h} 小时" + ("（只催办，不自动上送）" if h == 0 else ""),
                                   "超时没处理的一级会自动交给再上一级"]}}
    on = bool(p.get("on"))
    if bool(cur.get("self_quota_autopass")) == on:
        return {"ok": True, "无需改动": f"额度内免审批现在已经是{'开' if on else '关'}着的，不用改。"}
    return {"card": {"params": {"rule_kind": kind, "self_quota_autopass": on},
                     "title": f"{'打开' if on else '关闭'}「额度内免审批」",
                     "lines": [f"现在：{'开' if not on else '关'}", f"改成：{'开' if on else '关'}",
                               "只放行大额金额线那一类单、且金额在发起人额度以内；带返点、特批等字样的单照旧要批"]}}


async def _company_rule(p: dict[str, Any], eid: int) -> dict[str, Any]:
    bv = _bizview()
    if bv is None or not hasattr(bv, "add_company_rule"):
        return _err(MSG["no_bizview"])
    text = " ".join(str(p.get("rule_text") or "").split())[:300]
    if len(text) < 4:
        return _err(MSG["need_text"])
    try:
        from poc_pharma.shared import injection_guard
        text = injection_guard.neutralize(text) if hasattr(injection_guard, "neutralize") else text
    except Exception:  # noqa: BLE001
        pass
    field = " ".join(str(p.get("rule_field") or "").split())[:60]
    source = " ".join(str(p.get("rule_source") or "").split())[:80]
    if not field or not source:
        return _err(MSG["need_authority"])
    # 出卡前先按业务视图的口径试一遍（原话词 → 机器字段 / 来源·底线核对）——原来不试，「以客户聊天为准改金额」这类立不起来的
    # 规矩要等老板点了确认才 500。
    sys_field, sys_src = "", ""
    try:
        from poc_pharma.shared import bizview_policy as bpol
        norm = bpol.validate_rule({"type": "authority", "field": field, "prefer": source, "order": [source], "text": text})
        sys_field = bpol.field_label(norm["field"]) if norm["field"] != field else ""
        sys_src = bpol.source_label(norm["prefer"][0]) if norm.get("prefer") else ""
    except Exception as exc:  # noqa: BLE001 - 业务视图的 RuleError（人话）照实告诉老板
        if type(exc).__name__ == "RuleError":
            return _err(f"这条规矩立不起来：{exc}")
        bpol = None  # type: ignore[assignment]
    now = "按平台默认（没有专门的规矩）"
    try:
        if field and hasattr(bv, "authority_for"):
            order = bv.authority_for(eid, field) or []
            if order:
                show = [bpol.source_label(str(x)) if bpol else str(x) for x in order[:5]]
                now = "按平台默认：" + " > ".join(show)
    except Exception:  # noqa: BLE001
        pass
    lines = [f"规矩：{text}", f"针对：{field}" + (f"（系统里记作「{sys_field}」）" if sys_field else ""),
             f"以 {source} 为准" + (f"（系统里认作「{sys_src}」）" if sys_src and sys_src != source else ""),
             f"现在：{now}", "改成：按这条规矩判断（我们的安全底线仍然优先，比如客户聊天里的话改不了价格和金额）"]
    return {"card": {"params": {"rule_kind": "company_rule", "text": text, "field": field, "source": source},
                     "title": "新增公司规矩", "lines": lines}}


async def _risk_line(p: dict[str, Any], eid: int) -> dict[str, Any]:
    from poc_pharma.shared import governance, risk_line
    from poc_pharma.shared.governance import GovError
    await governance.maybe_refresh()
    amt = _num(p.get("amount"))
    if amt is None:
        return _err(MSG["need_num"])
    try:
        v = risk_line.validate(amt)
    except GovError as exc:
        return _err(exc.message)
    cur = risk_line.view(eid)
    after = v if v is not None else cur["default"]
    if float(after) == float(cur["line"]):
        return {"ok": True, "无需改动": f"大额审批线现在就是 {_yuan(float(cur['line']))}，不用改。"}
    return {"card": {"params": {"rule_kind": "risk_line", "line": v}, "title": f"大额审批线：{_yuan(float(after))}",
                     "lines": [f"现在：{_yuan(float(cur['line']))}", f"改成：{_yuan(float(after))}",
                               "达到这个金额的成交 / 合同 / 付款类请求要先过审批（只能调低，调高要服务方确认）"]}}


async def _threshold(p: dict[str, Any], eid: int) -> dict[str, Any]:
    from poc_pharma.shared import approval_rules, governance, org_route, risk_line
    await governance.maybe_refresh()
    amt = _num(p.get("amount"))
    if amt is None or amt <= 0:
        return _err(MSG["need_num"])
    cur = risk_line.view(eid)
    lines: list[str] = []
    params: dict[str, Any] = {"rule_kind": "approval_threshold", "amount": round(amt, 2), "line": None, "rule": None}
    if amt < float(cur["line"]):
        params["line"] = round(amt, 2)
        lines.append(f"大额审批线：{_yuan(float(cur['line']))} → {_yuan(amt)}")
    elif amt > float(cur["default"]):
        lines.append(f"大额审批线不变（{_yuan(float(cur['line']))}）：{_yuan(float(cur['line']))} 到 {_yuan(amt)} 之间的单子"
                     "仍按原来的规矩要审批（大额线只能调低，调高要服务方确认）")
    await org_route.refresh()
    snap = org_route.snap_for(eid)
    has_org = bool(snap and (snap.get("people") or snap.get("depts")))
    boss_uid = sorted((snap or {}).get("boss_uids") or [])
    if has_org and boss_uid and approval_rules.policy_on():
        exists = any(r.get("enabled") and r.get("action") == "assign" and set(r.get("approver_uids") or []) & set(boss_uid)
                     and (r.get("cond") or {}) == {"amount_min": round(amt, 2)} for r in governance.rules(eid))
        if not exists:
            params["rule"] = {"name": f"{_yuan(amt)} 以上老板批", "action": "assign", "approver_uids": [boss_uid[0]],
                              "cond": {"amount_min": round(amt, 2)}}
            lines.append(f"审批规则：新增「金额 ≥ {_yuan(amt)} → 直接交老板批」（不再经过中间的上级）")
    elif not has_org:
        lines.append("还没设组织架构：要审批的单子本来就都是老板批")
    if params["line"] is None and params["rule"] is None:
        return {"ok": True, "无需改动": f"{_yuan(amt)} 以上的单子现在已经要老板批了，不用改。"}
    return {"card": {"params": params, "title": f"{_yuan(amt)} 以上的单子要老板批", "lines": lines}}


async def execute(user: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    """确认接口在核过发起人 + 再验身之后调：每一样都调界面按钮背后的同一个接口函数（权限与界面一致）。"""
    from fastapi import HTTPException
    if not policy_on():
        raise HTTPException(status_code=400, detail=MSG["off"])
    kind = str(params.get("rule_kind") or "")
    boss = str(user.get("role") or "") == "boss"
    eid = int(user["enterprise_id"])
    uid = int(user["user_id"]) if user.get("user_id") is not None else None
    if kind != "quota" and not boss:
        raise HTTPException(status_code=403, detail=MSG["boss_only"])
    res: dict[str, Any]
    if kind == "quota":
        if params.get("user_id") is not None:
            from poc_pharma import grant_api
            res = await grant_api.grants_set_quota(grant_api.GrantQuotaBody(
                user_id=int(params["user_id"]), item=str(params["item"]), limit=params.get("limit")), user)
        else:
            if not boss:
                raise HTTPException(status_code=403, detail=MSG["boss_only"])
            from poc_pharma import quota_api
            res = await quota_api.quota_set_role(quota_api.QuotaRoleBody(
                role=str(params["role"]), item=str(params["item"]), limit=params.get("limit")), user)
    elif kind in ("route_mode", "step_timeout", "autopass"):
        from poc_pharma import org_api
        fields = {k: params[k] for k in ("route_mode", "step_timeout_h", "self_quota_autopass") if k in params}
        res = await org_api.org_settings_set(org_api.OrgSettingsBody(**fields), user)
    elif kind == "company_rule":
        bv = _bizview()
        if bv is None or not hasattr(bv, "add_company_rule"):
            raise HTTPException(status_code=503, detail=MSG["no_bizview"])
        prefer = str(params.get("source") or "")
        # 与 C1 / C2 对齐的形状：{"type": "authority", "field", "prefer", "order", ...}
        rule = {"type": "authority", "field": str(params.get("field") or ""), "prefer": prefer,
                "order": [prefer] if prefer else [], "text": str(params.get("text") or ""), "origin": "chat"}
        try:
            rid = await bv.add_company_rule(eid, rule, by_uid=int(uid or 0))
        except Exception as exc:  # noqa: BLE001 - 规矩不合规（RuleError·人话）→ 400 照实说；别的照旧往上抛
            if type(exc).__name__ == "RuleError":
                raise HTTPException(status_code=400, detail=f"这条规矩立不起来：{exc}") from None
            raise
        _audit("org_company_rule_add", eid, key=str(rid), by_uid=uid)
        res = {"ok": True, "rule_id": rid}
    elif kind == "risk_line":
        from poc_pharma.shared import risk_line
        from poc_pharma.shared.governance import GovError
        try:
            res = {"ok": True, "risk_line": await risk_line.set_line(eid, params.get("line"), by_uid=uid)}
        except GovError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.message) from None
    elif kind == "approval_threshold":
        res = await _exec_threshold(eid, uid, params)
    else:
        raise HTTPException(status_code=400, detail=MSG["bad_kind"])
    _audit("org_rule_by_chat", eid, kind=kind, by_uid=uid)
    return res


async def _exec_threshold(eid: int, uid: int | None, params: dict[str, Any]) -> dict[str, Any]:
    from fastapi import HTTPException

    from poc_pharma.shared import approval_rules, governance, org_route, risk_line
    from poc_pharma.shared.governance import GovError
    out: dict[str, Any] = {"ok": True}
    try:
        if params.get("line") is not None:
            out["risk_line"] = await risk_line.set_line(eid, params["line"], by_uid=uid)
        if isinstance(params.get("rule"), dict):
            await org_route.refresh()
            rule = approval_rules.validate(params["rule"], org_route.snap_for(eid))
            out["rule_id"] = await governance.insert_rule(eid, rule, by_uid=uid)
            try:
                from poc_pharma.shared import approval_chain
                await approval_chain.reconcile(eid)
            except Exception:  # noqa: BLE001
                pass
    except GovError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from None
    return out


def _audit(event: str, eid: int, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, enterprise_id=eid, **kw)
    except Exception:  # noqa: BLE001
        pass


__all__ = ["KINDS", "MSG", "execute", "policy_on", "propose"]
