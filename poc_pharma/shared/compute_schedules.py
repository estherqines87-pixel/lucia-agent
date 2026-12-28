"""计算沙箱·定时重算。

「程序由你确认后锁定，每周自动跑」：老板 / 经理从算法库里挑一个算法（或一个出厂模板），选系统数据集当输入
（live:<数据集> 现取 / snapshot:latest:<数据集> 最近一份快照），定每天 / 每周 / 每月几点跑。创建时再验身＝确认，
**程序指纹钉死**：算法换了版本、模板升级了，定时就停下来等人重新确认，绝不悄悄换程序跑。

每次跑都**按发起人身份**重新判：账号还在职、还有「写程序算数」能力、还是老板 / 经理（数据集是经营数据）、企业总开关
FF_COMPUTE_SANDBOX 与定时开关 FF_COMPUTE_SCHEDULE 都开着、不是托管企业；算法没停用、敏感算法仍只给老板 / 经理。不满足
→ 停跑（暂停）并通知（通知中心点名给发起人·发起人停用了就告诉老板）；开关关着只是这次跳过、不暂停。不调用任何 AI（纯程
序执行），扣分只走计算点数口径（私有化本机算力恒 0·托管由接）。结果：文件按发起人存进加密的生成文件库（upload_vault·
origin=output·默认 90 天·只本人取）、摘要进通知中心；连续 3 次没算成 → 暂停并通知。迁移 0048（三保险：本模块 _DDL / 迁
移 / schema.sql 同一份）。
"""
from __future__ import annotations

import asyncio
import calendar
import json
import os
import re
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Any

_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS compute_schedules ("
    " sched_id TEXT PRIMARY KEY,"
    " enterprise_id INTEGER,"
    " owner_uid BIGINT NOT NULL,"
    " name VARCHAR(40) NOT NULL,"
    " program VARCHAR(60) NOT NULL,"
    " code_sha256 TEXT NOT NULL,"
    " params JSONB NOT NULL DEFAULT '{}'::jsonb,"
    " inputs JSONB NOT NULL DEFAULT '[]'::jsonb,"
    " cadence VARCHAR(10) NOT NULL,"
    " weekday SMALLINT,"
    " monthday SMALLINT,"
    " hour SMALLINT NOT NULL DEFAULT 7,"
    " lang VARCHAR(4) NOT NULL DEFAULT 'zh',"
    " status VARCHAR(10) NOT NULL DEFAULT 'active',"
    " paused_reason TEXT NOT NULL DEFAULT '',"
    " next_run_at TIMESTAMPTZ NOT NULL,"
    " last_run_at TIMESTAMPTZ,"
    " last_run_id TEXT NOT NULL DEFAULT '',"
    " last_status VARCHAR(24) NOT NULL DEFAULT '',"
    " last_summary TEXT NOT NULL DEFAULT '',"
    " last_files JSONB NOT NULL DEFAULT '[]'::jsonb,"
    " fail_count INTEGER NOT NULL DEFAULT 0,"
    " confirmed_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_compute_sched_due ON compute_schedules (status, next_run_at)",
    "CREATE INDEX IF NOT EXISTS idx_compute_sched_ent ON compute_schedules (enterprise_id)",
    "CREATE INDEX IF NOT EXISTS idx_compute_sched_owner ON compute_schedules (owner_uid)",
)

FLAG = "FF_COMPUTE_SCHEDULE"
CADENCES = ("daily", "weekly", "monthly")
MAX_PER_USER = 10
MAX_PER_ENT = 50
FAIL_PAUSE_AT = 3
CREATE_ROLES = ("boss", "manager")
_ID_RE = re.compile(r"^s_[0-9a-f]{16}$")
_PROG_RE = re.compile(r"^(algo:a_[0-9a-f]{16}|tpl:[a-z0-9_]{1,40})$")
NOTIFY_FROM = "compute"


class ScheduleError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def enabled(eid: Any) -> bool:
    from poc_pharma.shared import runtime_flags
    try:
        return bool(runtime_flags.is_on_for(int(eid), FLAG)) if eid is not None else bool(runtime_flags.is_on(FLAG))
    except Exception:  # noqa: BLE001
        return False


