"""对话中枢「服务器替你追加的一轮」——批准后自动续办的结果回到原会话里（英文客户批）。

起因（中央实测）：老板批准后自动续办，同事那一轮的回复只进了服务端对话记录（hub_transcript·给同事做上下文）和通知中心；
网页 / 桌面的对话中枢会话是前端存的（本机 + 云同步 chat-sync），原会话里看不到这一轮，刷新也没有。

做法（复用现有云同步，不另起推送）：
- 续办办成了（approval_gate._hub_note_resume 里调 `add_resume`）→ 给发起人本人记一条「待并入」：会话号 + 一条前端消息
  （同事回复原文过价格红线文本侧 + 附件按引用 + 「审批单 #N 批准后自动续办」标记）；附件先加密存进 upload_vault（origin=output·
  与对话中枢同事生成的文件同一套·只本人能取），消息里只留引用；
- 前端拉云同步（GET /api/dashboard/chat-sync·挂载时 + 收到新通知时 + 窗口回到前台时）顺带拿到这些条目，按条目编号并进
  对应会话（编号已在 → 跳过·重复拉不会重复）；并进去之后照常推回云端；
- **只给会话本人**（按 dash:{企业}:{账号}:{会话} 里的企业 + 账号存、按登录会话取）；**删过的会话不复活**——服务器记着删过
  （hub_transcript.deleted_convs）的不记、不给；前端墓碑在的也不并；前端推墓碑时这里连带删；删账户连带删；
- 条目保留 30 天（期间别的设备拉到也能并上）；每人最多 50 条。
- **加密存**：消息正文整条用 field_crypto（CONVO_ENC_KEY·与 hub_transcript 同一把）加密后入库，取的时候解开；**没钥匙
  / 钥匙不对 → 不记**（照 upload_vault「没钥匙就不存」那一边·不像 hub_transcript 那样退化成明文）——续办结果照旧只在通
  知与服务端对话记录里，与改前一样；换了钥匙解不开的条目当没有（不给前端占位话术）。

应急总闸 `CHAT_RESUME_INBOX=0`：不记、不给（与改前一样：续办结果只在通知与服务端对话记录里）。
价格红线正交：只搬运同事已过出口过滤的回复（这里再过一遍 rx_scrub 文本侧）与已生成的文件，不碰价格逻辑。
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any

HUB_RE = re.compile(r"^dash:(\d{1,18}):(\d{1,18}):([A-Za-z0-9]{1,32})$")
KEEP_DAYS = 30
PER_USER_MAX = 50
TEXT_MAX = 20000
MID_RE = re.compile(r"^[A-Za-z0-9:_-]{1,64}$")
# 服务名 → 前端头像 key（与 dashboard_api._AGENT_FRONT 同一张表的键·这里只要 key）
_FRONT = {"orchestrator": "nova", "nova": "nova", "": "nova", "sales": "aria", "client": "iris", "cockpit": "atlas",
          "concierge": "anan", "secretary": "mi"}

_DDL = (
    "CREATE TABLE IF NOT EXISTS chat_sync_inbox ("
    " id BIGSERIAL PRIMARY KEY, enterprise_id BIGINT NOT NULL, user_id BIGINT NOT NULL, conv_id TEXT NOT NULL,"
    " mid TEXT NOT NULL, msg TEXT NOT NULL, created_ms BIGINT NOT NULL, UNIQUE (user_id, mid))",
    "CREATE INDEX IF NOT EXISTS idx_chat_sync_inbox_user ON chat_sync_inbox (user_id, created_ms)",
)


def enabled() -> bool:
    return os.getenv("CHAT_RESUME_INBOX", "1").strip().lower() not in ("0", "off", "false", "no")


def parse(chat_id: Any) -> tuple[int, int, str] | None:
    """对话中枢个人会话 dash:{企业}:{账号}:{会话} → (企业, 账号, 会话)；老界面混在一起的 main / 别的形状 → None。"""
    m = HUB_RE.match(str(chat_id or ""))
    if not m or m.group(3) == "main":
        return None
    return int(m.group(1)), int(m.group(2)), m.group(3)


def _now_ms() -> int:
    return int(time.time() * 1000)


_ENC_HEAD = "enc:"
_warned_no_key = False


def _key_ok() -> bool:
    """配了合法的加密钥匙没有（没有 → 提醒一次）。"""
    global _warned_no_key
    from poc_pharma.shared import field_crypto
    if field_crypto.encryption_on():
        return True
    if not _warned_no_key:
        _warned_no_key = True
        print("[chat_inbox] 没配加密钥匙（CONVO_ENC_KEY）——批准后续办的结果不放进原会话（只在通知里·与原来一样）")
    return False


def _seal(msg: dict[str, Any]) -> str | None:
    """消息 → 加密串（enc: 开头）；没钥匙 / 钥匙不对 → None（调用方不记）。"""
    if not _key_ok():
        return None
    from poc_pharma.shared import field_crypto
    blob = field_crypto.encrypt(json.dumps(msg, ensure_ascii=False))
    return blob if blob.startswith(_ENC_HEAD) else None


def _open(blob: Any) -> dict[str, Any] | None:
    """加密串 → 消息；不是加密串 / 没钥匙 / 解不开 / 不是对象 → None（这一条当没有）。"""
    from poc_pharma.shared import field_crypto
    b = str(blob or "")
    if not b.startswith(_ENC_HEAD) or not field_crypto.encryption_on():
        return None
    try:
        msg = json.loads(field_crypto.decrypt(b))
    except (TypeError, ValueError):
        return None
    return msg if isinstance(msg, dict) else None


# ── 存储后端（Postgres；单测换 MemBackend）──────────────────────────────────────────────
class _PgBackend:
    _ddl_done = False

    @staticmethod
    def _conn() -> Any:
        from poc_pharma.db import db_client
        return db_client.get_connection()

    async def _ensure(self, conn: Any) -> None:
        if _PgBackend._ddl_done:
            return
        from poc_pharma.shared import ddl_guard
        await ddl_guard.run(conn, _DDL, label="对话待并入")
        _PgBackend._ddl_done = True

    async def add(self, eid: int, uid: int, conv: str, mid: str, msg: str, at: int) -> bool:
        async with self._conn() as conn:
            await self._ensure(conn)
            await conn.execute("DELETE FROM chat_sync_inbox WHERE user_id=$1 AND created_ms < $2",
                               uid, at - KEEP_DAYS * 86400_000)
            v = await conn.fetchval(
                "INSERT INTO chat_sync_inbox(enterprise_id, user_id, conv_id, mid, msg, created_ms) "
                "VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT (user_id, mid) DO NOTHING RETURNING id",
                eid, uid, conv, mid, msg, at)
            await conn.execute(
                "DELETE FROM chat_sync_inbox WHERE user_id=$1 AND id NOT IN "
                "(SELECT id FROM chat_sync_inbox WHERE user_id=$1 ORDER BY created_ms DESC, id DESC LIMIT $2)",
                uid, PER_USER_MAX)
        return v is not None

    async def items(self, eid: int, uid: int, since: int) -> list[dict[str, Any]]:
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "SELECT conv_id, mid, msg, created_ms FROM chat_sync_inbox WHERE enterprise_id=$1 AND user_id=$2 "
                "AND created_ms >= $3 ORDER BY created_ms, id LIMIT $4", eid, uid, since, PER_USER_MAX)
        return [dict(r) for r in rows or []]

    async def forget_convs(self, eid: int, uid: int, items: list[tuple[str, float]]) -> int:
        n = 0
        async with self._conn() as conn:
            await self._ensure(conn)
            for conv, ms in items:
                r = await conn.execute("DELETE FROM chat_sync_inbox WHERE enterprise_id=$1 AND user_id=$2 "
                                       "AND conv_id=$3 AND created_ms <= $4", eid, uid, conv, int(ms))
                n += _affected(r)
        return n

    async def forget_user(self, uid: int) -> int:
        async with self._conn() as conn:
            await self._ensure(conn)
            return _affected(await conn.execute("DELETE FROM chat_sync_inbox WHERE user_id=$1", uid))


def _affected(r: Any) -> int:
    try:
        return int(str(r).rsplit(" ", 1)[-1])
    except (TypeError, ValueError):
        return 0


class MemBackend:
    """单测用：内存里的同一套语义。"""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def add(self, eid: int, uid: int, conv: str, mid: str, msg: str, at: int) -> bool:
        self.rows = [r for r in self.rows if not (r["user_id"] == uid and r["created_ms"] < at - KEEP_DAYS * 86400_000)]
        if any(r["user_id"] == uid and r["mid"] == mid for r in self.rows):
            return False
        self.rows.append({"enterprise_id": eid, "user_id": uid, "conv_id": conv, "mid": mid, "msg": msg,
                          "created_ms": at})
        mine = sorted((r for r in self.rows if r["user_id"] == uid), key=lambda r: r["created_ms"], reverse=True)
        drop = {id(r) for r in mine[PER_USER_MAX:]}
        self.rows = [r for r in self.rows if id(r) not in drop]
        return True

    async def items(self, eid: int, uid: int, since: int) -> list[dict[str, Any]]:
        got = [dict(r) for r in self.rows if r["enterprise_id"] == eid and r["user_id"] == uid
               and r["created_ms"] >= since]
        return sorted(got, key=lambda r: r["created_ms"])[:PER_USER_MAX]

    async def forget_convs(self, eid: int, uid: int, items: list[tuple[str, float]]) -> int:
        before = len(self.rows)
        for conv, ms in items:
            self.rows = [r for r in self.rows if not (r["enterprise_id"] == eid and r["user_id"] == uid
                                                      and r["conv_id"] == conv and r["created_ms"] <= ms)]
        return before - len(self.rows)

    async def forget_user(self, uid: int) -> int:
        before = len(self.rows)
        self.rows = [r for r in self.rows if r["user_id"] != uid]
        return before - len(self.rows)


_backend: Any = _PgBackend()


def use_memory() -> MemBackend:
    global _backend
    mem = MemBackend()
    _backend = mem
    return mem


def use_postgres() -> None:
    global _backend
    _backend = _PgBackend()


# ── 写：续办办成了 → 记一条 ─────────────────────────────────────────────────────────────
async def _store_atts(eid: int, uid: int, conv: str, atts: list[Any]) -> list[dict[str, Any]]:
    """附件（同事回包里的 base64）→ 加密存一份、只留引用（与对话中枢 _keep_outputs 同一套·存不下的不进对话）。"""
    out: list[dict[str, Any]] = []
    if not atts:
        return out
    import base64

    from poc_pharma.shared import upload_vault
    who = {"enterprise_id": eid, "user_id": uid}
    for a in atts[:12]:
        if not isinstance(a, dict) or not a.get("b64") or a.get("too_large"):
            continue
        try:
            raw = base64.b64decode(str(a["b64"]), validate=True)
        except (ValueError, TypeError):
            continue
        ref = await upload_vault.store_output(who, str(a.get("name") or "文件"), str(a.get("mime") or ""), raw, conv)
        if ref:
            out.append({"name": ref["name"], "mime": ref["mime"], "size": ref["size"], "ref": ref})
    return out


async def add_resume(row: dict[str, Any], out: dict[str, Any]) -> bool:
    """批准后自动续办办成了（out.resumed 且有回复）→ 给发起人本人在原会话记一条「待并入」。返回记没记。永不抛。"""
    try:
        if not enabled() or not out.get("resumed"):
            return False
        reply = str(out.get("reply") or "").strip()
        p = parse(row.get("chat_id"))
        t = int(row.get("ticket_id") or 0)
        if not reply or p is None or not t:
            return False
        eid, uid, conv = p
        if not _key_ok():   # 没钥匙不记（文件同样存不下）——见模块说明
            return False
        try:   # 服务器记着这个会话删过 → 不记（删掉的对话不复活）；读不出删除记录 → 也不记（宁可只在通知里看到）
            from poc_pharma.shared import hub_transcript
            if conv in await hub_transcript.deleted_convs(eid, uid):
                return False
        except Exception:  # noqa: BLE001
            return False
        try:
            from poc_pharma.shared.rx_scrub import scrub_text
            reply = await scrub_text(reply)
        except Exception:  # noqa: BLE001
            pass
        atts = await _store_atts(eid, uid, conv, list(out.get("attachments") or []))
        agent = str(row.get("agent") or "")
        msg: dict[str, Any] = {"role": "ai", "agent": _FRONT.get(agent, "nova"), "text": reply[:TEXT_MAX],
                               "resume": {"t": t}}
        if atts:
            msg["atts"] = atts
        mid = f"apv{t}"
        sealed = _seal(msg)
        if sealed is None:
            return False
        ok = bool(await _backend.add(eid, uid, conv, mid, sealed, _now_ms()))
        if ok:
            try:
                from poc_pharma.shared.observability import log_decision
                log_decision("chat_inbox_resume", ticket=t, user_id=uid, files=len(atts))
            except Exception:  # noqa: BLE001
                pass
        return ok
    except Exception as exc:  # noqa: BLE001 - 记不下只是原会话里看不到（通知与对话记录照旧）
        print(f"[chat_inbox] 续办结果没能放进原会话(忽略): {type(exc).__name__}")
        return False


# ── 读：云同步拉取时给本人 ──────────────────────────────────────────────────────────────
def _owner(user: dict[str, Any]) -> tuple[int, int] | None:
    if not isinstance(user, dict) or user.get("legacy") or str(user.get("role") or "") == "vendor":
        return None
    try:
        eid, uid = user.get("enterprise_id"), user.get("user_id")
        return (int(eid), int(uid)) if eid is not None and uid is not None else None
    except (TypeError, ValueError):
        return None


async def pull(user: dict[str, Any]) -> list[dict[str, Any]]:
    """本人这 30 天里待并入的条目 [{id, conv, ts, msg}]（删过的会话不给·解不开的不给）。关着 / 认不出人 / 读不出 → []。永不抛。"""
    try:
        if not enabled():
            return []
        who = _owner(user)
        if who is None:
            return []
        eid, uid = who
        rows = await _backend.items(eid, uid, _now_ms() - KEEP_DAYS * 86400_000)
        if not rows:
            return []
        from poc_pharma.shared import hub_transcript
        gone = await hub_transcript.deleted_convs(eid, uid)   # 读不出 → 抛 → 这次一条都不给（宁可晚到，不复活删掉的会话）
        out: list[dict[str, Any]] = []
        for r in rows:
            if r["conv_id"] in gone or not MID_RE.match(str(r["mid"])):
                continue
            msg = _open(r["msg"])
            if msg is not None:
                out.append({"id": str(r["mid"]), "conv": str(r["conv_id"]), "ts": int(r["created_ms"]), "msg": msg})
        return out
    except Exception:  # noqa: BLE001
        return []


# ── 删 ────────────────────────────────────────────────────────────────────────────────
async def forget_convs(eid: Any, uid: Any, dels: Any) -> int:
    """前端推上来的删除墓碑 {会话号: 删除毫秒}（已按服务器时刻校正）→ 删本人这些会话里删除时刻之前的条目。删失败 → -1。永不抛。"""
    try:
        if eid is None or uid is None or not isinstance(dels, dict):
            return 0
        items: list[tuple[str, float]] = []
        for k, ms in dels.items():
            conv = re.sub(r"[^A-Za-z0-9]", "", str(k or ""))[:32]
            try:
                v = float(ms)
            except (TypeError, ValueError):
                continue
            if conv and 0 < v < 1e15:
                items.append((conv, v))
        return int(await _backend.forget_convs(int(eid), int(uid), items)) if items else 0
    except Exception:  # noqa: BLE001
        return -1


async def forget_user(user_id: int) -> int:
    """删除账户：这个人的全部待并入条目。永不抛。"""
    try:
        return int(await _backend.forget_user(int(user_id)))
    except Exception:  # noqa: BLE001
        return 0


__all__ = ["KEEP_DAYS", "MemBackend", "PER_USER_MAX", "add_resume", "enabled", "forget_convs", "forget_user", "parse",
           "pull", "use_memory", "use_postgres"]
