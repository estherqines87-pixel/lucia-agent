"""价格健康体检（价格补充）——每周一 09:30 把「价格表里不对劲的」一条汇总给老板。

五类问题（只看在售品·下架/停售跳过）：
① 没有任何有效价（含「只有已结束的活动价、没有正常价兜底」单独点名）；
② 零售价低于批发价；③ 会员价高于批发价；
④ 超过 PRICE_STALE_DAYS（默认 365）天没改过的正常价；
⑤ 活动结束日已过但它是唯一的价（=①的特例·单独说清楚）。
最多点名 8 个品，其余「还有 N 个」；受管制/敏感品类只计数不点名（价格红线：名字也不进）。
零发现=完全静默。fail-soft 返回统计 dict、绝不抛。文案里**不出任何金额**（体检只说问题类型）。
"""
from __future__ import annotations

import os
from datetime import date
from typing import Any

from poc_pharma.db.db_client import (
    ensure_price_schema,
    get_connection,
    is_off_shelf,
    pick_effective_price,
)

_FROM = "Atlas"
_MAX_NAMED = 8


def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, str(default))))
    except ValueError:
        return default


def _multi() -> bool:
    try:
        from poc_pharma.shared import tenant
        return bool(tenant.is_multi_tenant_sync())
    except Exception:  # noqa: BLE001
        return False


def _bucket(eid: Any, multi: bool) -> tuple[bool, int | None]:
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


async def _sensitive() -> frozenset[str]:
    try:
        from poc_pharma.shared.rx_categories import refresh_extra, sensitive_categories
        await refresh_extra()
        return sensitive_categories()
    except Exception:  # noqa: BLE001
        from poc_pharma.shared.rx_categories import RX_CATEGORIES
        return RX_CATEGORIES


def _num(v: Any) -> float | None:
    try:
        return None if v is None else float(v)
    except (TypeError, ValueError):
        return None


def diagnose(rows: list[dict[str, Any]], today: date, stale_days: int) -> list[str]:
    """纯函数：一个在售品的全部（未作废）价格行 → 问题清单（空=健康）。文案无金额。"""
    live = [r for r in rows if r.get("voided_at") is None]
    eff = pick_effective_price(live, today)
    issues: list[str] = []
    if eff is None:
        promos_only = bool(live) and all(r.get("effective_to") is not None for r in live)
        if promos_only and all(r["effective_to"] < today for r in live if r.get("effective_to")):
            issues.append("活动已结束但它是唯一的价，没有正常价兜底")
        else:
            issues.append("没有任何有效价")
        return issues
    w, r, v = _num(eff.get("wholesale_price")), _num(eff.get("retail_price")), _num(eff.get("vip_price"))
    if r is not None and w is not None and r < w:
        issues.append("零售价低于批发价")
    if v is not None and w is not None and v > w:
        issues.append("会员价高于批发价")
    normals = [x for x in live if x.get("effective_to") is None
               and x.get("effective_from") is not None and x["effective_from"] <= today]
    if normals:
        latest = max(normals, key=lambda x: (x["effective_from"], int(x.get("price_id") or 0)))
        if (today - latest["effective_from"]).days > stale_days:
            issues.append(f"超过 {stale_days} 天没改过价")
    return issues


async def weekly_check() -> dict[str, int]:
    """每周一 09:30：扫在售品价格 → 按企业一条汇总通知老板（零发现静默）。"""
    stat = {"products": 0, "issues": 0, "notified": 0}
    try:
        await ensure_price_schema()
        stale_days = _env_int("PRICE_STALE_DAYS", 365)
        today = _today()
        async with get_connection() as conn:
            products = await conn.fetch(
                "SELECT product_id, product_name, category, status, off_shelf_until, enterprise_id "
                "FROM products ORDER BY product_id")
            prices = await conn.fetch("SELECT * FROM prices WHERE voided_at IS NULL")
        by_pid: dict[str, list[dict[str, Any]]] = {}
        for p in prices or []:
            p = dict(p)
            by_pid.setdefault(str(p["product_id"]), []).append(p)
        sens = await _sensitive()
        multi = _multi()
        # eid → {"named": [(品名, 问题串)], "rx": 计数}
        buckets: dict[int | None, dict[str, Any]] = {}
        for prod in products or []:
            prod = dict(prod)
            if is_off_shelf(prod, today):
                continue
            stat["products"] += 1
            issues = diagnose(by_pid.get(str(prod["product_id"]), []), today, stale_days)
            if not issues:
                continue
            ok, key = _bucket(prod.get("enterprise_id"), multi)
            if not ok:
                continue
            b = buckets.setdefault(key, {"named": [], "rx": 0})
            stat["issues"] += 1
            if str(prod.get("category") or "") in sens:
                b["rx"] += 1          # 价格红线：受管制品类只计数，名字也不进
            else:
                b["named"].append((str(prod.get("product_name") or prod["product_id"]), "、".join(issues)))
        for eid, b in buckets.items():
            named, rx_n = b["named"], int(b["rx"])
            total = len(named) + rx_n
            if not total:
                continue
            lines = [f"· {name}：{why}" for name, why in named[:_MAX_NAMED]]
            more = len(named) - _MAX_NAMED
            text = f"🩺 本周价格体检：{total} 个在售品的价格需要看一眼\n" + "\n".join(lines)
            if more > 0:
                text += f"\n……还有 {more} 个"
            if rx_n:
                text += f"\n另有 {rx_n} 个受管制品类有同类问题（价格不显示，请到后台价格页核对）"
            text += "\n处理：直接跟客户管家 Iris 说，例如「把 XX 批发价改成…」「XX 先下架」。"
            if await _notify(text, eid):
                stat["notified"] += 1
    except Exception as exc:  # noqa: BLE001
        print(f"[price_health] 价格体检失败(忽略): {type(exc).__name__}")
    return stat
