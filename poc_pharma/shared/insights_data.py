"""ERP 之上的经营增值（C8）·数据层：把 Lucia 自己的表 + 导入的进销存 / 财务导出 + 业务全景整理成统一记录（给 insights_core 算）。

来源（谁说了算按字段定·与「统一业务视图」同口径：金额 / 库存 / 应收以 ERP 导出为准，没有导出才用 Lucia 自己的）：
  · Lucia 自己的表：订单 orders（单据级总额·无行项目）/ 客户 / 产品库存 / 电商订单 ecom_orders（商品只有名称与数量）/
    收款对账 recon_txns（配上的流水 = 回款日期）/ 确认过的单据识别记录 doc_records（发票、送货单 → 采购价）；
  · 导入的导出文件（本模块 `import_file`·只读对方软件·**永远不往任何会计 / 进销存软件写东西**）：销售明细（可带成本 /
    退货数量）、应收余额、库存（可带在途 / 安全库存）、采购记录（供应商 / 单价 / 到货日期或交期）——存进本企业的分析表
    `insight_rows`，**不覆盖** Lucia 的产品 / 客户 / 订单表（那是另一个决定）；库存与应收是「某一刻的余额」，新导入整
    份替换旧的；销售与采购是流水，重复导入同一行不重复记（按内容指纹）。
  · 业务全景（C1 `shared/bizview`·没有 / 关着就跳过）：催收前问一句「别的系统是不是显示已付」，不一致就先核对、不起草不催。

表 `insight_rows`：迁移 0065 / schema.sql / 本模块 `_DDL` 三保险同一份（ddl_guard 排队逐句建·锁 test_release_1373_supply_upgrade）。
批次信息放 biz_docs（kind = insight_batch）。删一批 = 删它的行（老板 / 经理）。
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from poc_pharma.shared import byline, tabular
from poc_pharma.shared import insights_core as core

MIGRATION = "0065_insight_rows.sql"
BATCH_KIND = "insight_batch"
DATASETS = ("sales", "receivables", "inventory", "purchases")
DATASET_CN = {"sales": "销售明细", "receivables": "应收余额", "inventory": "库存", "purchases": "采购记录"}
SNAPSHOT = frozenset({"receivables", "inventory"})      # 某一刻的余额：新导入整份替换旧的

_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS insight_rows ("
    " id BIGSERIAL PRIMARY KEY, enterprise_id INTEGER, dataset VARCHAR(16) NOT NULL, batch_id BIGINT NOT NULL,"
    " row_key VARCHAR(64) NOT NULL, row_date DATE, party VARCHAR(200) NOT NULL DEFAULT '',"
    " item VARCHAR(200) NOT NULL DEFAULT '', item_code VARCHAR(80) NOT NULL DEFAULT '',"
    " ref_no VARCHAR(80) NOT NULL DEFAULT '', qty NUMERIC(18,4), amount NUMERIC(16,2), cost NUMERIC(16,2),"
    " extra JSONB NOT NULL DEFAULT '{}'::jsonb, created_at TIMESTAMPTZ NOT NULL DEFAULT now())",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_insight_rows_key ON insight_rows (COALESCE(enterprise_id, 0), dataset, row_key)",
    "CREATE INDEX IF NOT EXISTS idx_insight_rows_ds ON insight_rows (enterprise_id, dataset, row_date)",
    "CREATE INDEX IF NOT EXISTS idx_insight_rows_batch ON insight_rows (enterprise_id, batch_id)",
)

# 统一字段 ← 各家导出的列名（中文 ERP 常见叫法 + 英文 / 马来文常见叫法）。认列走 tabular（去空白括号·大小写不敏感）。
ALIASES: dict[str, dict[str, tuple[str, ...]]] = {
    "sales": {
        "date": ("单据日期", "日期", "录单日期", "订单日期", "销售日期", "业务日期", "开票日期", "date", "order date",
                 "invoice date", "tarikh"),
        "ref": ("销售订单号", "单据编号", "单据号", "订单编号", "订单号", "发票号", "invoice no", "order no", "document no",
                "doc no", "no. invois"),
        "customer": ("客户名称", "客户", "往来单位", "往来单位名称", "购货单位", "customer", "customer name", "pelanggan"),
        "item": ("存货名称", "物料名称", "商品全名", "商品名称", "品名", "产品名称", "item", "product", "item name",
                 "description", "produk"),
        "code": ("存货编码", "物料编码", "商品编号", "商品编码", "产品编码", "sku", "item code", "product code"),
        "qty": ("数量", "销售数量", "出库数量", "qty", "quantity", "kuantiti"),
        "price": ("单价", "含税单价", "销售单价", "unit price", "price", "harga"),
        "amount": ("价税合计", "金额", "含税金额", "销售金额", "销售额", "amount", "total", "line total", "jumlah"),
        "cost": ("成本", "成本金额", "销售成本", "出库成本", "cost", "cogs", "kos"),
        "returned_qty": ("退货数量", "退回数量", "退货量", "return qty", "returned qty"),
    },
    "receivables": {
        "customer": ("客户名称", "往来单位", "往来单位名称", "客户", "customer", "customer name", "pelanggan"),
        "ref": ("单据编号", "发票号", "发票号码", "单据号", "订单号", "invoice no", "document no", "doc no"),
        "amount": ("应收余额", "期末余额", "余额", "应收金额", "未收金额", "未收款", "balance", "outstanding", "amount due",
                   "baki"),
        "issued": ("单据日期", "开票日期", "日期", "业务日期", "invoice date", "date", "tarikh"),
        "due": ("到期日", "最晚收款日", "收款期限", "应收日期", "due date", "tarikh akhir"),
    },
    "inventory": {
        "item": ("存货名称", "物料名称", "商品全名", "商品名称", "品名", "产品名称", "item", "product", "item name"),
        "code": ("存货编码", "物料编码", "商品编号", "商品编码", "sku", "item code", "product code"),
        "stock": ("现存量", "库存量", "库存数量", "结存数量", "可用量", "现有库存", "on hand", "qty on hand", "stock",
                  "balance qty"),
        "in_transit": ("在途数量", "在途量", "采购在途", "在途", "on order", "in transit"),
        "safety": ("安全库存", "最低库存", "安全库存量", "库存下限", "safety stock", "min stock", "reorder level"),
        "unit": ("计量单位", "单位", "基本单位", "主计量单位", "unit", "uom"),
    },
    "purchases": {
        "date": ("单据日期", "订单日期", "采购日期", "下单日期", "日期", "order date", "po date", "date"),
        "supplier": ("供应商", "供应商名称", "供货单位", "供货商", "往来单位", "supplier", "vendor", "pembekal"),
        "item": ("存货名称", "物料名称", "商品全名", "商品名称", "品名", "产品名称", "item", "product", "item name"),
        "code": ("存货编码", "物料编码", "商品编号", "商品编码", "sku", "item code", "product code"),
        "qty": ("数量", "采购数量", "入库数量", "qty", "quantity"),
        "unit_price": ("单价", "含税单价", "采购单价", "不含税单价", "unit price", "price"),
        "amount": ("金额", "价税合计", "采购金额", "含税金额", "amount", "total"),
        "arrival": ("到货日期", "入库日期", "交货日期", "收货日期", "received date", "delivery date"),
        "lead_days": ("交期天", "交期", "交货期", "交货天数", "lead time", "lead days"),
        "currency": ("币种", "币别", "货币", "currency"),
    },
}
REQUIRED = {"sales": ("item", "qty", "date"), "receivables": ("customer", "amount"), "inventory": ("item", "stock"),
            "purchases": ("supplier", "item", "date")}
MONEY = {"amount", "cost", "price", "unit_price"}


class InsightImportError(ValueError):
    """导入失败（人话·调用方转 400）。"""


class InsightDateFormatError(InsightImportError):
    """日期格式判不出、要人选（D2-4·调用方转 409·界面提示去选「日期格式」）。"""


def _now() -> datetime:
    return datetime.now(UTC)


# ═══════════════════════════ 导入 ═══════════════════════════
def detect(name: str, raw: bytes) -> list[str]:
    """这份表像哪几种（按必需列都对上 + 对上的列多少排序）。"""
    try:
        rows = tabular.read_rows(name, raw)
    except tabular.TableError:
        return []
    scored = []
    for ds, al in ALIASES.items():
        _hi, mp = tabular.find_header(rows, al)
        if all(f in mp for f in REQUIRED[ds]):
            scored.append((len(mp) + (3 if ds == "purchases" and "supplier" in mp else 0)
                           + (3 if ds == "inventory" and "stock" in mp else 0), ds))
    return [ds for _s, ds in sorted(scored, reverse=True)]


_YMD = re.compile(r"^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})")
_DMY = re.compile(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})")
DATE_FIELDS: dict[str, tuple[str, ...]] = {"sales": ("date",), "receivables": ("issued", "due"), "inventory": (),
                                           "purchases": ("date", "arrival")}


def _date(v: Any, order: str | None = None) -> date | None:
    """日期文字 → 日期（只取日期部分·不经时区换算）。认 / 2026/11/1 / 2026年11月1日 / 20261101 / 01/11/2026。order=None（不是
    导入文件的调用方·读业务全景 / 单据识别里的日期）→ 老口径：01/11/2026 按日/月/年，中间那段 > 12 时按月/日/年。order
    给了（导入文件·D2-4）→ 与进销存导入同一处实现 `date_fmt.parse`：dmy / mdy 照人选的或判出来的读，"" = 没判出来只读
    说得通的、其余不猜。认不出 → None。"""
    if order is not None:
        from poc_pharma.shared import date_fmt
        return date_fmt.parse(v, order)
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = str(v or "").strip()
    if re.fullmatch(r"\d{8}", s):
        s = f"{s[:4]}-{s[4:6]}-{s[6:]}"
    try:
        m = _YMD.match(s)
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        m = _DMY.match(s)
        if m:
            a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            return date(y, a, b) if b > 12 else date(y, b, a)
    except ValueError:
        return None
    return None


def _num(v: Any) -> Decimal | None:
    s = str(v or "").strip().replace(",", "").replace("，", "")
    if not s:
        return None
    try:
        d = Decimal(re.sub(r"[^\d.\-]", "", s) or "x")
    except Exception:  # noqa: BLE001
        return None
    return d if d.is_finite() else None


def parse(dataset: str, name: str, raw: bytes, *, date_format: str = "auto") -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """导出文件 → 统一行（每行带 row_key 内容指纹）。认不出 → InsightImportError（人话）。
    date_format（D2-4）：auto / dmy / mdy——「01/02/2026」这种写法自动判不出（或两种都出现）时不猜，抛 InsightDateFormatError 让人选。"""
    if dataset not in DATASETS:
        raise InsightImportError("请选择这份表是销售明细、应收余额、库存还是采购记录")
    try:
        recs, info = tabular.records(name, raw, ALIASES[dataset], required=REQUIRED[dataset])
    except tabular.TableError as exc:
        kind = str(exc.args[0]) if exc.args else "bad_format"
        raise InsightImportError({"too_large": "文件太大（最多 10MB），请分几次导出",
                            "too_many_rows": "一次最多导入 2 万行，请分几次导出",
                            "empty": "文件是空的"}.get(kind, f"认不出这份{DATASET_CN[dataset]}：请保留软件导出时自带的列名"
                                                       f"（至少要有{'、'.join(_cn(f) for f in REQUIRED[dataset])}）")) from exc
    from poc_pharma.shared import date_fmt
    sc = date_fmt.scan(r.get(f) for r in recs for f in DATE_FIELDS.get(dataset, ()))
    dv = date_fmt.view(date_format, sc)
    if dv["need_choice"]:
        raise InsightDateFormatError(dv["note"])
    out: list[dict[str, Any]] = []
    skipped = 0
    for r in recs:
        row = _row(dataset, r, dv["order"])
        if row is None:
            skipped += 1
            continue
        row["row_key"] = hashlib.sha256(json.dumps([dataset, row["row_date"], row["party"], row["item"], row["item_code"],
                                                    row["ref_no"], row["qty"], row["amount"], row["cost"],
                                                    row["extra"]], default=str, ensure_ascii=False)
                                        .encode("utf-8")).hexdigest()[:40]
        out.append(row)
    info = {**info, "skipped": int(info.get("skipped") or 0) + skipped, "rows": len(out), "date_format": dv}
    return out, info


_CN_FIELD = {"item": "品名", "qty": "数量", "date": "日期", "customer": "客户", "amount": "金额", "stock": "库存数量",
             "supplier": "供应商"}


def _cn(f: str) -> str:
    return _CN_FIELD.get(f, f)


def _row(ds: str, r: dict[str, str], order: str = "") -> dict[str, Any] | None:
    from poc_pharma.shared import date_fmt

    def _date(v: Any) -> date | None:        # 导入文件的日期一律走同一处实现（按选定 / 判定的格式·读不通留空不换读法）
        return date_fmt.parse(v, order)

    base = {"row_date": None, "party": "", "item": "", "item_code": "", "ref_no": "", "qty": None, "amount": None,
            "cost": None, "extra": {}}
    if ds == "sales":
        d, qty = _date(r.get("date")), _num(r.get("qty"))
        item = (r.get("item") or r.get("code") or "").strip()
        if d is None or qty is None or not item:
            return None
        amt = tabular.money(r.get("amount"))
        price = tabular.money(r.get("price"))
        if amt is None and price is not None:
            amt = (price * qty).quantize(Decimal("0.01"))
        rq = _num(r.get("returned_qty"))
        base.update(row_date=d, party=(r.get("customer") or "").strip()[:200], item=item[:200],
                    item_code=(r.get("code") or "").strip()[:80], ref_no=(r.get("ref") or "").strip()[:80], qty=qty,
                    amount=amt, cost=tabular.money(r.get("cost")),
                    extra={"returned_qty": str(rq)} if rq is not None else {})
        return base
    if ds == "receivables":
        amt = tabular.money(r.get("amount"))
        cust = (r.get("customer") or "").strip()
        if amt is None or not cust:
            return None
        due = _date(r.get("due"))
        base.update(row_date=_date(r.get("issued")), party=cust[:200], ref_no=(r.get("ref") or "").strip()[:80],
                    amount=amt, extra={"due": due.isoformat()} if due else {})
        return base
    if ds == "inventory":
        item = (r.get("item") or r.get("code") or "").strip()
        stock = _num(r.get("stock"))
        if not item or stock is None:
            return None
        extra: dict[str, str] = {}
        for k in ("in_transit", "safety"):
            v = _num(r.get(k))
            if v is not None:
                extra[k] = str(v)
        if (r.get("unit") or "").strip():
            extra["unit"] = r["unit"].strip()[:16]
        base.update(item=item[:200], item_code=(r.get("code") or "").strip()[:80], qty=stock, extra=extra)
        return base
    # purchases
    d = _date(r.get("date"))
    sup = (r.get("supplier") or "").strip()
    item = (r.get("item") or r.get("code") or "").strip()
    if d is None or not sup or not item:
        return None
    qty = _num(r.get("qty"))
    up = tabular.money(r.get("unit_price"))
    amt = tabular.money(r.get("amount"))
    if up is None and amt is not None and qty:
        up = (amt / qty).quantize(Decimal("0.0001"))
    extra = {}
    if up is not None:
        extra["unit_price"] = str(up)
    arr = _date(r.get("arrival"))
    lead = _num(r.get("lead_days"))
    if arr is not None and arr >= d:
        extra["lead_days"] = str((arr - d).days)
    elif lead is not None and 0 <= lead <= 365:
        extra["lead_days"] = str(int(lead))
    if (r.get("currency") or "").strip():
        extra["currency"] = r["currency"].strip().upper()[:8]
    base.update(row_date=d, party=sup[:200], item=item[:200], item_code=(r.get("code") or "").strip()[:80], qty=qty,
                amount=amt, extra=extra)
    return base


async def _ensure(conn: Any) -> None:
    if _ENSURED["ok"]:
        return
    from poc_pharma.shared import ddl_guard
    await ddl_guard.run(conn, _DDL, label="经营分析数据")
    _ENSURED["ok"] = True


_ENSURED = {"ok": False}


async def import_file(eid: int | None, user: dict[str, Any], dataset: str, name: str, raw: bytes, *,
                      date_format: str = "auto") -> dict[str, Any]:
    """解析 → 记一个批次 → 写行（流水按指纹去重；余额类整份替换旧的）→ 回样本（受管制品钱类不显示）。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import biz_store
    if dataset == "auto":
        cand = detect(name, raw)
        if not cand:
            raise InsightImportError("认不出这是哪种表：请选择它是销售明细、应收余额、库存还是采购记录，并保留软件导出时自带的列名")
        dataset = cand[0]
    rows, info = parse(dataset, name, raw, date_format=date_format)
    if not rows:
        raise InsightImportError("文件里没有认出任何有效的行")
    bid = await biz_store.store().insert(BATCH_KIND, eid, {"dataset": dataset, "filename": str(name or "")[:120],
                                                           "rows": len(rows), "skipped": info.get("skipped", 0),
                                                           **byline.stamp(user),
                                                           "at": _now().isoformat()},
                                         status="active", owner_uid=int(user.get("user_id") or 0) or None, ref=dataset)
    added = 0
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        async with conn.transaction():
            if dataset in SNAPSHOT:
                await conn.execute("DELETE FROM insight_rows WHERE enterprise_id IS NOT DISTINCT FROM $1 AND dataset=$2",
                                   eid, dataset)
            for r in rows:
                res = await conn.execute(
                    "INSERT INTO insight_rows (enterprise_id, dataset, batch_id, row_key, row_date, party, item, item_code,"
                    " ref_no, qty, amount, cost, extra) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13::jsonb)"
                    " ON CONFLICT DO NOTHING", eid, dataset, bid, r["row_key"], r["row_date"], r["party"], r["item"],
                    r["item_code"], r["ref_no"], r["qty"], r["amount"], r["cost"], json.dumps(r["extra"]))
                added += 1 if str(res).endswith(" 1") else 0
    if dataset in SNAPSHOT:
        for old in await biz_store.store().list(BATCH_KIND, eid, status=("active",), ref=dataset, limit=200):
            if int(old["id"]) != int(bid):
                await biz_store.store().update(BATCH_KIND, eid, old["id"], {"status": "replaced"})
    names = await restricted_names()
    sample = [_sample(dataset, r, names) for r in rows[:8]]
    _audit("insight_import", eid=eid, dataset=dataset, rows=len(rows), added=added, batch=bid)
    return {"ok": True, "batch_id": bid, "dataset": dataset, "dataset_cn": DATASET_CN[dataset], "rows": len(rows),
            "added": added, "duplicates": len(rows) - added, "skipped": info.get("skipped", 0),
            "columns": info.get("columns", []), "sample": sample, "date_format": info.get("date_format") or {},
            "note": "只读你导出的文件，没有往任何会计 / 进销存软件里写东西。"}


