"""定期数据快照。

「每天或每月存一份不能改的副本，查历史数字」：每天凌晨（本机时间 01:30 之后·FF_DATA_SNAPSHOT_HOUR 可改）把系统数据集
（compute_datasets：库存 / 客户 / 订单 / 价格·与计算输入同一份只读查询，受管制品类的价格在数据层就是空的）各存一份；
每月 1 号那一份另存一份「月末快照」（代表上个月月底·保留更久）。以后查历史数字：计算里用 `snapshot:2026-10-31:inventory`、
定时重算用 `snapshot:latest:inventory`、界面里看清单 / 下载 CSV（老板 / 经理·下载要再验身）。

不能改：
- 数据库触发器拒绝一切 UPDATE、拒绝没到期的 DELETE、拒绝 TRUNCATE（到期清理只删 expires_at 已过的行）；
- 每份内容存 sha256，并记上一份的 sha256（同一企业 / 数据集 / 日或月一条链）——`verify()` 解开每一份重算指纹、核对前后相连；
- 残差（照实写）：数据库超级用户能关掉触发器、改行再重算整条链——这一层防误操作和普通账号，防不了超级用户（与事件台账同
口径）。内容 gzip 后用 field_crypto 加密存；**没配加密钥匙就不存**（快照里有客户名单与经营数字）。开关
FF_DATA_SNAPSHOTS（企业级·**出厂默认关**·开不开是数据留存口径）。迁移 0039（三保险）。

**可以删**——「不能改」不变，「到期前删不了」改成「删必留记录」：
- 老板可以删某一天 / 某一段的快照（接口层再验身）；客户提出删除个人信息时，按客户名称把**含这位客户的快照整份删掉**
  （不做「改写快照去标识」：改写等于造一份与原件指纹不同的副本，「存下来的都是原样」这句话就不成立了；整份删最稳妥——
  代价是那几天别的客户的历史数字也一起没了，界面在确认前照实说会删几份）；
- 每删一份先在 `data_snapshot_erasures` 记一行（谁 / 何时 / 为什么 / 这一份在链上的环与它的上一环）——触发器只放行
  「有删除记录的行」的提前删除（没有记录照旧拒）；`verify()` 顺着删除记录把链接上：有记录的缺口不算问题，没记录的缺口照报；
- 删掉的那一天不再补存（`take` 认删除记录）；客户名称不落任何记录（留痕里只有带钥匙的指纹）。迁移 0070（三保险）。
"""
from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import json
import os
import re
import time
from datetime import UTC, date, datetime, timedelta
from typing import Any

FLAG = "FF_DATA_SNAPSHOTS"
PERIODS = ("daily", "monthly")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS data_snapshots ("
    " snap_id BIGSERIAL PRIMARY KEY,"
    " enterprise_id INTEGER,"
    " dataset VARCHAR(20) NOT NULL,"
    " period VARCHAR(10) NOT NULL,"
    " snap_date DATE NOT NULL,"
    " rows INTEGER NOT NULL DEFAULT 0,"
    " content_enc TEXT NOT NULL,"
    " content_sha256 TEXT NOT NULL,"
    " prev_sha256 TEXT NOT NULL DEFAULT '',"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " expires_at TIMESTAMPTZ NOT NULL)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_data_snapshots ON data_snapshots "
    "(COALESCE(enterprise_id, 0), dataset, period, snap_date)",
    "CREATE INDEX IF NOT EXISTS idx_data_snapshots_exp ON data_snapshots (expires_at)",
    "CREATE OR REPLACE FUNCTION data_snapshots_guard() RETURNS trigger LANGUAGE plpgsql AS $$\n"
    "BEGIN\n"
    "    IF TG_OP = 'UPDATE' THEN\n"
    "        RAISE EXCEPTION 'data_snapshots rows cannot be changed';\n"
    "    END IF;\n"
    "    IF TG_OP = 'DELETE' AND OLD.expires_at > now() THEN\n"
    "        RAISE EXCEPTION 'data_snapshots rows cannot be deleted before they expire';\n"
    "    END IF;\n"
    "    IF TG_OP = 'TRUNCATE' THEN\n"
    "        RAISE EXCEPTION 'data_snapshots cannot be truncated';\n"
    "    END IF;\n"
    "    RETURN OLD;\n"
    "END\n"
    "$$",
    "DO $$\n"
    "BEGIN\n"
    "    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'data_snapshots_guard') THEN\n"
    "        CREATE TRIGGER data_snapshots_guard BEFORE UPDATE OR DELETE ON data_snapshots\n"
    "            FOR EACH ROW EXECUTE FUNCTION data_snapshots_guard();\n"
    "    END IF;\n"
    "    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'data_snapshots_no_truncate') THEN\n"
    "        CREATE TRIGGER data_snapshots_no_truncate BEFORE TRUNCATE ON data_snapshots\n"
    "            FOR EACH STATEMENT EXECUTE FUNCTION data_snapshots_guard();\n"
    "    END IF;\n"
    "END\n"
    "$$",
)


