"""审批按上级逐级走· 的「落库 / 换人 / 通知」部分（设计稿第 6.1~6.6 节）。算路在 shared/org_route（纯函数）。

**单子状态不新增**：approval_requests.status 仍只有 PENDING / APPROVED / REJECTED / CONSUMED。中间那几级只写
approval_steps（同意并上送 = forwarded / 超时自动上送 = timeout_up / 改派 = reassigned），单子到终审批准才由
approval_gate.decide 变 APPROVED——之后的回执、自动续办、核销、放行窗、只执行一次**一行不改**。
所以「中间步同意」永远放行不了任何东西：consume_approved 只认 APPROVED。

纪律：
- 只在这家企业有组织数据、总闸开着时才有 chain 单；legacy 单这里一句 SQL 都不跑；
- 每次换审批人都跳 approval:rev:{企业} 版本戳（多端 5 秒内刷新）；
- 换到谁就通知谁：通知中心点名到人 + 他绑定所经的飞书机器人私信 / 企业微信私信（**不调任何通讯录接口**）；
  老板层照旧走 notify_oncall；发起人多收一句进度；
- 通知里的任务原文过价格红线文本侧（rx_scrub·非承重双保险）；
- 任何异常都不影响审批主链（换不了人 = 单子留在原处，老板随时能批）。

（代批）：当前这一级审批人（或老板层）的有效代批人也能处理——步骤上记 acting_uid=代批人、delegation_id；回执写「李伟（
代王总批）」；代批人额度不够 → 同意并上送（委托人那一级本来是终审时，追加老板层一步）；只老板批的单（legacy）由老板的
代批人在额度内终审时补记一条审批步（时间线与回执认得出是代批）。没有代批数据 → 与原来逐字节相同。
"""
from __future__ import annotations

import json
import os
from typing import Any

from poc_pharma.shared import org_route

# ── SQL（集中在这里：测试的内存替身按这些常量认语句）──────────────────────────────────────────
STEP_COLS = ("ticket_id", "step_no", "approver_uid", "acting_uid", "delegation_id", "power", "decision", "comment",
             "started_at", "reminded_at", "decided_at")
SQL_ROUTE_SET = ("UPDATE approval_requests SET route_mode='chain', assignee_uid=$2, measure=$3::jsonb "
                 "WHERE ticket_id=$1")
SQL_STEP_INSERT = ("INSERT INTO approval_steps(ticket_id, step_no, approver_uid, power, decision, started_at) "
                   "VALUES($1,$2,$3,$4::jsonb,'pending',$5)")
SQL_STEPS_OF = f"SELECT {', '.join(STEP_COLS)} FROM approval_steps WHERE ticket_id=$1 ORDER BY step_no"
SQL_STEPS_MANY = (f"SELECT {', '.join(STEP_COLS)} FROM approval_steps WHERE ticket_id = ANY($1::int[]) "
                  "ORDER BY ticket_id, step_no")
SQL_LOCK_TICKET = "SELECT * FROM approval_requests WHERE ticket_id=$1 FOR UPDATE"
SQL_STEP_DECIDE = ("UPDATE approval_steps SET decision=$3, acting_uid=$4, comment=$5, decided_at=now() "
                   "WHERE ticket_id=$1 AND step_no=$2 AND decision='pending'")
SQL_STEP_START = "UPDATE approval_steps SET started_at=now(), reminded_at=NULL WHERE ticket_id=$1 AND step_no=$2"
SQL_STEP_DROP = "DELETE FROM approval_steps WHERE ticket_id=$1 AND step_no = ANY($2::int[]) AND decision='pending'"
SQL_ASSIGN = "UPDATE approval_requests SET assignee_uid=$2 WHERE ticket_id=$1 AND status='PENDING'"
SQL_FINAL_CUR = ("UPDATE approval_steps SET decision=$2, acting_uid=$3, comment=$4, decided_at=now() "
                 "WHERE ticket_id=$1 AND decision='pending' AND step_no = "
                 "(SELECT min(step_no) FROM approval_steps WHERE ticket_id=$1 AND decision='pending')")
SQL_FINAL_REST = "UPDATE approval_steps SET decision='skipped', decided_at=now() WHERE ticket_id=$1 AND decision='pending'"
SQL_STEP_REMINDED = "UPDATE approval_steps SET reminded_at=now() WHERE ticket_id=$1 AND step_no=$2"
# 代批：同一句再多记 delegation_id（只在代批人点的时候用·其它路径 SQL 逐字不变）
SQL_STEP_DECIDE_DELEG = ("UPDATE approval_steps SET decision=$3, acting_uid=$4, comment=$5, delegation_id=$6, "
                         "decided_at=now() WHERE ticket_id=$1 AND step_no=$2 AND decision='pending'")
SQL_FINAL_CUR_DELEG = ("UPDATE approval_steps SET decision=$2, acting_uid=$3, comment=$4, delegation_id=$5, "
                       "decided_at=now() WHERE ticket_id=$1 AND decision='pending' AND step_no = "
                       "(SELECT min(step_no) FROM approval_steps WHERE ticket_id=$1 AND decision='pending')")
SQL_LEGACY_DELEG_STEP = ("INSERT INTO approval_steps(ticket_id, step_no, approver_uid, acting_uid, delegation_id, "
                         "decision, comment, started_at, decided_at) VALUES($1,1,NULL,$2,$3,$4,$5,now(),now()) "
                         "ON CONFLICT (ticket_id, step_no) DO NOTHING")
SQL_DECIDED_STEP = ("SELECT s.acting_uid, u.role FROM approval_steps s LEFT JOIN app_users u ON u.user_id = s.acting_uid "
                    "WHERE s.ticket_id=$1 AND s.decision IN ('approved', 'rejected') ORDER BY s.step_no DESC LIMIT 1")
SQL_PENDING_FOR = ("SELECT ticket_id FROM approval_requests WHERE status='PENDING' AND route_mode='chain' "
                   "AND assignee_uid=$1 AND NOT COALESCE(is_test, FALSE) ORDER BY ticket_id LIMIT 50")
SQL_PENDING_CHAIN = ("SELECT * FROM approval_requests WHERE status='PENDING' AND route_mode='chain' "
                     "AND NOT COALESCE(is_test, FALSE)")
# 一趟最多 500 张，按企业轮流取（每家先取最早的那几张·ORDER BY 企业内序号）——原来全局按单号取前 500 张，
# 单子多的企业会把别家挤出这一趟（老单永远排在前面）。
SQL_DUE_STEPS = (
    "SELECT q.ticket_id, q.enterprise_id, q.step_no, q.approver_uid, q.age_s, q.since_remind_s FROM ("
    "SELECT r.ticket_id, r.enterprise_id, s.step_no, s.approver_uid, "
    "EXTRACT(EPOCH FROM (now() - COALESCE(s.started_at, r.created_at))) AS age_s, "
    "CASE WHEN s.reminded_at IS NULL THEN NULL ELSE EXTRACT(EPOCH FROM (now() - s.reminded_at)) END AS since_remind_s, "
    "ROW_NUMBER() OVER (PARTITION BY r.enterprise_id ORDER BY r.ticket_id) AS rn "
    "FROM approval_requests r JOIN approval_steps s ON s.ticket_id = r.ticket_id AND s.decision = 'pending' "
    "AND s.step_no = (SELECT min(x.step_no) FROM approval_steps x WHERE x.ticket_id = r.ticket_id "
    "AND x.decision = 'pending') "
    "WHERE r.status = 'PENDING' AND r.route_mode = 'chain' AND r.assignee_uid IS NOT NULL "
    "AND NOT COALESCE(r.is_test, FALSE)) q ORDER BY q.rn, q.ticket_id LIMIT 500")
