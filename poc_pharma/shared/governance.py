"""自动化治理的数据层：企业自己定的几样「规矩」存哪、怎么读。

口径：**我们的底线 > 企业自己的规矩**——这里存的全是企业的规矩，而且每一样都只能往「更严」那边调：
- 动作风险分级的企业覆盖（`gov_action_risk`·shared/action_risk 读）：某个自动动作调得更严（低 → 中 → 高），不能比平台默认更松；
- 风控大额审批线（`gov_settings.risk_amount_line`·shared/risk_line 读）：只能比 env 值 `APPROVAL_AMOUNT_CNY` 更低；
- 审批规则积木（`approval_rules`·shared/approval_rules 读）：「条件 → 指定审批人 / 追加一级 / 需要会签」；
- 自动化熔断（`gov_breaker`·shared/auto_breaker 读）：每类自动操作每小时 / 每天的上限（只能比平台默认更低）+ 暂停状态。

读：同步、零 IO、只读进程内缓存（`_S`）；刷新与组织架构 / 能力权限同一个版本号 `capability:ver`（改完几秒内各进程跟上）。
读不到库保留旧缓存；从来没读到过 = 当没有任何企业规矩（= 与改前完全一样）。
写：只由老板（再验身）经 governance_api / 对话确认卡写；每次写留痕（`org_*` 事件·进「变更记录」）。
测试用 `use_memory()` 换内存后端（不连库）。
"""
from __future__ import annotations

import json
import time
from typing import Any

_VER_KEY = "capability:ver"
_CHECK_EVERY = 3.0

# 三保险：迁移 0062_governance.sql / schema.sql 末尾 / 这里同一份（锁 test_c6_governance）
DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS gov_action_risk ("
    " enterprise_id INTEGER NOT NULL,"
    " action_key VARCHAR(48) NOT NULL,"
    " level VARCHAR(8) NOT NULL,"
    " updated_by_uid BIGINT,"
    " updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " PRIMARY KEY (enterprise_id, action_key))",
    "CREATE TABLE IF NOT EXISTS gov_settings ("
    " enterprise_id INTEGER PRIMARY KEY,"
    " risk_amount_line NUMERIC(14,2),"
    " updated_by_uid BIGINT,"
    " updated_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE TABLE IF NOT EXISTS approval_rules ("
    " rule_id BIGSERIAL PRIMARY KEY,"
    " enterprise_id INTEGER NOT NULL,"
    " name VARCHAR(80) NOT NULL DEFAULT '',"
    " cond JSONB NOT NULL DEFAULT '{}'::jsonb,"
    " action VARCHAR(16) NOT NULL,"
    " approver_uids BIGINT[] NOT NULL DEFAULT '{}',"
    " sort_no INTEGER NOT NULL DEFAULT 0,"
    " enabled BOOLEAN NOT NULL DEFAULT TRUE,"
    " created_by_uid BIGINT,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " updated_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_approval_rules_ent ON approval_rules (enterprise_id, enabled, sort_no)",
    "CREATE TABLE IF NOT EXISTS gov_breaker ("
    " enterprise_id INTEGER NOT NULL,"
    " category VARCHAR(24) NOT NULL,"
    " per_hour INTEGER,"
    " per_day INTEGER,"
    " paused BOOLEAN NOT NULL DEFAULT FALSE,"
    " paused_reason VARCHAR(200) NOT NULL DEFAULT '',"
    " paused_at TIMESTAMPTZ,"
    " updated_by_uid BIGINT,"
    " updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " PRIMARY KEY (enterprise_id, category))",
)
TABLES = ("gov_action_risk", "gov_settings", "approval_rules", "gov_breaker")

