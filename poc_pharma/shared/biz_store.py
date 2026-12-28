"""业务小单据的统一存储（那一批功能共用）。

专项小助手、面谈纪要、询盘、自动触发规则、小应用与它的记录、会议问题、潜在客户名单、客服预约——
都是「一家企业的一张张小单据」：要按企业隔离、按类型 / 状态 / 负责人 / 到期时间查，内容本身是一小段结构化数据。
与其各建一张表、各写一遍建表与读写，统一放进一张 `biz_docs`：
  kind      单据类型（assistant / meeting / inquiry / trigger / mini_app / mini_record / issue / prospect / booking …）
  status    状态（各类型自己定·有索引）
  owner_uid 负责人 / 发起人账号（有索引·删账号时按它找）
  ref       关联键（同一预约时段 / 同一小应用 / 同一客户…·有索引）
  due_at    到期 / 提醒时间（后台循环按它扫）
  data      其余字段（JSON 文本）
三保险：迁移 0036_biz_docs.sql / schema.sql / 下面的 _DDL 同一份（锁 test_release_1373_supply_upgrade）。

单测：`use_memory()` 换成进程内存实现（同一套接口·不碰数据库）。
"""
from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from typing import Any

_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS biz_docs ("
    " id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER, kind VARCHAR(24) NOT NULL,"
    " status VARCHAR(16) NOT NULL DEFAULT '', owner_uid BIGINT, ref VARCHAR(80) NOT NULL DEFAULT '',"
    " data TEXT NOT NULL DEFAULT '{}', due_at TIMESTAMPTZ,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_biz_docs_kind ON biz_docs (enterprise_id, kind, status)",
    "CREATE INDEX IF NOT EXISTS idx_biz_docs_owner ON biz_docs (enterprise_id, kind, owner_uid)",
    "CREATE INDEX IF NOT EXISTS idx_biz_docs_ref ON biz_docs (enterprise_id, kind, ref)",
    "CREATE INDEX IF NOT EXISTS idx_biz_docs_due ON biz_docs (kind, due_at) WHERE due_at IS NOT NULL",
)

_COLS = "id, enterprise_id, kind, status, owner_uid, ref, data, due_at, created_at, updated_at"
MAX_DATA = 200_000   # 单条 JSON 上限（字符）：小单据不该更大，挡住异常写入


def _now() -> datetime:
    return datetime.now(UTC)


def _dump(data: dict[str, Any]) -> str:
    s = json.dumps(data or {}, ensure_ascii=False, default=str)
    if len(s) > MAX_DATA:
        raise ValueError("内容太长了")
    return s


def _row(r: Any) -> dict[str, Any]:
    d = dict(r)
    raw = d.get("data")
    if isinstance(raw, str):
        try:
            d["data"] = json.loads(raw) if raw else {}
        except ValueError:
            d["data"] = {}
    elif not isinstance(raw, dict):
        d["data"] = {}
    return d


def iso(v: Any) -> str:
    return v.isoformat() if isinstance(v, datetime) else (str(v) if v else "")


# 整表明文 → 敏感字段（面谈分人转写、询盘客户原话、预约需求原话）按字段加密存。配了钥匙（field_crypto.encryption_on·
# CONVO_ENC_KEY）→ 存成 'enc:v1:…'（值先转 JSON 再加密）；没配 → 原样存（与原来逐字节一样）。读的时候两种都认：老数据 /
# 没钥匙写的原样用；加密的解开；解不开（换了钥匙）→ default。
_SEALED = ("enc:v1:", "plain:v1:")


def seal(value: Any) -> Any:
    from poc_pharma.shared import field_crypto
    if not field_crypto.encryption_on():
        return value
    return field_crypto.encrypt(json.dumps(value, ensure_ascii=False, default=str))


def unseal(value: Any, default: Any = None) -> Any:
    if isinstance(value, str) and value.startswith(_SEALED):
        from poc_pharma.shared import field_crypto
        try:
            return json.loads(field_crypto.decrypt(value))
        except ValueError:
            return default
    return default if value is None else value


