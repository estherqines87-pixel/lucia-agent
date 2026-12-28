"""对话中枢·对话连续性。

起因：对话中枢（网页 / 桌面）原来每位同事各记各的（chat_memory·Redis·最近 12 轮·每条 2000 字·7 天不说话就忘）——换一位
同事接话看不到前情；7 天后整段忘；图片只在传的那一轮看得见；文件读出的文字被截到 2000 字。Claude 的做法：一个对话就是
一份完整记录，谁接话都看同一份；太长了自动压缩成前情摘要（auto-compact）。

做法（只对 `dash:{企业}:{账号}:{会话}` 这一种会话生效·其余渠道一律走原路、逐字节不变）：
- 记录：main 在 /ask 与 /ask-multi 每轮结束后写一行（hub_transcript·迁移 0027·用户原话 + 本轮文件读出的文字 +
  用户实际看到的最终回复·内容与文件名 field_crypto 加密），fire-and-forget、永不抛、不拖慢回复。
- 读取：chat_memory.get_history 对这类会话改为返回整段记录（不分同事、不过期）：前情摘要 + 最近若干轮，总字数预算默认
  300000 字（同事用的不是 1M 窗口的型号时读取端自动回 48000·见 reader_budget）；上线前的老对话从 conversation_store 按
  会话号补在前面。别的同事答的轮次在回复前加短标签（〔Atlas〕），main 展示与写记录前把回复开头这种标签剥掉（防模型模仿）。
- 压缩：摘要 + 还没被摘要覆盖的轮次写满预算（与读取端同口径·短窗口型号按 48000）→ main 写完本轮后后台一次压到预算的约
  八成（留两成余量·快模型·过 rx_scrub）；余量没用完之前一个字不动、读取窗口起点就是上次的覆盖线，前缀跨轮不变、历史缓
  存每轮只写增量（A·原来攒够 16000 字才折、平时读取窗口每轮往前滑）。
- 文件：读记录时组「本对话的文件」说明块（第几轮传的 / 内容在不在上文 / 原件保存到哪天）+ 一句诚实规则，
  经 contextvar 进 cached_system 的追加块。
- 对外客服 Ann 的公网面（concierge）永远拿不到这份记录。总开关 FF_CONVO_CONTINUITY（默认开·关=全部回到原行为）。
- 删除跟着走：前端删会话（对话同步里的墓碑）→ 删记录 + 会话号永久记进 hub_conv_deleted（前端墓碑会过期·这里不过期·
  删除时刻之前的一律不读、老底账不补；deleted_convs / is_deleted 给「查以前的对话」用）；删账户全删；企业保留期一起清。
- 这类会话出口**不过** context_squeeze（这里的前情摘要就是唯一一套压缩），memory_context / memory_router 里
  「本对话聊过什么」那几层也不再重复注入；自动记忆照旧，说明块里写明优先级（公司规则·价格红线·权限 ＞ 本对话最新说的 ＞
  自动记忆）与「不一致按本对话办、末尾问一句要不要改记忆·自己不改记忆条目」。

价格红线正交：只搬运「用户看到的最终安全文本」（各同事已过 filter_rx_price）；摘要是纯文本链路 → 出口过 rx_scrub（只调用）。
"""
from __future__ import annotations

import contextlib
import contextvars
import hashlib
import json
import os
import re
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from poc_pharma.shared.content_pack import text as content_text

HUB_RE = re.compile(r"^dash:(\d+):(\d+):([A-Za-z0-9]{1,32})$")

FILE_TEXT_CAP = 20000          # 每份文件读出的文字进记录的上限
TURN_TEXT_CAP = 40000          # 每轮文件文字进记录的总上限
USER_TEXT_MAX = 60000          # 单行用户侧总长兜底（原话特别长时）
REPLY_STORE_MAX = 60000        # 单行回复存储兜底（读取时再按 reply_clip 截）
SUMMARY_CAP = 1500             # 前情摘要上限
FOLD_TEXT_CAP = 90000          # 一次喂给摘要模型的对话材料上限（由 60000 调大：写满才折、一次折掉约两成预算＋越线那一轮）
FETCH_TURNS = 200              # 一次最多取多少行
LEGACY_MSGS = 200              # 旧对话最多补多少条消息
CARRY_TURNS = 6                # 最近几轮内传过的图片自动带上
CARRY_MAX = 4                  # 最多带几张
REREAD_MAX = 2                 # 每轮最多自动重读几份
LABEL_ALLOW = 12               # 标签占的字数（预算按行的 chars + 这个）
UPLOAD_META_TTL = 8 * 86400    # 上传时那一笔（原件留存 7 天 + 余量）

SUMMARY_USER_PREFIX = "【前情摘要·系统整理】"
SUMMARY_ACK = "好的，前面的情况我清楚了。"
REREAD_NOTE = "（系统已用最新读取能力重新读了「{name}」——这份文件当时没读出内容，下面是这次读到的）"

HONEST_RULE = content_text("hub.honest_rule")
PRIORITY_RULE = content_text("hub.priority_rule")
PROMISE_RULE = content_text("hub.promise_rule")
# （同事说「只读取到一层」，Nova 照抄转述·同事还叫用户重传其实就在 Nova 手里的图纸）
CHECK_RULE = content_text("hub.check_rule")
RULES = HONEST_RULE + "\n" + PROMISE_RULE + "\n" + CHECK_RULE + "\n" + PRIORITY_RULE

_SUMMARY_SYSTEM = content_text("hub.summary_sys")


# ── 开关 / 范围 / 配置 ──────────────────────────────────────────────────────────
def enabled() -> bool:
    from poc_pharma.shared.feature_flags import ff
    return ff("CONVO_CONTINUITY", default=True)


def parse(chat_id: Any) -> tuple[int, int, str] | None:
    """`dash:{企业}:{账号}:{会话}`（严格形状）→ (企业, 账号, 会话)；别的形状一律 None。"""
    m = HUB_RE.match(str(chat_id or ""))
    if not m:
        return None
    if len(m.group(1)) > 18 or len(m.group(2)) > 18:
        return None
    if m.group(3) == "main":   # 不带会话号的老界面全落这一个会话号＝所有对话混成一段：照旧走原来的记忆
        return None
    return int(m.group(1)), int(m.group(2)), m.group(3)


def _is_external(agent: str | None) -> bool:
    try:
        from poc_pharma.shared.auto_memory import is_external
        return bool(is_external(agent))
    except Exception:  # noqa: BLE001 - 判不了就按对外处理（宁可不给）
        return True


def in_scope(agent: str | None, chat_id: Any) -> bool:
    """这次取历史 / 写记录走不走对话连续性：开关开 + 对话中枢会话号 + 不是对外客服公网面。"""
    if not enabled() or _is_external(agent) or str(agent or "") == "concierge":
        return False
    return parse(chat_id) is not None


def _int_env(name: str, default: int, lo: int) -> int:
    try:
        return max(lo, int(os.getenv(name, str(default))))
    except ValueError:
        return default


def budget_chars() -> int:
    """对话总字数预算。main 判压缩与各同事读取用同一个数；env 可改。"""
    return _int_env("CONVO_HUB_BUDGET_CHARS", 300000, 2000)


SHORT_CTX_BUDGET = 48000      # 同事用的不是 1M 窗口的型号（20 万窗口或别家模型）时读取端的上限＝原默认


def _long_ctx_model(model: str | None = None) -> bool:
    """这个型号（不传＝本请求实际用的）是不是 1M 窗口那几档（只认 brain_tiers 的档位常量·明文不写模型名）。
    读不出来一律按「不是」——宁可少读，绝不把请求撑爆。"""
    try:
        from poc_pharma.shared import brain_tiers as bt
        from poc_pharma.shared import model_registry as mr
        m = model if model is not None else mr.effective_model(bt.agent_model())
        return m in {bt.MAX, bt.MAX55, bt.STD, bt.STD5}
    except Exception:  # noqa: BLE001
        return False


def reader_budget() -> int:
    """读取端实际用的预算：1M 窗口的型号用 budget_chars()；其余取 min(budget_chars(), 48000)。main 判压缩用 budget_for(企业)—
    —同一个口径（短窗口型号也按 48000 判压缩·见 maybe_compact）。"""
    b = budget_chars()
    return b if _long_ctx_model() else min(b, SHORT_CTX_BUDGET)