SQL_RISK_ALL = "SELECT enterprise_id, action_key, level FROM gov_action_risk"
SQL_RISK_UPSERT = ("INSERT INTO gov_action_risk(enterprise_id, action_key, level, updated_by_uid) VALUES($1,$2,$3,$4) "
                   "ON CONFLICT (enterprise_id, action_key) DO UPDATE SET level=EXCLUDED.level, "
                   "updated_by_uid=EXCLUDED.updated_by_uid, updated_at=now()")
SQL_RISK_DELETE = "DELETE FROM gov_action_risk WHERE enterprise_id=$1 AND action_key=$2"
SQL_LINE_ALL = "SELECT enterprise_id, risk_amount_line FROM gov_settings WHERE risk_amount_line IS NOT NULL"
SQL_LINE_UPSERT = ("INSERT INTO gov_settings(enterprise_id, risk_amount_line, updated_by_uid) VALUES($1,$2,$3) "
                   "ON CONFLICT (enterprise_id) DO UPDATE SET risk_amount_line=EXCLUDED.risk_amount_line, "
                   "updated_by_uid=EXCLUDED.updated_by_uid, updated_at=now()")
RULE_COLS = ("rule_id", "enterprise_id", "name", "cond", "action", "approver_uids", "sort_no", "enabled",
             "created_by_uid", "created_at", "updated_at")
SQL_RULES_ALL = f"SELECT {', '.join(RULE_COLS)} FROM approval_rules ORDER BY enterprise_id, sort_no, rule_id"
SQL_RULE_INSERT = ("INSERT INTO approval_rules(enterprise_id, name, cond, action, approver_uids, sort_no, enabled, "
                   "created_by_uid) VALUES($1,$2,$3::jsonb,$4,$5::bigint[],$6,TRUE,$7) RETURNING rule_id")
SQL_RULE_UPDATE = ("UPDATE approval_rules SET name=$3, cond=$4::jsonb, action=$5, approver_uids=$6::bigint[], sort_no=$7, "
                   "enabled=$8, updated_at=now() WHERE rule_id=$1 AND enterprise_id=$2")
BREAKER_COLS = ("enterprise_id", "category", "per_hour", "per_day", "paused", "paused_reason", "paused_at")
SQL_BREAKER_ALL = f"SELECT {', '.join(BREAKER_COLS)} FROM gov_breaker"
SQL_BREAKER_UPSERT = ("INSERT INTO gov_breaker(enterprise_id, category, per_hour, per_day, paused, paused_reason, paused_at, "
                      "updated_by_uid) VALUES($1,$2,$3,$4,$5,$6,$7,$8) "
                      "ON CONFLICT (enterprise_id, category) DO UPDATE SET per_hour=EXCLUDED.per_hour, "
                      "per_day=EXCLUDED.per_day, paused=EXCLUDED.paused, paused_reason=EXCLUDED.paused_reason, "
                      "paused_at=EXCLUDED.paused_at, updated_by_uid=EXCLUDED.updated_by_uid, updated_at=now()")

# 进程内缓存：risk={企业: {动作: 级别}} / line={企业: 金额} / rules={企业: [规则…]（含停用的）} /
# breaker={企业: {类别: {per_hour, per_day, paused, paused_reason, paused_at}}}
_S: dict[str, dict[int, Any]] = {"risk": {}, "line": {}, "rules": {}, "breaker": {}}
_VER: dict[str, Any] = {"ver": None, "checked": 0.0, "loaded": 0.0}
_READY: dict[str, bool] = {"ok": False}


class GovError(Exception):
    """可以直接给人看的业务错误（接口转 400 / 403 / 404）。"""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


def _jload(v: Any) -> Any:
    if isinstance(v, (bytes, bytearray, memoryview)):
        v = bytes(v).decode("utf-8", "replace")
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return None
    return v


def _num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def _int_or_none(v: Any) -> int | None:
    n = _num(v)
    return None if n is None else int(n)


