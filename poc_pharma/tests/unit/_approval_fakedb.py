"""审批按上级逐级走（组织架构）测试用的内存库：组织架构那半复用 _org_fakedb，这里加审批单 / 审批步 / 留痕聚合。

认的是 approval_gate / approval_chain / team_api / employee_monitor 里写死的语句（常量或固定开头）；认不出的直接报错，
新加 SQL 忘了登记会立刻发现。事务失败整段回滚（组织表 + 审批表一起）。

**真库形状**：asyncpg 默认不解码 jsonb——真库读回的 measure / payload / power 是 JSON 文字。原来这里读出去的是字典，单
测全绿、真库上「额度够的上级终审 / 代批」整段失效。现在读出口默认把这三列转成 JSON 文字（`ChainDB.jsonb_text`·存的仍是
字典，测试断言 db.tickets 不用改）；列表查询按 SELECT 写了哪些列就只回哪些列（漏选 measure 的查询会在这里暴露）。
"""
from __future__ import annotations

import copy
import itertools
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from poc_pharma import team_api
from poc_pharma.shared import approval_chain as ac
from poc_pharma.shared import approval_gate as ag
from poc_pharma.tests.unit import _org_fakedb as fk


def _now() -> datetime:
    return datetime.now(UTC)


class ChainDB(fk.FakeDB):
    def __init__(self) -> None:
        super().__init__()
        self.tickets: dict[int, dict[str, Any]] = {}
        self.steps: dict[tuple[int, int], dict[str, Any]] = {}
        self.audit_rows: list[dict[str, Any]] = []
        self._tseq = itertools.count(41)
        self.jsonb_text = True        # 读出去的 jsonb 列 = JSON 文字（与真库 asyncpg 一致）

    def out(self, row: dict[str, Any] | None, cols: list[str] | None = None) -> dict[str, Any] | None:
        """读出口：按选的列裁剪（cols 给了才裁），jsonb 列转成 JSON 文字（jsonb_text 开着时）。"""
        if row is None:
            return None
        d = dict(row) if cols is None else {c: row.get(c) for c in cols}
        if self.jsonb_text:
            for k in ("measure", "payload", "power"):
                if isinstance(d.get(k), (dict, list)):
                    d[k] = json.dumps(d[k], ensure_ascii=False)
        return d

    def add_user(self, uid: int, eid: int, account: str, name: str, role: str = "sales",   # type: ignore[override]
                 status: str = "active", open_id: str = "", wecom: str = "") -> None:
        super().add_user(uid, eid, account, name, role, status)
        self.users[uid].update(feishu_open_id=open_id, wecom_userid=wecom)

    def state(self) -> Any:
        return (super().state(), copy.deepcopy((self.tickets, self.steps)))

    def restore(self, st: Any) -> None:
        super().restore(st[0])
        self.tickets, self.steps = copy.deepcopy(st[1])

    def steps_of(self, t: int) -> list[dict[str, Any]]:
        return [dict(s) for k, s in sorted(self.steps.items()) if k[0] == t]

    def new_ticket(self, **kw: Any) -> int:
        t = next(self._tseq)
        row = {"ticket_id": t, "chat_id": "", "agent": "sales", "task_text": "", "reason": "须经老板审批",
               "status": "PENDING", "requester": "", "decided_by": "", "comment": "", "created_at": _now(),
               "decided_at": None, "reminded_at": None, "enterprise_id": 1, "payload": None, "is_test": False,
               "requester_uid": None, "route_mode": "legacy", "assignee_uid": None, "measure": None}
        row.update(kw)
        self.tickets[t] = row
        return t


def _select_cols(sql: str) -> list[str]:
    """SELECT a, b, c FROM … → ["a", "b", "c"]（列表查询按选的列回·括号开头的 UNION 也认）。"""
    s = sql.lstrip("(")
    head = s[len("SELECT "):s.index(" FROM ")]
    return [c.strip() for c in head.split(",")]


