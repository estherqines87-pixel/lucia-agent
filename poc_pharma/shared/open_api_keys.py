"""开放接口的钥匙（「开始搞这些」·迁移 0066）。

企业自己的系统（OA / 官网 / 内部系统）拿钥匙调这家企业**自己那套 Lucia** 的 `/v1` 接口（poc_pharma/open_api.py）。
钥匙只是又一个入口：每个能力走它原来的同一个函数、同一套闸（权限 / 价格红线 / 审批 / 积分 / 注入防护），这里只管「认钥匙」：

- 老板在「设置 → 开放接口」创建 / 命名 / 作废 / 轮换；**明文只在创建那一刻显示一次**，库里只存哈希（sha256）；
- 每把钥匙绑「代表哪个账号」：老板自己，或老板指定的本企业在职账号（建议单独建一个接口专用账号）——
  权限一律按那个账号算（`rbac.can_use` / `capability_policy`·账号停用 = 钥匙立刻不能用）；
- 能力范围（scope 白名单·SCOPES）、每分钟 / 每天上限、可选 IP 白名单、可选到期日；
- 创建 / 作废 / 轮换都要再验身（接口在 open_api_admin.py·`_boss_only_stepup`），Argus 动态给老板一条（info·不推送打扰）；
- 每次调用留痕（钥匙编号 / 接口 / 结果码 / 耗时 / 是否计费）——**不记请求原文**；
- 回调签名密钥（可选）：创建时一起生成、只显示一次；库里用 field_crypto 加密存——**这台机器没配加密钥匙就不生成**
  （回调不可用·与渠道令牌「无钥匙拒存」同口径）。

开关 `FF_OPEN_API`（企业级·**出厂关**·老板打开才有钥匙页、钥匙才认）；托管（中央多租户栈）本批不开放（见 enabled_here）。
永不抛给调用方的地方都写明了；认钥匙失败一律抛 KeyAuthError（带状态码与人话）。
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import random
import re
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Any

FLAG = "FF_OPEN_API"
KEY_PREFIX = "lk_"
_KEY_RE = re.compile(r"^lk_([a-z0-9]{12})_([A-Za-z0-9]{32,64})$")
_HASH_SALT = "lucia-open-api-v1:"
MAX_ACTIVE_KEYS = 20
NAME_MAX = 30
IP_MAX = 20
LIMIT_RANGES = {"per_min": (1, 600), "per_day": (1, 200_000)}
LIMIT_DEFAULTS = {"per_min": 30, "per_day": 2000}
EXPIRE_DAYS_MAX = 730
ROTATE_GRACE_MAX_H = 72
CALLS_KEEP_DAYS = 90

# 能力范围：键 → (界面名, 一句说明)。顺序 = 界面顺序。只增不改名（外部系统按键名调）。
SCOPES: dict[str, tuple[str, str]] = {
    "ask": ("问 AI 同事", "把一句话交给 AI 同事去办，和在对话中枢里说一样（权限按钥匙代表的账号算）"),
    "kb.search": ("知识库检索", "在公司知识库里找资料（标了机密的资料不会出现）"),
    "doc.extract": ("单据识别", "发票、送货单等照片或扫描件拆成字段，存成待确认单据"),
    "translate": ("翻译", "中文与英文 / 马来语互译"),
    "transcribe": ("音视频转写", "录音、视频转成文字（异步，做完回调或查任务）"),
    "content.check": ("发布前内容检查", "对外文字发布前检查受管制品价格、内部用语、绝对化用语等"),
    "approval.create": ("建审批单", "提交一张审批单等老板或上级批（只能建、不能批）"),
    "price.lookup": ("查价", "按产品编号查价格档（受管制品类一律不出价）"),
    "bizview.read": ("业务全景查询", "查一个客户、订单或项目在各系统里的当前状态（只读·只认老板和经理的账号）"),
    "inquiry.events": ("新询盘通知", "来了新询盘时推一次（只带编号、档位、来源，不带客户联系方式与原话·只认老板和经理的账号）"),
}

MSG: dict[str, str] = {
    "off": "开放接口没有打开（老板可在「员工与权限 → 权限开关」里打开）",
    "hosted": "托管版暂未开放开放接口，私有化部署的 Lucia 可以使用",
    "no_key": "缺少接口钥匙：请在请求头 Authorization 里带 Bearer 钥匙",
    "bad_key": "接口钥匙不对",
    "revoked": "这把接口钥匙已作废",
    "expired": "这把接口钥匙已过期",
    "ip": "这把接口钥匙不允许从当前地址调用（IP 白名单）",
    "subject": "这把钥匙代表的账号已停用或不在本企业，钥匙暂时不能用",
    "suspended": "贵司服务已暂停或待开通，请联系 Lucia",
    "locked": "系统正在紧急锁定中，开放接口暂停使用",
    "rate_min": "调用太频繁：超过了这把钥匙每分钟的上限，请稍后再试",
    "rate_day": "今天的调用次数已到这把钥匙每天的上限，明天再试",
    "scope": "这把钥匙没有开通这项能力",
    "name": "请给钥匙起个名字（最多 30 个字）",
    "scopes": "请至少选一项能力",
    "bad_scope": "能力范围里有不认识的项",
    "limit": "上限要在允许的范围内",
    "ips": "IP 白名单格式不对（每行一个 IP 或网段，最多 20 个）",
    "expire": "到期天数要在 1 到 730 天之间",
    "too_many": "每家企业最多 20 把有效的接口钥匙，请先作废不用的",
    "bad_subject": "钥匙只能代表老板自己，或本企业一个在职的非老板账号",
    "not_found": "没有这把钥匙",
    "already": "这把钥匙已经作废了",
    "grace": "旧钥匙继续可用的时间要在 0 到 72 小时之间",
    "no_store": "钥匙没存进去，请稍后再试",
}


class KeyAuthError(Exception):
    """认钥匙 / 管钥匙失败：status=HTTP 状态码，code=MSG 里的键，message=人话。"""

    def __init__(self, code: str, status: int = 400, *, retry_after: int = 0) -> None:
        self.code = code
        self.status = status
        self.retry_after = retry_after
        self.message = MSG.get(code, code)
        super().__init__(self.message)


# ── DDL（三保险：schema.sql / db/migrations/0066_open_api.sql / 这里每进程首次读写前自愈·ddl_guard 排队）──
DDL = (
    "CREATE TABLE IF NOT EXISTS open_api_keys ("
    " id BIGSERIAL PRIMARY KEY,"
    " enterprise_id INTEGER NOT NULL,"
    " key_id VARCHAR(24) NOT NULL UNIQUE,"
    " secret_hash VARCHAR(64) NOT NULL,"
    " name VARCHAR(60) NOT NULL DEFAULT '',"
    " subject_uid INTEGER NOT NULL,"
    " scopes JSONB NOT NULL DEFAULT '[]'::jsonb,"
    " per_min INTEGER NOT NULL DEFAULT 30,"
    " per_day INTEGER NOT NULL DEFAULT 2000,"
    " ip_allow JSONB NOT NULL DEFAULT '[]'::jsonb,"
    " expires_at TIMESTAMPTZ,"
    " status VARCHAR(12) NOT NULL DEFAULT 'active',"
    " hook_secret TEXT NOT NULL DEFAULT '',"
    " created_by_uid INTEGER,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " revoked_at TIMESTAMPTZ,"
    " revoked_by_uid INTEGER,"
    " rotated_from VARCHAR(24) NOT NULL DEFAULT '',"
    " last_used_at TIMESTAMPTZ"
    ")",
    "CREATE INDEX IF NOT EXISTS open_api_keys_ent_idx ON open_api_keys (enterprise_id, status)",
    "CREATE TABLE IF NOT EXISTS open_api_calls ("
    " id BIGSERIAL PRIMARY KEY,"
    " enterprise_id INTEGER NOT NULL,"
    " key_id VARCHAR(24) NOT NULL DEFAULT '',"
    " endpoint VARCHAR(40) NOT NULL DEFAULT '',"
    " status_code INTEGER NOT NULL DEFAULT 0,"
    " ms INTEGER NOT NULL DEFAULT 0,"
    " billable BOOLEAN NOT NULL DEFAULT FALSE,"
    " job_id VARCHAR(40) NOT NULL DEFAULT '',"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now()"
    ")",
    "CREATE INDEX IF NOT EXISTS open_api_calls_key_idx ON open_api_calls (enterprise_id, key_id, created_at DESC)",
)


def _now() -> datetime:
    return datetime.now(UTC)


# ── 存储（真库 / 单测内存）──────────────────────────────────────────────────────
class MemBackend:
    def __init__(self) -> None:
        self.keys: dict[str, dict[str, Any]] = {}
        self.calls: list[dict[str, Any]] = []

    async def insert_key(self, row: dict[str, Any]) -> None:
        self.keys[row["key_id"]] = {**row, "id": len(self.keys) + 1, "created_at": _now(),
                                    "revoked_at": None, "revoked_by_uid": None, "last_used_at": None}

    async def get_key(self, key_id: str) -> dict[str, Any] | None:
        r = self.keys.get(key_id)
        return dict(r) if r else None

    async def list_keys(self, eid: int) -> list[dict[str, Any]]:
        return [dict(r) for r in sorted(self.keys.values(), key=lambda x: x["id"], reverse=True)
                if r["enterprise_id"] == eid]

    async def count_active(self, eid: int) -> int:
        return sum(1 for r in self.keys.values() if r["enterprise_id"] == eid and r["status"] == "active")

    async def update_key(self, key_id: str, eid: int, fields: dict[str, Any]) -> bool:
        r = self.keys.get(key_id)
        if not r or r["enterprise_id"] != eid:
            return False
        r.update(fields)
        return True

    async def touch(self, key_id: str) -> None:
        r = self.keys.get(key_id)
        if r:
            r["last_used_at"] = _now()

    async def insert_call(self, row: dict[str, Any]) -> None:
        self.calls.append({**row, "created_at": _now()})

    async def calls_since(self, eid: int, since: datetime) -> list[dict[str, Any]]:
        return [dict(c) for c in self.calls if c["enterprise_id"] == eid and c["created_at"] >= since]


class _PgBackend:
    def __init__(self) -> None:
        self._ready = False

    async def _conn(self) -> Any:
        from poc_pharma.db import db_client
        return db_client.get_connection()

    async def _ensure(self, conn: Any) -> None:
        if not self._ready:
            from poc_pharma.shared import ddl_guard
            await ddl_guard.run(conn, DDL, label="开放接口钥匙")
            self._ready = True

    async def insert_key(self, row: dict[str, Any]) -> None:
        async with await self._conn() as conn:
            await self._ensure(conn)
            await conn.execute(
                "INSERT INTO open_api_keys (enterprise_id, key_id, secret_hash, name, subject_uid, scopes, per_min,"
                " per_day, ip_allow, expires_at, status, hook_secret, created_by_uid, rotated_from)"
                " VALUES ($1,$2,$3,$4,$5,$6::jsonb,$7,$8,$9::jsonb,$10,$11,$12,$13,$14)",
                row["enterprise_id"], row["key_id"], row["secret_hash"], row["name"], row["subject_uid"],
                json.dumps(row["scopes"]), row["per_min"], row["per_day"], json.dumps(row["ip_allow"]),
                row["expires_at"], row["status"], row["hook_secret"], row["created_by_uid"], row["rotated_from"])

    async def get_key(self, key_id: str) -> dict[str, Any] | None:
        async with await self._conn() as conn:
            await self._ensure(conn)
            r = await conn.fetchrow("SELECT * FROM open_api_keys WHERE key_id=$1", key_id)
        return _decode(dict(r)) if r else None

    async def list_keys(self, eid: int) -> list[dict[str, Any]]:
        async with await self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch("SELECT * FROM open_api_keys WHERE enterprise_id=$1 ORDER BY id DESC LIMIT 200",
                                    eid)
        return [_decode(dict(r)) for r in rows]

    async def count_active(self, eid: int) -> int:
        async with await self._conn() as conn:
            await self._ensure(conn)
            return int(await conn.fetchval(
                "SELECT count(*) FROM open_api_keys WHERE enterprise_id=$1 AND status='active'", eid) or 0)

    async def update_key(self, key_id: str, eid: int, fields: dict[str, Any]) -> bool:
        allowed = ("name", "status", "expires_at", "revoked_at", "revoked_by_uid")
        cols = [k for k in fields if k in allowed]
        if not cols:
            return False
        sets = ", ".join(f"{c}=${i + 3}" for i, c in enumerate(cols))
        async with await self._conn() as conn:
            await self._ensure(conn)
            res = await conn.execute(f"UPDATE open_api_keys SET {sets} WHERE key_id=$1 AND enterprise_id=$2",
                                     key_id, eid, *[fields[c] for c in cols])
        return str(res).endswith(" 1")

    async def touch(self, key_id: str) -> None:
        async with await self._conn() as conn:
            await self._ensure(conn)
            await conn.execute("UPDATE open_api_keys SET last_used_at=now() WHERE key_id=$1", key_id)

    async def insert_call(self, row: dict[str, Any]) -> None:
        async with await self._conn() as conn:
            await self._ensure(conn)
            await conn.execute(
                "INSERT INTO open_api_calls (enterprise_id, key_id, endpoint, status_code, ms, billable, job_id)"
                " VALUES ($1,$2,$3,$4,$5,$6,$7)", row["enterprise_id"], row["key_id"], row["endpoint"],
                row["status_code"], row["ms"], row["billable"], row["job_id"])
            if random.random() < 0.02:
                await conn.execute("DELETE FROM open_api_calls WHERE created_at < now() - make_interval(days => $1)",
                                   CALLS_KEEP_DAYS)

    async def calls_since(self, eid: int, since: datetime) -> list[dict[str, Any]]:
        async with await self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "SELECT key_id, endpoint, status_code, ms, billable, created_at FROM open_api_calls"
                " WHERE enterprise_id=$1 AND created_at >= $2 ORDER BY created_at DESC LIMIT 20000", eid, since)
        return [dict(r) for r in rows]


def _decode(r: dict[str, Any]) -> dict[str, Any]:
    """真库读回的 jsonb 是 JSON 文字（asyncpg 不解码）→ 统一成列表。"""
    for k in ("scopes", "ip_allow"):
        v = r.get(k)
        if isinstance(v, str):
            try:
                r[k] = json.loads(v)
            except ValueError:
                r[k] = []
        elif v is None:
            r[k] = []
    return r


_backend: Any = _PgBackend()


def use_memory() -> MemBackend:
    global _backend
    be = MemBackend()
    _backend = be
    return be


def backend() -> Any:
    return _backend


# ── 开关 / 形态 ─────────────────────────────────────────────────────────────────
def enabled_here() -> bool:
    """这台服务器能不能用开放接口：托管（中央多租户栈）本批不开放；私有化 / 开发机可以。"""
    try:
        from poc_pharma.shared import hosting
        return not hosting.is_hosted()
    except Exception:  # noqa: BLE001
        return False


def flag_on(eid: int | None) -> bool:
    """企业级开关（出厂关）。读不到 → 关。"""
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on_for(eid, FLAG)
    except Exception:  # noqa: BLE001
        return False


# ── 钥匙格式 / 哈希 ──────────────────────────────────────────────────────────────
def hash_secret(secret: str) -> str:
    return hashlib.sha256((_HASH_SALT + str(secret or "")).encode("utf-8")).hexdigest()


def parse_key(raw: str) -> tuple[str, str] | None:
    m = _KEY_RE.match(str(raw or "").strip())
    return (m.group(1), m.group(2)) if m else None


def _new_key_id() -> str:
    alphabet = "abcdefghijkmnpqrstuvwxyz23456789"
    return "".join(secrets.choice(alphabet) for _ in range(12))


def _new_secret() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789"
    return "".join(secrets.choice(alphabet) for _ in range(40))


def key_from_header(authorization: str | None, x_key: str | None = None) -> str:
    a = str(authorization or "").strip()
    if a.lower().startswith("bearer "):
        return a[7:].strip()
    return str(x_key or "").strip()


# ── 参数校验 ────────────────────────────────────────────────────────────────────
def _clean_name(name: Any) -> str:
    s = re.sub(r"[\x00-\x1f]", "", str(name or "")).strip()
    if not s or len(s) > NAME_MAX:
        raise KeyAuthError("name")
    return s


def _clean_scopes(scopes: Any) -> list[str]:
    if not isinstance(scopes, (list, tuple)) or not scopes:
        raise KeyAuthError("scopes")
    out: list[str] = []
    for s in scopes:
        s = str(s or "").strip()
        if s not in SCOPES:
            raise KeyAuthError("bad_scope")
        if s not in out:
            out.append(s)
    return [s for s in SCOPES if s in out]


def _clean_limit(name: str, v: Any) -> int:
    lo, hi = LIMIT_RANGES[name]
    if v in (None, ""):
        return LIMIT_DEFAULTS[name]
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise KeyAuthError("limit") from None
    if not lo <= n <= hi:
        raise KeyAuthError("limit")
    return n


def clean_ips(ips: Any) -> list[str]:
    """每项一个 IP 或网段（IPv4 / IPv6）；空 = 不限。"""
    if ips in (None, "", []):
        return []
    if isinstance(ips, str):
        ips = [x for x in re.split(r"[\s,，;；]+", ips) if x]
    if not isinstance(ips, (list, tuple)) or len(ips) > IP_MAX:
        raise KeyAuthError("ips")
    out: list[str] = []
    for x in ips:
        try:
            net = ipaddress.ip_network(str(x).strip(), strict=False)
        except ValueError:
            raise KeyAuthError("ips") from None
        if str(net) not in out:
            out.append(str(net))
    return out


def ip_allowed(ip: str, allow: list[str]) -> bool:
    if not allow:
        return True
    try:
        a = ipaddress.ip_address(str(ip or "").split("%")[0])
    except ValueError:
        return False
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    for n in allow:
        try:
            if a in ipaddress.ip_network(n, strict=False):
                return True
        except (ValueError, TypeError):
            continue
    return False


def _expires(days: Any) -> datetime | None:
    if days in (None, "", 0, "0"):
        return None
    try:
        d = int(days)
    except (TypeError, ValueError):
        raise KeyAuthError("expire") from None
    if not 1 <= d <= EXPIRE_DAYS_MAX:
        raise KeyAuthError("expire")
    return _now() + timedelta(days=d)


# ── 账号 ────────────────────────────────────────────────────────────────────────
async def load_account(eid: int, uid: int) -> dict[str, Any] | None:
    """本企业在职账号（库里的真身份与角色）；不是 / 停用 / 查不到 → None。单测替身这一处。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        r = await conn.fetchrow(
            "SELECT user_id, account, name, role, enterprise_id, status, feishu_open_id FROM app_users WHERE user_id=$1",
            int(uid))
    if not r or r["enterprise_id"] != eid or r["status"] != "active" or (r["role"] or "") == "vendor":
        return None
    return {"user_id": int(r["user_id"]), "account": r["account"] or "", "name": r["name"] or "",
            "role": r["role"] or "default", "enterprise_id": eid, "open_id": r["feishu_open_id"] or ""}