def rule_row(r: Any) -> dict[str, Any]:
    d = {c: r[c] for c in RULE_COLS if c in r}
    cond = _jload(d.get("cond"))
    d["cond"] = cond if isinstance(cond, dict) else {}
    d["approver_uids"] = [int(x) for x in (d.get("approver_uids") or []) if x is not None]
    d["enterprise_id"] = int(d["enterprise_id"])
    d["rule_id"] = int(d["rule_id"])
    d["sort_no"] = int(d.get("sort_no") or 0)
    d["enabled"] = bool(d.get("enabled"))
    return d


# ── 后端：真库 / 内存（测试）────────────────────────────────────────────────────────────────
class _PgBackend:
    async def load(self) -> tuple[list[Any], list[Any], list[Any], list[Any]]:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await ensure(conn)
            return (await conn.fetch(SQL_RISK_ALL), await conn.fetch(SQL_LINE_ALL), await conn.fetch(SQL_RULES_ALL),
                    await conn.fetch(SQL_BREAKER_ALL))

    async def set_risk(self, eid: int, key: str, level: str | None, by_uid: int | None) -> None:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await ensure(conn)
            if level is None:
                await conn.execute(SQL_RISK_DELETE, eid, key)
            else:
                await conn.execute(SQL_RISK_UPSERT, eid, key, level, by_uid)

    async def set_line(self, eid: int, value: float | None, by_uid: int | None) -> None:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await ensure(conn)
            await conn.execute(SQL_LINE_UPSERT, eid, value, by_uid)

    async def insert_rule(self, eid: int, r: dict[str, Any], by_uid: int | None) -> int:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await ensure(conn)
            v = await conn.fetchval(SQL_RULE_INSERT, eid, r["name"], json.dumps(r["cond"], ensure_ascii=False),
                                    r["action"], list(r["approver_uids"]), int(r.get("sort_no") or 0), by_uid)
            return int(v)

    async def update_rule(self, eid: int, rule_id: int, r: dict[str, Any]) -> bool:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await ensure(conn)
            res = await conn.execute(SQL_RULE_UPDATE, rule_id, eid, r["name"], json.dumps(r["cond"], ensure_ascii=False),
                                     r["action"], list(r["approver_uids"]), int(r.get("sort_no") or 0), bool(r["enabled"]))
            return not str(res or "").endswith(" 0")

    async def set_breaker(self, eid: int, cat: str, row: dict[str, Any], by_uid: int | None) -> None:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await ensure(conn)
            await conn.execute(SQL_BREAKER_UPSERT, eid, cat, row.get("per_hour"), row.get("per_day"),
                               bool(row.get("paused")), str(row.get("paused_reason") or "")[:200],
                               row.get("paused_at"), by_uid)