async def _enterprise_model(eid: int) -> str:
    """本企业同事实际用的型号：与同事进程 model_registry.set_request_model 对对话中枢会话的解析同序
    （chat_id 里的企业号 → 服务方后台指派的型号；没指派 → 出厂默认）。任何异常 → 出厂默认。"""
    from poc_pharma.shared import brain_tiers as bt
    try:
        from poc_pharma.shared import model_registry as mr
        return str(await mr.resolve_for_enterprise(int(eid)) or "") or bt.agent_model()
    except Exception:  # noqa: BLE001
        return bt.agent_model()


async def budget_for(eid: int) -> int:
    """main 判压缩用的预算，与读取端 reader_budget() 同口径：本企业的型号是 1M 窗口才用满预算，其余 ≤ 48000。原来 main 一律按
    30 万字判 → 被指派短窗口型号的企业读取端只读 48000、48000~30 万之间那段既不在窗口也没进摘要，而且读取窗口每轮往前
    滑（查出的第③条·一起改）。"""
    b = budget_chars()
    if b <= SHORT_CTX_BUDGET:
        return b                       # 两种型号结果一样：不用查企业型号
    return b if _long_ctx_model(await _enterprise_model(eid)) else SHORT_CTX_BUDGET


def keep_ratio() -> float:
    """写满预算时一次压到预算的多少（A：约八成，留两成余量）。env CONVO_HUB_COMPACT_KEEP 可调·夹在 0.5~0.95。"""
    try:
        v = float(os.getenv("CONVO_HUB_COMPACT_KEEP", "0.8") or 0.8)
    except ValueError:
        v = 0.8
    return min(0.95, max(0.5, v))


def reply_clip() -> int:
    return _int_env("CONVO_HUB_REPLY_CLIP", 8000, 500)


def _row_cost(r: dict[str, Any]) -> int:
    """一行对话记录占的预算（读取端与 main 判压缩同一个算法：记录时存的字数 + 标签余量）。"""
    return int(r.get("chars") or 0) + LABEL_ALLOW


def _legacy_cost(lp: dict[str, Any]) -> int:
    """一对上线前老对话占的预算（读取端与 main 判压缩同一个算法：回复按上限截 + 标签余量）。"""
    return len(lp["u"]) + min(len(lp["a"]), reply_clip()) + LABEL_ALLOW


# ── 加解密 ──────────────────────────────────────────────────────────────────
_DEC_FAIL = ("（此消息已加密，缺少 CONVO_ENC_KEY 无法解密）", "（此消息解密失败，密钥可能已变更）")


def _enc(text: str) -> str:
    from poc_pharma.shared import field_crypto
    return field_crypto.encrypt(text or "")


def _dec(blob: Any) -> str | None:
    """解密；没钥匙 / 解不开（field_crypto 返回占位话术）→ None（这一行当没有，绝不把占位话术喂给模型）。"""
    from poc_pharma.shared import field_crypto
    s = field_crypto.decrypt(str(blob or ""))
    if s in _DEC_FAIL:
        return None
    return s


def _files_of(blob: Any) -> list[dict[str, Any]]:
    if not blob:
        return []
    s = _dec(blob)
    if not s:
        return []
    try:
        v = json.loads(s)
    except ValueError:
        return []
    return [f for f in v if isinstance(f, dict)] if isinstance(v, list) else []


# ── 标签（别的同事答的轮次）─────────────────────────────────────────────────────
def _names() -> dict[str, str]:
    try:
        from poc_pharma.shared.team_roster import display_names
        out = dict(display_names())
    except Exception:  # noqa: BLE001
        out = {"orchestrator": "Nova", "sales": "Aria", "client": "Iris", "cockpit": "Atlas",
               "concierge": "Ann", "secretary": "Esther"}
    out["concierge_in"] = out.get("concierge", "Ann")
    return out


def _base(agent: str) -> str:
    return "concierge" if agent == "concierge_in" else agent


def label_for(speakers: str, reader: str) -> str:
    """应答同事不是（只是）正在读的这位 → 「〔Atlas〕」；同一位 → 空。"""
    keys = [_base(k.strip()) for k in str(speakers or "").split(",") if k.strip()]
    if not keys or keys == [_base(reader)]:
        return ""
    nm = _names()
    names = [nm[k] for k in dict.fromkeys(keys) if nm.get(k)]
    return f"〔{'·'.join(names)}〕" if names else ""


_LABEL_RE: re.Pattern[str] | None = None


def _label_re() -> re.Pattern[str]:
    global _LABEL_RE
    if _LABEL_RE is None:
        alt = "|".join(re.escape(n) for n in sorted(set(_names().values()), key=len, reverse=True))
        _LABEL_RE = re.compile(rf"^\s*(?:〔(?:{alt})(?:[·、,，/ ]+(?:{alt}))*〕\s*)+")
    return _LABEL_RE


def strip_label(text: str) -> str:
    """去掉回复开头模型模仿出来的「〔Atlas〕」这类标签（只认我们自己的同事名·正文里的不动）。"""
    t = text or ""
    if "〔" not in t[:80]:
        return t
    return _label_re().sub("", t, count=1)


def label_pending(text: str) -> bool:
    """流式快照还只吐出半截标签（「〔At」）→ 这一帧先不显示，等标签完整了剥掉再显示。"""
    t = (text or "").lstrip()
    return t.startswith("〔") and "〕" not in t and len(t) < 16


# ── 存储后端 ────────────────────────────────────────────────────────────────
_DDL = (
    "CREATE TABLE IF NOT EXISTS hub_transcript ("
    " id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER NOT NULL, user_id BIGINT NOT NULL, conv_id TEXT NOT NULL,"
    " kind TEXT NOT NULL DEFAULT 'turn' CHECK (kind IN ('turn', 'summary')),"
    " user_enc TEXT NOT NULL DEFAULT '', reply_enc TEXT NOT NULL DEFAULT '', speakers TEXT NOT NULL DEFAULT '',"
    " files_enc TEXT NOT NULL DEFAULT '', covers_upto BIGINT, chars INTEGER NOT NULL DEFAULT 0,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_hub_transcript_conv ON hub_transcript (enterprise_id, user_id, conv_id, id)",
    "CREATE INDEX IF NOT EXISTS idx_hub_transcript_ent_time ON hub_transcript (enterprise_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_hub_transcript_user ON hub_transcript (user_id)",
    # 删掉的会话号永久记在服务器上（前端墓碑满 180 天 / 超 500 条会被清掉——光靠它，删掉的对话日后会又被读到 / 搜出来）
    "CREATE TABLE IF NOT EXISTS hub_conv_deleted ("
    " enterprise_id INTEGER NOT NULL, user_id BIGINT NOT NULL, conv_id TEXT NOT NULL,"
    " deleted_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (user_id, conv_id))",
)
_TURN_COLS = "id, kind, user_enc, reply_enc, speakers, files_enc, covers_upto, chars, created_at"


