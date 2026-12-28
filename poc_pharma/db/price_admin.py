"""价格维护写入口（案·全系统时间戳批）——全系统**唯一**改价/改协议价/上下架的地方。

背景：盘点发现全仓没有任何改价入口（面板明文禁碰价格表、六员工无改价工具、唯一写入=装机种子）。这里是数据层，对话层在
agents/client/capabilities/price_admin.py（老板直接办、其他人走审批）。

六条规则落在这里的部分：
- 改价 = **插新行**不改旧行（正常价新生效日；活动价带起止；协议价更窄区间）；
- 活动提前结束 = 结束日改成昨天（规则④）；撤回正常价 = 打作废标记（规则⑤）；
- 下架 = 状态位不删（规则⑥）；谁改的、何时改的全部留痕（changed_by / created_at / voided_at）。
价格红线正交：本模块只写库，不出任何价格文本；受管制品类由对话层直接拒绝走对话改价。
"""
from __future__ import annotations

import os
from datetime import date, timedelta
from typing import Any

from poc_pharma.db.db_client import (
    _resolve_eid,
    ensure_price_schema,
    get_connection,
    pick_effective_price,
)
from poc_pharma.shared import money
from poc_pharma.shared.clock import now_local
from poc_pharma.shared.tenant import tenant_and

_TIERS = ("factory_price", "wholesale_price", "retail_price", "vip_price")
PRODUCT_STATUSES = ("on_sale", "off_shelf", "discontinued")


def _today() -> date:
    return now_local().date()


async def current_price(product_id: str, eid: int | None = None) -> dict[str, Any] | None:
    """今天该用的那一行（合并后）——给写入口「补空格」用。"""
    params: list[Any] = [product_id]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        rows = await conn.fetch(f"SELECT * FROM prices WHERE product_id = $1{tclause}", *params)
    return pick_effective_price([dict(r) for r in rows], _today())


async def add_price(
    product_id: str,
    *,
    factory: float | None = None,
    wholesale: float | None = None,
    retail: float | None = None,
    vip: float | None = None,
    effective_from: date | None = None,
    effective_to: date | None = None,
    changed_by: str = "",
    note: str = "",
    eid: int | None = None,
    effective_to_time: Any = None,
    import_batch_id: int | None = None,
) -> dict[str, Any]:
    """录一条价格：effective_to 为空=正常价（长期），非空=活动价（有起止·可带结束时间 #20）。

    正常价：只说了一格（「批发价改 32」）→ 其余格从当前正常价抄过来（没有当前价就要三格齐）。活动价：留空的格不抄——取
    价时沿用正常价那一格（规则⑥·改正常价不用重填活动行）。import_batch_id：批量导入时带批次号（撤销按批次打作废标记·价
    格补充）；不传=SQL 一字不变。返回 {"ok": True, "row": …} 或 {"ok": False, "error": 人话}。
    """
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    tiers: dict[str, float | None] = {
        "factory_price": factory, "wholesale_price": wholesale,
        "retail_price": retail, "vip_price": vip,
    }
    for k, v in tiers.items():
        if v is not None and float(v) < 0:
            return {"ok": False, "error": f"{k} 不能是负数"}
    start = effective_from or _today()
    if effective_to is not None and effective_to < start:
        return {"ok": False, "error": "结束日不能早于开始日"}
    if effective_to is None:                      # 正常价：补齐三格——抄**当前正常价行**，绝不抄活动价
        cur = await current_normal_price(product_id, eid)   # （真机抓到：活动期内改批发价把活动零售价抄成了长期价）
        for k in _TIERS:
            if tiers[k] is None and cur is not None and cur.get(k) is not None:
                tiers[k] = float(cur[k])
        if any(tiers[k] is None for k in _TIERS[:3]):
            return {"ok": False,
                    "error": "这个产品还没有正常价，第一次录价要把出厂价、批发价、零售价三格都给齐"}
    elif all(tiers[k] is None for k in _TIERS):
        return {"ok": False, "error": "活动价至少要给一格价格"}
    cols = ["product_id", *_TIERS, "effective_from", "effective_to", "changed_by", "note",
            "enterprise_id", "effective_to_time"]
    vals: list[Any] = [product_id, *(tiers[k] for k in _TIERS), start, effective_to,
                       changed_by[:120], note[:200], eid,
                       effective_to_time if effective_to is not None else None]
    if import_batch_id is not None:               # 只在导入时多一列，平时 SQL 逐字不变
        cols.append("import_batch_id")
        vals.append(int(import_batch_id))
    ph = ", ".join(f"${i + 1}" for i in range(len(vals)))
    async with get_connection() as conn:
        row = await conn.fetchrow(
            f"INSERT INTO prices({', '.join(cols)}) VALUES({ph}) RETURNING *", *vals)
    return {"ok": True, "row": dict(row) if row else {}}


