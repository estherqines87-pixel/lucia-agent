"""价格日历提醒（价格补充）——明天要变的价，今天 09:00 先告诉老板。

扫本企业 prices 两类行（只看没作废、没提醒过的）：
- 明天结束的活动：「XX 国庆活动明天结束，后天起回 ¥33」；
- 明天生效的新正常价：「XX 批发价明天起 32→33」。
每行只提醒一次（prices.reminded_at 水位·通知真送达才写）；按企业分桶（单租户一桶）。

纪律与 stall_watch 同款：整体 fail-soft 返回统计 dict、绝不抛；老板文案大白话无命令行。
价格红线：受管制/敏感品类只写「受管制品类·价格不显示」，一个数字都不出。
金额走 shared/money.fmt、「今天」走 shared/clock。
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from poc_pharma.db.db_client import ensure_price_schema, get_connection, pick_effective_price

_FROM = "Iris"
_RX_NOTE = "受管制品类·价格不显示"
_TIER_CN = (("wholesale_price", "批发价"), ("retail_price", "零售价"), ("vip_price", "会员价"))


def _multi() -> bool:
    try:
        from poc_pharma.shared import tenant
        return bool(tenant.is_multi_tenant_sync())
    except Exception:  # noqa: BLE001
        return False


def _bucket(eid: Any, multi: bool) -> tuple[bool, int | None]:
    """(要不要发, 分桶 eid)。单租户全并一桶；多租户无归属 → 不发（fail-closed）。"""
    if not multi:
        return True, None
    try:
        return (True, int(eid)) if eid is not None else (False, None)
    except (TypeError, ValueError):
        return False, None


async def _notify(text: str, eid: int | None) -> bool:
    try:
        from poc_pharma.shared.secretary_outbox import notify_secretary
        return bool(await notify_secretary(text, _FROM, eid=eid))
    except Exception:  # noqa: BLE001
        return False


def _today() -> date:
    from poc_pharma.shared.clock import now_local
    return now_local().date()


def _fmt(v: Any) -> str:
    from poc_pharma.shared.money import fmt
    return fmt(v) or "—"


def _num(v: Any) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


async def _sensitive() -> frozenset[str]:
    try:
        from poc_pharma.shared.rx_categories import refresh_extra, sensitive_categories
        await refresh_extra()
        return sensitive_categories()
    except Exception:  # noqa: BLE001 - 读不到企业叠加 → 仍用代码默认（价格红线地板恒在）
        from poc_pharma.shared.rx_categories import RX_CATEGORIES
        return RX_CATEGORIES


def _line_promo_end(name: str, rx: bool, note: str, rows: list[dict[str, Any]], after: date) -> str:
    """活动明天结束 → 后天按什么价。"""
    label = f"{name}{('·' + note) if note else ''}活动明天结束"
    if rx:
        return f"{name}（{_RX_NOTE}）的活动明天结束，后天起回正常价"
    nxt = pick_effective_price(rows, after)
    if nxt is None:
        return f"{label}，后天起**没有可报价格**（请及时录正常价）"
    w = _num(nxt.get("wholesale_price"))
    tail = "后天起回正常价" if nxt.get("price_source") == "normal" else "后天起按另一档活动价"
    return f"{label}，{tail}批发 {_fmt(w)}"


def _line_normal_start(name: str, rx: bool, rows: list[dict[str, Any]], today: date, tomorrow: date) -> str:
    """新正常价明天生效 → 哪几格从多少变多少。"""
    if rx:
        return f"{name}（{_RX_NOTE}）的新价格明天起生效"
    cur = pick_effective_price(rows, today)
    nxt = pick_effective_price(rows, tomorrow)
    if nxt is None:
        return f"{name} 明天起有新正常价生效（当前读不出有效价，请核对）"
    parts: list[str] = []
    for key, cn in _TIER_CN:
        a = _num(cur.get(key)) if cur else None
        b = _num(nxt.get(key))
        if b is None or a == b:
            continue
        parts.append(f"{cn}明天起 {_fmt(a) if a is not None else '无'}→{_fmt(b)}")
    if not parts:
        return f"{name} 明天起换新正常价（各档金额与现在相同）"
    return f"{name} " + "、".join(parts)


async def remind_price_calendar() -> dict[str, int]:
    """每天 09:00：明天结束的活动 / 明天生效的新正常价 → 按企业一条汇总给老板 → 写 reminded_at。"""
    stat = {"found": 0, "notified": 0, "marked": 0}
    try:
        await ensure_price_schema()   # 老库补 reminded_at 列（幂等）
        today = _today()
        tomorrow = today + timedelta(days=1)
        after = today + timedelta(days=2)
        async with get_connection() as conn:
            hits = await conn.fetch(
                "SELECT p.price_id, p.product_id, p.effective_from, p.effective_to, p.note, "
                "p.enterprise_id, pr.product_name, pr.category "
                "FROM prices p JOIN products pr ON pr.product_id = p.product_id "
                "WHERE p.voided_at IS NULL AND p.reminded_at IS NULL "
                "AND (p.effective_to = $1 OR (p.effective_to IS NULL AND p.effective_from = $1)) "
                "ORDER BY p.product_id, p.price_id LIMIT 200", tomorrow)
            hits = [dict(r) for r in hits or []]
            stat["found"] = len(hits)
            if not hits:
                return stat
            pids = sorted({str(h["product_id"]) for h in hits})
            allrows = await conn.fetch(
                "SELECT * FROM prices WHERE product_id = ANY($1::text[])", pids)
        by_pid: dict[tuple[Any, str], list[dict[str, Any]]] = {}   # 按 (企业, 产品) 分，别家同号产品不混进来
        for r in allrows or []:
            r = dict(r)
            by_pid.setdefault((r.get("enterprise_id"), str(r["product_id"])), []).append(r)
        sens = await _sensitive()
        multi = _multi()
        buckets: dict[int | None, list[dict[str, Any]]] = {}
        for h in hits:
            ok, key = _bucket(h.get("enterprise_id"), multi)
            if ok:
                buckets.setdefault(key, []).append(h)
        marked: list[int] = []
        for eid, items in buckets.items():
            lines: list[str] = []
            for h in items:
                name = str(h.get("product_name") or h.get("product_id") or "")
                rx = str(h.get("category") or "") in sens
                rows = by_pid.get((h.get("enterprise_id"), str(h["product_id"])), [])
                note = "" if rx else str(h.get("note") or "").split("｜", 1)[0].strip()[:20]
                if h.get("effective_to") is not None:
                    lines.append(_line_promo_end(name, rx, note, rows, after))
                else:
                    lines.append(_line_normal_start(name, rx, rows, today, tomorrow))
            text = ("📅 明天有价格变动，先跟您说一声：\n" + "\n".join(f"· {ln}" for ln in lines[:12]) +
                    (f"\n……还有 {len(lines) - 12} 条" if len(lines) > 12 else "") +
                    "\n要改就直接跟我说，例如「活动提前结束」「把 XX 批发价改成…」。")
            if await _notify(text, eid):
                stat["notified"] += 1
                marked += [int(h["price_id"]) for h in items]
        if marked:
            async with get_connection() as conn:
                await conn.execute(
                    "UPDATE prices SET reminded_at=now() WHERE price_id = ANY($1::int[])", marked)
            stat["marked"] = len(marked)
    except Exception as exc:  # noqa: BLE001 - 提醒失败绝不影响调度器/改价主路径
        print(f"[price_watch] 价格日历提醒失败(忽略): {type(exc).__name__}")
    return stat
