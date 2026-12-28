"""单据识别记录：待确认 → 人确认 → 入台账。

一行 = 一份识别过的单据。识别结果先落成「待确认」（pending）；**标黄（check）的字段必须由人逐个确认或改过、必填项必须补齐**，
才能确认（confirmed）——这是硬校验，不靠界面；确认后写进本地记录 + 飞书对应的台账（发票台账 / 送货单台账…·按名找不到自动建）——写飞书台账只给有
「经营数据与报表」那一档能力的人（ledger_allowed·其他人只本地确认）。
放弃（discarded）= 清掉识别内容与预览图，只留一行空壳（谁、什么时候、什么类型）。

隐私：识别内容（含来源文件名、电话、地址、税号）与预览图都经 field_crypto 加密后落库（没配 CONVO_ENC_KEY 时按该模块口径
带标记明文存并告警）；确认 / 放弃时删掉预览图；待确认超过 30 天自动放弃。只有本人和老板 / 经理看得到。
价格红线：受管制品类的金额在识别那一步已经换成「【依规不显示】」（doc_fields.guard），这里确认时也不许改回去、不进台账。

迁移 0043 / schema.sql / 本模块自愈三保险同一份 DDL（ddl_guard 排队逐句执行）。
"""
from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from typing import Any

from poc_pharma.shared import doc_types as dt

MIGRATION = "0043_doc_records.sql"
PENDING_DAYS = 30
MANAGERS = frozenset({"boss", "manager"})

DDL = """CREATE TABLE IF NOT EXISTS doc_records (
    id            BIGSERIAL    PRIMARY KEY,
    enterprise_id BIGINT,
    user_id       BIGINT       NOT NULL,
    doc_type      VARCHAR(32)  NOT NULL,
    status        VARCHAR(16)  NOT NULL DEFAULT 'pending',
    payload_enc   TEXT         NOT NULL DEFAULT '',
    preview_enc   TEXT         NOT NULL DEFAULT '',
    engine        VARCHAR(16)  NOT NULL DEFAULT '',
    n_check       INTEGER      NOT NULL DEFAULT 0,
    ledger        VARCHAR(16)  NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    decided_at    TIMESTAMPTZ,
    decided_by    BIGINT
);
CREATE INDEX IF NOT EXISTS idx_doc_records_ent_status ON doc_records(enterprise_id, status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_doc_records_user ON doc_records(user_id, created_at DESC);"""


class RecordError(Exception):
    """业务错误（人话）：调用方转 4xx。"""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message, self.status = message, status


# ── 存储后端（真库 / 测试替身同一套接口）────────────────────────────────────────
class _PgBackend:
    _ready = False

    async def _ensure(self, conn: Any) -> None:
        if _PgBackend._ready:
            return
        from poc_pharma.shared import ddl_guard
        await ddl_guard.run(conn, DDL, label="单据识别记录")
        _PgBackend._ready = True

    async def insert(self, row: dict[str, Any]) -> int:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            await self._ensure(conn)
            return int(await conn.fetchval(
                "INSERT INTO doc_records (enterprise_id, user_id, doc_type, status, payload_enc, preview_enc, engine, "
                "n_check) VALUES ($1,$2,$3,'pending',$4,$5,$6,$7) RETURNING id",
                row["enterprise_id"], row["user_id"], row["doc_type"], row["payload_enc"], row["preview_enc"],
                row["engine"], row["n_check"]))

    async def get(self, rid: int) -> dict[str, Any] | None:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            await self._ensure(conn)
            r = await conn.fetchrow("SELECT * FROM doc_records WHERE id=$1", rid)
        return dict(r) if r else None

    async def list(self, eid: Any, uid: int | None, status: str, limit: int) -> list[dict[str, Any]]:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "SELECT id, enterprise_id, user_id, doc_type, status, payload_enc, engine, n_check, ledger, created_at, "
                "decided_at FROM doc_records WHERE enterprise_id IS NOT DISTINCT FROM $1 AND ($2::bigint IS NULL OR "
                "user_id=$2) AND ($3 = '' OR status=$3) ORDER BY created_at DESC LIMIT $4", eid, uid, status, limit)
        return [dict(r) for r in rows]

    async def decide(self, rid: int, status: str, *, payload_enc: str, by: int, n_check: int) -> bool:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            await self._ensure(conn)
            r = await conn.fetchval(
                "UPDATE doc_records SET status=$2, payload_enc=$3, preview_enc='', decided_at=NOW(), decided_by=$4, "
                "n_check=$5 WHERE id=$1 AND status='pending' RETURNING id", rid, status, payload_enc, by, n_check)
        return r is not None

    async def set_ledger(self, rid: int, ledger: str) -> None:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            await conn.execute("UPDATE doc_records SET ledger=$2 WHERE id=$1", rid, ledger)

    async def expire(self, before: datetime) -> int:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            await self._ensure(conn)
            n = await conn.fetchval(
                "WITH x AS (UPDATE doc_records SET status='discarded', payload_enc='', preview_enc='', decided_at=NOW() "
                "WHERE status='pending' AND created_at < $1 RETURNING 1) SELECT count(*) FROM x", before)
        return int(n or 0)

    async def forget_user(self, uid: int) -> int:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            await self._ensure(conn)
            n = await conn.fetchval("WITH x AS (DELETE FROM doc_records WHERE user_id=$1 RETURNING 1) "
                                    "SELECT count(*) FROM x", uid)
        return int(n or 0)


