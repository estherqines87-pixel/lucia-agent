"""支付和银行流水对账：导入银行流水 / 微信支付账单 / 支付宝账单（CSV / Excel），自动和订单对上。

**不直连银行**（也不接任何支付平台的查询接口）——只读客户自己导出的文件。读文件用 shared/tabular（编码 / 表头定位 / 金额 Decimal 都在那里）。

一笔流水 → 统一形状 {txn_id, merchant_order, time, amount(Decimal·收入为正), counterparty, memo, source}：
  - 银行流水「收入 / 支出」两列（贷方 / 借方）→ 收入 − 支出；只有「金额」一列时看「收 / 支」「借贷标志」列定正负；
  - 微信 / 支付宝账单的「收 / 支」= 支出 → 负数；退款记负数；状态是关闭 / 失败的不算。
对账规则（**只认分毫不差的金额·Decimal 相等**；拿不准的绝不自动配）：
  ① 单号对上：流水的商户单号或备注里出现某个订单号（≥6 位）→ 金额一致 = matched（ref）；金额不一致：少了 = partial（部分付款）、多了 = mismatch，都留人看；
  ② 金额 + 日期：收入流水、和订单金额完全相等、日期在 ±RECON_DAYS（默认 3）天内的订单——只有 1 个候选：付款方名称对得上客户名 = matched（amount_date），
     对不上 = suggested（要人点确认）；≥2 个候选 = ambiguous（列出候选让人选）；没有 = unmatched；
  ③ 一个订单只能被配一次（先到先得·按单号的先配）。支出 / 退款 / 金额为 0 的流水不配订单（status = skipped）。订单来源：
业务订单表 orders（客户 + 总额 + 下单日期）与电商订单 ecom_orders（订单号 + 实付 + 付款时间）。价格红线：对账页不出商
品名；配上的电商订单里有受管制品类商品时，订单金额不显示（与电商订单列表同口径）——**这笔流水自己的金额也不显示**（配上
/ 部分付款 / 金额不符 / 建议配对 / 候选里有这张订单时，流水金额就是或接近订单金额）。
"""
from __future__ import annotations

import hashlib
import re
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from poc_pharma.shared import tabular

ALIASES: dict[str, tuple[str, ...]] = {
    "txn_id": ("交易单号", "交易订单号", "微信订单号", "支付宝交易号", "流水号", "交易流水号", "凭证号", "交易参考号", "transaction id"),
    "merchant_order": ("商户单号", "商户订单号", "商家订单号", "merchant order no", "merchant order"),
    "time": ("交易时间", "交易创建时间", "付款时间", "交易日期", "记账日期", "入账时间", "transaction time", "date"),
    "amount": ("金额(元)", "金额（元）", "金额", "交易金额", "订单金额", "应结订单金额", "amount"),
    "income": ("收入金额", "贷方金额", "贷方发生额", "收入", "存入金额", "credit"),
    "expense": ("支出金额", "借方金额", "借方发生额", "支出", "取出金额", "debit"),
    "direction": ("收/支", "收支", "收支类型", "借贷标志", "借贷方向", "资金流向"),
    "counterparty": ("交易对方", "对方户名", "对方账户名", "对方名称", "付款方", "对方单位", "counterparty"),
    "memo": ("备注", "摘要", "交易摘要", "附言", "用途", "商品", "商品说明", "商品名称", "交易用途", "memo"),
    "status": ("当前状态", "交易状态", "状态"),
}
SOURCES = ("bank", "wechat", "alipay", "other")
_DEAD = ("关闭", "失败", "已撤销", "撤销", "closed", "failed")
_ORDER_NO = re.compile(r"[A-Za-z0-9-]{6,40}")