SQL_TIMEOUT_OF = "SELECT step_timeout_h FROM org_settings WHERE enterprise_id=$1"
SQL_USERS_BY_ID = ("SELECT user_id, name, role, status, enterprise_id, feishu_open_id, wecom_userid, account "
                   "FROM app_users WHERE user_id = ANY($1::bigint[])")
SQL_UID_BY_IDENTITY = ("SELECT user_id FROM app_users WHERE (feishu_open_id=$1 AND $1<>'') "
                       "OR (wecom_userid=$2 AND $2<>'') ORDER BY user_id LIMIT 1")
LIST_COLS = ("ticket_id, chat_id, agent, task_text, reason, status, requester, decided_by, comment, created_at, "
             "decided_at, reminded_at, enterprise_id, route_mode, assignee_uid, requester_uid, measure")

# 给人看的话（中文原文·前端按英 / 马词典翻译·锁 test_approval_chain_1112）
MSG: dict[str, str] = {
    "not_yours": "这张审批单现在不归你审批（上级只能批轮到自己的那一张）",
    "stale_step": "这一步已经有人处理了，请刷新后再看",
    "self": "自己发起的单不能自己批",
    "boss_forward": "老板直接批准或驳回即可",
    "no_ticket": "不存在或已被处理",
}
_NOTIFY_FROM = "orchestrator"


class ChainError(Exception):
    def __init__(self, key: str, status: int = 400) -> None:
        super().__init__(MSG.get(key, key))
        self.key = key
        self.status = status
        self.message = MSG.get(key, key)


def _gate() -> Any:
    from poc_pharma.shared import approval_gate
    return approval_gate