def _sample(ds: str, r: dict[str, Any], names: set[str] | None) -> dict[str, Any]:
    from poc_pharma.shared import compute_guard
    hide = compute_guard.rx_hit([r.get("item") or "", r.get("item_code") or ""], names) if ds != "receivables" else names is None
    out: dict[str, Any] = {"date": r["row_date"].isoformat() if r.get("row_date") else "", "party": r.get("party") or "",
                           "item": r.get("item") or "", "ref": r.get("ref_no") or "",
                           "qty": core.qstr(r.get("qty"))}
    for k in ("amount", "cost"):
        v = r.get(k)
        out[k] = core.HIDDEN if (hide and v is not None) else (core.money(v) if v is not None else "")
    up = (r.get("extra") or {}).get("unit_price")
    if up is not None:
        out["unit_price"] = core.HIDDEN if hide else up
    return out


async def list_batches(eid: int | None) -> list[dict[str, Any]]:
    from poc_pharma.shared import biz_store
    out = []
    for d in await biz_store.store().list(BATCH_KIND, eid, status=("active",), limit=100):
        x = d.get("data") or {}
        out.append({"id": d["id"], "dataset": x.get("dataset"), "dataset_cn": DATASET_CN.get(str(x.get("dataset")), ""),
                    "filename": x.get("filename", ""), "rows": x.get("rows", 0), "by": x.get("by", ""),
                    "by_uid": x.get("by_uid"), "at": x.get("at", "")})
    await byline.show(out)     # 删了账号的显示「已离开的同事」·账号号不出接口
    return out


