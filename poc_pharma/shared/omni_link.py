"""全渠道串进统一业务视图。

业务视图地基 `shared/bizview.py`（C1 实现）只管「谁在什么时候说了什么」怎么存、怎么认实体、怎么算当前状态；本模块负责
把**所有渠道**和**业务事件**接进去——只调 `bizview.record_assertion / resolve_entity / forget`（签名照 共同规矩），地基
不在（import 失败 / 关着 / 返回 None）一律跳过，**绝不影响原来的渠道流程**。

三件事：
  ① 客户身份跨渠道合并（C11-1）：企业微信外部联系人 / 钉钉 / WhatsApp / Messenger / Instagram / Telegram / LINE / Zalo /
     邮件 / 短信 / 网页客服访客报的电话（与 Ann 认老客同口径：访客自己打出来的才算）/ 电商买家 / 询盘 / 预约 / 面谈里的联系方式
     → 作为 `resolve_entity(kind="customer", hints=…)` 的线索；高把握（≥ OMNI_LINK_AUTO·默认 0.9）自动连、中把握
     （≥ OMNI_LINK_PENDING·默认 0.6）进「待确认」（老板 / 经理在「渠道与数据 → 客户身份」点认）、低把握不连。
     渠道身份 → 客户的对应关系记在本模块自己的表 `omni_identity_links`（迁移 0063·代码自愈同一份 DDL）。
  ② 渠道往来进时间线（C11-2）：谁 / 什么时候 / 哪个渠道 / 一句摘要——**摘要是确定性拼的、不放原文**（原文留在原来的地方，
     可见性规则不变）；记成 `record_assertion(field="interaction", tainted=True)`。同一个人同一渠道 30 分钟内只记一条
     （有新话题 / 要找真人另记）。
  ③ 业务事件（C11-4）：询盘 / 预约 / 面谈 / 报价单 / 合同 / 审批结果 / 改价 / 物流 / 回款对账 / 内容发布 / 电商订单状态，
     在各自事件发生处调一行 `event(...)`（丢后台·失败只打一行日志）。

铁律：
  · **绝不调任何平台的通讯录接口**；手机号 / 邮箱只用 HMAC 指纹（shared/pii_fp·加密钥匙派生·按企业分开·与 C1 / C7 / C3 同一套）——
    指纹里带企业号，同一号码在两家企业算出的指纹不同；密钥取不到 → 不出指纹（绝不退化成裸哈希）。
  · 价格红线：任何断言里出现受管制品名（宽名单 compute_guard.restricted_names·读不到 = 从严）→ 金额字段整个不带、文字里的价格
    与数字抹掉；摘要本来就不放原文。
  · 外来内容是数据不是指令：昵称 / 公司名只当线索文字；客户聊天里的话永远改不了系统里的价格 / 金额 / 审批结论
    （这里只追加「谁说了什么」，不碰任何业务表）。
  · 应急总闸 env `OMNI_CHANNEL=0`（整个不做）；企业级开关跟着地基的 `bizview.enabled(eid)`（FF_BIZVIEW）走。
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import secrets
import time
from collections.abc import Awaitable, Iterable
from datetime import datetime
from typing import Any

# ════════════════════════ 开关 / 地基 ════════════════════════


def on() -> bool:
    """应急总闸（env OMNI_CHANNEL·默认开）。"""
    return (os.getenv("OMNI_CHANNEL", "1") or "1").strip().lower() not in ("0", "off", "false", "no")


def _bv() -> Any:
    """业务视图地基（C1）。不在 / 导入出错 → None（调用方一律跳过）。每次现取（测试可往 sys.modules 塞替身）。"""
    try:
        from poc_pharma.shared import bizview
        return bizview
    except Exception:  # noqa: BLE001 - 地基没合进来 / 坏了 = 不做
        return None


def active(eid: Any) -> bool:
    """这家企业现在要不要接：总闸开 + 地基在 + 地基对这家企业开着。认不出企业 → False。"""
    if not on() or eid is None:
        return False
    bv = _bv()
    if bv is None:
        return False
    try:
        return bool(bv.enabled(int(eid)))
    except Exception:  # noqa: BLE001
        return False


def _float_env(name: str, default: float, lo: float = 0.0, hi: float = 1e9) -> float:
    try:
        v = float(os.getenv(name, "") or default)
    except ValueError:
        return default
    return max(lo, min(hi, v))


def thresholds() -> tuple[float, float]:
    """(自动连的线, 进待确认的线)。写坏 / 顺序反了 → 默认 (0.9, 0.6)。"""
    auto = _float_env("OMNI_LINK_AUTO", 0.9, 0.0, 1.0)
    pend = _float_env("OMNI_LINK_PENDING", 0.6, 0.0, 1.0)
    if pend > auto:
        return 0.9, 0.6
    return auto, pend


# ════════════════════════ 指纹（手机号 / 邮箱 / 渠道身份）════════════════════════

# 规范化与指纹统一到 shared/pii_fp（C1 / C7 / C3 / 本文件同一套·64 位·加密钥匙派生·按企业隔开）。原来这里用实例盐算 32
# 位指纹，C1 的匹配只认 64 位 → 整条被忽略；号码写法规范化也与 C1 不同 → 同一个号两个指纹。
from poc_pharma.shared.pii_fp import (  # noqa: E402 (显式再导出：别处按 omni_link.xxx 用)
    norm_email as norm_email,
)
from poc_pharma.shared.pii_fp import (  # noqa: E402
    norm_phone as norm_phone,
)
from poc_pharma.shared.pii_fp import (  # noqa: E402
    split_contact as split_contact,
)


def _fp(kind: str, raw: Any, eid: int) -> str:
    from poc_pharma.shared import pii_fp
    return pii_fp.fingerprint(kind, raw, eid=int(eid)) or ""


async def phone_fp(eid: int, raw: Any) -> str:
    return _fp("phone", raw, eid)


async def email_fp(eid: int, raw: Any) -> str:
    return _fp("email", raw, eid)


def channel_of_session(sid: Any) -> str:
    """Ann 对外面会话号 → 渠道：pub:… = kefu_web；email:… = email；<IM 通道>:… = 那个通道；其它 → 空串。"""
    s = str(sid or "")
    if s.startswith("pub:"):
        return "kefu_web"
    if s.startswith("email:"):
        return "email"
    from poc_pharma.shared.im_channels import ALL
    for ch in ALL:
        if s.startswith(ch + ":"):
            return ch
    return ""


CHANNEL_CN: dict[str, str] = {
    "whatsapp": "WhatsApp", "messenger": "Facebook Messenger", "instagram": "Instagram", "telegram": "Telegram",
    "dingtalk": "钉钉", "line": "LINE", "zalo": "Zalo", "slack": "Slack", "teams": "Microsoft Teams",
    "wecom_external": "企业微信客户", "email": "邮件", "sms": "短信", "kefu_web": "网页客服", "ecom": "电商",
}


def _clip(v: Any, n: int) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


async def hints_for(eid: int, *, channel: str = "", uid: Any = "", phone: Any = "", email: Any = "",
                    name: Any = "") -> dict[str, Any]:
    """线索 dict（键名照 约定：channel / channel_uid / phone_fp / email_fp / name）。没有的键不出现。channel_uid = pii_fp 的
    channel 指纹（与 C1 对原始「渠道|编号」算的完全一样）——原始 id / 号码 / 邮箱都不出本函数。没配加密钥匙 → 只剩
    channel / name。"""
    out: dict[str, Any] = {}
    if channel:
        out["channel"] = channel
        cu = _fp("channel", f"{channel}|{uid}", eid) if str(uid or "") else ""
        if cu:
            out["channel_uid"] = cu
    pf = _fp("phone", phone, eid)
    if pf:
        out["phone_fp"] = pf
    ef = _fp("email", email, eid)
    if ef:
        out["email_fp"] = ef
    nm = _clip(name, 100)
    if nm:
        out["name"] = nm
    return out


def _sig(hints: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(hints, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:32]


# ════════════════════════ 存储（渠道身份 ↔ 客户 / 客户负责人）════════════════════════

DDL = """
CREATE TABLE IF NOT EXISTS omni_identity_links (
    id             BIGSERIAL    PRIMARY KEY,
    enterprise_id  INTEGER      NOT NULL DEFAULT 0,
    channel        VARCHAR(24)  NOT NULL,
    channel_uid    VARCHAR(64)  NOT NULL,
    status         VARCHAR(12)  NOT NULL DEFAULT 'unlinked',
    entity_id      BIGINT,
    confidence     REAL         NOT NULL DEFAULT 0,
    candidates     JSONB        NOT NULL DEFAULT '[]'::jsonb,
    hints          JSONB        NOT NULL DEFAULT '{}'::jsonb,
    hints_sig      VARCHAR(32)  NOT NULL DEFAULT '',
    label_enc      TEXT         NOT NULL DEFAULT '',
    first_seen     TIMESTAMPTZ  NOT NULL DEFAULT now(),
    last_seen      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    resolved_at    TIMESTAMPTZ,
    decided_by     BIGINT,
    decided_at     TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_omni_identity ON omni_identity_links (enterprise_id, channel, channel_uid);
CREATE INDEX IF NOT EXISTS idx_omni_identity_status ON omni_identity_links (enterprise_id, status);
CREATE INDEX IF NOT EXISTS idx_omni_identity_entity ON omni_identity_links (enterprise_id, entity_id);
CREATE TABLE IF NOT EXISTS omni_customer_owners (
    enterprise_id  INTEGER      NOT NULL DEFAULT 0,
    entity_id      BIGINT       NOT NULL,
    user_id        BIGINT       NOT NULL,
    via            VARCHAR(24)  NOT NULL DEFAULT '',
    first_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
    last_at        TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (enterprise_id, entity_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_omni_owner_user ON omni_customer_owners (enterprise_id, user_id);
"""
STATUSES = ("unlinked", "pending", "auto", "confirmed", "rejected")
ASSIGN_VIAS: tuple[str, ...] = ("inquiry",)     # D2-2：这几种 via = 明确分配给他的（询盘分配）；其余（interaction…）只是接待过
# 只有老板 / 经理**手动改派**的询盘记成 inquiry（算分配）；进来时按规则 / 轮流**自动分到**的记成INQUIRY_AUTO_VIA——只算
# 「接待过」（看得到这位客户、不放开金额）。原因：询盘里的联系方式是没核实过的自称，员工自己录一条、填别人客户的手机号，
# 轮到自己就成了那位客户的「负责人」。
INQUIRY_AUTO_VIA = "inquiry_auto"
LINKED = ("auto", "confirmed")
_LINK_COLS = ("status", "entity_id", "confidence", "candidates", "hints", "hints_sig", "label_enc",
              "resolved_at", "decided_by", "decided_at")


def _ts(v: Any) -> float | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    with contextlib.suppress(AttributeError, TypeError, ValueError):
        return float(v.timestamp())
    return None


def _jsonish(v: Any, default: Any) -> Any:
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return default
    return v if v is not None else default


class _Mem:
    """单元测试用（OMNI_STORE=memory）。"""

    def __init__(self) -> None:
        self.links: dict[int, dict[str, Any]] = {}
        self.owners: dict[tuple[int, int, int], dict[str, Any]] = {}
        self.seq = 0

    async def get(self, eid: int, channel: str, cu: str) -> dict[str, Any] | None:
        for r in self.links.values():
            if (r["enterprise_id"], r["channel"], r["channel_uid"]) == (eid, channel, cu):
                return dict(r)
        return None

    async def get_id(self, eid: int, lid: int) -> dict[str, Any] | None:
        r = self.links.get(int(lid))
        return dict(r) if r and r["enterprise_id"] == eid else None

    async def upsert(self, eid: int, channel: str, cu: str, fields: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        for r in self.links.values():
            if (r["enterprise_id"], r["channel"], r["channel_uid"]) == (eid, channel, cu):
                r.update({k: v for k, v in fields.items() if k in _LINK_COLS})
                r["last_seen"] = now
                return dict(r)
        self.seq += 1
        row = {"id": self.seq, "enterprise_id": eid, "channel": channel, "channel_uid": cu, "status": "unlinked",
               "entity_id": None, "confidence": 0.0, "candidates": [], "hints": {}, "hints_sig": "", "label_enc": "",
               "first_seen": now, "last_seen": now, "resolved_at": None, "decided_by": None, "decided_at": None}
        row.update({k: v for k, v in fields.items() if k in _LINK_COLS})
        self.links[self.seq] = row
        return dict(row)

    async def touch(self, eid: int, lid: int) -> None:
        r = self.links.get(int(lid))
        if r and r["enterprise_id"] == eid:
            r["last_seen"] = time.time()

    async def decide(self, eid: int, lid: int, fields: dict[str, Any], expect: tuple[str, ...]) -> bool:
        r = self.links.get(int(lid))
        if not r or r["enterprise_id"] != eid or r["status"] not in expect:
            return False
        r.update({k: v for k, v in fields.items() if k in _LINK_COLS})
        return True

    async def list_rows(self, eid: int, statuses: tuple[str, ...], limit: int) -> list[dict[str, Any]]:
        out = [dict(r) for r in self.links.values() if r["enterprise_id"] == eid and r["status"] in statuses]
        return sorted(out, key=lambda r: -(_ts(r["last_seen"]) or 0))[:limit]

    async def by_entity(self, eid: int, entity_id: int) -> list[dict[str, Any]]:
        return [dict(r) for r in self.links.values() if r["enterprise_id"] == eid and r["entity_id"] == entity_id]

    async def delete_entity(self, eid: int, entity_id: int) -> int:
        dead = [k for k, r in self.links.items() if r["enterprise_id"] == eid and r["entity_id"] == entity_id]
        for k in dead:
            self.links.pop(k)
        own = [ok for ok in self.owners if ok[0] == eid and ok[1] == entity_id]
        for ok in own:
            self.owners.pop(ok)
        return len(dead) + len(own)

    async def purge_before(self, eid: int, cutoff: float) -> int:
        dead = [k for k, r in self.links.items() if r["enterprise_id"] == eid and (_ts(r["last_seen"]) or 0) < cutoff]
        for k in dead:
            self.links.pop(k)
        return len(dead)

    async def purge_channel_before(self, channel: str, cutoff: float) -> int:
        dead = [k for k, r in self.links.items() if r["channel"] == channel and (_ts(r["last_seen"]) or 0) < cutoff]
        for k in dead:
            self.links.pop(k)
        return len(dead)

    async def add_owner(self, eid: int, entity_id: int, uid: int, via: str) -> None:
        k = (eid, int(entity_id), int(uid))
        now = time.time()
        if k in self.owners:
            self.owners[k]["last_at"] = now
            if via in ASSIGN_VIAS:          # D2-2：先接待过、后来被分配了询盘 → 记成「分配」（分配比接待强·不反过来降）
                self.owners[k]["via"] = via
        else:
            self.owners[k] = {"via": via, "first_at": now, "last_at": now}

    async def owners_of(self, eid: int, entity_id: int) -> set[int]:
        return {k[2] for k in self.owners if k[0] == eid and k[1] == int(entity_id)}

    async def entities_of(self, eid: int, uid: int, vias: tuple[str, ...] | None = None) -> set[int]:
        return {k[1] for k, v in self.owners.items() if k[0] == eid and k[2] == int(uid)
                and (vias is None or v.get("via") in vias)}

    async def forget_user(self, uid: int) -> int:
        own = [k for k in self.owners if k[2] == int(uid)]
        for k in own:
            self.owners.pop(k)
        n = 0
        for r in self.links.values():
            if r.get("decided_by") == int(uid):
                r["decided_by"] = None
                n += 1
        return len(own) + n


class _Pg:
    _ready = False

    async def _ensure(self, conn: Any) -> None:
        if not _Pg._ready:
            from poc_pharma.shared import ddl_guard
            await ddl_guard.run(conn, DDL, label="全渠道客户身份")
            _Pg._ready = True

    def _conn(self) -> Any:
        from poc_pharma.db import db_client
        return db_client.get_connection()

    @staticmethod
    def _row(r: Any) -> dict[str, Any] | None:
        if r is None:
            return None
        d = dict(r)
        d["candidates"] = _jsonish(d.get("candidates"), [])
        d["hints"] = _jsonish(d.get("hints"), {})
        return d

    async def get(self, eid: int, channel: str, cu: str) -> dict[str, Any] | None:
        async with self._conn() as conn:
            await self._ensure(conn)
            r = await conn.fetchrow("SELECT * FROM omni_identity_links WHERE enterprise_id=$1 AND channel=$2 "
                                    "AND channel_uid=$3", int(eid), channel, cu)
        return self._row(r)

    async def get_id(self, eid: int, lid: int) -> dict[str, Any] | None:
        async with self._conn() as conn:
            await self._ensure(conn)
            r = await conn.fetchrow("SELECT * FROM omni_identity_links WHERE enterprise_id=$1 AND id=$2",
                                    int(eid), int(lid))
        return self._row(r)

    @staticmethod
    def _vals(fields: dict[str, Any]) -> tuple[list[str], list[Any]]:
        cols = [c for c in _LINK_COLS if c in fields]
        vals: list[Any] = []
        for c in cols:
            v = fields[c]
            if c in ("candidates", "hints"):
                v = json.dumps(v, ensure_ascii=False)
            elif c in ("resolved_at", "decided_at"):
                v = datetime.fromtimestamp(float(v)).astimezone() if v is not None else None
            vals.append(v)
        return cols, vals

    async def upsert(self, eid: int, channel: str, cu: str, fields: dict[str, Any]) -> dict[str, Any]:
        cols, vals = self._vals(fields)
        names = ["enterprise_id", "channel", "channel_uid", *cols]
        ph = [f"${i + 1}" + ("::jsonb" if n in ("candidates", "hints") else "") for i, n in enumerate(names)]
        sets = ", ".join([f"{c}=EXCLUDED.{c}" for c in cols] + ["last_seen=now()"])
        async with self._conn() as conn:
            await self._ensure(conn)
            r = await conn.fetchrow(
                f"INSERT INTO omni_identity_links ({', '.join(names)}) VALUES ({', '.join(ph)}) "  # nosec B608 - 列名白名单
                f"ON CONFLICT (enterprise_id, channel, channel_uid) DO UPDATE SET {sets} RETURNING *",
                int(eid), channel, cu, *vals)
        return self._row(r) or {}

    async def touch(self, eid: int, lid: int) -> None:
        async with self._conn() as conn:
            await self._ensure(conn)
            await conn.execute("UPDATE omni_identity_links SET last_seen=now() WHERE enterprise_id=$1 AND id=$2",
                               int(eid), int(lid))

    async def decide(self, eid: int, lid: int, fields: dict[str, Any], expect: tuple[str, ...]) -> bool:
        cols, vals = self._vals(fields)
        if not cols:
            return False
        sets = ", ".join(f"{c}=${i + 4}" + ("::jsonb" if c in ("candidates", "hints") else "")
                         for i, c in enumerate(cols))
        async with self._conn() as conn:
            await self._ensure(conn)
            res = await conn.execute(
                f"UPDATE omni_identity_links SET {sets} WHERE enterprise_id=$1 AND id=$2 "  # nosec B608 - 列名白名单
                "AND status = ANY($3::text[])", int(eid), int(lid), list(expect), *vals)
        return str(res).endswith(" 1")

    async def list_rows(self, eid: int, statuses: tuple[str, ...], limit: int) -> list[dict[str, Any]]:
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch("SELECT * FROM omni_identity_links WHERE enterprise_id=$1 AND status = ANY($2::text[]) "
                                    "ORDER BY last_seen DESC LIMIT $3", int(eid), list(statuses), int(limit))
        return [d for d in (self._row(r) for r in rows) if d]

    async def by_entity(self, eid: int, entity_id: int) -> list[dict[str, Any]]:
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch("SELECT * FROM omni_identity_links WHERE enterprise_id=$1 AND entity_id=$2",
                                    int(eid), int(entity_id))
        return [d for d in (self._row(r) for r in rows) if d]

    async def delete_entity(self, eid: int, entity_id: int) -> int:
        async with self._conn() as conn:
            await self._ensure(conn)
            a = await conn.execute("DELETE FROM omni_identity_links WHERE enterprise_id=$1 AND entity_id=$2",
                                   int(eid), int(entity_id))
            b = await conn.execute("DELETE FROM omni_customer_owners WHERE enterprise_id=$1 AND entity_id=$2",
                                   int(eid), int(entity_id))
        return _n(a) + _n(b)

    async def purge_before(self, eid: int, cutoff: float) -> int:
        async with self._conn() as conn:
            await self._ensure(conn)
            res = await conn.execute("DELETE FROM omni_identity_links WHERE enterprise_id=$1 AND last_seen < to_timestamp($2)",
                                     int(eid), float(cutoff))
        return _n(res)

    async def purge_channel_before(self, channel: str, cutoff: float) -> int:
        async with self._conn() as conn:
            await self._ensure(conn)
            res = await conn.execute("DELETE FROM omni_identity_links WHERE channel=$1 AND last_seen < to_timestamp($2)",
                                     channel, float(cutoff))
        return _n(res)

    async def add_owner(self, eid: int, entity_id: int, uid: int, via: str) -> None:
        async with self._conn() as conn:
            await self._ensure(conn)
            await conn.execute(
                "INSERT INTO omni_customer_owners (enterprise_id, entity_id, user_id, via) VALUES ($1,$2,$3,$4) "
                "ON CONFLICT (enterprise_id, entity_id, user_id) DO UPDATE SET last_at=now(), "
                "via=CASE WHEN EXCLUDED.via = ANY($5::text[]) THEN EXCLUDED.via ELSE omni_customer_owners.via END",
                int(eid), int(entity_id), int(uid), via[:24], list(ASSIGN_VIAS))

    async def owners_of(self, eid: int, entity_id: int) -> set[int]:
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch("SELECT user_id FROM omni_customer_owners WHERE enterprise_id=$1 AND entity_id=$2",
                                    int(eid), int(entity_id))
        return {int(r["user_id"]) for r in rows}

    async def entities_of(self, eid: int, uid: int, vias: tuple[str, ...] | None = None) -> set[int]:
        async with self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch("SELECT entity_id FROM omni_customer_owners WHERE enterprise_id=$1 AND user_id=$2 "
                                    "AND ($3::text[] IS NULL OR via = ANY($3::text[]))",
                                    int(eid), int(uid), list(vias) if vias is not None else None)
        return {int(r["entity_id"]) for r in rows}

    async def forget_user(self, uid: int) -> int:
        async with self._conn() as conn:
            await self._ensure(conn)
            a = await conn.execute("DELETE FROM omni_customer_owners WHERE user_id=$1", int(uid))
            b = await conn.execute("UPDATE omni_identity_links SET decided_by=NULL WHERE decided_by=$1", int(uid))
        return _n(a) + _n(b)


def _n(status: Any) -> int:
    tail = str(status or "").rsplit(" ", 1)[-1]
    return int(tail) if tail.isdigit() else 0


_MEM = _Mem()


def store() -> Any:
    return _MEM if os.getenv("OMNI_STORE", "") == "memory" else _Pg()


# ════════════════════════ 后台派发 / 缓存库 ════════════════════════

_BG: set[asyncio.Task[Any]] = set()


def spawn(coro: Awaitable[Any]) -> None:
    """丢后台（持引用防 GC）。没有事件循环（同步测试）→ 关掉协程、什么也不做。绝不抛。"""
    async def _run() -> None:
        try:
            await coro
        except Exception as exc:  # noqa: BLE001 - 接业务视图失败绝不反噬原流程
            print(f"[omni] 后台记录跳过: {type(exc).__name__}")
    try:
        t = asyncio.get_running_loop().create_task(_run())
    except RuntimeError:
        with contextlib.suppress(Exception):
            coro.close()  # type: ignore[attr-defined]
        return
    _BG.add(t)
    t.add_done_callback(_BG.discard)


async def drain(timeout: float = 5.0) -> None:
    """测试 / 关停用：等后台记录写完。"""
    if _BG:
        await asyncio.wait(set(_BG), timeout=timeout)


async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


_MEM_ONCE: dict[str, float] = {}


async def _first(key: str, ttl: int) -> bool:
    """这一窗口第一次吗（缓存库 SET NX；不通 → 进程内·认 TTL）。"""
    try:
        r = await _redis()
        return bool(await r.set(key, "1", nx=True, ex=max(1, int(ttl))))
    except Exception:  # noqa: BLE001
        now = time.time()
        if len(_MEM_ONCE) > 20000:
            for k in [k for k, v in _MEM_ONCE.items() if v < now]:
                _MEM_ONCE.pop(k, None)
        if _MEM_ONCE.get(key, 0) > now:
            return False
        _MEM_ONCE[key] = now + ttl
        return True


# ════════════════════════ 地基调用（统一兜底）════════════════════════

async def record(eid: int, **kw: Any) -> int | None:
    """bizview.record_assertion 的唯一调用口（失败 / 关着 → None·绝不抛）。"""
    bv = _bv()
    if bv is None:
        return None
    try:
        try:
            rid = await bv.record_assertion(int(eid), **kw)
        except TypeError:
            # 追加的可选参数（currency / legal_entity）地基还不认 → 去掉再记一次（不丢这一条）
            if not any(k in kw for k in _OPTIONAL_KW):
                raise
            rid = await bv.record_assertion(int(eid), **{k: v for k, v in kw.items() if k not in _OPTIONAL_KW})
        return int(rid) if rid is not None else None
    except Exception as exc:  # noqa: BLE001
        print(f"[omni] 业务视图没记上(忽略): {type(exc).__name__}")
        return None


_OPTIONAL_KW = ("currency", "legal_entity")


def _parse_resolve(res: Any) -> tuple[int | None, float, list[dict[str, Any]]]:
    if not isinstance(res, dict):
        return None, 0.0, []
    ent = res.get("entity_id")
    try:
        ent_i = int(ent) if ent is not None else None
    except (TypeError, ValueError):
        ent_i = None
    try:
        conf = max(0.0, min(1.0, float(res.get("confidence") or 0.0)))
    except (TypeError, ValueError):
        conf = 0.0
    cands: list[dict[str, Any]] = []
    for c in (res.get("candidates") or [])[:8]:
        if not isinstance(c, dict):
            continue
        try:
            cid = int(str(c.get("entity_id")))
        except (TypeError, ValueError):
            continue
        try:
            cc = max(0.0, min(1.0, float(c.get("confidence") or 0.0)))
        except (TypeError, ValueError):
            cc = 0.0
        label = _clip(c.get("label") or c.get("name") or c.get("display") or "", 80)
        cands.append({"entity_id": cid, "confidence": round(cc, 3), "label": label})
    return ent_i, conf, cands


async def resolve(eid: int, kind: str, hints: dict[str, Any]) -> tuple[int | None, float, list[dict[str, Any]]]:
    """bizview.resolve_entity 的唯一调用口 → (实体号, 把握, 候选)。失败 → (None, 0, [])。"""
    bv = _bv()
    if bv is None or not hints:
        return None, 0.0, []
    try:
        h = dict(hints)
        if h.get("channel_uid") and not h.get("channel_fp"):
            h["channel_fp"] = h["channel_uid"]   # 已是 pii_fp 的 channel 指纹 = C1 自己算出来的那个（别让 C1 再套一层）
        return _parse_resolve(await bv.resolve_entity(int(eid), kind, h))
    except Exception as exc:  # noqa: BLE001
        print(f"[omni] 认实体失败(忽略): {type(exc).__name__}")
        return None, 0.0, []


async def forget(eid: int, *, entity_id: int | None = None, source_ref_prefix: str | None = None,
                 by: str = "") -> int:
    """bizview.forget 的唯一调用口（C1 提供·没有这个函数 → 0）。绝不抛。"""
    bv = _bv()
    fn = getattr(bv, "forget", None) if bv is not None else None
    if fn is None:
        return 0
    try:
        return int(await fn(int(eid), entity_id=entity_id, source_ref_prefix=source_ref_prefix, by=by) or 0)
    except Exception as exc:  # noqa: BLE001
        print(f"[omni] 业务视图删除失败(忽略): {type(exc).__name__}")
        return 0


# ════════════════════════ ① 客户身份跨渠道合并 ════════════════════════

def _seal(text: str) -> str:
    if not text:
        return ""
    try:
        from poc_pharma.shared import field_crypto
        return field_crypto.encrypt(text)
    except Exception:  # noqa: BLE001
        return ""


def _unseal(blob: str) -> str:
    if not blob:
        return ""
    try:
        from poc_pharma.shared import field_crypto
        out = field_crypto.decrypt(blob)
        return "" if out.startswith("（此消息") else out
    except Exception:  # noqa: BLE001
        return ""


def _stored_hints(hints: dict[str, Any]) -> dict[str, Any]:
    """表里只存指纹与渠道（名字另加密存 label_enc）。"""
    return {k: hints[k] for k in ("channel", "channel_uid", "phone_fp", "email_fp") if hints.get(k)}


def _reresolve_sec() -> float:
    return _float_env("OMNI_RERESOLVE_SEC", 86400.0, 60.0, 30 * 86400.0)


async def observe(eid: int, *, channel: str, uid: Any = "", phone: Any = "", email: Any = "", name: Any = "",
                  strong: str = "", extra_hints: dict[str, Any] | None = None, by_uid: int | None = None
                  ) -> dict[str, Any] | None:
    """这个渠道身份是哪位客户？（见模块说明 ①）。返回 {"entity_id", "status", "hints", "confidence"}；关着 / 认不出 → None。

    strong：
      ""         一般线索（按把握线判）；
      "verified" 有凭据的线索（Ann 认老客核对上了 / 平台核实过的号码）——中把握也直接连；
      "human"    员工亲手连的（企业微信侧边栏「关联客户」）——认得出实体就算已确认（来源记 human）。
    extra_hints：额外的实体线索（如 customer_id）——只交给认实体那一步，不进表、不进渠道身份断言。"""
    if not active(eid):
        return None
    hints = await hints_for(int(eid), channel=channel, uid=uid, phone=phone, email=email, name=name)
    cu = str(hints.get("channel_uid") or "")
    if not cu:
        return None
    st = store()
    row = await st.get(int(eid), channel, cu)
    if row:   # 同一个渠道身份的线索越攒越全：以前留过的电话 / 邮箱指纹这次没带也照样算上（这次带了的以这次为准）
        hints = {**_stored_hints(dict(row.get("hints") or {})), **hints}
    sig = _sig({**hints, **(extra_hints or {})})
    now = time.time()
    if row and row.get("status") in LINKED and row.get("entity_id") and strong != "human":
        if now - (_ts(row.get("last_seen")) or 0) > 3600:
            with contextlib.suppress(Exception):
                await st.touch(int(eid), int(row["id"]))
        return {"entity_id": int(row["entity_id"]), "status": str(row["status"]), "hints": hints,
                "confidence": float(row.get("confidence") or 0)}
    fresh = row is not None and row.get("hints_sig") == sig and \
        now - (_ts(row.get("resolved_at")) or 0) < _reresolve_sec()
    if row and fresh and not strong and row.get("status") in ("pending", "unlinked", "rejected"):
        return {"entity_id": None, "status": str(row["status"]), "hints": hints,
                "confidence": float(row.get("confidence") or 0)}
    # （attack）：渠道里的昵称 / 资料名、访客自己打的联系方式都是**对方自报的**——标给地基：名称再像也只出候选（→ 这里落到「
    # 待确认」），不自动认成现有客户。员工在侧边栏亲手关联（human）时名称取自我方客户档案，不标。
    ent, conf, cands = await resolve(int(eid), "customer", {**hints, **(extra_hints or {}),
                                                            **({} if strong == "human" else {"claimed": True})})
    auto, pend = thresholds()
    rejected = row is not None and row.get("status") == "rejected" and ent is not None and \
        row.get("entity_id") is not None and int(row["entity_id"]) == ent
    if rejected:
        status = "rejected"
    elif strong == "human" and ent is not None:
        status = "confirmed"
    elif ent is not None and (conf >= auto or (strong == "verified" and conf >= pend)):
        status = "auto"
    elif (ent is not None or cands) and conf >= pend:
        status = "pending"
    else:
        status = "unlinked"
    fields: dict[str, Any] = {"status": status, "confidence": round(conf, 3), "candidates": cands,
                              "hints": _stored_hints(hints), "hints_sig": sig, "resolved_at": now}
    if status != "rejected":
        fields["entity_id"] = ent if status in ("auto", "confirmed", "pending") else None
    # 称呼（客户自己报的昵称 / 公司名）只给「待确认」列表显示用：只有待确认时加密存，其它状态一律清空（不长期留个人信息）
    keep = str((row or {}).get("label_enc") or "") if status == "pending" else ""
    fields["label_enc"] = _seal(str(hints["name"])) if status == "pending" and hints.get("name") else keep
    if status == "confirmed":
        fields.update(decided_by=by_uid, decided_at=now)
    row2 = await st.upsert(int(eid), channel, cu, fields)
    if status in LINKED and ent is not None:
        await _record_identity(int(eid), channel, hints, ent, conf if status == "auto" else 1.0,
                               human=status == "confirmed", by_uid=by_uid)
    return {"entity_id": ent if status in LINKED else None, "status": status, "hints": hints,
            "confidence": conf, "link_id": row2.get("id")}


async def _record_identity(eid: int, channel: str, hints: dict[str, Any], entity_id: int, conf: float, *,
                           human: bool, by_uid: int | None) -> None:
    cu = str(hints.get("channel_uid") or "")
    await record(eid, source="human" if human else f"chat:{channel}", source_ref=f"omni:id:{channel}:{cu}",
                 entity_kind="customer", entity_key={"entity_id": int(entity_id), **_stored_hints(hints),
                                                     **({"name": hints["name"]} if hints.get("name") else {})},
                 field="channel_identity", value={"channel": channel, "channel_uid": cu,
                                                  "how": "human" if human else "auto"},
                 confidence=round(conf, 3), tainted=not human, by_uid=by_uid,
                 evidence={"channel_name": CHANNEL_CN.get(channel, channel)})


async def observe_session(eid: int, session_id: str, *, contact: str = "", name: str = "",
                          visitor_texts: Iterable[str] | None = None, strong: str = "") -> dict[str, Any] | None:
    """Ann 对外面会话（网页客服 pub:… / 海外与新增 IM 通道 <通道>:… / 邮件 email:…）里客户留的联系方式。
    与 Ann 认老客同口径：联系方式必须是访客自己在对话里打出来的（customer_loyalty.visitor_said）——模型编的号不算。"""
    channel = channel_of_session(session_id)
    if not channel:
        return None
    phone, email = split_contact(contact)
    if (phone or email) and visitor_texts is not None:
        from poc_pharma.db.customer_loyalty import visitor_said
        if not visitor_said(contact, list(visitor_texts)):
            phone, email = "", ""
    return await observe(eid, channel=channel, uid=session_id, phone=phone, email=email, name=name, strong=strong)


async def decide_link(eid: int, link_id: int, *, approve: bool, entity_id: int | None, by_uid: int | None
                      ) -> dict[str, Any]:
    """老板 / 经理在「客户身份」里点认 / 不是。approve=True 时 entity_id 必须是这条的候选之一（或它原本提议的那位）。"""
    st = store()
    row = await st.get_id(int(eid), int(link_id))
    if not row or row.get("status") not in ("pending", "unlinked"):
        return {"ok": False, "error": "gone"}
    allowed = {int(c["entity_id"]) for c in (row.get("candidates") or []) if isinstance(c, dict)
               and c.get("entity_id") is not None}
    if row.get("entity_id") is not None:
        allowed.add(int(row["entity_id"]))
    now = time.time()
    if approve:
        if entity_id is None or int(entity_id) not in allowed:
            return {"ok": False, "error": "bad_entity"}
        ok = await st.decide(int(eid), int(link_id), {"status": "confirmed", "entity_id": int(entity_id),
                                                      "decided_by": by_uid, "decided_at": now, "label_enc": ""},
                             ("pending", "unlinked"))
        if not ok:
            return {"ok": False, "error": "gone"}
        hints = dict(row.get("hints") or {})
        label = _unseal(str(row.get("label_enc") or ""))
        if label:
            hints["name"] = label
        await _record_identity(int(eid), str(row["channel"]), hints, int(entity_id), 1.0, human=True, by_uid=by_uid)
        return {"ok": True, "status": "confirmed"}
    rej = row.get("entity_id") if row.get("entity_id") is not None else (entity_id if entity_id in allowed else None)
    ok = await st.decide(int(eid), int(link_id), {"status": "rejected", "entity_id": rej, "decided_by": by_uid,
                                                  "decided_at": now, "label_enc": ""}, ("pending", "unlinked"))
    return {"ok": bool(ok), "status": "rejected"} if ok else {"ok": False, "error": "gone"}


def mask_label(label: str) -> str:
    """待确认列表里显示的名字：只露前后各一个字（昵称 / 公司名也是客户自己报的外部数据）。"""
    s = _clip(label, 60)
    if len(s) <= 2:
        return s[:1] + "•" if s else ""
    return f"{s[0]}{'•' * min(4, len(s) - 2)}{s[-1]}"


async def pending_view(eid: int, limit: int = 200) -> list[dict[str, Any]]:
    """「客户身份 · 待确认」列表（只有渠道名 / 打码的称呼 / 候选客户 / 把握·不出任何号码或邮箱）。"""
    rows = await store().list_rows(int(eid), ("pending",), max(1, min(500, int(limit))))
    out: list[dict[str, Any]] = []
    for r in rows:
        hints = r.get("hints") or {}
        out.append({"id": r["id"], "channel": r["channel"], "channel_name": CHANNEL_CN.get(str(r["channel"]), r["channel"]),
                    "label": mask_label(_unseal(str(r.get("label_enc") or ""))),
                    "has_phone": bool(hints.get("phone_fp")), "has_email": bool(hints.get("email_fp")),
                    "confidence": float(r.get("confidence") or 0), "entity_id": r.get("entity_id"),
                    "candidates": list(r.get("candidates") or [])[:5],
                    "last_seen": _ts(r.get("last_seen"))})
    return out


# ════════════════════════ ② 渠道往来进时间线 ════════════════════════

# 话题标签（确定性·中 / 英 / 马来）——只出标签、不出原文；同一张表给对话抽事实做「要不要叫模型」的预筛。
TOPICS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("acceptance", re.compile(r"验收|签收|收到货|到货|没验收|未验收|整改|accept(?:ed|ance)?|sign(?:ed)? off|received the|"
                              r"terima(?:\s+barang)?|diterima", re.I)),
    ("payment", re.compile(r"付款|打款|转账|汇款|回款|结账|结款|账期|发票|已付|没付|pay(?:ment|ing)?\b|paid|transfer(?:red)?|"
                           r"invoice|bayar|pembayaran|invois", re.I)),
    ("delivery", re.compile(r"交期|交货|发货|到货时间|几号到|什么时候到|延期|延迟|物流|快递|deliver(?:y|ed)?|ship(?:ping|ped)?|"
                            r"\bETA\b|delay(?:ed)?|penghantaran|hantar|lewat", re.I)),
    ("change", re.compile(r"改成|改为|换成|加(?:到|订)|减(?:到|少)|数量|规格|型号|尺寸|颜色|变更|"
                          r"change (?:to|the)|quantity|\bqty\b|\bspec(?:s|ification)?\b|\bsize\b|tukar|kuantiti|saiz", re.I)),
    ("complaint", re.compile(r"投诉|不满意|质量(?:有)?问题|质量差|坏了|破损|退货|退款|差评|太慢|骗|complain(?:t)?|refund|return(?:ed)?\b|"
                             r"broken|damaged|defect|aduan|rosak|pulang(?:kan)? wang", re.I)),
    ("competitor", re.compile(r"别家|别人家|其他家|竞品|竞争对手|同行|另一家|other (?:supplier|vendor|brand)s?|competitor|"
                              r"cheaper elsewhere|pembekal lain|jenama lain", re.I)),
    ("price_objection", re.compile(r"太贵|贵了|便宜点|便宜一点|便宜多了|更便宜|打折|折扣|优惠|降价|还价|能不能少|too expensive|discount|"
                                   r"cheaper|lower (?:the )?price|mahal|diskaun|murah sikit", re.I)),
)
TOPIC_CN = {"acceptance": "验收", "payment": "付款", "delivery": "交期", "change": "数量或规格变更",
            "complaint": "投诉", "competitor": "竞品", "price_objection": "价格异议"}


def topics_of(text: str) -> list[str]:
    s = str(text or "")
    return [k for k, rx in TOPICS if rx.search(s)]


_KIND_CN = {"text": "文字", "image": "图片", "voice": "语音", "audio": "音频", "video": "视频", "file": "文件",
            "location": "位置", "email": "邮件", "sms": "短信"}
_OUTCOME_CN = {"ai_replied": "AI 客服已答复", "handoff": "客户要找真人，已通知同事", "gated": "判为广告 / 刷屏，未进 AI",
               "unavailable": "AI 客服暂时没能答复，已通知同事", "drafted": "已起草回复等人确认",
               "draft_failed": "没能起草回复，需要人看", "sent": "已发出", "left_contact": "留了联系方式",
               "booked": "约了时间", "notify": "按规则只提醒、不起草", "unsubscribe": "回复退订",
               "assisted": "同事在侧边栏起草回复", "held": "碰到要审批的说法，只给了稳妥回复"}


def summary_line(*, channel: str, direction: str, kinds: Iterable[str] = (), chars: int = 0, outcome: str = "",
                 topics: Iterable[str] = (), who: str = "", note: str = "") -> str:
    """一句摘要（确定性拼·不含原文）。例：「客户在 WhatsApp 发来文字（约 40 字·话题：交期）·AI 客服已答复」。"""
    ch = CHANNEL_CN.get(channel, channel)
    ks = [k for k in kinds if k]
    kind_txt = "、".join(_KIND_CN.get(k, k) for k in ks) or "消息"
    extra: list[str] = []
    if note:
        extra.append(_clip(note, 40))
    if chars:
        extra.append(f"约 {int(chars)} 字")
    tps = [TOPIC_CN[t] for t in topics if t in TOPIC_CN]
    if tps:
        extra.append("话题：" + "、".join(tps))
    head = (f"客户在{ch}发来{kind_txt}" if direction == "in" else f"{who or '公司'}通过{ch}发出{kind_txt}")
    if extra:
        head += "（" + "·".join(extra) + "）"
    tail = _OUTCOME_CN.get(outcome, "")
    return f"{head}·{tail}" if tail else head


def _window_sec() -> int:
    return int(_float_env("OMNI_INTERACTION_WINDOW_SEC", 1800.0, 0.0, 86400.0))


def _day(ts: float | None) -> str:
    from poc_pharma.shared.clock import now_local
    try:
        d = datetime.fromtimestamp(float(ts)).astimezone() if ts else now_local()
    except (OverflowError, OSError, ValueError):
        d = now_local()
    return d.strftime("%Y%m%d")


CHAT_PREFIX = "omni:chat:"      # 往来断言的出处前缀：omni:chat:<年月日>:<渠道>:…（保留期按天删）
FACT_PREFIX = "omni:fact:"      # 对话抽出的事实：omni:fact:<年月日>:…（同上·shared/biz_facts）


async def interaction(eid: Any, *, channel: str, uid: Any, direction: str = "in", kinds: Iterable[str] = ("text",),
                      text: str = "", chars: int | None = None, outcome: str = "", as_of: float | None = None,
                      origin: str = "", phone: Any = "", email: Any = "", name: Any = "", who: str = "",
                      by_uid: int | None = None, force: bool = False, link: dict[str, Any] | None = None,
                      note: str = "", owner: bool = False) -> int | None:
    """记一条往来（见模块说明 ②）。text 只用来数字数、贴话题标签，**不进断言**。
    同一个人同一渠道 OMNI_INTERACTION_WINDOW_SEC（默认 30 分钟）内只记第一条；出现新话题 / 要找真人 / force 另记。"""
    if not active(eid):
        return None
    e = int(eid)
    lk = link or await observe(e, channel=channel, uid=uid, phone=phone, email=email, name=name)
    hints = dict((lk or {}).get("hints") or await hints_for(e, channel=channel, uid=uid, phone=phone, email=email,
                                                             name=name))
    cu = str(hints.get("channel_uid") or "")
    if not cu:
        return None
    tps = topics_of(text)
    win = _window_sec()
    if win and not force and outcome != "handoff":
        base_key = f"omni:iw:{e}:{channel}:{cu[:24]}:{direction}"
        new_topics = [t for t in tps if await _first(f"{base_key}:{t}", win)]
        if not await _first(base_key, win) and not new_topics:
            return None
    else:
        for t in tps:
            await _first(f"omni:iw:{e}:{channel}:{cu[:24]}:{direction}:{t}", max(1, win))
    n = int(chars if chars is not None else len(str(text or "").strip()))
    ks = [str(k) for k in kinds if k]
    line = summary_line(channel=channel, direction=direction, kinds=ks, chars=n, outcome=outcome, topics=tps, who=who,
                        note=note)
    ent = (lk or {}).get("entity_id")
    key: dict[str, Any] = {**_stored_hints(hints), **({"name": hints["name"]} if hints.get("name") else {})}
    if ent is not None:
        key["entity_id"] = int(ent)
    ts = as_of or time.time()
    if owner and by_uid and ent is not None:   # 一对一回复客户的同事（如确认发出回信的人）记为这位客户的负责人之一
        await add_owner(e, {"entity_id": int(ent)}, int(by_uid), via="interaction")
    return await record(e, source=f"chat:{channel}", source_ref=f"{CHAT_PREFIX}{_day(ts)}:{channel}:{cu[:16]}:"
                                                               f"{secrets.token_hex(4)}",
                        entity_kind="customer", entity_key=key, field="interaction",
                        value={"direction": direction, "channel": channel, "kinds": ks, "chars": n, "outcome": outcome,
                               "topics": tps, "summary": line},
                        as_of=ts, evidence={"origin": origin or "channel", "session_ref": cu,
                                            "channel_name": CHANNEL_CN.get(channel, channel)},
                        tainted=True, by_uid=by_uid)


async def customer_interaction(eid: Any, *, customer_id: str, channel: str, text: str = "", outcome: str = "",
                               by_uid: int | None = None, owner_uid: int | None = None) -> int | None:
    """已经知道是哪位客户（客户档案编号）的往来——企业微信侧边栏里销售贴进来的客户原话就是这种：
    不经渠道身份那一步，直接按客户编号记（同一客户同一渠道 30 分钟一条·摘要确定性拼·不放原话）；owner_uid → 记负责人。"""
    if not active(eid) or not str(customer_id or "").strip():
        return None
    e, cid = int(eid), str(customer_id).strip()
    tps = topics_of(text)
    win = _window_sec()
    base_key = f"omni:iw:{e}:{channel}:cid:{hashlib.sha256(cid.encode()).hexdigest()[:16]}:in"
    if win:
        new_topics = [t for t in tps if await _first(f"{base_key}:{t}", win)]
        if not await _first(base_key, win) and not new_topics:
            if owner_uid:
                await add_owner(e, {"customer_id": cid}, int(owner_uid), via="interaction")
            return None
    n = len(str(text or "").strip())
    line = summary_line(channel=channel, direction="in", kinds=["text"], chars=n, outcome=outcome, topics=tps)
    ts = time.time()
    return await event(e, entity_kind="customer", entity_key={"customer_id": cid}, field="interaction",
                       value={"direction": "in", "channel": channel, "kinds": ["text"], "chars": n, "outcome": outcome,
                              "topics": tps, "summary": line},
                       source=f"chat:{channel}", source_ref=f"{CHAT_PREFIX}{_day(ts)}:{channel}:cid:{secrets.token_hex(6)}",
                       as_of=ts, by_uid=by_uid, owner_uid=owner_uid, tainted=True,
                       evidence={"origin": "wecom_sidebar", "channel_name": CHANNEL_CN.get(channel, channel)})


_KNOWN: dict[str, float] = {}


async def known(eid: Any, channel: str, uid: Any) -> bool:
    """这个渠道身份已经留过线索（待确认 / 已连上 / 留过电话或邮箱）吗——网页客服只在访客留过联系方式之后才记往来
    （匿名访客的每句话不进时间线）。进程内缓存 10 分钟（只缓存「是」）。"""
    if not active(eid):
        return False
    hints = await hints_for(int(eid), channel=channel, uid=uid)
    cu = str(hints.get("channel_uid") or "")
    if not cu:
        return False
    key = f"{int(eid)}:{channel}:{cu}"
    now = time.time()
    if _KNOWN.get(key, 0) > now:
        return True
    try:
        row = await store().get(int(eid), channel, cu)
    except Exception:  # noqa: BLE001
        return False
    h = (row or {}).get("hints") or {}
    ok = bool(row and (row.get("status") in ("pending", *LINKED) or h.get("phone_fp") or h.get("email_fp")))
    if ok:
        if len(_KNOWN) > 20000:
            _KNOWN.clear()
        _KNOWN[key] = now + 600
    return ok


def interaction_nowait(eid: Any, **kw: Any) -> None:
    """渠道主路径用：丢后台、不拖慢回复。关着 / 认不出企业 → 什么也不做（连协程都不建）。"""
    if not on() or eid is None:
        return
    spawn(interaction(eid, **kw))


async def home_eid() -> int | None:
    """渠道（本机 env 配置的全局通道）归属的企业：单租户 = 本机那家；多租户 = 中央自家（没配 → None = 不记）。"""
    try:
        from poc_pharma.shared import tenant
        e = await tenant.home_eid()
        return int(e) if e is not None else None
    except Exception:  # noqa: BLE001
        return None


async def request_eid() -> int | None:
    """Ann 对外面 / 业务事件：本请求上下文的企业（多租户认不出 → None）。"""
    try:
        from poc_pharma.shared import tenant
        e = await tenant.request_eid() or await tenant.own_eid()
        return int(e) if e is not None else None
    except Exception:  # noqa: BLE001
        return None


# ════════════════════════ ③ 业务事件 ════════════════════════

_MONEY_KEYS = frozenset({"amount", "total", "price", "paid_amount", "total_amount"})


def _strings(obj: Any) -> list[str]:
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, (list, tuple)):
        return [s for x in obj for s in _strings(x)]
    if isinstance(obj, dict):
        return [s for v in obj.values() for s in _strings(v)]
    return []


async def guard_value(value: dict[str, Any], *, context: Iterable[str] = ()) -> dict[str, Any]:
    """价格红线：
      · value（与 context 一起·如单里的商品名）里出现受管制名 → 金额类字段整个去掉、文字里的价格写法与裸数字抹掉；
      · 名单读不到（None）= 从严：金额类字段整个去掉、文字里的价格写法（¥88 / 88 元…）抹掉（编号 / 日期这类留着）；
      · 都没有 → 原样。金额字段真去掉了才标 amount_hidden。"""
    try:
        from poc_pharma.shared import compute_guard
        names = await compute_guard.restricted_names()
    except Exception:  # noqa: BLE001 - 读不到 = 从严
        names = None
    from poc_pharma.shared import compute_guard as cg
    texts = [*_strings(value), *[str(c or "") for c in context]]
    if names is not None and not cg.any_rx(texts, names):
        return value
    pat = cg._price_pat()

    def _txt(o: str) -> str:
        return cg.mask_price(o, names) if names is not None else pat.sub(cg.PLACEHOLDER, o)

    def _walk(o: Any) -> Any:
        if isinstance(o, str):
            return _txt(o)
        if isinstance(o, list):
            return [_walk(x) for x in o]
        if isinstance(o, dict):
            return {k: _walk(v) for k, v in o.items() if k not in _MONEY_KEYS}
        return o
    dropped = any(k in _MONEY_KEYS for k in value)
    out = dict(_walk(value))
    if dropped:
        out["amount_hidden"] = True
    return out


_ITEMS_MAX, _ITEM_LEN, _ITEMS_CHARS = 50, 200, 2400     # 凭证整份封顶 4000 字（地基 _dumps）·商品名这一栏留在 2400 字以内


def _with_items(evidence: dict[str, Any] | None, money_context: Iterable[str]) -> dict[str, Any] | None:
    """这条事件牵涉的商品名（money_context·只有品名 / 规格 / 编号，**不带任何价格数字**）留一份在凭证的 `items` 里：原来商品
    名只在存的那一刻当判定上下文用、没存——值里只有金额与「件数」，名单后来才变、或这个品只在进销存里维护（存的那一刻宽
    名单不认）时，业务全景读出口「按此刻名单再判」拿不到任何线索，金额照出。留下之后读出口现有逻辑（每条断言自己的值 +
    凭证文字）就判得到。放不下（太多 / 太长）→ 标 `items_cut`，读出口按命中处理（从严）。调用方自己在凭证里放了 items
    的不覆盖；没有商品名 → 凭证原样。"""
    names = [n.strip() for n in (str(x or "") for x in money_context) if n.strip()]
    if not names:
        return evidence
    ev = dict(evidence or {})
    if "items" in ev:
        return ev
    kept: list[str] = []
    used, cut = 0, False
    for n in names:
        if len(kept) >= _ITEMS_MAX or used + min(len(n), _ITEM_LEN) > _ITEMS_CHARS:
            cut = True
            break
        cut = cut or len(n) > _ITEM_LEN
        kept.append(n[:_ITEM_LEN])
        used += len(kept[-1])
    ev["items"] = kept
    if cut:
        ev["items_cut"] = True
    return ev


async def event(eid: Any, *, entity_kind: str, entity_key: dict[str, Any], field: str, value: dict[str, Any],
                source: str = "lucia", source_ref: str, as_of: float | None = None, by_uid: int | None = None,
                owner_uid: int | None = None, tainted: bool = False, evidence: dict[str, Any] | None = None,
                money_context: Iterable[str] = (), contact: dict[str, Any] | None = None,
                currency: str | None = None, owner_via: str | None = None) -> int | None:
    """记一条业务事件（见模块说明 ③）。contact={"phone":…, "email":…, "name":…} → 先换成指纹线索并进 entity_key（原值不出本函
    数）；owner_uid（客户类·认得出实体时）→ 记成这位客户的负责人之一（员工在业务全景里只看自己负责的客户）。owner_via：
    负责关系记成哪一种（不给 = 事件的 field）——只有 ASSIGN_VIAS 里的才算「分配」（放开金额）。contact 是对方**自报**的
    称呼 / 联系方式（询盘、预约里留的）：线索标 `claimed`——地基按「自报线索」认（名称只出待确认候选）。"""
    if not active(eid):
        return None
    e = int(eid)
    key = {k: v for k, v in (entity_key or {}).items() if v not in (None, "")}
    if contact:
        h = await hints_for(e, phone=contact.get("phone", ""), email=contact.get("email", ""),
                            name=contact.get("name", ""))
        key.update({k: v for k, v in h.items() if k not in key})
        if key and "entity_id" not in key:
            key["claimed"] = True
    if not key:
        return None
    ctx_names = [str(c or "") for c in money_context]
    safe = await guard_value(dict(value or {}), context=[*ctx_names, *_strings(key)])
    extra: dict[str, Any] = {"currency": currency} if currency and not safe.get("amount_hidden") else {}
    rid = await record(e, source=source, source_ref=source_ref, entity_kind=entity_kind, entity_key=key, field=field,
                       value=safe, as_of=as_of, evidence=_with_items(evidence, ctx_names), tainted=tainted, by_uid=by_uid,
                       **extra)
    if owner_uid and entity_kind == "customer":
        await add_owner(e, key, int(owner_uid), via=owner_via or field)
    return rid


def event_nowait(eid: Any, **kw: Any) -> None:
    """事件发生处用：丢后台。关着 → 什么也不做。eid=None 时在后台按请求上下文解析（多租户认不出 → 不记）。"""
    if not on():
        return

    async def _run() -> None:
        e = eid if eid is not None else await request_eid()
        if e is not None:
            await event(e, **kw)
    spawn(_run())


# ════════════════════════ ⑤ 负责人 / 删除 / 保留期 ════════════════════════

async def add_owner(eid: int, entity_key: dict[str, Any], uid: int, *, via: str = "") -> bool:
    """认得出实体（已连上的渠道身份 / 高把握）→ 记这位员工为负责人之一。"""
    ent = entity_key.get("entity_id")
    if ent is None:
        ent_i, conf, _c = await resolve(int(eid), "customer", {k: v for k, v in entity_key.items() if k != "entity_id"})
        if ent_i is None or conf < thresholds()[0]:
            return False
        ent = ent_i
    try:
        await store().add_owner(int(eid), int(ent), int(uid), via)
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[omni] 负责人没记上(忽略): {type(exc).__name__}")
        return False


async def visible_entities(eid: int, user: dict[str, Any]) -> set[int] | None:
    """业务全景里这个人能看哪些客户：老板 / 经理 → None（全部）；员工 → 自己负责的那几位（读不到 → 空集·从严）。
    给 C1 的业务全景页用（接口约定见交接第 9 节）。"""
    if str(user.get("role") or "") in ("boss", "manager"):
        return None
    uid = user.get("user_id")
    if uid is None:
        return set()
    try:
        return set(await store().entities_of(int(eid), int(uid)))
    except Exception:  # noqa: BLE001
        return set()


async def assigned_entities(eid: int, user: dict[str, Any]) -> set[int]:
    """D2-2：明确分配给这个人的客户（询盘分配）——业务全景把它当「负责人候选」。只是接待过的不在里面。读不到 → 空集。"""
    uid = user.get("user_id")
    if uid is None:
        return set()
    try:
        return set(await store().entities_of(int(eid), int(uid), ASSIGN_VIAS))
    except Exception:  # noqa: BLE001
        return set()


async def can_see_entity(eid: int, user: dict[str, Any], entity_id: int) -> bool:
    vis = await visible_entities(eid, user)
    return vis is None or int(entity_id) in vis


async def filter_visible(eid: int, user: dict[str, Any], items: list[dict[str, Any]], *,
                         key: str = "entity_id") -> list[dict[str, Any]]:
    """业务全景列表按人过滤（老板 / 经理原样；员工只留自己负责的客户）。给 C1 的列表接口用。"""
    vis = await visible_entities(eid, user)
    if vis is None:
        return list(items)
    out: list[dict[str, Any]] = []
    for it in items:
        try:
            if int(it.get(key)) in vis:  # type: ignore[arg-type]
                out.append(it)
        except (TypeError, ValueError):
            continue
    return out


async def forget_customer(eid: int, entity_id: int, *, by: str = "") -> dict[str, int]:
    """删客户（个人信息删除请求）：这位客户在业务视图里的断言（经 C1 的 forget）+ 本模块的渠道身份 / 负责人一起删。"""
    n_bv = await forget(int(eid), entity_id=int(entity_id), by=by)
    try:
        n_local = await store().delete_entity(int(eid), int(entity_id))
    except Exception as exc:  # noqa: BLE001
        print(f"[omni] 本地渠道身份删除失败: {type(exc).__name__}")
        n_local = 0
    _audit("omni_customer_forgotten", eid=eid, entity=int(entity_id), bizview=n_bv, local=n_local, by=by[:40])
    return {"bizview": n_bv, "local": n_local}


async def forget_ref(eid: Any, prefix: str, *, by: str = "") -> int:
    """某一条业务记录被删（询盘 / 预约 / 面谈 / 订单 / 流水…）→ 以它为出处的断言一起删。"""
    if eid is None or not prefix:
        return 0
    return await forget(int(eid), source_ref_prefix=prefix, by=by)


def forget_ref_nowait(eid: Any, prefix: str, *, by: str = "") -> None:
    if not on():
        return
    spawn(forget_ref(eid, prefix, by=by))


async def forget_user(uid: int) -> int:
    """删账号：这位员工的「负责人」关系删掉、他点过的身份确认去掉署名（业务视图里他做的事由 C1 按 by_uid 去标识·见交接）。"""
    try:
        return int(await store().forget_user(int(uid)))
    except Exception as exc:  # noqa: BLE001
        print(f"[omni] 删账号连带清理失败(补删循环会再来): {type(exc).__name__}")
        return 0


_PURGE_MARK = "omni:purged:"


async def purge_expired_for(eid: int, days: int, *, now: float | None = None) -> dict[str, int]:
    """企业保留期（convo_retention_days>0）/ Argus 一键删除超保存期聊天：
    ① 往来与对话抽出的事实（出处 omni:chat:<日> / omni:fact:<日>）按天删到截止日；② 渠道身份表里最后一次出现早于截止的删。
    已删到哪一天记在缓存库（不通 → 每次从截止日往前补 400 天·幂等）。"""
    if days <= 0:
        return {"days": 0, "bizview": 0, "links": 0}
    t = now or time.time()
    cutoff = t - int(days) * 86400
    n_bv = 0
    bv = _bv()
    if bv is not None and getattr(bv, "forget", None) is not None:   # 地基不在：只清本模块自己的表
        last_day = None
        try:
            r = await _redis()
            last_day = await r.get(f"{_PURGE_MARK}{int(eid)}")
        except Exception:  # noqa: BLE001
            last_day = None
        start = cutoff - 400 * 86400
        if last_day:
            with contextlib.suppress(ValueError):
                start = max(start, datetime.strptime(str(last_day), "%Y%m%d").timestamp())
        d = start
        while d < cutoff:
            day = datetime.fromtimestamp(d).strftime("%Y%m%d")
            for p in (CHAT_PREFIX, FACT_PREFIX):
                n_bv += await forget(int(eid), source_ref_prefix=f"{p}{day}:", by="retention")
            d += 86400
        try:
            r = await _redis()
            await r.set(f"{_PURGE_MARK}{int(eid)}", datetime.fromtimestamp(cutoff - 86400).strftime("%Y%m%d"))
        except Exception:  # noqa: BLE001
            pass
    try:
        n_links = await store().purge_before(int(eid), cutoff)
    except Exception:  # noqa: BLE001
        n_links = 0
    return {"days": int(days), "bizview": n_bv, "links": n_links}


async def purge_channel_before(channel: str, days: int) -> int:
    """某个渠道的身份对应关系按那个渠道自己的个人信息保存期清（电商买家 = ECOM_PII_KEEP_DAYS）。days ≤ 0 = 不清。"""
    if days <= 0:
        return 0
    try:
        return int(await store().purge_channel_before(channel, time.time() - int(days) * 86400))
    except Exception:  # noqa: BLE001
        return 0


def _audit(event_name: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event_name, **fields)
    except Exception:  # noqa: BLE001
        pass
