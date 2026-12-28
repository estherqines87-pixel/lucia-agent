"""组织架构（代批 / 临时破例 / 管理员 / 下发）测试用的内存库：在额度内存库（_quota_fakedb）上加 capability_policy、
approval_delegations、temp_exceptions、org_admins 与 新加的审批步语句。认不出的语句照旧直接报错（新 SQL 忘了登记会立刻
发现）。"""
from __future__ import annotations

import copy
import itertools
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from poc_pharma.shared import approval_chain as ac
from poc_pharma.shared import approval_gate as ag
from poc_pharma.shared import capability_policy as cp
from poc_pharma.shared import delegation as dg
from poc_pharma.shared import org_grants as og
from poc_pharma.shared import quota_gate as qg
from poc_pharma.shared import quota_policy as qp
from poc_pharma.shared import temp_exceptions as te
from poc_pharma.tests.unit import _approval_fakedb as afk
from poc_pharma.tests.unit import _org_fakedb as fk
from poc_pharma.tests.unit import _quota_fakedb as qfk


def _now() -> datetime:
    return datetime.now(UTC)


class P4DB(qfk.QuotaDB):
    def __init__(self) -> None:
        super().__init__()
        self.caps: dict[tuple[int, str, str], dict[str, Any]] = {}
        self.delegs: dict[int, dict[str, Any]] = {}
        self.excs: dict[int, dict[str, Any]] = {}
        self.admins: dict[tuple[int, int], dict[str, Any]] = {}
        self._dseq = itertools.count(1)
        self._eseq = itertools.count(11)

    def state(self) -> Any:
        return (super().state(), copy.deepcopy((self.caps, self.delegs, self.excs, self.admins)))

    def restore(self, st: Any) -> None:
        super().restore(st[0])
        self.caps, self.delegs, self.excs, self.admins = copy.deepcopy(st[1])


_CP_DELETE = "DELETE FROM capability_policy WHERE enterprise_id=$1 AND subject=$2 AND group_key=$3"


def _upd(n: int, verb: str = "UPDATE") -> str:
    return f"{verb} {n}"