def next_run(cadence: str, hour: int, weekday: int | None, monthday: int | None, after: datetime) -> datetime:
    """下一次该跑的时刻（按本机时区·clock.tz()）。weekday 0=周一；monthday 1~31（月份没有这天 = 当月最后一天）。"""
    from poc_pharma.shared import clock
    tz = clock.tz()
    base = after.astimezone(tz)
    h = max(0, min(23, int(hour)))
    for add in range(0, 400):
        d = (base + timedelta(days=add)).date()
        if cadence == "weekly" and d.weekday() != int(weekday or 0):
            continue
        if cadence == "monthly":
            last = calendar.monthrange(d.year, d.month)[1]
            if d.day != min(max(1, int(monthday or 1)), last):
                continue
        cand = datetime(d.year, d.month, d.day, h, 0, tzinfo=tz)
        if cand > base:
            return cand.astimezone(UTC)
    return (base + timedelta(days=1)).astimezone(UTC)


# ── 存储 ─────────────────────────────────────────────────────────────────────
_JSON = ("params", "inputs", "last_files")


def _decode(r: dict[str, Any]) -> dict[str, Any]:
    for c in _JSON:
        if isinstance(r.get(c), str):
            try:
                r[c] = json.loads(r[c])
            except ValueError:
                r[c] = {} if c == "params" else []
    return r


class _PgBackend:
    _ready = False

    async def _ensure(self, conn: Any) -> None:
        if not _PgBackend._ready:
            from poc_pharma.shared import ddl_guard
            await ddl_guard.run(conn, _DDL, label="定时重算")
            _PgBackend._ready = True

    async def insert(self, row: dict[str, Any]) -> dict[str, Any]:
        from poc_pharma.db import db_client
        cols = list(row)
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            async with conn.transaction():
                nu = await conn.fetchval("SELECT count(*) FROM compute_schedules WHERE enterprise_id IS NOT DISTINCT FROM $1 "
                                         "AND owner_uid=$2 AND status <> 'stopped'", row["enterprise_id"], row["owner_uid"])
                ne = await conn.fetchval("SELECT count(*) FROM compute_schedules WHERE enterprise_id IS NOT DISTINCT FROM $1 "
                                         "AND status <> 'stopped'", row["enterprise_id"])
                if int(nu or 0) >= MAX_PER_USER or int(ne or 0) >= MAX_PER_ENT:
                    raise ScheduleError("too_many", "定时重算太多了（每人最多 10 个、每个企业最多 50 个），先删掉用不上的。")
                vals = [json.dumps(row[c], ensure_ascii=False) if c in _JSON else row[c] for c in cols]
                ph = ", ".join(f"${i}::jsonb" if c in _JSON else f"${i}" for i, c in enumerate(cols, 1))
                got = await conn.fetchrow(f"INSERT INTO compute_schedules ({', '.join(cols)}) VALUES ({ph}) RETURNING *",  # nosec B608 - 列名来自代码
                                          *vals)
        return _decode(dict(got))

    async def get(self, eid: Any, sid: str) -> dict[str, Any] | None:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            r = await conn.fetchrow("SELECT * FROM compute_schedules WHERE sched_id=$1 AND enterprise_id IS NOT DISTINCT FROM $2",
                                    sid, eid)
        return _decode(dict(r)) if r else None

    async def list_ent(self, eid: Any) -> list[dict[str, Any]]:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "SELECT s.*, COALESCE(NULLIF(u.display_name,''), u.name, u.account, '') AS owner_name FROM compute_schedules s "
                "LEFT JOIN app_users u ON u.user_id = s.owner_uid WHERE s.enterprise_id IS NOT DISTINCT FROM $1 "
                "AND s.status <> 'stopped' ORDER BY s.created_at DESC LIMIT $2", eid, MAX_PER_ENT)
        return [_decode(dict(r)) for r in rows]

    async def claim_due(self, now: datetime, limit: int) -> list[dict[str, Any]]:
        """取到点的、还在跑的定时，并把 next_run_at 先推到下一次（乐观锁：两个进程同时取也只有一个拿到）。"""
        from poc_pharma.db import db_client
        out: list[dict[str, Any]] = []
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            rows = await conn.fetch("SELECT * FROM compute_schedules WHERE status='active' AND next_run_at <= $1 "
                                    "ORDER BY next_run_at LIMIT $2", now, int(limit))
            for r in rows:
                d = _decode(dict(r))
                nxt = next_run(d["cadence"], d["hour"], d.get("weekday"), d.get("monthday"), now)
                ok = await conn.fetchval("UPDATE compute_schedules SET next_run_at=$3 WHERE sched_id=$1 AND next_run_at=$2 "
                                         "AND status='active' RETURNING sched_id", d["sched_id"], d["next_run_at"], nxt)
                if ok:
                    out.append(d)
        return out

    async def update(self, sid: str, **fields: Any) -> bool:
        from poc_pharma.db import db_client
        allowed = ("status", "paused_reason", "next_run_at", "last_run_at", "last_run_id", "last_status", "last_summary",
                   "last_files", "fail_count", "confirmed_at")
        sets, vals = [], [sid]
        for k, v in fields.items():
            if k not in allowed:
                continue
            vals.append(json.dumps(v, ensure_ascii=False) if k in _JSON else v)
            sets.append(f"{k}=${len(vals)}{'::jsonb' if k in _JSON else ''}")
        if not sets:
            return False
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            res = await conn.execute(f"UPDATE compute_schedules SET {', '.join(sets)} WHERE sched_id=$1", *vals)  # nosec B608 - 列名白名单
        return str(res).endswith(" 1")

    async def delete_user(self, uid: int) -> int:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            res = await conn.execute("DELETE FROM compute_schedules WHERE owner_uid=$1", int(uid))
        try:
            return int(str(res).rsplit(" ", 1)[-1])
        except ValueError:
            return 0