_backend: Any = _PgBackend()


def set_backend(b: Any) -> None:
    global _backend
    _backend = b


# ── 加密 ──────────────────────────────────────────────────────────────────────
def _enc(obj: Any) -> str:
    from poc_pharma.shared import field_crypto
    return field_crypto.encrypt(json.dumps(obj, ensure_ascii=False))


def _dec(blob: str) -> Any:
    if not blob:
        return None
    try:
        from poc_pharma.shared import field_crypto
        return json.loads(field_crypto.decrypt(blob))
    except Exception:  # noqa: BLE001 换过钥匙 / 坏数据 → 当读不出
        return None


# ── 权限 ──────────────────────────────────────────────────────────────────────
def _uid(user: dict[str, Any]) -> int:
    return int(user.get("user_id") or 0)


def can_see(user: dict[str, Any], row: dict[str, Any]) -> bool:
    if row.get("enterprise_id") != user.get("enterprise_id"):
        return False
    return _uid(user) == int(row.get("user_id") or -1) or user.get("role") in MANAGERS


def _iso(v: Any) -> str:
    return v.isoformat() if isinstance(v, datetime) else ""


def _view(row: dict[str, Any], *, full: bool) -> dict[str, Any]:
    p = _dec(str(row.get("payload_enc") or "")) or {}
    t = dt.DOC_TYPES.get(str(row.get("doc_type") or ""), {})
    out: dict[str, Any] = {"id": int(row["id"]), "doc_type": row.get("doc_type"), "label": t.get("label", ""),
                           "status": row.get("status"), "engine": row.get("engine") or "",
                           "check": int(row.get("n_check") or 0), "ledger": row.get("ledger") or "",
                           "source": str(p.get("source") or ""), "created_at": _iso(row.get("created_at")),
                           "decided_at": _iso(row.get("decided_at")), "mine_user_id": int(row.get("user_id") or 0),
                           "readable": bool(p) or row.get("status") == "discarded"}
    if full:
        out.update(result=p.get("result") or {}, notes=list(p.get("notes") or []))
        pv = str(row.get("preview_enc") or "")
        if pv:
            try:
                from poc_pharma.shared import field_crypto
                out["preview_png_b64"] = field_crypto.decrypt(pv)
            except Exception:  # noqa: BLE001
                out["preview_png_b64"] = ""
    return out


