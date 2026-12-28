"""C6-9 AI 工作日志 + C6-2 中风险动作「事后可撤销」 + 每周价值报告。

**一本账**：AI 自动执行的每一件事（低 / 中 / 高都记·不只中风险）一行：谁（哪位 AI 同事·替谁办）/ 做了什么 / 为什么 /
依据（企业规矩 / 平台规则 / AI 的判断）/ 结果 / 能不能撤销。老板与经理按人、按类别看；员工只看与自己有关的（替他办的 / 他负责的）。
文字过价格红线（`compute_guard.guard_texts_now`·宽名单读不到 = 所有数字抹掉），**不存客户聊天原文**（调用方给的是一句摘要）。

**可撤销**（C6-2）：中风险的自动动作调用方带上「撤销怎么做」（`undo=(处理名, 参数)`·参数加密存 `field_crypto`）→ 这一行
`undo_status=open`、30 天内（`AI_UNDO_DAYS`）老板 / 负责人在通知中心「可撤销的自动操作」一键撤销：先在库里原子占用（只撤一次），
再调登记的处理函数（`register_undo`）；撤成 / 撤不成都如实写回。超过 30 天 = 过期不能撤。

**熔断计数**（C6-8·shared/auto_breaker）也从这本账里数（同一个事实来源）。

**每周价值报告**：只用计数与估算公式，写明「估算」；每周一推一次进通知中心（老板与经理），月报（shared/ai_report）多一
段同口径的汇总。

保存 `AI_WORKLOG_DAYS`（默认 180）天。单测默认关（conftest `AI_WORKLOG=0`·不连库）；专测 `use_memory()`。
"""
from __future__ import annotations

import json
import os
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS ai_work_log ("
    " log_id BIGSERIAL PRIMARY KEY,"
    " enterprise_id INTEGER,"
    " action_key VARCHAR(48) NOT NULL,"
    " category VARCHAR(24) NOT NULL DEFAULT '',"
    " level VARCHAR(8) NOT NULL DEFAULT 'low',"
    " actor VARCHAR(40) NOT NULL DEFAULT '',"
    " actor_uid BIGINT,"
    " owner_uid BIGINT,"
    " summary TEXT NOT NULL DEFAULT '',"
    " why TEXT NOT NULL DEFAULT '',"
    " basis TEXT NOT NULL DEFAULT '',"
    " ok BOOLEAN NOT NULL DEFAULT TRUE,"
    " result VARCHAR(200) NOT NULL DEFAULT '',"
    " undo_kind VARCHAR(48) NOT NULL DEFAULT '',"
    " undo_args TEXT NOT NULL DEFAULT '',"
    " undo_status VARCHAR(10) NOT NULL DEFAULT 'none',"
    " undo_until TIMESTAMPTZ,"
    " undone_by_uid BIGINT,"
    " undone_at TIMESTAMPTZ,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_ai_work_log_ent ON ai_work_log (enterprise_id, created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_ai_work_log_cat ON ai_work_log (enterprise_id, category, created_at DESC)",
)
COLS = ("log_id", "enterprise_id", "action_key", "category", "level", "actor", "actor_uid", "owner_uid", "summary", "why",
        "basis", "ok", "result", "undo_kind", "undo_args", "undo_status", "undo_until", "undone_by_uid", "undone_at",
        "created_at")
UNDO_STATES = ("none", "open", "undoing", "undone", "failed")
ACTORS: dict[str, str] = {"orchestrator": "Nova", "sales": "Aria", "client": "Iris", "cockpit": "Atlas",
                          "concierge": "Ann", "secretary": "Esther", "argus": "Argus", "system": "系统"}
MSG: dict[str, str] = {
    "no_entry": "没有这条记录，或不属于你",
    "cannot_undo": "这条自动操作不能撤销",
    "expired": "已经超过 30 天，不能撤销了",
    "done": "这条已经撤销过了",
    "busy": "正在撤销，请稍后刷新",
    "no_handler": "这一类操作暂时不支持一键撤销，请到对应页面手动改回",
    "failed": "没撤成：{x}",
}
_READY: dict[str, bool] = {"ok": False}
UndoFn = Callable[[dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]]
_UNDO: dict[str, UndoFn] = {}


def enabled() -> bool:
    return os.getenv("AI_WORKLOG", "1") != "0"