def _log(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass


def _jsonb(v: Any) -> str | None:
    return None if v is None else json.dumps(v, ensure_ascii=False, default=str)


def _row(r: Any) -> dict[str, Any]:
    """一行审批单 / 审批步：jsonb 列（measure / payload / power）解析成字典（真库读回的是 JSON 文字）。"""
    from poc_pharma.shared.org_policy import jsonb_dict
    d = dict(r)
    for k in ("power", "measure", "payload"):
        if d.get(k) is not None and not isinstance(d[k], dict):
            d[k] = jsonb_dict(d[k])
    return d


# ── 建单 ─────────────────────────────────────────────────────────────────────────────────
async def resolve_requester(uid: int | None, operator: str) -> int | None:
    """发起人账号：网页身份优先；只有飞书 open_id / 企业微信成员号的 → 按绑定关系认回账号（只读本地账号表·不调通讯录）。"""
    if uid:
        return int(uid)
    op = str(operator or "").strip()
    oid = op if op.startswith("ou_") else ""
    wid = op[len("wecom:"):] if op.startswith("wecom:") else ""
    if not (oid or wid) or os.getenv("APPROVAL_GATE", "1") == "0":
        return None
    try:
        async with _gate().get_connection() as conn:
            v = await conn.fetchval(SQL_UID_BY_IDENTITY, oid, wid)
        return int(v) if v else None
    except Exception:  # noqa: BLE001
        return None


async def plan_for(eid: int | None, uid: int | None, operator: str, agent: str,
                   measure: dict[str, Any] | None, *, task: str = "", reason: str = "") -> dict[str, Any] | None:
    """submit 建单时调：这张单要不要按上级走、链路是什么。None = legacy（与原来一样只老板批）。绝不抛。这家企业有生效的审批规
    则时，先算这张单的事实（金额 / 客户类别 / 产品类别 / 单子类型 / 涉不涉及受管制品）交给算路；没有生效的规则 →
    facts=None，一句库都不多读、链路与原来一字不差。"""
    try:
        if org_route.never_delegate(agent, measure):
            return None
        await org_route.refresh()
        snap = org_route.snap_for(eid)
        if not snap or not (snap.get("people") or snap.get("depts")):
            return None
        ruid = await resolve_requester(uid, operator)
        facts = await _rule_facts(eid, agent, task, reason, measure)
        p = org_route.plan(snap, requester_uid=ruid, agent=agent, measure=measure, facts=facts)
        if p is not None:
            p["requester_uid"] = ruid
        return p
    except Exception as exc:  # noqa: BLE001
        print(f"[approval-chain] 算审批链失败(按只老板批): {type(exc).__name__}")
        return None


async def _rule_facts(eid: int | None, agent: str, task: str, reason: str,
                      measure: dict[str, Any] | None) -> dict[str, Any] | None:
    try:
        from poc_pharma.shared import approval_rules
        if not approval_rules.active(eid):
            return None
        return await approval_rules.facts_for(eid, agent=agent, task=task, reason=reason, measure=measure)
    except Exception:  # noqa: BLE001 - 算不出事实 = 不看规则（原来的路）
        return None


async def write_route(conn: Any, ticket: int, route: dict[str, Any], measure: dict[str, Any] | None) -> None:
    """把审批链写进库（与建单同一个连接·一个事务：要么整条链写好，要么单子保持只老板批）。"""
    steps = route["steps"]
    async with conn.transaction():
        for i, s in enumerate(steps, start=1):
            await conn.execute(SQL_STEP_INSERT, int(ticket), i, s["approver_uid"], _jsonb(s.get("power")),
                               _now() if i == 1 else None)
        await conn.execute(SQL_ROUTE_SET, int(ticket), steps[0]["approver_uid"], _jsonb(measure))


def _now() -> Any:
    from datetime import UTC, datetime
    return datetime.now(UTC)


async def after_submit(row: dict[str, Any], route: dict[str, Any]) -> None:
    """新建的 chain 单：通知第一级（老板层的由 submit 照旧 notify_oncall）、知会中间上级（直达模式）、告诉发起人进度。"""
    try:
        snap = org_route.snap_for(row.get("enterprise_id"))
        first = route["steps"][0]["approver_uid"]
        if first is not None:
            await notify_assignee(row, int(first))
        for u in route.get("fyi") or []:
            text_f = (f"审批单 #{int(row['ticket_id'])}（{_label(row)}）已直接交给{org_route.name_of(snap, first)}审批，"
                      f"这里只告诉你一声，不用你处理。\n内容：{str(row.get('task_text') or '')[:120]}")
            lang_f = _notify_lang(row)
            if lang_f in ("en", "ms"):   # 给审批人的通知按这张单的语种（中文一字不变）
                from poc_pharma.shared import approval_lang
                text_f = approval_lang.fyi(int(row["ticket_id"]), _label(row), org_route.name_of(snap, first),
                                           row.get("task_text"), lang_f)
            await _notify_uid(row, int(u), await _scrub_as(text_f, lang_f))
        await tell_requester(row, f"审批单 #{int(row['ticket_id'])} 已交给{org_route.name_of(snap, first)}审批"
                                  + ("（逐级审批，最后由老板终审）。" if route.get("route") == "stepwise" else "。"),
                             local={"key": "routed", "t": int(row["ticket_id"]), "first": org_route.name_of(snap, first),
                                    "first_boss": first is None, "stepwise": route.get("route") == "stepwise"})
        _log("approval_chain_routed", ticket=int(row["ticket_id"]), steps=len(route["steps"]),
             route=route.get("route"), enterprise_id=row.get("enterprise_id"))
    except Exception as exc:  # noqa: BLE001
        print(f"[approval-chain] 建单通知失败(忽略): {type(exc).__name__}")


# ── 读 ───────────────────────────────────────────────────────────────────────────────────
async def load_steps(ticket: int) -> list[dict[str, Any]]:
    async with _gate().get_connection() as conn:
        rows = await conn.fetch(SQL_STEPS_OF, int(ticket))
    return [_row(r) for r in rows]


async def steps_for(tickets: list[int]) -> dict[int, list[dict[str, Any]]]:
    ids = sorted({int(t) for t in tickets if t})
    if not ids:
        return {}
    async with _gate().get_connection() as conn:
        rows = await conn.fetch(SQL_STEPS_MANY, ids)
    out: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        d = _row(r)
        out.setdefault(int(d["ticket_id"]), []).append(d)
    return out


async def users_by_id(uids: set[int]) -> dict[int, dict[str, Any]]:
    ids = sorted({int(u) for u in uids if u is not None})
    if not ids:
        return {}
    async with _gate().get_connection() as conn:
        rows = await conn.fetch(SQL_USERS_BY_ID, ids)
    return {int(r["user_id"]): dict(r) for r in rows}


async def requester_uids(row: dict[str, Any]) -> set[int]:
    """单子发起人对应的账号（网页账号 + 只记了飞书 / 企业微信身份时按绑定认回）——「自己不能批自己」用。"""
    out: set[int] = set()
    u = _gate().requester_uid_of(row)
    if u:
        out.add(int(u))
    r2 = await resolve_requester(None, str(row.get("requester") or ""))
    if r2:
        out.add(int(r2))
    return out


def step_view(snap: dict[str, Any] | None, s: dict[str, Any], names: dict[int, str]) -> dict[str, Any]:
    """给界面的一级：谁（老板层显示「老板」）、结果、实际点按钮的人、时间；不带任何账号（手机 / 邮箱）。"""
    def nm(u: Any) -> str:
        if u is None:
            return ""
        return names.get(int(u)) or org_route.name_of(snap, int(u))
    ap = s.get("approver_uid")
    out = {"step": int(s["step_no"]), "approver": "老板" if ap is None else nm(ap), "boss_layer": ap is None,
           "decision": str(s.get("decision") or "pending"), "acting": nm(s.get("acting_uid")),
           "comment": str(s.get("comment") or ""), "started_at": _iso(s.get("started_at")),
           "decided_at": _iso(s.get("decided_at"))}
    if s.get("delegation_id") is not None:   # 代批人点的（只在有代批时多这一个键）
        out["delegated"] = True
    if s.get("power") is not None:            # C6-4 / C6-6：规则加的步（只在有规则标记时多这两个键）
        try:
            from poc_pharma.shared import approval_rules
            k = approval_rules.step_kind(s)
        except Exception:  # noqa: BLE001
            k = None
        if k:
            out["rule_kind"], out["rule_name"] = k
    return out


def _iso(v: Any) -> str:
    try:
        return v.isoformat() if v else ""
    except Exception:  # noqa: BLE001
        return str(v or "")


# ── 中间级「同意并上送」/ 超时自动上送（同一段核心）──────────────────────────────────────────
async def advance(ticket: int, *, eid: int | None, uid: int | None, step: int | None, comment: str = "",
                  decision: str = "forwarded", acting_uid: int | None = None, delegation_id: int | None = None,
                  boss_if_last: bool = False) -> dict[str, Any]:
    """当前这一级过了（forwarded=审批人同意并上送 / timeout_up=超时自动上送），交给下一级。

    锁住单子那一行再判（与老板越级批的 UPDATE 互斥）：单子还在待批、是 chain、当前这一级就是 step 且审批人是 uid
    （timeout_up 时 uid=None 不核人）→ 这一步记结果、下一步开始、assignee 换人。撞上已经处理的 → ChainError。
    返回 {"row", "next_uid", "boss_layer"}。"""
    ag = _gate()
    multi = False
    try:
        from poc_pharma.shared import tenant
        multi = await tenant.is_multi_tenant()
    except Exception:  # noqa: BLE001
        multi = False
    async with ag.get_connection() as conn:
        async with conn.transaction():
            row0 = await conn.fetchrow(SQL_LOCK_TICKET, int(ticket))
            if row0 is None:
                raise ChainError("no_ticket", 404)
            row = _row(row0)
            if multi and (eid is None or row.get("enterprise_id") is None or int(row["enterprise_id"]) != int(eid)):
                raise ChainError("no_ticket", 404)
            if str(row.get("status") or "") != "PENDING" or str(row.get("route_mode") or "") != "chain":
                raise ChainError("stale_step", 409)
            steps = [_row(s) for s in await conn.fetch(SQL_STEPS_OF, int(ticket))]
            cur = org_route.current(steps)
            if cur is None or (step is not None and int(cur["step_no"]) != int(step)):
                raise ChainError("stale_step", 409)
            if uid is not None and (cur.get("approver_uid") is None or int(cur["approver_uid"]) != int(uid)
                                    or row.get("assignee_uid") is None or int(row["assignee_uid"]) != int(uid)):
                raise ChainError("not_yours", 403)
            later = [s for s in steps if str(s.get("decision") or "") == "pending"
                     and int(s["step_no"]) > int(cur["step_no"])]
            if not later and boss_if_last and cur.get("approver_uid") is not None:
                # 代批：委托人那一级本来是终审、代批人额度不够 → 照常往上送：追加老板层一步（与改派重算同口径）
                base = max(int(s["step_no"]) for s in steps)
                await conn.execute(SQL_STEP_INSERT, int(ticket), base + 1, None, None, None)
                later = [{"step_no": base + 1, "approver_uid": None, "decision": "pending"}]
            if not later:
                raise ChainError("stale_step", 409)        # 老板层永远在最后：走到这里说明数据坏了，宁可不动
            nxt = min(later, key=lambda s: int(s["step_no"]))
            if acting_uid is not None:
                await conn.execute(SQL_STEP_DECIDE_DELEG, int(ticket), int(cur["step_no"]), decision, int(acting_uid),
                                   str(comment or "")[:500], delegation_id)
            else:
                await conn.execute(SQL_STEP_DECIDE, int(ticket), int(cur["step_no"]), decision, uid,
                                   str(comment or "")[:500])
            await conn.execute(SQL_STEP_START, int(ticket), int(nxt["step_no"]))
            await conn.execute(SQL_ASSIGN, int(ticket), nxt.get("approver_uid"))
    row["assignee_uid"] = nxt.get("approver_uid")
    await ag._bump_rev(row.get("enterprise_id"))
    extra = {"acting_uid": int(acting_uid), "delegation_id": delegation_id} if acting_uid is not None else {}
    _log("approval_step_" + ("timeout" if decision == "timeout_up" else "forwarded"), ticket=int(ticket),
         step=int(cur["step_no"]), by_uid=uid, enterprise_id=row.get("enterprise_id"), **extra)
    snap = org_route.snap_for(row.get("enterprise_id"))
    prev = org_route.name_of(snap, cur.get("approver_uid"))
    prev_l = {"prev": prev, "prev_step": int(cur["step_no"]), "acting": ""}   # E9-2：英 / 马进度句要的结构（中文不用）
    if acting_uid is not None:   # 「李伟（代王总）已同意」
        prev_l["acting"] = org_route.name_of(snap, int(acting_uid))
        prev = f"{org_route.name_of(snap, int(acting_uid))}（代{prev}）"
    nxt_uid = nxt.get("approver_uid")
    nxt_name = org_route.name_of(snap, nxt_uid)
    nxt_l = {"next": nxt_name, "next_step": int(nxt["step_no"]), "next_boss": nxt_uid is None}
    try:
        if nxt_uid is None:
            await notify_boss_layer(row, prev, timeout=decision == "timeout_up")
        else:
            await notify_assignee(row, int(nxt_uid), prev=prev, timeout=decision == "timeout_up")
        if decision == "timeout_up":
            await tell_requester(row, f"审批单 #{int(ticket)}：{prev}超过时限没处理，已自动交给{nxt_name}审批。",
                                 local={"key": "timeout", "t": int(ticket), **prev_l, **nxt_l})
        else:
            await tell_requester(row, f"审批单 #{int(ticket)}：{prev}已同意，交给{nxt_name}审批。",
                                 local={"key": "forward", "t": int(ticket), **prev_l, **nxt_l})
    except Exception as exc:  # noqa: BLE001
        print(f"[approval-chain] 上送通知失败(忽略): {type(exc).__name__}")
    return {"row": row, "next_uid": nxt_uid, "next_name": nxt_name, "boss_layer": nxt_uid is None}


async def mark_final(row: dict[str, Any], *, approved: bool, by_uid: int | None, comment: str = "",
                     delegation_id: int | None = None) -> None:
    """approval_gate.decide 已把 chain 单批 / 驳到终态之后：当前这一级记结果（老板越级时 acting=老板；代批时 acting=代批人
    + delegation_id）、没轮到的记 skipped。"""
    t = int(row["ticket_id"])
    async with _gate().get_connection() as conn:
        async with conn.transaction():
            if delegation_id is not None:
                await conn.execute(SQL_FINAL_CUR_DELEG, t, "approved" if approved else "rejected", by_uid,
                                   str(comment or "")[:500], int(delegation_id))
            else:
                await conn.execute(SQL_FINAL_CUR, t, "approved" if approved else "rejected", by_uid,
                                   str(comment or "")[:500])
            await conn.execute(SQL_FINAL_REST, t)
    await _countersign_receipt(row)


async def _countersign_receipt(row: dict[str, Any]) -> None:
    """带会签的单批完 / 驳完 → 告诉发起人会签那几位谁批了谁没批。没设过规则的企业 → 一句库都不多读。绝不抛。"""
    try:
        from poc_pharma.shared import approval_rules
        if not approval_rules.ever_had_rules(row.get("enterprise_id")):
            return
        steps = await load_steps(int(row["ticket_id"]))
        snap = org_route.snap_for(row.get("enterprise_id"))
        line = approval_rules.countersign_summary(steps, lambda u: org_route.name_of(snap, u))
        if line:
            # 会签汇总也按这张单的语种（结构交给 approval_lang.progress·中文原句一字不变）
            parts = [(org_route.name_of(snap, s0.get("approver_uid")), str(s0.get("decision") or "pending"))
                     for s0 in sorted(steps, key=lambda x: int(x.get("step_no") or 0))
                     if (approval_rules.step_kind(s0) or ("",))[0] == "countersign"]
            await tell_requester(row, f"审批单 #{int(row['ticket_id'])} {line}。",
                                 local={"key": "countersign", "t": int(row["ticket_id"]), "parts": parts})
    except Exception as exc:  # noqa: BLE001
        print(f"[approval-chain] 会签回执失败(忽略): {type(exc).__name__}")


async def mark_legacy_delegate(row: dict[str, Any], *, approved: bool, by_uid: int, delegation_id: int,
                               comment: str = "") -> None:
    """只老板批的单（legacy）由老板的代批人批 / 驳了——补记一条审批步（老板层·acting=代批人·delegation_id），时间线显示「代批」、
    系统补续办的回执也认得出是代批人批的。单子 route_mode 不变。绝不抛。"""
    try:
        async with _gate().get_connection() as conn:
            await conn.execute(SQL_LEGACY_DELEG_STEP, int(row["ticket_id"]), int(by_uid), int(delegation_id),
                               "approved" if approved else "rejected", str(comment or "")[:500])
    except Exception as exc:  # noqa: BLE001
        print(f"[approval-chain] 代批留步失败(忽略): {type(exc).__name__}")


async def decided_by_approver(ticket: int) -> bool:
    """这张单最后批 / 驳的人是不是「非老板的审批人」（上级 / 代批人）——系统补续办从库里重读单子时据此写回执措辞（主路径靠
    decide 返回的标记·这里补那条从库里读的路）。只看审批步里记的实际点按钮的人；查不了 → False（老板措辞）。"""
    try:
        async with _gate().get_connection() as conn:
            r = await conn.fetchrow(SQL_DECIDED_STEP, int(ticket))
        return bool(r and r["acting_uid"] is not None and str(r["role"] or "") != "boss")
    except Exception:  # noqa: BLE001
        return False


# ── 组织变了：在途单改派 / 从头走（第 6.6 节）──────────────────────────────────────────────
async def reconcile(eid: int | None) -> int:
    """按现在的组织架构重算这家企业所有在途 chain 单的审批人。返回改了几张。绝不抛。

    上级离开 / 停用 / 还是占位 → 动态跳到再上一级（当前步记 reassigned）；调岗 / 整批撤销导入后上级变了 →
    按新链路从头走（已同意的记录保留展示）。总闸关着不动（关着时这些单本来就只认老板）。"""
    if not org_route.policy_on() or os.getenv("APPROVAL_GATE", "1") == "0":
        return 0
    try:
        ag = _gate()
        await ag._ensure_schema()
        from poc_pharma.shared import tenant
        multi = await tenant.is_multi_tenant()
        if multi and eid is None:
            return 0
        sql, args = SQL_PENDING_CHAIN, []
        if multi:
            sql += " AND enterprise_id=$1"
            args.append(int(eid))   # type: ignore[arg-type]
        async with ag.get_connection() as conn:
            rows = [_row(r) for r in await conn.fetch(sql + " ORDER BY ticket_id LIMIT 500", *args)]
        if not rows:
            return 0
        all_steps = await steps_for([int(r["ticket_id"]) for r in rows])
    except Exception as exc:  # noqa: BLE001
        print(f"[approval-chain] 重算审批人失败(忽略): {type(exc).__name__}")
        _log("approval_reroute_failed", enterprise_id=eid, error=type(exc).__name__)
        return 0
    n = 0
    for row in rows:
        try:
            if await _reroute_one(row, all_steps.get(int(row["ticket_id"])) or []):
                n += 1
        except Exception as exc:  # noqa: BLE001 - 一张改不了不挡别的；留痕（原来只打印·单子可能还挂在已离开的人名下，没人知道）
            print(f"[approval-chain] 改派 #{row.get('ticket_id')} 失败(忽略): {type(exc).__name__}")
            _log("approval_reroute_failed", ticket=row.get("ticket_id"), enterprise_id=row.get("enterprise_id"),
                 error=type(exc).__name__)
    return n


async def _reroute_one(row: dict[str, Any], steps: list[dict[str, Any]]) -> bool:
    snap = org_route.snap_for(row.get("enterprise_id"))
    ruid = None
    for u in sorted(await requester_uids(row)):
        ruid = u
        break
    facts = _stored_facts(steps)     # C6-4：建单时记下的事实（没有 = 建单时没有规则 → 重算也不看规则·与原来一样）
    marked: dict[int | None, Any] = {}
    if facts is None:
        want = org_route.desired(snap, requester_uid=ruid, agent=str(row.get("agent") or ""),
                                 measure=org_route.measure_of(row))
    else:
        pl = org_route.plan(snap, requester_uid=ruid, agent=str(row.get("agent") or ""),
                            measure=org_route.measure_of(row), facts=facts)
        want = [st["approver_uid"] for st in pl["steps"]] if pl else [None]
        marked = {st["approver_uid"]: st.get("power") for st in (pl["steps"] if pl else [])}
    change = org_route.reroute(steps, want)
    if change is None:
        return False
    t = int(row["ticket_id"])
    cur = org_route.current(steps)
    if cur is None:
        return False
    ag = _gate()
    async with ag.get_connection() as conn:
        async with conn.transaction():
            locked = await conn.fetchrow(SQL_LOCK_TICKET, t)
            if locked is None or str(locked["status"] or "") != "PENDING":
                return False
            fresh = [_row(s) for s in await conn.fetch(SQL_STEPS_OF, t)]
            c2 = org_route.current(fresh)
            if c2 is None or int(c2["step_no"]) != int(cur["step_no"]):
                return False                       # 这期间有人点过：下一轮再算
            # 锁内按最新的步骤重算一次（两次组织重算并发时，后一次拿的是锁前读的旧步骤——照旧算会把同样的几级再插一遍、
            # 再发一遍通知）；最新步骤已经对上了 → 不用动
            change = org_route.reroute(fresh, want)
            if change is None:
                return False
            cur = c2
            if change["reassign_current"]:
                await conn.execute(SQL_STEP_DECIDE, t, int(cur["step_no"]), "reassigned", None, "")
            if change["drop"]:
                await conn.execute(SQL_STEP_DROP, t, [int(x) for x in change["drop"]])
            base = max(int(s["step_no"]) for s in fresh)
            for i, u in enumerate(change["add"], start=1):
                first = change["reassign_current"] and i == 1
                pw = marked[u] if u in marked else (org_route.power(snap, u, None) if u is not None else None)
                await conn.execute(SQL_STEP_INSERT, t, base + i, u, _jsonb(pw), _now() if first else None)
            new_assignee = change["add"][0] if change["reassign_current"] else cur.get("approver_uid")
            await conn.execute(SQL_ASSIGN, t, new_assignee)
    row["assignee_uid"] = new_assignee
    await ag._bump_rev(row.get("enterprise_id"))
    _log("approval_step_reassigned", ticket=t, step=int(cur["step_no"]), enterprise_id=row.get("enterprise_id"),
         restarted=bool(change["reassign_current"]))
    if change["reassign_current"]:
        nm = org_route.name_of(snap, new_assignee)
        try:
            if new_assignee is None:
                await notify_boss_layer(row, "", reassigned=True)
            else:
                await notify_assignee(row, int(new_assignee), reassigned=True)
            await tell_requester(row, f"审批单 #{t}：组织架构有变动，已改交{nm}审批。",
                                 local={"key": "reassigned", "t": t, "name": nm, "boss": new_assignee is None})
        except Exception as exc:  # noqa: BLE001
            print(f"[approval-chain] 改派通知失败(忽略): {type(exc).__name__}")
    return True


def _stored_facts(steps: list[dict[str, Any]]) -> dict[str, Any] | None:
    for st in steps:
        if st.get("power") is not None:
            try:
                from poc_pharma.shared import approval_rules
                return approval_rules.stored_facts(steps)
            except Exception:  # noqa: BLE001
                return None
    return None


async def reconcile_all() -> int:
    """每家设了组织架构的企业都重算一遍（每小时巡检的兜底 + 删账户后）。单租户 = 本库一次。绝不抛。"""
    try:
        from poc_pharma.shared import org, tenant
        if not await tenant.is_multi_tenant():
            return await reconcile(None)
        n = 0
        for e, snap in list(org._CACHE.items()):
            if snap.get("people") or snap.get("depts"):
                n += await reconcile(int(e))
        return n
    except Exception as exc:  # noqa: BLE001
        print(f"[approval-chain] 全量重算失败(忽略): {type(exc).__name__}")
        return 0


async def on_moved(eid: int | None, user_id: int | None) -> int:
    """调岗（换部门 / 换上级）后（第 6.6 节）：旧上级下发给他的能力 / 额度收回（老板直接设给他本人的保留）、与他有关的代批与
    临时破例收回。返回收回了几条。在途单的改派由 reconcile 负责。"""
    if eid is None or user_id is None:
        return 0
    try:
        from poc_pharma.shared import org_grants
        r = await org_grants.reconcile(int(eid), [int(user_id)])
        return int(sum(r.values()))
    except Exception:  # noqa: BLE001
        return 0


def moved_between(old: dict[str, Any] | None, new: dict[str, Any] | None) -> list[int]:
    """新旧两份组织快照比：换了主上级 / 主部门的账号（调岗）。导入生效 / 撤销导入用（调用方自己在改之前、改之后各读一次库）。"""
    if not old or not new:
        return []
    out = []
    for pid, p in new["people"].items():
        q = old["people"].get(pid)
        if q is None or p.get("user_id") is None:
            continue
        if q.get("manager_person_id") != p.get("manager_person_id") or q.get("dept_id") != p.get("dept_id"):
            out.append(int(p["user_id"]))
    return out


async def after_org_change(eid: int | None, moved_uids: list[int] | None = None) -> dict[str, Any]:
    """组织 / 账号变了以后（org_api 写操作、导入生效 / 撤销、停用员工、改角色、额度变化）：本进程立刻重读组织架构，收回已经不
    成立的下发 / 代批 / 临时破例（调岗的人由调用方给：改人时那一位、导入 / 撤销导入时前后快照比出来的——不拿进程缓存比，
    免得别的进程改过组织、本进程缓存还旧时把刚建的代批误收回），再重算在途单。绝不抛。"""
    out = {"approvals_rerouted": 0, "revoked": 0}
    try:
        from poc_pharma.shared import org
        await org.refresh()
        given = [int(u) for u in (moved_uids or [])]
        for u in given:
            out["revoked"] += await on_moved(eid, u)
        if eid is not None:   # 其余：停用 / 离开 / 不再是上级或管理员范围（全部按库里现状核一遍）
            from poc_pharma.shared import org_grants
            r = await org_grants.reconcile(int(eid), [])
            out["revoked"] += int(sum(r.values()))
        out["approvals_rerouted"] = await reconcile(eid)
    except Exception as exc:  # noqa: BLE001
        print(f"[approval-chain] 组织变动后续处理失败(忽略): {type(exc).__name__}")
    return out


# ── 催办 + 超时自动上送（每小时）───────────────────────────────────────────────────
def _env_h(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, str(default))))
    except ValueError:
        return default