# 删除记录 + 触发器第二版（迁移 0070 同一份）。旧的 _DDL 一字不动（0049 的三保险锁逐句对），这里排在它后面执行：触发器
# 函数被这一份覆盖——提前删除只放行「data_snapshot_erasures 里有记录」的行；到期的行照旧直接能删（不查删除记录表）。
_DDL_ERASE: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS data_snapshot_erasures ("
    " erase_id BIGSERIAL PRIMARY KEY,"
    " enterprise_id INTEGER,"
    " snap_id BIGINT NOT NULL,"
    " dataset VARCHAR(20) NOT NULL,"
    " period VARCHAR(10) NOT NULL,"
    " snap_date DATE NOT NULL,"
    " link_sha256 TEXT NOT NULL,"
    " prev_sha256 TEXT NOT NULL DEFAULT '',"
    " reason VARCHAR(20) NOT NULL DEFAULT 'boss',"
    " by_uid BIGINT,"
    " batch_id TEXT NOT NULL DEFAULT '',"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_data_snapshot_erasures_snap ON data_snapshot_erasures (snap_id)",
    "CREATE INDEX IF NOT EXISTS idx_data_snapshot_erasures_ent ON data_snapshot_erasures "
    "(enterprise_id, dataset, period, snap_date)",
    "CREATE OR REPLACE FUNCTION data_snapshots_guard() RETURNS trigger LANGUAGE plpgsql AS $$\n"
    "BEGIN\n"
    "    IF TG_OP = 'UPDATE' THEN\n"
    "        RAISE EXCEPTION 'data_snapshots rows cannot be changed';\n"
    "    END IF;\n"
    "    IF TG_OP = 'DELETE' AND OLD.expires_at > now() THEN\n"
    "        IF NOT EXISTS (SELECT 1 FROM data_snapshot_erasures e WHERE e.snap_id = OLD.snap_id) THEN\n"
    "            RAISE EXCEPTION 'data_snapshots rows cannot be deleted before they expire without an erasure record';\n"
    "        END IF;\n"
    "    END IF;\n"
    "    IF TG_OP = 'TRUNCATE' THEN\n"
    "        RAISE EXCEPTION 'data_snapshots cannot be truncated';\n"
    "    END IF;\n"
    "    RETURN OLD;\n"
    "END\n"
    "$$",
)
ERASE_REASONS = ("boss", "privacy")
ERASE_MAX = 2000          # 一次最多删多少份（62 天 × 4 个数据集 + 月末的，远不到）


class SnapshotError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(hi, int(os.getenv(name) or default)))
    except ValueError:
        return default


def keep_days(period: str) -> int:
    return _int_env("DATA_SNAPSHOT_DAILY_DAYS", 62, 7, 400) if period == "daily" else \
        _int_env("DATA_SNAPSHOT_MONTHLY_DAYS", 1100, 60, 3700)


def datasets() -> list[str]:
    from poc_pharma.shared import compute_datasets
    want = [x.strip() for x in (os.getenv("DATA_SNAPSHOT_SETS") or ",".join(compute_datasets.DATASETS)).split(",")]
    return [x for x in want if x in compute_datasets.DATASETS]


def enabled(eid: Any) -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return bool(runtime_flags.is_on_for(int(eid), FLAG)) if eid is not None else bool(runtime_flags.is_on(FLAG))
    except Exception:  # noqa: BLE001
        return False


def key_on() -> bool:
    try:
        from poc_pharma.shared import field_crypto
        return bool(field_crypto.encryption_on())
    except Exception:  # noqa: BLE001
        return False


def link(r: dict[str, Any]) -> str:
    """链上这一份的「环」：数据集 + 日或月 + 日期 + 内容指纹 + 上一环——下一份的 prev_sha256 记的就是它。
    把日期也算进去：连续几天内容一样时，删掉中间一份照样能查出来。"""
    d = r.get("snap_date")
    day = d.isoformat() if isinstance(d, date) else str(d or "")
    raw = f"{r.get('dataset')}|{r.get('period')}|{day}|{r.get('content_sha256')}|{r.get('prev_sha256') or ''}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def canonical(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":")).encode("utf-8")


def seal(raw: bytes) -> str:
    from poc_pharma.shared import field_crypto
    return field_crypto.encrypt(base64.b64encode(gzip.compress(raw, 6)).decode("ascii"))


def unseal(blob: str) -> bytes | None:
    from poc_pharma.shared import field_crypto
    if not blob or not blob.startswith("enc:"):
        return None
    txt = field_crypto.decrypt(blob)
    if txt.startswith("（此消息"):
        return None
    try:
        return gzip.decompress(base64.b64decode(txt))
    except (ValueError, OSError):
        return None