def undo_days() -> int:
    try:
        return max(1, min(90, int(os.getenv("AI_UNDO_DAYS", "30"))))
    except ValueError:
        return 30


def keep_days() -> int:
    try:
        return max(30, int(os.getenv("AI_WORKLOG_DAYS", "180")))
    except ValueError:
        return 180


def register_undo(kind: str, fn: UndoFn) -> None:
    """登记一类「怎么撤销」：fn(参数, 撤销人) → {"ok": bool, "error"?: 人话}。C3 的 CRM 回写等在自己的模块里登记。"""
    _UNDO[str(kind)] = fn


class WorklogError(Exception):
    def __init__(self, key: str, status: int = 400, **kw: Any) -> None:
        text = MSG.get(key, key)
        try:
            text = text.format(**kw)
        except (KeyError, IndexError, ValueError):
            pass
        super().__init__(text)
        self.key, self.status, self.message = key, status, text


def _now() -> datetime:
    return datetime.now(UTC)


# ── 后端 ──────────────────────────────────────────────────────────────────────────────────
class MemBackend:
    def __init__(self) -> None:
        self.rows: dict[int, dict[str, Any]] = {}
        self._seq = 0
        self.fail = False

    def _chk(self) -> None:
        if self.fail:
            raise ConnectionError("db down")

    async def insert(self, row: dict[str, Any]) -> int:
        self._chk()
        self._seq += 1
        self.rows[self._seq] = {**{c: None for c in COLS}, **row, "log_id": self._seq,
                                "created_at": row.get("created_at") or _now()}
        return self._seq

    async def rows_for(self, eid: int | None, *, since: datetime, uid: int | None, mine: int | None,
                   category: str | None, undoable: bool, limit: int) -> list[dict[str, Any]]:
        self._chk()
        out = []
        for r in sorted(self.rows.values(), key=lambda x: -int(x["log_id"])):
            if eid is not None and r.get("enterprise_id") != eid:
                continue
            if r["created_at"] < since:
                continue
            if uid is not None and r.get("actor_uid") != uid and r.get("owner_uid") != uid:
                continue
            if mine is not None and r.get("actor_uid") != mine and r.get("owner_uid") != mine:
                continue
            if category and r.get("category") != category:
                continue
            if undoable and r.get("undo_status") != "open":
                continue
            out.append(dict(r))
        return out[:limit]

    async def get(self, eid: int | None, log_id: int) -> dict[str, Any] | None:
        self._chk()
        r = self.rows.get(int(log_id))
        if r is None or (eid is not None and r.get("enterprise_id") != eid):
            return None
        return dict(r)

    async def claim(self, eid: int | None, log_id: int) -> dict[str, Any] | None:
        self._chk()
        r = self.rows.get(int(log_id))
        if (r is None or (eid is not None and r.get("enterprise_id") != eid) or r.get("undo_status") != "open"
                or r.get("undo_until") is None or r["undo_until"] <= _now()):
            return None
        r["undo_status"] = "undoing"
        return dict(r)

    async def finish(self, log_id: int, status: str, by_uid: int | None, result: str) -> None:
        self._chk()
        r = self.rows.get(int(log_id))
        if r is not None:
            r.update(undo_status=status, undone_by_uid=by_uid, undone_at=_now(),
                     result=(result or r.get("result") or "")[:200])

    async def count(self, eid: int | None, category: str, since: datetime) -> int:
        self._chk()
        return sum(1 for r in self.rows.values() if r.get("enterprise_id") == eid and r.get("category") == category
                   and r["created_at"] >= since)

    async def count_key(self, eid: int | None, key: str, since: datetime) -> int:
        self._chk()
        return sum(1 for r in self.rows.values() if r.get("enterprise_id") == eid and r.get("action_key") == key
                   and r["created_at"] >= since)

    async def recent_ok(self, eid: int | None, category: str, n: int) -> list[bool]:
        self._chk()
        rows = sorted((r for r in self.rows.values() if r.get("enterprise_id") == eid and r.get("category") == category),
                      key=lambda x: -int(x["log_id"]))
        return [bool(r.get("ok")) for r in rows[:n]]

    async def stats(self, eid: int | None, since: datetime, until: datetime) -> list[dict[str, Any]]:
        self._chk()
        agg: dict[tuple[str, bool], int] = {}
        for r in self.rows.values():
            if r.get("enterprise_id") != eid or not (since <= r["created_at"] < until):
                continue
            k = (str(r.get("action_key")), bool(r.get("ok")))
            agg[k] = agg.get(k, 0) + 1
        return [{"action_key": k, "ok": ok, "n": n} for (k, ok), n in agg.items()]

    async def forget_personal(self, uid: int, kinds: tuple[str, ...]) -> int:
        self._chk()
        n = 0
        for r in self.rows.values():
            if (r.get("undo_kind") in kinds and int(uid) in (r.get("actor_uid"), r.get("owner_uid"))
                    and (r.get("undo_args") or r.get("undo_status") in ("open", "undoing"))):
                r.update(undo_args="", undo_until=None,
                         undo_status="none" if r.get("undo_status") in ("open", "undoing") else r.get("undo_status"))
                n += 1
        return n

    async def purge(self, days: int) -> int:
        self._chk()
        cut = _now() - timedelta(days=days)
        old = [k for k, r in self.rows.items() if r["created_at"] < cut]
        for k in old:
            self.rows.pop(k, None)
        return len(old)


