"""业务全景·存储：真库（asyncpg·ddl_guard 排队自愈建表）与内存替身同一套接口。

七张表（迁移 0061 / schema.sql / 本模块 DDL 三保险同一份·锁 test_c1_bizview_store）：
  bizview_entities   实体（客户 / 产品 / 订单 / 项目 / 合同 / 发票 / 回款）·merged_into = 人确认合并到哪个
  bizview_links      实体的硬编号（来源映射）·同一企业同一类同一编号只对到一个实体（唯一索引）
  bizview_relations  实体之间的归属（订单 → 客户 / 发票 → 合同…）
  bizview_assertions 断言账本：谁在什么时候说了什么（只追加·作废只打标记·只有「删客户 / 删账号 / 保留期到期」才真删）
  bizview_pending    待确认的实体对齐（中把握）·老板 / 经理一键合并或拆开
  bizview_rules      企业规矩（某一项以谁为准 / 某一步要什么凭证）
  bizview_settings   集团主体 / 来源映射 / 汇率表（C1-7）
  bizview_sync_state 内部来源同步的摘要（记录没变就不重复写）
所有表都带 enterprise_id（按企业清数据的 enterprise_wipe 自动纳入）；表之间不用外键（清数据按表名顺序删也不会卡）。
"""
from __future__ import annotations

import contextlib
import json
import re
import time
import zlib
from collections.abc import AsyncIterator
from typing import Any

MIGRATION = "0061_bizview.sql"

DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS bizview_entities ("
    " id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER NOT NULL DEFAULT 0, kind VARCHAR(16) NOT NULL,"
    " display_name VARCHAR(200) NOT NULL DEFAULT '', norm_name VARCHAR(200) NOT NULL DEFAULT '',"
    " core_name VARCHAR(200) NOT NULL DEFAULT '', owner_uid BIGINT, merged_into BIGINT,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_bizview_entities_name ON bizview_entities (enterprise_id, kind, core_name)",
    "CREATE INDEX IF NOT EXISTS idx_bizview_entities_owner ON bizview_entities (enterprise_id, owner_uid)",
    "CREATE TABLE IF NOT EXISTS bizview_links ("
    " id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER NOT NULL DEFAULT 0, entity_id BIGINT NOT NULL,"
    " kind VARCHAR(16) NOT NULL, key_type VARCHAR(24) NOT NULL, key_value VARCHAR(200) NOT NULL,"
    " source VARCHAR(40) NOT NULL DEFAULT '', linked_by VARCHAR(16) NOT NULL DEFAULT 'auto',"
    " confidence REAL NOT NULL DEFAULT 1, created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_bizview_links_key ON bizview_links (enterprise_id, kind, key_type, key_value)",
    "CREATE INDEX IF NOT EXISTS idx_bizview_links_entity ON bizview_links (entity_id)",
    "CREATE TABLE IF NOT EXISTS bizview_relations ("
    " enterprise_id INTEGER NOT NULL DEFAULT 0, child_id BIGINT NOT NULL, parent_id BIGINT NOT NULL,"
    " rel VARCHAR(24) NOT NULL DEFAULT 'customer', source VARCHAR(40) NOT NULL DEFAULT '',"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (enterprise_id, child_id, parent_id, rel))",
    "CREATE INDEX IF NOT EXISTS idx_bizview_rel_parent ON bizview_relations (enterprise_id, parent_id)",
    "CREATE TABLE IF NOT EXISTS bizview_assertions ("
    " id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER NOT NULL DEFAULT 0, entity_id BIGINT NOT NULL,"
    " source VARCHAR(40) NOT NULL, source_ref VARCHAR(160) NOT NULL DEFAULT '', field VARCHAR(80) NOT NULL,"
    " value_json TEXT NOT NULL DEFAULT 'null', value_fp VARCHAR(64) NOT NULL DEFAULT '',"
    " evidence_enc TEXT NOT NULL DEFAULT '', as_of TIMESTAMPTZ, confidence REAL,"
    " tainted BOOLEAN NOT NULL DEFAULT FALSE, masked BOOLEAN NOT NULL DEFAULT FALSE, by_uid BIGINT,"
    " legal_entity VARCHAR(32) NOT NULL DEFAULT '', currency VARCHAR(8) NOT NULL DEFAULT '',"
    " voided_at TIMESTAMPTZ, void_reason VARCHAR(120) NOT NULL DEFAULT '',"
    " recorded_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_bizview_assert_entity ON bizview_assertions (enterprise_id, entity_id, field, recorded_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_bizview_assert_src ON bizview_assertions (enterprise_id, source, source_ref)",
    "CREATE TABLE IF NOT EXISTS bizview_pending ("
    " id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER NOT NULL DEFAULT 0, kind VARCHAR(16) NOT NULL,"
    " entity_a BIGINT NOT NULL, entity_b BIGINT NOT NULL, score REAL NOT NULL DEFAULT 0,"
    " reasons TEXT NOT NULL DEFAULT '', status VARCHAR(12) NOT NULL DEFAULT 'pending',"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(), decided_at TIMESTAMPTZ, decided_by BIGINT)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_bizview_pending_pair ON bizview_pending (enterprise_id, entity_a, entity_b)",
    "CREATE INDEX IF NOT EXISTS idx_bizview_pending_status ON bizview_pending (enterprise_id, status, created_at DESC)",
    "CREATE TABLE IF NOT EXISTS bizview_rules ("
    " id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER NOT NULL DEFAULT 0, rule_json TEXT NOT NULL,"
    " status VARCHAR(12) NOT NULL DEFAULT 'active', created_by BIGINT,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(), updated_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE INDEX IF NOT EXISTS idx_bizview_rules_ent ON bizview_rules (enterprise_id, status)",
    "CREATE TABLE IF NOT EXISTS bizview_settings ("
    " enterprise_id INTEGER PRIMARY KEY, settings_json TEXT NOT NULL DEFAULT '{}', updated_by BIGINT,"
    " updated_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE TABLE IF NOT EXISTS bizview_sync_state ("
    " enterprise_id INTEGER NOT NULL DEFAULT 0, source_ref VARCHAR(160) NOT NULL,"
    " digest VARCHAR(64) NOT NULL DEFAULT '', updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " PRIMARY KEY (enterprise_id, source_ref))",
)
TABLES: tuple[str, ...] = ("bizview_entities", "bizview_links", "bizview_relations", "bizview_assertions",
                           "bizview_pending", "bizview_rules", "bizview_settings", "bizview_sync_state")
_A_COLS = ("id, enterprise_id, entity_id, source, source_ref, field, value_json, value_fp, evidence_enc, "
           "EXTRACT(EPOCH FROM as_of) AS as_of, confidence, tainted, masked, by_uid, legal_entity, currency, "
           "EXTRACT(EPOCH FROM voided_at) AS voided_at, void_reason, EXTRACT(EPOCH FROM recorded_at) AS recorded_at")
_E_COLS = ("id, enterprise_id, kind, display_name, norm_name, core_name, owner_uid, merged_into, "
           "EXTRACT(EPOCH FROM created_at) AS created_at, EXTRACT(EPOCH FROM updated_at) AS updated_at")


# 值里没有任何文字（纯数字 / 带引号的数字 / null / true / false）——判「这是什么品」用不上
_NO_TEXT = r'^("?-?[0-9][0-9.,]*"?|null|true|false)$'
_FP_KEY_TYPES = ("phone_fp", "email_fp", "channel_fp")


class TooManyError(RuntimeError):
    """一次只读查询超过了上限、没取全（调用方按「读不到」处理——价格红线判定用的数据宁可不用，不用半份）。"""


def _f(v: Any) -> float | None:
    return float(v) if v is not None else None


def _row(r: Any) -> dict[str, Any]:
    d = dict(r)
    for k in ("as_of", "voided_at", "recorded_at", "created_at", "updated_at", "decided_at"):
        if k in d:
            d[k] = _f(d[k])
    return d