_LIST_HEAD = "SELECT ticket_id, chat_id, agent, task_text, reason, status, requester, decided_by, comment, created_at, "
_DECIDE_HEAD = ("UPDATE approval_requests SET status=$2, decided_by=$3, comment=$4, decided_at=NOW() "
                "WHERE ticket_id=$1 AND status='PENDING'")


class ChainConn(fk.FakeConn):
    db: ChainDB

    async def execute(self, sql: str, *a: Any) -> str:
        db = self.db
        if sql == ag._SCHEMA_SQL or "monitor_acks" in sql:
            self._rec(sql, a)
            return "OK"
        if sql.startswith("UPDATE approval_requests SET payload"):
            self._rec(sql, a)
            db.tickets[a[0]]["payload"] = json.loads(a[1])
            return "UPDATE 1"
        if sql == ac.SQL_ROUTE_SET:
            self._rec(sql, a)
            db.tickets[a[0]].update(route_mode="chain", assignee_uid=a[1], measure=json.loads(a[2]) if a[2] else None)
            return "UPDATE 1"
        if sql == ac.SQL_STEP_INSERT:
            self._rec(sql, a)
            key = (a[0], a[1])
            if key in db.steps:
                raise fk.UniqueViolationError("approval_steps_pkey")
            if a[0] not in db.tickets:
                raise fk.ForeignKeyViolationError("ticket_id")
            db.steps[key] = {"ticket_id": a[0], "step_no": a[1], "approver_uid": a[2], "acting_uid": None,
                             "delegation_id": None, "power": json.loads(a[3]) if a[3] else None, "decision": "pending",
                             "comment": "", "started_at": a[4], "reminded_at": None, "decided_at": None}
            return "INSERT 1"
        if sql == ac.SQL_STEP_DECIDE:
            self._rec(sql, a)
            s = db.steps.get((a[0], a[1]))
            if s is None or s["decision"] != "pending":
                return "UPDATE 0"
            s.update(decision=a[2], acting_uid=a[3], comment=a[4], decided_at=_now())
            return "UPDATE 1"
        if sql == ac.SQL_STEP_START:
            self._rec(sql, a)
            s = db.steps.get((a[0], a[1]))
            if s:
                s.update(started_at=_now(), reminded_at=None)
            return "UPDATE 1"
        if sql == ac.SQL_STEP_DROP:
            self._rec(sql, a)
            for n in a[1]:
                if db.steps.get((a[0], n), {}).get("decision") == "pending":
                    del db.steps[(a[0], n)]
            return "DELETE"
        if sql == ac.SQL_ASSIGN:
            self._rec(sql, a)
            t = db.tickets.get(a[0])
            if t and t["status"] == "PENDING":
                t["assignee_uid"] = a[1]
            return "UPDATE 1"
        if sql == ac.SQL_FINAL_CUR:
            self._rec(sql, a)
            pend = [s for s in db.steps_of(a[0]) if s["decision"] == "pending"]
            if pend:
                db.steps[(a[0], pend[0]["step_no"])].update(decision=a[1], acting_uid=a[2], comment=a[3],
                                                             decided_at=_now())
            return "UPDATE 1"
        if sql == ac.SQL_FINAL_REST:
            self._rec(sql, a)
            for s in db.steps_of(a[0]):
                if s["decision"] == "pending":
                    db.steps[(a[0], s["step_no"])].update(decision="skipped", decided_at=_now())
            return "UPDATE 1"
        if sql == ac.SQL_STEP_REMINDED:
            self._rec(sql, a)
            db.steps[(a[0], a[1])]["reminded_at"] = _now()
            return "UPDATE 1"
        return await super().execute(sql, *a)

    async def fetchval(self, sql: str, *a: Any) -> Any:
        db = self.db
        if sql.startswith("SELECT ticket_id FROM approval_requests WHERE chat_id=$1 AND task_text=$2"):
            self._rec(sql, a)
            hit = [t for t, r in db.tickets.items() if r["chat_id"] == a[0] and r["task_text"] == a[1]
                   and r["status"] == "PENDING"]
            return hit[0] if hit else None
        if sql.startswith("INSERT INTO approval_requests(chat_id, agent, task_text, reason, requester, enterprise_id"):
            self._rec(sql, a)
            if any(r["chat_id"] == a[0] and r["task_text"] == a[2] and r["status"] == "PENDING"
                   for r in db.tickets.values()):
                return None
            return db.new_ticket(chat_id=a[0], agent=a[1], task_text=a[2], reason=a[3], requester=a[4],
                                 enterprise_id=a[5], requester_uid=a[6])
        if sql == ac.SQL_UID_BY_IDENTITY:
            self._rec(sql, a)
            for u in sorted(db.users.values(), key=lambda x: x["user_id"]):
                if (a[0] and u.get("feishu_open_id") == a[0]) or (a[1] and u.get("wecom_userid") == a[1]):
                    return u["user_id"]
            return None
        if sql.startswith("SELECT user_id FROM app_users WHERE feishu_open_id=$1 AND status='active'"):
            self._rec(sql, a)
            for u in sorted(db.users.values(), key=lambda x: x["user_id"]):
                if u.get("feishu_open_id") == a[0] and u["status"] == "active":
                    return u["user_id"]
            return None
        if sql == ac.SQL_TIMEOUT_OF:
            self._rec(sql, a)
            s = db.settings.get(a[0])
            return s.get("step_timeout_h") if s else None
        if sql == ag.SQL_TICKET_MARK:          # 续办前的最大单号
            self._rec(sql, a)
            return max(db.tickets) if db.tickets else 0
        return await super().fetchval(sql, *a)

    def _decide(self, sql: str, a: tuple[Any, ...]) -> Any:
        t = db_t = self.db.tickets.get(a[0])
        if t is None or t["status"] != "PENDING":
            return None
        rest = sql[len(_DECIDE_HEAD):]
        if "route_mode='chain' AND assignee_uid=$5" in rest:
            if t["route_mode"] != "chain" or t["assignee_uid"] != a[4]:
                return None
            if "enterprise_id=$6" in rest and t["enterprise_id"] != a[5]:
                return None
        elif "assignee_uid IS NULL" in rest:
            if t["assignee_uid"] is not None:
                return None
            if "enterprise_id=$5" in rest and t["enterprise_id"] != a[4]:
                return None
        elif "enterprise_id=$5" in rest and t["enterprise_id"] != a[4]:
            return None
        db_t.update(status=a[1], decided_by=a[2], comment=a[3], decided_at=_now())
        return self.db.out(db_t)

    async def fetchrow(self, sql: str, *a: Any) -> Any:
        db = self.db
        if sql == ac.SQL_LOCK_TICKET or sql.startswith("SELECT * FROM approval_requests WHERE ticket_id=$1"):
            self._rec(sql, a)
            t = db.tickets.get(a[0])
            if t is None or ("enterprise_id=$2" in sql and t["enterprise_id"] != a[1]):
                return None
            return db.out(t)
        if sql == ag.SQL_MEASURE_OF:
            self._rec(sql, a)
            t = db.tickets.get(a[0])
            return db.out(t, ["measure"]) if t else None
        if sql == ac.SQL_DECIDED_STEP:
            self._rec(sql, a)
            st = [s for s in db.steps_of(a[0]) if s["decision"] in ("approved", "rejected")]
            if not st:
                return None
            s = st[-1]
            u = db.users.get(s["acting_uid"]) if s["acting_uid"] is not None else None
            return {"acting_uid": s["acting_uid"], "role": u["role"] if u else None}
        if sql.startswith("SELECT status FROM approval_requests WHERE ticket_id=$1"):   # 续办查单子状态
            self._rec(sql, a)
            t = db.tickets.get(a[0])
            return {"status": t["status"]} if t else None
        if sql.startswith("SELECT agent FROM approval_requests WHERE ticket_id=$1"):
            self._rec(sql, a)
            t = db.tickets.get(a[0])
            return {"agent": t["agent"]} if t else None
        if sql.startswith(_DECIDE_HEAD):
            self._rec(sql, a)
            return self._decide(sql, a)
        if sql.startswith("UPDATE approval_requests SET status='CONSUMED'"):
            self._rec(sql, a)
            t = db.tickets.get(a[0])
            if t and t["status"] == "APPROVED":
                t["status"] = "CONSUMED"
                return db.out(t)
            return None
        return await super().fetchrow(sql, *a)

    async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
        db = self.db
        if sql == ag.SQL_PENDING_AFTER:        # 续办途中同一会话新提交 / 回复里点到的待批单
            self._rec(sql, a)
            chat, t, mark, refs = a[0], a[1], a[2], set(a[3] or [])
            return [{"ticket_id": k, "reason": r["reason"]} for k, r in sorted(db.tickets.items())
                    if r["chat_id"] == chat and r["status"] == "PENDING" and k != t and (k > mark or k in refs)][:5]
        if sql == ac.SQL_STEPS_OF:
            self._rec(sql, a)
            return [db.out(s) for s in db.steps_of(a[0])]   # type: ignore[misc]
        if sql == ac.SQL_STEPS_MANY:
            self._rec(sql, a)
            return [db.out(s) for t in sorted(a[0]) for s in db.steps_of(t)]   # type: ignore[misc]
        if sql in (ac.SQL_USERS_BY_ID, team_api.SQL_MEMBERS):
            self._rec(sql, a)
            return [dict(db.users[u]) for u in a[0] if u in db.users]
        if sql.startswith(ac.SQL_PENDING_CHAIN):
            self._rec(sql, a)
            return [db.out(r) for _, r in sorted(db.tickets.items()) if r["status"] == "PENDING"   # type: ignore[misc]
                    and r["route_mode"] == "chain" and not r["is_test"]
                    and ("enterprise_id=$1" not in sql or r["enterprise_id"] == a[0])]
        if sql == ac.SQL_DUE_STEPS:
            self._rec(sql, a)
            out = []
            for t, r in sorted(db.tickets.items()):
                if r["status"] != "PENDING" or r["route_mode"] != "chain" or r["assignee_uid"] is None:
                    continue
                pend = [s for s in db.steps_of(t) if s["decision"] == "pending"]
                if not pend:
                    continue
                s = pend[0]
                st = s["started_at"] or r["created_at"]
                out.append({"ticket_id": t, "enterprise_id": r["enterprise_id"], "step_no": s["step_no"],
                            "approver_uid": s["approver_uid"], "age_s": (_now() - st).total_seconds(),
                            "since_remind_s": None if s["reminded_at"] is None
                            else (_now() - s["reminded_at"]).total_seconds()})
            return out
        if sql.startswith(f"SELECT {ac.LIST_COLS} FROM approval_requests") and (
                "assignee_uid=$" in sql or "requester_uid = ANY" in sql or "assignee_uid = ANY(" in sql):
            self._rec(sql, a)
            rows = [dict(r) for _, r in sorted(db.tickets.items(), reverse=True) if not r["is_test"]]
            args = list(a)
            if "enterprise_id=$1" in sql:
                e = args.pop(0)
                rows = [r for r in rows if r["enterprise_id"] == e]
            if "assignee_uid=$" in sql:
                rows = [r for r in rows if r["status"] == "PENDING" and r["route_mode"] == "chain"
                        and r["assignee_uid"] == args[0]]
            elif "assignee_uid = ANY(" in sql:     # 代批人「待我审批」（委托人们的单 + 老板层）
                want = set(args[0])
                rows = [r for r in rows if r["status"] == "PENDING" and (
                    (r["route_mode"] == "chain" and r["assignee_uid"] in want)
                    or ("assignee_uid IS NULL" in sql and r["assignee_uid"] is None))]
            else:
                rows = [r for r in rows if r["requester_uid"] in args[0] or (r["requester"] and r["requester"] in args[1])]
            cols = _select_cols(sql)
            return [db.out(r, cols) for r in rows]   # type: ignore[misc]
        if "FROM monitor_acks" in sql:
            self._rec(sql, a)
            return []
        if sql.startswith(_LIST_HEAD) or sql.startswith("(" + _LIST_HEAD):
            self._rec(sql, a)
            rows = [dict(r) for _, r in sorted(db.tickets.items(), reverse=True) if not r["is_test"]]
            args = list(a)
            if "enterprise_id=$1" in sql:
                e = args.pop(0)
                rows = [r for r in rows if r["enterprise_id"] == e]
            if "status=$" in sql:
                rows = [r for r in rows if r["status"] == args[0]]
            cols = _select_cols(sql)
            return [db.out(r, cols) for r in rows]   # type: ignore[misc]
        if sql.startswith("SELECT ticket_id, requester_uid, payload->>'resume_state'"):
            self._rec(sql, a)
            return [{"ticket_id": t, "requester_uid": db.tickets[t]["requester_uid"], "resume_state": None,
                     "executed": False, "exec_error": False, "exec_started": False} for t in a[0] if t in db.tickets]
        if sql.startswith("SELECT * FROM approval_requests WHERE chat_id=$1 AND status='APPROVED'"):
            self._rec(sql, a)
            return [db.out(r) for _, r in sorted(db.tickets.items(), reverse=True)   # type: ignore[misc]
                    if r["chat_id"] == a[0] and r["status"] == "APPROVED"]
        if sql.startswith("SELECT user_id, name FROM app_users WHERE user_id = ANY") or \
                sql.startswith("SELECT feishu_open_id, name FROM app_users") or \
                sql.startswith("SELECT wecom_userid, name FROM app_users"):
            self._rec(sql, a)
            if sql.startswith("SELECT user_id"):
                return [{"user_id": u, "name": db.users[u]["name"]} for u in a[0] if u in db.users]
            return []
        if "FROM audit_log" in sql:
            self._rec(sql, a)
            return self._audit(sql, a)
        return await super().fetch(sql, *a)

    def _audit(self, sql: str, a: tuple[Any, ...]) -> list[dict[str, Any]]:
        days = int(a[0])
        since = _now() - timedelta(days=days)
        rows = [r for r in self.db.audit_rows if r["ts"] >= since]
        if "= ANY($3::text[])" in sql:
            rows = [r for r in rows if r["operator"] in a[2]]
        if sql == team_api.SQL_APPROVALS:
            rows = [r for r in rows if r["event"] == "approval_submitted" and r["operator"] in a[1]]
            cnt: dict[str, int] = {}
            for r in rows:
                cnt[r["operator"]] = cnt.get(r["operator"], 0) + 1
            return [{"op": k, "cnt": v} for k, v in cnt.items()]
        if "event = ANY($2::text[])" in sql:
            rows = [r for r in rows if r["event"] in a[1]]
            grp: dict[tuple[str, str], list[dict[str, Any]]] = {}
            for r in rows:
                grp.setdefault((r["operator"], r["event"]), []).append(r)
            return [{"op": k[0], "event": k[1], "cnt": len(v), "last_ts": max(x["ts"] for x in v)}
                    for k, v in grp.items()]
        if "event = $2" in sql:
            rows = [r for r in rows if r["event"] == a[1]]
            g2: dict[str, list[dict[str, Any]]] = {}
            for r in rows:
                g2.setdefault(r["operator"], []).append(r)
            return [{"op": k, "cnt": len(v), "active_days": len({x["ts"].date() for x in v})} for k, v in g2.items()]
        raise AssertionError(f"内存库不认这条留痕查询：{sql[:120]}")