DDL = """
CREATE TABLE IF NOT EXISTS recon_txns (
    id               BIGSERIAL     PRIMARY KEY,
    enterprise_id    INTEGER       NOT NULL DEFAULT 0,
    source           VARCHAR(10)   NOT NULL,
    txn_key          VARCHAR(80)   NOT NULL,
    txn_time         TIMESTAMPTZ,
    amount           NUMERIC(14,2) NOT NULL,
    counterparty_enc TEXT          NOT NULL DEFAULT '',
    memo_enc         TEXT          NOT NULL DEFAULT '',
    ref_no           VARCHAR(80)   NOT NULL DEFAULT '',
    status           VARCHAR(12)   NOT NULL DEFAULT 'unmatched',
    rule             VARCHAR(12)   NOT NULL DEFAULT '',
    order_ref        VARCHAR(120)  NOT NULL DEFAULT '',
    candidates       JSONB         NOT NULL DEFAULT '[]'::jsonb,
    confirmed_by     BIGINT,
    imported_at      TIMESTAMPTZ   NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_recon_txns_key ON recon_txns (enterprise_id, source, txn_key);
CREATE INDEX IF NOT EXISTS idx_recon_txns_status ON recon_txns (enterprise_id, status);
"""
STATUSES = ("matched", "suggested", "ambiguous", "partial", "mismatch", "unmatched", "skipped")


@dataclass
class Txn:
    key: str
    time: float | None
    amount: Decimal
    counterparty: str
    memo: str
    ref_no: str = ""
    dead: bool = False


def enabled() -> bool:
    try:
        from poc_pharma.shared import runtime_flags
        return runtime_flags.is_on("FF_PAY_RECON")
    except Exception:  # noqa: BLE001
        return True


def _signed_amount(r: dict[str, str]) -> Decimal | None:
    inc, exp = tabular.money(r.get("income")), tabular.money(r.get("expense"))
    if inc is not None or exp is not None:
        return (inc or Decimal("0")) - (exp or Decimal("0"))
    amt = tabular.money(r.get("amount"))
    if amt is None:
        return None
    d = str(r.get("direction") or "").strip().lower()
    if d.startswith(("支", "借", "出")) or d in ("out", "debit", "expense"):
        return -abs(amt)
    return amt


def parse_txns(name: str, raw: bytes) -> tuple[list[Txn], dict[str, Any]]:
    from poc_pharma.shared.ecom_orders import parse_time
    recs, info = tabular.records(name, raw, ALIASES, required=())
    if "time" not in info["columns"] or not ({"amount", "income", "expense"} & set(info["columns"])):
        raise tabular.TableError("bad_format", ["time", "amount"])
    out: list[Txn] = []
    bad = footer = 0
    for r in recs:
        t = parse_time(r.get("time", ""))
        if t is None:
            footer += 1                       # 「合计」「共 N 笔」这类统计 / 说明行：日期认不出就不是一笔流水
            continue
        amt = _signed_amount(r)
        if amt is None:
            bad += 1
            continue
        tid = re.sub(r"\s+", "", r.get("txn_id", ""))[:60]
        cp, memo = r.get("counterparty", "")[:120], r.get("memo", "")[:300]
        key = tid or hashlib.sha256(f"{t}|{amt}|{cp}|{memo}".encode()).hexdigest()[:40]
        ref = re.sub(r"\s+", "", r.get("merchant_order", ""))[:80]
        out.append(Txn(key=key, time=t, amount=amt, counterparty=cp, memo=memo, ref_no=ref,
                       dead=any(w in str(r.get("status") or "").lower() for w in _DEAD)))
    info.update(txns=len(out), bad_amount=bad, skipped=int(info.get("skipped") or 0) + footer)
    return out, info


# ── 对账（纯函数·可单测）────────────────────────────────────────────────────────
def _norm_name(s: str) -> str:
    return re.sub(r"[\s（）()·.,，有限公司责任股份集团]", "", str(s or "")).lower()


def names_match(counterparty: str, customer: str) -> bool:
    a, b = _norm_name(counterparty), _norm_name(customer)
    return bool(a and b and len(min(a, b, key=len)) >= 2 and (a in b or b in a))