# ── CRM 负责人说法：合并族 + 「别的来源的编号」（真库 / 内存库共用的纯函数）──────────────────────
def _root_in(merged: dict[int, int], i: int) -> int:
    cur = int(i)
    for _ in range(20):
        nxt = merged.get(cur)
        if not nxt:
            return cur
        cur = int(nxt)
    return cur


def owner_claim_families(claims: list[dict[str, Any]], merged: dict[int, int]) -> set[int]:
    """这些负责人说法所在客户的整个合并族（根 + 并进来的每一条）的实体编号——去读它们名下的编号用。"""
    roots = {_root_in(merged, int(c["entity_id"])) for c in claims}
    return roots | {i for i in merged if _root_in(merged, i) in roots}


OWNER_FOREIGN_LIMIT = 200000      # 读「别的系统记在这位客户 / 它名下单据上的东西」一次最多取这么多行；取满 = 没取全 → 从严
_NOT_OTHER = ("human",)      # human = 老板 / 经理在业务全景里的确认，不算「别的来源」


def other_source(src: Any) -> bool:
    """这个来源算不算「别的来源」（进销存 / 电商 / 银行流水 / 单据识别 / Lucia 自己 / 别的 CRM / 客户聊天 / 外部 AI 买家…）——
    只有人工确认（human）不算。聊天也算：聊天里提炼出的「客户对价格有异议」是钱类字段、只给负责人看。"""
    return bool(src) and str(src).split(":", 1)[0] not in _NOT_OTHER


def crm_echo(src: Any, field: Any) -> bool:
    """Lucia 把「刚写回 CRM 的那一下」照记一条（crm_writeback·来源 lucia·字段 deal:<商机号>:<阶段 / 金额 / 预计成交日>）——
    那是这家 CRM 自己商机的数，不算别的来源记上来的（否则负责人在 Lucia 里改一次自己商机的金额，就把自己的负责人说法搁置了）。
    全仓只有 CRM 回写会以 lucia 来源写 deal:* 字段。"""
    return str(src or "") == "lucia" and str(field or "").startswith("deal:")


def join_owner_claims(claims: list[dict[str, Any]], merged: dict[int, int], links: list[dict[str, Any]],
                      facts: list[dict[str, Any]] | None = None, kids: list[dict[str, Any]] | None = None, *,
                      overflow: bool = False) -> list[dict[str, Any]]:
    """每条说法补上 root 与「这位客户身上有没有别的系统的东西」三样（都按**整个合并族**算·都不含这条说法自己的来源）：
      · `mixed`：名下有不是这个 CRM 来源登记的**编号**（系统编号 / 进销存客户编码 / 税号 / 合同号…）。手机 / 邮箱 / 渠道身份指纹不算
        （接待、询盘都会登记）、对方自报登记的不算。
      · `foreign_fields`：别的来源直接记在这位客户身上的字段名（去重·是不是钱由调用方按字段分类判）——只凭名称 / 手机号挂上来、
        没带任何编号的对账单余额、导入的应收就在这里。
      · `foreign_kids`：这位客户名下有别的来源记的单据（订单 / 发票 / 回款…·归属关系的子对象上有别的来源的断言）——负责人看得到
        名下单据的金额。
    「别的来源」= 不是这条说法自己的 CRM、也不是人工确认（other_source）。
    facts = [{entity_id, source, field}]、kids = [{entity_id（父）, source}]：调用方读出来的原始行。overflow = 这两样没取全 → 一律按有（从严）。
    同一条 CRM 记录（来源 + 出处）在同一个根下先后记过两条 → 只留断言号大的那条。
    （兜底·不是钱的往来）另给三样原料，算不算「往来」由 bizview_owners 判：
      · `here`：别的来源记在**这条 CRM 记录所在的那一条实体**上的 [来源, 字段]（去重·不含人工确认与 CRM 回写留的那一笔）；
      · `elsewhere`：别的来源记在合并族里**其它实体**上的 [来源, 字段]——合并只有人点得出来，往来在并进来的那一条上 = 这层关系有人确认过；
      · `human_id`：整个合并族里有没有人工确认的渠道身份（客户身份里点认 / 侧边栏亲手关联·来源 human·字段 channel_identity）。"""
    foreign: dict[int, set[str]] = {}
    for lk in links:
        if str(lk.get("key_type") or "") in _FP_KEY_TYPES or str(lk.get("linked_by") or "") == "claimed":
            continue
        foreign.setdefault(_root_in(merged, int(lk["entity_id"])), set()).add(str(lk.get("source") or ""))
    said: dict[int, set[tuple[str, str]]] = {}
    at: dict[int, set[tuple[str, str]]] = {}          # 实体（不是根）→ 别的来源记在它身上的 (来源, 字段)
    human_ids: set[int] = set()                       # 有人工确认的渠道身份的根
    for f in facts or ():
        if str(f.get("source") or "") == "human" and str(f.get("field") or "") == "channel_identity":
            human_ids.add(_root_in(merged, int(f["entity_id"])))
        if other_source(f.get("source")) and not crm_echo(f.get("source"), f.get("field")):
            pair = (str(f["source"]), str(f.get("field") or ""))
            said.setdefault(_root_in(merged, int(f["entity_id"])), set()).add(pair)
            at.setdefault(int(f["entity_id"]), set()).add(pair)
    members: dict[int, list[int]] = {}                # 根 → 身上有别的来源东西的各条实体
    for ent_id in at:
        members.setdefault(_root_in(merged, ent_id), []).append(ent_id)
    child: dict[int, set[str]] = {}
    for k in kids or ():
        if other_source(k.get("source")):
            child.setdefault(_root_in(merged, int(k["entity_id"])), set()).add(str(k["source"]))
    best: dict[tuple[int, str, str], dict[str, Any]] = {}
    for c in claims:
        root = _root_in(merged, int(c["entity_id"]))
        src = str(c["source"])
        key = (root, src, str(c.get("source_ref") or ""))
        if key in best and int(best[key]["id"]) > int(c["id"]):
            continue
        best[key] = {"id": int(c["id"]), "entity_id": int(c["entity_id"]), "root": root, "source": src,
                     "source_ref": key[2], "value_json": c.get("value_json"), "confidence": c.get("confidence"),
                     "mixed": bool(foreign.get(root, set()) - {src}),
                     "foreign_fields": sorted({fl for sc, fl in said.get(root, set()) if sc != src}),
                     "foreign_kids": overflow or bool(child.get(root, set()) - {src}),
                     "here": sorted([sc, fl] for sc, fl in at.get(int(c["entity_id"]), set()) if sc != src),
                     "elsewhere": sorted([sc, fl] for sc, fl in {pr for e2 in members.get(root, ()) if e2 != int(c["entity_id"])
                                                                 for pr in at[e2]} if sc != src),
                     "human_id": root in human_ids}
    return list(best.values())