class Sink:
    """通知全收在这里（通知中心 / 老板通知 / 飞书私信 / 企业微信私信 / 版本戳）。"""

    def __init__(self) -> None:
        self.web: list[tuple[int | None, str]] = []
        self.oncall: list[str] = []
        self.dm: list[tuple[str, str]] = []
        self.wecom: list[tuple[str, str]] = []
        self.rev: list[Any] = []
        self.notified: list[dict[str, Any]] = []

    def web_to(self, uid: int) -> list[str]:
        return [t for u, t in self.web if u == uid]


def install(monkeypatch: Any, db: ChainDB | None = None) -> tuple[ChainDB, Sink]:
    """内存库 + 通知替身：approval_gate / db_client 都走这一个库；通知只记不发；租户按会话号认企业（单租户）。"""
    from poc_pharma.db import db_client
    from poc_pharma.feishu import group_post
    from poc_pharma.shared import ops_notify, secretary_outbox, tenant
    from poc_pharma.wecom import client as wc
    from poc_pharma.wecom import service as ws
    db = db or ChainDB()
    fk.install(monkeypatch, db)
    sink = Sink()

    @asynccontextmanager
    async def _conn(dsn: str | None = None) -> Any:
        if db.fail:
            raise ConnectionError("db down")
        yield ChainConn(db)

    async def _notify_secretary(text: str, from_agent: str = "team", eid: Any = None, **kw: Any) -> bool:
        sink.web.append((kw.get("to_uid"), text))
        return True

    async def _oncall(text: str, eid: Any = None, **kw: Any) -> bool:
        sink.oncall.append(text)
        return True

    async def _dm(open_id: str, text: str, default_persona: str = "orchestrator") -> bool:
        sink.dm.append((open_id, text))
        return True

    async def _wsend(userid: str, text: str) -> bool:
        sink.wecom.append((userid, text))
        return True

    async def _rev(eid: Any) -> None:
        sink.rev.append(eid)

    async def _hint(*a: Any, **k: Any) -> str:
        return ""

    async def _eid(chat_id: Any = None, operator: Any = None) -> Any:
        return tenant.eid_from_chat_id(chat_id) or 1

    async def _same(text: str) -> str:
        return text

    async def _notify_req(row: dict, **kw: Any) -> bool:
        sink.notified.append({"ticket": row.get("ticket_id"), "status": row.get("status"),
                              **{k: kw.get(k) for k in ("approved", "by", "by_uid")}})
        return True

    async def _members(eid: Any) -> list[dict[str, Any]]:
        return [dict(u) for u in db.users.values() if u["enterprise_id"] == eid]

    monkeypatch.setattr(db_client, "get_connection", _conn)
    monkeypatch.setattr(ag, "get_connection", _conn)
    monkeypatch.setattr(ag, "_schema_ready", True)
    monkeypatch.setattr(ag, "_bump_rev", _rev)
    monkeypatch.setattr(ag, "decide_hint", _hint)
    monkeypatch.setattr(secretary_outbox, "notify_secretary", _notify_secretary)
    monkeypatch.setattr(ops_notify, "notify_oncall", _oncall)
    monkeypatch.setattr(group_post, "dm_user", _dm)
    monkeypatch.setattr(wc, "send_text", _wsend)
    monkeypatch.setattr(ws, "configured", lambda: True)
    monkeypatch.setattr(tenant, "current_eid", _eid)
    monkeypatch.setattr(ac, "_scrub", _same)
    monkeypatch.setattr(ag, "notify_requester", _notify_req)
    from poc_pharma.shared import webauth
    monkeypatch.setattr(webauth, "list_enterprise_members", _members)
    monkeypatch.setenv("APPROVAL_GATE", "1")
    return db, sink