class _PgBackend:
    async def _conn(self) -> Any:
        from poc_pharma.db import db_client
        return db_client.get_connection()

    async def _ready(self, conn: Any) -> None:
        if not _READY["ok"]:
            from poc_pharma.shared import ddl_guard
            await ddl_guard.run(conn, DDL, label="AI 工作日志")
            _READY["ok"] = True

    async def insert(self, row: dict[str, Any]) -> int:
        cols = [c for c in COLS if c not in ("log_id", "created_at") and c in row]
        async with await self._conn() as conn:
            await self._ready(conn)
            v = await conn.fetchval(
                f"INSERT INTO ai_work_log({', '.join(cols)}) VALUES({', '.join(f'${i + 1}' for i in range(len(cols)))}) "
                "RETURNING log_id", *[row[c] for c in cols])
            return int(v)

    async def rows_for(self, eid: int | None, *, since: datetime, uid: int | None, mine: int | None,
                   category: str | None, undoable: bool, limit: int) -> list[dict[str, Any]]:
        args: list[Any] = [since]
        where = ["created_at >= $1"]
        if eid is not None:
            args.append(int(eid))
            where.append(f"enterprise_id = ${len(args)}")
        for who in (uid, mine):
            if who is not None:
                args.append(int(who))
                where.append(f"(actor_uid = ${len(args)} OR owner_uid = ${len(args)})")
        if category:
            args.append(str(category))
            where.append(f"category = ${len(args)}")
        if undoable:
            where.append("undo_status = 'open'")
        args.append(int(limit))
        async with await self._conn() as conn:
            await self._ready(conn)
            rows = await conn.fetch(f"SELECT {', '.join(COLS)} FROM ai_work_log WHERE {' AND '.join(where)} "
                                    f"ORDER BY log_id DESC LIMIT ${len(args)}", *args)
        return [dict(r) for r in rows]

    async def get(self, eid: int | None, log_id: int) -> dict[str, Any] | None:
        async with await self._conn() as conn:
            await self._ready(conn)
            if eid is None:
                r = await conn.fetchrow(f"SELECT {', '.join(COLS)} FROM ai_work_log WHERE log_id=$1", int(log_id))
            else:
                r = await conn.fetchrow(f"SELECT {', '.join(COLS)} FROM ai_work_log WHERE log_id=$1 AND enterprise_id=$2",
                                        int(log_id), int(eid))
        return dict(r) if r else None

    async def claim(self, eid: int | None, log_id: int) -> dict[str, Any] | None:
        ent = "" if eid is None else " AND enterprise_id=$2"
        args: list[Any] = [int(log_id)] + ([] if eid is None else [int(eid)])
        async with await self._conn() as conn:
            await self._ready(conn)
            r = await conn.fetchrow(
                "UPDATE ai_work_log SET undo_status='undoing' WHERE log_id=$1 AND undo_status='open' "
                f"AND undo_until > now(){ent} RETURNING {', '.join(COLS)}", *args)
        return dict(r) if r else None

    async def finish(self, log_id: int, status: str, by_uid: int | None, result: str) -> None:
        async with await self._conn() as conn:
            await self._ready(conn)
            await conn.execute("UPDATE ai_work_log SET undo_status=$2, undone_by_uid=$3, undone_at=now(), "
                               "result=CASE WHEN $4 = '' THEN result ELSE $4 END WHERE log_id=$1",
                               int(log_id), status, by_uid, (result or "")[:200])

    async def count(self, eid: int | None, category: str, since: datetime) -> int:
        async with await self._conn() as conn:
            await self._ready(conn)
            v = await conn.fetchval("SELECT count(*) FROM ai_work_log WHERE enterprise_id IS NOT DISTINCT FROM $1 "
                                    "AND category=$2 AND created_at >= $3", eid, category, since)
        return int(v or 0)

    async def count_key(self, eid: int | None, key: str, since: datetime) -> int:
        async with await self._conn() as conn:
            await self._ready(conn)
            v = await conn.fetchval("SELECT count(*) FROM ai_work_log WHERE enterprise_id IS NOT DISTINCT FROM $1 "
                                    "AND action_key=$2 AND created_at >= $3", eid, key, since)
        return int(v or 0)

    async def recent_ok(self, eid: int | None, category: str, n: int) -> list[bool]:
        async with await self._conn() as conn:
            await self._ready(conn)
            rows = await conn.fetch("SELECT ok FROM ai_work_log WHERE enterprise_id IS NOT DISTINCT FROM $1 AND category=$2 "
                                    "ORDER BY log_id DESC LIMIT $3", eid, category, int(n))
        return [bool(r["ok"]) for r in rows]

    async def stats(self, eid: int | None, since: datetime, until: datetime) -> list[dict[str, Any]]:
        async with await self._conn() as conn:
            await self._ready(conn)
            rows = await conn.fetch("SELECT action_key, ok, count(*) AS n FROM ai_work_log WHERE enterprise_id IS NOT "
                                    "DISTINCT FROM $1 AND created_at >= $2 AND created_at < $3 GROUP BY action_key, ok",
                                    eid, since, until)
        return [{"action_key": str(r["action_key"]), "ok": bool(r["ok"]), "n": int(r["n"] or 0)} for r in rows]

    async def forget_personal(self, uid: int, kinds: tuple[str, ...]) -> int:
        async with await self._conn() as conn:
            await self._ready(conn)
            res = await conn.execute(
                "UPDATE ai_work_log SET undo_args = '', undo_until = NULL, "
                "undo_status = CASE WHEN undo_status IN ('open', 'undoing') THEN 'none' ELSE undo_status END "
                "WHERE undo_kind = ANY($2::text[]) AND (actor_uid = $1 OR owner_uid = $1) "
                "AND (undo_args <> '' OR undo_status IN ('open', 'undoing'))", int(uid), list(kinds))
        try:
            return int(str(res).split()[-1])
        except (ValueError, IndexError):
            return 0

    async def purge(self, days: int) -> int:
        async with await self._conn() as conn:
            await self._ready(conn)
            res = await conn.execute("DELETE FROM ai_work_log WHERE created_at < now() - make_interval(days => $1)",
                                     int(days))
        try:
            return int(str(res).split()[-1])
        except (ValueError, IndexError):
            return 0