# ── 真库 ──────────────────────────────────────────────────────────────────────
class PgSession:
    def __init__(self, conn: Any) -> None:
        self.c = conn

    @contextlib.asynccontextmanager
    async def txn(self, eid: int, kind: str) -> AsyncIterator[None]:
        """同一企业的「认人 + 建实体 + 记编号」排队做（防两条并发各建一个同编号实体）。按企业一把锁（不按类型分：
        订单连带认客户时要同时动两类，分两把锁会有先后顺序相反的死锁）。kind 只为接口对称。"""
        async with self.c.transaction():
            await self.c.execute("SELECT pg_advisory_xact_lock($1, $2)", 0x42495A56,
                                 zlib.crc32(f"bizview|{int(eid)}".encode()) & 0x7FFFFFFF)
            yield

    async def get_entity(self, eid: int, id_: int) -> dict[str, Any] | None:
        r = await self.c.fetchrow(f"SELECT {_E_COLS} FROM bizview_entities WHERE enterprise_id=$1 AND id=$2", eid, id_)
        return _row(r) if r else None

    async def root(self, eid: int, id_: int) -> int:
        cur = int(id_)
        for _ in range(20):
            nxt = await self.c.fetchval("SELECT merged_into FROM bizview_entities WHERE enterprise_id=$1 AND id=$2", eid, cur)
            if not nxt:
                return cur
            cur = int(nxt)
        return cur

    async def family(self, eid: int, root: int) -> list[int]:
        rows = await self.c.fetch(
            "WITH RECURSIVE f(id) AS (SELECT $2::bigint UNION SELECT e.id FROM bizview_entities e JOIN f ON e.merged_into=f.id "
            "WHERE e.enterprise_id=$1) SELECT id FROM f LIMIT 500", eid, root)
        return [int(r["id"]) for r in rows]

    async def create_entity(self, eid: int, kind: str, display: str, norm: str, core: str,
                            owner_uid: int | None = None) -> int:
        return int(await self.c.fetchval(
            "INSERT INTO bizview_entities (enterprise_id, kind, display_name, norm_name, core_name, owner_uid) "
            "VALUES ($1,$2,$3,$4,$5,$6) RETURNING id", eid, kind, display[:200], norm[:200], core[:200], owner_uid))

    async def set_name(self, eid: int, id_: int, display: str, norm: str, core: str) -> None:
        await self.c.execute("UPDATE bizview_entities SET display_name=$3, norm_name=$4, core_name=$5, updated_at=now() "
                             "WHERE enterprise_id=$1 AND id=$2", eid, id_, display[:200], norm[:200], core[:200])

    async def touch(self, eid: int, id_: int) -> None:
        await self.c.execute("UPDATE bizview_entities SET updated_at=now() WHERE enterprise_id=$1 AND id=$2", eid, id_)

    async def find_key(self, eid: int, kind: str, key_type: str, key_value: str) -> int | None:
        v = await self.c.fetchval("SELECT entity_id FROM bizview_links WHERE enterprise_id=$1 AND kind=$2 AND key_type=$3 "
                                  "AND key_value=$4", eid, kind, key_type, key_value)
        return int(v) if v is not None else None

    async def keys_of(self, eid: int, ids: list[int]) -> list[dict[str, Any]]:
        rows = await self.c.fetch("SELECT entity_id, key_type, key_value, source, linked_by FROM bizview_links "
                                  "WHERE enterprise_id=$1 AND entity_id = ANY($2::bigint[])", eid, list(ids))
        return [dict(r) for r in rows]

    async def add_key(self, eid: int, entity_id: int, kind: str, key_type: str, key_value: str, source: str,
                      linked_by: str = "auto", confidence: float = 1.0) -> bool:
        r = await self.c.fetchval(
            "INSERT INTO bizview_links (enterprise_id, entity_id, kind, key_type, key_value, source, linked_by, confidence) "
            "VALUES ($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT (enterprise_id, kind, key_type, key_value) DO NOTHING RETURNING id",
            eid, entity_id, kind, key_type, key_value[:200], source[:40], linked_by[:16], float(confidence))
        return r is not None

    async def rebind_key(self, eid: int, kind: str, key_type: str, key_value: str, entity_id: int | None, source: str,
                         linked_by: str) -> bool:
        """把一把**只由 CRM 联系人资料登记的**手机 / 邮箱指纹改记：entity_id 给了 = 挪到那条实体名下；None = 原地改登记方式（可信
        来源确认了同一个号码）。别的登记（可信来源 / 对方自报 / 人工）一律挪不动——条件写在句子里。"""
        r = await self.c.fetchval(
            "UPDATE bizview_links SET entity_id = COALESCE($5, entity_id), source = $6, linked_by = $7 "
            "WHERE enterprise_id=$1 AND kind=$2 AND key_type=$3 AND key_value=$4 AND key_type IN ('phone_fp', 'email_fp') "
            "AND (linked_by = 'crm_contact' OR (linked_by = 'auto' AND source LIKE 'crm:%')) RETURNING id",
            eid, kind, key_type, key_value, entity_id, source[:40], linked_by[:16])
        return r is not None

    async def name_candidates(self, eid: int, kind: str, core: str, limit: int = 200) -> list[dict[str, Any]]:
        rows = await self.c.fetch(
            f"SELECT {_E_COLS} FROM bizview_entities WHERE enterprise_id=$1 AND kind=$2 "
            "AND core_name <> '' AND (left(core_name, 2) = left($3, 2) OR strpos(core_name, $3) > 0 OR strpos($3, core_name) > 0) "
            "ORDER BY updated_at DESC LIMIT $4", eid, kind, core, limit)
        return [_row(r) for r in rows]

    async def add_relation(self, eid: int, child: int, parent: int, rel: str, source: str) -> None:
        await self.c.execute("INSERT INTO bizview_relations (enterprise_id, child_id, parent_id, rel, source) "
                             "VALUES ($1,$2,$3,$4,$5) ON CONFLICT DO NOTHING", eid, child, parent, rel[:24], source[:40])

    async def parents(self, eid: int, ids: list[int]) -> list[dict[str, Any]]:
        rows = await self.c.fetch("SELECT child_id, parent_id, rel FROM bizview_relations WHERE enterprise_id=$1 "
                                  "AND child_id = ANY($2::bigint[])", eid, list(ids))
        return [dict(r) for r in rows]

    async def children(self, eid: int, ids: list[int]) -> list[dict[str, Any]]:
        rows = await self.c.fetch("SELECT child_id, parent_id, rel FROM bizview_relations WHERE enterprise_id=$1 "
                                  "AND parent_id = ANY($2::bigint[]) LIMIT 2000", eid, list(ids))
        return [dict(r) for r in rows]

    async def last_assertion(self, eid: int, ids: list[int], field: str, source: str, source_ref: str) -> dict[str, Any] | None:
        r = await self.c.fetchrow(
            f"SELECT {_A_COLS} FROM bizview_assertions WHERE enterprise_id=$1 AND entity_id = ANY($2::bigint[]) AND field=$3 "
            "AND source=$4 AND source_ref=$5 AND voided_at IS NULL ORDER BY recorded_at DESC, id DESC LIMIT 1",
            eid, list(ids), field, source, source_ref)
        return _row(r) if r else None

    async def insert_assertion(self, row: dict[str, Any]) -> int:
        return int(await self.c.fetchval(
            "INSERT INTO bizview_assertions (enterprise_id, entity_id, source, source_ref, field, value_json, value_fp, "
            "evidence_enc, as_of, confidence, tainted, masked, by_uid, legal_entity, currency) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,"
            "to_timestamp($9),$10,$11,$12,$13,$14,$15) RETURNING id",
            row["enterprise_id"], row["entity_id"], row["source"], row["source_ref"], row["field"], row["value_json"],
            row["value_fp"], row["evidence_enc"], row["as_of"], row["confidence"], row["tainted"], row["masked"],
            row["by_uid"], row["legal_entity"], row["currency"]))

    async def assertions(self, eid: int, ids: list[int], field: str | None = None, limit: int = 500,
                         include_void: bool = False) -> list[dict[str, Any]]:
        rows = await self.c.fetch(
            f"SELECT {_A_COLS} FROM bizview_assertions WHERE enterprise_id=$1 AND entity_id = ANY($2::bigint[]) "
            "AND ($3::text IS NULL OR field=$3) AND ($4 OR voided_at IS NULL) ORDER BY recorded_at DESC, id DESC LIMIT $5",
            eid, list(ids), field, include_void, limit)
        return [_row(r) for r in rows]

    async def ctx_rows(self, eid: int, ids: list[int], limit: int = 20000) -> list[dict[str, Any]]:
        """读出口价格红线复核用：这些实体的（字段, 来源, 值）去重清单——只要带文字的值（纯数字 / 空值判不出「这是什么品」·不取），
        不含作废的。只读。"""
        rows = await self.c.fetch(
            "SELECT DISTINCT entity_id, field, source, value_json FROM bizview_assertions WHERE enterprise_id=$1 "
            "AND entity_id = ANY($2::bigint[]) AND voided_at IS NULL AND value_json !~ $3 LIMIT $4",
            eid, list(ids), _NO_TEXT, limit)
        return [dict(r) for r in rows]

    async def masked_live(self, eid: int, ids: list[int]) -> list[dict[str, Any]]:
        """读出口价格红线复核用：这些实体上「存的时候就按价格红线抹掉、且没被同一出处更新的记录取代」的断言 → [{field, source}]。
        被取代的不算（名单读不到那一轮存成已抹、之后同一出处又记了一条没抹的 = 不再算数）。只读。"""
        rows = await self.c.fetch(
            "SELECT DISTINCT a.field, a.source FROM bizview_assertions a WHERE a.enterprise_id=$1 AND a.entity_id = ANY($2::bigint[]) "
            "AND a.voided_at IS NULL AND a.masked AND NOT EXISTS (SELECT 1 FROM bizview_assertions b WHERE "
            "b.enterprise_id=a.enterprise_id AND b.entity_id = ANY($2::bigint[]) AND b.field=a.field AND b.source=a.source "
            "AND b.source_ref=a.source_ref AND b.voided_at IS NULL AND b.id > a.id) LIMIT 200", eid, list(ids))
        return [dict(r) for r in rows]

    async def product_marks(self, eid: int, limit: int = 100000, fields: list[str] | None = None) -> list[dict[str, Any]]:
        """读出口价格红线复核用：产品实体的名称（__name__）/ 编号（__key__）/ 合并到谁（__merged__）+ 带文字的断言值。只读。
        fields：只取这些字段与 `custom:*` 自定义列的断言（判「这个品是不是受管制」只用得上基本信息）；不给 = 全部字段。
        三句各多取 1 行：任何一句超过 limit = 没取全 → 抛 TooManyError（调用方按「名单读不到」从严，原来是悄悄截断、漏
        掉的受管制品认不出来）。"""
        out: list[dict[str, Any]] = []
        cap = int(limit) + 1
        ents = await self.c.fetch("SELECT id, display_name, merged_into FROM bizview_entities WHERE enterprise_id=$1 "
                                  "AND kind='product' LIMIT $2", eid, cap)
        keys = await self.c.fetch("SELECT entity_id, key_value FROM bizview_links WHERE enterprise_id=$1 AND kind='product' "
                                  "AND key_type <> ALL($2::text[]) LIMIT $3", eid, list(_FP_KEY_TYPES), cap)
        vals = await self.c.fetch(
            "SELECT DISTINCT a.entity_id, a.field, a.source, a.value_json FROM bizview_assertions a JOIN bizview_entities e "
            "ON e.enterprise_id=a.enterprise_id AND e.id=a.entity_id WHERE a.enterprise_id=$1 AND e.kind='product' "
            "AND a.voided_at IS NULL AND a.value_json !~ $2 "
            "AND ($3::text[] IS NULL OR a.field = ANY($3::text[]) OR a.field LIKE 'custom:%') LIMIT $4",
            eid, _NO_TEXT, None if fields is None else list(fields), cap)
        if max(len(ents), len(keys), len(vals)) > int(limit):
            raise TooManyError("product_marks")
        for r in ents:
            out.append({"entity_id": int(r["id"]), "field": "__name__", "value": r["display_name"]})
            if r["merged_into"]:
                out.append({"entity_id": int(r["id"]), "field": "__merged__", "value": int(r["merged_into"])})
        for r in keys:
            out.append({"entity_id": int(r["entity_id"]), "field": "__key__", "value": r["key_value"]})
        for r in vals:
            out.append(dict(r))
        return out

    async def void(self, eid: int, source: str, prefix: str, reason: str) -> int:
        n = await self.c.fetchval(
            "WITH x AS (UPDATE bizview_assertions SET voided_at=now(), void_reason=$4 WHERE enterprise_id=$1 AND source=$2 "
            "AND starts_with(source_ref, $3) AND voided_at IS NULL RETURNING 1) SELECT count(*) FROM x",
            eid, source, prefix, reason[:120])
        return int(n or 0)

    async def delete_assertions(self, eid: int, ids: list[int] | None, prefix: str | None) -> int:
        if ids is not None:
            n = await self.c.fetchval("WITH x AS (DELETE FROM bizview_assertions WHERE enterprise_id=$1 AND "
                                      "entity_id = ANY($2::bigint[]) RETURNING 1) SELECT count(*) FROM x", eid, list(ids))
        else:
            n = await self.c.fetchval("WITH x AS (DELETE FROM bizview_assertions WHERE enterprise_id=$1 AND "
                                      "starts_with(source_ref, $2) RETURNING 1) SELECT count(*) FROM x", eid, prefix or "")
        return int(n or 0)

    async def delete_entities(self, eid: int, ids: list[int]) -> None:
        ids = list(ids)
        await self.c.execute("DELETE FROM bizview_links WHERE enterprise_id=$1 AND entity_id = ANY($2::bigint[])", eid, ids)
        await self.c.execute("DELETE FROM bizview_relations WHERE enterprise_id=$1 AND (child_id = ANY($2::bigint[]) "
                             "OR parent_id = ANY($2::bigint[]))", eid, ids)
        await self.c.execute("DELETE FROM bizview_pending WHERE enterprise_id=$1 AND (entity_a = ANY($2::bigint[]) "
                             "OR entity_b = ANY($2::bigint[]))", eid, ids)
        await self.c.execute("UPDATE bizview_entities SET merged_into=NULL WHERE enterprise_id=$1 AND merged_into = ANY($2::bigint[])",
                             eid, ids)
        await self.c.execute("DELETE FROM bizview_entities WHERE enterprise_id=$1 AND id = ANY($2::bigint[])", eid, ids)

    async def add_pending(self, eid: int, kind: str, a: int, b: int, score: float, reasons: str) -> bool:
        lo, hi = sorted((int(a), int(b)))
        r = await self.c.fetchval(
            "INSERT INTO bizview_pending (enterprise_id, kind, entity_a, entity_b, score, reasons) VALUES ($1,$2,$3,$4,$5,$6) "
            "ON CONFLICT (enterprise_id, entity_a, entity_b) DO NOTHING RETURNING id", eid, kind, lo, hi, float(score), reasons[:500])
        return r is not None

    async def list_pending(self, eid: int, status: str, limit: int) -> list[dict[str, Any]]:
        rows = await self.c.fetch(
            "SELECT id, kind, entity_a, entity_b, score, reasons, status, EXTRACT(EPOCH FROM created_at) AS created_at, "
            "EXTRACT(EPOCH FROM decided_at) AS decided_at, decided_by FROM bizview_pending WHERE enterprise_id=$1 "
            "AND ($2 = '' OR status=$2) ORDER BY created_at DESC LIMIT $3", eid, status, limit)
        return [_row(r) for r in rows]

    async def get_pending(self, eid: int, pid: int) -> dict[str, Any] | None:
        r = await self.c.fetchrow("SELECT id, kind, entity_a, entity_b, score, reasons, status FROM bizview_pending "
                                  "WHERE enterprise_id=$1 AND id=$2", eid, pid)
        return dict(r) if r else None

    async def pending_of(self, eid: int, ids: list[int]) -> list[dict[str, Any]]:
        """这些实体身上还挂着的「可能和另一条是同一个」（没处理的待确认）。询盘改派判「是不是新客户」用。只读。"""
        rows = await self.c.fetch(
            "SELECT id, entity_a, entity_b, score FROM bizview_pending WHERE enterprise_id=$1 AND status='pending' "
            "AND (entity_a = ANY($2::bigint[]) OR entity_b = ANY($2::bigint[])) LIMIT 20", eid, list(ids))
        return [dict(r) for r in rows]

    async def decide_pending(self, eid: int, pid: int, status: str, by: int | None) -> bool:
        r = await self.c.fetchval("UPDATE bizview_pending SET status=$3, decided_at=now(), decided_by=$4 WHERE enterprise_id=$1 "
                                  "AND id=$2 AND status='pending' RETURNING id", eid, pid, status, by)
        return r is not None

    async def mark_pair(self, eid: int, kind: str, a: int, b: int, status: str, by: int | None) -> None:
        lo, hi = sorted((int(a), int(b)))
        await self.c.execute(
            "INSERT INTO bizview_pending (enterprise_id, kind, entity_a, entity_b, score, reasons, status, decided_at, decided_by) "
            "VALUES ($1,$2,$3,$4,0,'',$5,now(),$6) ON CONFLICT (enterprise_id, entity_a, entity_b) DO UPDATE SET "
            "status=EXCLUDED.status, decided_at=now(), decided_by=EXCLUDED.decided_by", eid, kind, lo, hi, status, by)

    async def set_merged(self, eid: int, id_: int, into: int | None) -> None:
        await self.c.execute("UPDATE bizview_entities SET merged_into=$3, updated_at=now() WHERE enterprise_id=$1 AND id=$2",
                             eid, id_, into)

    async def clear_owner(self, uid: int) -> int:
        res = await self.c.execute("UPDATE bizview_entities SET owner_uid=NULL WHERE owner_uid=$1", int(uid))
        try:
            return int(str(res).rsplit(" ", 1)[-1])
        except ValueError:
            return 0

    async def set_owner(self, eid: int, id_: int, uid: int | None) -> None:
        await self.c.execute("UPDATE bizview_entities SET owner_uid=$3, updated_at=now() WHERE enterprise_id=$1 AND id=$2",
                             eid, id_, uid)

    async def insert_rule(self, eid: int, rule_json: str, by: int | None) -> int:
        return int(await self.c.fetchval("INSERT INTO bizview_rules (enterprise_id, rule_json, created_by) VALUES ($1,$2,$3) "
                                         "RETURNING id", eid, rule_json, by))

    async def list_rules(self, eid: int, status: str = "active") -> list[dict[str, Any]]:
        rows = await self.c.fetch(
            "SELECT id, rule_json, status, created_by, EXTRACT(EPOCH FROM created_at) AS created_at FROM bizview_rules "
            "WHERE enterprise_id=$1 AND ($2 = '' OR status=$2) ORDER BY id", eid, status)
        return [_row(r) for r in rows]

    async def set_rule_status(self, eid: int, rid: int, status: str) -> bool:
        r = await self.c.fetchval("UPDATE bizview_rules SET status=$3, updated_at=now() WHERE enterprise_id=$1 AND id=$2 "
                                  "AND status='active' RETURNING id", eid, rid, status)
        return r is not None

    async def get_settings(self, eid: int) -> dict[str, Any] | None:
        v = await self.c.fetchval("SELECT settings_json FROM bizview_settings WHERE enterprise_id=$1", eid)
        return json.loads(v) if v else None

    async def put_settings(self, eid: int, data: dict[str, Any], by: int | None) -> None:
        await self.c.execute(
            "INSERT INTO bizview_settings (enterprise_id, settings_json, updated_by) VALUES ($1,$2,$3) ON CONFLICT (enterprise_id) "
            "DO UPDATE SET settings_json=EXCLUDED.settings_json, updated_by=EXCLUDED.updated_by, updated_at=now()",
            eid, json.dumps(data, ensure_ascii=False), by)

    async def get_digests(self, eid: int, refs: list[str]) -> dict[str, str]:
        rows = await self.c.fetch("SELECT source_ref, digest FROM bizview_sync_state WHERE enterprise_id=$1 AND "
                                  "source_ref = ANY($2::text[])", eid, list(refs))
        return {str(r["source_ref"]): str(r["digest"]) for r in rows}

    async def put_digest(self, eid: int, ref: str, digest: str) -> None:
        await self.c.execute("INSERT INTO bizview_sync_state (enterprise_id, source_ref, digest) VALUES ($1,$2,$3) "
                             "ON CONFLICT (enterprise_id, source_ref) DO UPDATE SET digest=EXCLUDED.digest, updated_at=now()",
                             eid, ref[:160], digest)

    async def delete_digests(self, eid: int, prefix: str) -> None:
        await self.c.execute("DELETE FROM bizview_sync_state WHERE enterprise_id=$1 AND starts_with(source_ref, $2)", eid, prefix)

    async def search(self, eid: int, q_norm: str, q_code: str, kinds: list[str], limit: int) -> list[dict[str, Any]]:
        rows = await self.c.fetch(
            f"SELECT {_E_COLS} FROM bizview_entities e WHERE enterprise_id=$1 "
            "AND (cardinality($4::text[]) = 0 OR kind = ANY($4::text[])) AND ($2 = '' OR strpos(norm_name, $2) > 0 OR "
            "EXISTS (SELECT 1 FROM bizview_links l WHERE l.enterprise_id=e.enterprise_id AND l.entity_id=e.id AND $3 <> '' "
            "AND (l.key_value=$3 OR l.key_value LIKE '%|' || $3))) ORDER BY updated_at DESC LIMIT $5",
            eid, q_norm, q_code, list(kinds), limit)
        return [_row(r) for r in rows]

    async def recent(self, eid: int, kinds: list[str], limit: int) -> list[dict[str, Any]]:
        rows = await self.c.fetch(
            f"SELECT {_E_COLS} FROM bizview_entities WHERE enterprise_id=$1 AND merged_into IS NULL AND "
            "(cardinality($2::text[]) = 0 OR kind = ANY($2::text[])) ORDER BY updated_at DESC LIMIT $3", eid, list(kinds), limit)
        return [_row(r) for r in rows]

    async def page(self, eid: int, kind: str, after_us: int, after_id: int, limit: int) -> list[dict[str, Any]]:
        """按（更新时间微秒, 编号）从旧到新翻页（游标用整数微秒·不靠浮点比较）。"""
        rows = await self.c.fetch(
            f"SELECT {_E_COLS}, floor(EXTRACT(EPOCH FROM updated_at) * 1000000)::bigint AS upd_us FROM bizview_entities "
            "WHERE enterprise_id=$1 AND kind=$2 AND merged_into IS NULL "
            "AND (floor(EXTRACT(EPOCH FROM updated_at) * 1000000)::bigint, id) > ($3::bigint, $4::bigint) "
            "ORDER BY updated_at, id LIMIT $5", eid, kind, after_us, after_id, limit)
        return [_row(r) for r in rows]

    async def owner_claims(self, eid: int, limit: int = 20000) -> list[dict[str, Any]]:
        """CRM 同步来的「负责人」说法（D2-2）：作废的不算。
        按**每个实体、每个 CRM 来源、来源里的每一条记录**各取最新一条（原来是每个实体每个来源只留最新一条——后建的一条
        同名公司就把真负责人的说法盖掉了）。每条另带：`root`（合并后的根）、`id`（断言号·同一条记录先后记在合并前后两
        个实体上时取大的）、`confidence`、`mixed` / `foreign_fields` / `foreign_kids`（这位客户整个合并族身上有没有**
        别的系统**的编号 / 直接记在它身上的字段 / 名下的单据·见 join_owner_claims）。"""
        rows = await self.c.fetch(
            "SELECT DISTINCT ON (entity_id, source, source_ref) id, entity_id, source, source_ref, value_json, confidence "
            "FROM bizview_assertions WHERE enterprise_id=$1 AND field='owner' AND source LIKE 'crm:%' AND voided_at IS NULL "
            "ORDER BY entity_id, source, source_ref, recorded_at DESC, id DESC LIMIT $2", eid, limit)
        claims = [dict(r) for r in rows]
        if not claims:
            return []
        merged = {int(r["id"]): int(r["merged_into"]) for r in await self.c.fetch(
            "SELECT id, merged_into FROM bizview_entities WHERE enterprise_id=$1 AND merged_into IS NOT NULL", eid)}
        ids = sorted(owner_claim_families(claims, merged))
        # （与 R1 合并后）：除了编号，还要知道别的系统有没有把东西直接记在这位客户身上 / 它名下的单据上（只凭名称或手机号挂上来、
        # 不带任何编号的那些）。只有一个 CRM 来源时在库里就把它自己的行排掉（商机字段很多）。
        srcs = sorted({str(c["source"]) for c in claims})
        skip = srcs if len(srcs) == 1 else []
        facts = [dict(r) for r in await self.c.fetch(
            "SELECT DISTINCT entity_id, source, field FROM bizview_assertions WHERE enterprise_id=$1 "
            "AND entity_id = ANY($2::bigint[]) AND voided_at IS NULL AND source <> ALL($3::text[]) "
            "AND (source <> 'human' OR field = 'channel_identity') "      # R5：人工确认的行只取渠道身份（兜底判「有人确认过」用）
            "LIMIT $4", eid, ids, skip, OWNER_FOREIGN_LIMIT)]
        kids = [dict(r) for r in await self.c.fetch(
            "SELECT DISTINCT r.parent_id AS entity_id, a.source FROM bizview_relations r JOIN bizview_assertions a "
            "ON a.enterprise_id = r.enterprise_id AND a.entity_id = r.child_id WHERE r.enterprise_id=$1 "
            "AND r.parent_id = ANY($2::bigint[]) AND a.voided_at IS NULL AND a.source <> 'human' LIMIT $3",
            eid, ids, OWNER_FOREIGN_LIMIT)]
        return join_owner_claims(claims, merged, await self.keys_of(eid, ids), facts, kids,
                                 overflow=max(len(facts), len(kids)) >= OWNER_FOREIGN_LIMIT)

    async def entity_by_ref(self, eid: int, source: str, source_ref: str) -> int | None:
        """某来源某条记录（出处）记在哪个实体上（D2-1：查 CRM 时从对方的客户编号找到业务全景里的客户）。"""
        v = await self.c.fetchval(
            "SELECT entity_id FROM bizview_assertions WHERE enterprise_id=$1 AND source=$2 AND source_ref=$3 "
            "AND voided_at IS NULL ORDER BY id DESC LIMIT 1", eid, source, source_ref)
        return int(v) if v is not None else None

    async def owned_ids(self, eid: int, uid: int, name: str) -> set[int]:
        out = {int(r["id"]) for r in await self.c.fetch(
            "SELECT id FROM bizview_entities WHERE enterprise_id=$1 AND owner_uid=$2", eid, uid)}
        if name:
            try:
                cids = [str(r["customer_id"]) for r in await self.c.fetch(
                    "SELECT DISTINCT customer_id FROM orders WHERE sales_person=$1 LIMIT 5000", name)]
            except Exception:  # noqa: BLE001 - 没有订单表 / 列：按没有算
                cids = []
            if cids:
                out |= {int(r["entity_id"]) for r in await self.c.fetch(
                    "SELECT entity_id FROM bizview_links WHERE enterprise_id=$1 AND kind='customer' AND key_type='lucia_id' "
                    "AND key_value = ANY($2::text[])", eid, cids)}
        return out