class MemBackend:
    """单测用（同接口·不连库）。"""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.names: dict[int, str] = {}

    async def insert(self, row: dict[str, Any]) -> dict[str, Any]:
        live = [r for r in self.rows.values() if r["enterprise_id"] == row["enterprise_id"] and r["status"] != "stopped"]
        if sum(1 for r in live if r["owner_uid"] == row["owner_uid"]) >= MAX_PER_USER or len(live) >= MAX_PER_ENT:
            raise ScheduleError("too_many", "定时重算太多了（每人最多 10 个、每个企业最多 50 个），先删掉用不上的。")
        new = {"status": "active", "paused_reason": "", "last_run_at": None, "last_run_id": "", "last_status": "",
               "last_summary": "", "last_files": [], "fail_count": 0, "created_at": datetime.now(UTC),
               "confirmed_at": datetime.now(UTC), **row}
        self.rows[new["sched_id"]] = new
        return dict(new)

    async def get(self, eid: Any, sid: str) -> dict[str, Any] | None:
        r = self.rows.get(sid)
        return dict(r) if r and r["enterprise_id"] == eid else None

    async def list_ent(self, eid: Any) -> list[dict[str, Any]]:
        return [dict(r, owner_name=self.names.get(int(r["owner_uid"]), "")) for r in self.rows.values()
                if r["enterprise_id"] == eid and r["status"] != "stopped"]

    async def claim_due(self, now: datetime, limit: int) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for r in sorted(self.rows.values(), key=lambda x: x["next_run_at"]):
            if r["status"] == "active" and r["next_run_at"] <= now and len(out) < limit:
                out.append(dict(r))
                r["next_run_at"] = next_run(r["cadence"], r["hour"], r.get("weekday"), r.get("monthday"), now)
        return out

    async def update(self, sid: str, **fields: Any) -> bool:
        r = self.rows.get(sid)
        if not r:
            return False
        r.update(fields)
        return True

    async def delete_user(self, uid: int) -> int:
        dead = [k for k, r in self.rows.items() if int(r["owner_uid"]) == int(uid)]
        for k in dead:
            del self.rows[k]
        return len(dead)


