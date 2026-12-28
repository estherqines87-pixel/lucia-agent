"""员工个人接入令牌（迁移 0067）：员工在自己常用的、支持 MCP 的 AI 工具里接入 Lucia 用。

- 每个员工在「个人资料 → 设备与会话」里自己建 / 作废（建要再验身）；**明文只显示一次**，库里只存哈希（sha256）；每人最多 5 个有效令牌；
- 权限 = 这个员工自己的权限（不是企业钥匙·不代表别人）：账号停用 / 删号 → 令牌立刻不能用；
- 企业开关 `FF_MCP_SERVER`（企业级·**出厂关**·老板打开后员工才能建令牌、令牌才认）；托管（中央多租户栈）本批不开放；
- 认令牌的其余闸与开放接口钥匙同一套（实例 / 企业状态、紧急锁定）；上限与留痕复用开放接口那一份（open_api_keys.check_rate / log_call）。
远程 MCP 入口本身在 poc_pharma/mcp_server.py。
"""
from __future__ import annotations

import hmac
import os
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from poc_pharma.shared import open_api_keys as ok

FLAG = "FF_MCP_SERVER"
PREFIX = "lpt_"
_RE = re.compile(r"^lpt_([a-z0-9]{12})_([A-Za-z0-9]{32,64})$")
MAX_PER_USER = 5
NAME_MAX = 30
MSG = {
    "off": "AI 工具接入没有打开（老板可在「员工与权限 → 权限开关」里打开）",
    "hosted": "托管版暂未开放 AI 工具接入，私有化部署的 Lucia 可以使用",
    "no_token": "缺少接入令牌：请在请求头 Authorization 里带 Bearer 令牌",
    "bad_token": "接入令牌不对",
    "revoked": "这个接入令牌已作废",
    "expired": "这个接入令牌已过期",
    "user": "令牌所属的账号已停用，令牌不能用",
    "suspended": "贵司服务已暂停或待开通，请联系 Lucia",
    "locked": "系统正在紧急锁定中，AI 工具接入暂停使用",
    "name": "请给令牌起个名字（最多 30 个字）",
    "too_many": "每人最多 5 个有效的接入令牌，请先作废不用的",
    "not_found": "没有这个令牌",
    "already": "这个令牌已经作废了",
    "expire": "到期天数要在 1 到 365 天之间",
    "no_store": "令牌没存进去，请稍后再试",
}

DDL = (
    "CREATE TABLE IF NOT EXISTS mcp_tokens ("
    " id BIGSERIAL PRIMARY KEY,"
    " enterprise_id INTEGER NOT NULL,"
    " token_id VARCHAR(24) NOT NULL UNIQUE,"
    " secret_hash VARCHAR(64) NOT NULL,"
    " user_uid INTEGER NOT NULL,"
    " name VARCHAR(60) NOT NULL DEFAULT '',"
    " status VARCHAR(12) NOT NULL DEFAULT 'active',"
    " expires_at TIMESTAMPTZ,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " revoked_at TIMESTAMPTZ,"
    " last_used_at TIMESTAMPTZ"
    ")",
    "CREATE INDEX IF NOT EXISTS mcp_tokens_user_idx ON mcp_tokens (enterprise_id, user_uid, status)",
)


class TokenError(Exception):
    def __init__(self, code: str, status: int = 400) -> None:
        self.code, self.status = code, status
        self.message = MSG.get(code, code)
        super().__init__(self.message)


def _now() -> datetime:
    return datetime.now(UTC)


class MemBackend:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    async def insert(self, row: dict[str, Any]) -> None:
        self.rows[row["token_id"]] = {**row, "id": len(self.rows) + 1, "created_at": _now(), "revoked_at": None,
                                      "last_used_at": None}

    async def get(self, token_id: str) -> dict[str, Any] | None:
        r = self.rows.get(token_id)
        return dict(r) if r else None

    async def by_user(self, eid: int, uid: int) -> list[dict[str, Any]]:
        return [dict(r) for r in sorted(self.rows.values(), key=lambda x: x["id"], reverse=True)
                if r["enterprise_id"] == eid and r["user_uid"] == uid]

    async def update(self, token_id: str, fields: dict[str, Any]) -> None:
        if token_id in self.rows:
            self.rows[token_id].update(fields)


