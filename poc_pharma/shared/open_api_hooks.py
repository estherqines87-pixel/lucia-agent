"""开放接口的事件订阅（REST Hook·迁移 0066 同一个文件）。

给自动化平台（Zapier / Make / n8n 等）的「触发器」用：外部系统带钥匙订阅一个事件 + 一个 https 地址，事件发生时 Lucia 按
C5-3 同一套签名回调发过去（`open_api_jobs.deliver`·只许 https 公网·HMAC 签名·失败重试三次退避）。

事件（只增不改名）：
- `job.finished`：这把钥匙建的异步任务做完（与单个任务的回调同一份内容·不带结果正文）；
- `approval.decided`：这把钥匙建的审批单被批 / 驳；
- `inquiry.created`：本企业来了一条新询盘——**只带编号 / 档位 / 分数 / 来源**，不带客户联系方式、称呼、公司与原话；
  要能力范围 `inquiry.events`，且钥匙代表的账号是老板或经理（与询盘原文的可见范围同口径）。
每把钥匙最多 20 个订阅；钥匙作废 / 过期 / 开关关了 → 发送前一律跳过（订阅留着、再开照常）；没有回调签名密钥的钥匙不能订阅。
"""
from __future__ import annotations

import asyncio
import json
import secrets
from datetime import UTC, datetime
from typing import Any

EVENTS: dict[str, dict[str, str]] = {
    "job.finished": {"zh": "异步任务做完", "scope": ""},
    "approval.decided": {"zh": "审批单有结果", "scope": "approval.create"},
    "inquiry.created": {"zh": "来了新询盘", "scope": "inquiry.events"},
}
MAX_PER_KEY = 20
SAMPLES: dict[str, dict[str, Any]] = {
    "job.finished": {"event": "job.finished", "job_id": "job_0123456789abcdef01234567", "kind": "transcribe",
                     "status": "done", "finished_at": "2026-11-16T09:30:00+00:00"},
    "approval.decided": {"event": "approval.decided", "ticket_id": 123, "status": "approved", "external_ref": "OA-77"},
    "inquiry.created": {"event": "inquiry.created", "inquiry_id": 456, "grade": "A", "score": 82, "source": "web",
                        "created_at": "2026-11-16T09:30:00+00:00"},
}
MSG = {
    "bad_event": "不认识这个事件（只能是 job.finished / approval.decided / inquiry.created）",
    "scope": "这把钥匙没有开通这个事件需要的能力",
    "role": "新询盘通知只给老板和经理的账号",
    "too_many": "每把钥匙最多 20 个订阅，请先删掉不用的",
    "not_found": "没有这个订阅",
}
DDL = (
    "CREATE TABLE IF NOT EXISTS open_api_hooks ("
    " id BIGSERIAL PRIMARY KEY,"
    " hook_id VARCHAR(40) NOT NULL UNIQUE,"
    " enterprise_id INTEGER NOT NULL,"
    " key_id VARCHAR(24) NOT NULL DEFAULT '',"
    " event VARCHAR(40) NOT NULL DEFAULT '',"
    " url TEXT NOT NULL DEFAULT '',"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now()"
    ")",
    "CREATE INDEX IF NOT EXISTS open_api_hooks_ent_idx ON open_api_hooks (enterprise_id, event)",
)


class HookError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        self.code, self.status = code, status
        self.message = MSG.get(code, code)
        super().__init__(self.message)


class MemBackend:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    async def insert(self, row: dict[str, Any]) -> None:
        self.rows[row["hook_id"]] = {**row, "created_at": datetime.now(UTC)}

    async def by_key(self, eid: int, key_id: str) -> list[dict[str, Any]]:
        return [dict(r) for r in self.rows.values() if r["enterprise_id"] == eid and r["key_id"] == key_id]

    async def by_event(self, eid: int, event: str) -> list[dict[str, Any]]:
        return [dict(r) for r in self.rows.values() if r["enterprise_id"] == eid and r["event"] == event]

    async def delete(self, eid: int, key_id: str, hook_id: str) -> bool:
        r = self.rows.get(hook_id)
        if not r or r["enterprise_id"] != eid or r["key_id"] != key_id:
            return False
        del self.rows[hook_id]
        return True


class _PgBackend:
    def __init__(self) -> None:
        self._ready = False

    async def _conn(self) -> Any:
        from poc_pharma.db import db_client
        return db_client.get_connection()

    async def _ensure(self, conn: Any) -> None:
        if not self._ready:
            from poc_pharma.shared import ddl_guard
            await ddl_guard.run(conn, DDL, label="开放接口订阅")
            self._ready = True

    async def insert(self, row: dict[str, Any]) -> None:
        async with await self._conn() as conn:
            await self._ensure(conn)
            await conn.execute("INSERT INTO open_api_hooks (hook_id, enterprise_id, key_id, event, url) VALUES ($1,$2,$3,$4,$5)",
                               row["hook_id"], row["enterprise_id"], row["key_id"], row["event"], row["url"])

    async def by_key(self, eid: int, key_id: str) -> list[dict[str, Any]]:
        async with await self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch("SELECT * FROM open_api_hooks WHERE enterprise_id=$1 AND key_id=$2 ORDER BY id", eid, key_id)
        return [dict(r) for r in rows]

    async def by_event(self, eid: int, event: str) -> list[dict[str, Any]]:
        async with await self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch("SELECT * FROM open_api_hooks WHERE enterprise_id=$1 AND event=$2 LIMIT 500", eid, event)
        return [dict(r) for r in rows]

    async def delete(self, eid: int, key_id: str, hook_id: str) -> bool:
        async with await self._conn() as conn:
            await self._ensure(conn)
            res = await conn.execute("DELETE FROM open_api_hooks WHERE hook_id=$1 AND enterprise_id=$2 AND key_id=$3",
                                     hook_id, eid, key_id)
        return str(res).endswith(" 1")