async def list_accounts(eid: int) -> list[dict[str, Any]]:
    """钥匙可以代表的账号候选（本企业在职·不含厂商）。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        rows = await conn.fetch(
            "SELECT user_id, account, name, role FROM app_users WHERE enterprise_id=$1 AND status='active'"
            " AND COALESCE(role,'') <> 'vendor' ORDER BY user_id LIMIT 500", int(eid))
    return [{"user_id": int(r["user_id"]), "name": r["name"] or r["account"] or "", "role": r["role"] or "default"}
            for r in rows]


# ── 视图（绝不含哈希 / 回调密钥）──────────────────────────────────────────────────
def _iso(v: Any) -> str | None:
    return v.isoformat() if hasattr(v, "isoformat") else (str(v) if v else None)


def view(r: dict[str, Any]) -> dict[str, Any]:
    exp = r.get("expires_at")
    expired = bool(exp and hasattr(exp, "timestamp") and exp <= _now())
    state = "revoked" if r.get("status") != "active" else ("expired" if expired else "active")
    return {"key_id": r["key_id"], "masked": f"{KEY_PREFIX}{r['key_id']}_••••", "name": r.get("name") or "",
            "subject_uid": r.get("subject_uid"), "scopes": list(r.get("scopes") or []),
            "per_min": r.get("per_min"), "per_day": r.get("per_day"), "ip_allow": list(r.get("ip_allow") or []),
            "expires_at": _iso(exp), "state": state, "callbacks": bool(r.get("hook_secret")),
            "created_at": _iso(r.get("created_at")), "last_used_at": _iso(r.get("last_used_at")),
            "revoked_at": _iso(r.get("revoked_at")), "rotated_from": r.get("rotated_from") or ""}


# ── 回调签名密钥（可逆加密存·没钥匙不生成）─────────────────────────────────────────
def callbacks_available() -> bool:
    try:
        from poc_pharma.shared import field_crypto
        return field_crypto.encryption_on()
    except Exception:  # noqa: BLE001
        return False


def hook_secret_of(row: dict[str, Any]) -> str:
    """解出回调签名密钥；没有 / 解不出 → 空（调用方不发回调）。"""
    blob = str(row.get("hook_secret") or "")
    if not blob.startswith("enc:"):
        return ""
    try:
        from poc_pharma.shared import field_crypto
        s = field_crypto.decrypt(blob)
    except Exception:  # noqa: BLE001
        return ""
    return s if s.startswith("whsec_") else ""


# ── 管钥匙（老板·接口层已核身份与再验身）─────────────────────────────────────────────
async def create(eid: int, by: dict[str, Any], *, name: Any, subject_uid: Any, scopes: Any,
                 per_min: Any = None, per_day: Any = None, ip_allow: Any = None, expires_days: Any = None,
                 rotated_from: str = "") -> dict[str, Any]:
    """建一把钥匙。返回 {key（明文·只这一次）, hook_secret（明文或 None·只这一次）, item（视图）}。"""
    nm = _clean_name(name)
    sc = _clean_scopes(scopes)
    pm, pd = _clean_limit("per_min", per_min), _clean_limit("per_day", per_day)
    ips = clean_ips(ip_allow)
    exp = _expires(expires_days) if not isinstance(expires_days, datetime) else expires_days
    try:
        suid = int(subject_uid)
    except (TypeError, ValueError):
        raise KeyAuthError("bad_subject") from None
    acct = await load_account(eid, suid)
    if acct is None or (acct["role"] == "boss" and suid != int(by.get("user_id") or 0)):
        raise KeyAuthError("bad_subject")
    if await _backend.count_active(eid) >= MAX_ACTIVE_KEYS:
        raise KeyAuthError("too_many", 409)
    key_id, secret = _new_key_id(), _new_secret()
    hook_plain: str | None = None
    hook_blob = ""
    if callbacks_available():
        from poc_pharma.shared import field_crypto
        hook_plain = "whsec_" + secrets.token_urlsafe(32)
        hook_blob = field_crypto.encrypt(hook_plain)
        if not hook_blob.startswith("enc:"):
            hook_plain, hook_blob = None, ""
    row = {"enterprise_id": eid, "key_id": key_id, "secret_hash": hash_secret(secret), "name": nm,
           "subject_uid": suid, "scopes": sc, "per_min": pm, "per_day": pd, "ip_allow": ips, "expires_at": exp,
           "status": "active", "hook_secret": hook_blob, "created_by_uid": by.get("user_id"),
           "rotated_from": rotated_from}
    try:
        await _backend.insert_key(row)
    except Exception as exc:  # noqa: BLE001
        print(f"[open-api] 钥匙没存进去: {type(exc).__name__}")
        raise KeyAuthError("no_store", 503) from None
    _audit("open_api_key_created", eid, key_id=key_id, by=by.get("user_id"), subject=suid, scopes=",".join(sc),
           rotated_from=rotated_from)
    await _argus(eid, key_id, "rotated" if rotated_from else "created", nm, acct, sc)
    item = view({**row, "created_at": _now(), "last_used_at": None, "revoked_at": None})
    return {"key": f"{KEY_PREFIX}{key_id}_{secret}", "hook_secret": hook_plain, "item": item}


async def _owned(eid: int, key_id: str) -> dict[str, Any]:
    r: dict[str, Any] | None = await _backend.get_key(str(key_id or ""))
    if not r or r["enterprise_id"] != eid:
        raise KeyAuthError("not_found", 404)
    return r


async def revoke(eid: int, key_id: str, by: dict[str, Any]) -> dict[str, Any]:
    r = await _owned(eid, key_id)
    if r["status"] != "active":
        raise KeyAuthError("already", 409)
    await _backend.update_key(key_id, eid, {"status": "revoked", "revoked_at": _now(),
                                            "revoked_by_uid": by.get("user_id")})
    _audit("open_api_key_revoked", eid, key_id=key_id, by=by.get("user_id"))
    await _argus(eid, key_id, "revoked", r.get("name") or "", None, [])
    r2 = await _backend.get_key(key_id) or r
    return view(r2)


async def rotate(eid: int, key_id: str, by: dict[str, Any], *, grace_hours: Any = 0) -> dict[str, Any]:
    """换一把新钥匙（同样的名字 / 账号 / 能力 / 上限 / IP / 到期日）；旧钥匙立刻作废，或再用 grace_hours 小时。"""
    r = await _owned(eid, key_id)
    if r["status"] != "active":
        raise KeyAuthError("already", 409)
    try:
        g = int(grace_hours or 0)
    except (TypeError, ValueError):
        raise KeyAuthError("grace") from None
    if not 0 <= g <= ROTATE_GRACE_MAX_H:
        raise KeyAuthError("grace")
    out = await create(eid, by, name=r.get("name"), subject_uid=r.get("subject_uid"), scopes=r.get("scopes"),
                       per_min=r.get("per_min"), per_day=r.get("per_day"), ip_allow=r.get("ip_allow"),
                       expires_days=r.get("expires_at"), rotated_from=key_id)
    if g == 0:
        await _backend.update_key(key_id, eid, {"status": "revoked", "revoked_at": _now(),
                                                "revoked_by_uid": by.get("user_id")})
    else:
        end = _now() + timedelta(hours=g)
        old = r.get("expires_at")
        await _backend.update_key(key_id, eid, {"expires_at": min(old, end) if isinstance(old, datetime) else end})
    _audit("open_api_key_rotated", eid, key_id=key_id, new_key_id=out["item"]["key_id"], grace_h=g,
           by=by.get("user_id"))
    return out


async def rename(eid: int, key_id: str, name: Any) -> dict[str, Any]:
    await _owned(eid, key_id)
    await _backend.update_key(key_id, eid, {"name": _clean_name(name)})
    return view(await _backend.get_key(key_id) or {})


async def list_keys(eid: int) -> list[dict[str, Any]]:
    return [view(r) for r in await _backend.list_keys(eid)]


# ── 认钥匙（每次 /v1 调用）──────────────────────────────────────────────────────
async def authenticate(raw: str, *, ip: str = "") -> dict[str, Any]:
    """明文钥匙 → {"key": 行, "user": 代表的账号}。任何一步不过 → KeyAuthError（带状态码）。
    顺序：格式 → 查行 / 比哈希（常量时间）→ 作废 / 过期 → 托管不开放 → 企业开关 → 实例与企业状态 → 紧急锁定 →
    IP 白名单 → 代表的账号在职且同企业（停用即拒）。上限在 check_rate 里另判（拿到行之后）。"""
    if not raw:
        raise KeyAuthError("no_key", 401)
    parsed = parse_key(raw)
    if parsed is None:
        raise KeyAuthError("bad_key", 401)
    key_id, secret = parsed
    try:
        row = await _backend.get_key(key_id)
    except Exception:  # noqa: BLE001 - 库不可用：不能认（宁拒）
        raise KeyAuthError("no_store", 503) from None
    if not row or not hmac.compare_digest(str(row.get("secret_hash") or ""), hash_secret(secret)):
        raise KeyAuthError("bad_key", 401)
    eid = int(row["enterprise_id"])
    if row.get("status") != "active":
        raise KeyAuthError("revoked", 401)
    exp = row.get("expires_at")
    if exp and hasattr(exp, "timestamp") and exp <= _now():
        raise KeyAuthError("expired", 401)
    if not enabled_here():
        raise KeyAuthError("hosted", 403)
    if not flag_on(eid):
        raise KeyAuthError("off", 403)
    try:
        from poc_pharma.shared import instance_gate, webauth
        if not instance_gate.is_active():
            raise KeyAuthError("suspended", 402)
        try:
            active = await webauth.enterprise_active(eid)
        except Exception:  # noqa: BLE001 - 与登录会话同口径：DB 抖动放行，不因抖动锁全员
            active = True
        if not active:
            raise KeyAuthError("suspended", 402)
    except KeyAuthError:
        raise
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import lockdown
        locked = bool(await lockdown.is_locked(eid))
    except Exception:  # noqa: BLE001
        locked = False
    if locked:
        raise KeyAuthError("locked", 423)
    if not ip_allowed(ip, list(row.get("ip_allow") or [])):
        raise KeyAuthError("ip", 403)
    user = await load_account(eid, int(row["subject_uid"]))
    if user is None:
        raise KeyAuthError("subject", 403)
    try:
        await _backend.touch(key_id)
    except Exception:  # noqa: BLE001
        pass
    return {"key": row, "user": user}


def has_scope(row: dict[str, Any], scope: str) -> bool:
    return scope in (row.get("scopes") or [])


# ── 上限（每分钟 / 每天·缓存库计数·拿不到缓存库时进程内计数）───────────────────────────────
_LOCAL: dict[str, int] = {}


async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


async def _incr(key: str, ttl: int) -> int:
    try:
        r = await _redis()
        n = int(await r.incr(key))
        if n == 1:
            await r.expire(key, ttl)
        return n
    except Exception:  # noqa: BLE001 - 缓存库不可用：进程内计数兜底（宁可按单进程算，不放开）
        if len(_LOCAL) > 50_000:
            _LOCAL.clear()
        _LOCAL[key] = _LOCAL.get(key, 0) + 1
        return _LOCAL[key]


async def check_rate(row: dict[str, Any], *, daily: bool = True, now: float | None = None) -> None:
    """超了 → KeyAuthError 429（retry_after 秒）。查任务状态只算每分钟、不占每天的次数（daily=False）。"""
    t = time.time() if now is None else now
    kid = row["key_id"]
    minute = int(t // 60)
    if await _incr(f"openapi:rl:m:{kid}:{minute}", 120) > int(row.get("per_min") or LIMIT_DEFAULTS["per_min"]):
        raise KeyAuthError("rate_min", 429, retry_after=max(1, 60 - int(t % 60)))
    if daily:
        day = datetime.fromtimestamp(t, UTC).strftime("%Y%m%d")
        if await _incr(f"openapi:rl:d:{kid}:{day}", 2 * 86400) > int(row.get("per_day") or LIMIT_DEFAULTS["per_day"]):
            nxt = (datetime.fromtimestamp(t, UTC) + timedelta(days=1)).replace(hour=0, minute=0, second=0,
                                                                                 microsecond=0)
            raise KeyAuthError("rate_day", 429, retry_after=max(60, int(nxt.timestamp() - t)))


# ── 留痕 / 用量 ──────────────────────────────────────────────────────────────────
async def log_call(eid: int, key_id: str, endpoint: str, status_code: int, ms: int, *,
                   billable: bool = False, job_id: str = "") -> None:
    """一次调用一行：钥匙编号 / 接口 / 结果码 / 耗时 / 是否计费 / 任务号。**不记请求原文**。绝不抛。"""
    try:
        await _backend.insert_call({"enterprise_id": int(eid), "key_id": str(key_id)[:24],
                                    "endpoint": str(endpoint)[:40], "status_code": int(status_code),
                                    "ms": max(0, int(ms)), "billable": bool(billable), "job_id": str(job_id)[:40]})
    except Exception as exc:  # noqa: BLE001
        print(f"[open-api] 调用留痕没写进去: {type(exc).__name__}")


_PTS_KEY = "openapi:pts:{eid}:{day}"
_PTS_UNKNOWN_KEY = "openapi:ptsunk:{eid}:{day}"   # 这把钥匙当天有几次调用算不出积分（私有化客户机没收到中央的扣分回执）
_API_CHAT_RE = re.compile(r"^dash:(\d+):\d+:sys:api([a-z0-9]{12})x")
MCP_CHAT_TAIL = ".mcp"   # 员工 AI 工具接入的会话号尾巴（与 usage_tracker._MCP_CHAT_TAIL 同字·有锁）


def chat_id_for(eid: int, uid: int, key_id: str, conv: str = "", *, via: str = "") -> str:
    """开放接口调用 AI 同事用的会话号：**系统会话** `dash:{企业}:{账号}:sys:api{钥匙}x{会话}`。

    为什么不是裸的 `api:{企业}:{钥匙}:{会话}`：计费（usage_tracker._dash_eid）/ 企业归属（tenant）/ 按企业选模型 / 积分闸 /
    对内对外判定（kefu_session）等十几处都按 `dash:{企业}:` 认会话属于哪家——裸 `api:` 前缀一处都认不出（会被当成对外访客、
    用量记不到企业）。带 `:sys:` = 系统会话口径：不进对话中枢记录、不进历史会话、自动记忆不记、相处习惯不学；企业、钥匙、会话
    三段信息都在里面。会话段只留字母数字（≤32·空 = main）。
    via="mcp"（员工自己的 AI 工具接入·mcp_server）→ 末尾多一段 `.mcp`：积分明细单列「AI 工具接入」（usage_tracker 按它分）。
    会话段只留字母数字，所以开放接口的调用方造不出这个尾巴；其它地方认接口会话都按 `:sys:api` 与前缀（key_of_chat），不受影响。"""
    base = f"dash:{int(eid)}:{int(uid)}:sys:api{key_id}x{conv_of(conv)}"
    return base + MCP_CHAT_TAIL if via == "mcp" else base


def conv_of(conv: str = "") -> str:
    """外部系统给的会话号 → 会话段（只留字母数字·≤32·空 = main）。"""
    return re.sub(r"[^A-Za-z0-9]", "", str(conv or ""))[:32] or "main"


def key_of_chat(chat_id: str) -> tuple[int, str] | None:
    """开放接口的系统会话号（open_api.chat_id_for）→ (企业, 钥匙编号)；不是 → None。"""
    m = _API_CHAT_RE.match(str(chat_id or ""))
    return (int(m.group(1)), m.group(2)) if m else None


async def add_points(chat_id: str, pts: float) -> None:
    """计费那一刻按钥匙记一笔「约用了多少积分」（缓存库按天·给钥匙页的用量看）。扣分本身照原来的口径，与这里无关。绝不抛。"""
    hit = key_of_chat(chat_id)
    if not hit or not pts:
        return
    eid, kid = hit
    day = _now().strftime("%Y%m%d")
    try:
        r = await _redis()
        k = _PTS_KEY.format(eid=eid, day=day)
        await r.hincrbyfloat(k, kid, float(pts))
        await r.expire(k, 40 * 86400)
    except Exception:  # noqa: BLE001
        pass


async def note_points_unknown(chat_id: str) -> None:
    """私有化客户机上这次调用没有中央的扣分回执：记一笔「算不出」。钥匙页据此写「暂时统计不到」，不拿本机的占位数充数。绝不抛。"""
    hit = key_of_chat(chat_id)
    if not hit:
        return
    eid, kid = hit
    try:
        r = await _redis()
        k = _PTS_UNKNOWN_KEY.format(eid=eid, day=_now().strftime("%Y%m%d"))
        await r.hincrbyfloat(k, kid, 1.0)
        await r.expire(k, 40 * 86400)
    except Exception:  # noqa: BLE001
        pass


async def usage(eid: int, days: int = 7) -> dict[str, Any]:
    """近 N 天每把钥匙：调用次数 / 失败次数 / 平均耗时 / 计费调用次数 / 约用积分（缓存库读不到 = None，界面写「暂时统计不到」）。"""
    days = max(1, min(30, int(days or 7)))
    since = _now() - timedelta(days=days)
    rows = await _backend.calls_since(eid, since)
    per: dict[str, dict[str, Any]] = {}
    for c in rows:
        d = per.setdefault(c["key_id"], {"calls": 0, "errors": 0, "ms": 0, "billable": 0, "points": None,
                                         "by_endpoint": {}})
        d["calls"] += 1
        d["ms"] += int(c.get("ms") or 0)
        if int(c.get("status_code") or 0) >= 400:
            d["errors"] += 1
        if c.get("billable"):
            d["billable"] += 1
        ep = str(c.get("endpoint") or "")
        d["by_endpoint"][ep] = d["by_endpoint"].get(ep, 0) + 1
    pts_ok = True
    pts: dict[str, float] = {}
    unknown: set[str] = set()      # 这几天里有过「算不出积分」的调用的钥匙：整把写「暂时统计不到」（给一个偏小的数比不给更误导）
    try:
        r = await _redis()
        for i in range(days):
            day = (_now() - timedelta(days=i)).strftime("%Y%m%d")
            for kid, v in (await r.hgetall(_PTS_KEY.format(eid=eid, day=day)) or {}).items():
                pts[str(kid)] = pts.get(str(kid), 0.0) + float(v or 0)
            for kid, v in (await r.hgetall(_PTS_UNKNOWN_KEY.format(eid=eid, day=day)) or {}).items():
                if float(v or 0) > 0:
                    unknown.add(str(kid))
    except Exception:  # noqa: BLE001
        pts_ok = False
    for kid, d in per.items():
        d["avg_ms"] = int(d["ms"] / d["calls"]) if d["calls"] else 0
        d.pop("ms", None)
        d["points"] = round(pts.get(kid, 0.0), 1) if pts_ok and kid not in unknown else None
    for kid, v in pts.items():
        if kid not in per and pts_ok:
            per[kid] = {"calls": 0, "errors": 0, "billable": 0, "avg_ms": 0,
                        "points": None if kid in unknown else round(v, 1), "by_endpoint": {}}
    return {"days": days, "points_known": pts_ok, "keys": per}


# ── 留痕 / Argus ─────────────────────────────────────────────────────────────────
def _audit(event: str, eid: int, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, eid=eid, **fields)
    except Exception:  # noqa: BLE001
        pass


_ARGUS_TITLE = {"created": "开放接口钥匙已创建", "revoked": "开放接口钥匙已作废", "rotated": "开放接口钥匙已轮换"}


async def _argus(eid: int, key_id: str, action: str, name: str, acct: dict[str, Any] | None,
                 scopes: list[str]) -> None:
    """Argus 动态给老板一条（info·进安全值守页的动态，不推送打扰）。不带钥匙明文。绝不抛。"""
    try:
        from poc_pharma.shared import argus
        if action == "revoked":
            detail = f"开放接口钥匙「{name}」（编号 {key_id}）已作废，之后用它调用一律拒绝。"
        else:
            who = (acct or {}).get("name") or (acct or {}).get("account") or "（未知账号）"
            caps = "、".join(SCOPES[s][0] for s in scopes if s in SCOPES)
            verb = "换了一把新钥匙" if action == "rotated" else "新建了钥匙"
            detail = (f"开放接口{verb}「{name}」（编号 {key_id}），代表账号：{who}，能用：{caps}。"
                      "不是你本人操作的话，请到「设置 → 开放接口」作废它。")
        await argus.signal(eid, argus.Finding(code="chg.open_api_key", key=f"open_api:{key_id}:{action}",
                                              severity="info", title=_ARGUS_TITLE[action], detail=detail,
                                              ttl=7 * 86400, target="设置"))
    except Exception:  # noqa: BLE001
        pass


def scopes_view() -> list[dict[str, str]]:
    return [{"key": k, "name": v[0], "desc": v[1]} for k, v in SCOPES.items()]


__all__ = ["CALLS_KEEP_DAYS", "DDL", "FLAG", "KeyAuthError", "LIMIT_DEFAULTS", "LIMIT_RANGES", "MSG", "SCOPES",
           "add_points", "authenticate", "callbacks_available", "chat_id_for", "check_rate", "conv_of", "clean_ips", "create", "enabled_here",
           "flag_on", "has_scope", "hash_secret", "hook_secret_of", "ip_allowed", "key_from_header", "key_of_chat",
           "list_accounts", "list_keys", "load_account", "log_call", "parse_key", "rename", "revoke", "rotate",
           "scopes_view", "usage", "use_memory", "view"]