async def end_promos(product_id: str, *, changed_by: str = "", eid: int | None = None) -> int:
    """活动提前结束（规则④）：进行中的活动结束日改成昨天；还没开始的直接作废。返回处理条数。"""
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    today = _today()
    params: list[Any] = [product_id, today - timedelta(days=1), changed_by[:120]]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        n1 = await conn.execute(
            "UPDATE prices SET effective_to = $2, changed_by = $3, note = note || '｜提前结束' "
            "WHERE product_id = $1 AND voided_at IS NULL AND effective_to IS NOT NULL "
            f"AND effective_from <= ($2::date + 1) AND effective_to >= ($2::date + 1){tclause}", *params)
        params2: list[Any] = [product_id, today, changed_by[:120]]
        t2 = tenant_and(eid, params2)
        n2 = await conn.execute(
            "UPDATE prices SET voided_at = NOW(), changed_by = $3, note = note || '｜取消' "
            "WHERE product_id = $1 AND voided_at IS NULL AND effective_to IS NOT NULL "
            f"AND effective_from > $2{t2}", *params2)
    return _count(n1) + _count(n2)


async def void_current_normal(product_id: str, *, changed_by: str = "",
                              eid: int | None = None) -> dict[str, Any]:
    """撤回当前正常价（规则⑤）：打作废标记不删 → 自动回到上一条；一条不剩=没价。"""
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    params: list[Any] = [product_id, _today()]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        pid = await conn.fetchval(
            "SELECT price_id FROM prices WHERE product_id = $1 AND voided_at IS NULL "
            f"AND effective_to IS NULL AND effective_from <= $2{tclause} "
            "ORDER BY effective_from DESC, price_id DESC LIMIT 1", *params)
        if pid is None:
            return {"ok": False, "error": "这个产品现在没有生效中的正常价，没什么可撤回的"}
        await conn.execute(
            "UPDATE prices SET voided_at = NOW(), changed_by = $2, note = note || '｜撤回' "
            "WHERE price_id = $1", int(pid), changed_by[:120])
    after = await current_price(product_id, eid)
    return {"ok": True, "voided_price_id": int(pid), "now": after}


async def set_product_status(product_id: str, status: str, *, until: date | None = None,
                             changed_by: str = "", eid: int | None = None) -> dict[str, Any]:
    """上架/临时下架/停售（规则⑥·只改状态位不删）。until 只对临时下架有意义=恢复日。"""
    if status not in PRODUCT_STATUSES:
        return {"ok": False, "error": f"状态只能是 {'/'.join(PRODUCT_STATUSES)}"}
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    params: list[Any] = [product_id, status, until if status == "off_shelf" else None]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        row = await conn.fetchrow(
            "UPDATE products SET status = $2, off_shelf_until = $3, updated_at = NOW() "
            f"WHERE product_id = $1{tclause} RETURNING product_id, product_name, status, off_shelf_until",
            *params)
    if row is None:
        return {"ok": False, "error": "没找到这个产品"}
    return {"ok": True, "row": dict(row), "changed_by": changed_by[:120]}