class MemBackend:
    """测试用：四张表放在内存里（同一套读写接口）。"""

    def __init__(self) -> None:
        self.risk: dict[tuple[int, str], str] = {}
        self.line: dict[int, float | None] = {}
        self.rules: dict[int, dict[str, Any]] = {}
        self.breaker: dict[tuple[int, str], dict[str, Any]] = {}
        self._seq = 0
        self.fail = False

    def _chk(self) -> None:
        if self.fail:
            raise ConnectionError("db down")

    async def load(self) -> tuple[list[Any], list[Any], list[Any], list[Any]]:
        self._chk()
        risk = [{"enterprise_id": e, "action_key": k, "level": v} for (e, k), v in self.risk.items()]
        line = [{"enterprise_id": e, "risk_amount_line": v} for e, v in self.line.items() if v is not None]
        rules = sorted((dict(r) for r in self.rules.values()), key=lambda r: (r["enterprise_id"], r["sort_no"], r["rule_id"]))
        br = [{"enterprise_id": e, "category": c, **v} for (e, c), v in self.breaker.items()]
        return risk, line, rules, br

    async def set_risk(self, eid: int, key: str, level: str | None, by_uid: int | None) -> None:
        self._chk()
        if level is None:
            self.risk.pop((eid, key), None)
        else:
            self.risk[(eid, key)] = level

    async def set_line(self, eid: int, value: float | None, by_uid: int | None) -> None:
        self._chk()
        self.line[eid] = value

    async def insert_rule(self, eid: int, r: dict[str, Any], by_uid: int | None) -> int:
        self._chk()
        self._seq += 1
        self.rules[self._seq] = {"rule_id": self._seq, "enterprise_id": eid, "name": r["name"], "cond": dict(r["cond"]),
                                 "action": r["action"], "approver_uids": list(r["approver_uids"]),
                                 "sort_no": int(r.get("sort_no") or 0), "enabled": True, "created_by_uid": by_uid,
                                 "created_at": None, "updated_at": None}
        return self._seq

    async def update_rule(self, eid: int, rule_id: int, r: dict[str, Any]) -> bool:
        self._chk()
        cur = self.rules.get(rule_id)
        if cur is None or cur["enterprise_id"] != eid:
            return False
        cur.update(name=r["name"], cond=dict(r["cond"]), action=r["action"], approver_uids=list(r["approver_uids"]),
                   sort_no=int(r.get("sort_no") or 0), enabled=bool(r["enabled"]))
        return True

    async def set_breaker(self, eid: int, cat: str, row: dict[str, Any], by_uid: int | None) -> None:
        self._chk()
        self.breaker[(eid, cat)] = {k: row.get(k) for k in ("per_hour", "per_day", "paused", "paused_reason",
                                                             "paused_at")}


_backend: Any = _PgBackend()


def use_memory() -> MemBackend:
    """测试：换内存后端并清空缓存。"""
    global _backend
    b = MemBackend()
    _backend = b
    for v in _S.values():
        v.clear()
    _VER.update(ver=None, checked=0.0, loaded=0.0)
    return b


def use_pg() -> None:
    global _backend
    _backend = _PgBackend()


async def ensure(conn: Any) -> None:
    """每进程首次读写前幂等建表（与迁移 0062 / schema.sql 同一份）。"""
    if _READY["ok"]:
        return
    from poc_pharma.shared import ddl_guard
    await ddl_guard.run(conn, DDL, label="自动化治理")
    _READY["ok"] = True


# ── 缓存 ──────────────────────────────────────────────────────────────────────────────────
async def refresh() -> int:
    """载入四张表。读失败保留旧缓存，返回 -1；成功返回规则条数。"""
    try:
        risk, line, rules, br = await _backend.load()
    except Exception as exc:  # noqa: BLE001
        print(f"[governance] 企业规矩刷新失败(保留旧缓存): {type(exc).__name__}")
        return -1
    new: dict[str, dict[int, Any]] = {"risk": {}, "line": {}, "rules": {}, "breaker": {}}
    for r in risk:
        new["risk"].setdefault(int(r["enterprise_id"]), {})[str(r["action_key"])] = str(r["level"])
    for r in line:
        amt = _num(r["risk_amount_line"])
        if amt is not None and amt > 0:
            new["line"][int(r["enterprise_id"])] = amt
    n = 0
    for r in rules:
        d = rule_row(r)
        new["rules"].setdefault(d["enterprise_id"], []).append(d)
        n += 1
    for r in br:
        new["breaker"].setdefault(int(r["enterprise_id"]), {})[str(r["category"])] = {
            "per_hour": _int_or_none(r.get("per_hour")), "per_day": _int_or_none(r.get("per_day")),
            "paused": bool(r.get("paused")), "paused_reason": str(r.get("paused_reason") or ""),
            "paused_at": r.get("paused_at")}
    for k, v in new.items():
        _S[k].clear()
        _S[k].update(v)
    _VER["loaded"] = time.time()
    return n


async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