class _PgBackend:
    _ddl_done = False

    @staticmethod
    def _conn() -> Any:
        from poc_pharma.db import db_client
        return db_client.get_connection()

    async def _ensure(self, conn: Any) -> None:
        if _PgBackend._ddl_done:
            return
        try:
            from poc_pharma.shared import ddl_guard  # 排队 + 逐句（语句不变）
            await ddl_guard.run(conn, _DDL, label="对话记录")
            _PgBackend._ddl_done = True
        except Exception as exc:  # noqa: BLE001
            print(f"[hub_transcript] 建表失败(忽略): {type(exc).__name__}")

    async def insert(self, row: dict[str, Any]) -> int:
        async with self._conn() as conn:
            await self._ensure(conn)
            v = await conn.fetchval(
                "INSERT INTO hub_transcript(enterprise_id, user_id, conv_id, kind, user_enc, reply_enc, speakers,"
                " files_enc, covers_upto, chars, created_at) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11) RETURNING id",
                row["enterprise_id"], row["user_id"], row["conv_id"], row["kind"], row["user_enc"], row["reply_enc"],
                row["speakers"], row["files_enc"], row["covers_upto"], row["chars"], row["created_at"])
        return int(v)

    async def latest_summary(self, eid: int, uid: int, conv: str) -> dict[str, Any] | None:
        async with self._conn() as conn:
            await self._ensure(conn)
            r = await conn.fetchrow(
                f"SELECT {_TURN_COLS} FROM hub_transcript WHERE enterprise_id=$1 AND user_id=$2 AND conv_id=$3"
                " AND kind='summary' ORDER BY id DESC LIMIT 1", eid, uid, conv)
        return dict(r) if r else None

    async def turns_after(self, eid: int, uid: int, conv: str, after_id: int, limit: int) -> list[dict[str, Any]]:
        """覆盖线之后的轮次（新→旧）。"""
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                f"SELECT {_TURN_COLS} FROM hub_transcript WHERE enterprise_id=$1 AND user_id=$2 AND conv_id=$3"
                " AND kind='turn' AND id > $4 ORDER BY id DESC LIMIT $5", eid, uid, conv, int(after_id), int(limit))
        return [dict(r) for r in rows]

    async def first_at(self, eid: int, uid: int, conv: str) -> datetime | None:
        async with self._conn() as conn:
            await self._ensure(conn)
            v = await conn.fetchval(
                "SELECT min(created_at) FROM hub_transcript WHERE enterprise_id=$1 AND user_id=$2 AND conv_id=$3",
                eid, uid, conv)
        return v if isinstance(v, datetime) else None

    async def file_rows(self, eid: int, uid: int, conv: str, limit: int) -> list[dict[str, Any]]:
        """带文件的轮次（新→旧）+ 它是第几轮（n）。"""
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "SELECT id, n, created_at, files_enc FROM (SELECT id, created_at, files_enc,"
                " row_number() OVER (ORDER BY id) AS n FROM hub_transcript WHERE enterprise_id=$1 AND user_id=$2"
                " AND conv_id=$3 AND kind='turn') t WHERE files_enc <> '' ORDER BY id DESC LIMIT $4",
                eid, uid, conv, int(limit))
        return [dict(r) for r in rows]

    async def legacy(self, chat_id: str, eid: int, before: datetime | None, limit: int) -> list[dict[str, Any]]:
        """上线前的老对话：conversation_store 里这个会话号下所有同事（对外客服公网面除外）的消息（新→旧）。"""
        async with self._conn() as conn:
            rows = await conn.fetch(
                "SELECT m.id, m.conversation_id, m.role, m.content_enc, m.created_at, c.agent"
                " FROM chat_messages m JOIN conversations c ON c.id = m.conversation_id"
                " WHERE c.chat_id = $1 AND c.agent <> 'concierge' AND (c.enterprise_id IS NULL OR c.enterprise_id = $2)"
                " AND ($3::timestamptz IS NULL OR m.created_at < $3)"
                " ORDER BY m.created_at DESC, m.id DESC LIMIT $4", chat_id, eid, before, int(limit))
        return [dict(r) for r in rows]

    async def delete_convs(self, eid: int, uid: int, items: list[tuple[str, float]]) -> int:
        """按会话删（删除时间之前的行·会话号被重新用上时之后的新行不受影响）+ 清掉覆盖了已删轮次的摘要。删除时刻：服务器**第一次
        **见到这条墓碑时记 max(客户端给的, 服务器此刻)——客户端时钟慢了也不漏删删除那一刻之前的轮次；之后同一条墓碑每次
        推送（含重启后重推）只按客户端给的往后挪，不再拿服务器此刻往后推（另一台设备删后又接着聊的新行不会被每次重推删
        掉）。删除按库里记下的删除时刻执行。"""
        if not items:
            return 0
        convs = [c for c, _ in items]
        mss = [float(ms) for _, ms in items]
        async with self._conn() as conn:
            await self._ensure(conn)
            async with conn.transaction():
                await conn.execute(
                    "UPDATE hub_conv_deleted x SET enterprise_id=$1,"
                    " deleted_at=GREATEST(x.deleted_at, to_timestamp(d.ms / 1000.0))"
                    " FROM unnest($3::text[], $4::double precision[]) AS d(conv, ms)"
                    " WHERE x.user_id=$2 AND x.conv_id=d.conv", eid, uid, convs, mss)
                await conn.execute(
                    "INSERT INTO hub_conv_deleted(enterprise_id, user_id, conv_id, deleted_at)"
                    " SELECT $1, $2, d.conv, GREATEST(to_timestamp(d.ms / 1000.0), now())"
                    " FROM unnest($3::text[], $4::double precision[]) AS d(conv, ms)"
                    " ON CONFLICT (user_id, conv_id) DO NOTHING", eid, uid, convs, mss)
                r = await conn.execute(
                    "DELETE FROM hub_transcript h USING hub_conv_deleted x"
                    " WHERE x.user_id=$2 AND x.enterprise_id=$1 AND x.conv_id = ANY($3::text[])"
                    " AND h.enterprise_id=$1 AND h.user_id=$2 AND h.conv_id=x.conv_id AND h.created_at <= x.deleted_at",
                    eid, uid, convs)
                await conn.execute(
                    "DELETE FROM hub_transcript s WHERE s.enterprise_id=$1 AND s.user_id=$2 AND s.kind='summary'"
                    " AND s.conv_id = ANY($3::text[]) AND COALESCE(s.covers_upto, 0) > 0"
                    " AND NOT EXISTS (SELECT 1 FROM hub_transcript t WHERE t.id = s.covers_upto)", eid, uid, convs)
        return _rowcount(r)

    async def delete_user(self, uid: int) -> int:
        async with self._conn() as conn:
            await self._ensure(conn)
            async with conn.transaction():
                r = await conn.execute("DELETE FROM hub_transcript WHERE user_id=$1", int(uid))
                await conn.execute("DELETE FROM hub_conv_deleted WHERE user_id=$1", int(uid))
        return _rowcount(r)

    async def deleted_map(self, eid: int, uid: int) -> dict[str, datetime]:
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "SELECT conv_id, deleted_at FROM hub_conv_deleted WHERE enterprise_id=$1 AND user_id=$2", eid, uid)
        return {str(r["conv_id"]): r["deleted_at"] for r in rows}

    async def deleted_at(self, eid: int, uid: int, conv: str) -> datetime | None:
        async with self._conn() as conn:
            await self._ensure(conn)
            v = await conn.fetchval(
                "SELECT deleted_at FROM hub_conv_deleted WHERE enterprise_id=$1 AND user_id=$2 AND conv_id=$3",
                eid, uid, conv)
        return v if isinstance(v, datetime) else None

    async def purge(self, eid: int | None, days: int) -> int:
        """企业保留期：过期的轮次删掉；同一会话有轮次被删 → 该会话的摘要一起删（摘要里有被删的内容·以后按剩下的重新生成）。
        eid=None＝本机全部（单租户客户机上 Argus「一键删除超保存期聊天」用·与它删 conversations 同一范围）。"""
        e = int(eid) if eid is not None else None
        async with self._conn() as conn:
            await self._ensure(conn)
            async with conn.transaction():
                gone = await conn.fetch(
                    "DELETE FROM hub_transcript WHERE ($1::int IS NULL OR enterprise_id=$1)"
                    " AND created_at < now() - make_interval(days => $2)"
                    " RETURNING enterprise_id, user_id, conv_id", e, int(days))
                trip = sorted({(int(g["enterprise_id"]), int(g["user_id"]), str(g["conv_id"])) for g in gone})
                if trip:
                    await conn.execute(
                        "DELETE FROM hub_transcript h USING unnest($1::int[], $2::bigint[], $3::text[]) AS d(eid, uid, conv)"
                        " WHERE h.enterprise_id=d.eid AND h.kind='summary' AND h.user_id=d.uid AND h.conv_id=d.conv",
                        [t[0] for t in trip], [t[1] for t in trip], [t[2] for t in trip])
        return len(gone)

    async def delete_ids(self, eid: int, uid: int, ids: list[int]) -> int:
        """按行号删本人的几行（删会话与后台写 / 压缩撞上时，把删之后才落库的那一轮 / 那份摘要补删掉）。"""
        if not ids:
            return 0
        async with self._conn() as conn:
            await self._ensure(conn)
            r = await conn.execute("DELETE FROM hub_transcript WHERE enterprise_id=$1 AND user_id=$2 AND id = ANY($3::bigint[])",
                                   int(eid), int(uid), [int(i) for i in ids])
        return _rowcount(r)


def _rowcount(r: Any) -> int:
    try:
        return int(str(r).split()[-1])
    except (ValueError, IndexError):
        return 0