async def add_agreement(
    customer_id: str, product_id: str, price: float, *,
    valid_from: date | None = None, valid_until: date | None = None,
    changed_by: str = "", note: str = "", eid: int | None = None,
) -> dict[str, Any]:
    """临时/长期改协议价 = 插一条更窄区间的协议（旧协议不动·到期自动回旧协议）。"""
    if float(price) < 0:
        return {"ok": False, "error": "协议价不能是负数"}
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    start = valid_from or _today()
    if valid_until is not None and valid_until < start:
        return {"ok": False, "error": "结束日不能早于开始日"}
    async with get_connection() as conn:
        row = await conn.fetchrow(
            "INSERT INTO customer_agreements(customer_id, product_id, agreed_price, valid_from, "
            "valid_until, changed_by, note, enterprise_id) VALUES($1,$2,$3,$4,$5,$6,$7,$8) "
            "RETURNING *",
            customer_id, product_id, price, start, valid_until, changed_by[:120], note[:200], eid)
    return {"ok": True, "row": dict(row) if row else {}}


async def end_agreements(customer_id: str, product_id: str, *, changed_by: str = "",
                         eid: int | None = None) -> int:
    """取消某客户某产品的协议价：进行中的结束日改成昨天；未开始的作废。返回处理条数。"""
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    today = _today()
    params: list[Any] = [customer_id, product_id, today - timedelta(days=1), changed_by[:120]]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        n1 = await conn.execute(
            "UPDATE customer_agreements SET valid_until = $3, changed_by = $4, "
            "note = note || '｜提前结束' WHERE customer_id = $1 AND product_id = $2 "
            "AND voided_at IS NULL AND valid_from <= ($3::date + 1) "
            f"AND (valid_until IS NULL OR valid_until >= ($3::date + 1)){tclause}", *params)
        params2: list[Any] = [customer_id, product_id, today, changed_by[:120]]
        t2 = tenant_and(eid, params2)
        n2 = await conn.execute(
            "UPDATE customer_agreements SET voided_at = NOW(), changed_by = $4, "
            "note = note || '｜取消' WHERE customer_id = $1 AND product_id = $2 "
            f"AND voided_at IS NULL AND valid_from > $3{t2}", *params2)
    return _count(n1) + _count(n2)


async def price_history(product_id: str, limit: int = 10, eid: int | None = None
                        ) -> list[dict[str, Any]]:
    """最近 N 条价格记录（含作废/活动），给「查一下这个品的价格记录」用。"""
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    params: list[Any] = [product_id]
    tclause = tenant_and(eid, params)
    params.append(max(1, min(int(limit), 50)))
    async with get_connection() as conn:
        rows = await conn.fetch(
            f"SELECT * FROM prices WHERE product_id = $1{tclause} "
            f"ORDER BY effective_from DESC, price_id DESC LIMIT ${len(params)}", *params)
    return [dict(r) for r in rows]


def _count(status: Any) -> int:
    """asyncpg execute 返回 'UPDATE 3' 之类；桩可能直接给 int。"""
    if isinstance(status, int):
        return status
    try:
        return int(str(status).rsplit(" ", 1)[-1])
    except (ValueError, IndexError):
        return 0


# ── 录价护栏 + 协议客户标记（价格补充批 #2 #10 #0）──────────────────
_CONFIRM_PCT = float(os.getenv("PRICE_CHANGE_CONFIRM_PCT", "30") or 30)


def _sql_today() -> str:
    """与取价同一个钟（应用时区），原来起订量用数据库 UTC 的 CURRENT_DATE，跨零点 8 小时错一天。"""
    from poc_pharma.db.db_client import sql_today
    return sql_today()


