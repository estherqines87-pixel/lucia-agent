"""计算沙箱·运行记录（迁移 0028·按企业隔离）。

每次运行（含被拒的）一行：谁、哪位同事、会话号的哈希、程序的 sha256 与长度、输入 / 输出摘要（文件名 / 类型 / 大小 / 行列数 /
置空格数 / 扣下的文件与原因）、是否涉及受管制名、静态检查结论、退出码、超时、耗时、CPU 秒、峰值内存、残留进程数。
**程序原文**用 field_crypto 加密存 30 天（`COMPUTE_CODE_DAYS`），到期整行删；删除账户时连带删（account_lifecycle → forget_user）。
没配 CONVO_ENC_KEY → 程序原文**不存**（与上传原件同口径·没钥匙就不存），只留哈希。只有老板能在「安全值守」页看，
看程序原文要再验身（compute_api）。审计哈希链（log_decision）只放元数据与哈希，从不放程序原文与程序输出。
"""
from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Any

DEFAULT_DAYS = 30

_DDL = (
    "CREATE TABLE IF NOT EXISTS compute_runs ("
    " run_id TEXT PRIMARY KEY,"
    " enterprise_id INTEGER,"
    " user_id BIGINT NOT NULL,"
    " agent TEXT NOT NULL DEFAULT '',"
    " conv_hash TEXT NOT NULL DEFAULT '',"
    " status TEXT NOT NULL DEFAULT '',"
    " purpose_enc TEXT NOT NULL DEFAULT '',"
    " code_enc TEXT NOT NULL DEFAULT '',"
    " code_sha256 TEXT NOT NULL DEFAULT '',"
    " code_len INTEGER NOT NULL DEFAULT 0,"
    " inputs JSONB NOT NULL DEFAULT '[]'::jsonb,"
    " outputs JSONB NOT NULL DEFAULT '{}'::jsonb,"
    " static_hits JSONB NOT NULL DEFAULT '[]'::jsonb,"
    " rx_context BOOLEAN NOT NULL DEFAULT FALSE,"
    " names_available BOOLEAN NOT NULL DEFAULT TRUE,"
    " rc INTEGER,"
    " timed_out BOOLEAN NOT NULL DEFAULT FALSE,"
    " wall_ms INTEGER NOT NULL DEFAULT 0,"
    " cpu_ms INTEGER NOT NULL DEFAULT 0,"
    " maxrss_mb INTEGER NOT NULL DEFAULT 0,"
    " leftover_killed INTEGER NOT NULL DEFAULT 0,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " expires_at TIMESTAMPTZ NOT NULL)",
    "CREATE INDEX IF NOT EXISTS idx_compute_runs_ent ON compute_runs (enterprise_id, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_compute_runs_user ON compute_runs (user_id)",
    "CREATE INDEX IF NOT EXISTS idx_compute_runs_exp ON compute_runs (expires_at)",
)
COLUMNS = ("run_id", "enterprise_id", "user_id", "agent", "conv_hash", "status", "purpose_enc", "code_enc",
           "code_sha256", "code_len", "inputs", "outputs", "static_hits", "rx_context", "names_available", "rc",
           "timed_out", "wall_ms", "cpu_ms", "maxrss_mb", "leftover_killed", "created_at", "expires_at")
_JSON_COLS = ("inputs", "outputs", "static_hits")


def retention_days() -> int:
    try:
        return max(1, min(365, int(os.getenv("COMPUTE_CODE_DAYS", str(DEFAULT_DAYS)))))
    except ValueError:
        return DEFAULT_DAYS


def new_run_id() -> str:
    return "c_" + secrets.token_hex(10)


def seal(text: str) -> str:
    """加密存；没配钥匙 → 空串（不存明文）。"""
    from poc_pharma.shared import field_crypto
    if not text or not field_crypto.encryption_on():
        return ""
    return field_crypto.encrypt(text)


def unseal(blob: str) -> str | None:
    from poc_pharma.shared import field_crypto
    if not blob or not blob.startswith("enc:"):
        return None
    out = field_crypto.decrypt(blob)
    return None if out.startswith("（此消息") else out


