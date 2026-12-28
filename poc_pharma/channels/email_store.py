"""邮件通道·存储：表 email_messages（迁移 0038 + schema.sql + 这里 ddl_guard 自愈三保险）。

来信的发件人 / 主题 / 正文 / 起草稿一律经 field_crypto 加密存（`*_enc`）；**没配加密密钥整个邮件通道不运行**（客户来信是个人信息）。
附件只存名字 / 类型 / 大小。默认留 90 天（`EMAIL_KEEP_DAYS`）到期整行删。去重：同一邮箱同一 UIDVALIDITY 同一 UID 只存一次。
单元测试用内存后端（EMAIL_STORE=memory），生产走 Postgres。
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from typing import Any

DDL = """
CREATE TABLE IF NOT EXISTS email_messages (
    id              BIGSERIAL    PRIMARY KEY,
    enterprise_id   INTEGER,
    mailbox         VARCHAR(200) NOT NULL DEFAULT '',
    uidvalidity     BIGINT       NOT NULL DEFAULT 0,
    uid             BIGINT       NOT NULL,
    message_id      TEXT         NOT NULL DEFAULT '',
    in_reply_to     TEXT         NOT NULL DEFAULT '',
    refs            TEXT         NOT NULL DEFAULT '',
    from_enc        TEXT         NOT NULL DEFAULT '',
    from_hash       TEXT         NOT NULL DEFAULT '',
    subject_enc     TEXT         NOT NULL DEFAULT '',
    body_enc        TEXT         NOT NULL DEFAULT '',
    attachments     JSONB        NOT NULL DEFAULT '[]'::jsonb,
    received_at     TIMESTAMPTZ,
    auto_reason     TEXT         NOT NULL DEFAULT '',
    injection       TEXT         NOT NULL DEFAULT 'none',
    rule_action     TEXT         NOT NULL DEFAULT '',
    status          TEXT         NOT NULL DEFAULT 'new',
    draft_enc       TEXT         NOT NULL DEFAULT '',
    draft_by        TEXT         NOT NULL DEFAULT '',
    draft_at        TIMESTAMPTZ,
    approval_ticket BIGINT,
    sent_at         TIMESTAMPTZ,
    sent_by         BIGINT,
    note            TEXT         NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    expires_at      TIMESTAMPTZ  NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_email_messages_uid ON email_messages (mailbox, uidvalidity, uid);
CREATE INDEX IF NOT EXISTS idx_email_messages_ent ON email_messages (enterprise_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_email_messages_exp ON email_messages (expires_at);
"""

# 状态：new 刚收到 / drafted 已起草等确认 / skipped 不处理（自动信 / 自己发的 / 规则跳过）/ notify 只提醒不起草 /
# draft_failed 起草没成 / pending_approval 碰到风控词等审批 / sent 已发出 / send_failed 发送失败 / handled 已手动处理
STATUSES = ("new", "drafted", "skipped", "notify", "draft_failed", "pending_approval", "sent", "send_failed", "handled")
UPDATABLE = ("status", "draft_enc", "draft_by", "draft_at", "approval_ticket", "sent_at", "sent_by", "note",
             "injection", "rule_action")


def keep_days() -> int:
    try:
        return max(1, min(3650, int(os.getenv("EMAIL_KEEP_DAYS", "90"))))
    except ValueError:
        return 90


def seal(text: str) -> str:
    from poc_pharma.shared import field_crypto
    if not text or not field_crypto.encryption_on():
        return ""
    return field_crypto.encrypt(text)


def unseal(blob: str) -> str:
    from poc_pharma.shared import field_crypto
    if not blob or not blob.startswith("enc:"):
        return ""
    out = field_crypto.decrypt(blob)
    return "" if out.startswith("（此消息") else out


def addr_hash(addr: str) -> str:
    return hashlib.sha256((addr or "").strip().lower().encode()).hexdigest()[:16]


def _ts(v: Any) -> float | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(v.timestamp())
    except AttributeError:
        return None


class _Mem:
    def __init__(self) -> None:
        self.rows: dict[int, dict[str, Any]] = {}
        self.seq = 0

    async def insert(self, row: dict[str, Any]) -> int | None:
        for r in self.rows.values():
            if (r["mailbox"], r["uidvalidity"], r["uid"]) == (row["mailbox"], row["uidvalidity"], row["uid"]):
                return None
        self.seq += 1
        self.rows[self.seq] = {**row, "id": self.seq, "created_at": time.time()}
        return self.seq

    async def get(self, eid: Any, mid: int) -> dict[str, Any] | None:
        r = self.rows.get(int(mid))
        return dict(r) if r and r.get("enterprise_id") == eid else None

    async def list(self, eid: Any, status: str, limit: int) -> list[dict[str, Any]]:
        out = [dict(r) for r in self.rows.values() if r.get("enterprise_id") == eid and (not status or r["status"] == status)]
        return sorted(out, key=lambda r: -r["id"])[:limit]

    async def update(self, eid: Any, mid: int, fields: dict[str, Any], *, expect: str | None = None) -> bool:
        r = self.rows.get(int(mid))
        if not r or r.get("enterprise_id") != eid or (expect is not None and r["status"] != expect):
            return False
        r.update(fields)
        return True

    async def max_uid(self, mailbox: str, validity: int) -> int | None:
        uids = [r["uid"] for r in self.rows.values() if r["mailbox"] == mailbox and r["uidvalidity"] == validity]
        return max(uids) if uids else None

    async def purge(self) -> int:
        now = time.time()
        dead = [k for k, r in self.rows.items() if (r.get("expires_at") or now + 1) < now]
        for k in dead:
            self.rows.pop(k, None)
        return len(dead)


class _Pg:
    _ready = False

    async def _ensure(self, conn: Any) -> None:
        if not _Pg._ready:
            from poc_pharma.shared import ddl_guard
            await ddl_guard.run(conn, DDL, label="邮件")
            _Pg._ready = True

    def _conn(self) -> Any:
        from poc_pharma.db import db_client
        return db_client.get_connection()

    async def insert(self, row: dict[str, Any]) -> int | None:
        async with self._conn() as conn:
            await self._ensure(conn)
            return await conn.fetchval(
                "INSERT INTO email_messages (enterprise_id, mailbox, uidvalidity, uid, message_id, in_reply_to, refs, "
                "from_enc, from_hash, subject_enc, body_enc, attachments, received_at, auto_reason, injection, "
                "rule_action, status, expires_at) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12::jsonb,"
                "to_timestamp($13),$14,$15,$16,$17,to_timestamp($18)) "
                "ON CONFLICT (mailbox, uidvalidity, uid) DO NOTHING RETURNING id",
                row["enterprise_id"], row["mailbox"], row["uidvalidity"], row["uid"], row["message_id"],
                row["in_reply_to"], row["refs"], row["from_enc"], row["from_hash"], row["subject_enc"],
                row["body_enc"], json.dumps(row["attachments"], ensure_ascii=False), row["received_at"],
                row["auto_reason"], row["injection"], row["rule_action"], row["status"], row["expires_at"])

    async def get(self, eid: Any, mid: int) -> dict[str, Any] | None:
        async with self._conn() as conn:
            await self._ensure(conn)
            r = await conn.fetchrow("SELECT * FROM email_messages WHERE id=$1 AND enterprise_id IS NOT DISTINCT FROM $2",
                                    int(mid), eid)
        return dict(r) if r else None

    async def list(self, eid: Any, status: str, limit: int) -> list[dict[str, Any]]:
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "SELECT * FROM email_messages WHERE enterprise_id IS NOT DISTINCT FROM $1 "
                "AND ($2 = '' OR status = $2) AND expires_at > now() ORDER BY id DESC LIMIT $3", eid, status, limit)
        return [dict(r) for r in rows]

    async def update(self, eid: Any, mid: int, fields: dict[str, Any], *, expect: str | None = None) -> bool:
        cols = [c for c in fields if c in UPDATABLE]
        if not cols:
            return False
        sets = ", ".join(f"{c}=to_timestamp(${i + 3})" if c in ("draft_at", "sent_at") else f"{c}=${i + 3}"
                         for i, c in enumerate(cols))
        args = [int(mid), eid, *[fields[c] for c in cols]]
        cond = ""
        if expect is not None:
            args.append(expect)
            cond = f" AND status=${len(args)}"
        async with self._conn() as conn:
            await self._ensure(conn)
            res = await conn.execute(
                f"UPDATE email_messages SET {sets} WHERE id=$1 AND enterprise_id IS NOT DISTINCT FROM $2{cond}",  # nosec B608 - 列名白名单
                *args)
        return str(res).endswith(" 1")

    async def max_uid(self, mailbox: str, validity: int) -> int | None:
        async with self._conn() as conn:
            await self._ensure(conn)
            v = await conn.fetchval("SELECT max(uid) FROM email_messages WHERE mailbox=$1 AND uidvalidity=$2",
                                    mailbox, validity)
        return int(v) if v is not None else None

    async def purge(self) -> int:
        async with self._conn() as conn:
            await self._ensure(conn)
            res = await conn.execute("DELETE FROM email_messages WHERE expires_at < now()")
        tail = str(res).rsplit(" ", 1)[-1]
        return int(tail) if tail.isdigit() else 0


_MEM = _Mem()


def backend() -> Any:
    return _MEM if os.getenv("EMAIL_STORE", "") == "memory" else _Pg()


def view(r: dict[str, Any], *, full: bool = False) -> dict[str, Any]:
    """给界面的样子：列表只给打码发件人 + 主题；详情（full）才解密正文与草稿。"""
    sender = unseal(str(r.get("from_enc") or ""))
    name, _, addr = sender.partition("\n")
    out: dict[str, Any] = {
        "id": int(r["id"]), "status": str(r.get("status") or ""), "from_name": name[:120],
        "from_addr": addr if full else mask_addr(addr), "subject": unseal(str(r.get("subject_enc") or ""))[:500],
        "received_at": _ts(r.get("received_at")), "auto_reason": str(r.get("auto_reason") or ""),
        "injection": str(r.get("injection") or "none"), "rule_action": str(r.get("rule_action") or ""),
        "approval_ticket": r.get("approval_ticket"), "sent_at": _ts(r.get("sent_at")),
        "has_draft": bool(r.get("draft_enc")), "note": str(r.get("note") or ""),
    }
    att = r.get("attachments")
    if isinstance(att, str):
        try:
            att = json.loads(att)
        except ValueError:
            att = []
    out["attachments"] = att if isinstance(att, list) else []
    if full:
        out["body"] = unseal(str(r.get("body_enc") or ""))
        out["draft"] = unseal(str(r.get("draft_enc") or ""))
    return out


def mask_addr(addr: str) -> str:
    a = (addr or "").strip()
    if "@" not in a:
        return "•••"
    user, _, dom = a.partition("@")
    return f"{user[:2]}•••@{dom}"