# ── 读写 ──────────────────────────────────────────────────────────────────────
async def create(user: dict[str, Any], doc_type: str, *, source: str, result: dict[str, Any], engine: str,
                 notes: list[str], preview_png: bytes = b"") -> int:
    from poc_pharma.shared import field_crypto
    pv = field_crypto.encrypt(base64.b64encode(preview_png).decode("ascii")) if preview_png else ""
    return await _backend.insert({
        "enterprise_id": user.get("enterprise_id"), "user_id": _uid(user), "doc_type": doc_type,
        "payload_enc": _enc({"source": source[:300], "result": result, "notes": notes[:20]}),
        "preview_enc": pv, "engine": engine[:16], "n_check": int(result.get("check") or 0)})


async def sweep() -> int:
    try:
        return await _backend.expire(datetime.now(UTC) - timedelta(days=PENDING_DAYS))
    except Exception:  # noqa: BLE001
        return 0


async def list_for(user: dict[str, Any], status: str = "", limit: int = 50) -> list[dict[str, Any]]:
    await sweep()
    uid = None if user.get("role") in MANAGERS else _uid(user)
    st = status if status in ("pending", "confirmed", "discarded") else ""
    rows = await _backend.list(user.get("enterprise_id"), uid, st, max(1, min(int(limit), 200)))
    return [_view(r, full=False) for r in rows]


async def get(user: dict[str, Any], rid: int) -> dict[str, Any]:
    row = await _backend.get(int(rid))
    if not row or not can_see(user, row):
        raise RecordError("这份单据不存在或已被删除", 404)
    return _view(row, full=True)


def _apply(result: dict[str, Any], edits: dict[str, Any], confirmed: list[str],
           items: list[list[str]] | None) -> dict[str, Any]:
    """把人的改动与确认合进识别结果；还有没处理的标黄 / 缺必填 → RecordError（逐个说清楚）。"""
    from poc_pharma.shared import doc_fields as df
    ok_keys = set(confirmed or [])
    problems: list[str] = []
    for f in result.get("fields") or []:
        key = f["key"]
        if f.get("masked"):
            continue                                        # 受管制品类的金额：不许改回去
        if key in edits:
            nv = str(edits.get(key) or "").strip()[:500]
            if nv != (f.get("value") or ""):
                f["value"], f["edited"] = nv, True
                good, why = df.check_value(f["kind"], nv) if nv else (True, "")
                f["status"] = df.ST_MISSING if not nv else (df.ST_OK if good or key in ok_keys else df.ST_CHECK)
                f["why"] = "" if f["status"] != df.ST_CHECK else why
        if f["status"] == df.ST_CHECK:
            if key in ok_keys:
                f["status"], f["why"], f["confirmed"] = df.ST_OK, "", True
            else:
                problems.append(f"「{f['label']}」还标着黄（{f.get('why') or '请核对'}），请核对后勾选确认或改正")
        if f["status"] == df.ST_MISSING and f.get("required"):
            problems.append(f"「{f['label']}」是必填项，请补上")
    if items is not None:
        rows = result.get("items") or []
        for i, row in enumerate(rows):
            new = items[i] if i < len(items) else None
            for j, c in enumerate(row.get("cells") or []):
                if c.get("masked"):
                    continue
                if new is not None and j < len(new):
                    nv = str(new[j] or "").strip()[:500]
                    if nv != (c.get("value") or ""):
                        c["value"], c["edited"] = nv, True
                c["status"], c["why"] = df.ST_OK, ""          # 明细行由人整行看过（保存即确认）
    else:
        for row in result.get("items") or []:
            for c in row.get("cells") or []:
                if c.get("status") == df.ST_CHECK:
                    problems.append(f"明细里「{c['label']}」还有标黄的格子，请核对后保存")
                    break
    if problems:
        raise RecordError("；".join(dict.fromkeys(problems))[:800], 409)
    result["check"] = 0
    return result


