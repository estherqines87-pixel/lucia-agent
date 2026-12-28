"""CRM 连接器的存储层。

两样东西，分开放：
1. **连接凭证**（令牌 / 刷新令牌 / 客户自建应用的密钥）：本机缓存库哈希 `chancrm:{企业}`，字段 = CRM 键。
   机密整块经 `shared/field_crypto`（Fernet·钥匙 CONVO_ENC_KEY 只在 .env）加密成 `enc:v1:` 密文；
   **本机没配加密钥匙就拒存**（与海外通道 / 自动发布连接 channels/creds 同口径）。对外视图一律不含机密。
2. **同步来的 CRM 数据**：Postgres 三张表（迁移 0068·三保险：本文件 DDL / 迁移文件 / schema.sql 同一份·ddl_guard 自愈）
   - crm_records：统一模型的一条条记录（客户 / 联系人 / 商机 / 跟进 / 任务）。联系人手机号邮箱**不明文落库**——
     加密存 pii_enc + 本实例密钥算的指纹（email_fp / phone_fp）+ 打码后的显示值进 data；
   - crm_links：CRM 里的客户 ↔ Lucia 客户名册的**对应关系**（只建对应，**绝不改 Lucia 的客户表**）；
   - crm_writes：回写台账（AI 起草 → 确认卡 → 人点确认才写）：谁起草、写了什么、写没写成，留痕可查；
   - crm_sync_log：同步日志（哪次同步、谁触发、各类拉了多少、失败原因、是否还有没翻完的）——界面可查、失败一键重跑。
"""
from __future__ import annotations

import json
import time
from typing import Any

from poc_pharma.shared import crm_model as cm

_CRED_KEY = "chancrm:{eid}"
_PUBLIC_FIELDS = ("provider", "method", "label", "u", "api_base", "connected_at", "connected_by", "expires_at",
                  "scopes", "status", "last_check", "last_sync", "counts", "extra", "refreshed_at", "error",
                  "fails", "data_as_of", "api_notice")

DDL = """
CREATE TABLE IF NOT EXISTS crm_records (
    id                BIGSERIAL     PRIMARY KEY,
    enterprise_id     INTEGER       NOT NULL DEFAULT 0,
    provider          VARCHAR(20)   NOT NULL,
    kind              VARCHAR(12)   NOT NULL,
    external_id       VARCHAR(128)  NOT NULL,
    name              VARCHAR(200)  NOT NULL DEFAULT '',
    data              JSONB         NOT NULL DEFAULT '{}'::jsonb,
    refs              JSONB         NOT NULL DEFAULT '{}'::jsonb,
    pii_enc           TEXT          NOT NULL DEFAULT '',
    email_fp          VARCHAR(64)   NOT NULL DEFAULT '',
    phone_fp          VARCHAR(64)   NOT NULL DEFAULT '',
    rx_hit            BOOLEAN       NOT NULL DEFAULT FALSE,
    tainted           BOOLEAN       NOT NULL DEFAULT FALSE,
    remote_updated_at TIMESTAMPTZ,
    synced_at         TIMESTAMPTZ   NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_crm_records ON crm_records (enterprise_id, provider, kind, external_id);
CREATE INDEX IF NOT EXISTS idx_crm_records_name ON crm_records (enterprise_id, kind, name);
CREATE TABLE IF NOT EXISTS crm_links (
    enterprise_id     INTEGER       NOT NULL DEFAULT 0,
    provider          VARCHAR(20)   NOT NULL,
    external_id       VARCHAR(128)  NOT NULL,
    customer_id       VARCHAR(64)   NOT NULL,
    method            VARCHAR(20)   NOT NULL DEFAULT 'name',
    created_at        TIMESTAMPTZ   NOT NULL DEFAULT now(),
    PRIMARY KEY (enterprise_id, provider, external_id)
);
CREATE TABLE IF NOT EXISTS crm_writes (
    id                BIGSERIAL     PRIMARY KEY,
    enterprise_id     INTEGER       NOT NULL DEFAULT 0,
    provider          VARCHAR(20)   NOT NULL,
    action            VARCHAR(20)   NOT NULL,
    target_kind       VARCHAR(12)   NOT NULL DEFAULT '',
    target_ext_id     VARCHAR(128)  NOT NULL DEFAULT '',
    payload           JSONB         NOT NULL DEFAULT '{}'::jsonb,
    status            VARCHAR(20)   NOT NULL DEFAULT 'proposed',
    result_ext_id     VARCHAR(128)  NOT NULL DEFAULT '',
    error             VARCHAR(200)  NOT NULL DEFAULT '',
    by_uid            BIGINT,
    chat_id           VARCHAR(200)  NOT NULL DEFAULT '',
    created_at        TIMESTAMPTZ   NOT NULL DEFAULT now(),
    done_at           TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_crm_writes_ent ON crm_writes (enterprise_id, created_at DESC);
CREATE TABLE IF NOT EXISTS crm_sync_log (
    id                BIGSERIAL     PRIMARY KEY,
    enterprise_id     INTEGER       NOT NULL DEFAULT 0,
    provider          VARCHAR(20)   NOT NULL,
    run_by            VARCHAR(12)   NOT NULL DEFAULT 'auto',
    started_at        TIMESTAMPTZ   NOT NULL DEFAULT now(),
    finished_at       TIMESTAMPTZ,
    ok                BOOLEAN,
    kind              VARCHAR(40)   NOT NULL DEFAULT '',
    got               JSONB         NOT NULL DEFAULT '{}'::jsonb,
    pending           BOOLEAN       NOT NULL DEFAULT FALSE
);
CREATE INDEX IF NOT EXISTS idx_crm_sync_log ON crm_sync_log (enterprise_id, provider, started_at DESC);
"""
_DDL_DONE = False