class _PgBackend:
    _ready = False

    async def _conn(self) -> Any:
        from poc_pharma.db import db_client
        return db_client.get_connection()

    async def _ensure(self, conn: Any) -> None:
        if not _PgBackend._ready:
            from poc_pharma.shared import ddl_guard  # 排队 + 逐句（语句不变）
            await ddl_guard.run(conn, _DDL, label="计算记录")
            _PgBackend._ready = True

    async def insert(self, row: dict[str, Any]) -> None:
        async with await self._conn() as conn:
            await self._ensure(conn)
            vals = [json.dumps(row[c], ensure_ascii=False) if c in _JSON_COLS else row[c] for c in COLUMNS]
            ph = ", ".join(f"${i}::jsonb" if c in _JSON_COLS else f"${i}" for i, c in enumerate(COLUMNS, 1))
            await conn.execute(f"INSERT INTO compute_runs ({', '.join(COLUMNS)}) VALUES ({ph}) "  # nosec B608 - 列名常量
                               "ON CONFLICT (run_id) DO NOTHING", *vals)

    async def list_ent(self, eid: Any, limit: int) -> list[dict[str, Any]]:
        async with await self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "SELECT r.*, COALESCE(NULLIF(u.display_name,''), u.name, u.account, '') AS user_name "
                "FROM compute_runs r LEFT JOIN app_users u ON u.user_id = r.user_id "
                "WHERE r.enterprise_id IS NOT DISTINCT FROM $1 AND r.expires_at > now() "
                "ORDER BY r.created_at DESC LIMIT $2", eid, int(limit))
        return [_decode(dict(r)) for r in rows]

    async def get(self, eid: Any, run_id: str) -> dict[str, Any] | None:
        async with await self._conn() as conn:
            await self._ensure(conn)
            r = await conn.fetchrow("SELECT * FROM compute_runs WHERE run_id=$1 AND enterprise_id IS NOT DISTINCT FROM $2 "
                                    "AND expires_at > now()", run_id, eid)
        return _decode(dict(r)) if r else None

    async def list_user(self, eid: Any, uid: int, limit: int) -> list[dict[str, Any]]:
        """这个人自己的运行记录（企业号 + 账号都对上）。"""
        async with await self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "SELECT r.*, COALESCE(NULLIF(u.display_name,''), u.name, u.account, '') AS user_name "
                "FROM compute_runs r LEFT JOIN app_users u ON u.user_id = r.user_id "
                "WHERE r.enterprise_id IS NOT DISTINCT FROM $1 AND r.user_id=$2 AND r.expires_at > now() "
                "ORDER BY r.created_at DESC LIMIT $3", eid, int(uid), int(limit))
        return [_decode(dict(r)) for r in rows]

    async def purge(self) -> int:
        async with await self._conn() as conn:
            await self._ensure(conn)
            res = await conn.execute("DELETE FROM compute_runs WHERE expires_at <= now()")
        return _count(res)

    async def delete_user(self, uid: int) -> int:
        async with await self._conn() as conn:
            await self._ensure(conn)
            res = await conn.execute("DELETE FROM compute_runs WHERE user_id=$1", int(uid))
        return _count(res)

    async def recent_ok(self, eid: Any, uid: int, source: str, code_sha: str, limit: int = 5) -> list[dict[str, Any]]:
        """同一个人、同一个来源（code 还要同一段程序）最近几次成功的运行（和上次比）。"""
        async with await self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "SELECT run_id, outputs, inputs, code_sha256, created_at FROM compute_runs WHERE enterprise_id IS NOT "
                "DISTINCT FROM $1 AND user_id=$2 AND status='ok' AND outputs->>'source' = $3 AND ($4 = '' OR code_sha256 = $4) "
                "AND expires_at > now() ORDER BY created_at DESC LIMIT $5", eid, int(uid), source, code_sha, int(limit))
        return [_decode(dict(r)) for r in rows]

    async def count_recent(self, eid: Any, uid: int, since: datetime) -> int:
        async with await self._conn() as conn:
            await self._ensure(conn)
            return int(await conn.fetchval(
                "SELECT count(*) FROM compute_runs WHERE enterprise_id IS NOT DISTINCT FROM $1 AND user_id=$2 "
                "AND created_at > $3", eid, int(uid), since) or 0)


def _count(res: Any) -> int:
    try:
        return int(str(res).rsplit(" ", 1)[-1])
    except ValueError:
        return 0


def _decode(r: dict[str, Any]) -> dict[str, Any]:
    for c in _JSON_COLS:
        v = r.get(c)
        if isinstance(v, str):
            try:
                r[c] = json.loads(v)
            except ValueError:
                r[c] = [] if c != "outputs" else {}
    return r