async def confirm(user: dict[str, Any], rid: int, *, edits: dict[str, Any] | None = None,
                  confirmed: list[str] | None = None, items: list[list[str]] | None = None) -> dict[str, Any]:
    row = await _backend.get(int(rid))
    if not row or not can_see(user, row):
        raise RecordError("这份单据不存在或已被删除", 404)
    if row.get("status") != "pending":
        raise RecordError("这份单据已经处理过了", 409)
    p = _dec(str(row.get("payload_enc") or ""))
    if not p:
        raise RecordError("识别内容读不出来了（服务器换过加密钥匙），请重新识别这份单据", 409)
    result = _apply(p.get("result") or {}, dict(edits or {}), list(confirmed or []), items)
    await _reguard(result, p)
    p["result"] = result
    p["confirmed_by"] = str(user.get("name") or user.get("account") or "")
    if not await _backend.decide(int(rid), "confirmed", payload_enc=_enc(p), by=_uid(user), n_check=0):
        raise RecordError("这份单据刚被处理过了，请刷新", 409)
    # 写公司飞书台账按能力判（与「同步订单台账」同一档）；不够 → 只在本地确认，不写飞书、不自动建表
    ledger = await write_ledger(user, str(row["doc_type"]), p) if ledger_allowed(user) else "no_perm"
    try:
        await _backend.set_ledger(int(rid), ledger)
    except Exception:  # noqa: BLE001
        pass
    _audit("doc_record_confirmed", user, rid=int(rid), doc_type=row["doc_type"], ledger=ledger)
    return {"ok": True, "id": int(rid), "ledger": ledger, "message": LEDGER_MSG.get(ledger, "")}


NOTE_RX = "单据里有受管制品类，金额依规不显示、不进台账。"


def _maskable(result: dict[str, Any]) -> bool:
    """还有没有会被价格红线隐藏的东西：金额类字段 / 明细金额有值，或文字栏里有价格写法。"""
    from poc_pharma.shared import doc_fields as df
    pat = df._price_pat()
    for f in result.get("fields") or []:
        v = str(f.get("value") or "")
        if v and v != df.PLACEHOLDER and (f.get("kind") in dt.AMOUNT_KINDS or pat.search(v)):
            return True
    for r in result.get("items") or []:
        for c in r.get("cells") or []:
            v = str(c.get("value") or "")
            if v and v != df.PLACEHOLDER and (c.get("kind") == "amount" or pat.search(v)):
                return True
    return False


async def _reguard(result: dict[str, Any], p: dict[str, Any]) -> None:
    """确认（含人改过 / 补的明细）后、写台账之前，按**此刻**的宽名单再跑一遍价格红线。原来合并改动后直接写台账——识别之后才登
    记成受管制的品、人在明细里补的受管制品名，金额照样进全公司可见的飞书台账。名单读不到且还有会被隐藏的金额 → 不确认
    （503 + 人话·记录保持待确认·人稍后再点就行），绝不放行。"""
    from poc_pharma.shared import doc_fields as df
    names = await df.restricted_names()
    if names is None:
        if _maskable(result) and not result.get("rx_hit"):
            raise RecordError("暂时核对不了受管制品名单，这份单据先没有入台账，请稍后再确认。", 503)
        names = set()   # 已命中过（金额早已隐藏）/ 没有可隐藏的 → 照常按「已命中」口径再抹一遍
    if df.guard(result, names, extra=(str(p.get("source") or ""),)):
        notes = list(p.get("notes") or [])
        if NOTE_RX not in notes:
            p["notes"] = (notes + [NOTE_RX])[:20]


async def discard(user: dict[str, Any], rid: int) -> dict[str, Any]:
    row = await _backend.get(int(rid))
    if not row or not can_see(user, row):
        raise RecordError("这份单据不存在或已被删除", 404)
    if row.get("status") != "pending":
        raise RecordError("这份单据已经处理过了", 409)
    if not await _backend.decide(int(rid), "discarded", payload_enc="", by=_uid(user), n_check=0):
        raise RecordError("这份单据刚被处理过了，请刷新", 409)
    _audit("doc_record_discarded", user, rid=int(rid), doc_type=row["doc_type"])
    return {"ok": True, "id": int(rid)}


