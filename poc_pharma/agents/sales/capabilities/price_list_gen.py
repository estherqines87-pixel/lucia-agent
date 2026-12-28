"""能力：价目表生成（价格补充 #31）——Aria 工具 + 面板端点共用同一实现。

对外价目表只有三档：批发价 / 零售价 / 会员价。**出厂价一律不进**（底价只老板看），
**受管制/敏感品类一律不列**（只回条数），下架/停售不列，今天没有效价的不列。
customer_id 给了 → 该客户今天有效的协议价压过档位价并注「协议价」（协议 > 会员 > 活动/正常）。

价格红线正交：本文件不改任何价格逻辑——取价走 db_client.pick_effective_price（六条规则），
品类判定走 shared.rx_categories（代码默认 ∪ 企业叠加），下架判定走 is_off_shelf。
"""
from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path
from typing import Any

from poc_pharma.db.db_client import (
    _resolve_eid,
    ensure_price_schema,
    get_connection,
    is_off_shelf,
    pick_effective_price,
    resolve_customer_ref,
)
from poc_pharma.generators.pdf_pricelist import generate_price_list_pdf
from poc_pharma.shared.clock import now_local
from poc_pharma.shared.company_identity import company_display_name
from poc_pharma.shared.output_files import writable_output_dir as _writable_output_dir
from poc_pharma.shared.tenant import tenant_and

TIERS: dict[str, tuple[str, str]] = {
    "wholesale": ("批发价", "wholesale_price"),
    "retail": ("零售价", "retail_price"),
    "vip": ("会员价", "vip_price"),
}

# 英文 / 马来语提问 → 价目表与工具结果里的固定说明按语种（中文与改前逐字一样·面板端点没有原话 = 中文）
_TIER_I18N: dict[str, dict[str, str]] = {
    "wholesale": {"en": "Wholesale price", "ms": "Harga borong"},
    "retail": {"en": "Retail price", "ms": "Harga runcit"},
    "vip": {"en": "Member price", "ms": "Harga ahli"},
}
_TIER_FILE: dict[str, dict[str, str]] = {
    "wholesale": {"en": "Wholesale", "ms": "Borong"},
    "retail": {"en": "Retail", "ms": "Runcit"},
    "vip": {"en": "Member", "ms": "Ahli"},
}
_T: dict[str, dict[str, str]] = {
    "factory": {"zh": "价目表不提供出厂价档（底价不对外），请选批发价/零售价/会员价",
                "en": "Price lists do not include the factory price tier (the floor price is not shared externally); "
                      "please choose wholesale, retail or member price",
                "ms": "Senarai harga tidak termasuk tahap harga kilang (harga dasar tidak didedahkan kepada pihak luar); "
                      "sila pilih harga borong, runcit atau ahli"},
    "bad_tier": {"zh": "档位只能是 wholesale（批发价）/ retail（零售价）/ vip（会员价）",
                 "en": "The tier can only be wholesale (wholesale price) / retail (retail price) / vip (member price)",
                 "ms": "Tahap harga hanya boleh wholesale (harga borong) / retail (harga runcit) / vip (harga ahli)"},
    "no_customer": {"zh": "没找到客户 {c}", "en": "Customer {c} not found", "ms": "Pelanggan {c} tidak dijumpai"},
    "all": {"zh": "全部客户", "en": "All_Customers", "ms": "Semua_Pelanggan"},
    "rx": {"zh": "受管制/敏感品类 {n} 项未列入价目表（需资质核验后由人工走合规流程）",
           "en": "{n} regulated/sensitive item(s) were not included in the price list (licence verification is "
                 "required first, then they are handled manually through the compliance process)",
           "ms": "{n} item kategori terkawal/sensitif tidak dimasukkan dalam senarai harga (lesen perlu disahkan "
                 "dahulu, kemudian diuruskan secara manual melalui proses pematuhan)"},
    "off_shelf": {"zh": "已下架/停售 {n} 项未列入", "en": "{n} discontinued item(s) were not included",
                  "ms": "{n} item yang telah dihentikan tidak dimasukkan"},
}