class P4Conn(qfk.QuotaConn):
    db: P4DB

    # ── execute ──────────────────────────────────────────────────────────────────────────
    async def execute(self, sql: str, *a: Any) -> str:
        db = self.db
        if sql in cp._DDL or sql in og._DDL:
            self._rec(sql, a)
            return "OK"
        if sql == cp.SQL_UPSERT:
            self._rec(sql, a)
            db.writes.append((sql, a))
            db.caps[(a[0], a[1], a[2])] = {"allowed": bool(a[3]), "updated_by": a[4], "granted_by_uid": a[5]}
            return "INSERT 0 1"
        if sql == _CP_DELETE:                 # capability_policy.set_rule 清掉一条（allowed=None）
            self._rec(sql, a)
            return _upd(1 if db.caps.pop((a[0], a[1], a[2]), None) is not None else 0, "DELETE")
        if sql in (og.SQL_CAP_DEL_BY, og.SQL_QUOTA_DEL_BY):
            self._rec(sql, a)
            tbl = db.caps if sql == og.SQL_CAP_DEL_BY else db.quota
            ks = [k for k, v in tbl.items() if k[0] == a[0] and v.get("granted_by_uid") == a[1]]
            for k in ks:
                del tbl[k]
            return _upd(len(ks), "DELETE")
        if sql in (og.SQL_CAP_DEL_TO, og.SQL_QUOTA_DEL_TO):
            self._rec(sql, a)
            tbl = db.caps if sql == og.SQL_CAP_DEL_TO else db.quota
            ks = [k for k, v in tbl.items() if k[0] == a[0] and k[1] == a[1] and v.get("granted_by_uid") is not None]
            for k in ks:
                del tbl[k]
            return _upd(len(ks), "DELETE")
        if sql == og.SQL_QUOTA_DEL_USER_ALL:
            self._rec(sql, a)
            ks = [k for k in db.quota if k[1] == a[0]]
            for k in ks:
                del db.quota[k]
            return _upd(len(ks), "DELETE")
        if sql == og.SQL_ADMIN_UPSERT:
            self._rec(sql, a)
            db.admins[(a[0], a[1])] = {"enterprise_id": a[0], "user_id": a[1], "scope": json.loads(a[2]),
                                       "created_by_uid": a[3], "created_at": _now(), "revoked_at": None}
            return "INSERT 0 1"
        if sql == og.SQL_ADMIN_REVOKE:
            self._rec(sql, a)
            r = db.admins.get((a[0], a[1]))
            if r and r["revoked_at"] is None:
                r["revoked_at"] = _now()
                return "UPDATE 1"
            return "UPDATE 0"
        if sql == og.SQL_ADMIN_REVOKE_ALL:
            self._rec(sql, a)
            n = 0
            for r in db.admins.values():
                if r["user_id"] == a[0] and r["revoked_at"] is None:
                    r["revoked_at"] = _now()
                    n += 1
            return _upd(n)
        if sql == ac.SQL_STEP_DECIDE_DELEG:
            self._rec(sql, a)
            s = db.steps.get((a[0], a[1]))
            if s is None or s["decision"] != "pending":
                return "UPDATE 0"
            s.update(decision=a[2], acting_uid=a[3], comment=a[4], delegation_id=a[5], decided_at=_now())
            return "UPDATE 1"
        if sql == ac.SQL_FINAL_CUR_DELEG:
            self._rec(sql, a)
            pend = [s for s in db.steps_of(a[0]) if s["decision"] == "pending"]
            if pend:
                db.steps[(a[0], pend[0]["step_no"])].update(decision=a[1], acting_uid=a[2], comment=a[3],
                                                             delegation_id=a[4], decided_at=_now())
            return "UPDATE 1"
        if sql == ag.SQL_MEASURE_SET:
            self._rec(sql, a)
            t = db.tickets.get(a[0])
            if t and t["route_mode"] != "chain":
                t["measure"] = json.loads(a[1])
            return "UPDATE 1"
        if sql == ac.SQL_LEGACY_DELEG_STEP:
            self._rec(sql, a)
            if (a[0], 1) not in db.steps:
                db.steps[(a[0], 1)] = {"ticket_id": a[0], "step_no": 1, "approver_uid": None, "acting_uid": a[1],
                                       "delegation_id": a[2], "power": None, "decision": a[3], "comment": a[4],
                                       "started_at": _now(), "reminded_at": None, "decided_at": _now()}
            return "INSERT 0 1"
        return await super().execute(sql, *a)

    # ── fetchval ─────────────────────────────────────────────────────────────────────────
    async def fetchval(self, sql: str, *a: Any) -> Any:
        db = self.db
        if sql == dg.SQL_INSERT:
            self._rec(sql, a)
            if a[1] == a[2] or a[4] <= a[3]:
                raise RuntimeError("check violation")
            if any(d["enterprise_id"] == a[0] and d["delegator_uid"] == a[1] and d["revoked_at"] is None
                   for d in db.delegs.values()):
                raise fk.UniqueViolationError("uq_delegation_active")
            did = next(db._dseq)
            db.delegs[did] = {"delegation_id": did, "enterprise_id": a[0], "delegator_uid": a[1], "delegate_uid": a[2],
                              "starts_at": a[3], "ends_at": a[4], "caps": json.loads(a[5]), "allow_unmeasured": a[6],
                              "created_by_uid": a[7], "created_at": _now(), "revoked_at": None, "revoked_by": "",
                              "revoke_reason": ""}
            return did
        if sql == dg.SQL_EXTEND:
            self._rec(sql, a)
            d = db.delegs.get(a[0])
            if d is None or d["enterprise_id"] != a[1] or d["revoked_at"] is not None:
                return None
            if a[2] <= d["starts_at"]:
                raise RuntimeError("check violation")
            d["ends_at"] = a[2]
            return d["delegation_id"]
        if sql == te.SQL_INSERT:
            self._rec(sql, a)
            if a[1] == a[2]:
                raise RuntimeError("check violation")
            eid_ = next(db._eseq)
            db.excs[eid_] = {"exception_id": eid_, "enterprise_id": a[0], "grantee_uid": a[1], "granter_uid": a[2],
                             "chat_id": a[3], "kind": a[4], "key": a[5],
                             "value": Decimal(str(a[6])) if a[6] is not None else None, "from_ticket": a[7],
                             "reason": a[8], "max_uses": a[9], "used_count": 0, "created_at": _now(),
                             "expires_at": a[10], "revoked_at": None, "revoked_by": ""}
            return eid_
        if sql == og.SQL_USER_ENT:
            self._rec(sql, a)
            u = db.users.get(a[0])
            return u["enterprise_id"] if u else None
        if sql in (og.SQL_CAP_DEL_ROW, og.SQL_QUOTA_DEL_ROW):    # DELETE … AND granted_by_uid=$4 RETURNING 项
            self._rec(sql, a)
            tbl = db.caps if sql == og.SQL_CAP_DEL_ROW else db.quota
            v = tbl.get((a[0], a[1], a[2]))
            if v is None or v.get("granted_by_uid") != a[3]:
                return None
            del tbl[(a[0], a[1], a[2])]
            return a[2]
        return await super().fetchval(sql, *a)

    # ── fetchrow ─────────────────────────────────────────────────────────────────────────
    async def fetchrow(self, sql: str, *a: Any) -> Any:
        db = self.db
        if sql == og.SQL_USER_ONE:
            self._rec(sql, a)
            u = db.users.get(a[0])
            return {k: u[k] for k in ("user_id", "enterprise_id", "role", "status", "name")} if u else None
        if sql == dg.SQL_GET:
            self._rec(sql, a)
            d = db.delegs.get(a[0])
            return dict(d) if d else None
        if sql == te.SQL_GET:
            self._rec(sql, a)
            e = db.excs.get(a[0])
            return dict(e) if e else None
        if sql == te.SQL_CLAIM:
            self._rec(sql, a)
            e = db.excs.get(a[0])
            if e is None or e["revoked_at"] is not None or e["expires_at"] <= _now() or (
                    e["max_uses"] is not None and e["used_count"] >= e["max_uses"]):
                return None
            e["used_count"] += 1
            return {"used_count": e["used_count"], "max_uses": e["max_uses"]}
        if sql == ac.SQL_DECIDED_STEP:
            self._rec(sql, a)
            st = [s for s in db.steps_of(a[0]) if s["decision"] in ("approved", "rejected")]
            if not st:
                return None
            s = st[-1]
            u = db.users.get(s["acting_uid"]) if s["acting_uid"] is not None else None
            return {"acting_uid": s["acting_uid"], "role": u["role"] if u else None}
        if sql == qg.SQL_MARGIN_TICKET:
            self._rec(sql, a)
            t = db.tickets.get(a[0])
            return db.out(t, ["ticket_id", "chat_id", "status", "route_mode", "measure", "task_text"]) if t else None
        if sql.startswith("UPDATE approval_requests SET payload = COALESCE(payload, '{}'::jsonb) "
                          "|| jsonb_build_object('resume_swept_at'"):
            self._rec(sql, a)
            t = db.tickets.get(a[0])
            p = t.get("payload") or {} if t else {}
            if t is None or t["status"] != "APPROVED" or "resume_state" in p or "resume_swept_at" in p:
                return None
            t["payload"] = {**p, "resume_swept_at": _now().isoformat()}
            return db.out(t)
        return await super().fetchrow(sql, *a)

    # ── fetch ────────────────────────────────────────────────────────────────────────────
    async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
        db = self.db
        if sql == cp.SQL_ALL:
            self._rec(sql, a)
            return [{"enterprise_id": k[0], "subject": k[1], "group_key": k[2], "allowed": v["allowed"],
                     "granted_by_uid": v["granted_by_uid"]} for k, v in db.caps.items()]
        if sql == "SELECT user_id, feishu_open_id FROM app_users WHERE COALESCE(feishu_open_id,'')<>''":
            self._rec(sql, a)
            return [{"user_id": u["user_id"], "feishu_open_id": u["feishu_open_id"]} for u in db.users.values()
                    if u.get("feishu_open_id")]
        if sql == og.SQL_DELEG_LIVE:
            self._rec(sql, a)
            return [dict(d) for d in db.delegs.values() if d["revoked_at"] is None]
        if sql == og.SQL_EXC_RECENT:
            self._rec(sql, a)
            cut = _now() - timedelta(days=og.EXC_RECENT_DAYS)
            return [dict(e) for e in db.excs.values() if e["revoked_at"] is None or e["revoked_at"] > cut]
        if sql == og.SQL_ADMINS_LIVE:
            self._rec(sql, a)
            return [{k: r[k] for k in ("enterprise_id", "user_id", "scope", "created_by_uid", "created_at")}
                    for r in db.admins.values() if r["revoked_at"] is None]
        if sql == og.SQL_ADMINS_OF:
            self._rec(sql, a)
            return [dict(r) for k, r in sorted(db.admins.items()) if k[0] == a[0]]
        if sql == og.SQL_USERS_IN:
            self._rec(sql, a)
            return [{"user_id": u["user_id"], "enterprise_id": u["enterprise_id"], "role": u["role"],
                     "status": u["status"], "name": u["name"], "feishu_open_id": u.get("feishu_open_id") or ""}
                    for u in db.users.values() if u["enterprise_id"] in a[0]]
        if sql == og.SQL_WECOM_IN:
            self._rec(sql, a)
            return [{"user_id": u["user_id"], "wecom_userid": u["wecom_userid"]} for u in db.users.values()
                    if u["enterprise_id"] in a[0] and u.get("wecom_userid")]
        if sql in (og.SQL_CAP_DEL_BY_ALL, og.SQL_QUOTA_DEL_BY_ALL):     # 删账户：DELETE … RETURNING 删了哪些
            self._rec(sql, a)
            cap = sql == og.SQL_CAP_DEL_BY_ALL
            tbl = db.caps if cap else db.quota
            out = []
            for k in [k for k, v in tbl.items() if v.get("granted_by_uid") == a[0]]:
                v = tbl.pop(k)
                out.append({"enterprise_id": k[0], "subject": k[1], "group_key" if cap else "item_key": k[2],
                            **({"allowed": v["allowed"]} if cap else {"limit_value": v["limit_value"]})})
            return out
        if sql == og.SQL_CAP_GRANTED_OF:
            self._rec(sql, a)
            return [{"enterprise_id": k[0], "subject": k[1], "group_key": k[2], "allowed": v["allowed"],
                     "granted_by_uid": v["granted_by_uid"]} for k, v in db.caps.items()
                    if k[0] == a[0] and v["granted_by_uid"] is not None]
        if sql == og.SQL_QUOTA_GRANTED_OF:
            self._rec(sql, a)
            return [{"enterprise_id": k[0], "subject": k[1], "item_key": k[2], "limit_value": v["limit_value"],
                     "granted_by_uid": v["granted_by_uid"]} for k, v in db.quota.items()
                    if k[0] == a[0] and v.get("granted_by_uid") is not None]
        # 代批
        if sql == dg.SQL_LIST:
            self._rec(sql, a)
            return [dict(d) for _, d in sorted(db.delegs.items(), reverse=True) if d["enterprise_id"] == a[0]]
        if sql in (dg.SQL_REVOKE_ID, dg.SQL_REVOKE_DELEGATOR, dg.SQL_REVOKE_DELEGATE, dg.SQL_REVOKE_CREATOR):
            self._rec(sql, a)
            col = {dg.SQL_REVOKE_ID: "delegation_id", dg.SQL_REVOKE_DELEGATOR: "delegator_uid",
                   dg.SQL_REVOKE_DELEGATE: "delegate_uid", dg.SQL_REVOKE_CREATOR: "created_by_uid"}[sql]
            out = []
            for d in db.delegs.values():
                if d[col] == a[0] and d["enterprise_id"] == a[1] if sql == dg.SQL_REVOKE_ID else \
                        d["enterprise_id"] == a[0] and d[col] == a[1]:
                    if d["revoked_at"] is None:
                        d.update(revoked_at=_now(), revoked_by=a[2], revoke_reason=a[3])
                        out.append({k: d[k] for k in ("delegation_id", "delegator_uid", "delegate_uid", "enterprise_id")})
            return out
        if sql == dg.SQL_REVOKE_USER_ALL:
            self._rec(sql, a)
            out = []
            for d in db.delegs.values():
                if a[0] in (d["delegator_uid"], d["delegate_uid"]) and d["revoked_at"] is None:
                    d.update(revoked_at=_now(), revoked_by="system", revoke_reason="deleted")
                    out.append({k: d[k] for k in ("delegation_id", "delegator_uid", "delegate_uid", "enterprise_id")})
            return out
        if sql in (dg.SQL_EXPIRE, dg.SQL_EXPIRE_ONE_DELEGATOR):
            self._rec(sql, a)
            out = []
            for d in db.delegs.values():
                if d["revoked_at"] is None and d["ends_at"] <= _now() and (
                        sql == dg.SQL_EXPIRE or (d["enterprise_id"] == a[0] and d["delegator_uid"] == a[1])):
                    d.update(revoked_at=_now(), revoked_by="system", revoke_reason="expired")
                    out.append({k: d[k] for k in ("delegation_id", "delegator_uid", "delegate_uid", "enterprise_id")})
            return out
        # 临时破例
        if sql == te.SQL_LIST:
            self._rec(sql, a)
            return [dict(e) for _, e in sorted(db.excs.items(), reverse=True) if e["enterprise_id"] == a[0]]
        if sql in (te.SQL_REVOKE_ONE, te.SQL_REVOKE_GRANTEE, te.SQL_REVOKE_GRANTER):
            self._rec(sql, a)
            out = []
            for e in db.excs.values():
                hit = (e["exception_id"] == a[0] and e["enterprise_id"] == a[1]) if sql == te.SQL_REVOKE_ONE else (
                    e["enterprise_id"] == a[0] and e["grantee_uid" if sql == te.SQL_REVOKE_GRANTEE else "granter_uid"] == a[1])
                if hit and e["revoked_at"] is None:
                    e.update(revoked_at=_now(), revoked_by=a[2])
                    out.append({"exception_id": e["exception_id"]})
            return out
        if sql == te.SQL_REVOKE_USER_ALL:
            self._rec(sql, a)
            out = []
            for e in db.excs.values():
                if a[0] in (e["grantee_uid"], e["granter_uid"]) and e["revoked_at"] is None:
                    e.update(revoked_at=_now(), revoked_by="system:deleted")
                    out.append({k: e[k] for k in ("exception_id", "enterprise_id", "grantee_uid", "granter_uid", "kind",
                                                  "key", "value")})
            return out
        if sql == te.SQL_EXPIRE:
            self._rec(sql, a)
            out = []
            for e in db.excs.values():
                if e["revoked_at"] is None and e["expires_at"] <= _now():
                    e.update(revoked_at=_now(), revoked_by="system:expired")
                    out.append({k: e[k] for k in ("exception_id", "enterprise_id", "grantee_uid", "granter_uid", "kind",
                                                  "key", "used_count")})
            return out
        # 审批：代批人的「待我审批」/ 委托人手里在等的单 / 补续办巡检
        if sql.startswith(f"SELECT {ac.LIST_COLS} FROM approval_requests") and "assignee_uid = ANY(" in sql:
            self._rec(sql, a)
            rows = [dict(r) for _, r in sorted(db.tickets.items(), reverse=True) if not r["is_test"]]
            args = list(a)
            if "enterprise_id=$1" in sql:
                e = args.pop(0)
                rows = [r for r in rows if r["enterprise_id"] == e]
            boss_layer = "OR assignee_uid IS NULL" in sql
            return [r for r in rows if r["status"] == "PENDING" and (
                (r["route_mode"] == "chain" and r["assignee_uid"] in args[0]) or (boss_layer and r["assignee_uid"] is None))]
        if sql == ac.SQL_PENDING_FOR:
            self._rec(sql, a)
            return [{"ticket_id": t} for t, r in sorted(db.tickets.items()) if r["status"] == "PENDING"
                    and r["route_mode"] == "chain" and r["assignee_uid"] == a[0] and not r["is_test"]]
        if sql.startswith("SELECT ticket_id FROM approval_requests WHERE status='APPROVED' AND agent <> ALL"):
            self._rec(sql, a)
            return [{"ticket_id": t} for t, r in sorted(db.tickets.items()) if r["status"] == "APPROVED"
                    and r["agent"] not in a[0] and r["chat_id"] and not r["is_test"]
                    and not ({"resume_state", "resume_swept_at"} & set(r.get("payload") or {}))]
        return await super().fetch(sql, *a)