async def delete_batch(eid: int | None, batch_id: int) -> int:
    """删一批导入（它的行一起删）。返回删了几行；批次不存在 → -1。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import biz_store
    doc = await biz_store.store().get(BATCH_KIND, eid, int(batch_id))
    if not doc:
        return -1
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        res = await conn.execute("DELETE FROM insight_rows WHERE enterprise_id IS NOT DISTINCT FROM $1 AND batch_id=$2",
                                 eid, int(batch_id))
    await biz_store.store().update(BATCH_KIND, eid, int(batch_id), {"status": "removed"})
    try:
        return int(str(res).rsplit(" ", 1)[-1])
    except ValueError:
        return 0


# ═══════════════════════════ 读：统一记录 ═══════════════════════════
async def restricted_names() -> set[str] | None:
    """宽名单（compute_guard·品名 / 通用名 / 品牌名 / 编号 / 批准文号 + 品类名）。读不到 → None（调用方一律从严）。"""
    try:
        from poc_pharma.shared import compute_guard
        return await compute_guard.restricted_names()
    except Exception:  # noqa: BLE001
        return None


def restricted_fn(names: set[str] | None) -> Any:
    from poc_pharma.shared import compute_guard

    def _r(item: str) -> bool:
        return compute_guard.rx_hit([str(item or "")], names)
    return _r


def _d(v: Any) -> date | None:
    if isinstance(v, datetime):
        return (v if v.tzinfo else v.replace(tzinfo=UTC)).astimezone(UTC).date()
    if isinstance(v, date):
        return v
    return None


async def _imported(conn: Any, eid: int | None, dataset: str, since: date | None = None) -> list[dict[str, Any]]:
    await _ensure(conn)
    args: list[Any] = [eid, dataset]
    extra = ""
    if since is not None:
        args.append(since)
        extra = " AND (row_date IS NULL OR row_date >= $3)"
    rows = await conn.fetch("SELECT row_date, party, item, item_code, ref_no, qty, amount, cost, extra FROM insight_rows"
                            f" WHERE enterprise_id IS NOT DISTINCT FROM $1 AND dataset=$2{extra} ORDER BY id LIMIT 200000",
                            *args)
    out = []
    for r in rows:
        x = r["extra"]
        if isinstance(x, str):
            try:
                x = json.loads(x)
            except ValueError:
                x = {}
        out.append({**dict(r), "extra": x if isinstance(x, dict) else {}})
    return out


async def load(eid: int | None, today: date | None = None) -> dict[str, Any]:
    """统一记录 + 每个来源读到了多少（读不到的来源记在 errors 里·页面如实说缺什么）。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import tenant
    today = today or _now().date()
    since = today - timedelta(days=400)
    data: dict[str, Any] = {"orders": [], "lines": [], "payments": [], "ars": [], "stock": [], "purchases": [],
                            "sources": {}, "errors": []}
    order_by_ref: dict[str, dict[str, Any]] = {}
    try:
        async with db_client.get_connection() as conn:
            # ① Lucia 订单（单据级）
            try:
                p: list[Any] = [since]
                frag = tenant.tenant_and(eid, p, "o.")
                rows = await conn.fetch(
                    "SELECT o.order_id, o.total_amount, o.status, o.order_date, c.customer_name FROM orders o "
                    f"LEFT JOIN customers c ON c.customer_id = o.customer_id WHERE o.order_date >= $1{frag} "
                    "ORDER BY o.order_date LIMIT 100000", *p)
                for r in rows:
                    st = str(r["status"] or "").lower()
                    o = {"ref": f"orders:{r['order_id']}", "no": str(r["order_id"]), "customer": r["customer_name"] or "",
                         "amount": Decimal(str(r["total_amount"])) if r["total_amount"] is not None else None,
                         "date": _d(r["order_date"]), "status": st, "returned": st in core.RETURN_STATUS,
                         "source": "lucia"}
                    data["orders"].append(o)
                    order_by_ref[o["ref"]] = o
                data["sources"]["lucia_orders"] = len(rows)
            except Exception as exc:  # noqa: BLE001
                data["errors"].append(f"lucia_orders:{type(exc).__name__}")
            # ② 电商订单（商品只有名称与数量·不存单价）
            try:
                rows = await conn.fetch(
                    "SELECT platform, order_no, status, amount, COALESCE(paid_at, created_pf, imported_at) AS t, items "
                    "FROM ecom_orders WHERE enterprise_id IS NOT DISTINCT FROM $1 AND COALESCE(paid_at, created_pf, imported_at) >= $2 "
                    "LIMIT 100000", int(eid or 0), datetime.combine(since, datetime.min.time(), UTC))
                for r in rows:
                    st = str(r["status"] or "")
                    if st in ("closed", "pending_payment"):
                        continue
                    ref = f"ecom:{r['platform']}:{r['order_no']}"
                    items = r["items"]
                    if isinstance(items, str):
                        try:
                            items = json.loads(items)
                        except ValueError:
                            items = []
                    names = " ".join(str(i.get("name") or "") for i in (items or []) if isinstance(i, dict))
                    o = {"ref": ref, "no": str(r["order_no"]), "customer": "", "date": _d(r["t"]), "status": st,
                         "amount": Decimal(str(r["amount"])) if r["amount"] is not None else None,
                         "returned": st in ("refunded", "refunding"), "source": "ecom", "item_text": names}
                    data["orders"].append(o)
                    order_by_ref[ref] = o
                    for it in items or []:
                        if not isinstance(it, dict):
                            continue
                        q = core._dec(it.get("qty"))
                        if q is None or q <= 0 or o["date"] is None:
                            continue
                        data["lines"].append({"date": o["date"], "customer": "", "item": str(it.get("name") or ""),
                                              "code": str(it.get("sku") or ""), "qty": q, "amount": None, "cost": None,
                                              "returned_qty": q if o["returned"] else Decimal(0), "source": "ecom"})
                data["sources"]["ecom_orders"] = len(rows)
            except Exception as exc:  # noqa: BLE001
                data["errors"].append(f"ecom_orders:{type(exc).__name__}")
            # ③ 导入的销售明细 → 明细 + 按（客户, 单号或日期）合成的订单日期（给「不下单」用）
            try:
                rows = await _imported(conn, eid, "sales", since)
                seen: set[tuple[str, str]] = set()
                for r in rows:
                    d = r["row_date"]
                    data["lines"].append({"date": d, "customer": r["party"], "item": r["item"], "code": r["item_code"],
                                          "qty": r["qty"], "amount": r["amount"], "cost": r["cost"],
                                          "returned_qty": core._dec(r["extra"].get("returned_qty")) or Decimal(0),
                                          "source": "erp"})
                    k = (core.norm_name(r["party"]), r["ref_no"] or str(d))
                    if r["party"] and d and k not in seen:
                        seen.add(k)
                        data["orders"].append({"ref": f"erp:{r['ref_no'] or d}", "no": r["ref_no"], "customer": r["party"],
                                               "amount": None, "date": d, "status": "", "returned": False,
                                               "source": "erp", "count_only": True})
                data["sources"]["imported_sales"] = len(rows)
            except Exception as exc:  # noqa: BLE001
                data["errors"].append(f"imported_sales:{type(exc).__name__}")
            # ④ 回款：收款对账里配上的流水（到账日期 − 下单日期）
            try:
                rows = await conn.fetch(
                    "SELECT order_ref, txn_time, amount FROM recon_txns WHERE enterprise_id = $1 AND status = 'matched' "
                    "AND order_ref <> '' AND txn_time >= $2 LIMIT 100000", int(eid or 0),
                    datetime.combine(since, datetime.min.time(), UTC))
                matched = set()
                for r in rows:
                    o = order_by_ref.get(str(r["order_ref"]))
                    matched.add(str(r["order_ref"]))
                    if o is None or o.get("date") is None:
                        continue
                    data["payments"].append({"order_ref": o["ref"], "customer": o.get("customer") or "",
                                             "order_date": o["date"], "paid_date": _d(r["txn_time"]),
                                             "amount": Decimal(str(r["amount"]))})
                data["matched_refs"] = matched
                data["sources"]["recon_matched"] = len(rows)
                try:        # F3（R-1）：最近一次导入收款流水是什么时候——本机订单当应收时，用它判断「回款有没有人在记」
                    data["recon_latest"] = await conn.fetchval(
                        "SELECT max(imported_at) FROM recon_txns WHERE enterprise_id = $1", int(eid or 0))
                except Exception:  # noqa: BLE001 - 读不到 = 不知道（自动催收从严）
                    data["recon_latest"] = None
            except Exception as exc:  # noqa: BLE001
                data["matched_refs"] = set()
                data["errors"].append(f"recon:{type(exc).__name__}")
            # ⑤ 应收：导入的应收余额优先（财务软件说了算）；没有才用「没标回款、也没在对账里配上」的 Lucia 订单
            try:
                rows = await _imported(conn, eid, "receivables")
                for r in rows:
                    due = r["extra"].get("due")
                    data["ars"].append({"customer": r["party"], "ref": r["ref_no"], "amount": r["amount"],
                                        "issued": r["row_date"], "due": date.fromisoformat(due) if due else None,
                                        "source": "erp", "hidden": False})
                data["sources"]["imported_receivables"] = len(rows)
            except Exception as exc:  # noqa: BLE001
                data["errors"].append(f"imported_receivables:{type(exc).__name__}")
            if not data["ars"]:
                for o in data["orders"]:
                    if o["source"] != "lucia" or o["status"] in core.CLOSED_STATUS or o["ref"] in data["matched_refs"]:
                        continue
                    if o.get("amount") is None or o["date"] is None:
                        continue
                    data["ars"].append({"customer": o["customer"], "ref": o["no"], "amount": o["amount"], "issued": o["date"],
                                        "due": None, "source": "lucia", "hidden": False})
            # ⑥ 库存：导入的库存表优先；没导入的品用 Lucia 产品库存（在售的）
            try:
                imp = await _imported(conn, eid, "inventory")
                have = set()
                for r in imp:
                    x = r["extra"]
                    data["stock"].append({"item": r["item"], "code": r["item_code"], "stock": r["qty"],
                                          "in_transit": core._dec(x.get("in_transit")), "safety": core._dec(x.get("safety")),
                                          "unit": x.get("unit", ""), "source": "erp"})
                    have |= {core.norm_name(r["item"]), core.norm_name(r["item_code"])} - {""}
                p2: list[Any] = []
                frag = tenant.tenant_and(eid, p2)
                rows = await conn.fetch("SELECT product_id, product_name, stock, COALESCE(unit, '') AS unit FROM products "
                                        f"WHERE COALESCE(status, 'on_sale') = 'on_sale'{frag} LIMIT 50000", *p2)
                for r in rows:
                    if {core.norm_name(r["product_name"]), core.norm_name(r["product_id"])} & have:
                        continue
                    data["stock"].append({"item": r["product_name"], "code": r["product_id"], "stock": Decimal(int(r["stock"] or 0)),
                                          "in_transit": None, "safety": None, "unit": r["unit"], "source": "lucia"})
                data["sources"]["imported_inventory"] = len(imp)
                data["sources"]["lucia_products"] = len(rows)
            except Exception as exc:  # noqa: BLE001
                data["errors"].append(f"stock:{type(exc).__name__}")
            # ⑦ 采购：导入的采购记录
            try:
                rows = await _imported(conn, eid, "purchases", since)
                for r in rows:
                    x = r["extra"]
                    ld = x.get("lead_days")
                    data["purchases"].append({"date": r["row_date"], "supplier": r["party"], "item": r["item"],
                                              "code": r["item_code"], "qty": r["qty"], "unit_price": core._dec(x.get("unit_price")),
                                              "lead_days": int(ld) if str(ld or "").isdigit() else None,
                                              "currency": x.get("currency", ""), "source": "erp"})
                data["sources"]["imported_purchases"] = len(rows)
            except Exception as exc:  # noqa: BLE001
                data["errors"].append(f"imported_purchases:{type(exc).__name__}")
    except Exception as exc:  # noqa: BLE001 - 连不上库：整份空、如实报
        data["errors"].append(f"db:{type(exc).__name__}")
    # ⑧ 采购：确认过的单据（我方是购买方 / 收货方的发票、送货单）
    try:
        docs = await doc_purchases(eid)
        data["purchases"] += docs
        data["sources"]["doc_records"] = len(docs)
    except Exception as exc:  # noqa: BLE001
        data["errors"].append(f"doc_records:{type(exc).__name__}")
    # ⑨ 业务全景（C1·别的系统接进来的订单 / 发票）：订单日期并进「不下单」；没有导入的应收余额时，用全景里还欠着的发票
    bv = await bizview_records(eid, since)
    if bv["orders"] or bv["ars"]:
        data["sources"]["bizview_orders"] = len(bv["orders"])
        data["orders"] += bv["orders"]
        if not data["sources"].get("imported_receivables") and bv["ars"]:
            data["ars"] = bv["ars"]
            data["sources"]["bizview_receivables"] = len(bv["ars"])
            data["bizview_as_of"] = bv.get("as_of")
    return data