class NotEncryptedError(RuntimeError):
    """本机没配加密钥匙：拒绝保存 CRM 令牌 / 密钥。"""


# ── 连接凭证 ──────────────────────────────────────────────────────────────────
def encryption_ready() -> bool:
    try:
        from poc_pharma.shared import field_crypto
        return bool(field_crypto.encryption_on())
    except Exception:  # noqa: BLE001
        return False


async def _r() -> Any:
    from poc_pharma.channels import base
    return await base.redis()


async def save_conn(eid: int, provider: str, record: dict[str, Any], secrets: dict[str, str]) -> None:
    """存一条连接（覆盖同一家旧记录）。没加密钥匙 → NotEncryptedError（绝不明文落盘）。"""
    if provider not in cm.PROVIDERS:
        raise ValueError("unknown provider")
    if not encryption_ready():
        raise NotEncryptedError()
    from poc_pharma.shared import field_crypto
    blob = field_crypto.encrypt(json.dumps(secrets, ensure_ascii=False))
    if not blob.startswith("enc:"):          # 双保险：加密失败退化成明文 → 绝不落盘
        raise NotEncryptedError()
    rec = {k: record.get(k) for k in _PUBLIC_FIELDS if k in record}
    rec["provider"] = provider
    rec.setdefault("connected_at", int(time.time()))
    rec["secret"] = blob
    r = await _r()
    await r.hset(_CRED_KEY.format(eid=int(eid)), mapping={provider: json.dumps(rec, ensure_ascii=False)})


async def _raw(eid: int) -> dict[str, dict[str, Any]]:
    r = await _r()
    raw = await r.hgetall(_CRED_KEY.format(eid=int(eid))) or {}
    out: dict[str, dict[str, Any]] = {}
    for p, blob in raw.items():
        try:
            d = json.loads(blob)
        except (TypeError, ValueError):
            continue
        if isinstance(d, dict) and str(p) in cm.PROVIDERS:
            out[str(p)] = d
    return out


def _decrypt(rec: dict[str, Any]) -> dict[str, str] | None:
    from poc_pharma.shared import field_crypto
    blob = str(rec.get("secret") or "")
    if not blob.startswith("enc:") or not field_crypto.encryption_on():
        return None
    try:
        d = json.loads(field_crypto.decrypt(blob))
    except (TypeError, ValueError):
        return None
    return {str(k): str(v) for k, v in d.items()} if isinstance(d, dict) else None