async def change_warnings(product_id: str, tiers: dict[str, float | None], *,
                          eid: int | None = None, hide_factory: bool = False) -> list[str]:
    """录价前的「防胖手指」检查（纯读·不写库）：返回人话警告列表，空=没问题。

    ①和当前价差超过 PRICE_CHANGE_CONFIRM_PCT%（默认 30）②低于出厂价③零售<批发/会员>批发
    ④出厂>批发。调用方拿到非空列表 → 哪怕是老板也要复述确认一次再生效。hide_factory=True：警告里不带出厂价数字——护栏在
    审批门之前就回话，非老板/经理报个离谱价就能套出底价。
    """
    eid = await _resolve_eid(eid)
    cur = await current_price(product_id, eid) or {}
    merged = {k: (float(tiers[k]) if tiers.get(k) is not None
                  else (float(cur[k]) if cur.get(k) is not None else None)) for k in _TIERS}
    warns: list[str] = []
    labels = {"factory_price": "出厂价", "wholesale_price": "批发价",
              "retail_price": "零售价", "vip_price": "会员价"}
    for k, v in tiers.items():
        if v is None or cur.get(k) is None:
            continue
        old = float(cur[k])
        if old > 0:
            pct = abs(float(v) - old) / old * 100
            if pct >= _CONFIRM_PCT:
                if hide_factory and k == "factory_price":
                    warns.append(f"出厂价变动 {pct:.0f}%")
                else:
                    warns.append(f"{labels[k]} {money.fmt(old)} → {money.fmt(v)}，变动 {pct:.0f}%")
    f, w, r, vip = (merged[k] for k in _TIERS)
    if f is not None and w is not None and w < f:
        warns.append(f"批发价 {money.fmt(w)} 低于出厂价（亏本）" if hide_factory
                     else f"批发价 {money.fmt(w)} 低于出厂价 {money.fmt(f)}（亏本）")
    if w is not None and r is not None and r < w:
        warns.append(f"零售价 {money.fmt(r)} 低于批发价 {money.fmt(w)}")
    if w is not None and vip is not None and vip > w:
        warns.append(f"会员价 {money.fmt(vip)} 高于批发价 {money.fmt(w)}")
    return warns


async def agreement_warnings(product_id: str, price: float, *, eid: int | None = None,
                             hide_factory: bool = False) -> list[str]:
    """协议价护栏：低于出厂价（亏本）/ 比批发价还高（没意义）。hide_factory 同 change_warnings。"""
    eid = await _resolve_eid(eid)
    cur = await current_price(product_id, eid) or {}
    warns: list[str] = []
    f = cur.get("factory_price")
    w = cur.get("wholesale_price")
    if f is not None and float(price) < float(f):
        warns.append(f"协议价 {money.fmt(price)} 低于出厂价（亏本）" if hide_factory
                     else f"协议价 {money.fmt(price)} 低于出厂价 {money.fmt(f)}（亏本）")
    if w is not None and float(price) > float(w):
        warns.append(f"协议价 {money.fmt(price)} 高于批发价 {money.fmt(w)}（客户反而更贵）")
    return warns


async def mark_vip(customer_id: str, *, changed_by: str = "", eid: int | None = None) -> bool:
    """协议价只对 VIP/协议客户生效（取价逻辑如此）：录协议价时顺手把客户标成 VIP（#0 漏洞修）。"""
    eid = await _resolve_eid(eid)
    params: list[Any] = [customer_id]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        r = await conn.execute(
            f"UPDATE customers SET is_vip = TRUE WHERE customer_id = $1 AND NOT is_vip{tclause}",
            *params)
    return _count(r) > 0


# ══ 价格补充 组（高级定价）：只追加·不动上面任何一行 ═══════════════
# 本层只读写库、不出价格文本；受管制品类由对话层（Iris/Atlas 工具）拒绝。
TIER_KINDS = ("wholesale", "retail")


async def current_normal_price(product_id: str, eid: int | None = None) -> dict[str, Any] | None:
    """今天生效的**正常价**那一行（不看活动行）——按折扣录活动要以它为基数（C2）。"""
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    params: list[Any] = [product_id]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        rows = await conn.fetch(
            f"SELECT * FROM prices WHERE product_id = $1 AND effective_to IS NULL{tclause}", *params)
    return pick_effective_price([dict(r) for r in rows], _today())


async def clear_price_tiers(product_id: str, price_kind: str = "wholesale", *,
                            changed_by: str = "", eid: int | None = None) -> int:
    """作废某产品某价种的全部阶梯档（打 voided_at·不删）。返回作废条数。"""
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    params: list[Any] = [product_id, price_kind, changed_by[:120]]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        r = await conn.execute(
            "UPDATE price_tiers SET voided_at = NOW(), changed_by = $3 "
            f"WHERE product_id = $1 AND price_kind = $2 AND voided_at IS NULL{tclause}", *params)
    return _count(r)