class MemBackend:
    """单测用（同接口·不连库）。"""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.names: dict[int, str] = {}

    async def insert(self, row: dict[str, Any]) -> None:
        self.rows.setdefault(row["run_id"], json.loads(json.dumps(row, default=str)) | {
            "created_at": row["created_at"], "expires_at": row["expires_at"]})

    def _live(self) -> list[dict[str, Any]]:
        now = datetime.now(UTC)
        return [r for r in self.rows.values() if r["expires_at"] > now]

    async def list_ent(self, eid: Any, limit: int) -> list[dict[str, Any]]:
        rows = sorted((r for r in self._live() if r["enterprise_id"] == eid), key=lambda r: r["created_at"], reverse=True)
        return [dict(r, user_name=self.names.get(int(r["user_id"]), "")) for r in rows[:limit]]

    async def get(self, eid: Any, run_id: str) -> dict[str, Any] | None:
        r = self.rows.get(run_id)
        return dict(r) if r and r["enterprise_id"] == eid and r in self._live() else None

    async def list_user(self, eid: Any, uid: int, limit: int) -> list[dict[str, Any]]:
        rows = sorted((r for r in self._live() if r["enterprise_id"] == eid and int(r["user_id"]) == int(uid)),
                      key=lambda r: r["created_at"], reverse=True)
        return [dict(r, user_name=self.names.get(int(r["user_id"]), "")) for r in rows[:limit]]

    async def purge(self) -> int:
        now = datetime.now(UTC)
        dead = [k for k, r in self.rows.items() if r["expires_at"] <= now]
        for k in dead:
            del self.rows[k]
        return len(dead)

    async def delete_user(self, uid: int) -> int:
        dead = [k for k, r in self.rows.items() if int(r["user_id"]) == int(uid)]
        for k in dead:
            del self.rows[k]
        return len(dead)

    async def recent_ok(self, eid: Any, uid: int, source: str, code_sha: str, limit: int = 5) -> list[dict[str, Any]]:
        rows = [r for r in self._live() if r["enterprise_id"] == eid and int(r["user_id"]) == int(uid)
                and r["status"] == "ok" and (r.get("outputs") or {}).get("source") == source
                and (not code_sha or r["code_sha256"] == code_sha)]
        return [dict(r) for r in sorted(rows, key=lambda r: r["created_at"], reverse=True)[:limit]]

    async def count_recent(self, eid: Any, uid: int, since: datetime) -> int:
        return sum(1 for r in self.rows.values()
                   if r["enterprise_id"] == eid and int(r["user_id"]) == int(uid) and r["created_at"] > since)


_backend: Any = _PgBackend()


def make_row(*, run_id: str, eid: Any, uid: int, agent: str, conv_hash: str, status: str, purpose: str,
             code: str, code_sha256: str, inputs: list[dict[str, Any]], outputs: dict[str, Any],
             static_hits: list[str], rx_context: bool, names_available: bool, res: dict[str, Any] | None) -> dict[str, Any]:
    res = res or {}
    now = datetime.now(UTC)
    return {"run_id": run_id, "enterprise_id": eid, "user_id": int(uid), "agent": agent[:20],
            "conv_hash": conv_hash[:32], "status": status[:24], "purpose_enc": seal(purpose[:200]),
            "code_enc": seal(code), "code_sha256": code_sha256, "code_len": len(code), "inputs": inputs,
            "outputs": outputs, "static_hits": static_hits[:20], "rx_context": bool(rx_context),
            "names_available": bool(names_available),
            "rc": res.get("rc") if isinstance(res.get("rc"), int) else None,
            "timed_out": bool(res.get("timed_out")), "wall_ms": int(float(res.get("wall_s") or 0) * 1000),
            "cpu_ms": int(float(res.get("cpu_s") or 0) * 1000), "maxrss_mb": int(float(res.get("maxrss_mb") or 0)),
            "leftover_killed": int(res.get("leftover_killed") or 0), "created_at": now,
            "expires_at": now + timedelta(days=retention_days())}


# 运行来源等附加信息放进 outputs（JSONB·不加列——0028 的列集合有锁·三保险不必动）
META_KEYS = ("source", "source_version", "title", "params", "used", "tool_versions", "lang", "points", "digest_enc",
             "explain", "checks", "compare", "masked", "sched_id", "metrics", "saved_tool_versions",
             "billed")   # 按算力计费的企业（积分不足 1 分先累计时界面别说「不扣积分」）