def public_view(rec: dict[str, Any]) -> dict[str, Any]:
    return {k: rec.get(k) for k in _PUBLIC_FIELDS if k in rec}


async def load_conn(eid: int, provider: str) -> dict[str, Any] | None:
    """读一条（含解开的 secrets）。读不到 → None；解不开（钥匙换了）→ secrets=None（按「需要重新连接」处理）。"""
    try:
        rec = (await _raw(eid)).get(provider)
    except Exception:  # noqa: BLE001
        return None
    if rec is None:
        return None
    out = public_view(rec)
    out["secrets"] = _decrypt(rec)
    return out


async def load_all_public(eid: int) -> dict[str, dict[str, Any]]:
    try:
        return {p: public_view(rec) for p, rec in (await _raw(eid)).items()}
    except Exception:  # noqa: BLE001
        return {}


async def update_public(eid: int, provider: str, **fields: Any) -> None:
    """只改公开字段（同步结果 / 状态），机密块原样保留。读不到 → 不建新记录。"""
    try:
        r = await _r()
        key = _CRED_KEY.format(eid=int(eid))
        blob = await r.hget(key, provider)
        if not blob:
            return
        rec = json.loads(blob)
        for k, v in fields.items():
            if k in _PUBLIC_FIELDS and k != "provider":
                rec[k] = v
        await r.hset(key, mapping={provider: json.dumps(rec, ensure_ascii=False)})
    except Exception as exc:  # noqa: BLE001
        print(f"[crm] 连接状态回写失败(忽略): {type(exc).__name__}")


async def update_secrets(eid: int, provider: str, secrets: dict[str, str], **fields: Any) -> bool:
    """换令牌（刷新后）：机密块整块重加密；公开字段顺带改。读不到 / 没钥匙 → False。"""
    cur = await load_conn(eid, provider)
    if cur is None or not encryption_ready():
        return False
    rec = {k: v for k, v in cur.items() if k != "secrets"}
    rec.update({k: v for k, v in fields.items() if k in _PUBLIC_FIELDS})
    try:
        await save_conn(eid, provider, rec, secrets)
    except NotEncryptedError:
        return False
    return True


async def delete_conn(eid: int, provider: str) -> bool:
    r = await _r()
    return bool(await r.hdel(_CRED_KEY.format(eid=int(eid)), provider))


# ── 指纹（手机号 / 邮箱·本实例密钥 HMAC·不存明文）────────────────────────────────────────
async def fingerprint(kind: str, canon: str, eid: int | None = None) -> str:
    """手机 / 邮箱指纹：统一走 shared/pii_fp（与业务视图 / 渠道 / 买家前台同一套·64 位·按企业隔开），跨来源才对得上同一个客户。
    没配加密钥匙 → 空串（宁可没有指纹也不用固定盐 / 裸哈希）。"""
    if not canon:
        return ""
    from poc_pharma.shared import pii_fp
    return pii_fp.fingerprint(kind, canon, eid=eid) or ""


def _seal(text: str) -> str:
    if not text:
        return ""
    from poc_pharma.shared import field_crypto
    if not field_crypto.encryption_on():
        return ""                     # 没钥匙：原值不存（只留打码显示与指纹）
    v = field_crypto.encrypt(text)
    return v if v.startswith("enc:") else ""


# ── 同步数据（Postgres）──────────────────────────────────────────────────────
async def ensure(conn: Any) -> None:
    global _DDL_DONE
    if not _DDL_DONE:
        from poc_pharma.shared import ddl_guard
        await ddl_guard.run(conn, DDL, label="CRM 连接器")
        _DDL_DONE = True


def _jl(v: Any) -> dict[str, Any]:
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            return {}
    return v if isinstance(v, dict) else {}