class PgStore:
    _ready = False

    @contextlib.asynccontextmanager
    async def session(self) -> AsyncIterator[PgSession]:
        from poc_pharma.db.db_client import get_connection
        async with get_connection() as conn:
            if not PgStore._ready:
                from poc_pharma.shared import ddl_guard
                await ddl_guard.run(conn, DDL, label="业务全景")
                PgStore._ready = True
            yield PgSession(conn)


# ── 内存替身（单测 / 别的路测试用）──────────────────────────────────────────────
class MemState:
    def __init__(self) -> None:
        self.entities: dict[int, dict[str, Any]] = {}
        self.links: list[dict[str, Any]] = []
        self.relations: set[tuple[int, int, int, str]] = set()
        self.assertions: dict[int, dict[str, Any]] = {}
        self.pending: dict[int, dict[str, Any]] = {}
        self.rules: dict[int, dict[str, Any]] = {}
        self.settings: dict[int, dict[str, Any]] = {}
        self.digests: dict[tuple[int, str], str] = {}
        self.sales_person_customers: dict[str, set[str]] = {}
        self.seq = 0

    def next(self) -> int:
        self.seq += 1
        return self.seq


class MemSession:
    def __init__(self, st: MemState) -> None:
        self.s = st

    @contextlib.asynccontextmanager
    async def txn(self, eid: int, kind: str) -> AsyncIterator[None]:
        yield

    async def get_entity(self, eid: int, id_: int) -> dict[str, Any] | None:
        e = self.s.entities.get(int(id_))
        return dict(e) if e and e["enterprise_id"] == eid else None

    async def root(self, eid: int, id_: int) -> int:
        cur = int(id_)
        for _ in range(20):
            e = self.s.entities.get(cur)
            if not e or not e.get("merged_into"):
                return cur
            cur = int(e["merged_into"])
        return cur

    async def family(self, eid: int, root: int) -> list[int]:
        fam = {int(root)}
        changed = True
        while changed:
            changed = False
            for i, e in self.s.entities.items():
                if e["enterprise_id"] == eid and e.get("merged_into") in fam and i not in fam:
                    fam.add(i)
                    changed = True
        return sorted(fam)

    async def create_entity(self, eid: int, kind: str, display: str, norm: str, core: str,
                            owner_uid: int | None = None) -> int:
        i = self.s.next()
        now = time.time()
        self.s.entities[i] = {"id": i, "enterprise_id": eid, "kind": kind, "display_name": display[:200],
                              "norm_name": norm[:200], "core_name": core[:200], "owner_uid": owner_uid, "merged_into": None,
                              "created_at": now, "updated_at": now}
        return i

    async def set_name(self, eid: int, id_: int, display: str, norm: str, core: str) -> None:
        e = self.s.entities.get(int(id_))
        if e and e["enterprise_id"] == eid:
            e.update(display_name=display[:200], norm_name=norm[:200], core_name=core[:200], updated_at=time.time())

    async def touch(self, eid: int, id_: int) -> None:
        e = self.s.entities.get(int(id_))
        if e:
            e["updated_at"] = time.time() + self.s.seq * 1e-6

    async def find_key(self, eid: int, kind: str, key_type: str, key_value: str) -> int | None:
        for lk in self.s.links:
            if (lk["enterprise_id"], lk["kind"], lk["key_type"], lk["key_value"]) == (eid, kind, key_type, key_value):
                return int(lk["entity_id"])
        return None

    async def keys_of(self, eid: int, ids: list[int]) -> list[dict[str, Any]]:
        idset = {int(i) for i in ids}
        return [dict(lk) for lk in self.s.links if lk["enterprise_id"] == eid and lk["entity_id"] in idset]

    async def add_key(self, eid: int, entity_id: int, kind: str, key_type: str, key_value: str, source: str,
                      linked_by: str = "auto", confidence: float = 1.0) -> bool:
        if await self.find_key(eid, kind, key_type, key_value) is not None:
            return False
        self.s.links.append({"enterprise_id": eid, "entity_id": int(entity_id), "kind": kind, "key_type": key_type,
                             "key_value": key_value[:200], "source": source[:40], "linked_by": linked_by,
                             "confidence": confidence})
        return True

    async def rebind_key(self, eid: int, kind: str, key_type: str, key_value: str, entity_id: int | None, source: str,
                         linked_by: str) -> bool:
        for lk in self.s.links:
            if (lk["enterprise_id"], lk["kind"], lk["key_type"], lk["key_value"]) == (eid, kind, key_type, key_value):
                by = str(lk.get("linked_by") or "")
                if key_type not in ("phone_fp", "email_fp") or \
                        not (by == "crm_contact" or (by == "auto" and str(lk.get("source") or "").startswith("crm:"))):
                    return False
                if entity_id is not None:
                    lk["entity_id"] = int(entity_id)
                lk["source"], lk["linked_by"] = source[:40], linked_by[:16]
                return True
        return False

    async def name_candidates(self, eid: int, kind: str, core: str, limit: int = 200) -> list[dict[str, Any]]:
        out = [dict(e) for e in self.s.entities.values() if e["enterprise_id"] == eid and e["kind"] == kind
               and e["core_name"]
               and (e["core_name"][:2] == core[:2] or core in e["core_name"] or e["core_name"] in core)]
        return sorted(out, key=lambda e: -e["updated_at"])[:limit]

    async def add_relation(self, eid: int, child: int, parent: int, rel: str, source: str) -> None:
        self.s.relations.add((eid, int(child), int(parent), rel))

    async def parents(self, eid: int, ids: list[int]) -> list[dict[str, Any]]:
        idset = {int(i) for i in ids}
        return [{"child_id": c, "parent_id": p, "rel": r} for (e, c, p, r) in self.s.relations if e == eid and c in idset]

    async def children(self, eid: int, ids: list[int]) -> list[dict[str, Any]]:
        idset = {int(i) for i in ids}
        return [{"child_id": c, "parent_id": p, "rel": r} for (e, c, p, r) in self.s.relations if e == eid and p in idset]

    async def last_assertion(self, eid: int, ids: list[int], field: str, source: str, source_ref: str) -> dict[str, Any] | None:
        idset = {int(i) for i in ids}
        rows = [a for a in self.s.assertions.values() if a["enterprise_id"] == eid and a["entity_id"] in idset
                and a["field"] == field and a["source"] == source and a["source_ref"] == source_ref and not a["voided_at"]]
        return dict(max(rows, key=lambda a: a["id"])) if rows else None

    async def insert_assertion(self, row: dict[str, Any]) -> int:
        i = self.s.next()
        self.s.assertions[i] = {**row, "id": i, "voided_at": None, "void_reason": "",
                                "recorded_at": time.time() + i * 1e-6}
        return i

    async def assertions(self, eid: int, ids: list[int], field: str | None = None, limit: int = 500,
                         include_void: bool = False) -> list[dict[str, Any]]:
        idset = {int(i) for i in ids}
        rows = [dict(a) for a in self.s.assertions.values() if a["enterprise_id"] == eid and a["entity_id"] in idset
                and (field is None or a["field"] == field) and (include_void or not a["voided_at"])]
        return sorted(rows, key=lambda a: -a["id"])[:limit]

    async def ctx_rows(self, eid: int, ids: list[int], limit: int = 20000) -> list[dict[str, Any]]:
        idset = {int(i) for i in ids}
        seen: dict[tuple[int, str, str, str], dict[str, Any]] = {}
        for a in self.s.assertions.values():
            if a["enterprise_id"] == eid and a["entity_id"] in idset and not a["voided_at"] \
                    and not re.match(_NO_TEXT, a["value_json"] or "null"):
                seen.setdefault((a["entity_id"], a["field"], a["source"], a["value_json"]),
                                {"entity_id": a["entity_id"], "field": a["field"], "source": a["source"],
                                 "value_json": a["value_json"]})
        return list(seen.values())[:limit]

    async def masked_live(self, eid: int, ids: list[int]) -> list[dict[str, Any]]:
        idset = {int(i) for i in ids}
        latest: dict[tuple[str, str, str], dict[str, Any]] = {}
        for a in self.s.assertions.values():
            if a["enterprise_id"] == eid and a["entity_id"] in idset and not a["voided_at"]:
                k = (a["field"], a["source"], a["source_ref"])
                if k not in latest or a["id"] > latest[k]["id"]:
                    latest[k] = a
        return [{"field": a["field"], "source": a["source"]} for a in latest.values() if a["masked"]]

    async def product_marks(self, eid: int, limit: int = 100000, fields: list[str] | None = None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        prod = {i for i, e in self.s.entities.items() if e["enterprise_id"] == eid and e["kind"] == "product"}
        for i in sorted(prod):
            e = self.s.entities[i]
            out.append({"entity_id": i, "field": "__name__", "value": e.get("display_name") or ""})
            if e.get("merged_into"):
                out.append({"entity_id": i, "field": "__merged__", "value": int(e["merged_into"])})
        keys = [{"entity_id": lk["entity_id"], "field": "__key__", "value": lk["key_value"]} for lk in self.s.links
                if lk["enterprise_id"] == eid and lk["entity_id"] in prod and lk["key_type"] not in _FP_KEY_TYPES]
        want = None if fields is None else set(fields)
        vals = [r for r in await self.ctx_rows(eid, sorted(prod), 10 ** 9)
                if want is None or r["field"] in want or str(r["field"]).startswith("custom:")]
        if max(len(prod), len(keys), len(vals)) > int(limit):       # 与真库同口径：任何一句没取全 = 抛
            raise TooManyError("product_marks")
        return out + keys + vals

    async def void(self, eid: int, source: str, prefix: str, reason: str) -> int:
        n = 0
        for a in self.s.assertions.values():
            if a["enterprise_id"] == eid and a["source"] == source and a["source_ref"].startswith(prefix) and not a["voided_at"]:
                a["voided_at"], a["void_reason"] = time.time(), reason[:120]
                n += 1
        return n

    async def delete_assertions(self, eid: int, ids: list[int] | None, prefix: str | None) -> int:
        idset = {int(i) for i in ids} if ids is not None else None
        dead = [k for k, a in self.s.assertions.items() if a["enterprise_id"] == eid and (
            (idset is not None and a["entity_id"] in idset) or (idset is None and a["source_ref"].startswith(prefix or "")))]
        for k in dead:
            del self.s.assertions[k]
        return len(dead)

    async def delete_entities(self, eid: int, ids: list[int]) -> None:
        idset = {int(i) for i in ids}
        self.s.links = [lk for lk in self.s.links if not (lk["enterprise_id"] == eid and lk["entity_id"] in idset)]
        self.s.relations = {r for r in self.s.relations if not (r[0] == eid and (r[1] in idset or r[2] in idset))}
        for k in [k for k, p in self.s.pending.items() if p["enterprise_id"] == eid and
                  (p["entity_a"] in idset or p["entity_b"] in idset)]:
            del self.s.pending[k]
        for e in self.s.entities.values():
            if e["enterprise_id"] == eid and e.get("merged_into") in idset:
                e["merged_into"] = None
        for i in idset:
            self.s.entities.pop(i, None)

    async def add_pending(self, eid: int, kind: str, a: int, b: int, score: float, reasons: str) -> bool:
        lo, hi = sorted((int(a), int(b)))
        if any(p["enterprise_id"] == eid and p["entity_a"] == lo and p["entity_b"] == hi for p in self.s.pending.values()):
            return False
        i = self.s.next()
        self.s.pending[i] = {"id": i, "enterprise_id": eid, "kind": kind, "entity_a": lo, "entity_b": hi, "score": score,
                             "reasons": reasons[:500], "status": "pending", "created_at": time.time(),
                             "decided_at": None, "decided_by": None}
        return True

    async def list_pending(self, eid: int, status: str, limit: int) -> list[dict[str, Any]]:
        rows = [dict(p) for p in self.s.pending.values() if p["enterprise_id"] == eid and (not status or p["status"] == status)]
        return sorted(rows, key=lambda p: -p["id"])[:limit]

    async def get_pending(self, eid: int, pid: int) -> dict[str, Any] | None:
        p = self.s.pending.get(int(pid))
        return dict(p) if p and p["enterprise_id"] == eid else None

    async def pending_of(self, eid: int, ids: list[int]) -> list[dict[str, Any]]:
        idset = {int(i) for i in ids}
        return [{"id": p["id"], "entity_a": p["entity_a"], "entity_b": p["entity_b"], "score": p["score"]}
                for p in self.s.pending.values() if p["enterprise_id"] == eid and p["status"] == "pending"
                and (p["entity_a"] in idset or p["entity_b"] in idset)][:20]

    async def decide_pending(self, eid: int, pid: int, status: str, by: int | None) -> bool:
        p = self.s.pending.get(int(pid))
        if not p or p["enterprise_id"] != eid or p["status"] != "pending":
            return False
        p.update(status=status, decided_at=time.time(), decided_by=by)
        return True

    async def mark_pair(self, eid: int, kind: str, a: int, b: int, status: str, by: int | None) -> None:
        lo, hi = sorted((int(a), int(b)))
        for p in self.s.pending.values():
            if p["enterprise_id"] == eid and p["entity_a"] == lo and p["entity_b"] == hi:
                p.update(status=status, decided_at=time.time(), decided_by=by)
                return
        await self.add_pending(eid, kind, lo, hi, 0, "")
        await self.mark_pair(eid, kind, lo, hi, status, by)

    async def set_merged(self, eid: int, id_: int, into: int | None) -> None:
        e = self.s.entities.get(int(id_))
        if e and e["enterprise_id"] == eid:
            e["merged_into"] = into

    async def clear_owner(self, uid: int) -> int:
        hit = [e for e in self.s.entities.values() if e.get("owner_uid") == int(uid)]
        for e in hit:
            e["owner_uid"] = None
        return len(hit)

    async def set_owner(self, eid: int, id_: int, uid: int | None) -> None:
        e = self.s.entities.get(int(id_))
        if e and e["enterprise_id"] == eid:
            e["owner_uid"] = uid

    async def insert_rule(self, eid: int, rule_json: str, by: int | None) -> int:
        i = self.s.next()
        self.s.rules[i] = {"id": i, "enterprise_id": eid, "rule_json": rule_json, "status": "active", "created_by": by,
                           "created_at": time.time()}
        return i

    async def list_rules(self, eid: int, status: str = "active") -> list[dict[str, Any]]:
        return [dict(r) for k, r in sorted(self.s.rules.items()) if r["enterprise_id"] == eid
                and (not status or r["status"] == status)]

    async def set_rule_status(self, eid: int, rid: int, status: str) -> bool:
        r = self.s.rules.get(int(rid))
        if not r or r["enterprise_id"] != eid or r["status"] != "active":
            return False
        r["status"] = status
        return True

    async def get_settings(self, eid: int) -> dict[str, Any] | None:
        v = self.s.settings.get(eid)
        return json.loads(json.dumps(v)) if v is not None else None

    async def put_settings(self, eid: int, data: dict[str, Any], by: int | None) -> None:
        self.s.settings[eid] = json.loads(json.dumps(data))

    async def get_digests(self, eid: int, refs: list[str]) -> dict[str, str]:
        return {r: self.s.digests[(eid, r)] for r in refs if (eid, r) in self.s.digests}

    async def put_digest(self, eid: int, ref: str, digest: str) -> None:
        self.s.digests[(eid, ref)] = digest

    async def delete_digests(self, eid: int, prefix: str) -> None:
        for k in [k for k in self.s.digests if k[0] == eid and k[1].startswith(prefix)]:
            del self.s.digests[k]

    async def search(self, eid: int, q_norm: str, q_code: str, kinds: list[str], limit: int) -> list[dict[str, Any]]:
        hits = {lk["entity_id"] for lk in self.s.links if lk["enterprise_id"] == eid and q_code
                and (lk["key_value"] == q_code or lk["key_value"].endswith("|" + q_code))}
        out = [dict(e) for e in self.s.entities.values() if e["enterprise_id"] == eid
               and (not kinds or e["kind"] in kinds) and (not q_norm or q_norm in e["norm_name"] or e["id"] in hits)]
        return sorted(out, key=lambda e: -e["updated_at"])[:limit]

    async def recent(self, eid: int, kinds: list[str], limit: int) -> list[dict[str, Any]]:
        out = [dict(e) for e in self.s.entities.values() if e["enterprise_id"] == eid and not e.get("merged_into")
               and (not kinds or e["kind"] in kinds)]
        return sorted(out, key=lambda e: -e["updated_at"])[:limit]

    async def page(self, eid: int, kind: str, after_us: int, after_id: int, limit: int) -> list[dict[str, Any]]:
        out = [dict(e, upd_us=int(e["updated_at"] * 1_000_000)) for e in self.s.entities.values()
               if e["enterprise_id"] == eid and e["kind"] == kind and not e.get("merged_into")]
        out = [e for e in out if (e["upd_us"], e["id"]) > (after_us, after_id)]
        return sorted(out, key=lambda e: (e["upd_us"], e["id"]))[:limit]

    async def owner_claims(self, eid: int, limit: int = 20000) -> list[dict[str, Any]]:
        best: dict[tuple[int, str, str], dict[str, Any]] = {}
        for a in self.s.assertions.values():
            if a["enterprise_id"] == eid and a["field"] == "owner" and str(a["source"]).startswith("crm:") and not a["voided_at"]:
                k = (int(a["entity_id"]), str(a["source"]), str(a.get("source_ref") or ""))
                if k not in best or a["id"] > best[k]["id"]:
                    best[k] = a
        claims = [{"id": a["id"], "entity_id": k[0], "source": k[1], "source_ref": k[2], "value_json": a["value_json"],
                   "confidence": a.get("confidence")} for k, a in list(best.items())[:limit]]
        merged = {int(i): int(e["merged_into"]) for i, e in self.s.entities.items()
                  if e["enterprise_id"] == eid and e.get("merged_into")}
        ids = sorted(owner_claim_families(claims, merged))
        idset = set(ids)
        live = [a for a in self.s.assertions.values() if a["enterprise_id"] == eid and not a["voided_at"]]
        facts = [{"entity_id": int(a["entity_id"]), "source": str(a["source"]), "field": str(a["field"])}
                 for a in live if int(a["entity_id"]) in idset]
        parent_of: dict[int, set[int]] = {}
        for (e, c, pa, _r) in self.s.relations:
            if e == eid and int(pa) in idset:
                parent_of.setdefault(int(c), set()).add(int(pa))
        kids = [{"entity_id": pa, "source": str(a["source"])} for a in live for pa in parent_of.get(int(a["entity_id"]), ())]
        return join_owner_claims(claims, merged, await self.keys_of(eid, ids), facts, kids)

    async def entity_by_ref(self, eid: int, source: str, source_ref: str) -> int | None:
        rows = [a for a in self.s.assertions.values() if a["enterprise_id"] == eid and a["source"] == source
                and a["source_ref"] == source_ref and not a["voided_at"]]
        return int(max(rows, key=lambda a: a["id"])["entity_id"]) if rows else None

    async def owned_ids(self, eid: int, uid: int, name: str) -> set[int]:
        out = {i for i, e in self.s.entities.items() if e["enterprise_id"] == eid and e.get("owner_uid") == uid}
        cids = self.s.sales_person_customers.get(name, set()) if name else set()
        out |= {lk["entity_id"] for lk in self.s.links if lk["enterprise_id"] == eid and lk["kind"] == "customer"
                and lk["key_type"] == "lucia_id" and lk["key_value"] in cids}
        return out


class MemStore:
    def __init__(self) -> None:
        self.state = MemState()

    @contextlib.asynccontextmanager
    async def session(self) -> AsyncIterator[MemSession]:
        yield MemSession(self.state)


__all__ = ["DDL", "MIGRATION", "MemState", "MemStore", "PgStore", "TABLES"]
