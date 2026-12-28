"""业务事件接进统一业务视图——各模块在事件发生处调一行 `xxx_nowait(...)`。

询盘 / 预约 / 面谈纪要 / 报价单 / 合同 / 审批结果 / 改价 / 物流 / 回款对账 / 内容发布 / 电商订单状态 → `omni_link.event`
（record_assertion·只追加·失败只打一行日志）。全部丢后台、绝不影响原流程；业务视图地基不在 / 关着 → 连协程都不建。

出处（source_ref）一律「<类>:<本地记录号>:…」——带冒号结尾的前缀删得干净（删询盘 #1 不会连 #10 一起删），
对应的删除入口调 `omni_link.forget_ref_nowait(eid, "<类>:<号>:")`。

价格红线：金额只在不涉及受管制品时带（omni_link.guard_value：商品名 / 实体线索里出现受管制名、或名单读不到 → 金额整个去掉、
文字里的数字抹掉）；改价事件只记「哪个产品·哪类价·何时」，**不带任何价格数字**（出厂价可见性只归老板·数字由业务视图读出口现查判权限）。
审批事件不带任务原文（原文里可能有受管制品的价格）；物流只记状态、不带快递公司给的轨迹文字（第三方内容）。
"""
from __future__ import annotations

import json
import re
import secrets
import time
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from poc_pharma.shared import omni_link


def _ts(v: Any) -> float | None:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, datetime):
        return v.timestamp()
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _spawn(fn: Any, *a: Any, **kw: Any) -> None:
    if not omni_link.on():
        return
    omni_link.spawn(fn(*a, **kw))


def _uid(v: Any) -> int | None:
    try:
        return int(v) if v not in (None, "", 0) else None
    except (TypeError, ValueError):
        return None


def _web_uid() -> int | None:
    try:
        from poc_pharma.shared.operator_context import get_web_uid
        w = str(get_web_uid() or "").strip()
        return int(w) if w.isdigit() else None
    except Exception:  # noqa: BLE001
        return None


def _contact(raw: str, name: str = "") -> dict[str, Any]:
    phone, email = omni_link.split_contact(raw)
    return {"phone": phone, "email": email, "name": name}


# ── 询盘 ──────────────────────────────────────────────────────────────────────
async def inquiry(eid: Any, did: int, *, contact: str = "", name: str = "", company: str = "", grade: str = "",
                  score: int = 0, source: str = "", assignee: int | None = None, link_owner: bool = True) -> None:
    """新询盘。进来时按规则 / 轮流**自动分到**的人只记成「接待过」（INQUIRY_AUTO_VIA·看得到这位客户、不算负责人、不放开金额）
    ——只有老板 / 经理手动改派（inquiry_change）才算分配。link_owner=False（员工自己手动录的）：连「接待过」也不记——联
    系方式是录的人自己填的。"""
    await omni_link.event(eid, entity_kind="customer", entity_key={}, field="inquiry",
                          value={"inquiry_id": int(did), "grade": grade, "score": int(score or 0), "source": source,
                                 "status": "assigned" if assignee else "new"},
                          source="lucia", source_ref=f"inquiry:{int(did)}:new",
                          owner_uid=_uid(assignee) if link_owner else None, owner_via=omni_link.INQUIRY_AUTO_VIA,
                          contact=_contact(contact, company or name), tainted=True)
    if link_owner and _uid(assignee):      # 只留了称呼的询盘按线索认不出实体：按出处找到它刚记上的那一条，补记「接待过」
        root = await _inquiry_entity(eid, did)
        if root:
            await omni_link.add_owner(int(eid), {"entity_id": root}, int(_uid(assignee) or 0), via=omni_link.INQUIRY_AUTO_VIA)


async def _inquiry_entity(eid: Any, did: int) -> int | None:
    """这条询盘的第一条断言（出处 inquiry:<号>:new）记在哪个实体上（根编号）。地基没有 / 没记过 / 出错 → None。"""
    bv = omni_link._bv()
    fn = getattr(bv, "designated_owner", None) if bv is not None else None
    if fn is None or eid is None:
        return None
    try:
        root, _picked = await fn(int(eid), "lucia", f"inquiry:{int(did)}:new")
        return int(root) if root is not None else None
    except Exception:  # noqa: BLE001
        return None