async def prepare(rec: dict[str, Any], eid: int | None = None) -> dict[str, Any]:
    """统一记录 → 待落库的一行：手机号 / 邮箱 → 加密原值 + 指纹 + 打码显示（data 里只有打码值）。"""
    pii = rec.get("pii") or {}
    data = dict(rec.get("fields") or {})
    email, phone = cm.canon_email(pii.get("email")), cm.canon_phone(pii.get("phone"))
    if email:
        data["email_masked"] = cm.mask_email(email)
    if phone:
        data["phone_masked"] = cm.mask_phone(phone)
    # 负责人（CRM 用户）的邮箱只用于「第一次按登录邮箱自动对上」——本机 CRM 记录里只留打码值
    data.pop("owner_emp", None)                    # 工号原文不落库（只在记进业务全景时换成指纹·见 crm_sync）
    owner_email = cm.canon_email(data.pop("owner_email", ""))
    if owner_email:
        data["owner_email_masked"] = cm.mask_email(owner_email)
    sealed_src: dict[str, Any] = {k: v for k, v in (("email", email), ("phone", phone)) if v}
    # 自定义字段（原样保留·做映射界面）：看着像邮箱 / 手机号的值同样只存打码 + 指纹（原值进加密块）
    custom_view: dict[str, str] = {}
    custom_fp: dict[str, str] = {}
    for k, v in (rec.get("custom") or {}).items():
        sv = str(v)
        ce, cp = cm.canon_email(sv), (cm.canon_phone(sv) if _looks_phone(sv) else "")
        if ce or cp:
            custom_view[k] = cm.mask_email(ce) if ce else cm.mask_phone(cp)
            custom_fp[k] = await fingerprint("email" if ce else "phone", ce or cp, eid)
            sealed_src.setdefault("custom", {})[k] = sv
        else:
            custom_view[k] = sv
    if custom_view:
        data["custom"] = custom_view
    sealed = _seal(json.dumps(sealed_src, ensure_ascii=False)) if sealed_src else ""
    return {**rec, "data": data, "pii_enc": sealed, "custom_fp": custom_fp,
            "email_fp": await fingerprint("email", email, eid), "phone_fp": await fingerprint("phone", phone, eid)}


def _looks_phone(s: str) -> bool:
    """自定义字段值像不像手机号：除空格 + - ( ) 外全是数字、7~15 位（金额「12,800.00」与日期不算）。"""
    t = s.strip()
    return bool(t) and all(ch.isdigit() or ch in " +-()" for ch in t) and 7 <= sum(ch.isdigit() for ch in t) <= 15 \
        and not cm.date_str(t)


SQL_UPSERT = (
    "INSERT INTO crm_records (enterprise_id, provider, kind, external_id, name, data, refs, pii_enc, email_fp, "
    "phone_fp, rx_hit, tainted, remote_updated_at) VALUES ($1,$2,$3,$4,$5,$6::jsonb,$7::jsonb,$8,$9,$10,$11,$12,"
    "to_timestamp($13)) ON CONFLICT (enterprise_id, provider, kind, external_id) DO UPDATE SET name=EXCLUDED.name, "
    "data=EXCLUDED.data, refs=crm_records.refs || EXCLUDED.refs, "
    "pii_enc=CASE WHEN EXCLUDED.pii_enc<>'' THEN EXCLUDED.pii_enc ELSE crm_records.pii_enc END, "
    "email_fp=CASE WHEN EXCLUDED.email_fp<>'' THEN EXCLUDED.email_fp ELSE crm_records.email_fp END, "
    "phone_fp=CASE WHEN EXCLUDED.phone_fp<>'' THEN EXCLUDED.phone_fp ELSE crm_records.phone_fp END, "
    "rx_hit=EXCLUDED.rx_hit, tainted=EXCLUDED.tainted, "
    "remote_updated_at=COALESCE(EXCLUDED.remote_updated_at, crm_records.remote_updated_at), synced_at=now() "
    "RETURNING (xmax = 0)")