def with_meta(outputs: dict[str, Any] | None, meta: dict[str, Any] | None) -> dict[str, Any]:
    """把来源（code / tpl:编号 / algo:编号）、模板版本、工具版本、积分等附加信息并进 outputs；只收登记过的键。"""
    out = dict(outputs or {})
    for k in META_KEYS:
        if meta and k in meta and meta[k] not in (None, "", [], {}):
            out[k] = meta[k]
    return out


async def record(row: dict[str, Any]) -> bool:
    """写一行（永不抛·写不进只记日志）。"""
    try:
        await _backend.insert(row)
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[compute_runs] 写运行记录失败: {type(exc).__name__}")
        return False


def view(r: dict[str, Any]) -> dict[str, Any]:
    """给老板看的一行（不含程序原文）。"""
    created = r.get("created_at")
    return {"run_id": r.get("run_id"), "at": created.timestamp() if isinstance(created, datetime) else None,
            "user": str(r.get("user_name") or ""), "agent": r.get("agent") or "", "status": r.get("status") or "",
            "purpose": unseal(str(r.get("purpose_enc") or "")) or "", "rx": bool(r.get("rx_context")),
            "names_available": bool(r.get("names_available", True)),
            "outputs": r.get("outputs") or {}, "static_hits": r.get("static_hits") or [],
            "wall_ms": int(r.get("wall_ms") or 0), "maxrss_mb": int(r.get("maxrss_mb") or 0),
            "cpu_ms": int(r.get("cpu_ms") or 0), "points": int((r.get("outputs") or {}).get("points") or 0),
            "billed": bool((r.get("outputs") or {}).get("billed")),
            "timed_out": bool(r.get("timed_out")), "has_code": bool(r.get("code_enc")),
            "code_len": int(r.get("code_len") or 0)}


async def list_for(eid: Any, limit: int = 50) -> list[dict[str, Any]]:
    return [view(r) for r in await _backend.list_ent(eid, max(1, min(200, int(limit))))]


async def list_mine(eid: Any, uid: int, limit: int = 50) -> list[dict[str, Any]]:
    """员工（以及经理、老板自己）看自己的计算记录——只本人的，不含程序原文。"""
    return [view(r) for r in await _backend.list_user(eid, int(uid), max(1, min(200, int(limit))))]


async def code_of_mine(eid: Any, uid: int, run_id: str) -> dict[str, Any] | None:
    """看自己那次计算的程序原文（调用方已再验身）：不是本人的 → None（和不存在一样）。"""
    r = await _backend.get(eid, run_id)
    if not r or int(r.get("user_id") or -1) != int(uid):
        return None
    return {"run_id": run_id, "code": unseal(str(r.get("code_enc") or "")), "code_sha256": r.get("code_sha256") or "",
            "purpose": unseal(str(r.get("purpose_enc") or "")) or ""}


async def code_of(eid: Any, run_id: str) -> dict[str, Any] | None:
    r = await _backend.get(eid, run_id)
    if not r:
        return None
    return {"run_id": run_id, "code": unseal(str(r.get("code_enc") or "")), "code_sha256": r.get("code_sha256") or "",
            "purpose": unseal(str(r.get("purpose_enc") or "")) or ""}


async def forget_user(user_id: int) -> int:
    """删除账户时连带删这个人的全部运行记录（永不抛）。"""
    try:
        return int(await _backend.delete_user(int(user_id)))
    except Exception as exc:  # noqa: BLE001
        print(f"[compute_runs] 删除账户连带删运行记录失败(到期清理兜底): {type(exc).__name__}")
        return 0


async def purge() -> int:
    try:
        return int(await _backend.purge())
    except Exception as exc:  # noqa: BLE001
        print(f"[compute_runs] 到期清理失败: {type(exc).__name__}")
        return 0


async def loop() -> None:
    """main 生命周期里每小时一趟：到期（默认 30 天）的运行记录整行删。COMPUTE_RUNS_SWEEP_SEC=0 关（别关）。"""
    try:
        every = int(os.getenv("COMPUTE_RUNS_SWEEP_SEC", "3600"))
    except ValueError:
        every = 3600
    if every <= 0:
        return
    await asyncio.sleep(90)
    while True:
        t0 = time.monotonic()
        await purge()
        await asyncio.sleep(max(60.0, every - (time.monotonic() - t0)))