def inquiry_nowait(eid: Any, did: Any, **kw: Any) -> None:
    if did is None:
        return
    _spawn(inquiry, eid, int(did), **kw)


async def inquiry_change(eid: Any, did: int, *, status: str = "", assignee: int | None = None,
                         by_uid: int | None = None, contact: str = "", name: str = "",
                         owner_via: str | None = None) -> None:
    """询盘状态变了（已联系 / 成交 / 关闭 / 无效）或改派了人。
    owner_via：改派记的负责关系记成哪一种（不给 = 原来的「分配」）——被派的人自己手动录的询盘只记「接待过」。"""
    value: dict[str, Any] = {"inquiry_id": int(did)}
    if status:
        value["status"] = status
    if assignee:
        value["assignee_uid"] = int(assignee)
    # 这条询盘当初记在哪位客户 / 线索上，就接着记在它上面（按出处找·地基认得出才有）——自报的称呼不再参与自动认，只留了称呼
    # （没留电话邮箱）的询盘不这样做的话，每次状态变化 / 改派都会各建一条同名记录；改派记的负责关系也因此落在询盘本来所在的
    # 那一位上，而不是按称呼重新去对。找不到 → 照原来按联系方式认。
    root = await _inquiry_entity(eid, did)
    await omni_link.event(eid, entity_kind="customer", entity_key={"entity_id": root} if root else {},
                          field="inquiry", value=value, source="human",
                          source_ref=f"inquiry:{int(did)}:{status or 'assign'}:{int(time.time())}", by_uid=by_uid,
                          owner_uid=_uid(assignee), contact=_contact(contact, name), owner_via=owner_via)


def inquiry_change_nowait(eid: Any, did: Any, **kw: Any) -> None:
    _spawn(inquiry_change, eid, int(did), **kw)


# ── 预约 ──────────────────────────────────────────────────────────────────────
async def booking(eid: Any, rid: int, *, contact: str = "", name: str = "", kind: str = "", when: str = "",
                  source: str = "", start: str = "") -> None:
    await omni_link.event(eid, entity_kind="customer", entity_key={}, field="booking",
                          value={"booking_id": int(rid), "kind": kind, "when": when, "status": "booked", "source": source},
                          source="lucia", source_ref=f"booking:{int(rid)}:new", as_of=None,
                          evidence={"start": start} if start else None, contact=_contact(contact, name), tainted=True)


def booking_nowait(eid: Any, rid: Any, **kw: Any) -> None:
    if rid is None:
        return
    _spawn(booking, eid, int(rid), **kw)


async def booking_status(eid: Any, rid: int, *, status: str, contact: str = "", name: str = "",
                         by_uid: int | None = None) -> None:
    await omni_link.event(eid, entity_kind="customer", entity_key={}, field="booking",
                          value={"booking_id": int(rid), "status": status}, source="human",
                          source_ref=f"booking:{int(rid)}:{status}:{int(time.time())}", by_uid=by_uid,
                          contact=_contact(contact, name))


def booking_status_nowait(eid: Any, rid: Any, **kw: Any) -> None:
    _spawn(booking_status, eid, int(rid), **kw)


# ── 面谈纪要 ──────────────────────────────────────────────────────────────────
async def meeting(eid: Any, did: int, *, uid: int | None, customer: str, title: str, todos: int, issues: int) -> None:
    if not (customer or "").strip():
        return
    await omni_link.event(eid, entity_kind="customer", entity_key={"name": customer.strip()[:100]}, field="meeting",
                          value={"meeting_id": int(did), "title": title[:40], "todos": int(todos), "issues": int(issues)},
                          source="doc", source_ref=f"meeting:{int(did)}:{int(time.time())}", by_uid=_uid(uid),
                          owner_uid=_uid(uid), tainted=True, evidence={"origin": "face_meeting"})


def meeting_nowait(eid: Any, did: Any, **kw: Any) -> None:
    _spawn(meeting, eid, int(did), **kw)