def _f(v: Any) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def collect_items(
    products: list[dict[str, Any]],
    prices_by_pid: dict[str, list[dict[str, Any]]],
    agreements: dict[str, dict[str, Any]],
    tier: str,
    today: date,
    sensitive: frozenset[str] | set[str],
) -> dict[str, Any]:
    """纯函数：把产品+价格行整理成价目表 items（已过价格红线：受管制不进、出厂价不进）。

    返回 {"items": [...], "excluded_rx": N, "off_shelf_excluded": N, "no_price": N}。
    """
    _label, col = TIERS[tier]
    items: list[dict[str, Any]] = []
    excluded_rx = off_shelf = no_price = 0
    for p in products:
        if str(p.get("category") or "") in sensitive:
            excluded_rx += 1                    # 受管制：连名字都不列（价目表=对外文件）
            continue
        if is_off_shelf(p, today):
            off_shelf += 1
            continue
        cur = pick_effective_price(prices_by_pid.get(str(p["product_id"]), []), today)
        if cur is None:
            no_price += 1
            continue
        price = _f(cur.get(col))
        if price is None and tier == "vip":     # 会员基础档=批发（price_lookup 同口径）
            price = _f(cur.get("wholesale_price"))
        if price is None:
            no_price += 1
            continue
        note = ""
        eff = cur.get("effective_from")
        if cur.get("price_source") == "promo" and cur.get("promo_until"):
            note = f"活动至 {cur['promo_until']}"
        ag = agreements.get(str(p["product_id"]))
        if ag is not None and _f(ag.get("agreed_price")) is not None:
            price = _f(ag["agreed_price"])
            eff = ag.get("valid_from") or eff
            note = "协议价" + (f"·至 {ag['valid_until']}" if ag.get("valid_until") else "")
        items.append({
            "product_id": str(p["product_id"]),
            "product_name": str(p.get("product_name") or ""),
            "spec": str(p.get("spec") or ""),
            "price": price,
            "effective_from": str(eff or ""),
            "note": note,
        })
    items.sort(key=lambda x: x["product_name"])
    return {"items": items, "excluded_rx": excluded_rx,
            "off_shelf_excluded": off_shelf, "no_price": no_price}


async def _load(eid: int | None, customer_id: str | None, today: date
                ) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]],
                           dict[str, dict[str, Any]], dict[str, Any] | None, str]:
    """读产品/价格行/（可选）客户协议。返回 (products, prices_by_pid, agreements, customer, 错误人话)。"""
    customer: dict[str, Any] | None = None
    if customer_id:
        customer, why = await resolve_customer_ref(str(customer_id), eid)
        if customer is None:
            return [], {}, {}, None, why or f"没找到客户 {customer_id}"
    params: list[Any] = []
    t = tenant_and(eid, params)
    async with get_connection() as conn:
        products = [dict(r) for r in await conn.fetch(
            "SELECT product_id, product_name, category, spec, status, off_shelf_until "
            f"FROM products WHERE TRUE{t} ORDER BY product_name", *params)]
        pids = [str(p["product_id"]) for p in products]
        prices_by_pid: dict[str, list[dict[str, Any]]] = {}
        if pids:
            p2: list[Any] = [pids]
            t2 = tenant_and(eid, p2)
            for r in await conn.fetch(
                    f"SELECT * FROM prices WHERE product_id = ANY($1::text[]){t2}", *p2):
                prices_by_pid.setdefault(str(r["product_id"]), []).append(dict(r))
        agreements: dict[str, dict[str, Any]] = {}
        if customer is not None:
            p3: list[Any] = [str(customer["customer_id"]), today]
            t3 = tenant_and(eid, p3)
            for r in await conn.fetch(
                    "SELECT product_id, agreed_price, valid_from, valid_until "
                    "FROM customer_agreements WHERE customer_id = $1 AND voided_at IS NULL "
                    "AND valid_from <= $2 AND (valid_until IS NULL OR valid_until >= $2)"
                    f"{t3} ORDER BY valid_from DESC, agreement_id DESC", *p3):
                agreements.setdefault(str(r["product_id"]), dict(r))   # 起始最晚/后录的赢
    return products, prices_by_pid, agreements, customer, ""


