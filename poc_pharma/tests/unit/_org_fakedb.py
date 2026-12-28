"""组织架构测试用的内存版数据库（只认 shared/org、shared/org_import、org_api 里登记的 SQL 常量）。

不连真 Postgres（conftest 密闭）。认不出的语句直接报错——新加 SQL 忘了在这里登记会立刻发现。
外键 / 唯一索引按迁移 0030 的约束检查；事务失败整段回滚（与真库同语义）。所有写进来的参数都记在 `writes` 里，
测试用它 grep「库里有没有手机 / 邮箱明文」。
"""
from __future__ import annotations

import copy
import itertools
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from poc_pharma import org_api
from poc_pharma.shared import org
from poc_pharma.shared import org_import as oi


class UniqueViolationError(Exception):
    pass


class ForeignKeyViolationError(Exception):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


class FakeDB:
    def __init__(self) -> None:
        self.depts: dict[int, dict[str, Any]] = {}
        self.people: dict[int, dict[str, Any]] = {}
        self.settings: dict[int, dict[str, Any]] = {}
        self.batches: dict[int, dict[str, Any]] = {}
        self.templates: dict[tuple[int, str], dict[str, Any]] = {}
        self.users: dict[int, dict[str, Any]] = {}
        self.enterprises: dict[int, str] = {}
        self.audit: list[dict[str, Any]] = []
        self.writes: list[tuple[str, tuple[Any, ...]]] = []
        self.all_sql: list[str] = []
        self.fail = False
        self._seq = {k: itertools.count(1) for k in ("dept", "person", "batch")}

    # ── 账号表（测试摆数据用·模块代码只 SELECT）──
    def add_user(self, uid: int, eid: int, account: str, name: str, role: str = "sales",
                 status: str = "active") -> None:
        self.users[uid] = {"user_id": uid, "enterprise_id": eid, "account": account, "name": name, "role": role,
                           "status": status}

    def state(self) -> Any:
        return copy.deepcopy((self.depts, self.people, self.settings, self.batches, self.templates))

    def restore(self, st: Any) -> None:
        self.depts, self.people, self.settings, self.batches, self.templates = copy.deepcopy(st)

    # ── 约束 ──
    def _check_dept_unique(self, did: int | None, row: dict[str, Any]) -> None:
        if row.get("archived_at") is not None:
            return
        for k, d in self.depts.items():
            if k != did and d["enterprise_id"] == row["enterprise_id"] and d.get("archived_at") is None \
                    and (d["parent_id"] or 0) == (row["parent_id"] or 0) and d["name"] == row["name"]:
                raise UniqueViolationError("uq_org_dept_name")

    def _check_person(self, pid: int | None, row: dict[str, Any]) -> None:
        if row["user_id"] is not None:
            for k, p in self.people.items():
                if k != pid and p["enterprise_id"] == row["enterprise_id"] and p["user_id"] == row["user_id"]:
                    raise UniqueViolationError("uq_org_people_user")
        for c in ("manager_person_id", "dotted_person_id"):
            if row[c] is not None and row[c] not in self.people and row[c] != pid:
                raise ForeignKeyViolationError(c)
        if row["dept_id"] is not None and row["dept_id"] not in self.depts:
            raise ForeignKeyViolationError("dept_id")