# ── 存储 ─────────────────────────────────────────────────────────────────────
class _PgBackend:
    _ready = False

    async def _ensure(self, conn: Any) -> None:
        if not _PgBackend._ready:
            from poc_pharma.shared import ddl_guard
            await ddl_guard.run(conn, _DDL + _DDL_ERASE, label="数据快照")
            _PgBackend._ready = True

    async def exists(self, eid: Any, dataset: str, period: str, day: date) -> bool:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            return bool(await conn.fetchval(
                "SELECT 1 FROM data_snapshots WHERE enterprise_id IS NOT DISTINCT FROM $1 AND dataset=$2 AND period=$3 "
                "AND snap_date=$4", eid, dataset, period, day))

    async def last_sha(self, eid: Any, dataset: str, period: str) -> str:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            r = await conn.fetchrow("SELECT dataset, period, snap_date, content_sha256, prev_sha256 FROM data_snapshots "
                                    "WHERE enterprise_id IS NOT DISTINCT FROM $1 AND dataset=$2 AND period=$3 "
                                    "ORDER BY snap_date DESC LIMIT 1", eid, dataset, period)
        return link(dict(r)) if r else ""

    async def insert(self, row: dict[str, Any]) -> bool:
        from poc_pharma.db import db_client
        cols = list(row)
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            got = await conn.fetchval(
                f"INSERT INTO data_snapshots ({', '.join(cols)}) VALUES ({', '.join(f'${i}' for i in range(1, len(cols) + 1))}) "  # nosec B608 - 列名来自代码
                "ON CONFLICT DO NOTHING RETURNING snap_id", *[row[c] for c in cols])
        return got is not None

    async def list_ent(self, eid: Any, limit: int) -> list[dict[str, Any]]:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "SELECT snap_id, dataset, period, snap_date, rows, content_sha256, prev_sha256, created_at, expires_at "
                "FROM data_snapshots WHERE enterprise_id IS NOT DISTINCT FROM $1 AND expires_at > now() "
                "ORDER BY snap_date DESC, dataset LIMIT $2", eid, int(limit))
        return [dict(r) for r in rows]

    async def find(self, eid: Any, dataset: str, day: date | None) -> dict[str, Any] | None:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            if day is None:
                r = await conn.fetchrow("SELECT * FROM data_snapshots WHERE enterprise_id IS NOT DISTINCT FROM $1 AND dataset=$2 "
                                        "AND expires_at > now() ORDER BY snap_date DESC, period LIMIT 1", eid, dataset)
            else:
                r = await conn.fetchrow("SELECT * FROM data_snapshots WHERE enterprise_id IS NOT DISTINCT FROM $1 AND dataset=$2 "
                                        "AND snap_date=$3 AND expires_at > now() ORDER BY period LIMIT 1", eid, dataset, day)
        return dict(r) if r else None

    async def get(self, eid: Any, snap_id: int) -> dict[str, Any] | None:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            r = await conn.fetchrow("SELECT * FROM data_snapshots WHERE snap_id=$1 AND enterprise_id IS NOT DISTINCT FROM $2 "
                                    "AND expires_at > now()", int(snap_id), eid)
        return dict(r) if r else None

    async def chain(self, eid: Any) -> list[dict[str, Any]]:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            rows = await conn.fetch("SELECT * FROM data_snapshots WHERE enterprise_id IS NOT DISTINCT FROM $1 "
                                    "ORDER BY dataset, period, snap_date", eid)
        return [dict(r) for r in rows]

    async def purge(self) -> int:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            res = await conn.execute("DELETE FROM data_snapshots WHERE expires_at <= now()")
        try:
            return int(str(res).rsplit(" ", 1)[-1])
        except ValueError:
            return 0

    # ── D3-3：删除（先记后删·同一个事务）──
    async def select_range(self, eid: Any, start: date, end: date, dsets: list[str]) -> list[dict[str, Any]]:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "SELECT snap_id, dataset, period, snap_date, rows, content_sha256, prev_sha256, created_at, expires_at "
                "FROM data_snapshots WHERE enterprise_id IS NOT DISTINCT FROM $1 AND expires_at > now() "
                "AND snap_date >= $2 AND snap_date <= $3 AND dataset = ANY($4::text[]) "
                "ORDER BY snap_date, dataset, period LIMIT $5", eid, start, end, list(dsets), ERASE_MAX + 1)
        return [dict(r) for r in rows]

    async def erase(self, eid: Any, snap_ids: list[int], reason: str, by_uid: int | None, batch: str) -> int:
        from poc_pharma.db import db_client
        ids = [int(x) for x in snap_ids]
        if not ids:
            return 0
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            async with conn.transaction():
                rows = await conn.fetch(
                    "SELECT snap_id, dataset, period, snap_date, content_sha256, prev_sha256 FROM data_snapshots "
                    "WHERE enterprise_id IS NOT DISTINCT FROM $1 AND snap_id = ANY($2::bigint[]) FOR UPDATE", eid, ids)
                for r in rows:
                    d = dict(r)
                    await conn.execute(
                        "INSERT INTO data_snapshot_erasures (enterprise_id, snap_id, dataset, period, snap_date, link_sha256, "
                        "prev_sha256, reason, by_uid, batch_id) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10) "
                        "ON CONFLICT (snap_id) DO NOTHING", eid, int(d["snap_id"]), d["dataset"], d["period"], d["snap_date"],
                        link(d), str(d.get("prev_sha256") or ""), reason, by_uid, batch)
                res = await conn.execute("DELETE FROM data_snapshots WHERE enterprise_id IS NOT DISTINCT FROM $1 "
                                         "AND snap_id = ANY($2::bigint[])", eid, [int(r["snap_id"]) for r in rows])
        try:
            return int(str(res).rsplit(" ", 1)[-1])
        except ValueError:
            return 0

    async def erasures_ent(self, eid: Any) -> list[dict[str, Any]]:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(
                "SELECT erase_id, snap_id, dataset, period, snap_date, link_sha256, prev_sha256, reason, by_uid, batch_id, "
                "created_at FROM data_snapshot_erasures WHERE enterprise_id IS NOT DISTINCT FROM $1 "
                "ORDER BY erase_id DESC LIMIT 20000", eid)
        return [dict(r) for r in rows]

    async def erased(self, eid: Any, dataset: str, period: str, day: date) -> bool:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await self._ensure(conn)
            return bool(await conn.fetchval(
                "SELECT 1 FROM data_snapshot_erasures WHERE enterprise_id IS NOT DISTINCT FROM $1 AND dataset=$2 "
                "AND period=$3 AND snap_date=$4 LIMIT 1", eid, dataset, period, day))