_backend: Any = _PgBackend()


def view(r: dict[str, Any], user: dict[str, Any] | None = None) -> dict[str, Any]:
    def ts(v: Any) -> float | None:
        return v.timestamp() if isinstance(v, datetime) else None
    out = {"id": r.get("sched_id"), "name": r.get("name") or "", "program": r.get("program") or "",
           "inputs": list(r.get("inputs") or []), "params": dict(r.get("params") or {}), "cadence": r.get("cadence"),
           "weekday": r.get("weekday"), "monthday": r.get("monthday"), "hour": r.get("hour"), "status": r.get("status"),
           "paused_reason": r.get("paused_reason") or "", "next_run_at": ts(r.get("next_run_at")),
           "last_run_at": ts(r.get("last_run_at")), "last_status": r.get("last_status") or "",
           "last_summary": r.get("last_summary") or "", "last_files": list(r.get("last_files") or []),
           "owner": str(r.get("owner_name") or ""), "fingerprint": str(r.get("code_sha256") or "")[:12]}
    if user is not None:
        mine = int(r.get("owner_uid") or 0) == int(user.get("user_id") or -1)
        out["mine"] = mine
        out["can_manage"] = mine or str(user.get("role") or "") == "boss"
    return out


async def _program(user: dict[str, Any], program: str) -> tuple[str, str, bool]:
    """→ (程序原文, 显示名, 是否敏感)。只认算法库里这个人能用的算法 / 这个人能用的出厂模板。"""
    if program.startswith("tpl:"):
        from poc_pharma.shared import compute_templates as ctpl
        t = ctpl.get(program[4:])
        if t is None:
            raise ScheduleError("program_not_found", "没有这个预置模板。")
        if not ctpl.allowed(t, str(user.get("role") or "")):
            raise ScheduleError("sensitive", "这个模板涉及成本 / 毛利，只有老板和经理能用。")
        return ctpl.code(t.tid), t.title["zh"], t.sensitive
    from poc_pharma.shared import compute_algos
    try:
        code, info = await compute_algos.for_run(user, program[5:])
    except compute_algos.AlgoError as exc:
        raise ScheduleError("program_not_found", exc.message) from None
    return code, f"{info.get('name')} v{info.get('version')}", bool(info.get("sensitive"))


async def create(user: dict[str, Any], *, name: str, program: str, inputs: Any, cadence: str, hour: Any = 7,
                 weekday: Any = None, monthday: Any = None, params: Any = None, lang: str = "zh") -> dict[str, Any]:
    """创建＝确认并锁定程序（接口层已再验身）。"""
    import hashlib

    from poc_pharma.shared import compute_algos, compute_datasets
    role = str(user.get("role") or "")
    if role not in CREATE_ROLES:
        raise ScheduleError("forbidden", "定时重算要用系统数据（经营数据），只有老板和经理能设。")
    if not enabled(user.get("enterprise_id")):
        raise ScheduleError("disabled", "定时重算没打开（老板可以在「分析工具 › 定时重算」里打开）。")
    nm = compute_algos.clean_name(name)
    if not nm:
        raise ScheduleError("empty", "给这个定时重算起个名字（最多 40 个字）。")
    if not _PROG_RE.match(program or ""):
        raise ScheduleError("bad_program", "只能选算法库里的算法或预置模板。")
    if cadence not in CADENCES:
        raise ScheduleError("bad_cadence", "只能选每天、每周或每月。")
    refs = [str(x) for x in (inputs if isinstance(inputs, list) else [])][:4]
    refs = list(dict.fromkeys(refs))
    if not refs or any(compute_datasets.parse_ref(x) is None or x.startswith("snapshot:") and ":latest:" not in x
                       for x in refs):
        raise ScheduleError("bad_inputs", "定时重算只能用系统数据集：live:库存 / 客户 / 订单 / 价格，或 snapshot:latest:… 最近一份快照。")
    try:
        h = max(0, min(23, int(hour)))
        wd = None if cadence != "weekly" else max(0, min(6, int(weekday or 0)))
        md = None if cadence != "monthly" else max(1, min(31, int(monthday or 1)))
    except (TypeError, ValueError):
        raise ScheduleError("bad_cadence", "时间填得不对。") from None
    code, _title, _sens = await _program(user, program)
    from poc_pharma import compute_api
    clean_params = compute_api._generic_params(params)
    if program.startswith("tpl:"):
        from poc_pharma.shared import compute_templates as ctpl
        t = ctpl.get(program[4:])
        clean_params = ctpl.clean_params(t, params) if t else {}
    now = datetime.now(UTC)
    fp = hashlib.sha256(code.encode("utf-8")).hexdigest()
    row: dict[str, Any] = {"sched_id": "s_" + secrets.token_hex(8), "enterprise_id": user.get("enterprise_id"),
           "owner_uid": int(user["user_id"]), "name": nm, "program": program,
           "code_sha256": fp, "params": clean_params, "inputs": refs,
           "cadence": cadence, "weekday": wd, "monthday": md, "hour": h, "lang": lang if lang in ("zh", "en", "ms") else "zh",
           "next_run_at": next_run(cadence, h, wd, md, now)}
    got = await _backend.insert(row)
    _audit("compute_schedule_created", eid=user.get("enterprise_id"), uid=user.get("user_id"), sched_id=got["sched_id"],
           program=program, cadence=cadence, fp=fp[:16])
    return view(got, user)