class MemBackend:
    """内存版（单测用·与 _PgBackend 同接口同语义）。legacy_rows：{会话号: [conversation_store 消息行]}。"""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.legacy_rows: dict[str, list[dict[str, Any]]] = {}
        self.deleted: dict[tuple[int, str], tuple[int, datetime]] = {}   # (账号, 会话) → (企业, 删除时刻)
        self._next = 1

    def _mine(self, eid: int, uid: int, conv: str) -> list[dict[str, Any]]:
        return [r for r in self.rows if r["enterprise_id"] == eid and r["user_id"] == uid and r["conv_id"] == conv]

    async def insert(self, row: dict[str, Any]) -> int:
        rid = self._next
        self._next += 1
        self.rows.append({**row, "id": rid})
        return rid

    async def latest_summary(self, eid: int, uid: int, conv: str) -> dict[str, Any] | None:
        s = [r for r in self._mine(eid, uid, conv) if r["kind"] == "summary"]
        return dict(max(s, key=lambda r: r["id"])) if s else None

    async def turns_after(self, eid: int, uid: int, conv: str, after_id: int, limit: int) -> list[dict[str, Any]]:
        t = [dict(r) for r in self._mine(eid, uid, conv) if r["kind"] == "turn" and r["id"] > after_id]
        return sorted(t, key=lambda r: r["id"], reverse=True)[:limit]

    async def first_at(self, eid: int, uid: int, conv: str) -> datetime | None:
        ts = [r["created_at"] for r in self._mine(eid, uid, conv)]
        return min(ts) if ts else None

    async def file_rows(self, eid: int, uid: int, conv: str, limit: int) -> list[dict[str, Any]]:
        t = sorted((r for r in self._mine(eid, uid, conv) if r["kind"] == "turn"), key=lambda r: r["id"])
        out = [{"id": r["id"], "n": i + 1, "created_at": r["created_at"], "files_enc": r["files_enc"]}
               for i, r in enumerate(t) if r["files_enc"]]
        return list(reversed(out))[:limit]

    async def legacy(self, chat_id: str, eid: int, before: datetime | None, limit: int) -> list[dict[str, Any]]:
        rows = [dict(r) for r in self.legacy_rows.get(chat_id, [])
                if r.get("agent") != "concierge" and (before is None or r["created_at"] < before)]
        rows.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
        return rows[:limit]

    async def delete_convs(self, eid: int, uid: int, items: list[tuple[str, float]]) -> int:
        cut = {c: datetime.fromtimestamp(ms / 1000.0, UTC) for c, ms in items}
        now = datetime.now(UTC)
        for c, at in list(cut.items()):
            old = self.deleted.get((uid, c))
            eff = max(at, old[1]) if old else max(at, now)   # 第一次见到：max(客户端, 服务器此刻)；之后只按客户端往后挪
            self.deleted[(uid, c)] = (eid, eff)
            cut[c] = eff
        keep, n = [], 0
        for r in self.rows:
            if (r["enterprise_id"] == eid and r["user_id"] == uid and r["conv_id"] in cut
                    and r["created_at"] <= cut[r["conv_id"]]):
                n += 1
                continue
            keep.append(r)
        ids = {r["id"] for r in keep}
        self.rows = [r for r in keep if not (r["kind"] == "summary" and r["enterprise_id"] == eid and r["user_id"] == uid
                                             and r["conv_id"] in cut and int(r.get("covers_upto") or 0) > 0
                                             and int(r.get("covers_upto") or 0) not in ids)]
        return n

    async def delete_user(self, uid: int) -> int:
        n = len(self.rows)
        self.rows = [r for r in self.rows if r["user_id"] != uid]
        self.deleted = {k: v for k, v in self.deleted.items() if k[0] != uid}
        return n - len(self.rows)

    async def deleted_map(self, eid: int, uid: int) -> dict[str, datetime]:
        return {c: at for (u, c), (e, at) in self.deleted.items() if u == uid and e == eid}

    async def deleted_at(self, eid: int, uid: int, conv: str) -> datetime | None:
        v = self.deleted.get((uid, conv))
        return v[1] if v and v[0] == eid else None

    async def purge(self, eid: int | None, days: int) -> int:
        cut = datetime.now(UTC) - timedelta(days=days)
        gone = [r for r in self.rows if (eid is None or r["enterprise_id"] == eid) and r["created_at"] < cut]
        trip = {(r["enterprise_id"], r["user_id"], r["conv_id"]) for r in gone}
        gid = {r["id"] for r in gone}
        self.rows = [r for r in self.rows if r["id"] not in gid and not (
            r["kind"] == "summary" and (r["enterprise_id"], r["user_id"], r["conv_id"]) in trip)]
        return len(gone)

    async def delete_ids(self, eid: int, uid: int, ids: list[int]) -> int:
        want = {int(i) for i in ids}
        n = len(self.rows)
        self.rows = [r for r in self.rows if not (r["enterprise_id"] == eid and r["user_id"] == uid and r["id"] in want)]
        return n - len(self.rows)


_backend: Any = _PgBackend()


# ── 缓存库（上传那一笔 / 压缩锁 / 每天重读一次）──────────────────────────────────
async def _kv() -> Any:
    from poc_pharma.shared.chat_memory import _get_redis
    return await _get_redis()


# ── 写：每轮一行 ─────────────────────────────────────────────────────────────
def compose_user_text(message: str, derived: list[str], notes: list[str] | None = None) -> str:
    """一轮的用户侧记录：原话 + 本轮文件读出的文字（每份 ≤20000 字·每轮 ≤40000 字·截了写明）+ 诚实提示。"""
    parts = [str(message or "")]
    total, dropped = 0, 0
    for d in derived or []:
        s = str(d or "")
        if not s:
            continue
        if total >= TURN_TEXT_CAP:
            dropped += 1
            continue
        cap = min(FILE_TEXT_CAP, TURN_TEXT_CAP - total)
        if len(s) > cap:
            parts.append(s[:cap] + f"\n（这份文件读出的文字较长，对话记录里只留了前 {cap} 字）")
            total += cap
        else:
            parts.append(s)
            total += len(s)
    if dropped:
        parts.append(f"（本轮还有 {dropped} 份文件读出的文字超过对话记录上限，没有记进对话记录）")
    parts.extend(str(n) for n in (notes or []) if n)
    return "\n\n".join(p for p in parts if p)[:USER_TEXT_MAX]


async def record_turn(*, eid: int, uid: int, conv: str, user_text: str, reply: str, speakers: str,
                      files: list[dict[str, Any]] | None = None, started_at: datetime | None = None) -> int | None:
    """写一轮。空回复 / 关着 / 任何异常 → None（永不抛·不影响回复）。created_at=本轮开始时刻（老对话补齐按它切）。"""
    try:
        if not enabled():
            return None
        u = (user_text or "").strip()
        a = strip_label(reply or "").strip()
        if not u or not a:
            return None
        u, a = u[:USER_TEXT_MAX], a[:REPLY_STORE_MAX]
        fl = [{"vault_id": f.get("vault_id") or None, "name": str(f.get("name") or "")[:255],
               "kind": str(f.get("kind") or "file")[:16], "ok": bool(f.get("ok", True)),
               **({"reread": True} if f.get("reread") else {})} for f in (files or []) if isinstance(f, dict)]
        row = {"enterprise_id": int(eid), "user_id": int(uid), "conv_id": str(conv), "kind": "turn",
               "user_enc": _enc(u), "reply_enc": _enc(a), "speakers": str(speakers or "")[:120],
               "files_enc": _enc(json.dumps(fl, ensure_ascii=False)) if fl else "", "covers_upto": None,
               "chars": len(u) + min(len(a), reply_clip()), "created_at": started_at or datetime.now(UTC)}
        rid = int(await _backend.insert(row))
        _HIST_CACHE.set(None)        # 同一上下文里刚写过：别再复用几秒前读的那份
        # 这一轮还在跑时用户把会话删了（墓碑先到、这一行后落库）——created_at 是本轮开始时刻、早于删除时刻：读的时候虽然不算，但
        # 原文还躺在库里。落库后再看一眼删除记录，删之前开始的这一轮当场补删。
        try:
            gone = await _backend.deleted_at(int(eid), int(uid), str(conv))
            if gone is not None and row["created_at"] <= gone:
                await _backend.delete_ids(int(eid), int(uid), [rid])
                return None
        except Exception:  # noqa: BLE001 - 看不了删除记录：照原样（删会话那边还有一趟延时复删兜底）
            pass
        return rid
    except Exception as exc:  # noqa: BLE001
        print(f"[hub_transcript] 写记录失败(忽略): {type(exc).__name__}")
        return None