async def upsert_records(eid: int, provider: str, rows: list[dict[str, Any]]) -> dict[str, int]:
    """rows = prepare() 过的记录（另带 rx_hit / tainted）。同一「企业 × CRM × 种类 × 编号」只一行（重复同步覆盖更新）。
    关联（refs）合并而不是覆盖：增量同步拿不到关联时保留上一次的。"""
    from poc_pharma.db import db_client
    n_new = n_upd = 0
    async with db_client.get_connection() as conn:
        await ensure(conn)
        for x in rows:
            ins = await conn.fetchval(
                SQL_UPSERT, int(eid), provider, x["kind"], x["external_id"], x.get("name", ""),
                json.dumps(x.get("data") or {}, ensure_ascii=False), json.dumps(x.get("refs") or {}),
                x.get("pii_enc", ""), x.get("email_fp", ""), x.get("phone_fp", ""), bool(x.get("rx_hit")),
                bool(x.get("tainted")), x.get("updated_at"))
            if ins:
                n_new += 1
            else:
                n_upd += 1
    return {"new": n_new, "updated": n_upd}


_COLS = ("id, provider, kind, external_id, name, data, refs, email_fp, phone_fp, rx_hit, tainted, "
         "remote_updated_at, synced_at")


def row_view(r: Any) -> dict[str, Any]:
    d = dict(r)
    d["data"], d["refs"] = _jl(d.get("data")), _jl(d.get("refs"))
    for k in ("remote_updated_at", "synced_at"):
        v = d.get(k)
        d[k] = float(v.timestamp()) if v is not None and hasattr(v, "timestamp") else v
    return d


