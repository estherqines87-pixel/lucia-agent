"""业务全景·内部来源接入：把本机已有的业务数据记成断言。

先接这几处（只读它们的表·一个字不改它们的逻辑）：
  - Lucia 自己的订单（orders）/ 客户（customers）/ 现行正常价（prices·受管制品类的价存成「已抹」）；
  - 电商订单（ecom_orders·买家手机号只用来算指纹认人，不存明文）；
  - 收款对账里已配上的流水（recon_txns·回款凭证）；
  - 单据识别里人确认过的单据（doc_records·发票 / 送货单 / 快递单 / 对账单 / 名片 / 营业执照）；
  - 进销存 / 财务软件导出文件「预览确认后」的行（erp_import 的统一字段）→ `ingest_erp_rows`（确认导入那一步由 C4 接·这
里给映射）。做法：后台循环每 BIZVIEW_SYNC_SEC（默认 900 秒·0 = 不跑）扫一遍；每条记录算一个摘要，**没变就跳过**（
bizview_sync_state），变了才按字段写断言（同一出处同一值不重复写）。只在客户独立实例（单租户）上跑；中央多租户先不扫。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import time
from typing import Any

from poc_pharma.shared import bizview as bv

LIMIT = 5000
DOC_LIMIT = 2000
_PLAT_RE = re.compile(r"^[a-z0-9_\-]{1,30}$")


def _digest(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def _ts(v: Any) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _date_ts(v: Any) -> float | None:
    """「2026-11-03」「2026/11/03」「2026年11月3日」→ 时间戳；认不出 → None。"""
    s = str(v or "").strip()
    mm = re.match(r"^(\d{4})\D{1,2}(\d{1,2})\D{1,2}(\d{1,2})", s)
    if not mm:
        return None
    import datetime as dt
    try:
        return dt.datetime(int(mm.group(1)), int(mm.group(2)), int(mm.group(3))).timestamp()
    except ValueError:
        return None


# ── 每条来源记录 → 一组断言（纯函数·测试直接对）────────────────────────────────────
def lucia_order(r: dict[str, Any]) -> tuple[str, str, list[dict[str, Any]]]:
    oid = str(r["order_id"])
    hints = {"lucia_id": oid, "customer": {"lucia_id": str(r.get("customer_id") or ""), "name": str(r.get("customer_name") or "")}}
    t = _ts(r.get("ts"))
    out = [{"kind": "order", "hints": hints, "field": "total_amount", "value": r.get("total_amount"), "as_of": t},
           {"kind": "order", "hints": hints, "field": "status", "value": str(r.get("status") or ""), "as_of": t},
           {"kind": "order", "hints": hints, "field": "order_date", "value": t, "as_of": t}]
    if r.get("sales_person"):
        out.append({"kind": "order", "hints": hints, "field": "owner", "value": str(r["sales_person"]), "as_of": t})
    return "lucia", f"lucia:order:{oid}", out


def lucia_customer(r: dict[str, Any]) -> tuple[str, str, list[dict[str, Any]]]:
    cid = str(r["customer_id"])
    hints = {"lucia_id": cid, "name": str(r.get("customer_name") or ""), "phone": str(r.get("contact_phone") or "")}
    out = [{"kind": "customer", "hints": hints, "field": f, "value": r.get(f)}
           for f in ("customer_type", "tier", "is_vip", "province") if r.get(f) not in (None, "")]
    if r.get("lc"):
        out.append({"kind": "customer", "hints": hints, "field": "last_contact_at", "value": _ts(r["lc"]), "as_of": _ts(r["lc"])})
    if not out:
        out.append({"kind": "customer", "hints": hints, "field": "name", "value": hints["name"]})
    return "lucia", f"lucia:customer:{cid}", out


def lucia_price(r: dict[str, Any]) -> tuple[str, str, list[dict[str, Any]]]:
    pid = str(r["product_id"])
    hints: dict[str, Any] = {"lucia_id": pid, "name": str(r.get("product_name") or ""), "spec": str(r.get("spec") or ""),
                             "category": str(r.get("category") or "")}
    t = _ts(r.get("ts"))
    out: list[dict[str, Any]] = [{"kind": "product", "hints": hints, "field": "category", "value": hints["category"]}]
    for f in ("retail_price", "wholesale_price"):     # 出厂价不进业务全景（出厂价可见性只归老板·永不下放）
        if r.get(f) is not None:
            out.append({"kind": "product", "hints": hints, "field": f, "value": r[f], "as_of": t})
    return "lucia", f"lucia:price:{pid}", out


def ecom_order(r: dict[str, Any], phone: str = "") -> tuple[str, str, list[dict[str, Any]]] | None:
    plat = str(r.get("platform") or "")
    if not _PLAT_RE.match(plat):
        return None
    src = f"ecom:{plat}"
    items = r.get("items")
    if isinstance(items, str):
        try:
            items = json.loads(items)
        except ValueError:
            items = []
    items = [{"name": str(i.get("name") or "")[:200], "qty": i.get("qty")} for i in (items or []) if isinstance(i, dict)][:50]
    hints: dict[str, Any] = {"order_no": str(r["order_no"]), "items": items}
    if r.get("tracking_no"):
        hints["tracking_no"] = str(r["tracking_no"])
    if phone:
        hints["customer"] = {"phone": phone}
    out: list[dict[str, Any]] = [
           {"kind": "order", "hints": hints, "field": "status", "value": str(r.get("status") or ""), "as_of": _ts(r.get("upd"))},
           {"kind": "order", "hints": hints, "field": "total_amount", "value": r.get("amount"), "as_of": _ts(r.get("created")),
            "currency": str(r.get("currency") or "").upper()},
           {"kind": "order", "hints": hints, "field": "items", "value": items}]
    if r.get("paid"):
        out.append({"kind": "order", "hints": hints, "field": "paid_at", "value": _ts(r["paid"]), "as_of": _ts(r["paid"])})
    if r.get("shipped"):
        out.append({"kind": "order", "hints": hints, "field": "shipped_at", "value": _ts(r["shipped"]), "as_of": _ts(r["shipped"])})
    return src, f"{src}:{r['order_no']}", out


def recon_txn(r: dict[str, Any], items: list[dict[str, Any]] | None = None) -> tuple[str, str, list[dict[str, Any]]] | None:
    """items：这笔流水配上的那张电商订单的商品——带上它，存的时候就能按商品判受管制（原来线索只有订单号：订单金额抹了、这条「
    已付金额」原样存）。没给 = 与原来一样（读出口另有一道按整个订单判）。"""
    ref = str(r.get("order_ref") or "")
    if ref.startswith("orders:"):
        hints: dict[str, Any] = {"lucia_id": ref.split(":", 1)[1]}
    elif ref.startswith("ecom:") and ref.count(":") >= 2:
        _e, plat, no = ref.split(":", 2)
        if not _PLAT_RE.match(plat):
            return None
        hints = {"order_no": no, "scope": f"ecom:{plat}"}
        if items:
            hints["items"] = items
    else:
        return None
    t = _ts(r.get("t"))
    ev = {"doc_kind": "bank_slip", "ref": f"recon:{r['id']}"}
    return "lucia", f"lucia:recon:{r['id']}", [
        {"kind": "order", "hints": hints, "field": "paid_at", "value": t or True, "as_of": t, "evidence": ev},
        {"kind": "order", "hints": hints, "field": "paid_amount", "value": r.get("amount"), "as_of": t, "evidence": ev}]


def _fields(result: dict[str, Any]) -> dict[str, str]:
    return {str(f.get("key")): str(f.get("value") or "") for f in (result.get("fields") or []) if f.get("value")}


def _item_names(result: dict[str, Any]) -> list[str]:
    """单据明细行里的品名与规格（只取这两栏的文字·数量 / 单价 / 金额不取）。"""
    out: list[str] = []
    for row in result.get("items") or []:
        for c in (row.get("cells") or []) if isinstance(row, dict) else []:
            if isinstance(c, dict) and c.get("key") in ("name", "spec") and str(c.get("value") or "").strip():
                out.append(str(c["value"]).strip())
    return out


def doc_record(rid: int, doc_type: str, result: dict[str, Any]) -> tuple[str, str, list[dict[str, Any]]] | None:
    """人确认过的单据 → 断言（来源 doc·凭证种类 = 单据类型）。受管制品类的金额在识别时已抹（「【依规不显示】」→ 记成已抹）。
    发票 / 送货单：明细里的品名留一份在凭证里——原来线索里没有商品明细，名单后来才变的补不上（开票金额照出）。"""
    f = _fields(result)
    ref = f"doc:{doc_type}:{rid}"
    ev: dict[str, Any] = {"doc_kind": doc_type, "ref": f"doc_record:{rid}"}
    if doc_type in ("invoice", "delivery_note"):
        ev = bv.evidence_items(ev, _item_names(result)) or ev
    out: list[dict[str, Any]] = []
    if doc_type == "invoice":
        no = (f.get("invoice_code", "") + f.get("invoice_no", "")) if f.get("invoice_no") else ""
        if not no:
            return None
        hints = {"invoice_no": no, "customer": {"name": f.get("buyer_name", ""), "tax_id": f.get("buyer_tax_id", "")}}
        t = _date_ts(f.get("issue_date"))
        out += [{"kind": "invoice", "hints": hints, "field": "invoiced_at", "value": t or f.get("issue_date"), "as_of": t, "evidence": ev},
                {"kind": "invoice", "hints": hints, "field": "invoice_amount", "value": f.get("total"), "as_of": t, "evidence": ev}]
    elif doc_type == "delivery_note":
        hints = {"code": f.get("note_no") or f"DN{rid}", "customer": {"name": f.get("receiver", "")}}
        t = _date_ts(f.get("date"))
        out += [{"kind": "order", "hints": hints, "field": "delivered_at", "value": t or f.get("date") or True, "as_of": t, "evidence": ev}]
        if f.get("total"):
            out.append({"kind": "order", "hints": hints, "field": "total_amount", "value": f["total"], "as_of": t, "evidence": ev})
    elif doc_type == "express":
        if not f.get("tracking_no"):
            return None
        hints = {"tracking_no": f["tracking_no"]}
        t = _date_ts(f.get("date"))
        out += [{"kind": "order", "hints": hints, "field": "shipped_at", "value": t or True, "as_of": t, "evidence": ev}]
        if f.get("carrier"):
            out.append({"kind": "order", "hints": hints, "field": "carrier", "value": f["carrier"], "evidence": ev})
    elif doc_type == "statement":
        if not f.get("counterparty"):
            return None
        hints = {"name": f["counterparty"]}
        t = _date_ts(f.get("date"))
        out += [{"kind": "customer", "hints": hints, "field": "statement_closing", "value": f.get("closing"), "as_of": t,
                 "evidence": {**ev, "period": f.get("period", "")[:40]}}]
    elif doc_type == "business_card":
        if not f.get("company"):
            return None
        hints = {"name": f["company"], "phone": f.get("mobile") or f.get("phone") or "", "email": f.get("email", "")}
        out += [{"kind": "customer", "hints": hints, "field": "contact_person", "value": f.get("name", ""), "evidence": ev}]
        if f.get("address"):
            out.append({"kind": "customer", "hints": hints, "field": "address", "value": f["address"], "evidence": ev})
    elif doc_type == "business_license":
        if not f.get("name"):
            return None
        hints = {"name": f["name"], "tax_id": f.get("uscc", "")}
        out += [{"kind": "customer", "hints": hints, "field": "name", "value": f["name"], "evidence": ev}]
        if f.get("address"):
            out.append({"kind": "customer", "hints": hints, "field": "address", "value": f["address"], "evidence": ev})
    else:
        return None
    return "doc", ref, [x for x in out if x.get("value") not in (None, "")]


# 进销存 / 财务软件导出（erp_import 的统一字段）→ 断言模板
_ERP_MAP: dict[str, tuple[str, dict[str, str], dict[str, str]]] = {
    # kind: (实体类型, {线索键: 统一字段}, {断言字段: 统一字段})
    "products": ("product", {"product_code": "code", "name": "name", "spec": "spec", "category": "category"},
                 {"unit": "unit", "category": "category", "retail_price": "price"}),
    "customers": ("customer", {"customer_code": "code", "name": "name", "phone": "phone"},
                  {"contact_person": "contact", "address": "address"}),
    "sales": ("order", {"order_no": "order_no"}, {"order_date": "date", "total_amount": "amount", "qty": "qty"}),
    "inventory": ("product", {"product_code": "code", "name": "product"}, {"stock": "qty", "cost": "cost"}),
    "receivables": ("customer", {"name": "customer"}, {"receivable": "balance", "due_date": "due"}),
}


def erp_rows(vendor: str, kind: str, rows: list[dict[str, Any]], batch_ref: str) -> tuple[str, list[tuple[str, list[dict[str, Any]]]]]:
    """erp_import 统一字段的行 → (来源, [(出处, 断言…)])。认不出的表 → (来源, [])。"""
    v = re.sub(r"[^a-z0-9_\-]", "", str(vendor or "").lower())[:30] or "import"
    src = f"erp:{v}"
    spec = _ERP_MAP.get(kind)
    if not spec:
        return src, []
    ekind, hint_map, field_map = spec
    out: list[tuple[str, list[dict[str, Any]]]] = []
    for i, r in enumerate(rows[:50_000]):
        hints: dict[str, Any] = {hk: str(r.get(uf) or "") for hk, uf in hint_map.items() if r.get(uf)}
        if kind == "sales" and r.get("customer"):
            hints["customer"] = {"name": str(r["customer"])}
        if kind == "sales" and r.get("product"):
            hints["items"] = [{"name": str(r["product"]), "qty": r.get("qty")}]
        if not hints:
            continue
        t = _date_ts(r.get("date")) if kind == "sales" else None
        asr = [{"kind": ekind, "hints": hints, "field": f, "value": r.get(uf), "as_of": t}
               for f, uf in field_map.items() if r.get(uf) not in (None, "")]
        if asr:
            out.append((f"{batch_ref}:{i}", asr))
    return src, out


# ── 写入（一批共用一个连接·摘要没变就跳过）─────────────────────────────────────────
async def _apply(eid: int, batch: list[tuple[str, str, list[dict[str, Any]]]], *, by_uid: int | None = None,
                 legal_entity: str | None = None, use_digest: bool = True) -> int:
    if not batch:
        return 0
    names = await bv._rx_names()
    if names is None and use_digest:
        # 后台同步这一轮读不到受管制品名单 → 这一轮不写（原来把所有金额存成「已抹」并记下摘要，名单恢复后摘要没变 = 永远不重写
        # = 界面上这些金额一直「依规不显示」）。下一轮读得到再同步；已有的数据读出口照样从严。
        print("[bizview] 本机来源同步：受管制品名单读不到，这一轮不写（下一轮再试）")
        return 0
    # 摘要里带上名单的指纹：名单变了（老板后来才把品类列进红线 / 产品改了品类）→ 所有记录下一轮按新名单重判一遍，判定结果变
    # 了的追加一条新断言（现值随之变成「已抹」/ 恢复）；没变的同值不重复写。账本照旧只追加、旧值不改写——旧断言里的明文由读
    # 出口那一道（bizview._ReadGuard）兜住。
    sig = _digest(sorted(names)) if names is not None else "none"
    st = await bv.get_settings(eid)
    n = 0
    notes: list[tuple[int, int, str]] = []      # 「有新说法」的通知：出了库会话再发（见 bizview._record）
    try:
        async with bv._store.session() as s:
            for i in range(0, len(batch), 500):
                chunk = batch[i:i + 500]
                dig = {ref: _digest([asr, sig]) if use_digest else "" for _src, ref, asr in chunk}
                have = await s.get_digests(eid, list(dig)) if use_digest else {}
                for src, ref, asr in chunk:
                    if use_digest and have.get(ref) == dig[ref]:
                        continue
                    for a in asr:
                        try:
                            await bv._record(s, eid, src, ref, a["kind"], a["hints"], a["field"], a.get("value"),
                                             a.get("as_of"), a.get("evidence"), None, False, by_uid, legal_entity,
                                             a.get("currency"), names, st, notes=notes)
                            n += 1
                        except Exception as exc:  # noqa: BLE001 - 一条坏不连累整批
                            print(f"[bizview] 来源 {src} 一条没记上: {type(exc).__name__}")
                    if use_digest:
                        await s.put_digest(eid, ref, dig[ref])
    finally:
        await bv._flush_notes(notes)
    return n


async def ingest_erp_rows(eid: int, vendor: str, kind: str, rows: list[dict[str, Any]], *, batch_ref: str,
                          by_uid: int | None = None, legal_entity: str | None = None) -> int:
    """C4 确认导入后调：把这一批行记成断言（来源 erp:<厂商>·出处 batch_ref:行号·撤销用 bizview.void_assertions(前缀 batch_ref)）。
    返回写了几条（没变的不重复写）。关着 / 出错 → 0。不覆盖 Lucia 自己的产品 / 客户 / 订单表。"""
    try:
        if not bv.enabled(eid) or len(str(batch_ref or "")) < 3:
            return 0
        src, recs = erp_rows(vendor, kind, rows, str(batch_ref)[:100])
        return await _apply(int(eid or 0), [(src, ref, asr) for ref, asr in recs], by_uid=by_uid,
                            legal_entity=legal_entity, use_digest=False)
    except Exception as exc:  # noqa: BLE001
        print(f"[bizview] 导入行记断言失败: {type(exc).__name__}")
        return 0


# ── 读各来源表（真库）──────────────────────────────────────────────────────────────
async def _fetch(conn: Any, sql: str, *args: Any) -> list[dict[str, Any]]:
    try:
        return [dict(r) for r in await conn.fetch(sql, *args)]
    except Exception:  # noqa: BLE001 - 表 / 列还没有（老机器 / 没用这个功能）→ 这一类不接
        return []


def _unseal(blob: str) -> str:
    if not blob or not str(blob).startswith("enc:"):
        return ""
    try:
        from poc_pharma.shared import field_crypto
        out = field_crypto.decrypt(blob)
        return "" if out.startswith("（此消息") else out
    except Exception:  # noqa: BLE001
        return ""


async def collect(eid: int) -> list[tuple[str, str, list[dict[str, Any]]]]:
    """扫一遍本机来源表 → 待写的记录（还没比摘要）。"""
    from poc_pharma.db import db_client
    out: list[tuple[str, str, list[dict[str, Any]]]] = []
    ecom_items: dict[str, list[dict[str, Any]]] = {}       # 电商订单出处 → 商品（给对账流水带上·见 recon_txn）
    async with db_client.get_connection() as conn:
        for r in await _fetch(conn, "SELECT customer_id, customer_name, customer_type, tier, is_vip, province, contact_phone, "
                                    "EXTRACT(EPOCH FROM last_contact_at) AS lc FROM customers LIMIT $1", LIMIT):
            out.append(lucia_customer(r))
        for r in await _fetch(conn, "SELECT o.order_id, o.customer_id, c.customer_name, o.total_amount, o.status, o.sales_person, "
                                    "EXTRACT(EPOCH FROM o.order_date) AS ts FROM orders o LEFT JOIN customers c "
                                    "ON c.customer_id = o.customer_id ORDER BY o.order_date DESC LIMIT $1", LIMIT):
            out.append(lucia_order(r))
        rows = await _fetch(conn, "SELECT DISTINCT ON (p.product_id) p.product_id, p.product_name, p.category, p.spec, "
                                  "pr.retail_price, pr.wholesale_price, EXTRACT(EPOCH FROM pr.created_at) AS ts FROM products p "
                                  "JOIN prices pr ON pr.product_id = p.product_id WHERE pr.effective_to IS NULL "
                                  "AND pr.voided_at IS NULL ORDER BY p.product_id, pr.effective_from DESC, pr.price_id DESC LIMIT $1",
                            LIMIT)
        for r in rows:
            out.append(lucia_price(r))
        for r in await _fetch(conn, "SELECT id, platform, order_no, status, amount, currency, items, tracking_no, phone_enc, "
                                    "EXTRACT(EPOCH FROM paid_at) AS paid, EXTRACT(EPOCH FROM shipped_at) AS shipped, "
                                    "EXTRACT(EPOCH FROM created_pf) AS created, EXTRACT(EPOCH FROM updated_at) AS upd "
                                    "FROM ecom_orders WHERE enterprise_id=$1 ORDER BY updated_at DESC LIMIT $2", int(eid), LIMIT):
            x = ecom_order(r, _unseal(str(r.get("phone_enc") or "")))
            if x:
                out.append(x)
                ecom_items[f"ecom:{r.get('platform')}:{r.get('order_no')}"] = x[2][0]["hints"].get("items") or []
        for r in await _fetch(conn, "SELECT id, amount, EXTRACT(EPOCH FROM txn_time) AS t, order_ref FROM recon_txns "
                                    "WHERE enterprise_id=$1 AND status='matched' AND order_ref <> '' "
                                    "ORDER BY imported_at DESC LIMIT $2", int(eid), LIMIT):
            x = recon_txn(r, ecom_items.get(str(r.get("order_ref") or "")))
            if x:
                out.append(x)
        for r in await _fetch(conn, "SELECT id, doc_type, payload_enc FROM doc_records WHERE enterprise_id IS NOT DISTINCT FROM $1 "
                                    "AND status='confirmed' ORDER BY decided_at DESC LIMIT $2", int(eid), DOC_LIMIT):
            try:
                from poc_pharma.shared import field_crypto
                p = json.loads(field_crypto.decrypt(str(r["payload_enc"] or "")) or "{}")
            except Exception:  # noqa: BLE001
                continue
            x = doc_record(int(r["id"]), str(r["doc_type"]), (p or {}).get("result") or {})
            if x:
                out.append(x)
    return out


async def sync_once(eid: int) -> int:
    if not bv.enabled(eid):
        return 0
    return await _apply(int(eid or 0), await collect(int(eid or 0)))


def interval() -> float:
    try:
        return float(os.getenv("BIZVIEW_SYNC_SEC", "900") or 900)
    except ValueError:
        return 900.0


async def loop() -> None:
    """main 生命周期：每 BIZVIEW_SYNC_SEC 扫一遍本机来源（0 = 不跑）。只在单租户客户实例上跑；各种错吞掉，下一轮再试。"""
    await asyncio.sleep(float(os.getenv("BIZVIEW_SYNC_DELAY_SEC", "120") or 120))
    while True:
        sec = interval()
        if sec <= 0:
            await asyncio.sleep(3600)
            continue
        try:
            from poc_pharma.shared import tenant
            own = await tenant.own_eid() if not tenant.is_multi_tenant_sync() else None
            if own is not None:          # 认不出本机是哪家企业（库里没有企业行）→ 不扫，免得写到 0 号企业、界面上看不到
                eid = int(own)
                t0 = time.monotonic()
                n = await sync_once(eid)
                if n:
                    print(f"[bizview] 本机来源同步：写了 {n} 条（{time.monotonic() - t0:.1f}s）")
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            print(f"[bizview] 本机来源同步跳过: {type(exc).__name__}")
        await asyncio.sleep(max(60.0, sec))


__all__ = ["collect", "doc_record", "ecom_order", "erp_rows", "ingest_erp_rows", "loop", "lucia_customer", "lucia_order",
           "lucia_price", "recon_txn", "sync_once"]