async def sweep() -> dict[str, int]:
    """当前这一级（非老板层）挂了 24 小时 → 催这一级的人（再催间隔同老板那边 48 小时）；
    满 org_settings.step_timeout_h（出厂 48·0=只催办）→ 自动上送一级（步记 timeout_up·留痕）。绝不抛。"""
    stat = {"found": 0, "reminded": 0, "timed_out": 0, "rerouted": 0}
    if not org_route.policy_on() or os.getenv("APPROVAL_GATE", "1") == "0":
        return stat
    await org_route.refresh()
    if org_route.any_org():   # 兜底：组织 / 账号变动时没赶上当场改派的（别的进程改的、停用后进程重启）这里补上
        stat["rerouted"] = await reconcile_all()
    try:
        ag = _gate()
        await ag._ensure_schema()
        from poc_pharma.shared import org
        async with ag.get_connection() as conn:
            await org.ensure(conn)
            rows = [dict(r) for r in await conn.fetch(SQL_DUE_STEPS)]
            timeouts: dict[Any, int] = {}
            for r in rows:
                e = r.get("enterprise_id")
                if e not in timeouts:
                    v = await conn.fetchval(SQL_TIMEOUT_OF, int(e)) if e is not None else None
                    timeouts[e] = 48 if v is None else int(v)
    except Exception as exc:  # noqa: BLE001
        print(f"[approval-chain] 催办巡检失败(忽略): {type(exc).__name__}")
        return stat
    stat["found"] = len(rows)
    hours = _env_h("APPROVAL_REMIND_HOURS", 24)
    again = _env_h("APPROVAL_REMIND_AGAIN_HOURS", 48)
    for r in rows:
        try:
            age_h = float(r.get("age_s") or 0) / 3600.0
            limit = timeouts.get(r.get("enterprise_id"), 48)
            if limit > 0 and age_h >= limit:
                try:
                    # 最后一级是额度够、能终审的上级（后面没有老板层）→ 追加老板层一步再上送（boss_if_last·与代批超额同口径）；
                    # 原来不带它：后面没有下一级 → 报「这一步已有人处理」被吞掉，单子既不上送也不再催
                    await advance(int(r["ticket_id"]), eid=r.get("enterprise_id"), uid=None, step=int(r["step_no"]),
                                  decision="timeout_up", boss_if_last=True)
                    stat["timed_out"] += 1
                    continue
                except ChainError:
                    pass          # 上送不成（这期间有人点过 / 数据不对）：照常走下面的催办
            since = r.get("since_remind_s")
            if age_h >= hours and (since is None or float(since) / 3600.0 >= again):
                row = await ag.get_request(int(r["ticket_id"]), eid=r.get("enterprise_id"))
                if row and await notify_assignee(row, int(r["approver_uid"]), remind=True):
                    async with ag.get_connection() as conn:
                        await conn.execute(SQL_STEP_REMINDED, int(r["ticket_id"]), int(r["step_no"]))
                    stat["reminded"] += 1
        except ChainError:
            continue
        except Exception as exc:  # noqa: BLE001
            print(f"[approval-chain] 催办 #{r.get('ticket_id')} 失败(忽略): {type(exc).__name__}")
    return stat