_backend: Any = _PgBackend()


def use_memory() -> MemBackend:
    global _backend
    b = MemBackend()
    _backend = b
    return b


def use_pg() -> None:
    global _backend
    _backend = _PgBackend()


# ── 写 ──────────────────────────────────────────────────────────────────────────────────
async def _guard(texts: list[str]) -> list[str]:
    """价格红线：宽名单整份判一次，命中 → 价格与裸数字抹掉；名单读不到 → 一律当命中（从严）。"""
    try:
        from poc_pharma.shared import compute_guard
        out, _hit = await compute_guard.guard_texts_now(texts)
        return out
    except Exception:  # noqa: BLE001 - 判不了：数字一律抹掉
        import re
        return [re.sub(r"\d", "〔…〕", t) for t in texts]


def _clip(s: Any, n: int) -> str:
    return str(s or "").replace("\x00", "").strip()[:n]


async def record(eid: int | None, key: str, *, actor: str = "system", actor_uid: int | None = None,
                 owner_uid: int | None = None, summary: str, why: str = "", basis: str = "", ok: bool = True,
                 result: str = "", undo: tuple[str, dict[str, Any]] | None = None, level: str | None = None) -> int | None:
    """记一件 AI 自动办的事。返回日志编号；没开 / 写不进 → None（绝不抛·不影响主流程）。
    summary=做了什么（一句摘要·不放客户原话）/ why=为什么 / basis=依据（企业规矩 / 平台规则 / AI 的判断）。
    undo=(处理名, 参数)：中风险动作「撤销怎么做」——带了且登记过处理名才可撤销（30 天）。写完顺手看一眼要不要熔断（C6-8）。"""
    if not enabled():
        return None
    try:
        from poc_pharma.shared import action_risk
        cat = action_risk.category_of(key) or ""
        lv = level or action_risk.level_for(eid, key)
        s, w, b, res = await _guard([_clip(summary, 300), _clip(why, 300), _clip(basis, 200), _clip(result, 200)])
        row: dict[str, Any] = {"enterprise_id": int(eid) if eid is not None else None, "action_key": _clip(key, 48),
                               "category": cat, "level": lv, "actor": _clip(actor, 40),
                               "actor_uid": int(actor_uid) if actor_uid else None,
                               "owner_uid": int(owner_uid) if owner_uid else None,
                               "summary": s, "why": w, "basis": b, "ok": bool(ok), "result": res,
                               "undo_kind": "", "undo_args": "", "undo_status": "none", "undo_until": None}
        if undo and ok and str(undo[0]) in _UNDO:
            from poc_pharma.shared import field_crypto
            row.update(undo_kind=_clip(undo[0], 48), undo_status="open",
                       undo_args=field_crypto.encrypt(json.dumps(undo[1] or {}, ensure_ascii=False, default=str)),
                       undo_until=_now() + timedelta(days=undo_days()))
        lid = int(await _backend.insert(row))
    except Exception as exc:  # noqa: BLE001
        print(f"[ai_worklog] 工作日志没写进去(忽略): {type(exc).__name__}")
        return None
    if cat:
        try:
            from poc_pharma.shared import auto_breaker
            await auto_breaker.after_record(eid, cat, ok=bool(ok))
        except Exception:  # noqa: BLE001
            pass
    return lid