PAID_MARKS = frozenset({"paid", "completed", "closed", "refunded"})      # 有人把订单标成了「钱的事已了结」


async def _erp_synced_at(eid: int | None) -> float | None:
    """进销存 / 财务软件官方接口最近一次同步成功的时间（各家各种类里最新的·epoch 秒）。没连 / 读不到 → None。"""
    try:
        from poc_pharma.shared import erp_connect
        best = 0.0
        for key in erp_connect.ADAPTERS:
            for st in (await erp_connect.sync_state(int(eid or 0), key)).values():
                best = max(best, float((st or {}).get("last_ok") or 0))
        return best or None
    except Exception:  # noqa: BLE001
        return None


async def ar_meta(eid: int | None, data: dict[str, Any]) -> dict[str, str]:
    """应收是从哪来的、这份数据最近一次更新是什么时候（F3·R-1：自动催收据此判断「数据是不是太旧」）。绝不抛。
      imported = 导入的应收余额表 → 现在这一份的导入时间；
      bizview  = 业务全景里还欠着的发票 → 发票对象最近一次更新、或进销存 / 财务软件官方接口最近一次同步成功的时间
                 （同步在跑、只是这段时间发票没变化，数据也是新的）——两者取新的；
      lucia    = 没标回款、也没在对账里配上的本机订单 → 最近一次「有人在记回款」的痕迹：最近导入收款流水的时间，
                 或最近一张被标成已付 / 已完成的订单的下单日（标的时间表里没有，下单日不晚于它）——两者取新的；
      none     = 没有应收。
    as_of 读不出 = ""（调用方当作判断不了·从严）。"""
    out = {"source": "none", "as_of": ""}
    try:
        src = data.get("sources") or {}
        if src.get("imported_receivables"):
            out["source"] = "imported"
            from poc_pharma.shared import biz_store
            docs = await biz_store.store().list(BATCH_KIND, eid, status=("active",), ref="receivables", limit=1)
            out["as_of"] = str(((docs[0].get("data") or {}).get("at")) or "") if docs else ""
        elif src.get("bizview_receivables"):
            out["source"] = "bizview"
            ts = max(float(data.get("bizview_as_of") or 0), float(await _erp_synced_at(eid) or 0))
            out["as_of"] = datetime.fromtimestamp(ts, UTC).isoformat() if ts else ""
        elif data.get("ars"):
            out["source"] = "lucia"
            seen: list[date] = [o["date"] for o in data.get("orders") or []
                                if o.get("source") == "lucia" and o.get("status") in PAID_MARKS
                                and isinstance(o.get("date"), date)]
            recon = _d(data.get("recon_latest"))
            if recon is not None:
                seen.append(recon)
            out["as_of"] = max(seen).isoformat() if seen else ""
    except Exception:  # noqa: BLE001
        out["as_of"] = ""
    return out