# ── 上传那一笔（读出的文字指纹 → 原件编号 / 类型 / 读没读出内容）─────────────────────
def derived_key(d: str) -> str:
    return hashlib.sha256(str(d or "")[:200_000].encode("utf-8", "ignore")).hexdigest()[:24]


def item_ok(item: dict[str, Any]) -> bool:
    """这份文件读出了实质内容没有：没有提示=读好了；有提示但带了图 / 文档块或正文 → 也算读出来了。"""
    if not str(item.get("note") or "").strip():
        return True
    if any(isinstance(b, dict) and b.get("type") in ("image", "document") for b in item.get("blocks") or []):
        return True
    d = str(item.get("derived") or "")
    body = d.split("\n", 1)[1] if "\n" in d else ""
    return len(body.strip()) >= 20


async def note_upload(eid: Any, uid: Any, item: dict[str, Any], vault_id: str | None) -> None:
    """上传读完时记一笔（缓存库·8 天）：之后那条消息带着这份读出的文字来时，据此认出是哪份原件、读没读出来。永不抛。"""
    try:
        if not enabled() or eid is None or uid is None:
            return
        d = str(item.get("derived") or "")
        if not d:
            return
        meta = {"v": vault_id or None, "n": _enc(str(item.get("name") or "")[:255]),
                "k": str(item.get("kind") or "file")[:16], "ok": item_ok(item)}
        r = await _kv()
        await r.set(f"hubup:{int(eid)}:{int(uid)}:{derived_key(d)}", json.dumps(meta, ensure_ascii=False),
                    ex=UPLOAD_META_TTL)
    except Exception:  # noqa: BLE001
        pass


_NAME_RE = re.compile(r"「([^」\n]{1,255})」")
_NAME_RE2 = re.compile(r"^用户上传[^：\n]{0,12}：([^\n]{1,255}?)。")


def name_from_derived(d: str) -> str:
    first = str(d or "").split("\n", 1)[0]
    m = _NAME_RE.search(first) or _NAME_RE2.match(first)
    return m.group(1).strip() if m else ""


def _kind_from(d: str, mime: str = "") -> str:
    first = str(d or "").split("\n", 1)[0]
    m = (mime or "").lower()
    if "图片" in first or "矢量图" in first or m.startswith("image/"):
        return "image"
    if "语音" in first or m.startswith("audio/"):
        return "audio"
    if "视频" in first or m.startswith("video/"):
        return "video"
    return "file"


async def bind_turn_uploads(eid: int, uid: int, conv: str, derived: list[str]) -> list[str]:
    """本轮开工前：消息里带的附件读取内容按指纹对上上传时那一笔 → 原件改登记到本会话（交给同事、写程序算之前就办好）。
    返回对上的原件编号。缓存库不在 / 对不上 → 空，照常办。永不抛。"""
    ids: list[str] = []
    try:
        if not derived or not enabled():
            return []
        r = await _kv()
        metas = list(await r.mget([f"hubup:{eid}:{uid}:{derived_key(d)}" for d in derived]))
        for m in metas:
            try:
                meta = json.loads(m) if m else None
            except ValueError:
                meta = None
            if isinstance(meta, dict) and meta.get("v"):
                ids.append(str(meta["v"]))
        if ids:
            from poc_pharma.shared import upload_vault
            await upload_vault.bind_to_conv(eid, uid, ids, conv)
    except Exception:  # noqa: BLE001
        return ids
    return ids