def match(txns: list[Txn], orders: list[dict[str, Any]], *, days: int = 3) -> list[dict[str, Any]]:
    """txns × orders → 每笔流水一条结果 {key, status, rule, order_ref, candidates}。orders 每项 {ref, no, amount(Decimal), time, customer}。"""
    by_no: dict[str, dict[str, Any]] = {str(o["no"]): o for o in orders if o.get("no")}
    used: set[str] = set()
    res: dict[str, dict[str, Any]] = {}
    window = days * 86400 + 1
    # ① 单号对上（先配·免得被同额的别的订单抢走）
    for t in txns:
        if t.dead or t.amount <= 0:
            res[t.key] = {"key": t.key, "status": "skipped", "rule": "", "order_ref": "", "candidates": []}
            continue
        hits = [no for no in ([t.ref_no] if t.ref_no else []) + _ORDER_NO.findall(t.memo) if no in by_no]
        if not hits:
            continue
        o = by_no[hits[0]]
        if o["ref"] in used:
            continue
        diff = t.amount - Decimal(str(o["amount"]))
        st = "matched" if diff == 0 else ("partial" if diff < 0 else "mismatch")
        res[t.key] = {"key": t.key, "status": st, "rule": "ref", "order_ref": o["ref"], "candidates": []}
        if st == "matched":
            used.add(o["ref"])
    # ② 金额 + 日期
    for t in txns:
        if t.key in res:
            continue
        cands = [o for o in orders if o["ref"] not in used and Decimal(str(o["amount"])) == t.amount
                 and (t.time is None or o.get("time") is None or abs(float(o["time"]) - t.time) <= window)]
        if not cands:
            res[t.key] = {"key": t.key, "status": "unmatched", "rule": "", "order_ref": "", "candidates": []}
        elif len(cands) > 1:
            res[t.key] = {"key": t.key, "status": "ambiguous", "rule": "amount_date", "order_ref": "",
                          "candidates": [c["ref"] for c in cands[:10]]}
        else:
            o = cands[0]
            sure = names_match(t.counterparty, str(o.get("customer") or ""))
            res[t.key] = {"key": t.key, "status": "matched" if sure else "suggested", "rule": "amount_date",
                          "order_ref": o["ref"], "candidates": [o["ref"]]}
            if sure:
                used.add(o["ref"])
    return [res[t.key] for t in txns]


# ── 存储 ──────────────────────────────────────────────────────────────────────
_DDL_DONE = False


async def _ensure(conn: Any) -> None:
    global _DDL_DONE
    if not _DDL_DONE:
        from poc_pharma.shared import ddl_guard
        await ddl_guard.run(conn, DDL, label="收款对账")
        _DDL_DONE = True


def _seal(text: str) -> str:
    from poc_pharma.shared import field_crypto
    return field_crypto.encrypt(text) if (text and field_crypto.encryption_on()) else ""


def _unseal(blob: str) -> str:
    from poc_pharma.shared import field_crypto
    if not blob or not blob.startswith("enc:"):
        return ""
    out = field_crypto.decrypt(blob)
    return "" if out.startswith("（此消息") else out