def _cur(cur: dict[str, Any], *keys: str) -> Any:
    """业务全景当前值里取一个字段（值可能是原值，也可能是 {value, source…}）。"""
    for k in keys:
        v = cur.get(k)
        if isinstance(v, dict):
            v = v.get("value")
        if v not in (None, ""):
            return v
    return None


async def bizview_records(eid: int | None, since: date) -> dict[str, Any]:
    """业务全景里的订单 / 发票（C1 `bizview.entities`）→ 统一记录。没有业务全景 / 关着 / 出错 → 两个空列表（绝不抛）。
    只读、按 C1 算好的「当前值」用；字段名约定见交接第 9 节（date / amount / balance / due_date / customer / status）。"""
    out: dict[str, Any] = {"orders": [], "ars": []}     # 读到发票时另带 "as_of"：发票对象最近一次更新（epoch 秒·F3）
    try:
        from poc_pharma.shared import bizview  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - C1 没合进来 → 只用 Lucia 自己的表
        return out
    try:
        if not bizview.enabled(int(eid or 0)):
            return out
        for kind in ("order", "invoice"):
            cursor = None
            for _page in range(20):
                res = await bizview.entities(int(eid or 0), kind, limit=500, cursor=cursor)
                for it in (res or {}).get("items") or []:
                    cur = it.get("current") if isinstance(it.get("current"), dict) else {}
                    names = it.get("names") or []
                    d = _date(_cur(cur, "date", "order_date", "issue_date", "issued_at"))
                    cust = str(_cur(cur, "customer", "customer_name", "party") or "")
                    ref = str(_cur(cur, "ref_no", "number", "order_no", "invoice_no") or (names[0] if names else ""))
                    if kind == "order" and d is not None and d >= since and cust:
                        out["orders"].append({"ref": f"bizview:{it.get('entity_id')}", "no": ref, "customer": cust,
                                              "amount": None, "date": d, "status": str(_cur(cur, "status") or ""),
                                              "returned": False, "source": "bizview", "count_only": True})
                    elif kind == "invoice":
                        try:
                            up = float(it.get("updated_at") or 0)
                        except (TypeError, ValueError):
                            up = 0.0
                        if up > float(out.get("as_of") or 0):
                            out["as_of"] = up
                        bal = core._dec(_cur(cur, "balance", "outstanding", "amount_due"))
                        if bal is None or bal <= 0 or not cust:
                            continue
                        out["ars"].append({"customer": cust, "ref": ref, "amount": bal, "issued": d,
                                           "due": _date(_cur(cur, "due_date", "due")), "source": "bizview",
                                           "hidden": False})
                cursor = (res or {}).get("next")
                if not cursor:
                    break
    except Exception:  # noqa: BLE001
        return {"orders": [], "ars": []}
    return out