async def list_for(user: dict[str, Any]) -> list[dict[str, Any]]:
    """老板看全企业的；经理看自己的（经理与员工只看自己的）。"""
    rows = await _backend.list_ent(user.get("enterprise_id"))
    role = str(user.get("role") or "")
    return [view(r, user) for r in rows if role == "boss" or int(r.get("owner_uid") or 0) == int(user.get("user_id") or -1)]


async def _get_managed(user: dict[str, Any], sid: str) -> dict[str, Any] | None:
    if not _ID_RE.match(sid or ""):
        return None
    r = await _backend.get(user.get("enterprise_id"), sid)
    if not r or r.get("status") == "stopped":
        return None
    if str(user.get("role") or "") != "boss" and int(r.get("owner_uid") or 0) != int(user.get("user_id") or -1):
        return None
    out: dict[str, Any] = r
    return out


async def set_status(user: dict[str, Any], sid: str, action: str) -> bool:
    """pause / resume / delete（delete = 标 stopped·留痕）。恢复时程序指纹要还对得上，不然要重新建。"""
    r = await _get_managed(user, sid)
    if r is None:
        return False
    if action == "pause":
        ok = await _backend.update(sid, status="paused", paused_reason="手动暂停")
    elif action == "resume":
        if int(r.get("owner_uid") or 0) != int(user.get("user_id") or -1):
            raise ScheduleError("not_owner", "只有设这个定时重算的人能恢复（恢复要按他的身份重新确认）。")
        import hashlib
        try:
            code, _t, _s = await _program(user, str(r.get("program") or ""))
        except ScheduleError:
            raise ScheduleError("program_changed", "这个算法已停用或你已经用不了了，恢复不了；请重新建一个。") from None
        if hashlib.sha256(code.encode("utf-8")).hexdigest() != r.get("code_sha256"):
            raise ScheduleError("program_changed", "程序和当时确认的不一样了（模板升级或算法换了版本），请重新建一个并确认。")
        ok = await _backend.update(sid, status="active", paused_reason="", fail_count=0, confirmed_at=datetime.now(UTC),
                                   next_run_at=next_run(r["cadence"], r["hour"], r.get("weekday"), r.get("monthday"),
                                                        datetime.now(UTC)))
    elif action == "delete":
        ok = await _backend.update(sid, status="stopped", paused_reason="已删除")
    else:
        return False
    if ok:
        _audit("compute_schedule_" + action, eid=user.get("enterprise_id"), uid=user.get("user_id"), sched_id=sid)
    return bool(ok)