class MemBackend:
    """单测用（同接口·不连库·照数据库触发器的规矩拒绝改与提前删）。"""

    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []
        self.erasures: list[dict[str, Any]] = []
        self._id = 0

    async def exists(self, eid: Any, dataset: str, period: str, day: date) -> bool:
        return any(r["enterprise_id"] == eid and r["dataset"] == dataset and r["period"] == period and r["snap_date"] == day
                   for r in self.rows)

    async def last_sha(self, eid: Any, dataset: str, period: str) -> str:
        rows = sorted((r for r in self.rows if r["enterprise_id"] == eid and r["dataset"] == dataset and r["period"] == period),
                      key=lambda r: r["snap_date"])
        return link(rows[-1]) if rows else ""

    async def insert(self, row: dict[str, Any]) -> bool:
        if await self.exists(row["enterprise_id"], row["dataset"], row["period"], row["snap_date"]):
            return False
        self._id += 1
        self.rows.append(dict(row, snap_id=self._id, created_at=datetime.now(UTC)))
        return True

    def _live(self) -> list[dict[str, Any]]:
        now = datetime.now(UTC)
        return [r for r in self.rows if r["expires_at"] > now]

    async def list_ent(self, eid: Any, limit: int) -> list[dict[str, Any]]:
        rows = sorted((r for r in self._live() if r["enterprise_id"] == eid), key=lambda r: (r["snap_date"], r["dataset"]),
                      reverse=True)
        return [{k: v for k, v in r.items() if k != "content_enc"} for r in rows[:limit]]

    async def find(self, eid: Any, dataset: str, day: date | None) -> dict[str, Any] | None:
        rows = [r for r in self._live() if r["enterprise_id"] == eid and r["dataset"] == dataset
                and (day is None or r["snap_date"] == day)]
        rows.sort(key=lambda r: (r["snap_date"], r["period"] == "daily"), reverse=True)
        return dict(rows[0]) if rows else None

    async def get(self, eid: Any, snap_id: int) -> dict[str, Any] | None:
        r = next((x for x in self._live() if x["snap_id"] == int(snap_id) and x["enterprise_id"] == eid), None)
        return dict(r) if r else None

    async def chain(self, eid: Any) -> list[dict[str, Any]]:
        return sorted((dict(r) for r in self.rows if r["enterprise_id"] == eid),
                      key=lambda r: (r["dataset"], r["period"], r["snap_date"]))

    async def purge(self) -> int:
        now = datetime.now(UTC)
        dead = [r for r in self.rows if r["expires_at"] <= now]
        self.rows = [r for r in self.rows if r["expires_at"] > now]
        return len(dead)

    async def select_range(self, eid: Any, start: date, end: date, dsets: list[str]) -> list[dict[str, Any]]:
        rows = [r for r in self._live() if r["enterprise_id"] == eid and start <= r["snap_date"] <= end and r["dataset"] in dsets]
        rows.sort(key=lambda r: (r["snap_date"], r["dataset"], r["period"]))
        return [{k: v for k, v in r.items() if k != "content_enc"} for r in rows[:ERASE_MAX + 1]]

    async def erase(self, eid: Any, snap_ids: list[int], reason: str, by_uid: int | None, batch: str) -> int:
        ids = {int(x) for x in snap_ids}
        hit = [r for r in self.rows if r["enterprise_id"] == eid and r["snap_id"] in ids]
        for r in hit:                       # 照数据库的规矩：先记一行、才删得掉
            if not any(e["snap_id"] == r["snap_id"] for e in self.erasures):
                self.erasures.append({"erase_id": len(self.erasures) + 1, "enterprise_id": eid, "snap_id": r["snap_id"],
                                      "dataset": r["dataset"], "period": r["period"], "snap_date": r["snap_date"],
                                      "link_sha256": link(r), "prev_sha256": str(r.get("prev_sha256") or ""),
                                      "reason": reason, "by_uid": by_uid, "batch_id": batch, "created_at": datetime.now(UTC)})
        self.rows = [r for r in self.rows if r not in hit]
        return len(hit)

    async def erasures_ent(self, eid: Any) -> list[dict[str, Any]]:
        return sorted((dict(e) for e in self.erasures if e["enterprise_id"] == eid), key=lambda e: -e["erase_id"])

    async def erased(self, eid: Any, dataset: str, period: str, day: date) -> bool:
        return any(e["enterprise_id"] == eid and e["dataset"] == dataset and e["period"] == period and e["snap_date"] == day
                   for e in self.erasures)


