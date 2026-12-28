"""进销存 / 财务软件数据进业务全景（只读参考层）。

一次导入（导出文件确认导入 / 官方接口同步一次）= 一个批次（表 `erp_import_batches`·迁移 0064·代码自愈建表）。确认后逐
行调 `bizview.record_assertion(source="erp:<厂商>")`——业务全景只追加「谁在什么时候说了什么」，**不覆盖 Lucia 自己的产
品 / 客户 / 订单表**（照旧挂着·取最保守的一边）。每条断言的出处编号 `erp_batch:<批次>:<行>`。撤销 = 让业务全景把这一批
断言标记作废（不删）：调 `bizview.void_assertions`（C1 的约定接口·交接第 9 节）；这一版业务全景还没有它时，批次照样标
「已撤销」并记 `void_state=pending`，之后每次列批次都会再试一次，补上为止（界面如实说「作废标记待补」）。

价格红线：受管制 / 敏感品类那一行（整行任一格含宽名单里的名字）的单价 / 金额 / 余额 / 成本**一个都不记**（只记计数）；
名单读不到 → 整次拒绝导入（预览照旧能看，钱类全隐藏）。
个人信息：联系人 / 地址原值不记；电话 / 邮箱 / 税号只记指纹（HMAC·没钥匙就不记）。
外来文字（软件导出的格子 / 官方接口回包）一律过 `injection_guard`：命中 → 中和后再记、断言标污染。
业务全景没开 / 这一版还没有 → 不建批次、直接告诉人（绝不假装导进去了）。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
import time
from decimal import Decimal, InvalidOperation
from typing import Any

DDL = (
    "CREATE TABLE IF NOT EXISTS erp_import_batches ("
    " id BIGSERIAL PRIMARY KEY,"
    " enterprise_id INTEGER,"
    " source VARCHAR(40) NOT NULL DEFAULT '',"
    " vendor VARCHAR(40) NOT NULL DEFAULT '',"
    " edition VARCHAR(40) NOT NULL DEFAULT '',"
    " kind VARCHAR(16) NOT NULL DEFAULT '',"
    " via VARCHAR(8) NOT NULL DEFAULT 'file',"
    " name_enc TEXT NOT NULL DEFAULT '',"
    " sha256 VARCHAR(64) NOT NULL DEFAULT '',"
    " mapping JSONB NOT NULL DEFAULT '{}'::jsonb,"
    " rows_total INTEGER NOT NULL DEFAULT 0,"
    " rows_done INTEGER NOT NULL DEFAULT 0,"
    " assertions INTEGER NOT NULL DEFAULT 0,"
    " failed INTEGER NOT NULL DEFAULT 0,"
    " masked INTEGER NOT NULL DEFAULT 0,"
    " skipped INTEGER NOT NULL DEFAULT 0,"
    " tainted INTEGER NOT NULL DEFAULT 0,"
    " status VARCHAR(16) NOT NULL DEFAULT 'running',"
    " void_state VARCHAR(16) NOT NULL DEFAULT '',"
    " voided INTEGER NOT NULL DEFAULT 0,"
    " created_by BIGINT,"
    " created_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
    " revoked_by BIGINT,"
    " revoked_at TIMESTAMPTZ"
    ")",
    "CREATE INDEX IF NOT EXISTS erp_import_batches_ent_idx ON erp_import_batches (enterprise_id, created_at DESC)",
)
STATUSES = ("running", "done", "partial", "failed", "revoked")
STALE_SEC = 1800            # 「导入中」超过 30 分钟没动静 = 进程重启打断了（界面显示「中断」·可撤销后重来）
PROGRESS_EVERY = 200
MSG = {
    "bizview_off": "业务全景没有打开（或这一版还没有）：导入的数据要进业务全景，请先在「功能开关」里打开业务全景。",
    "expired": "这份预览已经过期（或不是你上传的），请重新上传文件。",
    "missing": "还有必填的列没对上，请在列对应里选好再导入。",
    "names": "现在读不到受管制品名单，为了不把受管制品的价格记进去，这次先不导入，请稍后再试。",
    "too_many": "这份文件超过单次导入的行数上限，请在软件里分批导出再导入。",
    "unknown_kind": "请先选好这是哪种表。",
    "running": "这一批还在导入，等导完再撤销。",
    "not_found": "这一批不在了",
    "not_yours": "经理只能处理自己导入的批次。",
    "cannot_resume": "这一批不能续跑（已撤销，或是官方接口同步的批次——那种请在上面点「立即同步」）。",
    "file_gone": "原文件已经过了保留期被清理掉了，请重新上传导入。",
    "nothing": "这一批已经全部导完，没有需要重跑的。",
    "date_format": "这份表里的日期分不清是「日/月/年」还是「月/日/年」，请先选好日期格式再导入。",
}


class ErpImportError(Exception):
    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.message = message or MSG.get(code, code)


# ── 存储（内存替身 / 真库）───────────────────────────────────────────────────
class MemBackend:
    def __init__(self) -> None:
        self.rows: dict[int, dict[str, Any]] = {}

    async def insert(self, row: dict[str, Any]) -> int:
        bid = len(self.rows) + 1
        now = time.time()
        self.rows[bid] = {**row, "id": bid, "rows_done": 0, "assertions": 0, "failed": 0, "masked": 0, "skipped": 0,
                          "tainted": 0, "void_state": "", "voided": 0, "created_at": now, "updated_at": now,
                          "revoked_by": None, "revoked_at": None}
        return bid

    async def update(self, eid: int, bid: int, **kw: Any) -> None:
        r = self.rows.get(bid)
        if r and r.get("enterprise_id") == eid:
            if kw.pop("revoked", False):
                kw["revoked_at"] = time.time()
            r.update(kw, updated_at=time.time())

    async def get(self, eid: int, bid: int) -> dict[str, Any] | None:
        r = self.rows.get(bid)
        return dict(r) if r and r.get("enterprise_id") == eid else None

    async def list(self, eid: int, limit: int, api: bool | None = None) -> list[dict[str, Any]]:
        out = [dict(r) for r in sorted(self.rows.values(), key=lambda x: -int(x["id"])) if r.get("enterprise_id") == eid
               and (api is None or (r.get("via") == "api") is api)]
        return out[:limit]

    async def prune_empty_api(self, eid: int, days: int) -> int:
        cut = time.time() - days * 86400
        gone = [k for k, r in self.rows.items() if r.get("enterprise_id") == eid and r.get("via") == "api"
                and not r.get("rows_done") and not r.get("assertions") and r.get("status") in ("done", "failed")
                and float(r.get("created_at") or 0) < cut]
        for k in gone:
            self.rows.pop(k, None)
        return len(gone)


class _PgBackend:
    _COLS = ("rows_done", "assertions", "failed", "masked", "skipped", "tainted", "status", "void_state", "voided",
             "rows_total", "revoked_by")

    def __init__(self) -> None:
        self._ready = False

    async def _conn(self) -> Any:
        from poc_pharma.db import db_client
        return db_client.get_connection()

    async def _ensure(self, conn: Any) -> None:
        if not self._ready:
            from poc_pharma.shared import ddl_guard
            await ddl_guard.run(conn, DDL, label="进销存导入批次")
            self._ready = True

    async def insert(self, row: dict[str, Any]) -> int:
        async with await self._conn() as conn:
            await self._ensure(conn)
            rid = await conn.fetchval(
                "INSERT INTO erp_import_batches (enterprise_id, source, vendor, edition, kind, via, name_enc, sha256,"
                " mapping, rows_total, status, created_by) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9::jsonb,$10,$11,$12)"
                " RETURNING id", row["enterprise_id"], row["source"], row["vendor"], row["edition"], row["kind"],
                row["via"], row["name_enc"], row["sha256"], json.dumps(row["mapping"], ensure_ascii=False),
                row["rows_total"], row["status"], row["created_by"])
            return int(rid or 0)

    async def update(self, eid: int, bid: int, **kw: Any) -> None:
        sets, args = [], []
        for k, v in kw.items():
            if k in self._COLS:
                args.append(v)
                sets.append(f"{k} = ${len(args)}")
        if kw.get("revoked"):
            sets.append("revoked_at = now()")
        if not sets:
            return
        args += [eid, bid]
        async with await self._conn() as conn:
            await self._ensure(conn)
            await conn.execute(f"UPDATE erp_import_batches SET {', '.join(sets)}, updated_at = now()"
                               f" WHERE enterprise_id = ${len(args) - 1} AND id = ${len(args)}", *args)

    async def get(self, eid: int, bid: int) -> dict[str, Any] | None:
        async with await self._conn() as conn:
            await self._ensure(conn)
            r = await conn.fetchrow("SELECT * FROM erp_import_batches WHERE enterprise_id = $1 AND id = $2", eid, bid)
            return dict(r) if r else None

    async def list(self, eid: int, limit: int, api: bool | None = None) -> list[dict[str, Any]]:
        cond = "" if api is None else (" AND via = 'api'" if api else " AND via <> 'api'")
        async with await self._conn() as conn:
            await self._ensure(conn)
            rows = await conn.fetch(f"SELECT * FROM erp_import_batches WHERE enterprise_id = $1{cond} "
                                    "ORDER BY id DESC LIMIT $2", eid, limit)
            return [dict(r) for r in rows]

    async def prune_empty_api(self, eid: int, days: int) -> int:
        async with await self._conn() as conn:
            await self._ensure(conn)
            res = await conn.execute(
                "DELETE FROM erp_import_batches WHERE enterprise_id = $1 AND via = 'api' AND rows_done = 0 AND assertions = 0 "
                "AND status IN ('done', 'failed') AND created_at < now() - make_interval(days => $2)", eid, int(days))
        try:
            return int(str(res).rsplit(" ", 1)[-1])
        except ValueError:
            return 0


_backend: Any = _PgBackend()


def use_memory() -> MemBackend:
    global _backend
    _backend = MemBackend()
    return _backend


# ── 业务全景（C1·只调用不实现）────────────────────────────────────────────────
def _bizview() -> Any:
    """C1 的业务全景模块；这一版没有 → None（调用方据此不建批次、如实告诉人）。"""
    try:
        from poc_pharma.shared import bizview
    except Exception:  # noqa: BLE001
        return None
    return bizview


def bizview_ready(eid: int) -> bool:
    bv = _bizview()
    if bv is None or not callable(getattr(bv, "record_assertion", None)):
        return False
    try:
        return bool(bv.enabled(int(eid)))
    except Exception:  # noqa: BLE001
        return False


# ── 单元格 → 断言（纯函数·可单测）────────────────────────────────────────────────
def num(v: Any) -> str | None:
    """数字文字 → 规范数字串（「1,234.56」「1.234,56」「123,45」「(12)」「12-」都认）；认不出 → None。"""
    s = str(v if v is not None else "").strip()
    if not s:
        return None
    neg = (s.startswith("(") and s.endswith(")")) or s.endswith("-") or s.startswith("-")
    s = re.sub(r"[^\d.,]", "", s)
    if not s:
        return None
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        s = s.replace("." if dec == "," else ",", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".") if re.fullmatch(r"\d+,\d{1,2}", s) else s.replace(",", "")
    try:
        d = Decimal(s)
    except InvalidOperation:
        return None
    if not d.is_finite():
        return None
    return str(-d if neg else d)


_ISO = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})")


def as_of(v: Any, date_order: str = "") -> float | None:
    """只认不会看错的日期写法（带不带时间都行）；日月先后说不清的（01/11/2026）不猜 → None。date_order：人选的 / 判出来的日期
    格式（dmy / mdy）给了，「01/11/2026」这种才按它读；读不通仍是 None。"""
    s = str(v or "").strip()
    m = _ISO.match(s) or re.match(r"^(\d{4})(\d{2})(\d{2})$", s)
    import datetime as _dt
    if not m:
        if date_order:
            from poc_pharma.shared import date_fmt
            if date_fmt.ambiguous_parts(s) is not None:
                d = date_fmt.parse(s, date_order)
                if d is not None:
                    return _dt.datetime(d.year, d.month, d.day, tzinfo=_dt.UTC).timestamp()
        return None
    try:
        return _dt.datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=_dt.UTC).timestamp()
    except ValueError:
        return None


def pii_fp(kind: str, value: Any) -> str:
    """电话 / 邮箱 / 税号指纹：业务全景有自己的口径（pii_fingerprint）就用它；否则用本机钥匙派生的 HMAC；没钥匙 → ""（不记）。"""
    s = str(value or "").strip()
    if not s:
        return ""
    s = re.sub(r"\D", "", s) if kind == "phone" else re.sub(r"\s+", "", s).lower()
    if len(s) < 4:
        return ""
    bv = _bizview()
    fn = getattr(bv, "pii_fingerprint", None) if bv is not None else None
    if callable(fn):
        try:
            return str(fn(kind, s) or "")
        except Exception:  # noqa: BLE001
            return ""
    try:
        from poc_pharma.shared import field_crypto
        key = field_crypto.subkey("bizview-pii")
    except Exception:  # noqa: BLE001
        key = None
    if not key:
        return ""
    return hmac.new(key, f"{kind}:{s}".encode(), hashlib.sha256).hexdigest()[:32]


def _clean(v: Any, limit: int = 200) -> tuple[str, bool]:
    """外来文字：截长 + 注入识别（命中 → 中和·标污染）。"""
    s = str(v if v is not None else "").strip()[:limit]
    if not s:
        return "", False
    try:
        from poc_pharma.shared import injection_guard
        if injection_guard.scan(s, aggressive=True).risk != "none":
            return injection_guard.neutralize(s)[:limit], True
    except Exception:  # noqa: BLE001
        pass
    return s, False


CUSTOM = "custom:"
# 值本身像邮箱 / 身份证号的，不管列名叫什么都只记指纹
_PII_VALUE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+|(?<!\d)\d{17}[\dXx](?!\d)")
MONEY_ITEM_FIELDS = {"list_price", "cost", "stock_value", "amount_due", "invoice_amount", "receivable_balance",
                     "line_item", "booking"}
MAX_CUSTOM = 40


def custom_key(name: Any) -> str:
    """对不上统一字段的列 / 字段 → 断言字段名「custom:<原列名或字段名>」（去多余空白·截 60 字）。"""
    n = re.sub(r"\s+", " ", str(name or "")).strip()[:60]
    return f"{CUSTOM}{n}" if n else ""


def assertions_for(kind: str, rec: dict[str, Any], *, restricted: bool, pii_keys: frozenset[str] = frozenset(),
                   date_order: str = "") -> tuple[list[dict[str, Any]], dict[str, int]]:
    """一行统一字段 → 要记的断言 [{entity_kind, entity_key, field, value, as_of, tainted}] + 计数 {masked, skipped, tainted}。
    受管制品那一行：钱类字段一个都不记（masked 计数）。没有能对上实体的线索（编号 / 名称 / 单号）→ 整行跳过（skipped）。
    rec 里「custom:…」开头的键＝对不上统一字段的列（原样保留·做自定义字段映射）：挂在这一行的主实体上；受管制品那一行
    的值先抹掉价格与数字（compute_guard.mask_price）；pii_keys 里的（像电话 / 邮箱 / 地址 / 税号的列）只记指纹、没钥匙
    不记。date_order：dmy / mdy——「01/02/2026」这种写法按它读成 / 再记（时间也跟着有了）；没给（表里没有这种写法）→ 与
    原来逐字节一样（日期文字原样记·时间只认不会看错的写法）。"""
    out: list[dict[str, Any]] = []
    info = {"masked": 0, "skipped": 0, "tainted": 0}
    tainted = False
    primary: tuple[str, dict[str, Any], float | None] | None = None

    def when_of(v: Any) -> float | None:      # 本函数里的日期一律按这一批定下的格式读
        return as_of(v, date_order)

    def t(f: str) -> str:
        nonlocal tainted
        s, bad = _clean(rec.get(f))
        tainted = tainted or bad
        if date_order and f in ("date", "due") and s:
            from poc_pharma.shared import date_fmt
            if date_fmt.ambiguous_parts(s) is not None:
                return date_fmt.iso(s, date_order) or s      # 读不通的那一格原样留着（不换读法）
        return s

    def money(f: str) -> str | None:
        if not str(rec.get(f) or "").strip():
            return None
        if restricted:
            info["masked"] += 1
            return None
        return num(rec.get(f))

    cur = _clean(rec.get("currency"), 8)[0].upper()

    def add(entity: str, key: dict[str, Any], fld: str, value: Any, when: float | None = None) -> None:
        if value in (None, "", {}):
            return
        it = {"entity_kind": entity, "entity_key": {k: v for k, v in key.items() if v}, "field": fld,
              "value": value, "as_of": when}
        if cur and fld in MONEY_ITEM_FIELDS:
            it["currency"] = cur          # 业务全景的 currency 参数（金额的币种·接口约定补充）
        out.append(it)

    if kind == "products":
        key = {"code": t("code"), "name": t("name")}
        if not (key["code"] or key["name"]):
            info["skipped"] += 1
            return [], info
        primary = ("product", key, None)
        for f, fld in (("name", "name"), ("spec", "spec"), ("unit", "unit"), ("category", "category"), ("barcode", "barcode")):
            add("product", key, fld, t(f))
        add("product", key, "list_price", money("price"))
        add("product", key, "cost", money("cost"))
    elif kind == "customers":
        key = {"code": t("code"), "name": t("name"), "phone_fp": pii_fp("phone", rec.get("phone")),
               "email_fp": pii_fp("email", rec.get("email")), "tax_fp": pii_fp("tax_id", rec.get("tax_id"))}
        if not (key["code"] or key["name"]):
            info["skipped"] += 1
            return [], info
        primary = ("customer", key, None)
        add("customer", key, "name", key["name"])
    elif kind == "sales":
        when = when_of(rec.get("date"))
        key = {"order_no": t("order_no"), "customer": t("customer"), "customer_code": t("customer_code")}
        if not key["order_no"] and not (key["customer"] and str(rec.get("date") or "").strip()):
            info["skipped"] += 1
            return [], info
        if not key["order_no"]:
            key["date"] = t("date")
        primary = ("order", key, when)
        add("order", key, "customer", key["customer"], when)
        add("order", key, "order_date", t("date"), when)
        line = {"product": t("product"), "product_code": t("product_code"), "qty": num(rec.get("qty")),
                "price": money("price"), "amount": money("amount"), "currency": t("currency")}
        add("order", key, "line_item", {k: v for k, v in line.items() if v not in (None, "")}, when)
    elif kind == "inventory":
        key = {"code": t("code"), "name": t("product")}
        if not (key["code"] or key["name"]):
            info["skipped"] += 1
            return [], info
        primary = ("product", key, None)
        wh = t("warehouse")
        q = num(rec.get("qty"))
        add("product", key, "stock_qty", {"qty": q, "warehouse": wh} if wh else q)
        add("product", key, "stock_value", money("cost"))
    elif kind == "receivables":
        cust, code, inv = t("customer"), t("customer_code"), t("invoice_no")
        if inv:
            key = {"invoice_no": inv, "customer": cust, "customer_code": code}
            primary = ("invoice", key, None)
            add("invoice", key, "customer", cust)
            add("invoice", key, "amount_due", money("balance"))
            add("invoice", key, "invoice_amount", money("amount"))
            add("invoice", key, "due_date", t("due"))
        elif cust or code:
            key = {"code": code, "name": cust}
            primary = ("customer", key, None)
            add("customer", key, "receivable_balance", money("balance"))
            add("customer", key, "receivable_due", t("due"))
        else:
            info["skipped"] += 1
            return [], info
    elif kind == "journal":
        doc = t("doc_no")
        if not doc:
            info["skipped"] += 1
            return [], info
        booking = {"amount": money("amount"), "debit": money("debit"), "credit": money("credit"), "dc": t("dc"),
                   "account": t("account"), "contra": t("contra"), "currency": t("currency"), "date": t("date")}
        primary = ("invoice", {"invoice_no": doc}, when_of(rec.get("date")))
        add("invoice", {"invoice_no": doc}, "booking", {k: v for k, v in booking.items() if v not in (None, "")},
            when_of(rec.get("date")))
    if primary is not None:
        ent, key, when = primary
        n_custom = 0
        for k, raw in rec.items():
            if not str(k).startswith(CUSTOM) or n_custom >= MAX_CUSTOM or not str(raw if raw is not None else "").strip():
                continue
            n_custom += 1
            if k in pii_keys or _PII_VALUE.search(str(raw)):
                fp = pii_fp("custom", raw)
                add(ent, key, k, {"fp": fp} if fp else None, when)
                continue
            val = t(k)
            if restricted and val:
                from poc_pharma.shared import compute_guard
                masked = compute_guard.mask_price(val, None)
                if masked != val:
                    info["masked"] += 1
                val = masked
            add(ent, key, k, val, when)
    for it in out:
        it["tainted"] = tainted
    info["tainted"] = 1 if (tainted and out) else 0
    return out, info


# ── 批次 ───────────────────────────────────────────────────────────────────
def _name_enc(name: str) -> str:
    from poc_pharma.shared import field_crypto
    n = str(name or "")[:120]
    if not n:
        return ""
    if field_crypto.encryption_on():
        return field_crypto.encrypt(n)
    ext = n.rsplit(".", 1)[-1][:8] if "." in n else ""
    return f"mask:{n[:1]}…{('.' + ext) if ext else ''}"


def _name_view(s: str) -> str:
    if s.startswith("mask:"):
        return s[5:]
    if s.startswith(("enc:", "plain:")):
        from poc_pharma.shared import field_crypto
        out = field_crypto.decrypt(s)
        return "" if out.startswith("（") else out
    return s


def source_of(vendor: str) -> str:
    from poc_pharma.shared import erp_vendors as ev
    v = ev.BY_KEY.get(vendor)
    return f"erp:{v.family}" if v else "erp:other"


_TASKS: set[asyncio.Task[Any]] = set()
_SEM: dict[int, asyncio.Semaphore] = {}
_NO_EXTRA_KW: dict[str, bool] = {"v": False}        # 业务全景这一版不认 legal_entity / currency 参数 → 不再带
FAILED_CAP = 200_000
META_TTL = 48 * 3600


def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    import os
    try:
        return max(lo, min(hi, int(os.getenv(name, str(default)))))
    except ValueError:
        return default


def chunk_rows() -> int:
    return _env_int("ERP_INGEST_CHUNK", 500, 50, 5000)


def _sem() -> asyncio.Semaphore:
    """同一时刻最多几批在往业务全景里写（默认 1·ERP_INGEST_CONCURRENCY）——几十万行的导入不把主服务拖慢。"""
    loop_id = id(asyncio.get_running_loop())
    if loop_id not in _SEM:
        _SEM[loop_id] = asyncio.Semaphore(_env_int("ERP_INGEST_CONCURRENCY", 1, 1, 4))
    return _SEM[loop_id]


async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


async def _meta_put(eid: int, bid: int, meta: dict[str, Any]) -> None:
    try:
        await (await _redis()).set(f"erp:bmeta:{int(eid)}:{int(bid)}", json.dumps(meta, ensure_ascii=False), ex=META_TTL)
    except Exception:  # noqa: BLE001
        pass


async def _meta_get(eid: int, bid: int) -> dict[str, Any] | None:
    try:
        raw = await (await _redis()).get(f"erp:bmeta:{int(eid)}:{int(bid)}")
        d = json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001
        return None
    return d if isinstance(d, dict) else None


async def _failed_put(eid: int, bid: int, failed: list[str]) -> None:
    try:
        r = await _redis()
        k = f"erp:bfail:{int(eid)}:{int(bid)}"
        await r.delete(k)
        if failed:
            await r.set(k, json.dumps(failed[:FAILED_CAP]), ex=META_TTL)
    except Exception:  # noqa: BLE001
        pass


async def _failed_get(eid: int, bid: int) -> list[str]:
    try:
        raw = await (await _redis()).get(f"erp:bfail:{int(eid)}:{int(bid)}")
        d = json.loads(raw) if raw else []
    except Exception:  # noqa: BLE001
        return []
    return [str(x) for x in d] if isinstance(d, list) else []


async def create_batch(eid: int, uid: Any, *, vendor: str, edition: str, kind: str, via: str, name: str, sha: str,
                       mapping: dict[str, Any], rows_total: int) -> int:
    return await _backend.insert({"enterprise_id": int(eid), "source": source_of(vendor), "vendor": vendor or "other",
                                  "edition": edition[:40], "kind": kind, "via": via, "name_enc": _name_enc(name),
                                  "sha256": sha[:64], "mapping": mapping, "rows_total": int(rows_total), "status": "running",
                                  "created_by": int(uid) if str(uid or "").isdigit() else None})


async def _map_custom(eid: int, source: str, field: str, cache: dict[str, str]) -> str:
    """「custom:<原名>」→ 企业确认过的统一字段（C12 的 field_mapping.map_field·没有这个模块 / 没确认过 → 原样）。"""
    if not field.startswith(CUSTOM):
        return field
    if field in cache:
        return cache[field]
    out = field
    try:
        from poc_pharma.shared import field_mapping  # type: ignore[attr-defined]
        m = await field_mapping.map_field(int(eid), source, field[len(CUSTOM):])
        if isinstance(m, str) and m.strip():
            out = m.strip()
    except Exception:  # noqa: BLE001
        pass
    cache[field] = out
    return out


async def _record(bv: Any, eid: int, items: list[dict[str, Any]]) -> list[Any]:
    """把一块断言交给业务全景：有批量接口（record_assertions）用批量；否则逐条。不认 legal_entity / currency → 去掉再试。"""
    many = getattr(bv, "record_assertions", None)
    if callable(many):
        try:
            res = await many(int(eid), items if not _NO_EXTRA_KW["v"] else
                             [{k: v for k, v in it.items() if k not in ("legal_entity", "currency")} for it in items])
            if isinstance(res, list) and len(res) == len(items):
                return res
        except Exception as exc:  # noqa: BLE001
            print(f"[erp_batches] 批量记断言失败，改逐条: {type(exc).__name__}")
    out: list[Any] = []
    for it in items:
        kw = dict(it)
        if _NO_EXTRA_KW["v"]:
            kw.pop("legal_entity", None)
            kw.pop("currency", None)
        try:
            out.append(await bv.record_assertion(int(eid), **kw))
        except TypeError:
            _NO_EXTRA_KW["v"] = True
            kw.pop("legal_entity", None)
            kw.pop("currency", None)
            try:
                out.append(await bv.record_assertion(int(eid), **kw))
            except Exception:  # noqa: BLE001
                out.append(None)
        except Exception as exc:  # noqa: BLE001 - 业务全景那边出错：记失败·不中断整批
            print(f"[erp_batches] 记断言失败: {type(exc).__name__}")
            out.append(None)
    return out


async def ingest_chunk(eid: int, uid: Any, bid: int, *, kind: str, vendor: str, edition: str, via: str,
                       records: list[dict[str, Any]], restricted: list[bool], first_row: int, confidence: float,
                       pii_keys: frozenset[str] = frozenset(), legal_entity: str = "",
                       only: set[str] | None = None, cache: dict[str, str] | None = None,
                       date_order: str = "") -> dict[str, Any]:
    """一块行（行号从 first_row 起·1 起算）→ 业务全景。only = 只重记这些「行:字段」（重跑失败行用）。
    → {assertions, failed, masked, skipped, tainted, failed_keys}"""
    bv = _bizview()
    src = source_of(vendor)
    c: dict[str, Any] = {"assertions": 0, "failed": 0, "masked": 0, "skipped": 0, "tainted": 0, "failed_keys": []}
    items: list[dict[str, Any]] = []
    keys: list[str] = []
    cache = {} if cache is None else cache
    by = int(uid) if str(uid or "").isdigit() else None
    for j, rec in enumerate(records):
        n = first_row + j
        its, info = assertions_for(kind, rec, restricted=restricted[j] if j < len(restricted) else True, pii_keys=pii_keys,
                                   date_order=date_order)
        if only is None:
            for k in ("masked", "skipped", "tainted"):
                c[k] += info[k]
        for it in its:
            fk = f"{n}:{it['field']}"
            if only is not None and fk not in only:
                continue
            fld = await _map_custom(eid, src, it["field"], cache)
            kw: dict[str, Any] = {"source": src, "source_ref": f"erp_batch:{bid}:{n}", "entity_kind": it["entity_kind"],
                                  "entity_key": it["entity_key"], "field": fld, "value": it["value"], "as_of": it["as_of"],
                                  "evidence": {"batch": bid, "row": n, "kind": kind, "vendor": vendor, "edition": edition,
                                               "via": via, **({"raw_field": it["field"]} if fld != it["field"] else {})},
                                  "confidence": confidence, "tainted": bool(it["tainted"]), "by_uid": by}
            if legal_entity:
                kw["legal_entity"] = legal_entity
            if it.get("currency"):
                kw["currency"] = it["currency"]
            items.append(kw)
            keys.append(fk)
    if items:
        res = await _record(bv, eid, items) if bv is not None else [None] * len(items)
        for fk, aid in zip(keys, res):
            if aid:
                c["assertions"] += 1
            else:
                c["failed"] += 1
                c["failed_keys"].append(fk)
    return c


async def finish_batch(eid: int, bid: int, c: dict[str, Any], *, kind: str, vendor: str, via: str) -> str:
    status = "done"
    if c["failed"] and c["assertions"]:
        status = "partial"
    elif c["failed"] and not c["assertions"]:
        status = "failed"
    await _backend.update(eid, bid, status=status, **{k: c[k] for k in _COUNT_KEYS})
    _log("erp_import_done", eid=eid, batch=bid, kind=kind, vendor=vendor, via=via, status=status,
         **{k: c[k] for k in _COUNT_KEYS if k != "rows_done"})
    return status


_COUNT_KEYS = ("rows_done", "assertions", "failed", "masked", "skipped", "tainted")


def _spawn(coro: Any) -> None:
    task = asyncio.get_running_loop().create_task(coro)
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def _pause() -> float:
    return _env_int("ERP_INGEST_PAUSE_MS", 50, 0, 2000) / 1000.0


async def _run_file(eid: int, uid: Any, bid: int, *, resume_from: int = 0, only: set[str] | None = None) -> str:
    """后台流式导入一批（文件按块读·每块一次写进业务全景·块与块之间让出一下）。resume_from = 已导完的行数（续跑）。"""
    from poc_pharma.shared import erp_import as ei
    meta = await _meta_get(eid, bid)
    b = await _backend.get(eid, bid)
    if not meta or not b:
        await _backend.update(eid, bid, status="failed")
        return "failed"
    names = await ei.restricted_names()
    if names is None:                                   # 名单读不到：不往下记（下次续跑再试）
        await _backend.update(eid, bid, status="failed")
        return "failed"
    c: dict[str, Any] = {k: int(b.get(k) or 0) for k in _COUNT_KEYS} if (resume_from or only) else \
        {k: 0 for k in _COUNT_KEYS}
    failed: list[str] = await _failed_get(eid, bid) if (resume_from or only) else []
    if only is not None:
        failed = [f for f in failed if f not in only]
        c["failed"] = max(0, c["failed"] - len(only))
    m: dict[str, int] = {k: int(v) for k, v in meta["m"].items()}
    extra = [(int(i), str(ck)) for i, ck in meta.get("extra") or []]
    pii_keys = frozenset(meta.get("pii_keys") or [])
    cache: dict[str, str] = {}
    gen = ei.iter_rows(meta["name"], meta["path"], skip=int(meta["skip"]), start=resume_from, chunk=chunk_rows())
    row_no = resume_from
    async with _sem():
        try:
            while True:
                rows = await asyncio.to_thread(next, gen, None)
                if rows is None:
                    break
                first = row_no + 1
                row_no += len(rows)
                if only is not None and not any(f.split(":", 1)[0].isdigit() and first <= int(f.split(":", 1)[0]) <= row_no
                                                for f in only):
                    continue
                recs = [{**{f: (r[i] if i < len(r) else "") for f, i in m.items()},
                         **{ck: (r[i] if i < len(r) else "") for i, ck in extra}} for r in rows]
                rst = [ei.row_restricted(r, names) for r in rows]
                got = await ingest_chunk(eid, uid, bid, kind=meta["kind"], vendor=meta["vendor"], edition=meta["edition"],
                                         via="file", records=recs, restricted=rst, first_row=first,
                                         confidence=float(meta["conf"]), pii_keys=pii_keys,
                                         legal_entity=str(meta.get("legal_entity") or ""), only=only, cache=cache,
                                         date_order=str(meta.get("date_order") or ""))
                for k in ("assertions", "failed", "masked", "skipped", "tainted"):
                    c[k] += got[k]
                failed += got["failed_keys"]
                if only is None:
                    c["rows_done"] = row_no
                    await _backend.update(eid, bid, **{k: c[k] for k in _COUNT_KEYS})
                if _pause():
                    await asyncio.sleep(_pause())
        except Exception as exc:  # noqa: BLE001 - 读文件 / 写进度出错：停在这里（已导的行数记着·可续跑）
            print(f"[erp_batches] 导入中断: {type(exc).__name__}")
            await _backend.update(eid, bid, status="failed", **{k: c[k] for k in _COUNT_KEYS})
            await _failed_put(eid, bid, failed)
            return "failed"
        finally:
            gen.close()
    await _failed_put(eid, bid, failed)
    return await finish_batch(eid, bid, c, kind=meta["kind"], vendor=meta["vendor"], via="file")


async def start_file_import(user: dict[str, Any], *, token: str, kind: str, vendor: str, edition: str,
                            mapping: dict[str, Any] | None, legal_entity: str = "", wait: bool = False,
                            date_format: str = "auto") -> dict[str, Any]:
    """确认导入（老板 / 经理）：取暂存 → 按人确认的列对应建批次 → 后台流式逐块记进业务全景。
    没配加密钥匙 → 不导（D2-3）；日期格式判不出又没人选 → 不导、请人选（D2-4）。"""
    from poc_pharma.shared import erp_import as ei
    from poc_pharma.shared import erp_vendors as ev
    eid, uid = int(user["enterprise_id"]), user.get("user_id")
    if not ei.encryption_ready():
        raise ErpImportError("no_key", ei.NO_KEY_MSG)
    if not bizview_ready(eid):
        raise ErpImportError("bizview_off")
    st = await ei.load_stage(token, eid, uid)
    if not st:
        raise ErpImportError("expired")
    if st["rows"] > ei.import_max_rows():
        raise ErpImportError("too_many")
    header, head_rows, skip = await asyncio.to_thread(ei.read_head, st["name"], st["path"], ei.DATE_SCAN_ROWS)
    a = ei.analyze(header, kind=kind, vendor=vendor)
    if not a["kind"]:
        raise ErpImportError("unknown_kind")
    m, basis = ei.apply_mapping(a["kind"], header, a["mapping"], a["basis"], mapping)
    if not ei._must_ok(a["kind"], m):
        raise ErpImportError("missing")
    dv = ei.date_view(m, head_rows, date_format)
    if dv["need_choice"]:
        raise ErpImportError("date_format", dv["note"])
    if await ei.restricted_names() is None:
        raise ErpImportError("names")
    vend = vendor if vendor in ev.BY_KEY else (a["vendor"] if a["vendor"] in ev.BY_KEY else "")
    ed = edition if any(edition == k for k, _n in (ev.BY_KEY[vend].editions if vend else ())) else ""
    # 对不上统一字段的列原样保留成「custom:<原列名>」（做自定义字段映射·现在只保证数据不丢）
    used = set(m.values())
    extra = [(i, custom_key(h)) for i, h in enumerate(header) if i not in used and custom_key(h)]
    pii_cols = ei.pii_columns(header)
    # 依据：全部是官方依据 / 人手确认 → 0.95；有按经验对上的列 → 0.8（业务全景按这个排把握）
    conf = 0.95 if all(b in ("official", "manual") for b in basis.values()) else 0.8
    bid = await create_batch(eid, uid, vendor=vend, edition=ed, kind=a["kind"], via="file", name=st["name"], sha=st["sha"],
                             mapping={f: header[i] for f, i in m.items()}, rows_total=st["rows"])
    await _meta_put(eid, bid, {"name": st["name"], "path": st["path"], "skip": skip, "m": m, "extra": extra,
                               "pii_keys": sorted(ck for i, ck in extra if i in pii_cols), "kind": a["kind"],
                               "vendor": vend, "edition": ed, "conf": conf, "legal_entity": legal_entity[:80],
                               "date_order": dv["order"] if dv["needed"] else ""})
    await ei.drop_stage(token)
    _log("erp_import_start", eid=eid, uid=uid, batch=bid, kind=a["kind"], vendor=vend, rows=st["rows"])
    if wait:
        await _run_file(eid, uid, bid)
    else:
        _spawn(_run_file(eid, uid, bid))
    b = await _backend.get(eid, bid)
    return {"ok": True, "batch": view(b or {}), "date_format": dv}


async def resume(user: dict[str, Any], bid: int, *, wait: bool = False) -> dict[str, Any]:
    """续跑（文件导入被打断的那一批·从已导完的那一行接着来）/ 重跑失败的那几条（导完但有记不进的）。"""
    eid, uid = int(user["enterprise_id"]), user.get("user_id")
    b = await _backend.get(eid, int(bid))
    if not b:
        raise ErpImportError("not_found")
    if str(user.get("role") or "") != "boss" and str(b.get("created_by")) != str(uid):
        raise ErpImportError("not_yours")
    st = view(b)["status"]
    if st == "running":
        raise ErpImportError("running")
    if st == "revoked" or b.get("via") != "file":
        raise ErpImportError("cannot_resume")
    from poc_pharma.shared import erp_import as _ei
    if not _ei.encryption_ready():          # D2-3：钥匙后来被拿掉了 → 不续跑（撤销不受影响·那是往回收）
        raise ErpImportError("no_key", _ei.NO_KEY_MSG)
    meta = await _meta_get(eid, int(bid))
    import os
    if not meta or not os.path.isfile(str(meta.get("path") or "")):
        raise ErpImportError("file_gone")
    done = int(b.get("rows_done") or 0)
    only: set[str] | None = None
    if done >= int(b.get("rows_total") or 0):
        only = set(await _failed_get(eid, int(bid)))
        if not only:
            raise ErpImportError("nothing")
    await _backend.update(eid, int(bid), status="running")
    coro = _run_file(eid, uid, int(bid), resume_from=0 if only else done, only=only)
    if wait:
        await coro
    else:
        _spawn(coro)
    return {"ok": True, "batch": view(await _backend.get(eid, int(bid)) or b), "mode": "rerun_failed" if only else "resume"}


async def start_records_import(eid: int, uid: Any, *, vendor: str, edition: str, kind: str, records: list[dict[str, Any]],
                               label: str, pii_keys: frozenset[str] = frozenset(), legal_entity: str = "",
                               wait: bool = True) -> dict[str, Any]:
    """一次性把一批统一字段记进业务全景（官方接口同步的单页也走这里拼成一批）。同一套记法·同样可撤销。"""
    from poc_pharma.shared import erp_import as ei
    if not bizview_ready(eid):
        raise ErpImportError("bizview_off")
    names = await ei.restricted_names()
    if names is None:
        raise ErpImportError("names")
    bid = await create_batch(eid, uid, vendor=vendor, edition=edition, kind=kind, via="api", name=label, sha="",
                             mapping={}, rows_total=len(records))

    async def _go() -> None:
        async with _sem():
            c = await ingest_chunk(eid, uid, bid, kind=kind, vendor=vendor, edition=edition, via="api", records=records,
                                   restricted=[ei.row_restricted(list(r.values()), names) for r in records], first_row=1,
                                   confidence=0.95, pii_keys=pii_keys, legal_entity=legal_entity)
        c["rows_done"] = len(records)
        await finish_batch(eid, bid, c, kind=kind, vendor=vendor, via="api")
    if wait:
        await _go()
    else:
        _spawn(_go())
    b = await _backend.get(eid, bid)
    return {"ok": True, "batch": view(b or {})}


def _ts(v: Any) -> int | None:
    if v is None:
        return None
    if hasattr(v, "timestamp"):
        return int(v.timestamp())
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def view(b: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.shared import erp_import as ei
    status = str(b.get("status") or "")
    upd = _ts(b.get("updated_at")) or 0
    if status == "running" and upd and time.time() - upd > STALE_SEC:
        status = "interrupted"
    mp = b.get("mapping")
    if isinstance(mp, str):
        try:
            mp = json.loads(mp)
        except ValueError:
            mp = {}
    return {"id": b.get("id"), "vendor": b.get("vendor") or "", "vendor_name": ei.vendor_name(str(b.get("vendor") or "")),
            "edition": b.get("edition") or "", "kind": b.get("kind") or "", "kind_cn": ei.KIND_CN.get(str(b.get("kind")), ""),
            "via": b.get("via") or "file", "source": b.get("source") or "", "name": _name_view(str(b.get("name_enc") or "")),
            "rows_total": b.get("rows_total") or 0, "rows_done": b.get("rows_done") or 0,
            "assertions": b.get("assertions") or 0, "failed": b.get("failed") or 0, "masked": b.get("masked") or 0,
            "skipped": b.get("skipped") or 0, "tainted": b.get("tainted") or 0, "status": status,
            "void_state": b.get("void_state") or "", "voided": b.get("voided") or 0, "mapping": mp or {},
            "created_by": b.get("created_by"), "created_at": _ts(b.get("created_at")), "revoked_at": _ts(b.get("revoked_at"))}


async def _void(eid: int, b: dict[str, Any], by_uid: Any) -> tuple[str, int]:
    """让业务全景把这一批断言标作废（不删）。业务全景没有这个接口 / 出错 → ("pending", 0)。"""
    bv = _bizview()
    fn = getattr(bv, "void_assertions", None) if bv is not None else None
    if not callable(fn):
        return "pending", 0
    try:
        n = await fn(int(eid), source=str(b.get("source") or ""), source_ref_prefix=f"erp_batch:{int(b['id'])}:",
                     by_uid=int(by_uid) if str(by_uid or "").isdigit() else None, reason="erp_batch_revoked")
    except Exception as exc:  # noqa: BLE001
        print(f"[erp_batches] 作废标记没打上: {type(exc).__name__}")
        return "pending", 0
    return ("done", int(n or 0)) if n is not None else ("pending", 0)


async def revoke(user: dict[str, Any], bid: int) -> dict[str, Any]:
    """撤销一批：老板任何批次；经理只能撤销自己导入的。正在导入的不让撤（导完再撤）。撤销 = 作废标记，不删。"""
    eid, uid = int(user["enterprise_id"]), user.get("user_id")
    b = await _backend.get(eid, int(bid))
    if not b:
        raise ErpImportError("not_found")
    if str(user.get("role") or "") != "boss" and str(b.get("created_by")) != str(uid):
        raise ErpImportError("not_yours")
    if b.get("status") == "revoked":
        return {"ok": True, "batch": view(b)}
    if view(b)["status"] == "running":
        raise ErpImportError("running")
    state, n = await _void(eid, b, uid)
    await _backend.update(eid, int(bid), status="revoked", void_state=state, voided=n,
                          revoked_by=int(uid) if str(uid or "").isdigit() else None, revoked=True)
    _log("erp_import_revoke", eid=eid, uid=uid, batch=bid, void_state=state, voided=n)
    return {"ok": True, "batch": view(await _backend.get(eid, int(bid)) or b)}


API_LIST_MAX = 20           # 列表里最多带几条官方接口同步的批次（人工导入的另算·互不挤占）
EMPTY_API_KEEP_DAYS = 7     # 没有任何记录的接口批次留几天


async def prune_empty_api(eid: int) -> int:
    """清掉没有任何记录的接口同步批次（之前每小时每个种类都会建一条·里面什么都没有，没有可撤销的东西）。只删：官方接口来的 +
    0 行 0 条记录 + 已结束（done / failed）+ 建了超过 EMPTY_API_KEEP_DAYS 天。人工导入的、有数据的一条不动。"""
    try:
        return int(await _backend.prune_empty_api(int(eid), EMPTY_API_KEEP_DAYS))
    except Exception:  # noqa: BLE001
        return 0


async def list_batches(eid: int, limit: int = 50) -> list[dict[str, Any]]:
    """本企业的批次（新→旧）。撤销了但作废标记还没打上的，顺手再试一次。
    F3（Y-5）：人工导入的（最近 limit 条）与官方接口同步的（最近 API_LIST_MAX 条）分开取再合起来——接口批次再多也挤不掉人工的。"""
    lim = max(1, min(200, int(limit)))
    rows = await _backend.list(int(eid), lim, api=False) + await _backend.list(int(eid), API_LIST_MAX, api=True)
    rows.sort(key=lambda b: -int(b["id"]))
    for b in rows:
        if b.get("status") == "revoked" and b.get("void_state") == "pending":
            state, n = await _void(int(eid), b, b.get("revoked_by"))
            if state == "done":
                await _backend.update(int(eid), int(b["id"]), void_state="done", voided=n)
                b.update(void_state="done", voided=n)
    return [view(b) for b in rows]


def _log(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass


__all__ = ["DDL", "ErpImportError", "assertions_for", "custom_key", "list_batches", "revoke", "start_file_import",
           "start_records_import", "use_memory", "view"]