# ── 报价单 / 合同 ─────────────────────────────────────────────────────────────
async def document(kind: str, *, customer_id: str, customer_name: str, total: float, items: Iterable[str],
                   excluded: int = 0, valid_until: str = "", is_new: bool = False, uid: int | None = None,
                   eid: Any = None, ref: str = "") -> None:
    """kind = quotation（报价单）/ contract（合同草稿）。金额只在不涉及受管制品时带（omni_link.guard_value）。"""
    e = eid if eid is not None else await omni_link.request_eid()
    if e is None:
        return
    names = [str(x) for x in items if x]
    key = {"customer_id": customer_id} if customer_id else {"name": customer_name}
    if customer_id and customer_name:
        key["name"] = customer_name
    await omni_link.event(e, entity_kind="customer", entity_key=key, field=kind,
                          value={"total": f"{float(total):.2f}", "items": len(names), "excluded": int(excluded),
                                 "valid_until": valid_until, "new_customer": bool(is_new), **({"ref": ref} if ref else {})},
                          source="lucia", source_ref=f"{kind}:{int(time.time())}:{secrets.token_hex(4)}",
                          by_uid=uid, owner_uid=uid, money_context=names)


def document_nowait(kind: str, **kw: Any) -> None:
    kw.setdefault("uid", _web_uid())
    _spawn(document, kind, **kw)


# ── 审批结果 ──────────────────────────────────────────────────────────────────
async def customer_in_text(eid: int, text: str) -> dict[str, Any] | None:
    """一句话里点到的本企业客户（≥2 字·最长的那个；有两个说不清是哪家 → None）。查不了库 → None。"""
    if not (text or "").strip():
        return None
    try:
        from poc_pharma.db import db_client
        from poc_pharma.shared.tenant import tenant_and
        async with db_client.get_connection() as conn:
            p: list[Any] = [text]
            tc = tenant_and(int(eid), p)
            rows = await conn.fetch(
                "SELECT customer_id, customer_name FROM customers WHERE char_length(customer_name) >= 2 "
                f"AND strpos($1, customer_name) > 0{tc} ORDER BY char_length(customer_name) DESC LIMIT 3", *p)
    except Exception:  # noqa: BLE001
        return None
    if not rows:
        return None
    top = str(rows[0]["customer_name"])
    if any(str(r["customer_name"]) not in top for r in rows[1:]):
        return None
    return {"customer_id": str(rows[0]["customer_id"] or ""), "name": top}


async def approval(row: dict[str, Any], *, approved: bool, by_uid: int | None = None) -> None:
    from poc_pharma.shared import approval_gate
    agent = str(row.get("agent") or "")
    if agent == "account":                        # 删除账户单：不是客户上的事
        return
    eid = row.get("enterprise_id")
    if eid is None:
        eid = await omni_link.home_eid()
    if eid is None or not omni_link.active(eid):
        return
    cust = await customer_in_text(int(eid), str(row.get("task_text") or row.get("task") or ""))
    if not cust:
        return
    key = {"customer_id": cust["customer_id"], "name": cust["name"]} if cust.get("customer_id") else {"name": cust["name"]}
    tid = int(row.get("ticket_id") or 0)
    await omni_link.event(int(eid), entity_kind="customer", entity_key=key, field="approval",
                          value={"ticket": tid, "decision": "approved" if approved else "rejected",
                                 "kind": approval_gate.agent_label(agent)},
                          source="human", source_ref=f"approval:{tid}:{'approved' if approved else 'rejected'}",
                          as_of=_ts(row.get("decided_at")), by_uid=by_uid)


def approval_nowait(row: dict[str, Any], **kw: Any) -> None:
    _spawn(approval, dict(row), **kw)


# ── 改价 ──────────────────────────────────────────────────────────────────────
_PRICE_KIND = {"normal": "正常价", "promo": "活动价", "agreement": "协议价", "cancel": "价格取消 / 撤回",
               "status": "上下架"}


async def price_change(eid: Any, *, kind: str, product_id: str, product_name: str = "", rx: bool = False) -> None:
    """只记「哪个产品·哪类价·何时」，不带任何价格数字（受管制品更是一个数都不带）。"""
    e = eid if eid is not None else await omni_link.request_eid()
    if e is None or not product_id:
        return
    key = {"product_id": str(product_id)}
    if product_name:
        key["name"] = str(product_name)[:100]
    await omni_link.event(e, entity_kind="product", entity_key=key, field="price_change",
                          value={"kind": kind, "kind_name": _PRICE_KIND.get(kind, "价格变更"), "restricted": bool(rx)},
                          source="lucia", source_ref=f"price:{product_id}:{int(time.time())}:{secrets.token_hex(3)}",
                          by_uid=_web_uid())


def price_change_nowait(eid: Any, **kw: Any) -> None:
    _spawn(price_change, eid, **kw)