# ── 通知 ─────────────────────────────────────────────────────────────────────────────────
def _label(row: dict[str, Any]) -> str:
    return str(_gate().agent_label(str(row.get("agent") or "")))


async def _scrub(text: str) -> str:
    try:
        from poc_pharma.shared.rx_scrub import scrub_text
        return await scrub_text(text)
    except Exception:  # noqa: BLE001
        return text


def _notify_lang(row: dict[str, Any]) -> str:
    """审批通知按这张单的语种（approval_lang.notify_lang：建单那一刻本轮语种 → 建单语种 → 原话 → zh）。结构化单 → zh。"""
    try:
        if str(row.get("agent") or "") in _gate().STRUCTURED_AGENTS:
            return "zh"
        from poc_pharma.shared import approval_lang
        return approval_lang.notify_lang(row)
    except Exception:  # noqa: BLE001
        return "zh"


async def _scrub_as(text: str, lang: str) -> str:
    """过价格红线文本侧时按这张单的语种登记本轮语种（主服务里没有同事那一轮的登记·占位 / 替换句跟着走）；中文 = _scrub 原样。"""
    if lang not in ("en", "ms"):
        return await _scrub(text)
    from poc_pharma.shared import approval_lang
    with approval_lang.lang_scope(lang):
        return await _scrub(text)