class _PgBackend:
    def __init__(self) -> None:
        self._ready = False

    async def _conn(self) -> Any:
        from poc_pharma.db import db_client
        return db_client.get_connection()

    async def _ensure(self, conn: Any) -> None:
        if not self._ready:
            from poc_pharma.shared import ddl_guard
            await ddl_guard.run(conn, DDL, label="AI 工具接入令牌")
            self._ready = True

    async def insert(self, row: dict[str, Any]) -> None:
        async with await self._conn() as conn:
            await self._ensure(conn)
            await conn.execute("INSERT INTO mcp_tokens (enterprise_id, token_id, secret_hash, user_uid, name, status, expires_at)"
                               " VALUES ($1,$2,$3,$4,$5,$6,$7)", row["enterprise_id"], row["token_id"], row["secret_hash"],
                               row["user_uid"], row["name"], row["status"], row["expires_at"])

    async def get(self, token_id: str) -> dict[str, Any] | None:
        async with await self._conn() as conn:
            await self._ensure(conn)
            r = await conn.fetchrow("SELECT * FROM mcp_tokens WHERE token_id=$1", token_id)
        return dict(r) if r else None

    async def by_user(self, eid: int, uid: int) -> list[dict[str, Any]]:
        async with await self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch("SELECT * FROM mcp_tokens WHERE enterprise_id=$1 AND user_uid=$2 ORDER BY id DESC LIMIT 50",
                                    eid, uid)
        return [dict(r) for r in rows]

    async def update(self, token_id: str, fields: dict[str, Any]) -> None:
        cols = [k for k in fields if k in ("status", "revoked_at", "last_used_at")]
        if not cols:
            return
        sets = ", ".join(f"{c}=${i + 2}" for i, c in enumerate(cols))
        async with await self._conn() as conn:
            await self._ensure(conn)
            await conn.execute(f"UPDATE mcp_tokens SET {sets} WHERE token_id=$1", token_id, *[fields[c] for c in cols])


_backend: Any = _PgBackend()


def use_memory() -> MemBackend:
    global _backend
    be = MemBackend()
    _backend = be
    return be


def flag_on(eid: int | None) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(eid, FLAG)
    except Exception:  # noqa: BLE001
        return False


DEFAULT_DAYS = 90        # 个人接入令牌默认多少天过期（与界面 McpTokens.tsx 固定传的一致）
MAX_DAYS = 365           # 最长


def limits() -> dict[str, int]:
    """令牌的上限（与开放接口同一套计数·按令牌算）：MCP_PER_MIN / MCP_PER_DAY（默认 30 / 1000）。"""
    def _i(name: str, d: int) -> int:
        try:
            return max(1, int(os.getenv(name, str(d))))
        except ValueError:
            return d
    return {"per_min": _i("MCP_PER_MIN", 30), "per_day": _i("MCP_PER_DAY", 1000)}


def view(r: dict[str, Any]) -> dict[str, Any]:
    exp = r.get("expires_at")
    expired = bool(exp and hasattr(exp, "timestamp") and exp <= _now())
    def _iso(v: Any) -> str | None:
        return v.isoformat() if hasattr(v, "isoformat") else (str(v) if v else None)
    return {"token_id": r["token_id"], "masked": f"{PREFIX}{r['token_id']}_••••", "name": r.get("name") or "",
            "state": "revoked" if r.get("status") != "active" else ("expired" if expired else "active"),
            "expires_at": _iso(exp), "created_at": _iso(r.get("created_at")), "last_used_at": _iso(r.get("last_used_at"))}


def usable_here(eid: int | None) -> str:
    """这台服务器 / 这家企业现在能不能用：空串 = 能；否则 MSG 键。"""
    if not ok.enabled_here():
        return "hosted"
    if not flag_on(eid):
        return "off"
    return ""


async def create(user: dict[str, Any], *, name: Any, expires_days: Any = None) -> dict[str, Any]:
    eid, uid = int(user["enterprise_id"]), int(user["user_id"])
    why = usable_here(eid)
    if why:
        raise TokenError(why, 403)
    nm = re.sub(r"[\x00-\x1f]", "", str(name or "")).strip()
    if not nm or len(nm) > NAME_MAX:
        raise TokenError("name")
    # 不传 / 传空 / 传 0 = 默认 DEFAULT_DAYS（90）天——原来是「永不过期」，与界面和交接写的 90 天不符（界面固定传 90；直接调
    # 接口不带这一项就拿到一把不会过期的令牌）。最长仍是 MAX_DAYS（365）天，没有「不过期」这一档。
    d = DEFAULT_DAYS
    if expires_days not in (None, "", 0):
        try:
            d = int(expires_days)
        except (TypeError, ValueError):
            raise TokenError("expire") from None
        if not 1 <= d <= MAX_DAYS:
            raise TokenError("expire")
    exp = _now() + timedelta(days=d)
    mine = await _backend.by_user(eid, uid)
    if sum(1 for r in mine if view(r)["state"] == "active") >= MAX_PER_USER:
        raise TokenError("too_many", 409)
    tid, secret = ok._new_key_id(), ok._new_secret()
    row = {"enterprise_id": eid, "token_id": tid, "secret_hash": ok.hash_secret(secret), "user_uid": uid, "name": nm,
           "status": "active", "expires_at": exp}
    try:
        await _backend.insert(row)
    except Exception as exc:  # noqa: BLE001
        print(f"[mcp] 令牌没存进去: {type(exc).__name__}")
        raise TokenError("no_store", 503) from None
    ok._audit("mcp_token_created", eid, token_id=tid, uid=uid)
    await _argus(eid, tid, user, nm)
    return {"token": f"{PREFIX}{tid}_{secret}", "item": view({**row, "created_at": _now()})}


