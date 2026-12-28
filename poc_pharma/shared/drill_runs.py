"""演练记录（迁移 0060）：客户退订演练/ 常设攻防演练/ 自动化流程试跑共用一张表。

一行 = 一次演练：kind（exit / attack / flow）、status（passed / failed / partial / error）、summary（结构化结果·不含客户原文与价格）、谁发起的。
只老板（或服务方后台）能看本企业的；保存 `DRILL_RUNS_DAYS`（默认 365）天，写入时顺手清过期。
"""
from __future__ import annotations

import json
import os
import random
from typing import Any

KINDS = ("exit", "attack", "flow")
DDL = (
    "CREATE TABLE IF NOT EXISTS drill_runs ("
    " id BIGSERIAL PRIMARY KEY,"
    " enterprise_id INTEGER,"
    " kind VARCHAR(16) NOT NULL DEFAULT '',"
    " status VARCHAR(16) NOT NULL DEFAULT '',"
    " summary JSONB NOT NULL DEFAULT '{}'::jsonb,"
    " created_by VARCHAR(80) NOT NULL DEFAULT '',"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now()"
    ")",
    "CREATE INDEX IF NOT EXISTS drill_runs_ent_idx ON drill_runs (enterprise_id, kind, created_at DESC)",
)


def retention_days() -> int:
    try:
        return max(30, int(os.getenv("DRILL_RUNS_DAYS", "365")))
    except ValueError:
        return 365


class MemBackend:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def insert(self, row: dict[str, Any]) -> int:
        self.rows.append(dict(row, id=len(self.rows) + 1))
        return len(self.rows)

    async def list(self, eid: int | None, kind: str | None, limit: int) -> list[dict[str, Any]]:
        out = [r for r in reversed(self.rows) if (eid is None or r.get("enterprise_id") == eid)
               and (kind is None or r.get("kind") == kind)]
        return out[:limit]


class _PgBackend:
    def __init__(self) -> None:
        self._ready = False

    async def _conn(self) -> Any:
        from poc_pharma.db import db_client
        return db_client.get_connection()

    async def _ensure(self, conn: Any) -> None:
        if not self._ready:
            from poc_pharma.shared import ddl_guard
            await ddl_guard.run(conn, DDL, label="演练记录")
            self._ready = True

    async def insert(self, row: dict[str, Any]) -> int:
        async with await self._conn() as conn:
            await self._ensure(conn)
            rid = await conn.fetchval(
                "INSERT INTO drill_runs (enterprise_id, kind, status, summary, created_by) VALUES ($1,$2,$3,$4::jsonb,$5)"
                " RETURNING id", row["enterprise_id"], row["kind"], row["status"],
                json.dumps(row["summary"], ensure_ascii=False, default=str), row["created_by"])
            if random.random() < 0.02:
                await conn.execute("DELETE FROM drill_runs WHERE created_at < now() - make_interval(days => $1)",
                                   retention_days())
            return int(rid or 0)

    async def list(self, eid: int | None, kind: str | None, limit: int) -> list[dict[str, Any]]:
        async with await self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "SELECT id, enterprise_id, kind, status, summary, created_by, created_at FROM drill_runs"
                " WHERE ($1::int IS NULL OR enterprise_id = $1) AND ($2::text IS NULL OR kind = $2)"
                " ORDER BY created_at DESC LIMIT $3", eid, kind, limit)
            return [dict(r) for r in rows]


_backend: Any = _PgBackend()


def use_memory() -> MemBackend:
    global _backend
    _backend = MemBackend()
    return _backend


async def record(eid: int | None, kind: str, status: str, summary: dict[str, Any], *, by: str = "") -> int | None:
    try:
        return await _backend.insert({"enterprise_id": eid, "kind": kind if kind in KINDS else "flow", "status": status,
                                      "summary": summary, "created_by": str(by)[:80]})
    except Exception as exc:  # noqa: BLE001
        print(f"[drill_runs] 演练记录没写进去：{type(exc).__name__}")
        return None


def _view(r: dict[str, Any]) -> dict[str, Any]:
    s = r.get("summary")
    if isinstance(s, str):
        try:
            s = json.loads(s)
        except ValueError:
            s = {}
    at = r.get("created_at")
    return {"id": r.get("id"), "kind": r.get("kind"), "status": r.get("status"), "summary": s or {},
            "by": r.get("created_by") or "", "at": int(at.timestamp()) if hasattr(at, "timestamp") else at,
            "enterprise_id": r.get("enterprise_id")}


async def list_runs(eid: int | None, kind: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
    return [_view(r) for r in await _backend.list(eid, kind if kind in KINDS else None, max(1, min(200, int(limit))))]


__all__ = ["DDL", "KINDS", "list_runs", "record", "use_memory"]
