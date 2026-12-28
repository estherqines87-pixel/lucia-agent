"""额度（组织架构）测试用的内存库：组织架构 + 审批单 + 审批步复用 _approval_fakedb，这里加 quota_policy 与「额度内自动通
过」那张 CONSUMED 单。认不出的语句照旧直接报错（新 SQL 忘了登记会立刻发现）。"""
from __future__ import annotations

import copy
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from poc_pharma.shared import approval_gate as ag
from poc_pharma.shared import quota_gate as qg
from poc_pharma.shared import quota_policy as qp
from poc_pharma.tests.unit import _approval_fakedb as afk
from poc_pharma.tests.unit import _org_fakedb as fk


def _now() -> datetime:
    return datetime.now(UTC)


class QuotaDB(afk.ChainDB):
    def __init__(self) -> None:
        super().__init__()
        self.quota: dict[tuple[int, str, str], dict[str, Any]] = {}

    def state(self) -> Any:
        return (super().state(), copy.deepcopy(self.quota))

    def restore(self, st: Any) -> None:
        super().restore(st[0])
        self.quota = copy.deepcopy(st[1])


class QuotaConn(afk.ChainConn):
    db: QuotaDB

    async def execute(self, sql: str, *a: Any) -> str:
        db = self.db
        if sql in qp._DDL:
            self._rec(sql, a)
            return "OK"
        if sql == qp.SQL_UPSERT:
            self._rec(sql, a)
            db.writes.append((sql, a))
            db.quota[(a[0], a[1], a[2])] = {"limit_value": Decimal(str(a[3])), "granted_by_uid": a[4],
                                             "updated_by": a[5]}
            return "INSERT 0 1"
        if sql == qp.SQL_DELETE:
            self._rec(sql, a)
            db.quota.pop((a[0], a[1], a[2]), None)
            return "DELETE 1"
        return await super().execute(sql, *a)

    async def fetchrow(self, sql: str, *a: Any) -> Any:
        db = self.db
        if sql == qp.SQL_USER_OF:
            self._rec(sql, a)
            u = db.users.get(a[0])
            if u is None or u["enterprise_id"] != a[1]:
                return None
            return {k: u[k] for k in ("user_id", "name", "role", "status")}
        if sql == qg.SQL_AUTOPASS_INSERT:
            self._rec(sql, a)
            t = db.new_ticket(chat_id=a[0], agent=a[1], task_text=a[2], reason=a[3], status="CONSUMED",
                              requester=a[4], decided_by=a[5], decided_at=_now(), enterprise_id=a[6],
                              requester_uid=a[7], measure=json.loads(a[8]) if a[8] else None)
            return db.out(db.tickets[t])
        return await super().fetchrow(sql, *a)

    async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
        db = self.db
        if sql == qp.SQL_ALL:
            self._rec(sql, a)
            return [{"enterprise_id": k[0], "subject": k[1], "item_key": k[2], **{c: v[c] for c in
                     ("limit_value", "granted_by_uid")}} for k, v in db.quota.items()]
        if sql == qp.SQL_USERS_IN:
            self._rec(sql, a)
            return [{"user_id": u["user_id"], "enterprise_id": u["enterprise_id"], "role": u["role"],
                     "status": u["status"], "feishu_open_id": u.get("feishu_open_id") or ""}
                    for u in db.users.values() if u["enterprise_id"] in a[0]]
        if sql == qp.SQL_WECOM_IN:
            self._rec(sql, a)
            return [{"user_id": u["user_id"], "wecom_userid": u["wecom_userid"]} for u in db.users.values()
                    if u["enterprise_id"] in a[0] and u.get("wecom_userid")]
        return await super().fetch(sql, *a)


def install(monkeypatch: Any, db: QuotaDB | None = None) -> tuple[QuotaDB, afk.Sink, fk.FakeRedis]:
    """内存库 + 通知替身（同 _approval_fakedb）+ 额度模块的缓存库 / 进程缓存清空。"""
    from poc_pharma.db import db_client
    db = db or QuotaDB()
    _, sink = afk.install(monkeypatch, db)
    redis = fk.FakeRedis()

    @asynccontextmanager
    async def _conn(dsn: str | None = None) -> Any:
        if db.fail:
            raise ConnectionError("db down")
        yield QuotaConn(db)

    async def _r() -> fk.FakeRedis:
        return redis

    monkeypatch.setattr(db_client, "get_connection", _conn)
    monkeypatch.setattr(ag, "get_connection", _conn)
    monkeypatch.setattr(qp, "_redis", _r)
    from poc_pharma.shared import org
    monkeypatch.setattr(org, "_redis", _r)
    monkeypatch.setitem(qp._READY, "ok", False)
    qp._CACHE.clear()
    qp._USERS.clear()
    qp._IDS.clear()
    qp._VER.update(ver=None, checked=0.0, loaded=0.0)
    return db, sink, redis