async def revoke(user: dict[str, Any], token_id: str) -> dict[str, Any]:
    eid, uid = int(user["enterprise_id"]), int(user["user_id"])
    r = await _backend.get(str(token_id or ""))
    if not r or r["enterprise_id"] != eid or int(r["user_uid"]) != uid:
        raise TokenError("not_found", 404)
    if r["status"] != "active":
        raise TokenError("already", 409)
    await _backend.update(token_id, {"status": "revoked", "revoked_at": _now()})
    ok._audit("mcp_token_revoked", eid, token_id=token_id, uid=uid)
    return view(await _backend.get(token_id) or r)


async def list_mine(user: dict[str, Any]) -> list[dict[str, Any]]:
    return [view(r) for r in await _backend.by_user(int(user["enterprise_id"]), int(user["user_id"]))]


def parse(raw: str) -> tuple[str, str] | None:
    m = _RE.match(str(raw or "").strip())
    return (m.group(1), m.group(2)) if m else None


async def authenticate(raw: str) -> dict[str, Any]:
    """明文令牌 → {"token": 行, "user": 令牌主人（库里现读）}。失败 → TokenError（带状态码）。"""
    if not raw:
        raise TokenError("no_token", 401)
    p = parse(raw)
    if p is None:
        raise TokenError("bad_token", 401)
    tid, secret = p
    try:
        row = await _backend.get(tid)
    except Exception:  # noqa: BLE001
        raise TokenError("no_store", 503) from None
    if not row or not hmac.compare_digest(str(row.get("secret_hash") or ""), ok.hash_secret(secret)):
        raise TokenError("bad_token", 401)
    eid = int(row["enterprise_id"])
    if row.get("status") != "active":
        raise TokenError("revoked", 401)
    exp = row.get("expires_at")
    if exp and hasattr(exp, "timestamp") and exp <= _now():
        raise TokenError("expired", 401)
    why = usable_here(eid)
    if why:
        raise TokenError(why, 403)
    try:
        from poc_pharma.shared import instance_gate, webauth
        if not instance_gate.is_active() or not await webauth.enterprise_active(eid):
            raise TokenError("suspended", 402)
    except TokenError:
        raise
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import lockdown
        if await lockdown.is_locked(eid):
            raise TokenError("locked", 423)
    except TokenError:
        raise
    except Exception:  # noqa: BLE001
        pass
    user = await ok.load_account(eid, int(row["user_uid"]))
    if user is None:
        raise TokenError("user", 403)
    try:
        await _backend.update(tid, {"last_used_at": _now()})
    except Exception:  # noqa: BLE001
        pass
    return {"token": row, "user": user}


async def _argus(eid: int, tid: str, user: dict[str, Any], name: str) -> None:
    """Argus 动态给老板一条（info·不推送打扰）：谁建了一个 AI 工具接入令牌（不带明文）。"""
    try:
        from poc_pharma.shared import argus
        who = user.get("name") or user.get("account") or "（未知账号）"
        await argus.signal(eid, argus.Finding(
            code="chg.mcp_token", key=f"mcp:{tid}", severity="info", title="员工建了 AI 工具接入令牌",
            detail=(f"{who}建了一个 AI 工具接入令牌「{name}」（编号 {tid}），权限与他本人一样。"
                    "不想开放可以在「员工与权限 → 权限开关」关掉「AI 工具接入」，所有令牌立刻失效。"),
            ttl=7 * 86400, target="员工与权限"))
    except Exception:  # noqa: BLE001
        pass


__all__ = ["DDL", "FLAG", "MSG", "TokenError", "authenticate", "create", "flag_on", "limits", "list_mine", "revoke",
           "usable_here", "use_memory", "view"]