async def _notify_uid(row: dict[str, Any], uid: int, text: str) -> bool:
    try:
        from poc_pharma.shared.secretary_outbox import notify_secretary
        return bool(await notify_secretary(text, from_agent=_NOTIFY_FROM, eid=row.get("enterprise_id"),
                                           to_uid=int(uid)))
    except Exception:  # noqa: BLE001
        return False


def _im_allowed(eid: Any) -> bool:
    """中央多租户上的托管企业用不了中央自家的飞书 / 企业微信机器人（与 decide_hint 同口径）。"""
    try:
        from poc_pharma.shared import tenant
        return not (tenant.is_multi_tenant_sync() and not tenant.is_home(eid))
    except Exception:  # noqa: BLE001
        return False


async def _dm(uid: int, eid: Any, text: str) -> bool:
    """用他绑定所经的那个飞书机器人私信 / 企业微信私信（按本地账号表里的绑定·**不调通讯录**）。"""
    if not _im_allowed(eid):
        return False
    try:
        u = (await users_by_id({int(uid)})).get(int(uid)) or {}
    except Exception:  # noqa: BLE001
        return False
    if str(u.get("status") or "active") != "active":
        return False
    sent = False
    ext = _gate().display_codes(text)
    oid = str(u.get("feishu_open_id") or "").strip()
    if oid:
        try:
            from poc_pharma.feishu.group_post import dm_user
            sent = bool(await dm_user(oid, ext)) or sent
        except Exception:  # noqa: BLE001
            pass
    wid = str(u.get("wecom_userid") or "").strip()
    if wid:
        try:
            from poc_pharma.wecom import client as wc
            from poc_pharma.wecom import service as ws
            if ws.configured():
                sent = bool(await wc.send_text(wid, ext)) or sent
        except Exception:  # noqa: BLE001
            pass
    return sent


async def _hint(row: dict[str, Any]) -> str:
    try:
        return str(await _gate().decide_hint(int(row["ticket_id"]), eid=row.get("enterprise_id")))
    except Exception:  # noqa: BLE001
        return ""


async def notify_assignee(row: dict[str, Any], uid: int, *, prev: str = "", timeout: bool = False,
                          reassigned: bool = False, remind: bool = False) -> bool:
    """轮到某位上级审批：通知中心点名给他 + 飞书 / 企业微信私信。返回是否至少送到一处。"""
    t = int(row["ticket_id"])
    task = str(row.get("task_text") or "").replace("\n", " ")[:120]
    reason = _gate().boss_reason(row.get("reason"))[:60]
    if remind:
        head = f"⏰ 审批单 #{t} 等你审批已经超过一天：{task[:40]}"
    else:
        note = ("（上一级超时没处理，已自动转给你）" if timeout else
                "（组织架构有变动，改由你审批）" if reassigned else (f"（{prev}已同意）" if prev else ""))
        head = f"📋 新审批单 #{t}｜{_label(row)}｜{reason}{note}\n内容：{task}"
    hint = await _hint(row)
    text = head + "\n处理：Lucia「审批中心 → 待我审批」同意并上送 / 驳回" + (f"；{hint}。" if hint else "。")
    lang = _notify_lang(row)
    if lang in ("en", "ms"):   # 给审批人的通知按这张单的语种（中文一字不变）
        from poc_pharma.shared import approval_lang
        text = (approval_lang.approver_remind(t, task, hint, lang) if remind else approval_lang.approver_new(
            t, _label(row), row.get("reason"), task, hint, lang, kind="chain",
            note="timeout" if timeout else "reassigned" if reassigned else ("prev" if prev else ""), prev=prev))
    text = await _scrub_as(text, lang)
    ok = await _notify_uid(row, uid, text)
    ok = await _dm(uid, row.get("enterprise_id"), text) or ok
    await _notify_delegate_of(row, uid, text)
    return ok