class _PgStore:
    _ready = False

    @staticmethod
    def _conn() -> Any:
        from poc_pharma.db import db_client
        return db_client.get_connection()

    async def _ensure(self, conn: Any) -> None:
        if _PgStore._ready:
            return
        from poc_pharma.shared import ddl_guard
        await ddl_guard.run(conn, _DDL, label="业务小单据")
        _PgStore._ready = True

    async def insert(self, kind: str, eid: Any, data: dict[str, Any], *, status: str = "",
                     owner_uid: int | None = None, ref: str = "", due_at: datetime | None = None) -> int:
        async with self._conn() as conn:
            await self._ensure(conn)
            v = await conn.fetchval(
                "INSERT INTO biz_docs(enterprise_id, kind, status, owner_uid, ref, data, due_at) "
                "VALUES($1,$2,$3,$4,$5,$6,$7) RETURNING id",
                eid, kind, status, owner_uid, ref[:80], _dump(data), due_at)
        return int(v)

    async def insert_capped(self, kind: str, eid: Any, ref: str, cap: int, live: tuple[str, ...],
                            data: dict[str, Any], *, status: str, owner_uid: int | None = None,
                            due_at: datetime | None = None) -> int | None:
        """同一 ref 下状态在 live 里的单据不到 cap 条才插（同一把咨询锁排队·防两人同时抢最后一个名额）。满了 → None。"""
        async with self._conn() as conn:
            await self._ensure(conn)
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"biz:{kind}:{eid}:{ref}")
                n = await conn.fetchval(
                    "SELECT count(*) FROM biz_docs WHERE enterprise_id IS NOT DISTINCT FROM $1 AND kind=$2 "
                    "AND ref=$3 AND status = ANY($4::text[])", eid, kind, ref[:80], list(live))
                if int(n or 0) >= int(cap):
                    return None
                v = await conn.fetchval(
                    "INSERT INTO biz_docs(enterprise_id, kind, status, owner_uid, ref, data, due_at) "
                    "VALUES($1,$2,$3,$4,$5,$6,$7) RETURNING id",
                    eid, kind, status, owner_uid, ref[:80], _dump(data), due_at)
        return int(v)

    async def next_serial(self, kind: str, eid: Any, ref: str, data: dict[str, Any] | None = None) -> int:
        """同一企业、同一 kind、同一 ref（如某一天）下的下一个流水号（从 1 起），并把发出去的这一号登记成一条单据。与
        insert_capped 同一把咨询锁写法：锁在事务里拿、读最大号与插入在同一事务里——两份同时出也不会拿到同一号。合同编号
        用：kind="contract_no"、ref=日期。"""
        async with self._conn() as conn:
            await self._ensure(conn)
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"biz:serial:{kind}:{eid}:{ref[:80]}")
                n = await conn.fetchval(
                    "SELECT COALESCE(MAX((data::jsonb ->> 'n')::int), 0) FROM biz_docs "
                    "WHERE enterprise_id IS NOT DISTINCT FROM $1 AND kind=$2 AND ref=$3", eid, kind, ref[:80])
                nxt = int(n or 0) + 1
                await conn.execute(
                    "INSERT INTO biz_docs(enterprise_id, kind, status, ref, data) VALUES($1,$2,'',$3,$4)",
                    eid, kind, ref[:80], _dump({**(data or {}), "n": nxt}))
        return nxt

    async def get(self, kind: str, eid: Any, doc_id: int) -> dict[str, Any] | None:
        async with self._conn() as conn:
            await self._ensure(conn)
            r = await conn.fetchrow(
                f"SELECT {_COLS} FROM biz_docs WHERE id=$1 AND kind=$2 AND enterprise_id IS NOT DISTINCT FROM $3",
                int(doc_id), kind, eid)
        return _row(r) if r else None

    async def update(self, kind: str, eid: Any, doc_id: int, fields: dict[str, Any], *,
                     expect_status: str | None = None, expect_data: dict[str, Any] | None = None) -> bool:
        """改一条。expect_status / expect_data：带了就只在「此刻状态 = 期望状态、data 里这些键此刻 = 期望值（按文字比）」时才改——
        两个人同时点批准 / 驳回，后到的那一下改不动（返回 False）。"""
        sets, args = [], [int(doc_id), kind, eid]
        for k in ("status", "owner_uid", "ref", "due_at"):
            if k in fields:
                args.append(fields[k] if k != "ref" else str(fields[k] or "")[:80])
                sets.append(f"{k}=${len(args)}")
        if "data" in fields:
            args.append(_dump(fields["data"]))
            sets.append(f"data=${len(args)}")
        if not sets:
            return False
        where = ["id=$1", "kind=$2", "enterprise_id IS NOT DISTINCT FROM $3"]
        if expect_status is not None:
            args.append(str(expect_status))
            where.append(f"status=${len(args)}::text")
        for k, v in (expect_data or {}).items():
            args.append(str(k))
            args.append(None if v is None else str(v))
            where.append(f"(data::jsonb ->> ${len(args) - 1}::text) IS NOT DISTINCT FROM ${len(args)}::text")
        async with self._conn() as conn:
            await self._ensure(conn)
            res = await conn.execute(
                f"UPDATE biz_docs SET {', '.join(sets)}, updated_at=now() WHERE {' AND '.join(where)}", *args)
        return str(res).endswith(" 1")

    async def list(self, kind: str, eid: Any, *, status: tuple[str, ...] | None = None,
                   owner_uid: int | None = None, ref: str | None = None, limit: int = 200,
                   newest_first: bool = True) -> list[dict[str, Any]]:
        args: list[Any] = [kind, eid]
        where = ["kind=$1", "enterprise_id IS NOT DISTINCT FROM $2"]
        if status:
            args.append(list(status))
            where.append(f"status = ANY(${len(args)}::text[])")
        if owner_uid is not None:
            args.append(int(owner_uid))
            where.append(f"owner_uid=${len(args)}")
        if ref is not None:
            args.append(str(ref)[:80])
            where.append(f"ref=${len(args)}")
        args.append(max(1, min(int(limit), 2000)))
        order = "DESC" if newest_first else "ASC"
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                f"SELECT {_COLS} FROM biz_docs WHERE {' AND '.join(where)} ORDER BY id {order} LIMIT ${len(args)}",
                *args)
        return [_row(r) for r in rows]

    async def delete(self, kind: str, eid: Any, doc_id: int) -> bool:
        async with self._conn() as conn:
            await self._ensure(conn)
            res = await conn.execute(
                "DELETE FROM biz_docs WHERE id=$1 AND kind=$2 AND enterprise_id IS NOT DISTINCT FROM $3",
                int(doc_id), kind, eid)
        return str(res).endswith(" 1")

    async def due(self, kind: str, before: datetime, *, status: tuple[str, ...] | None = None,
                  limit: int = 200) -> list[dict[str, Any]]:
        args: list[Any] = [kind, before]
        where = ["kind=$1", "due_at IS NOT NULL", "due_at <= $2"]
        if status:
            args.append(list(status))
            where.append(f"status = ANY(${len(args)}::text[])")
        args.append(max(1, min(int(limit), 2000)))
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                f"SELECT {_COLS} FROM biz_docs WHERE {' AND '.join(where)} ORDER BY due_at LIMIT ${len(args)}", *args)
        return [_row(r) for r in rows]

    async def list_before(self, kind: str, before: datetime, *, after_id: int = 0, limit: int = 500
                          ) -> list[dict[str, Any]]:
        """所有企业里这一类、created_at 早于 before 的单据，按 id 从小到大分页（after_id 之后·清理到期数据用）。"""
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                f"SELECT {_COLS} FROM biz_docs WHERE kind=$1 AND created_at < $2 AND id > $3 ORDER BY id LIMIT $4",
                kind, before, int(after_id), max(1, min(int(limit), 2000)))
        return [_row(r) for r in rows]

    async def enterprises(self, kind: str, status: tuple[str, ...] | None = None) -> list[Any]:
        args: list[Any] = [kind]
        where = "kind=$1"
        if status:
            args.append(list(status))
            where += " AND status = ANY($2::text[])"
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(f"SELECT DISTINCT enterprise_id FROM biz_docs WHERE {where}", *args)
        return [r["enterprise_id"] for r in rows]

    async def forget_owner(self, eid: Any, uid: int) -> int:
        """删账户：这个人名下的个人单据（面谈纪要原文等）删掉；派给他的工作单据只清负责人（由各模块按需调用）。"""
        async with self._conn() as conn:
            await self._ensure(conn)
            res = await conn.execute(
                "DELETE FROM biz_docs WHERE enterprise_id IS NOT DISTINCT FROM $1 AND owner_uid=$2 "
                "AND kind = ANY($3::text[])", eid, int(uid), list(PERSONAL_KINDS))
        try:
            return int(str(res).split()[-1])
        except (ValueError, IndexError):
            return 0