async def set_price_tier(product_id: str, min_qty: int, price: float, *,
                         price_kind: str = "wholesale", changed_by: str = "", note: str = "",
                         eid: int | None = None) -> dict[str, Any]:
    """插一档阶梯价（同套其余档由调用方先 clear_price_tiers 作废=「一次设整套」）。"""
    if price_kind not in TIER_KINDS:
        return {"ok": False, "error": f"price_kind 只能是 {'/'.join(TIER_KINDS)}"}
    try:
        mq = int(min_qty)
    except (TypeError, ValueError):
        return {"ok": False, "error": "min_qty 要是整数"}
    if mq <= 0:
        return {"ok": False, "error": "起订档位 min_qty 必须大于 0"}
    if float(price) < 0:
        return {"ok": False, "error": "阶梯价不能是负数"}
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    async with get_connection() as conn:
        row = await conn.fetchrow(
            "INSERT INTO price_tiers(product_id, min_qty, price_kind, price, changed_by, note, "
            "enterprise_id) VALUES($1,$2,$3,$4,$5,$6,$7) RETURNING *",
            product_id, mq, price_kind, float(price), changed_by[:120], note[:200], eid)
    return {"ok": True, "row": dict(row) if row else {}}


async def list_price_tiers(product_id: str, price_kind: str | None = None,
                           eid: int | None = None) -> list[dict[str, Any]]:
    """某产品生效中的阶梯档（min_qty 升序）；price_kind 不给=两种都列。"""
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    params: list[Any] = [product_id]
    kind_clause = ""
    if price_kind:
        params.append(price_kind)
        kind_clause = " AND price_kind = $2"
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        rows = await conn.fetch(
            "SELECT * FROM price_tiers WHERE product_id = $1 AND voided_at IS NULL"
            f"{kind_clause}{tclause} ORDER BY price_kind, min_qty", *params)
    return [dict(r) for r in rows]


async def tier_price_for(product_id: str, price_kind: str, qty: int,
                         eid: int | None = None) -> dict[str, Any] | None:
    """纯读：qty ≥ 某档 min_qty → 满足的最大档 {"min_qty", "price"}；没有 → None（报价/合同调）。"""
    if price_kind not in TIER_KINDS:
        return None
    try:
        q = int(qty)
    except (TypeError, ValueError):
        return None
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    params: list[Any] = [product_id, price_kind, q]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        row = await conn.fetchrow(
            "SELECT min_qty, price FROM price_tiers WHERE product_id = $1 AND price_kind = $2 "
            f"AND voided_at IS NULL AND min_qty <= $3{tclause} ORDER BY min_qty DESC LIMIT 1",
            *params)
    if row is None:
        return None
    return {"min_qty": int(row["min_qty"]), "price": float(row["price"])}


async def set_agreement_min_qty(customer_id: str, product_id: str, min_qty: int | None, *,
                                changed_by: str = "", eid: int | None = None) -> dict[str, Any]:
    """给**当前生效**的那条协议（与 fetch_vip_price 同一条）设最小起订量；None/0=不限。"""
    mq: int | None
    if min_qty in (None, 0, "0", ""):
        mq = None
    else:
        try:
            mq = int(min_qty)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return {"ok": False, "error": "min_qty 要是整数"}
        if mq < 0:
            return {"ok": False, "error": "起订量不能是负数"}
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    params: list[Any] = [customer_id, product_id]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        # 与 fetch_vip_price 同一条 WHERE/ORDER（同一个「今天」）——起订量必须钉在取价用的那条协议上
        aid = await conn.fetchval(
            "SELECT agreement_id FROM customer_agreements WHERE customer_id = $1 AND product_id = $2 "
            f"AND valid_from <= {_sql_today()} AND (valid_until IS NULL OR valid_until >= {_sql_today()}) "
            f"AND voided_at IS NULL{tclause} ORDER BY valid_from DESC, agreement_id DESC LIMIT 1",
            *params)
        if aid is None:
            return {"ok": False, "error": "这个客户这个产品现在没有生效中的协议价，先录协议价再设起订量"}
        await conn.execute(
            "UPDATE customer_agreements SET min_qty = $2, changed_by = $3 WHERE agreement_id = $1",
            int(aid), mq, changed_by[:120])
    return {"ok": True, "agreement_id": int(aid), "min_qty": mq}