_backend: Any = _PgBackend()


# ── 存一份 ───────────────────────────────────────────────────────────────────
async def take(eid: Any, today: date | None = None) -> dict[str, int]:
    """今天的日快照（每个数据集一份·已有就跳过）+ 1 号另存月末快照。→ {"daily": n, "monthly": n, "failed": n}。永不抛。"""
    from poc_pharma.shared import clock, compute_datasets
    out = {"daily": 0, "monthly": 0, "failed": 0}
    if not key_on():
        return out
    day = today or clock.now_local().date()
    for ds in datasets():
        try:
            need_daily = not await _backend.exists(eid, ds, "daily", day) and not await _erased(eid, ds, "daily", day)
            month_end = day - timedelta(days=1)
            need_month = (day.day == 1 and not await _backend.exists(eid, ds, "monthly", month_end)
                          and not await _erased(eid, ds, "monthly", month_end))
            if not (need_daily or need_month):
                continue
            payload = await compute_datasets.build(ds, eid)
            raw = canonical(payload)
            sha = hashlib.sha256(raw).hexdigest()
            sealed = seal(raw)
            now = datetime.now(UTC)
            for period, sday, flag in (("daily", day, need_daily), ("monthly", month_end, need_month)):
                if not flag:
                    continue
                row = {"enterprise_id": eid, "dataset": ds, "period": period, "snap_date": sday,
                       "rows": len(payload.get("rows") or []), "content_enc": sealed, "content_sha256": sha,
                       "prev_sha256": await _backend.last_sha(eid, ds, period),
                       "expires_at": now + timedelta(days=keep_days(period))}
                if await _backend.insert(row):
                    out[period] += 1
        except Exception as exc:  # noqa: BLE001 - 一个数据集失败不影响别的
            out["failed"] += 1
            print(f"[data_snapshots] {ds} 存快照失败: {type(exc).__name__}")
    if out["daily"] or out["monthly"]:
        _audit("data_snapshot_taken", eid=eid, **out)
    return out


async def _erased(eid: Any, dataset: str, period: str, day: date) -> bool:
    """这一天的这一份是不是被人删过（删过就不再补存）。旧后端替身没有这个方法 → 当没删过。"""
    fn = getattr(_backend, "erased", None)
    return bool(await fn(eid, dataset, period, day)) if fn else False