async def enterprise_name(eid: int | None) -> str:
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            if eid is not None:
                v = await conn.fetchval("SELECT name FROM enterprises WHERE enterprise_id=$1", int(eid))
            else:
                v = await conn.fetchval("SELECT name FROM enterprises ORDER BY enterprise_id LIMIT 1")
        return str(v or "")
    except Exception:  # noqa: BLE001
        return ""


def same_party(a: str, b: str) -> bool:
    """两个公司名是不是同一家（归一后互相包含·至少 2 个字）。"""
    x, y = core.norm_name(re.sub(r"(有限|责任|股份|集团|公司)", "", a or "")), core.norm_name(re.sub(r"(有限|责任|股份|集团|公司)", "", b or ""))
    return bool(x and y and len(min(x, y, key=len)) >= 2 and (x in y or y in x))


def doc_fields(result: dict[str, Any]) -> dict[str, str]:
    from poc_pharma.shared import doc_fields as dfm
    return {str(f.get("key")): str(f.get("value") or "") for f in (result.get("fields") or [])
            if f.get("value") and f.get("value") != dfm.PLACEHOLDER}


def doc_items(result: dict[str, Any]) -> list[dict[str, str]]:
    out = []
    for r in result.get("items") or []:
        out.append({str(c.get("key")): str(c.get("value") or "") for c in (r.get("cells") or [])})
    return out