async def agreement_min_qty(customer_id: str, product_id: str, eid: int | None = None) -> int | None:
    """纯读：当前生效协议的最小起订量（与 fetch_vip_price 取同一条）；没设/没协议 → None。"""
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    params: list[Any] = [customer_id, product_id]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        v = await conn.fetchval(
            "SELECT min_qty FROM customer_agreements WHERE customer_id = $1 AND product_id = $2 "
            f"AND valid_from <= {_sql_today()} AND (valid_until IS NULL OR valid_until >= {_sql_today()}) "
            f"AND voided_at IS NULL{tclause} ORDER BY valid_from DESC, agreement_id DESC LIMIT 1",
            *params)
    try:
        return int(v) if v is not None and int(v) > 0 else None
    except (TypeError, ValueError):
        return None


async def set_product_unit(product_id: str, unit: str, *, changed_by: str = "",
                           eid: int | None = None) -> dict[str, Any]:
    """计价单位（盒/瓶/件…·最长 16 字·空=清掉不显示）。"""
    u = (unit or "").strip()[:16]
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    params: list[Any] = [product_id, u]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        row = await conn.fetchrow(
            "UPDATE products SET unit = $2, updated_at = NOW() "
            f"WHERE product_id = $1{tclause} RETURNING product_id, product_name, unit", *params)
    if row is None:
        return {"ok": False, "error": "没找到这个产品"}
    return {"ok": True, "row": dict(row), "changed_by": changed_by[:120]}


async def products_in_category(category: str, eid: int | None = None) -> list[dict[str, Any]]:
    """本企业某品类的全部产品（含状态位·调用方自己跳过下架/受管制）。"""
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    params: list[Any] = [category]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        rows = await conn.fetch(
            f"SELECT * FROM products WHERE category = $1{tclause} ORDER BY product_id", *params)
    return [dict(r) for r in rows]


async def record_competitor_price(product_id: str, competitor: str, price: float, *,
                                  source: str = "", eid: int | None = None) -> dict[str, Any]:
    """说明见下方代码。"""
    c = (competitor or "").strip()
    if not c:
        return {"ok": False, "error": "竞品名不能为空"}
    if float(price) < 0:
        return {"ok": False, "error": "竞品价不能是负数"}
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    async with get_connection() as conn:
        row = await conn.fetchrow(
            "INSERT INTO competitor_prices(product_id, competitor, price, source, enterprise_id) "
            "VALUES($1,$2,$3,$4,$5) RETURNING *",
            product_id, c[:120], float(price), (source or "")[:200], eid)
    return {"ok": True, "row": dict(row) if row else {}}


async def list_competitor_prices(product_id: str | None = None, *, limit: int = 200,
                                 eid: int | None = None) -> list[dict[str, Any]]:
    """价记录（新→旧）；product_id 不给=本企业全部。"""
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    params: list[Any] = []
    where = "WHERE TRUE"
    if product_id:
        params.append(product_id)
        where += " AND product_id = $1"
    tclause = tenant_and(eid, params)
    params.append(max(1, min(int(limit), 1000)))
    async with get_connection() as conn:
        rows = await conn.fetch(
            f"SELECT * FROM competitor_prices {where}{tclause} "
            f"ORDER BY noted_at DESC, id DESC LIMIT ${len(params)}", *params)
    return [dict(r) for r in rows]


# ── 批量导入（价格补充 #1 #27 #38）：产品主数据写入口 + 批次留痕 + 撤销 ──
# 预览→提交→撤销三步。撤销=该批 prices 打 voided_at、该批**新建**的 products 标 discontinued，
# 不删任何一行（历史照查）。批次表 price_import_batches 新库在 schema.sql，老库这里幂等建。
_IMPORT_SCHEMA_DONE = False