class FakeConn:
    def __init__(self, db: FakeDB) -> None:
        self.db = db

    def transaction(self) -> Any:
        db = self.db

        @asynccontextmanager
        async def _tx() -> Any:
            st = db.state()
            try:
                yield
            except BaseException:
                db.restore(st)
                raise
        return _tx()

    def _rec(self, sql: str, args: tuple[Any, ...]) -> None:
        if self.db.fail:
            raise ConnectionError("db down")
        self.db.all_sql.append(sql)

    async def execute(self, sql: str, *args: Any) -> str:
        self._rec(sql, args)
        db = self.db
        if sql in org._DDL or sql == org.SQL_LOCK:
            return "OK"
        db.writes.append((sql, args))
        if sql == org.SQL_DEPT_UPDATE:
            did, eid = args[0], args[1]
            d = db.depts.get(did)
            if d is None or d["enterprise_id"] != eid:
                return "UPDATE 0"
            new = {**d, "name": args[2], "parent_id": args[3], "head_person_id": args[4], "sort_no": args[5],
                   "source": args[6], "ext_path": args[7], "archived_at": args[8], "updated_at": _now()}
            if new["parent_id"] is not None and new["parent_id"] not in db.depts:
                raise ForeignKeyViolationError("parent_id")
            db._check_dept_unique(did, new)
            db.depts[did] = new
            return "UPDATE 1"
        if sql == org.SQL_DEPT_DELETE:
            did, eid = args
            if did in db.depts and db.depts[did]["enterprise_id"] == eid:
                if any(p["dept_id"] == did for p in db.people.values()) or any(
                        d["parent_id"] == did for d in db.depts.values()):
                    raise ForeignKeyViolationError("dept in use")
                del db.depts[did]
            return "DELETE"
        if sql == org.SQL_PERSON_UPDATE:
            pid, eid = args[0], args[1]
            p = db.people.get(pid)
            if p is None or p["enterprise_id"] != eid:
                return "UPDATE 0"
            cols = org.PERSON_COLS[2:]
            new = {**p, **dict(zip(cols, args[2:], strict=True)), "updated_at": _now()}
            db._check_person(pid, new)
            db.people[pid] = new
            return "UPDATE 1"
        if sql == org.SQL_PERSON_DELETE:
            pid, eid = args
            if pid in db.people and db.people[pid]["enterprise_id"] == eid:
                if any(q["manager_person_id"] == pid or q["dotted_person_id"] == pid
                       for k, q in db.people.items() if k != pid):
                    raise ForeignKeyViolationError("person in use")
                del db.people[pid]
            return "DELETE"
        if sql == org.SQL_SETTINGS_UPSERT:
            eid = args[0]
            db.settings[eid] = dict(zip(org.SETTING_COLS, args[:6], strict=True)) | {"updated_by": args[6]}
            return "INSERT"
        if sql == oi.SQL_BATCH_SAVE:
            bid, eid = args[0], args[1]
            b = db.batches.get(bid)
            if b is None or b["enterprise_id"] != eid:
                return "UPDATE 0"
            b.update(column_map=args[2], preview_enc=args[3], summary=args[4], before_enc=args[5], status=args[6],
                     applied_by_uid=args[7], applied_at=args[8])
            return "UPDATE 1"
        if sql == oi.SQL_TPL_UPSERT:
            db.templates[(args[0], args[1])] = {"column_map": args[2]}
            return "INSERT"
        raise AssertionError(f"内存库不认这条语句：{sql[:120]}")

    async def fetchval(self, sql: str, *args: Any) -> Any:
        self._rec(sql, args)
        db = self.db
        if sql == org.SQL_DEPT_INSERT:
            db.writes.append((sql, args))
            row = {"enterprise_id": args[0], "name": args[1], "parent_id": args[2], "head_person_id": args[3],
                   "sort_no": args[4], "source": args[5], "ext_path": args[6], "archived_at": args[7]}
            if row["parent_id"] is not None and row["parent_id"] not in db.depts:
                raise ForeignKeyViolationError("parent_id")
            db._check_dept_unique(None, row)
            did = next(db._seq["dept"])
            db.depts[did] = {"dept_id": did, **row, "created_at": _now(), "updated_at": _now()}
            return did
        if sql == org.SQL_PERSON_INSERT:
            db.writes.append((sql, args))
            row = {"enterprise_id": args[0], **dict(zip(org.PERSON_COLS[2:], args[1:], strict=True))}
            db._check_person(None, row)
            pid = next(db._seq["person"])
            db.people[pid] = {"person_id": pid, **row, "created_at": _now(), "updated_at": _now()}
            return pid
        if sql == oi.SQL_BATCH_INSERT:
            db.writes.append((sql, args))
            bid = next(db._seq["batch"])
            db.batches[bid] = {"batch_id": bid, "enterprise_id": args[0], "platform": args[1], "filename_enc": args[2],
                               "file_sha256": args[3], "column_map": args[4], "preview_enc": args[5],
                               "summary": args[6], "before_enc": "", "status": "preview", "created_by_uid": args[7],
                               "applied_by_uid": None, "created_at": _now(), "applied_at": None}
            return bid
        if sql == oi.SQL_BATCH_BY_SHA:
            hits = [b for b in db.batches.values() if b["enterprise_id"] == args[0] and b["file_sha256"] == args[1]
                    and b["status"] == "preview"]
            return max(hits, key=lambda b: b["batch_id"])["batch_id"] if hits else None
        if sql == oi.SQL_ENT_NAME:
            return db.enterprises.get(args[0])
        raise AssertionError(f"内存库不认这条语句：{sql[:120]}")

    async def fetchrow(self, sql: str, *args: Any) -> Any:
        self._rec(sql, args)
        db = self.db
        if sql == org.SQL_SETTINGS_OF:
            s = db.settings.get(args[0])
            return dict(s) if s else None
        if sql == oi.SQL_BATCH_GET:
            b = db.batches.get(args[0])
            return dict(b) if b and b["enterprise_id"] == args[1] else None
        if sql == oi.SQL_TPL_GET:
            t = db.templates.get((args[0], args[1]))
            return dict(t) if t else None
        raise AssertionError(f"内存库不认这条语句：{sql[:120]}")

    async def fetch(self, sql: str, *args: Any) -> list[dict[str, Any]]:
        self._rec(sql, args)
        db = self.db
        if sql == org.SQL_DEPTS_OF:
            return [dict(d) for d in db.depts.values() if d["enterprise_id"] == args[0]]
        if sql == org.SQL_PEOPLE_OF:
            return [dict(p) for p in db.people.values() if p["enterprise_id"] == args[0]]
        if sql == org.SQL_ALL_DEPTS:
            return [dict(d) for d in db.depts.values()]
        if sql == org.SQL_ALL_PEOPLE:
            return [dict(p) for p in db.people.values()]
        if sql == org.SQL_ALL_SETTINGS:
            return [dict(s) for s in db.settings.values()]
        if sql == org.SQL_USERS_OF:
            return [{k: u[k] for k in ("user_id", "name", "role", "status")} for u in db.users.values()
                    if u["enterprise_id"] == args[0]]
        if sql == org.SQL_USER_FLAGS:
            return [{k: u[k] for k in ("user_id", "enterprise_id", "role", "status")} for u in db.users.values()
                    if u["role"] == "boss" or u["status"] == "disabled"]
        if sql == org.SQL_PEOPLE_OF_USER:
            return [{"person_id": p["person_id"], "enterprise_id": p["enterprise_id"]} for p in db.people.values()
                    if p["user_id"] == args[0]]
        if sql == oi.SQL_USER_ACCOUNTS:
            return [{k: u[k] for k in ("user_id", "name", "role", "status", "account")} for u in db.users.values()
                    if u["enterprise_id"] == args[0]]
        if sql == oi.SQL_BATCH_LIST:
            rows = sorted((b for b in db.batches.values() if b["enterprise_id"] == args[0]),
                          key=lambda b: -b["batch_id"])[:20]
            return [{**{k: b[k] for k in ("batch_id", "platform", "filename_enc", "status", "summary", "created_at",
                                          "applied_at", "created_by_uid")}, "has_before": b["before_enc"] != ""}
                    for b in rows]
        if sql == oi.SQL_BATCH_BLOBS:
            return [{"batch_id": b["batch_id"], "enterprise_id": b["enterprise_id"]} for b in db.batches.values()
                    if b["preview_enc"] or b["before_enc"]]
        if sql == org_api.SQL_CHANGES:
            out = []
            for a in reversed(db.audit):
                if a["event"].startswith("org_") and str(a["fields"].get("enterprise_id")) == args[0]:
                    out.append({"ts": a["ts"], "event": a["event"], "fields": a["fields"]})
            return out
        raise AssertionError(f"内存库不认这条语句：{sql[:120]}")


class FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}

    async def get(self, k: str) -> Any:
        return self.kv.get(k)

    async def incr(self, k: str) -> int:
        self.kv[k] = int(self.kv.get(k) or 0) + 1
        return int(self.kv[k])


def install(monkeypatch: Any, db: FakeDB | None = None) -> tuple[FakeDB, FakeRedis]:
    """把 db_client.get_connection / 缓存库 / 实例密钥 / 留痕换成内存替身。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import observability
    db = db or FakeDB()
    redis = FakeRedis()

    @asynccontextmanager
    async def _conn(dsn: str | None = None) -> Any:
        if db.fail:
            raise ConnectionError("db down")
        yield FakeConn(db)

    async def _r() -> FakeRedis:
        return redis

    async def _pep() -> str:
        return "test-instance-pepper"

    def _log(event: str, **fields: Any) -> None:
        db.audit.append({"ts": _now(), "event": event, "fields": dict(fields)})
    monkeypatch.setattr(db_client, "get_connection", _conn)
    monkeypatch.setattr(org, "_redis", _r)
    monkeypatch.setattr(oi, "pepper", _pep)
    monkeypatch.setattr(observability, "log_decision", _log)
    monkeypatch.setitem(org._READY, "ok", False)
    org._CACHE.clear()
    org._VER.update(ver=None, checked=0.0, loaded=0.0)
    return db, redis