# ── 读 / 撤销 ─────────────────────────────────────────────────────────────────────────────
def _iso(v: Any) -> str:
    try:
        return v.isoformat() if v else ""
    except Exception:  # noqa: BLE001
        return str(v or "")


def _actor_name(r: dict[str, Any]) -> str:
    a = str(r.get("actor") or "")
    return ACTORS.get(a, a or "系统")


def view(r: dict[str, Any], names: dict[int, str] | None = None) -> dict[str, Any]:
    from poc_pharma.shared import action_risk
    names = names or {}
    st = str(r.get("undo_status") or "none")
    until = r.get("undo_until")
    if st == "open" and until is not None and until <= _now():
        st = "expired"
    who = r.get("actor_uid") or r.get("owner_uid")
    return {"id": int(r["log_id"]), "at": _iso(r.get("created_at")), "action": str(r.get("action_key") or ""),
            "action_name": action_risk.name_of(str(r.get("action_key") or "")),
            "category": str(r.get("category") or ""),
            "category_name": action_risk.CATEGORIES.get(str(r.get("category") or ""), ""),
            "level": str(r.get("level") or "low"), "actor": _actor_name(r),
            "for": names.get(int(who), "") if who else "", "owner_uid": r.get("owner_uid"),
            "summary": str(r.get("summary") or ""), "why": str(r.get("why") or ""), "basis": str(r.get("basis") or ""),
            "ok": bool(r.get("ok")), "result": str(r.get("result") or ""),
            "undo": st, "undo_until": _iso(until) if st in ("open", "expired") else ""}


def _biz(user: dict[str, Any]) -> bool:
    return str(user.get("role") or "") in ("boss", "manager")


async def _names(eid: int | None) -> dict[int, str]:
    if eid is None:
        return {}
    try:
        from poc_pharma.shared import webauth
        return {int(m["user_id"]): str(m.get("name") or m.get("account") or "")
                for m in await webauth.list_enterprise_members(eid)}
    except Exception:  # noqa: BLE001
        return {}