def _audit(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass


# ── 查 ──────────────────────────────────────────────────────────────────────
def view(r: dict[str, Any]) -> dict[str, Any]:
    d, exp = r.get("snap_date"), r.get("expires_at")
    return {"id": int(r.get("snap_id") or 0), "dataset": r.get("dataset"), "period": r.get("period"),
            "date": d.isoformat() if isinstance(d, date) else str(d or ""), "rows": int(r.get("rows") or 0),
            "fingerprint": str(r.get("content_sha256") or "")[:12],
            "expires_at": exp.timestamp() if isinstance(exp, datetime) else None}


async def list_for(eid: Any, limit: int = 200) -> list[dict[str, Any]]:
    return [view(r) for r in await _backend.list_ent(eid, max(1, min(500, int(limit))))]


async def payload(eid: Any, dataset: str, day: str) -> dict[str, Any]:
    """计算输入 snapshot:<日期|latest>:<数据集> → 那份快照的内容（解开后核对指纹·对不上就不给）。"""
    from poc_pharma.shared import compute_datasets
    if dataset not in compute_datasets.DATASETS:
        raise SnapshotError("bad", "没有这个数据集。")
    d: date | None = None
    if day != "latest":
        try:
            if not _DATE_RE.match(day or ""):
                raise ValueError(day)
            d = date.fromisoformat(day)
        except ValueError:
            raise SnapshotError("bad", "日期要写成 2026-10-31 这种格式。") from None
    r = await _backend.find(eid, dataset, d)
    if r is None:
        raise SnapshotError("not_found", "还没有这一天的数据快照（快照每天凌晨存一份；老板可以在「分析工具 › 数据快照」里打开）。")
    raw = unseal(str(r.get("content_enc") or ""))
    if raw is None or hashlib.sha256(raw).hexdigest() != r.get("content_sha256"):
        raise SnapshotError("broken", "这份快照解不开或对不上指纹（可能服务器换过加密钥匙），没法用。")
    out: dict[str, Any] = await _reguard(json.loads(raw.decode("utf-8")), dataset)
    out["snapshot"] = {"date": view(r)["date"], "period": r.get("period"), "fingerprint": str(r.get("content_sha256"))[:12]}
    return out


async def _reguard(content: dict[str, Any], dataset: str) -> dict[str, Any]:
    """价格快照存的是当天的名单——后来才列入受管制的品类 / 产品，老快照里价格还是明文。导出 / 交进计算 / 读内容前按**此刻**名
    单再置空一遍（名单读不到 → 全部置空）。只改返回值：指纹已在这之前核过，快照本身不动。"""
    if dataset != "prices" or not isinstance(content, dict):
        return content
    from poc_pharma.shared import compute_datasets
    rows = [dict(x) for x in (content.get("rows") or []) if isinstance(x, dict)]
    rows, n = await compute_datasets.guard_prices_now(rows)
    return {**content, "rows": rows, "rx_hidden": n}


async def get_payload(eid: Any, snap_id: int) -> tuple[dict[str, Any], dict[str, Any]] | None:
    r = await _backend.get(eid, snap_id)
    if r is None:
        return None
    raw = unseal(str(r.get("content_enc") or ""))
    if raw is None or hashlib.sha256(raw).hexdigest() != r.get("content_sha256"):
        raise SnapshotError("broken", "这份快照解不开或对不上指纹（可能服务器换过加密钥匙），没法用。")
    v = view(r)
    return await _reguard(json.loads(raw.decode("utf-8")), str(v.get("dataset") or "")), v


async def verify(eid: Any) -> dict[str, Any]:
    """逐份解开重算指纹、核对每份记的「上一环」与链上前一份算出来的一致。→ {"ok", "checked", "problems": [人话]}。
    链头不查：到期清理删掉的是每条链最早的几份（链头被清理后第一份的「上一环」不是空，属正常）；没到期的触发器不让删。"""
    rows = await _backend.chain(eid)
    tomb = await _tombstones(eid)
    problems: list[str] = []
    prev: dict[tuple[str, str], str] = {}
    for r in rows:
        k = (str(r["dataset"]), str(r["period"]))
        d = view(r)["date"]
        raw = unseal(str(r.get("content_enc") or ""))
        if raw is None:
            problems.append(f"{d} 的「{k[0]}」快照解不开（服务器换过加密钥匙或内容被改过）")
        elif hashlib.sha256(raw).hexdigest() != r.get("content_sha256"):
            problems.append(f"{d} 的「{k[0]}」快照内容和指纹对不上（被改过）")
        # 链头不查（到期清理会删掉最早的几份）；中间的缺口：顺着删除记录（D3-3）能接回前一份 = 有记录的删除，不算问题
        if k in prev and not _joins(str(r.get("prev_sha256") or ""), prev[k], tomb):
            problems.append(f"{d} 的「{k[0]}」快照接不上前一份（中间有一份被删或被换过）")
        prev[k] = link(r)
    out: dict[str, Any] = {"ok": not problems, "checked": len(rows), "problems": problems[:20]}
    if tomb:
        out["erased"] = len(tomb)          # 有删除记录的份数（没删过 → 不带这个键·与原来逐字节一样）
    return out


async def _tombstones(eid: Any) -> dict[str, str]:
    """删除记录：{被删那一份的环: 它的上一环}。读不到 / 旧后端替身没有 → 空（缺口照报·宁可多报）。"""
    fn = getattr(_backend, "erasures_ent", None)
    if fn is None:
        return {}
    try:
        return {str(e.get("link_sha256") or ""): str(e.get("prev_sha256") or "") for e in await fn(eid)}
    except Exception:  # noqa: BLE001
        return {}


def _joins(prev_of_row: str, last_link: str, tomb: dict[str, str]) -> bool:
    """这一份记的「上一环」能不能接到链上实际的前一份：直接相等，或者中间每一份都有删除记录。"""
    cur, hops = prev_of_row, 0
    while cur != last_link:
        if cur not in tomb or hops > len(tomb):
            return False
        cur, hops = tomb[cur], hops + 1
    return True


# ── 删：老板删某一天 / 某一段；按客户名称整份删 ─────────────────────────────
def _norm_name(v: Any) -> str:
    import unicodedata
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(v or ""))).casefold()


def name_fp(name: str) -> str:
    """客户名称的指纹（留痕用·带钥匙的 HMAC·没钥匙 → 空，绝不落名称原文）。"""
    import hmac
    try:
        from poc_pharma.shared import field_crypto
        k = field_crypto.subkey("snapshot-erase")
    except Exception:  # noqa: BLE001
        k = None
    return hmac.new(k, _norm_name(name).encode("utf-8"), hashlib.sha256).hexdigest()[:16] if k else ""


def _dates(start: str, end: str) -> tuple[date, date]:
    try:
        if not (_DATE_RE.match(start or "") and _DATE_RE.match(end or "")):
            raise ValueError
        d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        raise SnapshotError("bad", "日期要写成 2026-10-31 这种格式。") from None
    if d0 > d1:
        raise SnapshotError("bad", "开始日期不能晚于结束日期。")
    return d0, d1