async def forget_user(user_id: int) -> int:
    """删账户连带删本人的单据识别记录。"""
    try:
        return await _backend.forget_user(int(user_id))
    except Exception:  # noqa: BLE001
        return 0


def _audit(event: str, user: dict[str, Any], **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, eid=user.get("enterprise_id"), uid=user.get("user_id"), **fields)
    except Exception:  # noqa: BLE001
        pass


# ── 台账 ──────────────────────────────────────────────────────────────────────
LEDGER_MSG = {
    "written": "已确认，并记进了飞书台账。",
    "skipped": "已确认并保存在系统里；本企业没有接入飞书台账，这次没有写进飞书。",
    "failed": "已确认并保存在系统里；写飞书台账没成功，稍后可在飞书里手动补一行。",
    "no_perm": "已确认并保存在系统里；你的账号没有写公司飞书台账的权限，这次没有写进飞书。",
}
LEDGER_TOOL = "sync_order_ledger"


def ledger_allowed(user: dict[str, Any]) -> bool:
    """确认后能不能写进**全公司可见**的飞书台账（按名找不到还会自动建表）。

    原来不看角色——只读员工 / HR 确认一张单据就写进公司飞书台账。现在与「同步订单台账」同一档判（rbac.can_use·
    能力组「经营数据与报表」：出厂老板 + 经理；老板可按人 / 按角色开）。权限管控（FF_RBAC）关着 = 与原来一样都写。
    判不了 → 不写（只本地确认·宁严）。运行时绝不调任何通讯录接口（只看我们自己的角色表）。"""
    try:
        from poc_pharma.shared import operator_context, rbac
    except Exception:  # noqa: BLE001
        return False
    tok_w = operator_context.current_web_uid.set(str(user.get("user_id") or ""))
    tok_o = operator_context.current_operator.set(str(user.get("open_id") or ""))
    try:
        return bool(rbac.can_use(LEDGER_TOOL))
    except Exception:  # noqa: BLE001
        return False
    finally:
        operator_context.current_web_uid.reset(tok_w)
        operator_context.current_operator.reset(tok_o)


def ledger_record(doc_type: str, p: dict[str, Any]) -> dict[str, Any]:
    """确认后的单据 → 一行台账（列名 = 字段中文名）。受管制品类的金额（【依规不显示】）一律不写。"""
    from poc_pharma.shared import doc_fields as df
    t = dt.DOC_TYPES[doc_type]
    res = p.get("result") or {}
    rec: dict[str, Any] = {"单据类型": t["label"], "来源文件": str(p.get("source") or "")[:200],
                           "确认人": str(p.get("confirmed_by") or "")}
    for f in res.get("fields") or []:
        v = str(f.get("value") or "")
        if v and v != df.PLACEHOLDER:
            rec[f["label"]] = v
    lines = []
    for r in res.get("items") or []:
        cells = [f"{c['label']}:{c['value']}" for c in r.get("cells") or []
                 if c.get("value") and c.get("value") != df.PLACEHOLDER]
        if cells:
            lines.append("，".join(cells))
    if lines:
        rec["明细"] = "\n".join(lines)[:5000]
    rec["确认时间"] = int(datetime.now(UTC).timestamp() * 1000)
    return rec


async def write_ledger(user: dict[str, Any], doc_type: str, p: dict[str, Any]) -> str:
    """写飞书台账 → written / skipped / failed。绝不抛（本地记录已经是确认态）。"""
    try:
        from poc_pharma.feishu import ledger_tables
        if not ledger_tables.write_allowed(user.get("enterprise_id")):
            return "skipped"
        slug = f"doc_{doc_type}"
        ledger_tables._NAMES.setdefault(slug, dt.DOC_TYPES[doc_type]["ledger"])
        from poc_pharma.feishu.client import FeishuClient
        ok = await ledger_tables.write_ledger(FeishuClient(), slug, [ledger_record(doc_type, p)])
        return "written" if ok else "skipped"
    except Exception as exc:  # noqa: BLE001
        print(f"[doc-records] 写飞书台账失败: {type(exc).__name__}")
        return "failed"