async def maybe_refresh() -> None:
    """每 3 秒最多看一次缓存库版本号，变了才重载。读版本号失败 → 不动（保留旧缓存·从没读到过 = 没有企业规矩）。"""
    now = time.time()
    if now - float(_VER["checked"]) < _CHECK_EVERY:
        return
    _VER["checked"] = now
    try:
        v = await (await _redis()).get(_VER_KEY)
    except Exception:  # noqa: BLE001
        return
    if v != _VER["ver"] or not _VER["loaded"]:
        if await refresh() >= 0:
            _VER["ver"] = v


async def bump() -> None:
    """改完：本进程立刻重读，再跳版本号让其它进程几秒内跟上（与组织 / 额度同一个版本号）。"""
    await refresh()
    try:
        await (await _redis()).incr(_VER_KEY)
    except Exception:  # noqa: BLE001
        pass


def audit(event: str, eid: int | None, **fields: Any) -> None:
    """留痕（事件名统一 org_ 开头 → 组织架构卡「变更记录」读得到）。只记编号 / 键 / 数，不记客户原文。"""
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, enterprise_id=eid, **fields)
    except Exception:  # noqa: BLE001
        pass


# ── 写入口（调用方已核过「只老板 + 再验身」）──────────────────────────────────────────────────
async def set_risk_override(eid: int, key: str, level: str | None, *, by_uid: int | None) -> None:
    await _backend.set_risk(int(eid), str(key), level, by_uid)
    audit("org_action_risk_set", int(eid), key=str(key), value=level or "default", by_uid=by_uid)
    await bump()


async def set_risk_line(eid: int, value: float | None, *, by_uid: int | None) -> None:
    await _backend.set_line(int(eid), value, by_uid)
    audit("org_risk_line_set", int(eid), value=value if value is not None else "default", by_uid=by_uid)
    await bump()


async def insert_rule(eid: int, rule: dict[str, Any], *, by_uid: int | None) -> int:
    rid = await _backend.insert_rule(int(eid), rule, by_uid)
    audit("org_approval_rule_add", int(eid), key=str(rid), kind=rule.get("action"), by_uid=by_uid)
    await bump()
    return int(rid)


async def update_rule(eid: int, rule_id: int, rule: dict[str, Any], *, by_uid: int | None) -> bool:
    ok = await _backend.update_rule(int(eid), int(rule_id), rule)
    if ok:
        audit("org_approval_rule_" + ("set" if rule.get("enabled") else "disable"), int(eid), key=str(rule_id),
              kind=rule.get("action"), by_uid=by_uid)
        await bump()
    return bool(ok)


async def set_breaker(eid: int, cat: str, row: dict[str, Any], *, by_uid: int | None, event: str = "") -> None:
    await _backend.set_breaker(int(eid), str(cat), row, by_uid)
    if event:
        audit(event, int(eid), key=str(cat), by_uid=by_uid,
              value={k: row.get(k) for k in ("per_hour", "per_day", "paused")})
    await bump()


# ── 读（同步·零 IO）──────────────────────────────────────────────────────────────────────────
def risk_overrides(eid: int | None) -> dict[str, str]:
    if eid is None:
        return {}
    return dict(_S["risk"].get(int(eid)) or {})


def risk_line(eid: int | None) -> float | None:
    if eid is None:
        return None
    v = _S["line"].get(int(eid))
    return float(v) if v is not None else None


def rules(eid: int | None) -> list[dict[str, Any]]:
    if eid is None:
        return []
    return [dict(r) for r in (_S["rules"].get(int(eid)) or [])]


def breaker(eid: int | None) -> dict[str, dict[str, Any]]:
    if eid is None:
        return {}
    return {k: dict(v) for k, v in (_S["breaker"].get(int(eid)) or {}).items()}


def known_eids(kind: str) -> list[int]:
    return sorted(_S.get(kind, {}).keys())


__all__ = ["DDL", "GovError", "MemBackend", "TABLES", "breaker", "bump", "insert_rule", "maybe_refresh", "refresh",
           "risk_line", "risk_overrides", "rules", "set_breaker", "set_risk_line", "set_risk_override", "update_rule",
           "use_memory"]