def _no_enterprise(eid: Any) -> bool:
    """多租户下账号没有企业号 → 认不出是哪家的，一律不给（shared/tenant.py 的铁律：认不出企业→ 拒绝，绝不回落全库）。原来企业
    号为空时整句不加企业条件 = 这类账号看得到、撤得了**所有企业**的记录。单租户照旧（本库即本企业）。判不了是不是多租
    户 → 当是（从严）。"""
    if eid is not None:
        return False
    try:
        from poc_pharma.shared import tenant
        return bool(tenant.is_multi_tenant_sync())
    except Exception:  # noqa: BLE001
        return True


async def list_for(user: dict[str, Any], *, days: int = 7, uid: int | None = None, category: str | None = None,
                   undoable: bool = False, limit: int = 200) -> list[dict[str, Any]]:
    """老板 / 经理：本企业全部（可按人 / 类别筛）；其他人：只看替自己办的 / 自己负责的。"""
    eid = user.get("enterprise_id")
    if _no_enterprise(eid):
        return []
    since = _now() - timedelta(days=max(1, min(int(days), keep_days())))
    mine = None if _biz(user) else int(user["user_id"])
    rows = await _backend.rows_for(int(eid) if eid is not None else None, since=since, uid=uid if _biz(user) else None,
                               mine=mine, category=category or None, undoable=undoable,
                               limit=max(1, min(int(limit), 500)))
    names = await _names(eid)
    return [view(r, names) for r in rows]


def _may_undo(user: dict[str, Any], r: dict[str, Any]) -> bool:
    if str(user.get("role") or "") == "boss":
        return True
    try:
        return r.get("owner_uid") is not None and int(r["owner_uid"]) == int(user["user_id"])
    except (TypeError, ValueError, KeyError):
        return False


async def undo(user: dict[str, Any], log_id: int) -> dict[str, Any]:
    """一键撤销（老板 / 这条的负责人）。先在库里原子占用（只撤一次）→ 调登记的处理函数 → 写回结果。"""
    eid = user.get("enterprise_id")
    if _no_enterprise(eid):
        raise WorklogError("no_entry", 404)
    e = int(eid) if eid is not None else None
    r = await _backend.get(e, int(log_id))
    if r is None or not _may_undo(user, r):
        raise WorklogError("no_entry", 404)
    st = str(r.get("undo_status") or "none")
    if st == "none":
        raise WorklogError("cannot_undo", 409)
    if st == "undone":
        raise WorklogError("done", 409)
    if st == "undoing":
        raise WorklogError("busy", 409)
    if st == "open" and (r.get("undo_until") is None or r["undo_until"] <= _now()):
        raise WorklogError("expired", 409)
    fn = _UNDO.get(str(r.get("undo_kind") or ""))
    if fn is None:
        raise WorklogError("no_handler", 409)
    got = await _backend.claim(e, int(log_id))
    if got is None:
        raise WorklogError("busy", 409)
    try:
        from poc_pharma.shared import field_crypto
        args = json.loads(field_crypto.decrypt(str(got.get("undo_args") or "")) or "{}")
        res = await fn(args if isinstance(args, dict) else {}, user)
    except Exception as exc:  # noqa: BLE001
        res = {"ok": False, "error": type(exc).__name__}
    ok = bool(res.get("ok"))
    await _backend.finish(int(log_id), "undone" if ok else "failed", int(user["user_id"]),
                          "已撤销" if ok else f"撤销失败：{str(res.get('error') or '')[:80]}")
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("ai_action_undo", enterprise_id=e, key=str(r.get("action_key")), ok=ok,
                     by_uid=user.get("user_id"), log_id=int(log_id))
    except Exception:  # noqa: BLE001
        pass
    if not ok:
        raise WorklogError("failed", 409, x=str(res.get("error") or "处理没成功"))
    return {"ok": True, "id": int(log_id)}


# ── 删账户连带────────────────────────────────────────────────────────
# 撤销参数里存着个人资料的旧值（显示名 / 称呼 / 职务 / 个人指令的原文·加密）。删账户原来不碰这张表：密文留到日志保存期满，
# 老板点「撤销」还会把旧资料写回已经去标识的账号。带个人资料的撤销处理名登记在这里——删账户时把这个人名下这几类的
# 撤销参数清空、改成不可撤销（日志那一行本身是企业的留痕：做了什么、为什么，照旧保留）。
PERSONAL_UNDO_KINDS: tuple[str, ...] = ("profile_restore",)