_backend: Any = _PgBackend()


def use_memory() -> MemBackend:
    global _backend
    be = MemBackend()
    _backend = be
    return be


def _view(r: dict[str, Any]) -> dict[str, Any]:
    at = r.get("created_at")
    return {"hook_id": r["hook_id"], "event": r["event"], "url": r["url"],
            "created_at": at.isoformat() if isinstance(at, datetime) else at}


def _allowed(row: dict[str, Any], user: dict[str, Any] | None, event: str) -> str:
    """这把钥匙能不能收这个事件：空串 = 能；否则 MSG 键。"""
    need = EVENTS[event]["scope"]
    if need and need not in (row.get("scopes") or []):
        return "scope"
    if event == "inquiry.created" and (user or {}).get("role") not in ("boss", "manager"):
        return "role"
    return ""


async def subscribe(ctx: dict[str, Any], event: str, url: str) -> dict[str, Any]:
    """订阅（接口层已核钥匙）。url 已经由调用方按回调口径校验过（https 公网 + 钥匙有签名密钥）。"""
    ev = str(event or "").strip()
    if ev not in EVENTS:
        raise HookError("bad_event", 422)
    why = _allowed(ctx["key"], ctx["user"], ev)
    if why:
        raise HookError(why, 403)
    if len(await _backend.by_key(ctx["eid"], ctx["key_id"])) >= MAX_PER_KEY:
        raise HookError("too_many", 409)
    hid = "hook_" + secrets.token_hex(10)
    await _backend.insert({"hook_id": hid, "enterprise_id": ctx["eid"], "key_id": ctx["key_id"], "event": ev, "url": url})
    return {"hook_id": hid, "event": ev, "url": url}


async def list_hooks(ctx: dict[str, Any]) -> list[dict[str, Any]]:
    return [_view(r) for r in await _backend.by_key(ctx["eid"], ctx["key_id"])]


async def unsubscribe(ctx: dict[str, Any], hook_id: str) -> None:
    if not await _backend.delete(ctx["eid"], ctx["key_id"], str(hook_id or "")):
        raise HookError("not_found", 404)


async def _key_ok(eid: int, key_id: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """发之前现核：钥匙在用（没作废 / 没过期 / 开关开着）+ 代表的账号在职。不行 → (None, None)。"""
    from poc_pharma.shared import open_api_jobs, open_api_keys
    if not await open_api_jobs._key_still_ok(eid, key_id):
        return None, None
    try:
        row = await open_api_keys.backend().get_key(key_id)
        user = await open_api_keys.load_account(eid, int(row["subject_uid"])) if row else None
    except Exception:  # noqa: BLE001
        return None, None
    return (row, user) if row and user else (None, None)


async def emit(eid: int | None, event: str, payload: dict[str, Any], *, key_id: str | None = None) -> int:
    """事件发生：发给订阅了它的钥匙（key_id 给了 = 只发这把钥匙的订阅）。返回发出几个（送达与否看 deliver）。绝不抛。"""
    if eid is None or event not in EVENTS:
        return 0
    try:
        from poc_pharma.shared import open_api_keys
        if not open_api_keys.enabled_here() or not open_api_keys.flag_on(int(eid)):
            return 0
        hooks = await _backend.by_event(int(eid), event)
    except Exception:  # noqa: BLE001
        return 0
    n = 0
    from poc_pharma.shared import open_api_jobs, open_api_keys
    for h in hooks:
        if key_id is not None and h["key_id"] != key_id:
            continue
        row, user = await _key_ok(int(eid), h["key_id"])
        if row is None or _allowed(row, user, event):
            continue
        secret = open_api_keys.hook_secret_of(row)
        if not secret:
            continue
        body = {k: v for k, v in payload.items() if k != "event"}
        _spawn(open_api_jobs.deliver(str(h["url"]), secret, event, body))
        n += 1
    return n


_TASKS: set[asyncio.Task[Any]] = set()


def _spawn(coro: Any) -> None:
    try:
        t = asyncio.get_running_loop().create_task(coro)
    except RuntimeError:
        coro.close()
        return
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)


def emit_nowait(eid: int | None, event: str, payload: dict[str, Any], *, key_id: str | None = None) -> None:
    """在不方便 await 的地方（如询盘落地）丢一个后台任务去发。绝不抛。"""
    _spawn(emit(eid, event, dict(payload), key_id=key_id))


def sample(event: str) -> dict[str, Any]:
    if event not in SAMPLES:
        raise HookError("bad_event", 422)
    out: dict[str, Any] = json.loads(json.dumps(SAMPLES[event]))
    return out


__all__ = ["DDL", "EVENTS", "HookError", "MAX_PER_KEY", "MSG", "SAMPLES", "emit", "emit_nowait", "list_hooks", "sample",
           "subscribe", "unsubscribe", "use_memory"]
