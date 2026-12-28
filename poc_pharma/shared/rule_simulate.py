"""规则试算：改权限 / 额度 / 审批设置之前，用过去 30 天的单子只读模拟一遍，看「哪些单会变、怎么变」。

**不改判定本身**：算路、额度、能力全部调现成的纯判定函数——`org_route.plan`（审批链）/ `quota_policy.detail`（额度）/
`capability_policy.decide_for` + `rbac.ROLE_TOOLS`（能力）。试算的做法是把「提议的改动」叠到这几份进程内缓存的**副本**上：
在一个同步块里（中间没有 await·asyncio 单线程 → 别的请求看不到）把这家企业的缓存条目换成副本、算完立刻换回（try/finally）。
判定函数一行不改，算出来的就是改完以后真实会走的路。

能试的改动（`changes` 列表·每项一个字典）：
- `{"kind": "quota", "subject": "role:sales" | "user:12", "item": "deal_amount", "limit": 5000 | None}`（None = 删掉这一项）
- `{"kind": "capability", "subject": "role:sales" | "user:12", "group": "quote", "allowed": True | False | None}`
- `{"kind": "org_setting", "key": "route_mode" | "self_quota_autopass", "value": "stepwise" | "direct" | True | False}`
- `{"kind": "approval_rule", "op": "add", "rule": {条件 / 动作 / 审批人}}` 或 `{"kind": "approval_rule", "op":
  "disable", "rule_id": 3}`（审批规则积木先试后用——规则按每张单建单时的事实套，事实只读算一次·受管制品类的单不看规则）

用来试的数据（只读）：
- 近 30 天的审批单（`approval_requests`·不含标了测试的）→ 每张按「现在」与「改完」各算一遍审批链，列出终审人 / 经手人变了的；
  `self_quota_autopass` 打开时再看哪些单的金额在发起人额度内（只有大额金额线那类单会自动通过·其它照旧要批）；
- 近 30 天员工用过 / 被拦过的功能（审计里的 `tool_used`（老板开了「员工活跃度记录」才有）与 `rbac_denied`）→ 改完会被拦 / 会放开的。
数据不全如实写进 notes（例如没开活跃度记录 = 「改完会被拦」那部分算不出来）。
不输出单据正文（task_text 里可能有产品与价格），只输出编号、类型、金额、审批人；文字字段过 rx_scrub。
"""
from __future__ import annotations

import copy
from collections import Counter
from typing import Any

WINDOW_DAYS = 30
MAX_ITEMS = 200
KINDS = ("quota", "capability", "org_setting", "approval_rule")
ORG_KEYS = ("route_mode", "self_quota_autopass")
MSG: dict[str, str] = {
    "bad_change": "试算的改动看不懂，请重新选",
    "too_many": "一次最多试 20 项改动",
    "no_enterprise": "没有企业信息",
    "no_activity": "没开「员工活跃度记录」：只算得出「被拦过、改完会放开」的；「用过、改完会被拦」的算不出来。",
    "no_org": "这家企业还没设组织架构：审批一律只老板批，改额度 / 审批设置不会改变谁来批。",
    "autopass_note": "「额度内免审批」只放行大额金额线那一类单；带返点、特批等字样的单照旧要批。",
    "rule_note": "审批规则按每张单建单时的金额、类别、部门、类型来套；涉及受管制品类、删除账户、对外发布、价格红线的单不受规则影响。",
    "boss": "老板",
}
AGENT_LABEL: dict[str, str] = {
    "sales": "销售", "client": "客户管家", "cockpit": "经营", "orchestrator": "中控", "secretary": "秘书",
    "price_page": "价格页改价", "account": "删除账户", "content_pub": "对外发布", "concierge": "对外客服",
}