async def ensure_import_schema() -> None:
    """老库自愈：批次表 + prices/products 的 import_batch_id 列（每进程一次·失败不抛）。"""
    global _IMPORT_SCHEMA_DONE
    if _IMPORT_SCHEMA_DONE:
        return
    await ensure_price_schema()                    # import_batch_id 两列在那张语句表里
    stmts = (
        "CREATE TABLE IF NOT EXISTS price_import_batches ("
        "batch_id SERIAL PRIMARY KEY, enterprise_id INTEGER, filename VARCHAR(300) DEFAULT '', "
        "rows INT DEFAULT 0, inserted_products INT DEFAULT 0, inserted_prices INT DEFAULT 0, "
        "prices_before INT DEFAULT 0, created_by VARCHAR(120) DEFAULT '', "
        "created_at TIMESTAMPTZ DEFAULT NOW(), undone_at TIMESTAMPTZ)",
        "CREATE INDEX IF NOT EXISTS idx_price_import_batches_ent "
        "ON price_import_batches(enterprise_id, batch_id DESC)",
    )
    try:
        async with get_connection() as conn:
            for s in stmts:
                await conn.execute(s)
        _IMPORT_SCHEMA_DONE = True
    except Exception as exc:  # noqa: BLE001 - 建表失败只打日志；下次调用再试
        print(f"[price-import-schema] 建表失败(下次再试): {type(exc).__name__}: {exc}")


async def upsert_product(
    product_id: str,
    product_name: str,
    category: str,
    *,
    spec: str = "",
    manufacturer: str = "",
    changed_by: str = "",
    eid: int | None = None,
    import_batch_id: int | None = None,
    only_insert: bool = False,
) -> dict[str, Any]:
    """产品主数据写入口（全系统唯一）。新品插入；已有 → 补空格（only_insert=True 时已有就不动）。

    import_batch_id 只在**新插入**时落（撤销只退这批新建的产品，不碰原有产品）。
    返回 {"ok", "inserted": bool, "row"} 或 {"ok": False, "error"}。
    """
    pid = (product_id or "").strip()[:20]
    name = (product_name or "").strip()[:200]
    cat = (category or "").strip()[:50]
    if not pid or not name or not cat:
        return {"ok": False, "error": "产品编号、产品名、品类三样都要有"}
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    conflict = ("DO NOTHING" if only_insert else
                "DO UPDATE SET product_name = EXCLUDED.product_name, "
                "category = COALESCE(NULLIF(EXCLUDED.category, ''), products.category), "
                "spec = COALESCE(NULLIF(EXCLUDED.spec, ''), products.spec), "
                "manufacturer = COALESCE(NULLIF(EXCLUDED.manufacturer, ''), products.manufacturer), "
                "updated_at = NOW()")
    async with get_connection() as conn:
        row = await conn.fetchrow(
            "INSERT INTO products(product_id, product_name, category, spec, manufacturer, "
            "enterprise_id, import_batch_id) VALUES($1,$2,$3,$4,$5,$6,$7) "
            f"ON CONFLICT (product_id) {conflict} "
            "RETURNING product_id, product_name, category, (xmax = 0) AS inserted",
            pid, name, cat, (spec or "")[:100], (manufacturer or "")[:200], eid,
            int(import_batch_id) if import_batch_id is not None else None)
    if row is None:                                # only_insert 撞号：产品编号已存在（可能别家）
        return {"ok": False, "error": f"产品编号 {pid} 已存在，没有新建"}
    d = dict(row)
    return {"ok": True, "inserted": bool(d.get("inserted", True)), "row": d,
            "changed_by": changed_by[:120]}


async def count_live_prices(eid: int | None = None) -> int:
    """本企业当前未作废的价格行数（提交前快照·撤销核对用）。"""
    eid = await _resolve_eid(eid)
    params: list[Any] = []
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        n = await conn.fetchval(
            f"SELECT COUNT(*) FROM prices WHERE voided_at IS NULL{tclause}", *params)
    return int(n or 0)