def _dsets(want: list[str] | None) -> list[str]:
    from poc_pharma.shared import compute_datasets
    if not want:
        return list(compute_datasets.DATASETS)
    bad = [x for x in want if x not in compute_datasets.DATASETS]
    if bad:
        raise SnapshotError("bad", "没有这个数据集。")
    return list(dict.fromkeys(want))


async def preview_range(eid: Any, start: str, end: str, dsets: list[str] | None = None) -> dict[str, Any]:
    """某一天 / 某一段里现有几份（删之前给老板看的）。"""
    d0, d1 = _dates(start, end)
    rows = await _backend.select_range(eid, d0, d1, _dsets(dsets))
    if len(rows) > ERASE_MAX:
        raise SnapshotError("too_many", "这一段里的快照太多了，请把日期范围缩小一些分几次删。")
    return {"count": len(rows), "items": [view(r) for r in rows[:200]], "from": d0.isoformat(), "to": d1.isoformat()}


async def delete_range(eid: Any, user: dict[str, Any], start: str, end: str, dsets: list[str] | None = None,
                       *, expect: int | None = None) -> dict[str, Any]:
    """老板删某一天 / 某一段的快照（调用方已核过是老板并再验身）。expect = 界面确认时看到的份数——对不上就不删（中间多存了一份）。"""
    d0, d1 = _dates(start, end)
    names = _dsets(dsets)
    rows = await _backend.select_range(eid, d0, d1, names)
    if len(rows) > ERASE_MAX:
        raise SnapshotError("too_many", "这一段里的快照太多了，请把日期范围缩小一些分几次删。")
    if expect is not None and int(expect) != len(rows):
        raise SnapshotError("changed", "这一段里的快照份数和刚才看到的不一样了，请重新确认。")
    if not rows:
        return {"deleted": 0}
    import secrets
    batch = "e_" + secrets.token_hex(8)
    uid = int(user.get("user_id") or 0) or None
    n = int(await _backend.erase(eid, [int(r["snap_id"]) for r in rows], "boss", uid, batch))
    _audit("data_snapshot_deleted", eid=eid, uid=uid, reason="boss", batch=batch, date_from=d0.isoformat(),
           date_to=d1.isoformat(), datasets=names, count=n)
    return {"deleted": n, "batch": batch}


def _has_customer(content: dict[str, Any], target: str) -> bool:
    for r in content.get("rows") or []:
        if not isinstance(r, dict):
            continue
        for k, v in r.items():
            if "customer" in str(k) and isinstance(v, (str, int)) and _norm_name(v) == target:
                return True
    return False


def _scan_one(blob: str, sha: str, target: str) -> str:
    """一份快照里有没有这位客户 → "hit" / "miss" / "unreadable"（解不开或对不上指纹：没法证明没有）。"""
    raw = unseal(blob)
    if raw is None or hashlib.sha256(raw).hexdigest() != sha:
        return "unreadable"
    try:
        content = json.loads(raw.decode("utf-8"))
    except ValueError:
        return "unreadable"
    return "hit" if isinstance(content, dict) and _has_customer(content, target) else "miss"


async def find_customer(eid: Any, name: str) -> dict[str, Any]:
    """按客户名称（或客户编号）找含这位客户的快照：逐份解开看带 customer 的字段有没有完全一样的（去空白 / 全半角 / 大小写）。
    解不开的单列（没法证明里面没有 → 删的时候一起删）。只扫有客户字段的数据集（客户 / 订单）。"""
    from poc_pharma.shared import compute_datasets
    target = _norm_name(name)
    if len(target) < 2:
        raise SnapshotError("bad", "客户名称至少写两个字（要和系统里的名称完全一样）。")
    far = date(1970, 1, 1), date(9999, 12, 31)
    metas = await _backend.select_range(eid, far[0], far[1], [d for d in compute_datasets.DATASETS if d in ("customers", "orders")])
    hits: list[dict[str, Any]] = []
    unreadable: list[dict[str, Any]] = []
    for m in metas:
        r = await _backend.get(eid, int(m["snap_id"]))
        if r is None:
            continue
        got = await asyncio.to_thread(_scan_one, str(r.get("content_enc") or ""), str(r.get("content_sha256") or ""), target)
        if got == "hit":
            hits.append(m)
        elif got == "unreadable":
            unreadable.append(m)
    return {"scanned": len(metas), "hits": hits, "unreadable": unreadable}


async def preview_customer(eid: Any, name: str) -> dict[str, Any]:
    got = await find_customer(eid, name)
    days = sorted({view(r)["date"] for r in got["hits"] + got["unreadable"]})
    return {"scanned": got["scanned"], "count": len(got["hits"]), "unreadable": len(got["unreadable"]),
            "from": days[0] if days else "", "to": days[-1] if days else ""}