async def search(eid: int, query: str = "", *, kind: str = "", provider: str = "", limit: int = 10,
                 refs: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """按名字关键词 / 种类 / 哪家 CRM / 关联查（只读·不出 pii_enc）。"""
    from poc_pharma.db import db_client
    q = cm.clip(query, 80)
    ref_k, ref_v = "", ""
    for k, v in (refs or {}).items():
        if k in ("company", "contact", "deal") and cm.ext_id(v):
            ref_k, ref_v = k, cm.ext_id(v)
            break
    async with db_client.get_connection() as conn:
        await ensure(conn)
        rows = await conn.fetch(
            f"SELECT {_COLS} FROM crm_records WHERE enterprise_id=$1 AND ($2='' OR kind=$2) AND ($3='' OR provider=$3) "
            "AND ($4='' OR name ILIKE '%' || $4 || '%' OR external_id=$4) AND ($5='' OR refs->>$5 = $6) "
            "ORDER BY COALESCE(remote_updated_at, synced_at) DESC LIMIT $7",
            int(eid), kind if kind in cm.KINDS else "", provider if provider in cm.PROVIDERS else "", q,
            ref_k, ref_v, max(1, min(int(limit or 10), 50)))
    return [row_view(r) for r in rows]


async def get(eid: int, provider: str, kind: str, external_id: str) -> dict[str, Any] | None:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure(conn)
        r = await conn.fetchrow(f"SELECT {_COLS} FROM crm_records WHERE enterprise_id=$1 AND provider=$2 AND kind=$3 "
                                "AND external_id=$4", int(eid), provider, kind, external_id)
    return row_view(r) if r else None


async def counts(eid: int, provider: str) -> dict[str, int]:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure(conn)
        rows = await conn.fetch("SELECT kind, count(*) AS n FROM crm_records WHERE enterprise_id=$1 AND provider=$2 "
                                "GROUP BY kind", int(eid), provider)
    return {str(r["kind"]): int(r["n"]) for r in rows}


async def delete_provider(eid: int, provider: str) -> int:
    """断开某家 CRM：本机同步来的数据与对应关系一并删（平台开发者政策：撤销授权后不再保留从它取来的数据）。
    回写台账（crm_writes）保留作留痕。返回删了几条记录。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure(conn)
        res = await conn.execute("DELETE FROM crm_records WHERE enterprise_id=$1 AND provider=$2", int(eid), provider)
        await conn.execute("DELETE FROM crm_links WHERE enterprise_id=$1 AND provider=$2", int(eid), provider)
    try:
        return int(str(res).rsplit(" ", 1)[-1])
    except ValueError:
        return 0


def _norm_name(s: str) -> str:
    t = cm.clip(s, 200).lower()
    for w in ("有限公司", "股份有限公司", "有限责任公司", "公司", " sdn bhd", " sdn. bhd.", " co., ltd.", " co., ltd",
              " ltd.", " ltd", " inc.", " inc", " llc", " corp.", " corp", ","):
        t = t.replace(w, "")
    return "".join(t.split())


async def link_companies(eid: int, provider: str, companies: list[dict[str, Any]]) -> int:
    """CRM 里的客户 ↔ Lucia 客户名册：名字规范化后**唯一**对上才建对应（对上多个 / 对不上都不建·宁缺勿错）。
    **只写 crm_links，绝不改 customers 表**。已有对应的不动。返回新建几条。"""
    if not companies:
        return 0
    from poc_pharma.db import db_client
    n = 0
    async with db_client.get_connection() as conn:
        await ensure(conn)
        try:
            custs = await conn.fetch("SELECT customer_id, customer_name FROM customers")
        except Exception:  # noqa: BLE001 - 客户表都没有（全新装机）→ 不建
            return 0
        idx: dict[str, list[str]] = {}
        for c in custs:
            idx.setdefault(_norm_name(str(c["customer_name"] or "")), []).append(str(c["customer_id"]))
        for co in companies:
            key = _norm_name(str(co.get("name") or ""))
            ids = idx.get(key) or []
            if not key or len(ids) != 1:
                continue
            res = await conn.execute(
                "INSERT INTO crm_links (enterprise_id, provider, external_id, customer_id, method) "
                "VALUES ($1,$2,$3,$4,'name') ON CONFLICT (enterprise_id, provider, external_id) DO NOTHING",
                int(eid), provider, co["external_id"], ids[0])
            if str(res).endswith(" 1"):
                n += 1
    return n


async def linked_customer(eid: int, provider: str, external_id: str) -> str:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure(conn)
        v = await conn.fetchval("SELECT customer_id FROM crm_links WHERE enterprise_id=$1 AND provider=$2 "
                                "AND external_id=$3", int(eid), provider, external_id)
    return str(v or "")


# ── 回写台账 ──────────────────────────────────────────────────────────────────
async def create_write(eid: int, provider: str, action: str, target_kind: str, target_ext_id: str,
                       payload: dict[str, Any], *, by_uid: int, chat_id: str, status: str = "proposed") -> int:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure(conn)
        v = await conn.fetchval(
            "INSERT INTO crm_writes (enterprise_id, provider, action, target_kind, target_ext_id, payload, status, "
            "by_uid, chat_id) VALUES ($1,$2,$3,$4,$5,$6::jsonb,$7,$8,$9) RETURNING id",
            int(eid), provider, action, target_kind, target_ext_id, json.dumps(payload, ensure_ascii=False), status,
            int(by_uid), cm.clip(chat_id, 200))
    return int(v)


async def get_write(wid: int) -> dict[str, Any] | None:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure(conn)
        r = await conn.fetchrow("SELECT * FROM crm_writes WHERE id=$1", int(wid))
    if not r:
        return None
    d = dict(r)
    d["payload"] = _jl(d.get("payload"))
    return d


async def claim_write(wid: int) -> bool:
    """proposed → running（原子：并发点两次确认只有一次能写出去）。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure(conn)
        res = await conn.execute("UPDATE crm_writes SET status='running' WHERE id=$1 AND status='proposed'", int(wid))
    return str(res).endswith(" 1")


async def finish_write(wid: int, status: str, *, result_ext_id: str = "", error: str = "") -> None:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure(conn)
        await conn.execute("UPDATE crm_writes SET status=$2, result_ext_id=$3, error=$4, done_at=now() WHERE id=$1",
                           int(wid), status, cm.clip(result_ext_id, 128), cm.clip(error, 200))


async def recent_writes(eid: int, limit: int = 20) -> list[dict[str, Any]]:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure(conn)
        rows = await conn.fetch("SELECT id, provider, action, target_kind, status, error, created_at, done_at "
                                "FROM crm_writes WHERE enterprise_id=$1 ORDER BY created_at DESC LIMIT $2",
                                int(eid), max(1, min(int(limit), 100)))
    out = []
    for r in rows:
        d = dict(r)
        for k in ("created_at", "done_at"):
            v = d.get(k)
            d[k] = float(v.timestamp()) if v is not None and hasattr(v, "timestamp") else v
        out.append(d)
    return out


SQL_FORGET_WRITES = ("UPDATE crm_writes SET by_uid=NULL, chat_id='', "
                     "status=CASE WHEN status='proposed' THEN 'cancelled' ELSE status END "
                     "WHERE by_uid=$1 OR chat_id ~ $2")


async def forget_user(uid: int) -> int:
    """删账号：回写留痕里这个人的经办人编号与会话号去掉——记录本身是企业的留痕（写了什么、写没写成）照旧保留；他起草了、还没点
    确认的卡作废（经办人已不在·本来也只认发起人）。幂等：没有残留就什么都不动。返回去标识了几条。表还没有（从没连过
    CRM）/ 库不通 → 0、不抛（补删循环会再来）。"""
    try:
        u = int(uid)
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await ensure(conn)
            res = await conn.execute(SQL_FORGET_WRITES, u, rf"^dash:[0-9]+:{u}:")
        return int(str(res).rsplit(" ", 1)[-1])
    except Exception as exc:  # noqa: BLE001
        print(f"[crm] 回写留痕去标识失败(补删循环会再来): {type(exc).__name__}")
        return 0


# ── 同步日志 ──────────────────────────────────────────────────────────────────
async def log_start(eid: int, provider: str, run_by: str) -> int:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure(conn)
        v = await conn.fetchval("INSERT INTO crm_sync_log (enterprise_id, provider, run_by) VALUES ($1,$2,$3) RETURNING id",
                                int(eid), provider, run_by if run_by in ("auto", "manual") else "auto")
    return int(v)


async def log_finish(lid: int, *, ok: bool, kind: str, got: dict[str, Any], pending: bool) -> None:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure(conn)
        await conn.execute("UPDATE crm_sync_log SET finished_at=now(), ok=$2, kind=$3, got=$4::jsonb, pending=$5 "
                           "WHERE id=$1", int(lid), bool(ok), cm.clip(kind, 40), json.dumps(got), bool(pending))


async def sync_logs(eid: int, provider: str = "", limit: int = 30) -> list[dict[str, Any]]:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure(conn)
        rows = await conn.fetch(
            "SELECT id, provider, run_by, started_at, finished_at, ok, kind, got, pending FROM crm_sync_log "
            "WHERE enterprise_id=$1 AND ($2='' OR provider=$2) ORDER BY started_at DESC LIMIT $3",
            int(eid), provider if provider in cm.PROVIDERS else "", max(1, min(int(limit), 200)))
    out = []
    for r in rows:
        d = dict(r)
        d["got"] = _jl(d.get("got"))
        for k in ("started_at", "finished_at"):
            v = d.get(k)
            d[k] = float(v.timestamp()) if v is not None and hasattr(v, "timestamp") else v
        out.append(d)
    return out


async def prune_logs(keep_days: int = 90) -> None:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await ensure(conn)
        await conn.execute("DELETE FROM crm_sync_log WHERE started_at < now() - make_interval(days => $1)",
                           int(keep_days))


__all__ = ["DDL", "log_finish", "log_start", "prune_logs", "sync_logs", "NotEncryptedError", "claim_write", "counts", "create_write", "delete_conn", "delete_provider",
           "encryption_ready", "ensure", "finish_write", "fingerprint", "forget_user", "get", "get_write", "link_companies",
           "linked_customer", "load_all_public", "load_conn", "prepare", "public_view", "recent_writes", "save_conn",
           "search", "update_public", "update_secrets", "upsert_records"]