async def _notify_delegate_of(row: dict[str, Any], delegator: int | None, text: str) -> None:
    """这一级审批人正把审批交给代批人 → 代批人也收一条（同一句·标明替谁批）。没有代批 → 什么都不做（不碰库）。只在代批人**真
    能处理**这张单时发：永不下放类（删除账户 / 对外发布 / 红线类）、老板层没数字的单、超出代批额度的单、他自己发起的单
    → 不发（原来老板的代批人会收到所有只老板批新单的全文，含删除账户申请与毛利红线单）。"""
    try:
        from poc_pharma.shared import delegation
        eid = row.get("enterprise_id")
        targets = ([delegation.delegate_of(eid, delegator)] if delegator is not None
                   else delegation.boss_delegates(eid))
        targets = [x for x in targets if x]
        if not targets or org_route.never_delegate(str(row.get("agent") or ""), row.get("measure")):
            return
        measure = org_route.measure_of(row)
        rq: set[int] | None = None
        for d in targets:
            if delegation.power(d, measure, eid, boss_layer=delegator is None) is None:
                continue
            if rq is None:
                rq = await requester_uids(row)
            if int(d["delegate_uid"]) in rq:
                continue
            note = f"（你是{org_route.name_of(org_route.snap_for(eid), d['delegator_uid'])}的代批人·D-{d['delegation_id']}）"
            lang = str(row.get("_lang") or "") or _notify_lang(row)
            if lang in ("en", "ms"):   # 与上面那条同一语种
                from poc_pharma.shared import approval_lang
                note = approval_lang.delegate_note(org_route.name_of(org_route.snap_for(eid), d["delegator_uid"]),
                                                   d["delegation_id"], lang, boss_layer=delegator is None)
            await _notify_uid(row, int(d["delegate_uid"]), text + "\n" + note)
    except Exception:  # noqa: BLE001
        pass


async def notify_delegate_pending(eid: int, delegator: int, delegate: int) -> int:
    """代批刚建好：委托人手里正在等的单告诉代批人一声（只通知中心·点名到人）。返回几张。绝不抛。"""
    try:
        async with _gate().get_connection() as conn:
            rows = await conn.fetch(SQL_PENDING_FOR, int(delegator))
        ids = [int(r["ticket_id"]) for r in rows]
        if ids:
            await _notify_uid({"enterprise_id": eid}, int(delegate),
                              f"你现在替{org_route.name_of(org_route.snap_for(eid), delegator)}审批，有 {len(ids)} 张单在等："
                              + "、".join(f"#{t}" for t in ids[:10]) + "。处理：Lucia「审批中心 → 待我审批」。")
        return len(ids)
    except Exception:  # noqa: BLE001
        return 0


async def notify_boss_layer(row: dict[str, Any], prev: str, *, timeout: bool = False, reassigned: bool = False) -> bool:
    """走到老板层：与原来新单通知同一个出口（notify_oncall），多一句前面谁已同意。"""
    t = int(row["ticket_id"])
    note = ("（上一级超时没处理，已自动上送）" if timeout else "（组织架构有变动，改由老板审批）" if reassigned
            else (f"（{prev}已同意，等您终审）" if prev else ""))
    hint = await _hint(row)
    text = (f"📋 新审批单 #{t}｜{_label(row)}｜{_gate().boss_reason(row.get('reason'))[:60]}{note}\n"
            f"内容：{str(row.get('task_text') or '')[:120]}\n"
            f"处理：Lucia「经营概览 → 待我审批」一键批准/驳回" + (f"；{hint}。" if hint else "。"))
    lang = _notify_lang(row)
    if lang in ("en", "ms"):   # 给审批人的通知按这张单的语种（中文一字不变）
        from poc_pharma.shared import approval_lang
        text = approval_lang.approver_new(t, _label(row), row.get("reason"), row.get("task_text"), hint, lang,
                                          kind="boss", note="timeout" if timeout else "reassigned" if reassigned
                                          else ("prev" if prev else ""), prev=prev)
    try:
        from poc_pharma.shared.ops_notify import notify_oncall
        ok = bool(await notify_oncall(text, eid=row.get("enterprise_id")))
    except Exception:  # noqa: BLE001
        ok = False
    await _notify_delegate_of({**row, "_lang": lang}, None, await _scrub_as(text, lang))
    return ok


async def tell_requester(row: dict[str, Any], text: str, local: dict[str, Any] | None = None) -> bool:
    """发起人进度（只给本人）：网页账号 → 通知中心；企业微信发起的 → 企业微信私信；飞书发起的 → 绑定机器人私信。
    群聊里发起的不往群里贴（进度是内部流转信息）。
    local：这一句的结构（approval_lang.progress）——发起人是英 / 马（本轮登记的语种 → 单子的建单语种 / 原话 /界面语言）
    就换成对方语言；不传 / 中文 / 认不出 → text 原样（与改前一字不差）。"""
    lang = await _requester_lang(row)
    if local and lang in ("en", "ms"):
        from poc_pharma.shared import approval_lang
        text = approval_lang.progress(local, lang) or text
    text = await _scrub_as(text, lang)   # 第 9 节配合：按这张单的语种登记本轮语种（价格红线占位跟着走）
    ok = False
    uid = _gate().requester_uid_of(row)
    if uid:
        ok = await _notify_uid(row, int(uid), text)
    if not _im_allowed(row.get("enterprise_id")):
        return ok
    chat = str(row.get("chat_id") or "")
    base = chat[len("relay:"):] if chat.startswith("relay:") else chat
    rq = str(row.get("requester") or "").strip()
    try:
        if base.startswith("wecom-"):
            from poc_pharma.wecom import client as wc
            ok = bool(await wc.send_text(base[len("wecom-"):], _gate().display_codes(text))) or ok
        elif rq.startswith("ou_") and not uid:
            from poc_pharma.feishu.group_post import dm_user
            ok = bool(await dm_user(rq, _gate().display_codes(text))) or ok
    except Exception:  # noqa: BLE001
        pass
    return ok


async def _requester_lang(row: dict[str, Any]) -> str:
    """发起人进度那一句用哪种语言（建单那一刻在同事那一轮里 → 本轮语种；之后的上送 / 改派在主服务里 → 这张单的语种：
    建单语种 → 原话 → 发起人界面语言 → zh）。结构化单 → zh。绝不抛。"""
    try:
        if str(row.get("agent") or "") in _gate().STRUCTURED_AGENTS:
            return "zh"
        from poc_pharma.shared import approval_lang
        return approval_lang.turn_lang_for_ticket() or await approval_lang.ticket_lang(row)
    except Exception:  # noqa: BLE001
        return "zh"


