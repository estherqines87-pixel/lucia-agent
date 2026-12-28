"""飞书「价格台账」镜像（价格补充）——本地价格库 → 老板在飞书里也能看。

一品一行（按「产品ID」幂等 upsert）：品名 / 规格 / 批发价 / 零售价 / 会员价 / 生效日期 /
活动截止日期 / 状态（在售·临时下架·停售）/ 更新时间。
**出厂价（底价）一律不进台账**——飞书台账对全员可见，底价只给老板/经理（#3）。
**受管制/敏感品类整行不进**（价格红线：飞书自带 AI 会读台账做摘要，台账里压根不留它们的任何价格；
名字也不进）。判定走 `rx_categories.sensitive_categories()`，写前先 `refresh_extra()`。
价格取「今天该用的那一行」（pick_effective_price·与查价同口径）；没有有效价的品三格留空。
改价钩子 on_price_changed 调 `mirror_product` 一行；Atlas 工具 `sync_price_ledger` 全量同步。
"""
from __future__ import annotations

import os
from datetime import date
from typing import Any

from poc_pharma.db.db_client import (
    _resolve_eid,
    ensure_price_schema,
    get_connection,
    is_off_shelf,
    pick_effective_price,
)
from poc_pharma.feishu.bitable_values import ms_timestamp, now_ms, num
from poc_pharma.feishu.ledger_tables import skipped_receipt, upsert_ledger, write_allowed
from poc_pharma.shared.tenant import tenant_and

SLUG = "price"
KEY_FIELD = "产品ID"
_STATUS_CN = {"on_sale": "在售", "off_shelf": "临时下架", "discontinued": "停售"}


def _fc() -> Any:
    from poc_pharma.feishu.client import FeishuClient
    return FeishuClient(app_id=os.getenv("FEISHU_APP_ID"), app_secret=os.getenv("FEISHU_APP_SECRET"),
                        mock_mode=False)


def _today() -> date:
    from poc_pharma.shared.clock import now_local
    return now_local().date()


def _status_label(product: dict[str, Any], today: date) -> str:
    """临时下架到了恢复日=自动回在售（与 is_off_shelf 同判定）。"""
    status = str(product.get("status") or "on_sale")
    if status == "discontinued":
        return _STATUS_CN["discontinued"]
    if status == "off_shelf" and is_off_shelf(product, today):
        return _STATUS_CN["off_shelf"]
    return _STATUS_CN["on_sale"]


def build_record(product: dict[str, Any], rows: list[dict[str, Any]], today: date) -> dict[str, Any]:
    """纯函数：产品行 + 它的价格行 → 台账一行。无出厂价；受管制品类由调用方在前面拦（这里不判）。"""
    rec: dict[str, Any] = {}
    rec["产品ID"] = str(product.get("product_id") or "")
    rec["品名"] = str(product.get("product_name") or "")
    rec["规格"] = str(product.get("spec") or "")
    rec["状态"] = _status_label(product, today)
    rec["更新时间"] = ms_timestamp(product.get("updated_at")) or now_ms()
    eff = pick_effective_price([r for r in rows if r.get("voided_at") is None], today)
    if eff is None:
        return rec
    for key, col in (("wholesale_price", "批发价"), ("retail_price", "零售价"), ("vip_price", "会员价")):
        v = num(eff.get(key))
        if v is not None:
            rec[col] = v
    frm = ms_timestamp(eff.get("effective_from"))
    if frm is not None:
        rec["生效日期"] = frm
    until = ms_timestamp(eff.get("promo_until"))
    if until is not None:
        rec["活动截止日期"] = until
    return rec


async def _sensitive() -> frozenset[str]:
    from poc_pharma.shared.rx_categories import RX_CATEGORIES, refresh_extra, sensitive_categories
    try:
        await refresh_extra()
        return sensitive_categories()
    except Exception:  # noqa: BLE001 - 刷不到企业叠加 → 代码默认地板恒在
        return RX_CATEGORIES


async def load_records(product_ids: list[str] | None, eid: int | None) -> dict[str, Any]:
    """读库拼台账行：{"records": [...], "total": N, "rx_skipped": M}。受管制品类整行不进。"""
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    today = _today()
    sens = await _sensitive()
    params: list[Any] = []
    tclause = tenant_and(eid, params)
    extra = ""
    if product_ids:
        params.append([str(p) for p in product_ids])
        extra = f" AND product_id = ANY(${len(params)}::text[])"
    async with get_connection() as conn:
        products = [dict(r) for r in await conn.fetch(
            f"SELECT * FROM products WHERE TRUE{tclause}{extra} ORDER BY product_id", *params) or []]
        pids = [str(p["product_id"]) for p in products]
        prices = [dict(r) for r in await conn.fetch(
            "SELECT * FROM prices WHERE voided_at IS NULL AND product_id = ANY($1::text[])", pids) or []] if pids else []
    by_pid: dict[str, list[dict[str, Any]]] = {}
    for r in prices:
        by_pid.setdefault(str(r["product_id"]), []).append(r)
    records: list[dict[str, Any]] = []
    rx_skipped = 0
    for p in products:
        if str(p.get("category") or "") in sens:
            rx_skipped += 1          # ★价格红线★ 整行不进台账（名字也不进）
            continue
        records.append(build_record(p, by_pid.get(str(p["product_id"]), []), today))
    return {"records": records, "total": len(products), "rx_skipped": rx_skipped}


async def mirror_product(product_id: str, eid: int | None = None) -> dict[str, Any]:
    """改价后镜像该产品一行（幂等 upsert）。任何异常吞掉返回 {synced:0}——台账是附加功能。

    中央多租户：面板改价走这里时没有会话号——按传进来的企业判，不是中央自家 → 不镜像（价格台账在中央自家飞书；托管企业
    的品名与价格绝不进去）。单租户不变。"""
    if not write_allowed(eid):
        return {"synced": 0, "rx_skipped": 0, "ledger_skipped": True}
    try:
        data = await load_records([product_id], eid)
        n = await upsert_ledger(_fc(), SLUG, data["records"], KEY_FIELD) if data["records"] else 0
        return {"synced": int(n or 0), "rx_skipped": data["rx_skipped"]}
    except Exception as exc:  # noqa: BLE001
        print(f"[price_ledger] 镜像 {product_id} 失败(忽略): {type(exc).__name__}")
        return {"synced": 0, "error": type(exc).__name__}


async def sync_all(eid: int | None = None) -> dict[str, Any]:
    """全量同步本企业价格台账（按产品ID幂等）。中央多租户·不是中央自家（按会话号与传进来的企业判）→ 不同步。"""
    if not write_allowed(eid):
        return {"synced": 0, "total": 0, "rx_skipped": 0, "ledger_skipped": True}
    data = await load_records(None, eid)
    n = await upsert_ledger(_fc(), SLUG, data["records"], KEY_FIELD) if data["records"] else 0
    return {"synced": int(n or 0), "total": data["total"], "rx_skipped": data["rx_skipped"]}


async def sync_price_ledger() -> dict[str, Any]:
    """Atlas 工具：把本地价格库同步进飞书「价格台账」（无出厂价·受管制品类整行不进）。"""
    from poc_pharma.feishu.ledger_links import ledger_link
    if not write_allowed():
        return skipped_receipt(synced=0, total=0, rx_skipped=0, ledger_link=ledger_link("价格台账"))
    r = await sync_all()
    return {"recorded": True, **r, "ledger_link": ledger_link("价格台账"),
            "note": "台账不含出厂价；受管制品类整行不进（价格不显示）。"}