# ── 物流 ──────────────────────────────────────────────────────────────────────
async def shipment(eid: Any, *, tracking_no: str, carrier: str, state: str, signed: bool, latest: str = "",
                   provider: str = "") -> None:
    e = eid if eid is not None else await omni_link.request_eid()
    if e is None or not tracking_no:
        return
    if not await omni_link._first(f"omni:ship:{int(e)}:{tracking_no}:{state}", 30 * 86400):   # 同一单同一状态只记一次
        return
    await omni_link.event(e, entity_kind="order", entity_key={"tracking_no": tracking_no, "carrier": carrier},
                          field="shipment_status", value={"state": state, "signed": bool(signed)},
                          source=f"logistics:{provider or 'carrier'}",
                          source_ref=f"logistics:{tracking_no}:{state}", as_of=_ts(latest))


def shipment_nowait(eid: Any, **kw: Any) -> None:
    _spawn(shipment, eid, **kw)


# ── 回款对账 ──────────────────────────────────────────────────────────────────
async def _txn_ids(eid: int, source: str, keys: list[str]) -> dict[str, int]:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        rows = await conn.fetch("SELECT id, txn_key FROM recon_txns WHERE enterprise_id=$1 AND source=$2 "
                                "AND txn_key = ANY($3::text[])", int(eid), source, keys)
    return {str(r["txn_key"]): int(r["id"]) for r in rows}


_PAID = ("matched", "partial", "mismatch")
_PLAT_RE = re.compile(r"^[a-z0-9_\-]{1,30}$")


def _order_key(ref: str) -> dict[str, Any]:
    """对账里的订单引用 → 业务全景认得出的线索（与后台同步 bizview_sources.recon_txn 同一写法）：
      · `orders:<订单号>`（Lucia 自己的订单）→ {"lucia_id": 订单号}；
      · `ecom:<平台>:<订单号>` → {"order_no": 订单号, "scope": "ecom:<平台>"}——订单号按**电商平台**归户（不是按记这条的银行流水
        来源），回款落在电商订单那个实体上；
      · 认不出的形状 → 空（调用方不记）。
    原来线索是 {"order_ref", "order_no"}：`order_ref` 地基不认，`order_no` 按 `bank:*` 归户 → 另起一个同号的订单实体，上面没有商品、
    读出口「按整个实体判」判不到（金额照出）；人工改配那条连 order_no 都没有 → 每次新建一个没名字的订单。"""
    ref = str(ref or "")
    if ref.startswith("orders:") and ref[7:]:
        return {"lucia_id": ref[7:]}
    if ref.startswith("ecom:") and ref.count(":") >= 2:
        _e, plat, no = ref.split(":", 2)
        if no and _PLAT_RE.match(plat):
            return {"order_no": no, "scope": f"ecom:{plat}"}
    return {}


async def recon_import(eid: int, source: str, txns: list[Any], results: list[dict[str, Any]],
                       orders: list[dict[str, Any]], *, by_uid: int | None = None) -> int:
    """导入流水后：配上 / 部分付款 / 金额不符的每一笔 → 订单上一条「回款」断言（含受管制品的电商订单不带金额）。"""
    if not omni_link.active(eid):
        return 0
    pairs = [(t, r) for t, r in zip(txns, results, strict=False) if r.get("order_ref") and r.get("status") in _PAID]
    if not pairs:
        return 0
    try:
        ids = await _txn_ids(int(eid), source, [str(t.key) for t, _r in pairs])
    except Exception:  # noqa: BLE001
        return 0
    items_of: dict[str, list[str]] = {}
    for o in orders:
        its = o.get("items")
        if isinstance(its, str):
            try:
                its = json.loads(its)
            except ValueError:
                its = []
        items_of[str(o.get("ref") or "")] = [str(i.get("name") or "") for i in (its or []) if isinstance(i, dict)]
    n = 0
    for t, r in pairs:
        tid = ids.get(str(t.key))
        if tid is None:
            continue
        ref = str(r["order_ref"])
        key = _order_key(ref)
        if not key:
            continue
        await omni_link.event(int(eid), entity_kind="order", entity_key=key,
                              field="payment", value={"status": r["status"], "rule": r.get("rule") or "",
                                                      "amount": f"{t.amount:.2f}"},
                              source=f"bank:{source}", source_ref=f"recon:{tid}:auto", as_of=t.time, by_uid=by_uid,
                              money_context=items_of.get(ref, []) if ref.startswith("ecom:") else [], currency="CNY")
        n += 1
    return n