async def generate_price_list(
    tier: str = "wholesale",
    customer_id: str | None = None,
    *,
    eid: int | None = None,
    company_name: str = "",
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """生成价目表 PDF。返回 {pdf_path, items_count, excluded_rx, off_shelf_excluded, tier_label}；
    出错返回 {error: 人话}。受管制品类只回条数、绝不回品名或价格。"""
    from poc_pharma.shared import doc_lang
    lang = await doc_lang.resolve()   # E3：本轮原话语种（面板端点没有原话 = zh = 与改前一样）
    tier = (tier or "wholesale").strip().lower()
    if tier == "factory":
        return {"error": doc_lang.pick(_T["factory"], lang)}
    if tier not in TIERS:
        return {"error": doc_lang.pick(_T["bad_tier"], lang)}
    eid = await _resolve_eid(eid)
    await ensure_price_schema()
    today = now_local().date()
    products, prices_by_pid, agreements, customer, err = await _load(eid, customer_id, today)
    if err:
        if lang != "zh" and err == f"没找到客户 {customer_id}":
            err = doc_lang.pick(_T["no_customer"], lang).format(c=customer_id)
        return {"error": err}
    from poc_pharma.shared.rx_categories import refresh_extra, sensitive_categories
    await refresh_extra()
    got = collect_items(products, prices_by_pid, agreements, tier, today, sensitive_categories())
    tier_label = TIERS[tier][0] if lang == "zh" else _TIER_I18N[tier][lang]
    # E8-1：面板端点（/api/dashboard/prices/pricelist）没有会话号、显式传了企业号——抬头按同一家取（不靠上下文猜）
    company_name = (company_name or "").strip() or await company_display_name(eid, lang=lang)
    data = {
        "company_name": company_name,
        "tier_label": tier_label,
        "customer_name": str(customer.get("customer_name") or "") if customer else "",
        "generated_on": today.isoformat(),
        "items": got["items"],
    }
    if lang != "zh":                      # E3：英 / 马模板（中文不加这个键＝生成器走原来那段）
        data["lang"] = lang
    from poc_pharma.shared import temp_exceptions as _tex
    _temp_note = _tex.turn_note()   # 靠本对话的临时口径才出得了的价目表（P11＝B：不印在价目表上·只进内部说明与留痕）
    out_dir = output_dir or _writable_output_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    who = (doc_lang.safe_name(customer.get("customer_name") or "")
           if customer else doc_lang.pick(_T["all"], lang))
    stamp = now_local().strftime("%Y%m%d_%H%M%S")
    # 文件名（原来就不带内部编号·中文逐字不变）；英「Price_List_Wholesale_…」马「Senarai_Harga_Borong_…」
    tier_part = tier_label if lang == "zh" else _TIER_FILE[tier][lang]
    output_path = out_dir / f"{doc_lang.file_prefix('price_list', lang)}_{tier_part}_{who}_{stamp}.pdf"
    await asyncio.to_thread(generate_price_list_pdf, data, output_path)
    result: dict[str, Any] = {
        "pdf_path": str(output_path),
        "items_count": len(got["items"]),
        "excluded_rx": got["excluded_rx"],
        "off_shelf_excluded": got["off_shelf_excluded"],
        "tier_label": tier_label,
    }
    if customer:
        result["customer_name"] = data["customer_name"]
    if _temp_note:
        result["internal_note"] = _tex.internal_note()
        _tex.log_output("price_list", output_path.name)
    if got["excluded_rx"]:
        result["compliance_note"] = doc_lang.pick(_T["rx"], lang).format(n=got["excluded_rx"])
    if got["off_shelf_excluded"]:
        result["off_shelf_note"] = doc_lang.pick(_T["off_shelf"], lang).format(n=got["off_shelf_excluded"])
    return result