async def erase_customer(eid: Any, user: dict[str, Any], name: str, *, expect: int | None = None) -> dict[str, Any]:
    """客户提出删除个人信息：含这位客户的快照整份删（解不开的一起删）。留痕只记名称指纹与份数，不记名称。
    expect = 确认时看到的份数（命中 + 解不开）——对不上就不删。"""
    got = await find_customer(eid, name)
    rows = got["hits"] + got["unreadable"]
    if expect is not None and int(expect) != len(rows):
        raise SnapshotError("changed", "含这位客户的快照份数和刚才看到的不一样了，请重新确认。")
    if len(rows) > ERASE_MAX:
        raise SnapshotError("too_many", "要删的快照太多了，请联系服务方协助。")
    uid = int(user.get("user_id") or 0) or None
    if not rows:
        _audit("data_snapshot_deleted", eid=eid, uid=uid, reason="privacy", name_fp=name_fp(name), count=0,
               scanned=got["scanned"])
        return {"deleted": 0, "scanned": got["scanned"]}
    import secrets
    batch = "e_" + secrets.token_hex(8)
    n = int(await _backend.erase(eid, [int(r["snap_id"]) for r in rows], "privacy", uid, batch))
    _audit("data_snapshot_deleted", eid=eid, uid=uid, reason="privacy", batch=batch, name_fp=name_fp(name), count=n,
           unreadable=len(got["unreadable"]), scanned=got["scanned"])
    return {"deleted": n, "batch": batch, "scanned": got["scanned"], "unreadable": len(got["unreadable"])}


async def erasure_log(eid: Any, limit: int = 20) -> list[dict[str, Any]]:
    """删除记录（按批汇总·新 → 旧）：何时 / 为什么 / 删了几份 / 哪几天。不含任何内容与客户名称。"""
    fn = getattr(_backend, "erasures_ent", None)
    if fn is None:
        return []
    batches: dict[str, dict[str, Any]] = {}
    for e in await fn(eid):
        key = str(e.get("batch_id") or e.get("erase_id"))
        d = e.get("snap_date")
        day = d.isoformat() if isinstance(d, date) else str(d or "")
        at = e.get("created_at")
        b = batches.setdefault(key, {"batch": key, "reason": e.get("reason"), "by_uid": e.get("by_uid"), "count": 0,
                                     "from": day, "to": day, "at": at.timestamp() if isinstance(at, datetime) else None})
        b["count"] += 1
        b["from"], b["to"] = min(b["from"], day), max(b["to"], day)
    return list(batches.values())[:max(1, min(100, int(limit)))]


def to_csv(content: dict[str, Any]) -> bytes:
    """快照内容 → CSV（防公式前缀·与计算导出同口径）。"""
    import csv
    import io

    from poc_pharma.shared.compute_guard import FORMULA_LEAD
    rows = list(content.get("rows") or [])
    cols: list[str] = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(str(k))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in rows:
        w.writerow([("'" + v) if isinstance(v, str) and v.startswith(FORMULA_LEAD) else ("" if v is None else v)
                    for v in (r.get(c) for c in cols)])
    return buf.getvalue().encode("utf-8-sig")


# ── main 循环 ────────────────────────────────────────────────────────────────
async def _eids() -> list[Any]:
    from poc_pharma.shared import tenant
    if not tenant.is_multi_tenant_sync():
        return [await tenant.own_eid()]
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        rows = await conn.fetch("SELECT enterprise_id FROM enterprises ORDER BY enterprise_id LIMIT 2000")
    return [int(r["enterprise_id"]) for r in rows]


async def tick() -> dict[str, int]:
    """到了每天该存的时刻（本机时间 FF_DATA_SNAPSHOT_HOUR:30 之后）→ 开了开关的企业各存一份；顺手删到期的。"""
    from poc_pharma.shared import clock
    total = {"daily": 0, "monthly": 0, "failed": 0, "purged": 0}
    now = clock.now_local()
    if now.hour < _int_env("DATA_SNAPSHOT_HOUR", 1, 0, 23) or (now.hour == _int_env("DATA_SNAPSHOT_HOUR", 1, 0, 23)
                                                                 and now.minute < 30):
        return total
    try:
        eids = await _eids()
    except Exception:  # noqa: BLE001
        return total
    for eid in eids:
        if not enabled(eid):
            continue
        got = await take(eid, now.date())
        for k in ("daily", "monthly", "failed"):
            total[k] += got[k]
    try:
        total["purged"] = int(await _backend.purge())
    except Exception:  # noqa: BLE001
        pass
    return total


async def loop() -> None:
    """main 生命周期里每 30 分钟一趟。DATA_SNAPSHOT_TICK_SEC=0 关（应急）。"""
    every = _int_env("DATA_SNAPSHOT_TICK_SEC", 1800, 0, 86400)
    if every <= 0:
        return
    await asyncio.sleep(180)
    while True:
        t0 = time.monotonic()
        try:
            await tick()
        except Exception as exc:  # noqa: BLE001
            print(f"[data_snapshots] 这一趟失败: {type(exc).__name__}")
        await asyncio.sleep(max(60.0, every - (time.monotonic() - t0)))