async def forget_user(uid: int) -> int:
    """删账号：这个人名下带个人资料的撤销参数清空、不再可撤销。幂等（没有残留就什么都不动）；返回清了几条。
    没开 / 表还没有 / 库不通 → 0、不抛（account_lifecycle 的补删循环会再来）。"""
    try:
        return int(await _backend.forget_personal(int(uid), PERSONAL_UNDO_KINDS) or 0)
    except Exception as exc:  # noqa: BLE001
        print(f"[ai_worklog] 删账号连带清撤销参数失败(补删循环会再来): {type(exc).__name__}")
        return 0


async def _account_state(uid: int) -> str:
    """账号现在的状态：'active' / 'gone'（停用、已删除去标识、不存在）/ 'unknown'（读不到）。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            row = await conn.fetchrow("SELECT account, status FROM app_users WHERE user_id=$1", int(uid))
    except Exception:  # noqa: BLE001
        return "unknown"
    if not row:
        return "gone"
    if str(row["account"] or "").startswith("deleted-") or str(row["status"] or "active") != "active":
        return "gone"
    return "active"


# ── 内置撤销：对话里改了自己的个人资料（update_my_profile 被企业调成「中」时）───────────────────────
async def _undo_profile(args: dict[str, Any], by: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.shared import user_profile
    uid = args.get("uid")
    fields = args.get("fields")
    if not isinstance(fields, dict) or uid is None:
        return {"ok": False, "error": "缺少原值"}
    if str(by.get("role") or "") != "boss" and int(by["user_id"]) != int(uid):
        return {"ok": False, "error": "只能撤销自己的资料改动"}
    # 账号已停用 / 已删除（去标识）→ 不把旧资料写回去（删除不能被一次「撤销」撤回）；状态读不到也不写（从严）
    state = await _account_state(int(uid))
    if state != "active":
        return {"ok": False, "error": "这个账号已停用或已删除，旧资料不再写回" if state == "gone" else "暂时确认不了这个账号的状态，没有写回"}
    await user_profile.update_profile(int(uid), {k: str(v or "") for k, v in fields.items()})
    return {"ok": True}


register_undo("profile_restore", _undo_profile)


# ── 熔断计数（shared/auto_breaker 调）─────────────────────────────────────────────────────────
async def count_since(eid: int | None, category: str, seconds: float) -> int:
    return int(await _backend.count(eid, category, _now() - timedelta(seconds=seconds)))


async def count_key_since(eid: int | None, key: str, seconds: float) -> int:
    """某一个动作最近这么多秒记了几件（熔断按动作看名额用·F3）。"""
    return int(await _backend.count_key(eid, str(key), _now() - timedelta(seconds=seconds)))


async def recent_ok(eid: int | None, category: str, n: int) -> list[bool]:
    return [bool(x) for x in await _backend.recent_ok(eid, category, n)]


# ── 每周价值报告（只用计数与估算公式）────────────────────────────────────────────────────────────
VALUE_NOTE = ("以上是估算：「约省手工操作」＝每件自动办成的事按这类事平常要人手做的次数折算（多数按 1 次，追凭证、冲突收敛按 2 次），"
              "「约省时间」＝每件按几分钟折算；没有用到任何金额、价格或聊天原文。")


async def _approvals_asked(eid: int | None, since: datetime, until: datetime) -> int | None:
    """读不到 → None（报告里写「暂时统计不到」）。"""
    try:
        from poc_pharma.db import db_client
        from poc_pharma.shared import tenant
        multi = tenant.is_multi_tenant_sync()
        async with db_client.get_connection() as conn:
            if multi:
                v = await conn.fetchval("SELECT count(*) FROM approval_requests WHERE created_at >= $1 AND created_at < $2 "
                                        "AND enterprise_id = $3 AND status <> 'CONSUMED' AND NOT COALESCE(is_test, FALSE)",
                                        since, until, eid)
            else:
                v = await conn.fetchval("SELECT count(*) FROM approval_requests WHERE created_at >= $1 AND created_at < $2 "
                                        "AND status <> 'CONSUMED' AND NOT COALESCE(is_test, FALSE)", since, until)
        return int(v or 0)
    except Exception:  # noqa: BLE001
        return None


async def value_report(eid: int | None, *, since: datetime, until: datetime) -> dict[str, Any]:
    """一段时间的价值汇总：只有计数与估算。"""
    from poc_pharma.shared import action_risk
    rows = await _backend.stats(int(eid) if eid is not None else None, since, until)
    done = sum(r["n"] for r in rows if r["ok"])
    failed = sum(r["n"] for r in rows if not r["ok"])
    steps = mins = 0
    for r in rows:
        if r["ok"]:
            s, m = action_risk.factors(r["action_key"])
            steps += s * r["n"]
            mins += m * r["n"]
    conflicts = sum(r["n"] for r in rows if r["ok"] and r["action_key"] == "conflict_resolved")
    by_cat: dict[str, int] = {}
    for r in rows:
        if r["ok"]:
            name = action_risk.name_of(r["action_key"])
            by_cat[name] = by_cat.get(name, 0) + int(r["n"])
    return {"since": _iso(since), "until": _iso(until), "done": done, "failed": failed, "manual_steps_est": steps,
            "minutes_est": mins, "conflicts_resolved": conflicts,
            "approvals_asked": await _approvals_asked(eid, since, until),
            "top": sorted(({"name": k, "n": v} for k, v in by_cat.items()), key=lambda x: -int(str(x["n"])))[:8],
            "estimate": True, "note": VALUE_NOTE}


def value_text(rep: dict[str, Any], *, period: str = "本周") -> str:
    asked = rep.get("approvals_asked")
    asked_txt = f"找人拍板 {int(asked):,} 次" if isinstance(asked, int) else "找人拍板的次数暂时统计不到"
    hours = int(rep.get("minutes_est") or 0) / 60.0
    return (f"{period} AI 同事自动办成 {int(rep.get('done') or 0):,} 件事，约省 {int(rep.get('manual_steps_est') or 0):,} 次"
            f"手工操作（约 {hours:.1f} 小时·估算），信息不一致自动收敛 {int(rep.get('conflicts_resolved') or 0):,} 件，"
            f"{asked_txt}。这是按次数折算的估算，明细在「员工与权限 → AI 工作日志」。")


async def push_weekly(today: datetime | None = None) -> int:
    """每周一推上一周的价值报告（老板与经理·每企业每周一次·去重键）。没有任何自动办的事 → 不推。返回推了几家。"""
    now = today or _now()
    monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    since, until = monday - timedelta(days=7), monday
    tag = since.strftime("%Y-%m-%d")
    from poc_pharma.shared import secretary_outbox, tenant
    try:
        if tenant.is_multi_tenant_sync():
            from poc_pharma.db import db_client
            async with db_client.get_connection() as conn:
                eids = [int(r["enterprise_id"]) for r in await conn.fetch(
                    "SELECT enterprise_id FROM enterprises WHERE status='active'")]
        else:
            own = await tenant.own_eid()
            eids = [int(own)] if own else []
    except Exception:  # noqa: BLE001
        return 0
    n = 0
    for eid in eids:
        try:
            rep = await value_report(eid, since=since, until=until)
            if not rep["done"] and not rep["failed"]:
                continue
            r = await secretary_outbox._get_redis()
            if not await r.set(f"aiworklog:weekly:{eid}:{tag}", "1", nx=True, ex=15 * 86400):
                continue
        except Exception:  # noqa: BLE001 - 去重键写不了就不推（宁可少一条也别刷屏）
            continue
        await secretary_outbox.notify_secretary(value_text(rep, period="上周"), from_agent="team", eid=eid,
                                                audience="all", dedup=f"aivalue:{tag}")
        n += 1
    return n


async def loop() -> None:
    """main 生命周期里：每小时一趟——周一推上周的价值报告；顺手清过期日志。"""
    import asyncio
    await asyncio.sleep(180)
    last_purge = 0.0
    while True:
        try:
            if enabled():
                if _now().weekday() == 0:
                    await push_weekly()
                if time.time() - last_purge > 86400:
                    await _backend.purge(keep_days())
                    last_purge = time.time()
        except Exception as exc:  # noqa: BLE001
            print(f"[ai_worklog] 一轮失败(下轮再来): {type(exc).__name__}")
        await asyncio.sleep(3600)


__all__ = ["DDL", "MSG", "MemBackend", "VALUE_NOTE", "WorklogError", "count_key_since", "count_since", "list_for", "loop", "push_weekly",
           "record", "recent_ok", "register_undo", "undo", "use_memory", "value_report", "value_text", "view"]