# ── 飞书 / 企业微信文字「批准 N」「驳回 N」给上级用──────────────────────────────────
async def decide_by_text(*, uid: int, eid: int | None, approved: bool, ticket: int, comment: str,
                         by: str) -> tuple[str, dict[str, Any] | None]:
    """非老板在飞书 / 企业微信里回口令：只能批派给他的那一张（与网页同一个 can_decide）。
    返回 (回给他的一句话, 终审后的单子行——驳回 / 额度覆盖的终审批准时给，调用方照旧发回执；同意并上送时 None)。"""
    ag = _gate()
    t = int(ticket)
    row = await ag.get_request(t, eid=eid)
    if row is None or (eid is not None and row.get("enterprise_id") is not None and int(row["enterprise_id"]) != int(eid)):
        return f"没找到待批的审批单 #{t}（可能已被处理过，Lucia「审批中心」可查）。", None
    steps = await load_steps(t) if str(row.get("route_mode") or "") == "chain" else []
    rq = await requester_uids(row)
    snap = org_route.snap_for(eid)
    can = org_route.can_decide(row, steps, uid, "", requester_uids=rq, snap=snap)
    if uid in rq and str(row.get("status") or "") == "PENDING":
        return f"审批单 #{t}：{MSG['self']}。", None
    act = act_as(can, uid)      # 代批：代批人点的 → 以委托人这一级的身份核单、步骤记代批人
    by = act["by"](by)
    if approved and can["approve"]:
        if act["msg"]:
            return f"审批单 #{t}：{act['msg']}", None
        done = await finalize(row, approved=True, by=by, comment=comment, eid=eid, uid=uid, act=act)
        if done is None:
            return f"审批单 #{t}：{MSG['stale_step']}。", None
        return f"✅ 已批准审批单 #{t}（签名：{by}）。我这就让经办同事继续办，办完把结果回给他。", done
    if approved and can["forward"]:
        try:
            r = await advance(t, eid=eid, uid=act["approver"], step=can["step"], comment=comment,
                              acting_uid=act["acting"], delegation_id=act["delegation_id"],
                              boss_if_last=act["acting"] is not None)
        except ChainError as exc:
            return f"审批单 #{t}：{exc.message}。", None
        return f"✅ 已同意审批单 #{t}，已交给{r['next_name']}审批（签名：{by}）。", None
    if not approved and can["reject"]:
        done = await finalize(row, approved=False, by=by, comment=comment, eid=eid, uid=uid, act=act)
        if done is None:
            return f"审批单 #{t}：{MSG['stale_step']}。", None
        return f"⛔ 已驳回审批单 #{t}（签名：{by}）。这单就不办了，我会如实回复经办同事。", done
    return f"审批单 #{t}：{MSG['not_yours']}。", None


def act_as(can: dict[str, Any], uid: int) -> dict[str, Any]:
    """代批：can_decide 说他是以代批人身份能处理 → 核单用委托人（approver）、步骤记代批人（acting）。返回 {"approver",
    "acting", "delegation_id", "legacy", "by": 签名改写函数, "msg": 不能批时的原因}。"""
    d = can.get("as_delegate")
    if not d:
        return {"approver": uid, "acting": None, "delegation_id": None, "legacy": False, "by": lambda b: b, "msg": ""}
    from poc_pharma.shared import delegation
    delegator = d.get("delegator_uid")
    named = d.get("for_uid", delegator)
    return {"approver": delegator, "acting": int(uid), "delegation_id": int(d["delegation_id"]),
            "legacy": bool(d.get("legacy")), "boss_layer": bool(d.get("boss_layer")),
            "by": lambda b: delegation.by_text(b, named), "msg": ""}


async def finalize(row: dict[str, Any], *, approved: bool, by: str, comment: str, eid: int | None, uid: int,
                   act: dict[str, Any]) -> dict[str, Any] | None:
    """非老板（上级 / 代批人）终审批准 / 驳回：上级与「委托人那一级」的代批 = 带 expect_assignee（与上送 / 老板越级互斥）；
    老板层 / 只老板批的单的代批 = 不带（与老板同一条 WHERE status='PENDING'·只成功一次），之后补记审批步。"""
    ag = _gate()
    res: dict[str, Any] | None
    if act.get("acting") is None:
        res = await ag.decide(int(row["ticket_id"]), approved=approved, by=by, comment=comment, eid=eid,
                              by_uid=uid, expect_assignee=uid)
        return res
    if act.get("legacy") or act.get("boss_layer"):
        # 带 expect_unassigned：组织重算刚把单子改派给某位上级的那一刻，老板代批人的这次终审不生效（与改派互斥）
        done = await ag.decide(int(row["ticket_id"]), approved=approved, by=by, comment=comment, eid=eid,
                               by_uid=uid, delegation_id=act["delegation_id"], expect_unassigned=True)
        if done is None:
            return None
        done = {**dict(done), "decided_by_approver": True}
        if act.get("legacy"):
            await mark_legacy_delegate(done, approved=approved, by_uid=uid, delegation_id=act["delegation_id"],
                                       comment=comment)
        return done
    res = await ag.decide(int(row["ticket_id"]), approved=approved, by=by, comment=comment, eid=eid, by_uid=uid,
                          expect_assignee=int(act["approver"]), delegation_id=act["delegation_id"])
    return res


# ── 审批中心的分组（第 7.2 节）──────────────────────────────────────────────────────────
BOXES = ("mine", "requested", "team", "all")


async def list_box(user: dict[str, Any], box: str, team: set[int]) -> list[dict[str, Any]]:
    """非老板的三组：mine=待我审批（当前这一级是我）/ requested=我发起的 / team=我团队发起的（只读）。按企业隔离。"""
    ag = _gate()
    await ag._ensure_schema()
    from poc_pharma.shared import tenant
    multi = await tenant.is_multi_tenant()
    eid = user.get("enterprise_id")
    if multi and eid is None:
        return []
    uid = int(user["user_id"])
    head = f"SELECT {LIST_COLS} FROM approval_requests WHERE NOT COALESCE(is_test, FALSE)"
    args: list[Any] = []
    ent = ""
    if multi:
        args.append(int(eid))   # type: ignore[arg-type]
        ent = f" AND enterprise_id=${len(args)}"
    if box == "mine":
        from poc_pharma.shared import delegation
        over = delegation.delegators_of(eid, uid)            # 我此刻替谁代批（没有代批 → SQL 逐字同原来）
        boss_d = delegation.boss_acting(eid, uid) is not None
        if over or boss_d:
            args.append(sorted({uid, *over}))
            cond = f"(route_mode='chain' AND assignee_uid = ANY(${len(args)}::bigint[]))"
            if boss_d:
                cond = f"({cond} OR assignee_uid IS NULL)"
            sql = f"{head}{ent} AND status='PENDING' AND {cond} ORDER BY ticket_id DESC LIMIT 500"
        else:
            args.append(uid)
            sql = (f"{head}{ent} AND status='PENDING' AND route_mode='chain' AND assignee_uid=${len(args)} "
                   "ORDER BY ticket_id DESC LIMIT 500")
    else:
        uids = {uid} if box == "requested" else set(team)
        if not uids:
            return []
        ids = await users_by_id(uids)
        idents = sorted({str(u.get("feishu_open_id") or "") for u in ids.values() if u.get("feishu_open_id")}
                        | {f"wecom:{u['wecom_userid']}" for u in ids.values() if u.get("wecom_userid")})
        args.append(sorted(uids))
        n1 = len(args)
        args.append(idents)
        sql = (f"{head}{ent} AND (requester_uid = ANY(${n1}::bigint[]) OR "
               f"(COALESCE(requester, '') <> '' AND requester = ANY(${len(args)}::text[]))) "
               "ORDER BY ticket_id DESC LIMIT 100")
    async with ag.get_connection() as conn:
        rows = await conn.fetch(sql, *args)
    return [ag._boss_view(_row(r)) for r in rows]