async def forget_user(user_id: int) -> int:
    try:
        return int(await _backend.delete_user(int(user_id)))
    except Exception as exc:  # noqa: BLE001
        print(f"[compute_schedules] 删除账户连带删定时失败: {type(exc).__name__}")
        return 0


def _audit(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass


# ── 跑一次 ───────────────────────────────────────────────────────────────────
async def _owner(r: dict[str, Any]) -> dict[str, Any] | None:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        row = await conn.fetchrow("SELECT user_id, account, name, role, enterprise_id, status FROM app_users WHERE user_id=$1",
                                  int(r["owner_uid"]))
    if not row or row["enterprise_id"] != r.get("enterprise_id"):
        return None
    return {"user_id": int(row["user_id"]), "account": row["account"], "name": row["name"] or "", "role": row["role"] or "",
            "enterprise_id": row["enterprise_id"], "status": row["status"]}


async def _notify(r: dict[str, Any], text: str, *, to_boss: bool = False) -> None:
    try:
        from poc_pharma.shared import rx_scrub
        from poc_pharma.shared.secretary_outbox import notify_secretary
        safe = await rx_scrub.scrub_text(text)
        if to_boss:
            await notify_secretary(safe, from_agent=NOTIFY_FROM, eid=r.get("enterprise_id"), audience="boss",
                                   dedup=f"sched:{r.get('sched_id')}:{int(time.time() // 3600)}")
        else:
            await notify_secretary(safe, from_agent=NOTIFY_FROM, eid=r.get("enterprise_id"), to_uid=int(r["owner_uid"]),
                                   dedup=f"sched:{r.get('sched_id')}:{int(time.time() // 60)}")
    except Exception:  # noqa: BLE001 - 通知送不到不影响定时本身
        pass


async def _pause(r: dict[str, Any], reason: str, *, owner_gone: bool = False) -> str:
    await _backend.update(r["sched_id"], status="paused", paused_reason=reason[:200], last_status="paused")
    _audit("compute_schedule_auto_paused", eid=r.get("enterprise_id"), sched_id=r.get("sched_id"), reason=reason[:80])
    await _notify(r, f"定时重算「{r.get('name')}」已暂停：{reason}", to_boss=owner_gone)
    return "paused"


async def run_one(r: dict[str, Any]) -> str:
    """按发起人身份跑一次 → 状态（ok / failed / paused / skipped）。永不抛。"""
    import hashlib

    from poc_pharma import compute_api
    from poc_pharma.shared import compute_guard
    try:
        owner = await _owner(r)
    except Exception:  # noqa: BLE001
        return "skipped"                                   # 读不到账号表 = 这次先不跑（下次再看）
    if owner is None or owner.get("status") != "active":
        return await _pause(r, "设它的账号已停用或已删除。", owner_gone=True)
    eid = owner["enterprise_id"]
    # 紧急锁定期间后台自动动作一律暂停（这一轮跳过·不改状态·解锁后照常到点跑）
    if await _locked(eid):
        await _backend.update(r["sched_id"], last_status="skipped_locked")
        return "skipped"
    # 托管开放开关在中央缓存库（服务方后台）——判之前刷一下进程缓存（原来定时重算这条路从不刷新·私有化上不碰缓存库）
    try:
        from poc_pharma.shared import sandbox_billing
        await sandbox_billing.refresh()
    except Exception:  # noqa: BLE001
        pass
    if compute_api._hosted_closed(int(eid)) or not compute_api.flag_on(int(eid)) or not enabled(eid):
        await _backend.update(r["sched_id"], last_status="skipped_disabled")
        return "skipped"
    if owner["role"] not in CREATE_ROLES:
        return await _pause(r, "设它的人现在不是老板 / 经理了，系统数据不能再拿来算。")
    if not await compute_api.capability_allowed(owner):
        return await _pause(r, "设它的人的「写程序算数」能力被收回了。")
    try:
        code, title, _sens = await _program(owner, str(r.get("program") or ""))
    except ScheduleError as exc:
        return await _pause(r, f"程序用不了了：{exc.message}")
    if hashlib.sha256(code.encode("utf-8")).hexdigest() != r.get("code_sha256"):
        return await _pause(r, "程序和当时确认的不一样了（模板升级或算法换了版本），请重新确认后再建。")
    verdict = compute_guard.static_check(code)
    if not verdict.ok:
        return await _pause(r, "程序没通过安全检查。")
    try:
        dsets = await compute_api.resolve_datasets(owner, list(r.get("inputs") or []))
    except compute_api._InputError as exc:
        return await _fail_count(r, exc.message)
    params = dict(r.get("params") or {}) | {"_lang": str(r.get("lang") or "zh")}
    program = str(r.get("program") or "")
    if program.startswith("algo:"):        # 算法里的工作日函数不写 region 时按公司所在地区（模板不用这几个函数）
        reg = await compute_api.default_region(owner, params["_lang"])
        if reg:
            params["_region"] = reg
    extra = [("_lucia_params.json", json.dumps(params, ensure_ascii=False).encode("utf-8"))]
    inputs = [(d["file"], d["raw"]) for d in dsets] + extra
    in_meta = [{"kind": "dataset", "ref": d["label"], "rows": d["rows"], "size": len(d["raw"])} for d in dsets]
    meta: dict[str, Any] = {"source": program, "title": title, "sched_id": r["sched_id"], "lang": params["_lang"],
                            "params": {k: v for k, v in params.items() if k not in ("_lang", "_region")}}
    if program.startswith("tpl:"):
        from poc_pharma.shared import compute_templates as ctpl
        t = ctpl.get(program[4:])
        meta["source_version"] = t.version if t else ""
    chat_id = f"sched:{eid}:{owner['user_id']}:{r['sched_id']}"
    purpose = f"定时重算：{r.get('name')}"
    # 定时重算直调 execute，绕过了对话入口的跑前积分闸——积分用尽 / 过透支封顶照跑照扣。现在跑前同一判定（
    # sandbox_billing.allowed = points_state·与网关 402 同口径·私有化恒放行），不够就暂停并通知本人。
    if not await _points_ok(eid):
        return await _pause(r, "积分不足，这个定时重算先暂停了；充值后在「分析工具 › 定时重算」里点恢复。")
    try:
        out = await compute_api.execute(owner, "cockpit", chat_id, "sched", purpose, code,
                                        hashlib.sha256(code.encode("utf-8")).hexdigest(), [], dsets, inputs, in_meta, meta,
                                        None)
    except Exception as exc:  # noqa: BLE001
        print(f"[compute_schedules] 运行失败: {type(exc).__name__}")
        return await _fail_count(r, "计算环境中途出错。")
    if not out.get("ok"):
        return await _fail_count(r, str(out.get("message") or "没算成。")[:200], run_id=str(out.get("run_id") or ""))
    files = await _keep_files(owner, out)
    summary = _summary(out)
    await _backend.update(r["sched_id"], last_run_at=datetime.now(UTC), last_run_id=str(out.get("run_id") or ""),
                          last_status="ok", last_summary=summary[:600], last_files=files, fail_count=0)
    names = "、".join(f["name"] for f in files) or "（没有文件）"
    await _notify(r, f"定时重算「{r.get('name')}」算好了。{summary}文件：{names}（在「分析工具 › 定时重算」里下载）。")
    return "ok"


async def _locked(eid: Any) -> bool:
    """这家企业是不是在紧急锁定中（判不了 → 照常跑）。

    单租户：本机全局那把锁 + 这家自己（原样）。
    多租户（中央）：只看这家企业自己那把锁——`background_paused` 看的是中央自家企业那把，拿它判会让中央自家一锁、所有托
    管企业的定时重算一起停（xb·修·auto_triggers 同口径）。
    """
    try:
        from poc_pharma.shared import lockdown, tenant
        if tenant.is_multi_tenant_sync():
            return bool(await lockdown.is_locked(eid))
        return bool(await lockdown.background_paused("定时重算") or await lockdown.is_locked(eid))
    except Exception:  # noqa: BLE001
        return False


async def _points_ok(eid: Any) -> bool:
    try:
        from poc_pharma.shared import sandbox_billing
        return bool(await sandbox_billing.allowed(eid))
    except Exception:  # noqa: BLE001 - 与 allowed 自己的口径一致：查不到 → 放行
        return True


def _summary(out: dict[str, Any]) -> str:
    """通知里的一段（不带程序输出原文；受管制品涉及时不带任何数字）。"""
    parts: list[str] = []
    if out.get("is_prescription"):
        parts.append("本次涉及受管制品类，相关金额已依规隐藏。")
    for c in (out.get("self_check") or [])[:2]:
        parts.append(str(c))
    for c in (out.get("compare") or [])[:2]:
        parts.append(str(c))
    return "".join(p if p.endswith("。") else p + "。" for p in parts)


async def _keep_files(owner: dict[str, Any], out: dict[str, Any]) -> list[dict[str, Any]]:
    import base64

    from poc_pharma.shared import upload_vault
    refs: list[dict[str, Any]] = []
    for f in (out.get("files") or [])[:8]:
        try:
            raw = base64.b64decode(str(f.get("b64") or ""), validate=True)
            ref = await upload_vault.store_output(owner, str(f.get("name") or "file"), str(f.get("mime") or ""), raw, "sched")
        except Exception:  # noqa: BLE001
            ref = None
        if ref:
            refs.append({k: ref[k] for k in ("id", "name", "mime", "size", "days") if k in ref})
        else:
            refs.append({"name": str(f.get("name") or "file"), "size": int(f.get("size") or 0), "kept": False})
    return refs


async def _fail_count(r: dict[str, Any], why: str, run_id: str = "") -> str:
    n = int(r.get("fail_count") or 0) + 1
    await _backend.update(r["sched_id"], last_run_at=datetime.now(UTC), last_run_id=run_id, last_status="failed",
                          last_summary=why[:600], fail_count=n)
    if n >= FAIL_PAUSE_AT:
        return await _pause(r, f"连续 {n} 次没算成（最近一次：{why}）")
    await _notify(r, f"定时重算「{r.get('name')}」这次没算成：{why}（连续 {FAIL_PAUSE_AT} 次没算成会自动暂停）")
    return "failed"


async def run_now(user: dict[str, Any], sid: str) -> str:
    """「现在跑一次」（只有设它的人·按他的身份照常判）。不改下一次的时间。"""
    r = await _get_managed(user, sid)
    if r is None or int(r.get("owner_uid") or 0) != int(user.get("user_id") or -1):
        raise ScheduleError("not_owner", "只有设这个定时重算的人能让它现在跑。")
    if r.get("status") != "active":
        raise ScheduleError("paused", "这个定时重算暂停着，先恢复再跑。")
    return await run_one(r)


async def tick(limit: int = 5) -> int:
    """跑一轮到点的（main 循环每分钟调一次）。→ 跑了几个。"""
    try:   # 单租户紧急锁定中 → 这一轮不取（不把下一次时间往后推，解锁后到点的立刻接着跑）；多租户按企业在 run_one 里判
        from poc_pharma.shared import lockdown, tenant
        if not tenant.is_multi_tenant_sync() and await lockdown.background_paused("定时重算"):
            return 0
    except Exception:  # noqa: BLE001
        pass
    try:
        due = await _backend.claim_due(datetime.now(UTC), limit)
    except Exception as exc:  # noqa: BLE001
        print(f"[compute_schedules] 取到点的定时失败: {type(exc).__name__}")
        return 0
    for r in due:
        await run_one(r)
    return len(due)


async def loop() -> None:
    """main 生命周期里每分钟一趟。COMPUTE_SCHEDULE_TICK_SEC=0 关（应急）。"""
    try:
        every = int(os.getenv("COMPUTE_SCHEDULE_TICK_SEC", "60"))
    except ValueError:
        every = 60
    if every <= 0:
        return
    await asyncio.sleep(120)
    while True:
        t0 = time.monotonic()
        await tick()
        await asyncio.sleep(max(15.0, every - (time.monotonic() - t0)))