async def create_import_batch(*, filename: str, rows: int, created_by: str,
                              prices_before: int, eid: int | None = None) -> int:
    """开一个导入批次（先开号再写行·行带批次号）。返回 batch_id。"""
    eid = await _resolve_eid(eid)
    await ensure_import_schema()
    async with get_connection() as conn:
        bid = await conn.fetchval(
            "INSERT INTO price_import_batches(enterprise_id, filename, rows, prices_before, "
            "created_by) VALUES($1,$2,$3,$4,$5) RETURNING batch_id",
            eid, (filename or "")[:300], int(rows), int(prices_before), created_by[:120])
    return int(bid)


async def finish_import_batch(batch_id: int, *, inserted_products: int, inserted_prices: int,
                              eid: int | None = None) -> None:
    """写回这批实际入库的条数。"""
    eid = await _resolve_eid(eid)
    params: list[Any] = [int(batch_id), int(inserted_products), int(inserted_prices)]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        await conn.execute(
            "UPDATE price_import_batches SET inserted_products = $2, inserted_prices = $3 "
            f"WHERE batch_id = $1{tclause}", *params)


async def get_import_batch(batch_id: int, eid: int | None = None) -> dict[str, Any] | None:
    eid = await _resolve_eid(eid)
    await ensure_import_schema()
    params: list[Any] = [int(batch_id)]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        row = await conn.fetchrow(
            f"SELECT * FROM price_import_batches WHERE batch_id = $1{tclause}", *params)
    return dict(row) if row else None


async def list_import_batches(limit: int = 50, eid: int | None = None) -> list[dict[str, Any]]:
    eid = await _resolve_eid(eid)
    await ensure_import_schema()
    params: list[Any] = []
    tclause = tenant_and(eid, params)
    params.append(max(1, min(int(limit), 200)))
    async with get_connection() as conn:
        rows = await conn.fetch(
            f"SELECT * FROM price_import_batches WHERE TRUE{tclause} "
            f"ORDER BY batch_id DESC LIMIT ${len(params)}", *params)
    return [dict(r) for r in rows]


async def undo_import_batch(batch_id: int, *, changed_by: str = "",
                            eid: int | None = None) -> dict[str, Any]:
    """撤销一批导入：该批价格行打作废标记、该批新建的产品标停售、批次记 undone_at。**只打标记不删。**"""
    eid = await _resolve_eid(eid)
    batch = await get_import_batch(batch_id, eid)
    if batch is None:
        return {"ok": False, "error": "没找到这个导入批次"}
    if batch.get("undone_at") is not None:
        return {"ok": False, "error": "这批已经撤销过了", "already": True}
    params: list[Any] = [int(batch_id), changed_by[:120]]
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        n1 = await conn.execute(
            "UPDATE prices SET voided_at = NOW(), changed_by = $2, note = note || '｜撤销导入' "
            f"WHERE import_batch_id = $1 AND voided_at IS NULL{tclause}", *params)
        params2: list[Any] = [int(batch_id)]
        t2 = tenant_and(eid, params2)
        n2 = await conn.execute(
            "UPDATE products SET status = 'discontinued', updated_at = NOW() "
            f"WHERE import_batch_id = $1 AND status <> 'discontinued'{t2}", *params2)
        params3: list[Any] = [int(batch_id)]
        t3 = tenant_and(eid, params3)
        await conn.execute(
            f"UPDATE price_import_batches SET undone_at = NOW() WHERE batch_id = $1{t3}", *params3)
    return {"ok": True, "voided_prices": _count(n1), "retired_products": _count(n2),
            "changed_by": changed_by[:120]}


async def list_categories(eid: int | None = None) -> list[str]:
    """本企业产品表里实际存在的品类名（去重·按名排序）——品类级活动认口语「保健品/中药/OTC」用（C3）。"""
    eid = await _resolve_eid(eid)
    params: list[Any] = []
    tclause = tenant_and(eid, params)
    async with get_connection() as conn:
        rows = await conn.fetch(
            f"SELECT DISTINCT category FROM products WHERE category IS NOT NULL{tclause} "
            "ORDER BY category", *params)
    return [str(r["category"]) for r in rows if r["category"]]