async def files_for_turn(eid: int, uid: int, conv: str, derived: list[str], *, since: datetime | None,
                         extra: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """本轮带的文件 → [{vault_id|None, name, kind, ok}]。以本轮实际随消息带上的为准（上传时那一笔按读出文字的指纹对上）；
    那一笔丢了（缓存库当时不在）→ 按文件名对上本会话（或 30 分钟内没归属会话）上一轮之后新存的原件。
    没归属会话的原件顺手认领成本会话。永不抛。"""
    out: list[dict[str, Any]] = []
    try:
        metas: list[Any] = [None] * len(derived)
        try:
            r = await _kv()
            keys = [f"hubup:{eid}:{uid}:{derived_key(d)}" for d in derived]
            metas = list(await r.mget(keys)) if keys else []
        except Exception:  # noqa: BLE001
            metas = [None] * len(derived)
        unmatched: list[str] = []
        for d, m in zip(derived, metas, strict=False):
            meta: dict[str, Any] | None = None
            if m:
                try:
                    meta = json.loads(m)
                except ValueError:
                    meta = None
            if isinstance(meta, dict):
                out.append({"vault_id": meta.get("v") or None, "name": _dec(meta.get("n")) or name_from_derived(d),
                            "kind": str(meta.get("k") or _kind_from(d)), "ok": bool(meta.get("ok", True))})
            else:
                unmatched.append(d)
        if unmatched:
            recent: list[dict[str, Any]] = []
            try:
                from poc_pharma.shared import upload_vault
                recent = await upload_vault.conv_uploads(eid, uid, conv, since)
            except Exception:  # noqa: BLE001
                recent = []
            used = {f["vault_id"] for f in out if f.get("vault_id")}
            for d in unmatched:
                nm = name_from_derived(d)
                hit = next((x for x in recent if nm and x.get("name") == nm and x.get("id") not in used), None)
                if hit:
                    used.add(hit["id"])
                first = d.split("\n", 1)[0]
                out.append({"vault_id": hit["id"] if hit else None, "name": nm or "文件",
                            "kind": _kind_from(d, str(hit.get("mime") or "") if hit else ""),
                            "ok": not ("但" in first and "\n" not in d)})
        out.extend(extra or [])
        ids = [str(f["vault_id"]) for f in out if f.get("vault_id")]
        if ids:
            try:
                from poc_pharma.shared import upload_vault
                await upload_vault.claim_conv(eid, uid, ids, conv)
            except Exception:  # noqa: BLE001
                pass
    except Exception:  # noqa: BLE001
        pass
    return out


# ── 读：给同事的整段对话 ────────────────────────────────────────────────────────
def _alive(rows: list[dict[str, Any]], gone_at: datetime | None) -> list[dict[str, Any]]:
    """删除时刻（含）之前的行不算（会话号被重新用上时，之后的新行照常）。"""
    if gone_at is None:
        return rows
    return [r for r in rows if not (isinstance(r.get("created_at"), datetime) and r["created_at"] <= gone_at)]


def _after_del(row: dict[str, Any] | None, gone_at: datetime | None) -> dict[str, Any] | None:
    return row if row is None or _alive([row], gone_at) else None


async def deleted_convs(eid: int, uid: int) -> set[str]:
    """这个人删过的会话号（永久记录·不随前端墓碑过期）。读不出来会抛——调用方（如查以前的对话）要按「当作删了 / 这次不给」处理，别当没删。"""
    return set(await _backend.deleted_map(int(eid), int(uid)))


async def is_deleted(eid: int, uid: int, conv: str) -> bool:
    """这个会话删过没有。读不出来会抛（同上）。"""
    return await _backend.deleted_at(int(eid), int(uid), str(conv)) is not None


class HubView:
    """一次读取的结果：messages + 哪条消息来自哪一行（算「内容在不在上文」用）。"""

    def __init__(self, eid: int, uid: int, conv: str) -> None:
        self.eid, self.uid, self.conv = eid, uid, conv
        self.messages: list[dict[str, Any]] = []
        self.row_of: dict[int, int] = {}       # id(消息 dict) → 行 id
        self.has_summary = False


async def _legacy_pairs(chat_id: str, eid: int, before: datetime | None) -> list[dict[str, Any]]:
    """老对话（conversation_store）按会话号取、按时间排、在各自同事的会话段里配成一问一答（旧→新）。"""
    rows = list(reversed(await _backend.legacy(chat_id, eid, before, LEGACY_MSGS)))
    by_conv: dict[Any, list[dict[str, Any]]] = {}
    for r in rows:
        by_conv.setdefault(r["conversation_id"], []).append(r)
    pairs: list[dict[str, Any]] = []
    for msgs in by_conv.values():
        pend: dict[str, Any] | None = None
        for m in msgs:
            if m["role"] == "user":
                pend = m
            elif m["role"] == "assistant" and pend is not None:
                u, a = _dec(pend["content_enc"]), _dec(m["content_enc"])
                if u and u.strip() and a and a.strip():
                    pairs.append({"u": u, "a": a, "agent": str(m.get("agent") or ""),
                                  "at": (pend["created_at"], int(pend["id"]))})
                pend = None
    pairs.sort(key=lambda p: p["at"])
    return pairs


_HIST_CACHE: contextvars.ContextVar[tuple[str, float, HubView] | None] = contextvars.ContextVar(
    "qk_hub_hist_cache", default=None)


async def load(agent: str, chat_id: str) -> HubView:
    """整段对话：前情摘要 + 最近的轮次（预算内·超了从最老的丢）+ 预算还有富余时补上线前的老对话。
    异常照抛（调用方回落原来的 Redis 路径）。同一请求里几秒内重复取（记忆路由二次读）直接复用。

    窗口起点（A）：放得下时＝最近一次压缩点（摘要覆盖线之后的全部轮次）——maybe_compact 写满预算才压、一次压到约八成，
    之后新内容只往后加，所以跨轮起点不动、前缀逐字节不变（历史缓存断点每轮只写增量）。「超了从最老的丢」只剩兜底：压缩
    还在后台跑（刚越线那一轮）或摘要模型暂时不可用时，宁可滑窗也绝不撑爆请求。"""
    key = f"{agent}|{chat_id}"
    hit = _HIST_CACHE.get()
    if hit and hit[0] == key and time.monotonic() - hit[1] < 5:
        return hit[2]
    p = parse(chat_id)
    if p is None:
        raise ValueError("not a hub chat id")
    eid, uid, conv = p
    view = HubView(eid, uid, conv)
    clip = reply_clip()
    # 删过的会话（前端删了·记在 hub_conv_deleted）：删除时刻之前的一律不读（删除那一下没删干净也不漏）、老底账不补
    gone_at = await _backend.deleted_at(eid, uid, conv)
    summ = _after_del(await _backend.latest_summary(eid, uid, conv), gone_at)
    summ_text = _dec(summ["user_enc"]) if summ else None
    after = int((summ or {}).get("covers_upto") or 0)
    rows = _alive(await _backend.turns_after(eid, uid, conv, after, FETCH_TURNS), gone_at)
    left = reader_budget() - (len(summ_text) + 40 if summ_text else 0)
    picked: list[tuple[int, str, str]] = []
    cut_short = len(rows) >= FETCH_TURNS
    for r in rows:
        u, a = _dec(r["user_enc"]), _dec(r["reply_enc"])
        if not u or not a:
            continue
        a = label_for(str(r.get("speakers") or ""), agent) + a[:clip]
        cost = int(r.get("chars") or (len(u) + len(a))) + LABEL_ALLOW
        if picked and cost > left:
            cut_short = True
            break
        if not picked and cost > left:      # 最新一轮本身就超预算：截着带上（绝不让最新一轮整个消失）
            u = u[:max(500, left - len(a))]
        picked.append((int(r["id"]), u, a))
        left -= cost
    legacy: list[tuple[str, str]] = []
    if summ is None and not cut_short and left > 0 and gone_at is None:
        try:
            first = await _backend.first_at(eid, uid, conv)
            for lp in reversed(await _legacy_pairs(chat_id, eid, first)):
                a = label_for(lp["agent"], agent) + lp["a"][:clip]
                cost = _legacy_cost(lp)          # 与 maybe_compact 判「放不放得下」同一个算法
                if cost > left:
                    break
                legacy.append((lp["u"], a))
                left -= cost
        except Exception:  # noqa: BLE001 - 老对话补不上不影响新记录
            legacy = []
    msgs: list[dict[str, Any]] = []
    if summ_text:
        view.has_summary = True
        msgs += [{"role": "user", "content": SUMMARY_USER_PREFIX + summ_text},
                 {"role": "assistant", "content": SUMMARY_ACK}]
    for u, a in reversed(legacy):
        msgs += [{"role": "user", "content": u}, {"role": "assistant", "content": a}]
    for rid, u, a in reversed(picked):
        um = {"role": "user", "content": u}
        am = {"role": "assistant", "content": a}
        view.row_of[id(um)] = rid
        view.row_of[id(am)] = rid
        msgs += [um, am]
    view.messages = msgs
    _HIST_CACHE.set((key, time.monotonic(), view))
    return view


def mark_cache(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """给历史最后一条打缓存断点（同一轮多次工具往返、下一轮接着聊都从这里读缓存）。system 首块 1 个 + 这里 1 个 = 2 个（上限
    4）。前提：断点之前（tools + system + 历史）跨轮逐字节不变——每轮会变的块（当前时间 / 本轮捞回的记忆等）一律由
    llm_cache.turn_request 放在本轮用户消息末尾、断点之后，别往 system 里加会变的东西。保留时间：与人设同为 1 小时（
    llm_cache.history_cache_control·官方只有 5 分钟 / 1 小时两档）；窗口起点跨轮不动靠 maybe_compact 写满才压、一次压
    到约八成。"""
    if not history:
        return history
    last = history[-1]
    c = last.get("content")
    if not isinstance(c, str) or not c:
        return history
    from poc_pharma.shared.llm_cache import history_cache_control
    return history[:-1] + [{"role": last["role"],
                            "content": [{"type": "text", "text": c, "cache_control": history_cache_control()}]}]


# ── 「本对话的文件」说明块（contextvar → cached_system 追加块）─────────────────────
_FILES: contextvars.ContextVar[str] = contextvars.ContextVar("qk_hub_files_ctx", default="")


def _local(ts: datetime) -> datetime:
    try:
        from poc_pharma.shared.clock import tz
        return ts.astimezone(tz())
    except Exception:  # noqa: BLE001
        return ts


def _fmt_day(ts: Any) -> str:
    return _local(ts).strftime("%m-%d") if isinstance(ts, datetime) else ""


def _fmt_at(ts: Any) -> str:
    return _local(ts).strftime("%m-%d %H:%M") if isinstance(ts, datetime) else ""


async def files_text(view: HubView, in_view_rows: set[int]) -> str:
    """组说明块正文（规则恒在·有文件才列清单）。"""
    lines: list[str] = []
    try:
        rows = _alive(await _backend.file_rows(view.eid, view.uid, view.conv, 60),
                      await _backend.deleted_at(view.eid, view.uid, view.conv))
        entries: dict[str, dict[str, Any]] = {}
        for r in reversed(rows):                       # 旧→新：第一次出现=传的那一轮
            for f in _files_of(r.get("files_enc")):
                vid = str(f.get("vault_id") or "")
                k = vid or f"{f.get('name')}#{r['id']}"
                e = entries.get(k)
                if e is None:
                    e = entries[k] = {"name": str(f.get("name") or "文件"), "kind": str(f.get("kind") or "file"),
                                      "n": int(r["n"]), "at": r.get("created_at"), "rows": set(),
                                      "ok": bool(f.get("ok", True)), "reread_n": None, "vid": vid}
                e["rows"].add(int(r["id"]))                # 后来又带上（重传同一份 / 系统重读）的那几轮也算
                if f.get("ok", True) and not e["ok"]:
                    e["ok"] = True
                    e["reread_n"] = int(r["n"])
        vids = [e["vid"] for e in entries.values() if e["vid"]]
        exp: dict[str, datetime] = {}
        if vids:
            try:
                from poc_pharma.shared import upload_vault
                exp = await upload_vault.expiry_of(view.eid, view.uid, vids)
            except Exception:  # noqa: BLE001
                exp = {}
        has_img = False
        for e in sorted(entries.values(), key=lambda x: x["n"])[-20:]:
            parts = [f"第 {e['n']} 轮传的（{_fmt_at(e['at'])}）"]
            if e["reread_n"]:
                parts.append(f"当时没读出内容，第 {e['reread_n']} 轮已重新读出")
            elif not e["ok"]:
                parts.append("当时没读出内容")
            if e["kind"] == "image":
                has_img = True
            parts.append("内容在上文" if e["rows"] & in_view_rows else "完整内容不在上文")
            if not e["vid"]:
                parts.append("原件没有保存")
            elif e["vid"] in exp:
                parts.append(f"原件保存到 {_fmt_day(exp[e['vid']])}")
            else:
                parts.append("原件已删除")
            lines.append(f"- 「{e['name']}」：" + "；".join(parts))
        if has_img:
            lines.append(f"- 图片：上文里只有图片的文字说明；最近 {CARRY_TURNS} 轮内传过、原件还在的图片，"
                         f"用户没传新附件时系统会把图片本身附在本轮消息里（最多 {CARRY_MAX} 张）。")
    except Exception:  # noqa: BLE001 - 清单列不出来也照样给规则
        lines = []
    head = "【本对话的文件】\n" + "\n".join(lines) + "\n" if lines else "【本对话的文件】这个对话里还没有传过文件。\n"
    return head + RULES


async def prime_files(view: HubView, history: list[dict[str, Any]]) -> None:
    """history=最终给模型的历史（消毒 / 压缩之后）——据此判断哪份文件的内容还在上文。永不抛。"""
    try:
        in_rows = {view.row_of[id(m)] for m in history if id(m) in view.row_of}
        _FILES.set(await files_text(view, in_rows))
    except Exception:  # noqa: BLE001
        _FILES.set(RULES)


DELEGATED_RULE = content_text("hub.delegated_rule")
DELEGATED_CHECK = content_text("hub.delegated_check")


@contextlib.contextmanager
def delegated() -> Any:
    """Nova 进程内转派给同事期间：文件说明块换成「向派活的同事要」——被转派的同事眼前没有对话上文，
    原块里的「内容在上文 / 请用户重新上传」对它不成立（会让它叫老板重传其实就在 Nova 手里的文件）。
    不在对话中枢会话里（块本来为空）→ 零变化。退出即还原（并发派工各在自己的上下文副本里，互不影响）。"""
    if not _FILES.get():
        yield
        return
    tok = _FILES.set(DELEGATED_RULE + "\n" + DELEGATED_CHECK + "\n" + PROMISE_RULE + "\n" + PRIORITY_RULE)
    try:
        yield
    finally:
        _FILES.reset(tok)


def clear_files() -> None:
    _FILES.set("")


def context_block() -> list[dict[str, Any]]:
    v = _FILES.get()
    return [{"type": "text", "text": v}] if v else []


# ── main 侧：本轮开工前读最近的记录（拆任务语境 / 自动带图 / 自动重读）────────────────
async def turn_context(eid: int, uid: int, conv: str, n: int = 30) -> dict[str, Any]:
    rows = _alive(await _backend.turns_after(eid, uid, conv, 0, n), await _backend.deleted_at(eid, uid, conv))
    recent: list[dict[str, str]] = []
    for r in rows[:2]:
        u, a = _dec(r["user_enc"]), _dec(r["reply_enc"])
        if u and a:
            recent.append({"user": u, "reply": a, "speakers": str(r.get("speakers") or "")})
    files: list[dict[str, Any]] = []
    for idx, r in enumerate(rows):
        for f in _files_of(r.get("files_enc")):
            files.append({**f, "_idx": idx, "_row": int(r["id"])})
    return {"recent": list(reversed(recent)), "files": files,
            "last_at": rows[0]["created_at"] if rows else None}


def split_context(ctx: dict[str, Any] | None) -> str:
    """给拆任务用的最近 2 轮（各截 600 字）。"""
    if not ctx:
        return ""
    nm = _names()
    out: list[str] = []
    for t in ctx.get("recent") or []:
        who = "、".join(nm.get(_base(k), k) for k in str(t.get("speakers") or "").split(",") if k) or "同事"
        out.append(f"老板：{str(t.get('user') or '')[:600]}\n{who}：{str(t.get('reply') or '')[:600]}")
    return "\n".join(out)


def carry_candidates(ctx: dict[str, Any] | None) -> list[tuple[str, str]]:
    """最近 CARRY_TURNS 轮内传过、存了原件的图片（新→旧·去重·最多 CARRY_MAX 张）→ [(原件编号, 文件名)]。"""
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for f in (ctx or {}).get("files") or []:
        vid = str(f.get("vault_id") or "")
        if not vid or vid in seen or f.get("kind") != "image" or int(f.get("_idx", 99)) >= CARRY_TURNS:
            continue
        seen.add(vid)
        out.append((vid, str(f.get("name") or "图片")))
        if len(out) >= CARRY_MAX:
            break
    return out


def reread_candidates(ctx: dict[str, Any] | None) -> list[tuple[str, str]]:
    """当时没读出内容、之后也没读成、存了原件的文件（按每份最新状态·新→旧·最多 REREAD_MAX 份）。"""
    latest: dict[str, dict[str, Any]] = {}
    for f in (ctx or {}).get("files") or []:          # 新→旧：第一次见到的就是最新状态
        vid = str(f.get("vault_id") or "")
        if vid and vid not in latest:
            latest[vid] = f
    out = [(vid, str(f.get("name") or "文件")) for vid, f in latest.items() if not f.get("ok", True)]
    return out[:REREAD_MAX]


async def reread_slot(vault_id: str) -> bool:
    """同一份文件每天最多自动重读一次（缓存库 SET NX·缓存库不在 → 不重读）。"""
    try:
        r = await _kv()
        return bool(await r.set(f"hubreread:{vault_id}", "1", nx=True, ex=86400))
    except Exception:  # noqa: BLE001
        return False


# ── 压缩（auto-compact）───────────────────────────────────────
def _fold_text(prev: str | None, legacy: list[dict[str, Any]], rows: list[dict[str, Any]]) -> str:
    """喂给摘要模型的材料（每条截 1200 字·总量 FOLD_TEXT_CAP 字内保最新的）。rows=旧→新。"""
    nm = _names()
    lines: list[str] = []
    for lp in legacy:
        lines.append(f"老板：{lp['u'][:1200]}\n{nm.get(_base(lp['agent']), '同事')}：{lp['a'][:1200]}")
    for r in rows:
        u, a = _dec(r["user_enc"]), _dec(r["reply_enc"])
        if not u or not a:
            continue
        who = "、".join(nm.get(_base(k), k) for k in str(r.get("speakers") or "").split(",") if k) or "同事"
        lines.append(f"老板：{u[:1200]}\n{who}：{a[:1200]}")
    body = "\n\n".join(lines)
    if len(body) > FOLD_TEXT_CAP:
        body = "（更早的部分略）\n" + body[-FOLD_TEXT_CAP:]
    return f"【已有摘要】\n{prev or '（无）'}\n\n【要折叠的对话】\n{body}"


async def maybe_compact(eid: int, uid: int, conv: str, llm: Any) -> bool:
    """写满预算才压缩、一次压到约八成（A·auto-compact）。

    「写满」＝摘要 + 覆盖线之后全部轮次（没摘要时含上线前老对话）占的预算超过 budget_for(企业)，或轮次数到了读取端一次
    取的上限 FETCH_TURNS。压的时候从最新往回留原文，留到预算的 keep_ratio()（默认八成）减去新摘要的位置为止；更早的（
    连同上一份摘要、老对话）折成新摘要。之后新内容只往后追加、读取端窗口起点就是这次的覆盖线——跨轮前缀不变，直到两成余
    量用完才折下一次。原来是「预算外的旧内容攒够 16000 字才折一次、平时读取窗口每轮往前滑」→ 满额长对话每轮都在重写历
    史缓存（查出的第②条）。llm(system, text) -> str 由 main 传入（与拆任务同一个快模型客户端·同口径计费）。同一会话加
    锁防并发重复压缩。永不抛。
    先拿锁再读状态（原来先读后拿锁：两个并发收尾按同一份旧状态算，拿到锁的那个可能用的是另一个已经折过的旧数据）；摘要
    写好后再看一眼删除记录——压缩期间用户删了这个会话 → 刚写的摘要当场删掉、删除再执行一遍。"""
    lock = f"hubcompact:{eid}:{uid}:{conv}"
    r: Any = None
    got = False
    try:
        if not enabled():
            return False
        r = await _kv()
        if await r.get(lock + ":fail"):
            return False
        got = bool(await r.set(lock, "1", nx=True, ex=180))
        if not got:
            return False
        chat_id = f"dash:{eid}:{uid}:{conv}"
        gone_at = await _backend.deleted_at(eid, uid, conv)
        summ = _after_del(await _backend.latest_summary(eid, uid, conv), gone_at)
        after = int((summ or {}).get("covers_upto") or 0)
        rows = _alive(await _backend.turns_after(eid, uid, conv, after, FETCH_TURNS * 2), gone_at)   # 新→旧
        costs = [_row_cost(row) for row in rows]
        legacy: list[dict[str, Any]] = []
        if summ is None and gone_at is None:
            try:
                legacy = await _legacy_pairs(chat_id, eid, await _backend.first_at(eid, uid, conv))
            except Exception:  # noqa: BLE001 - 老对话取不到：只按新记录判断
                legacy = []
        used = (int(summ["chars"]) + 40 if summ else 0) + sum(costs) + sum(_legacy_cost(lp) for lp in legacy)
        full = len(rows) >= FETCH_TURNS          # 读取端一次最多取 FETCH_TURNS 行：到了上限也算写满
        if not full and used <= min(budget_chars(), SHORT_CTX_BUDGET):
            return False                         # 两种窗口都还没满：不用查企业型号
        budget = await budget_for(eid)
        if not full and used <= budget:
            return False                         # 余量还没用完：一个字不动（前缀跨轮不变）
        keep = keep_ratio()
        room = int(budget * keep) - (SUMMARY_CAP + 40)          # 给新摘要留位置
        max_rows = max(1, int(FETCH_TURNS * keep))
        n_in, kept = 0, 0
        for c in costs:
            if n_in and (kept + c > room or n_in >= max_rows):    # 最新一轮无论多长都留着（读取端同样保最新一轮）
                break
            kept += c
            n_in += 1
        out_rows = list(reversed(rows[n_in:]))                                       # 旧→新
        if not out_rows and not legacy:
            return False                         # 只剩最新一轮本身就超预算：没有可折的（读取端会截着带上）
        prev = _dec(summ["user_enc"]) if summ else None
        try:
            text = str(await llm(_SUMMARY_SYSTEM, _fold_text(prev, legacy, out_rows)) or "").strip()
        except Exception as exc:  # noqa: BLE001 - 余额不足 / 网络：同下（10 分钟内不再试）
            print(f"[hub_transcript] 摘要模型调用失败: {type(exc).__name__}")
            text = ""
        if text:
            from poc_pharma.shared import rx_scrub
            from poc_pharma.shared.rx_filter import filter_rx_price
            text = (await rx_scrub.scrub_text(filter_rx_price(text, "")[:SUMMARY_CAP])).strip()
            # 摘要会以「前情摘要·系统整理」回灌给每位同事——折进去的对话里有附件读取内容，外来文件里的注入话术可能被摘要模型照抄进来、
            # 换上「系统整理」的身份。回灌前过注入防护（命中就中和·不丢整份）。
            try:
                from poc_pharma.shared import injection_guard
                if injection_guard.scan(text, aggressive=True).risk != "none":
                    text = injection_guard.neutralize(text).strip()
            except Exception:  # noqa: BLE001 - 扫描坏了：宁可这次不写摘要（下一轮再折），不把没过防护的摘要存进去
                text = ""
        if not text:
            await r.set(lock + ":fail", "1", ex=600)      # 模型不可用：10 分钟内不再试（别每轮白打）
            return False
        covers = int(out_rows[-1]["id"]) if out_rows else after
        sid = await _backend.insert({"enterprise_id": eid, "user_id": uid, "conv_id": conv, "kind": "summary",
                                     "user_enc": _enc(text), "reply_enc": "", "speakers": "", "files_enc": "",
                                     "covers_upto": covers, "chars": len(text), "created_at": datetime.now(UTC)})
        try:   # 压缩期间会话被删了（删除时刻变了）→ 这份摘要折的是已删内容：当场删掉，删除按新时刻再执行一遍
            now_gone = await _backend.deleted_at(eid, uid, conv)
            if now_gone is not None and (gone_at is None or now_gone > gone_at):
                await _backend.delete_ids(eid, uid, [int(sid)])
                await _backend.delete_convs(eid, uid, [(conv, now_gone.timestamp() * 1000.0)])
                return False
        except Exception:  # noqa: BLE001 - 看不了删除记录：删会话那边的延时复删兜底
            pass
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[hub_transcript] 压缩失败(忽略): {type(exc).__name__}")
        return False
    finally:
        if got and r is not None:
            try:
                await r.delete(lock)
            except Exception:  # noqa: BLE001
                pass


# ── 删除 ────────────────────────────────────────────────────────────────────
def del_items(dels: Any) -> list[tuple[str, float]]:
    """删除墓碑 {会话号: 删除毫秒} → [(会话号, 客户端给的删除毫秒)]（最多 1000 条·会话号只留字母数字·坏值丢掉）。
    服务器记的删除时刻见 delete_convs（第一次见到取 max(客户端, 服务器此刻)）；别的存储按 effective_dels 取那个时刻删。"""
    if not isinstance(dels, dict):
        return []
    items: list[tuple[str, float]] = []
    for k, ts in list(dels.items())[:1000]:
        conv = re.sub(r"[^A-Za-z0-9]", "", str(k or ""))[:32]
        try:
            ms = float(ts)
        except (TypeError, ValueError):
            continue
        if conv and 0 < ms < 1e15:   # 排除 NaN / 无穷 / 荒唐值（1e15 毫秒≈三万年后）
            items.append((conv, ms))
    return items


async def effective_dels(eid: Any, uid: Any, dels: Any) -> dict[str, float]:
    """forget_convs 之后调：{会话号: 服务器记下的删除毫秒}（第一次见到这条墓碑时＝max(客户端, 服务器此刻)）——生成的文件、老底
    账按同一个删除时刻删。读不出删除记录 → 客户端给的（与原来一样）。永不抛。"""
    items = del_items(dels)
    out = {c: ms for c, ms in items}
    if eid is None or uid is None or not items:
        return out
    try:
        rec = await _backend.deleted_map(int(eid), int(uid))
    except Exception:  # noqa: BLE001
        return out
    for c, ms in items:
        at = rec.get(c)
        if isinstance(at, datetime):
            out[c] = max(ms, at.timestamp() * 1000.0)
    return out


async def forget_convs(eid: Any, uid: Any, dels: Any) -> int:
    """对话同步推上来的删除墓碑 {会话号: 删除毫秒} → 删本人这些会话在删除时刻之前的记录。返回删了几行；
    删失败 → -1（调用方据此下次再试）。永不抛。
    删除时刻：服务器第一次见到这条墓碑时＝max(客户端给的, 服务器此刻)（客户端时钟慢了会漏删·见 delete_convs）。"""
    try:
        if eid is None or uid is None or not isinstance(dels, dict):
            return 0
        items = del_items(dels)
        n = int(await _backend.delete_convs(int(eid), int(uid), items)) if items else 0
        _HIST_CACHE.set(None)
        return n
    except Exception as exc:  # noqa: BLE001
        print(f"[hub_transcript] 按会话删除失败(下次推送再试): {type(exc).__name__}")
        return -1


async def forget_user(user_id: int) -> int:
    """删除账户：这个人的全部对话记录。永不抛。"""
    try:
        return int(await _backend.delete_user(int(user_id)))
    except Exception as exc:  # noqa: BLE001
        print(f"[hub_transcript] 删除账户连带删记录失败: {type(exc).__name__}")
        return 0


async def purge_expired_for(eid: int | None, days: int) -> int:
    """企业保留期（convo_retention_days>0）/ Argus「一键删除超保存期聊天」：一起清过期记录。永不抛。
    eid=None＝本机全部（单租户客户机上 Argus 删 conversations 不分企业·这里同一范围）。"""
    try:
        if int(days) <= 0:
            return 0
        return int(await _backend.purge(int(eid) if eid is not None else None, int(days)))
    except Exception:  # noqa: BLE001
        return 0


__all__ = ["HUB_RE", "HONEST_RULE", "PRIORITY_RULE", "RULES", "MemBackend", "carry_candidates", "clear_files", "compose_user_text",
           "context_block", "del_items", "deleted_convs", "effective_dels", "enabled", "files_for_turn", "forget_convs", "forget_user", "in_scope", "is_deleted", "item_ok",
           "label_for", "label_pending", "load", "mark_cache", "maybe_compact", "note_upload", "parse",
           "prime_files", "purge_expired_for", "record_turn", "reread_candidates", "reread_slot",
           "split_context", "strip_label", "turn_context"]