class Redis2(fk.FakeRedis):
    async def set(self, k: str, v: Any, ex: int | None = None) -> bool:
        self.kv[k] = v
        return True

    async def delete(self, k: str) -> int:
        return 1 if self.kv.pop(k, None) is not None else 0


def install(monkeypatch: Any, db: P4DB | None = None) -> tuple[P4DB, afk.Sink, Redis2]:
    """内存库 + 通知替身 + 各模块的缓存库 / 进程缓存清空（含能力权限缓存）。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import org, webauth
    db = db or P4DB()
    _, sink, _old = qfk.install(monkeypatch, db)
    redis = Redis2()

    @asynccontextmanager
    async def _conn(dsn: str | None = None) -> Any:
        if db.fail:
            raise ConnectionError("db down")
        yield P4Conn(db)

    async def _r() -> Redis2:
        return redis

    monkeypatch.setattr(db_client, "get_connection", _conn)
    monkeypatch.setattr(ag, "get_connection", _conn)
    for mod in (qp, org, og, cp):
        monkeypatch.setattr(mod, "_redis", _r)
    monkeypatch.setattr(webauth, "_get_redis", _r)
    monkeypatch.setitem(og._READY, "ok", False)
    reset_caches()
    return db, sink, redis


def reset_caches() -> None:
    from poc_pharma.shared import org
    for c in (qp._CACHE, qp._USERS, qp._IDS, org._CACHE, cp._CACHE, cp._GRANTED, cp._OID_UID):
        c.clear()
    og._S.update(deleg={}, exc={}, admins={}, users={}, ids={})
    te._LOCAL_USED.clear()
    for v in (qp._VER, org._VER, og._VER, cp._VER):
        v.update(ver=None, checked=0.0, loaded=0.0)