async def confirmed_docs(eid: int | None, types: tuple[str, ...], limit: int = 500) -> list[dict[str, Any]]:
    """本企业确认过的单据（解密后的识别结果）。读不出的（换过钥匙）跳过。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import doc_records
    async with db_client.get_connection() as conn:
        rows = await conn.fetch(
            "SELECT id, doc_type, payload_enc, decided_at, created_at FROM doc_records WHERE enterprise_id IS NOT DISTINCT FROM $1 "
            "AND status='confirmed' AND doc_type = ANY($2::text[]) ORDER BY id DESC LIMIT $3", eid, list(types), int(limit))
    out = []
    for r in rows:
        p = doc_records._dec(str(r["payload_enc"] or ""))
        if not p:
            continue
        out.append({"id": int(r["id"]), "doc_type": r["doc_type"], "result": p.get("result") or {},
                    "source": str(p.get("source") or ""), "decided_at": r["decided_at"] or r["created_at"]})
    return out


async def doc_purchases(eid: int | None) -> list[dict[str, Any]]:
    """确认过的发票 / 送货单里，我方是购买方 / 收货方的那些 → 采购记录（单价来自明细·受管制品在识别时已藏成占位）。"""
    me = await enterprise_name(eid)
    if not me:
        return []
    out = []
    for d in await confirmed_docs(eid, ("invoice", "delivery_note")):
        f = doc_fields(d["result"])
        if d["doc_type"] == "invoice":
            if not same_party(f.get("buyer_name", ""), me) or same_party(f.get("seller_name", ""), me):
                continue
            sup, dt_s = f.get("seller_name", ""), f.get("issue_date", "")
        else:
            if not same_party(f.get("receiver", ""), me) or same_party(f.get("sender", ""), me):
                continue
            sup, dt_s = f.get("sender", ""), f.get("date", "")
        dd = _date(dt_s) or _d(d["decided_at"])
        if not sup or dd is None:
            continue
        for it in doc_items(d["result"]):
            name = it.get("name", "")
            if not name:
                continue
            out.append({"date": dd, "supplier": sup, "item": name, "code": "", "qty": _num(it.get("qty")),
                        "unit_price": tabular.money(it.get("price")), "lead_days": None, "currency": "",
                        "source": f"doc:{d['id']}"})
    return out


async def bizview_paid(eid: int | None, customer: str, refs: list[str]) -> str:
    """催收前问业务全景：别的系统（ERP / 银行 / 人确认过的）是不是显示这位客户已经付了。
    → "paid"（有来源说已付）/ ""（没说法 / 没有业务全景 / 判不了）。只读·绝不抛。字段名约定见交接第 9 节。"""
    try:
        from poc_pharma.shared import bizview  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - C1 没合进来 / 客户镜像没有 → 只用 Lucia 自己的表
        return ""
    try:
        if not bizview.enabled(int(eid or 0)):
            return ""
        for kind, hints in [("invoice", {"ref_no": r, "customer": customer}) for r in refs[:5] if r] + \
                [("customer", {"name": customer})]:
            res = await bizview.resolve_entity(int(eid or 0), kind, hints)
            ent = (res or {}).get("entity_id")
            if not ent or float((res or {}).get("confidence") or 0) < 0.8:
                continue
            state = await bizview.current_state(int(eid or 0), int(ent))
            if _says_paid(state):
                return "paid"
    except Exception:  # noqa: BLE001
        return ""
    return ""


_PAID_WORDS = ("paid", "settled", "已付", "已回款", "已收款", "已结清", "结清")


def _says_paid(state: Any) -> bool:
    if not isinstance(state, dict):
        return False
    fields = state.get("fields") if isinstance(state.get("fields"), dict) else state
    for k in ("payment_status", "paid", "status", "balance"):
        v = fields.get(k) if isinstance(fields, dict) else None
        if isinstance(v, dict):
            v = v.get("value")
        if k == "paid" and v is True:
            return True
        if k == "balance":
            d = core._dec(v)
            if d is not None and d == 0:
                return True
            continue
        if isinstance(v, str) and any(w in v.lower() for w in _PAID_WORDS):
            return True
    return False


def _audit(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass


__all__ = ["ALIASES", "BATCH_KIND", "DATASETS", "DATASET_CN", "InsightImportError", "MIGRATION", "bizview_paid",
           "confirmed_docs", "delete_batch", "detect", "doc_purchases", "enterprise_name", "import_file", "list_batches",
           "load", "parse", "restricted_fn", "restricted_names", "same_party"]