def recon_import_nowait(eid: int, source: str, txns: list[Any], results: list[dict[str, Any]],
                        orders: list[dict[str, Any]], **kw: Any) -> None:
    _spawn(recon_import, eid, source, list(txns), list(results), list(orders), **kw)


async def recon_manual(eid: int, txn_id: int, order_ref: str, *, by_uid: int | None = None) -> None:
    """人工确认 / 改配 / 取消：这笔流水原来的回款断言删掉；改配了就按新的订单记一条（人确认的·不带金额）。"""
    await omni_link.forget_ref(eid, f"recon:{int(txn_id)}:", by="recon_manual")
    key = _order_key(order_ref)
    if key:
        await omni_link.event(int(eid), entity_kind="order", entity_key=key, field="payment",
                              value={"status": "matched", "rule": "manual"}, source="human",
                              source_ref=f"recon:{int(txn_id)}:manual:{int(time.time())}", by_uid=by_uid)


def recon_manual_nowait(eid: int, txn_id: int, order_ref: str, **kw: Any) -> None:
    _spawn(recon_manual, eid, int(txn_id), order_ref, **kw)


# ── 内容发布 ──────────────────────────────────────────────────────────────────
async def published(eid: Any, *, draft_id: Any, title: str, ticket: int, status: str, auto: dict[str, Any],
                    manual_left: list[str], by: str = "") -> None:
    if eid is None or draft_id is None:
        return
    # 业务视图按 name / lucia_id 认对象（原来给的 draft_id / title 它不认 = 建不出这条内容）
    await omni_link.event(eid, entity_kind="content", entity_key={"lucia_id": f"draft{draft_id}", "name": title[:60]},
                          field="published",
                          value={"status": status, "published": list(auto.get("published") or []),
                                 "failed": list(auto.get("failed") or []), "manual_left": list(manual_left or [])},
                          source="lucia", source_ref=f"content:{draft_id}:{int(ticket)}")


def published_nowait(eid: Any, **kw: Any) -> None:
    _spawn(published, eid, **kw)


# ── 电商订单状态 ──────────────────────────────────────────────────────────────
async def _ecom_ids(eid: int, platform: str, nos: list[str]) -> dict[str, int]:
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        rows = await conn.fetch("SELECT id, order_no FROM ecom_orders WHERE enterprise_id=$1 AND platform=$2 "
                                "AND order_no = ANY($3::text[])", int(eid), platform, nos)
    return {str(r["order_no"]): int(r["id"]) for r in rows}


async def ecom_status(eid: int, platform: str, orders: list[dict[str, Any]],
                      buyers: dict[str, dict[str, Any]] | None = None) -> int:
    """订单状态变了才记（同一单同一状态 60 天内只记一次）；含受管制品的订单不带金额。buyers = 订单号 → 买家指纹线索。"""
    if not omni_link.active(eid):
        return 0
    picked = [o for o in orders if o.get("order_no")]
    if not picked:
        return 0
    try:
        ids = await _ecom_ids(int(eid), platform, [str(o["order_no"]) for o in picked])
    except Exception:  # noqa: BLE001
        return 0
    n = 0
    for o in picked:
        no, st = str(o["order_no"]), str(o.get("status") or "unknown")
        oid = ids.get(no)
        if oid is None or not await omni_link._first(f"omni:ecom:{int(eid)}:{oid}:{st}", 60 * 86400):
            continue
        names = [str(i.get("name") or "") for i in (o.get("items") or []) if isinstance(i, dict)]
        value: dict[str, Any] = {"status": st, "items": len(names), "tracking_no": str(o.get("tracking_no") or "")}
        if o.get("amount") is not None:
            value["amount"] = f"{float(o['amount']):.2f}"
        b = (buyers or {}).get(no)
        if b:
            value["buyer"] = b
        await omni_link.event(int(eid), entity_kind="order", entity_key={"order_no": no, "platform": platform},
                              field="order_status", value=value, source=f"ecom:{platform}",
                              source_ref=f"ecom:{oid}:{st}", as_of=o.get("paid_at") or o.get("created_pf"),
                              money_context=names, currency=str(o.get("currency") or "CNY"))
        n += 1
    return n