async def load_orders(eid: int, since: float) -> list[dict[str, Any]]:
    """待对账的订单：业务订单 + 电商订单（已经被配上的不再参与）。"""
    from poc_pharma.db import db_client
    out: list[dict[str, Any]] = []
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        used = {str(r["order_ref"]) for r in await conn.fetch(
            "SELECT order_ref FROM recon_txns WHERE enterprise_id=$1 AND status='matched' AND order_ref<>''", int(eid))}
        try:
            rows = await conn.fetch(
                "SELECT o.order_id, o.total_amount, o.order_date, c.customer_name FROM orders o "
                "LEFT JOIN customers c ON c.customer_id=o.customer_id WHERE o.order_date >= to_timestamp($1)", since)
            out += [{"ref": f"orders:{r['order_id']}", "no": str(r["order_id"]), "amount": Decimal(str(r["total_amount"])),
                     "time": r["order_date"].timestamp() if r["order_date"] else None, "customer": r["customer_name"] or ""}
                    for r in rows]
        except Exception as exc:  # noqa: BLE001 - 老库没有业务订单表：只对电商订单
            print(f"[recon] 业务订单读取跳过: {type(exc).__name__}")
        try:
            rows = await conn.fetch(
                "SELECT platform, order_no, amount, COALESCE(paid_at, created_pf) AS t, items FROM ecom_orders "
                "WHERE enterprise_id=$1 AND amount IS NOT NULL AND COALESCE(paid_at, created_pf, imported_at) >= to_timestamp($2) "
                "AND status NOT IN ('closed', 'pending_payment')", int(eid), since)
            out += [{"ref": f"ecom:{r['platform']}:{r['order_no']}", "no": str(r["order_no"]), "amount": Decimal(str(r["amount"])),
                     "time": r["t"].timestamp() if r["t"] else None, "customer": "", "items": r["items"]} for r in rows]
        except Exception as exc:  # noqa: BLE001
            print(f"[recon] 电商订单读取跳过: {type(exc).__name__}")
    return [o for o in out if o["ref"] not in used]


async def save(eid: int, source: str, txns: list[Txn], results: list[dict[str, Any]]) -> dict[str, int]:
    import json

    from poc_pharma.db import db_client
    counts: dict[str, int] = {}
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        for t, r in zip(txns, results, strict=True):
            await conn.execute(
                "INSERT INTO recon_txns (enterprise_id, source, txn_key, txn_time, amount, counterparty_enc, memo_enc, ref_no, "
                "status, rule, order_ref, candidates) VALUES ($1,$2,$3,to_timestamp($4),$5,$6,$7,$8,$9,$10,$11,$12::jsonb) "
                "ON CONFLICT (enterprise_id, source, txn_key) DO NOTHING",
                int(eid), source, t.key, t.time, t.amount, _seal(t.counterparty), _seal(t.memo), t.ref_no[:80],
                r["status"], r["rule"], r["order_ref"], json.dumps(r["candidates"]))
            counts[r["status"]] = counts.get(r["status"], 0) + 1
    return counts


async def list_txns(eid: int, status: str = "", limit: int = 300) -> list[dict[str, Any]]:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        rows = await conn.fetch(
            "SELECT * FROM recon_txns WHERE enterprise_id=$1 AND ($2='' OR status=$2) ORDER BY txn_time DESC NULLS LAST, id DESC "
            "LIMIT $3", int(eid), status, int(limit))
    return [dict(r) for r in rows]