# 删账户时整条删的「个人」单据类型（其余类型只是派给他做，不删）。
# 面谈纪要自动建的待办（todo·只给本人·正文来自谈话内容）也是个人的，原来删账户后留着。「CRM 里的某个负责人 = 这个账号」
# 的手动对应（bv_ownermap·owner_uid = 被对上的那个人）也跟着人走——账号删了这条对应就没有意义了（留着 = 以后同名的新人会
# 被当成他）。
PERSONAL_KINDS: tuple[str, ...] = ("meeting", "todo", "bv_ownermap")


class MemStore:
    """进程内存实现（单测用·接口与 _PgStore 一致）。"""

    def __init__(self) -> None:
        self.rows: dict[int, dict[str, Any]] = {}
        self.seq = 0
        self._lock = asyncio.Lock()

    def _new(self, kind: str, eid: Any, data: dict[str, Any], status: str, owner_uid: int | None,
             ref: str, due_at: datetime | None) -> int:
        _dump(data)
        self.seq += 1
        now = _now()
        self.rows[self.seq] = {"id": self.seq, "enterprise_id": eid, "kind": kind, "status": status,
                               "owner_uid": owner_uid, "ref": ref[:80], "data": json.loads(_dump(data)),
                               "due_at": due_at, "created_at": now, "updated_at": now}
        return self.seq

    async def insert(self, kind: str, eid: Any, data: dict[str, Any], *, status: str = "",
                     owner_uid: int | None = None, ref: str = "", due_at: datetime | None = None) -> int:
        return self._new(kind, eid, data, status, owner_uid, ref, due_at)

    async def insert_capped(self, kind: str, eid: Any, ref: str, cap: int, live: tuple[str, ...],
                            data: dict[str, Any], *, status: str, owner_uid: int | None = None,
                            due_at: datetime | None = None) -> int | None:
        async with self._lock:
            n = sum(1 for r in self.rows.values() if r["kind"] == kind and r["enterprise_id"] == eid
                    and r["ref"] == ref[:80] and r["status"] in live)
            if n >= cap:
                return None
            return self._new(kind, eid, data, status, owner_uid, ref, due_at)

    async def next_serial(self, kind: str, eid: Any, ref: str, data: dict[str, Any] | None = None) -> int:
        async with self._lock:
            got = [int((r["data"] or {}).get("n") or 0) for r in self.rows.values()
                   if r["kind"] == kind and r["enterprise_id"] == eid and r["ref"] == ref[:80]]
            nxt = max(got, default=0) + 1
            self._new(kind, eid, {**(data or {}), "n": nxt}, "", None, ref, None)
            return nxt

    def _copy(self, r: dict[str, Any]) -> dict[str, Any]:
        return {**r, "data": json.loads(json.dumps(r["data"], default=str))}

    async def get(self, kind: str, eid: Any, doc_id: int) -> dict[str, Any] | None:
        r = self.rows.get(int(doc_id))
        return self._copy(r) if r and r["kind"] == kind and r["enterprise_id"] == eid else None

    async def update(self, kind: str, eid: Any, doc_id: int, fields: dict[str, Any], *,
                     expect_status: str | None = None, expect_data: dict[str, Any] | None = None) -> bool:
        r = self.rows.get(int(doc_id))
        if not r or r["kind"] != kind or r["enterprise_id"] != eid:
            return False
        if expect_status is not None and r["status"] != str(expect_status):
            return False
        for k, v in (expect_data or {}).items():
            cur = (r["data"] or {}).get(k)
            if (None if cur is None else str(cur)) != (None if v is None else str(v)):
                return False
        for k in ("status", "owner_uid", "due_at"):
            if k in fields:
                r[k] = fields[k]
        if "ref" in fields:
            r["ref"] = str(fields["ref"] or "")[:80]
        if "data" in fields:
            r["data"] = json.loads(_dump(fields["data"]))
        r["updated_at"] = _now()
        return True

    async def list(self, kind: str, eid: Any, *, status: tuple[str, ...] | None = None,
                   owner_uid: int | None = None, ref: str | None = None, limit: int = 200,
                   newest_first: bool = True) -> list[dict[str, Any]]:
        out = [r for r in self.rows.values() if r["kind"] == kind and r["enterprise_id"] == eid
               and (not status or r["status"] in status)
               and (owner_uid is None or r["owner_uid"] == int(owner_uid))
               and (ref is None or r["ref"] == str(ref)[:80])]
        out.sort(key=lambda r: r["id"], reverse=newest_first)
        return [self._copy(r) for r in out[:max(1, min(int(limit), 2000))]]

    async def delete(self, kind: str, eid: Any, doc_id: int) -> bool:
        r = self.rows.get(int(doc_id))
        if not r or r["kind"] != kind or r["enterprise_id"] != eid:
            return False
        del self.rows[int(doc_id)]
        return True

    async def due(self, kind: str, before: datetime, *, status: tuple[str, ...] | None = None,
                  limit: int = 200) -> list[dict[str, Any]]:
        out = [r for r in self.rows.values() if r["kind"] == kind and r["due_at"] is not None
               and r["due_at"] <= before and (not status or r["status"] in status)]
        out.sort(key=lambda r: r["due_at"])
        return [self._copy(r) for r in out[:limit]]

    async def list_before(self, kind: str, before: datetime, *, after_id: int = 0, limit: int = 500
                          ) -> list[dict[str, Any]]:
        out = sorted((r for r in self.rows.values() if r["kind"] == kind and r["created_at"] < before
                      and r["id"] > int(after_id)), key=lambda r: r["id"])
        return [self._copy(r) for r in out[:max(1, min(int(limit), 2000))]]

    async def enterprises(self, kind: str, status: tuple[str, ...] | None = None) -> list[Any]:
        return sorted({r["enterprise_id"] for r in self.rows.values() if r["kind"] == kind
                       and (not status or r["status"] in status)}, key=lambda x: (x is None, x))

    async def forget_owner(self, eid: Any, uid: int) -> int:
        ids = [i for i, r in self.rows.items() if r["enterprise_id"] == eid and r["owner_uid"] == int(uid)
               and r["kind"] in PERSONAL_KINDS]
        for i in ids:
            del self.rows[i]
        return len(ids)


_store: Any = _PgStore()


def store() -> Any:
    return _store


def use_memory() -> MemStore:
    """单测：换成内存实现并返回它。"""
    global _store
    _store = MemStore()
    return _store


def use_postgres() -> None:
    global _store
    _store = _PgStore()