class SimError(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message, self.status = message, status


def _subject(s: Any) -> tuple[str, str]:
    s = str(s or "")
    kind, _, val = s.partition(":")
    if kind not in ("role", "user") or not val:
        raise SimError(MSG["bad_change"])
    if kind == "user" and not val.isdigit():
        raise SimError(MSG["bad_change"])
    return kind, val


def validate(changes: Any) -> list[dict[str, Any]]:
    from poc_pharma.shared import capability_policy, quota_items
    if not isinstance(changes, list) or not changes:
        raise SimError(MSG["bad_change"])
    if len(changes) > 20:
        raise SimError(MSG["too_many"])
    out: list[dict[str, Any]] = []
    for c in changes:
        if not isinstance(c, dict) or c.get("kind") not in KINDS:
            raise SimError(MSG["bad_change"])
        k = c["kind"]
        if k == "quota":
            _subject(c.get("subject"))
            if c.get("item") not in quota_items.WIRED:
                raise SimError(MSG["bad_change"])
            lim = c.get("limit")
            if lim is not None:
                try:
                    lim = float(lim)
                except (TypeError, ValueError):
                    raise SimError(MSG["bad_change"]) from None
                if lim < 0:
                    raise SimError(MSG["bad_change"])
            out.append({"kind": k, "subject": str(c["subject"]), "item": c["item"], "limit": lim})
        elif k == "capability":
            _subject(c.get("subject"))
            if c.get("group") not in capability_policy.GROUPS:
                raise SimError(MSG["bad_change"])
            a = c.get("allowed")
            if a is not None and not isinstance(a, bool):
                raise SimError(MSG["bad_change"])
            out.append({"kind": k, "subject": str(c["subject"]), "group": c["group"], "allowed": a})
        elif k == "approval_rule":
            op = c.get("op")
            if op == "add" and isinstance(c.get("rule"), dict):
                out.append({"kind": k, "op": "add", "rule": dict(c["rule"])})
            elif op == "disable" and isinstance(c.get("rule_id"), int) and not isinstance(c.get("rule_id"), bool):
                out.append({"kind": k, "op": "disable", "rule_id": int(c["rule_id"])})
            else:
                raise SimError(MSG["bad_change"])
        else:
            if c.get("key") not in ORG_KEYS:
                raise SimError(MSG["bad_change"])
            v = c.get("value")
            if c["key"] == "route_mode" and v not in ("stepwise", "direct"):
                raise SimError(MSG["bad_change"])
            if c["key"] == "self_quota_autopass" and not isinstance(v, bool):
                raise SimError(MSG["bad_change"])
            out.append({"kind": k, "key": c["key"], "value": v})
    return out


# ── 读数据（只读）──────────────────────────────────────────────────────────────────────────

async def load(eid: int, *, days: int = WINDOW_DAYS, need_facts: bool = False) -> dict[str, Any]:
    from poc_pharma.db import db_client
    from poc_pharma.shared import capability_policy, org_route, tenant
    await org_route.refresh()
    try:
        await capability_policy.maybe_refresh()
    except Exception:  # noqa: BLE001
        pass
    multi = tenant.is_multi_tenant_sync()
    async with db_client.get_connection() as conn:
        users = [dict(r) for r in await conn.fetch(
            "SELECT user_id, name, role, status, feishu_open_id FROM app_users WHERE enterprise_id=$1", int(eid))]
        ent_sql = "enterprise_id = $2" if multi else "(enterprise_id = $2 OR enterprise_id IS NULL)"
        approvals = [dict(r) for r in await conn.fetch(
            "SELECT ticket_id, agent, reason, status, requester_uid, route_mode, measure, created_at FROM approval_requests"
            f" WHERE created_at > now() - make_interval(days => $1) AND {ent_sql} AND COALESCE(is_test, FALSE) = FALSE"
            " ORDER BY created_at DESC LIMIT 2000", int(days), int(eid))]
        ops = [str(u["feishu_open_id"]) for u in users if u.get("feishu_open_id")] + [f"web:{u['user_id']}" for u in users]
        events = [dict(r) for r in await conn.fetch(
            "SELECT event, fields->>'operator' AS op, fields->>'tool' AS tool, count(*) AS n FROM audit_log"
            " WHERE ts > now() - make_interval(days => $1) AND event = ANY($2::text[]) AND fields->>'operator' = ANY($3::text[])"
            " GROUP BY 1, 2, 3", int(days), ["tool_used", "rbac_denied"], ops)] if ops else []
    try:
        from poc_pharma.shared import employee_monitor
        activity_on = bool(employee_monitor._activity_enabled())
    except Exception:  # noqa: BLE001
        activity_on = False
    if need_facts:
        await _attach_facts(int(eid), approvals)
    return {"eid": int(eid), "users": users, "approvals": approvals, "events": events, "activity_on": activity_on,
            "days": int(days)}


async def _attach_facts(eid: int, approvals: list[dict[str, Any]]) -> None:
    """C6-4：给每张历史单算一份「建单事实」（金额 / 单子类型 / 客户与产品类别 / 涉不涉及受管制品）放在 `_facts`——只在内存里、
    不输出；原话只读一次（不进结果）。受管制品名单读不到 → 每张都当涉及（不看规则·从严）。"""
    from poc_pharma.shared import approval_rules, compute_guard
    from poc_pharma.shared.org_policy import measure_of
    names = await compute_guard.restricted_names()
    texts = await _task_texts(eid, [int(r["ticket_id"]) for r in approvals])
    idx = await approval_rules.class_index(eid)
    for r in approvals:
        task = texts.get(int(r["ticket_id"]), str(r.get("task_text") or ""))
        f = approval_rules.sync_facts(str(r.get("agent") or ""), task, str(r.get("reason") or ""), measure_of(r))
        if compute_guard.rx_hit(task, names):
            f["restricted"] = True
        if not f["restricted"]:
            f["cust"], f["prod"] = approval_rules.classes_from_index(idx, task)
        r["_facts"] = f


async def _task_texts(eid: int, ids: list[int]) -> dict[int, str]:
    if not ids:
        return {}
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            rows = await conn.fetch("SELECT ticket_id, task_text FROM approval_requests WHERE ticket_id = ANY($1::int[])",
                                    ids)
        return {int(x["ticket_id"]): str(x["task_text"] or "") for x in rows}
    except Exception:  # noqa: BLE001
        return {}


# ── 影子缓存（同步块里换上 → 算 → 换回）──────────────────────────────────────────────────────

class _Shadow:
    """把提议的改动叠到这家企业缓存条目的副本上。只在 with 块里生效；块里绝不能 await。"""

    def __init__(self, eid: int, changes: list[dict[str, Any]], users: list[dict[str, Any]]) -> None:
        self.eid, self.changes, self.users = int(eid), changes, users
        self._saved: list[tuple[dict[Any, Any], Any, Any]] = []

    def _swap(self, d: dict[Any, Any], key: Any, val: Any) -> None:
        self._saved.append((d, key, d.get(key, _MISSING)))
        d[key] = val

    def __enter__(self) -> _Shadow:
        from poc_pharma.shared import capability_policy as cp
        from poc_pharma.shared import org
        from poc_pharma.shared import quota_policy as qp
        e = self.eid
        qc = dict(qp._CACHE.get(e) or {})
        cc = dict(cp._CACHE.get(e) or {})
        snap = org._CACHE.get(e)
        snap2 = None
        if snap is not None:
            snap2 = dict(snap)
            snap2["settings"] = dict(snap.get("settings") or {})
            snap2["eid"] = e
        for c in self.changes:
            if c["kind"] == "quota":
                kind, val = _subject(c["subject"])
                key = (kind, val, c["item"])
                if c["limit"] is None:
                    qc.pop(key, None)
                else:
                    qc[key] = (float(c["limit"]), None)
            elif c["kind"] == "capability":
                kind, val = _subject(c["subject"])
                key = (kind, val, c["group"])
                if c["allowed"] is None:
                    cc.pop(key, None)
                else:
                    cc[key] = bool(c["allowed"])
            elif c["kind"] == "org_setting" and snap2 is not None:
                snap2["settings"][c["key"]] = c["value"]
        rule_changes = [c for c in self.changes if c["kind"] == "approval_rule"]
        if rule_changes:
            from poc_pharma.shared import governance
            rules = [dict(r) for r in (governance._S["rules"].get(e) or [])]
            for i, c in enumerate(rule_changes):
                if c["op"] == "add":
                    rules.append({**c["rule"], "rule_id": -(i + 1), "enterprise_id": e, "enabled": True})
                else:
                    rules = [{**r, "enabled": False} if int(r["rule_id"]) == c["rule_id"] else r for r in rules]
            self._swap(governance._S["rules"], e, rules)
        self._swap(qp._CACHE, e, qc)
        self._swap(cp._CACHE, e, cc)
        if snap2 is not None:
            self._swap(org._CACHE, e, snap2)
        for u in self.users:                     # 额度要认得这家企业的人（原来没设过额度的企业缓存里没有他们）
            uid = int(u["user_id"])
            if uid not in qp._USERS:
                self._swap(qp._USERS, uid, {"eid": e, "role": str(u.get("role") or ""),
                                            "status": str(u.get("status") or "active")})
        return self

    def __exit__(self, *a: Any) -> None:
        for d, key, old in reversed(self._saved):
            if old is _MISSING:
                d.pop(key, None)
            else:
                d[key] = old
        self._saved.clear()


_MISSING = object()


def _allowed(eid: int, uid: int, role: str, tool: str) -> bool:
    from poc_pharma.shared import capability_policy, rbac
    if role == "boss":
        return True
    v = capability_policy.decide_for(eid, uid, role, tool)
    if v is not None:
        return bool(v)
    base = rbac.ROLE_TOOLS.get(role, rbac.ROLE_TOOLS["default"])
    return base == rbac._ALL or tool in base


def _route(eid: int, row: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.shared import org_route
    snap = org_route.snap_for(eid)
    m = org_route.measure_of(row)
    uid = row.get("requester_uid")
    p = org_route.plan(snap, requester_uid=int(uid) if uid is not None else None, agent=str(row.get("agent") or ""),
                       measure=m, facts=row.get("_facts"))
    if p is None:
        return {"route": "legacy", "approvers": [None]}
    return {"route": p["route"], "approvers": [s["approver_uid"] for s in p["steps"]]}


def _autopass(eid: int, row: dict[str, Any]) -> bool:
    from poc_pharma.shared import org_route
    from poc_pharma.shared import quota_policy as qp
    from poc_pharma.shared.quota_gate import AUTOPASS_ITEM
    snap = org_route.snap_for(eid)
    if not snap or not bool((snap.get("settings") or {}).get("self_quota_autopass")):
        return False
    m = org_route.measure_of(row) or {}
    uid = row.get("requester_uid")
    if m.get("item") != AUTOPASS_ITEM or uid is None:
        return False
    d = qp.detail(int(uid), AUTOPASS_ITEM, None, eid=eid)
    v = qp._num(m.get("value"))
    return bool(d) and d.get("source") != "boss" and v is not None and v <= float(d["limit"])


def _evaluate(data: dict[str, Any]) -> dict[str, Any]:
    """同步·零 IO：在当前（可能已被影子替换的）缓存下，把每张单 / 每个功能各算一遍。"""
    eid = data["eid"]
    roles = {int(u["user_id"]): str(u.get("role") or "") for u in data["users"]}
    appr = {int(r["ticket_id"]): {**_route(eid, r), "autopass": _autopass(eid, r)} for r in data["approvals"]}
    cap: dict[tuple[int, str], bool] = {}
    for uid, tool in _event_pairs(data):
        cap[(uid, tool)] = _allowed(eid, uid, roles.get(uid, ""), tool)
    return {"approvals": appr, "cap": cap}


def _event_pairs(data: dict[str, Any]) -> set[tuple[int, str]]:
    op_uid: dict[str, int] = {}
    for u in data["users"]:
        op_uid[f"web:{u['user_id']}"] = int(u["user_id"])
        if u.get("feishu_open_id"):
            op_uid[str(u["feishu_open_id"])] = int(u["user_id"])
    return {(op_uid[str(e["op"])], str(e["tool"])) for e in data["events"] if str(e.get("op")) in op_uid and e.get("tool")}


def compare(data: dict[str, Any], changes: list[dict[str, Any]]) -> dict[str, Any]:
    """现在 vs 改完（同步·零 IO·两次计算之间换上 / 换回影子缓存）。"""
    from poc_pharma.shared import capability_policy, org_route
    eid = data["eid"]
    with _Shadow(eid, [], data["users"]):
        before = _evaluate(data)
        snap_b = org_route.snap_for(eid)
        names = {**{int(u["user_id"]): str(u.get("name") or "") for u in data["users"]}}

        def nm(uid: int | None) -> str:
            if uid is None:
                return MSG["boss"]
            return org_route.name_of(snap_b, uid) if snap_b else (names.get(int(uid)) or "同事")
        name_of = {u: nm(u) for r in before["approvals"].values() for u in r["approvers"]}
    with _Shadow(eid, changes, data["users"]):
        after = _evaluate(data)
        snap_a = org_route.snap_for(eid)
        for r in after["approvals"].values():
            for u in r["approvers"]:
                if u not in name_of:
                    name_of[u] = org_route.name_of(snap_a, u) if snap_a else (names.get(int(u)) if u else MSG["boss"])
    rows = {int(r["ticket_id"]): r for r in data["approvals"]}
    changed: list[dict[str, Any]] = []
    for t, b in before["approvals"].items():
        a = after["approvals"][t]
        if b["approvers"] == a["approvers"] and b["autopass"] == a["autopass"]:
            continue
        r = rows[t]
        m = org_route.measure_of(r) or {}
        changed.append({
            "ticket_id": t, "at": _ts(r.get("created_at")), "agent": AGENT_LABEL.get(str(r.get("agent") or ""), "其它"),
            "item": str(m.get("item") or ""), "value": m.get("value"), "requester": names.get(int(r["requester_uid"]), "同事")
            if r.get("requester_uid") is not None else "同事",
            "before": [name_of.get(u, MSG["boss"]) for u in b["approvers"]],
            "after": [name_of.get(u, MSG["boss"]) for u in a["approvers"]],
            "before_final": name_of.get(b["approvers"][-1], MSG["boss"]),
            "after_final": name_of.get(a["approvers"][-1], MSG["boss"]),
            "autopass_before": b["autopass"], "autopass_after": a["autopass"],
        })
    counts = {(int(_uid_of(e, data)), str(e["tool"])): (str(e["event"]), int(e["n"] or 0))
              for e in data["events"] if _uid_of(e, data) is not None and e.get("tool")}
    blocked: Counter[tuple[int, str]] = Counter()
    opened: Counter[tuple[int, str]] = Counter()
    for key, was in before["cap"].items():
        now = after["cap"].get(key, was)
        group = capability_policy.group_of(key[1]) or ""
        n = counts.get(key, ("", 0))[1]
        if was and not now:
            blocked[(key[0], group)] += n
        elif not was and now:
            opened[(key[0], group)] += n

    def _cap_list(c: Counter[tuple[int, str]]) -> list[dict[str, Any]]:
        return [{"user": names.get(uid, "同事"), "group": capability_policy.GROUPS.get(g, (g,))[0], "times": n}
                for (uid, g), n in c.most_common(MAX_ITEMS)]
    notes: list[str] = []
    if not data["activity_on"]:
        notes.append(MSG["no_activity"])
    if not org_route.has_org(eid):
        notes.append(MSG["no_org"])
    if any(c["kind"] == "org_setting" and c["key"] == "self_quota_autopass" and c["value"] for c in changes):
        notes.append(MSG["autopass_note"])
    if any(c["kind"] == "approval_rule" for c in changes):
        notes.append(MSG["rule_note"])
    changed.sort(key=lambda x: -(x["at"] or 0))
    return {"window_days": data["days"], "approvals_total": len(before["approvals"]),
            "approvals_changed": changed[:MAX_ITEMS], "approvals_changed_n": len(changed),
            "final_changed_n": sum(1 for c in changed if c["before_final"] != c["after_final"]),
            "autopass_n": sum(1 for c in changed if c["autopass_after"] and not c["autopass_before"]),
            "tool_events": sum(int(e["n"] or 0) for e in data["events"]),
            "newly_blocked": _cap_list(blocked), "newly_allowed": _cap_list(opened), "notes": notes}


async def _check_rules(eid: int, ch: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """要试的新规则按正式保存时同一套校验（审批人得在组织里…）；校验不过 → 人话。"""
    from poc_pharma.shared import approval_rules, org_route
    from poc_pharma.shared.governance import GovError
    await org_route.refresh()
    snap = org_route.snap_for(eid)
    out = []
    for c in ch:
        if c["kind"] == "approval_rule" and c["op"] == "add":
            try:
                c = {**c, "rule": approval_rules.validate(c["rule"], snap)}
            except GovError as exc:
                raise SimError(exc.message) from None
        out.append(c)
    return out


def _uid_of(e: dict[str, Any], data: dict[str, Any]) -> int | None:
    op = str(e.get("op") or "")
    if op.startswith("web:") and op[4:].isdigit():
        return int(op[4:])
    for u in data["users"]:
        if u.get("feishu_open_id") and str(u["feishu_open_id"]) == op:
            return int(u["user_id"])
    return None


def _ts(v: Any) -> int | None:
    try:
        return int(v.timestamp()) if v is not None and hasattr(v, "timestamp") else None
    except (TypeError, ValueError, OSError):
        return None


async def simulate(eid: int, changes: Any, *, days: int = WINDOW_DAYS) -> dict[str, Any]:
    """入口：校验改动 → 读数据（只读）→ 比一比。不写任何东西。"""
    ch = validate(changes)
    need = any(c["kind"] == "approval_rule" for c in ch)
    if need:
        ch = await _check_rules(int(eid), ch)
    try:
        from poc_pharma.shared import approval_rules
        need = need or approval_rules.active(int(eid))
    except Exception:  # noqa: BLE001
        pass
    data = await load(int(eid), days=days, need_facts=need)
    out = compare(data, ch)
    out["changes"] = ch
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("rule_simulate", enterprise_id=int(eid), kinds=[c["kind"] for c in ch],
                     changed=out["approvals_changed_n"])
    except Exception:  # noqa: BLE001
        pass
    return copy.deepcopy(out)


__all__ = ["KINDS", "MSG", "SimError", "compare", "load", "simulate", "validate"]