async def set_match(eid: int, txn_id: int, order_ref: str, uid: Any) -> bool:
    """人工确认 / 改配 / 取消（order_ref 空 = 取消配对）。一个订单只能配一笔：已被别的流水配上的订单不让再配。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        async with conn.transaction():
            if order_ref:
                taken = await conn.fetchval("SELECT id FROM recon_txns WHERE enterprise_id=$1 AND order_ref=$2 AND status='matched' "
                                            "AND id<>$3 LIMIT 1", int(eid), order_ref, int(txn_id))
                if taken:
                    return False
            res = await conn.execute(
                "UPDATE recon_txns SET status=$3, rule=$4, order_ref=$5, confirmed_by=$6 WHERE enterprise_id=$1 AND id=$2",
                int(eid), int(txn_id), "matched" if order_ref else "unmatched", "manual" if order_ref else "",
                order_ref, int(uid) if uid is not None else None)
    return str(res).endswith(" 1")


def _cands(r: dict[str, Any]) -> list[str]:
    c = r.get("candidates")
    if isinstance(c, str):
        import json
        try:
            c = json.loads(c)
        except ValueError:
            c = []
    return [str(x) for x in c] if isinstance(c, list) else []


def linked_refs(rows: list[dict[str, Any]]) -> set[str]:
    """这些流水关联到的订单：配上的（order_ref）+ 候选里的。"""
    out: set[str] = set()
    for r in rows:
        if r.get("order_ref"):
            out.add(str(r["order_ref"]))
        out.update(_cands(r))
    return out


def view(r: dict[str, Any], rx_refs: set[str]) -> dict[str, Any]:
    t = r.get("txn_time")
    cands = _cands(r)
    hidden = str(r.get("order_ref") or "") in rx_refs or any(c in rx_refs for c in cands)
    return {"id": r.get("id"), "source": r.get("source"), "time": t.timestamp() if hasattr(t, "timestamp") else t,
            "amount": None if hidden else f"{Decimal(str(r.get('amount') or 0)):.2f}", "amount_hidden": hidden,
            "counterparty": _unseal(str(r.get("counterparty_enc") or ""))[:60],
            "memo": _unseal(str(r.get("memo_enc") or ""))[:120], "ref_no": r.get("ref_no"), "status": r.get("status"),
            "rule": r.get("rule"), "order_ref": r.get("order_ref"),
            "candidates": cands, "order_amount_hidden": hidden}


def rx_refs(orders: list[dict[str, Any]], names: set[str] | None) -> set[str]:
    """含受管制品类商品的电商订单（名单读不到 → 全部电商订单都算·从严）。"""
    import json
    out: set[str] = set()
    for o in orders:
        if not str(o.get("ref") or "").startswith("ecom:"):
            continue
        items = o.get("items")
        if isinstance(items, str):
            try:
                items = json.loads(items)
            except ValueError:
                items = []
        text = " ".join(str(i.get("name") or "") for i in (items or []) if isinstance(i, dict))
        if names is None or any(n and n in text for n in names):
            out.add(str(o["ref"]))
    return out


async def ecom_items_for(eid: int, refs: list[str]) -> list[dict[str, Any]]:
    """这些电商订单的商品（只给价格红线判断用·不外显）。"""
    refs = [r for r in refs if r.startswith("ecom:")]
    if not refs:
        return []
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        rows = await conn.fetch("SELECT platform, order_no, items FROM ecom_orders WHERE enterprise_id=$1 "
                                "AND ('ecom:' || platform || ':' || order_no) = ANY($2::text[])", int(eid), refs)
    return [{"ref": f"ecom:{r['platform']}:{r['order_no']}", "items": r["items"]} for r in rows]


def since_default() -> float:
    return time.time() - 180 * 86400


# ── 个人信息保存期 / 按条删────────────────────────────
def pii_keep_days() -> int:
    """对方户名 / 备注保存天数（从导入起·`RECON_PII_KEEP_DAYS`·默认 90）。0 = 不自动清。金额 / 单号 / 配对结果留着。"""
    import os
    try:
        return max(0, min(3650, int(os.getenv("RECON_PII_KEEP_DAYS", "90") or 90)))
    except ValueError:
        return 90


SQL_PRUNE_PII = ("UPDATE recon_txns SET counterparty_enc='', memo_enc='' "
                 "WHERE imported_at < now() - make_interval(days => $1) AND (counterparty_enc<>'' OR memo_enc<>'')")


async def prune_pii() -> int:
    days = pii_keep_days()
    if days <= 0:
        return 0
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        res = await conn.execute(SQL_PRUNE_PII, days)
    try:
        return int(str(res).rsplit(" ", 1)[-1])
    except ValueError:
        return 0


async def delete_txn(eid: int, txn_id: int) -> int:
    """老板按条删一笔流水（个人信息删除请求）。返回删了几条（0 = 本来就没有·幂等）。配过的订单随之可以重新配。"""
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        res = await conn.execute("DELETE FROM recon_txns WHERE enterprise_id=$1 AND id=$2", int(eid), int(txn_id))
    try:
        return int(str(res).rsplit(" ", 1)[-1])
    except ValueError:
        return 0
