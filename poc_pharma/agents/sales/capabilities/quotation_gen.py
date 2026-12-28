"""能力 3: 报价单生成（PDF）"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from poc_pharma.agents.sales.capabilities.line_pricing import resolve_line
from poc_pharma.agents.sales.capabilities.price_lookup import lookup_price
from poc_pharma.db.db_client import fetch_customer_by_id, fetch_product_by_id
from poc_pharma.generators.pdf_quotation import generate_quotation_pdf
from poc_pharma.shared import doc_lang, money
from poc_pharma.shared.company_identity import company_display_name
from poc_pharma.shared.output_files import writable_output_dir as _writable_output_dir

# 工具结果里给同事看的固定说明按本轮原话语种（中文那一句与改前逐字一样·英马免得英文回复里照抄中文）
_T: dict[str, dict[str, str]] = {
    "empty": {"zh": "客户名或客户 ID 不能为空",
              "en": "Customer name or customer ID cannot be empty",
              "ms": "Nama pelanggan atau ID pelanggan tidak boleh kosong"},
    "bad_no": {"zh": "客户编号 {nm} 不存在——请核对编号；若是全新客户请直接给客户名",
               "en": "Customer number {nm} does not exist. Please check the number; if this is a brand-new customer, "
                     "just give the customer name",
               "ms": "Nombor pelanggan {nm} tidak wujud. Sila semak nombor itu; jika ini pelanggan baharu, "
                     "berikan nama pelanggan sahaja"},
    "many": {"zh": "「{nm}」在系统里匹配到多家客户：{names}——请确认是哪一家（不同客户挂的价格档不同，不能猜）",
             "en": "“{nm}” matches several customers in the system: {names}. Please confirm which one "
                   "(different customers have different price tiers, so it cannot be guessed)",
             "ms": "“{nm}” sepadan dengan beberapa pelanggan dalam sistem: {names}. Sila sahkan yang mana satu "
                   "(setiap pelanggan mempunyai tahap harga yang berbeza, jadi tidak boleh diteka)"},
    "new_customer": {"zh": "该客户是全新客户（系统暂无档案），本单按标准价出具；建议让客户管家 Iris 建档，后续可挂协议/会员价。",
                     "en": "This is a brand-new customer (no record in the system yet), so this quotation uses standard "
                           "prices. Suggest asking Iris (Client Manager) to create a customer record so agreed or "
                           "member prices can apply later.",
                     "ms": "Ini pelanggan baharu (belum ada rekod dalam sistem), jadi sebut harga ini menggunakan harga "
                           "standard. Cadangkan Iris (pengurus pelanggan) membuka rekod pelanggan supaya harga perjanjian "
                           "atau harga ahli boleh digunakan kemudian."},
    "validity": {"zh": "本单含活动价，报价有效期以活动结束日 {d} 为准，之后按正常价。",
                 "en": "This quotation includes promotional prices, so it is valid until the promotion ends on {d}; "
                       "regular prices apply after that.",
                 "ms": "Sebut harga ini termasuk harga promosi, jadi ia sah sehingga promosi tamat pada {d}; "
                       "harga biasa digunakan selepas itu."},
    "off_shelf": {"zh": "以下产品已下架，未列入报价单：",
                  "en": "The following products are discontinued and were not included in the quotation: ",
                  "ms": "Produk berikut telah dihentikan dan tidak dimasukkan dalam sebut harga: "},
    "rx": {"zh": "以下为受管制/敏感品类，未列入报价单价格，需先核验相应资质后由人工走合规流程报价：",
           "en": "The following are regulated/sensitive items and were not priced in the quotation; after the relevant "
                 "licences are verified, they must be quoted manually through the compliance process: ",
           "ms": "Item berikut ialah kategori terkawal/sensitif dan tidak diletakkan harga dalam sebut harga; selepas "
                 "lesen berkaitan disahkan, harganya perlu disebut secara manual melalui proses pematuhan: "},
}


def _t(key: str, lang: str, **kw: object) -> str:
    s = doc_lang.pick(_T[key], lang)
    return s.format(**kw) if kw else s


async def generate_quotation(
    customer_id: str,
    product_ids: list[str],
    quantities: list[int],
    sales_person: str = "Aria",
    company_name: str = "",
    output_dir: Path | None = None,
    special_discount_pct: float | str | None = None,
) -> dict[str, Any]:
    """生成报价单 PDF

    Args:
        customer_id: 客户 ID
        product_ids: 产品 ID 列表
        quantities: 各产品数量（顺序匹配）
        sales_person: 销售员名
        company_name: 企业名
        output_dir: 输出目录（默认 generated_outputs/）
        special_discount_pct: E7本单特批折扣（百分比·只作用于这一张单·不改价格表）。没给 / 0 = 与改前逐字节一样；能不
            能用由 special_discount.gate 定（本轮已批准 / 老板本人 / 让价额度内，其余建审批单、不出单）

    Returns:
        {
            "pdf_path": str,
            "total_amount": float,
            "items_count": int,
        }
    """
    company_name = (company_name or "").strip() or await company_display_name()
    lang = await doc_lang.resolve()   # E3：本轮原话语种（判不出 = zh = 与改前一样）
    # E7：本单特批折扣先验形状（坏值直接说清楚、什么都不出）；没给 / 0 → None = 下面与改前逐字节一样
    from poc_pharma.agents.sales.capabilities import special_discount as _sd
    try:
        disc_pct = _sd.parse_pct(special_discount_pct)
    except (TypeError, ValueError):
        return {"error": _sd.t("bad_pct", lang, v=str(special_discount_pct)[:20])}
    cref = customer_id   # 解析前的说法（老板本人批过的原话单里写的可能就是它·额度闸覆盖判定用）
    # 1. 查客户：ID 精确 → 名字唯一命中 → 都没有 = **新客户按标准价出单**（不再把老板卡在要 ID 上）。价格红线正交：新客户
    #    lookup_price 传 None（无协议/VIP 价·基础档），Rx 品照走 null+rx_excluded。
    customer = await fetch_customer_by_id(customer_id)
    if not customer:
        # 歧义/笔误绝不静默当新客户（会绕过真客户的协议/VIP 价档）
        # ①像客户编号的输入(C0143)查不到=大概率笔误 → 报错让 AI 核对，不造假新客户；
        # ②名字命中多家 → 把候选摆出来让 AI 追问「是哪一家」；③唯一命中 → 挂回老客户档案。
        nm = (customer_id or "").strip()
        if not nm:
            return {"error": _t("empty", lang)}
        import re as _re
        if _re.fullmatch(r"[Cc]\d{3,}", nm):
            return {"error": _t("bad_no", lang, nm=nm)}
        from poc_pharma.db.db_client import fetch_customers_by_name
        cands = await fetch_customers_by_name(nm, limit=5)
        exact = [c for c in cands if c.get("customer_name") == nm]
        if len(exact) == 1 or (not exact and len(cands) == 1):
            customer = exact[0] if exact else cands[0]
            customer_id = str(customer.get("customer_id") or customer_id)
        elif len(cands) > 1:
            names = doc_lang.join_names([str(c.get("customer_name")) for c in cands], lang)
            return {"error": _t("many", lang, nm=nm, names=names)}
    is_new_customer = customer is None
    if is_new_customer:
        nm = (customer_id or "").strip()
        customer = {"customer_id": "", "customer_name": nm, "tier": "新客户"}
        customer_id = ""   # 新客户无档案：取价不挂任何协议/VIP 档（lookup_price 走基础价）

    # 2. 构造 items
    items = []
    total = 0.0
    rx_excluded: list[str] = []  # 处方药价格红线：无价格的处方药不进报价单(不漏价)，单列出来交人工资质核验
    off_shelf: list[str] = []    # 下架品（价格模型）：不进单、单上注一行；与价格红线无关的普通业务跳过
    line_notes: list[str] = []   # C4 协议起订量不足等行级说明（给 AI 据实告知）
    promo_ends: list[str] = []   # 单内活动价最早结束日（#30 报价有效期取 30 天与它的较短者）
    margin_lines: list[dict[str, Any]] = []   # B5 毛利闸：非管制品的 成交价 vs 出厂价（Rx 品在上面已 None 价·进不来）
    item_keys: list[tuple[str, str, Any]] = []   # E7：进了单的每一行（编号, 品名, 数量）——特批折扣审批单任务句用（不带价格）

    # 提速·安全并行：多产品的「查产品+查价」是相互独立的读，跨产品用 gather 并发（多品时省时）。
    # 价格红线不动：lookup_price 内部逻辑（含处方药 null 价）一字未改，这里只是并发其调用；
    # 处方药/无价判定与 rx_excluded 处理仍按原顺序逐条进行，结果与串行完全一致。
    async def _resolve(product_id: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
        product = await fetch_product_by_id(product_id)
        if not product:
            return None
        price_info = await lookup_price(product_id, customer_id or None)
        return product, price_info

    resolved = await asyncio.gather(*[_resolve(pid) for pid in product_ids])
    for res, qty in zip(resolved, quantities):
        if res is None:
            continue
        product, price_info = res
        unit_price = price_info.get("applicable_price")
        if price_info.get("off_shelf"):   # 下架：跳过并单列（放在价格红线判定之后——Rx 品先被上面 lookup 置 null）
            off_shelf.append(str(product["product_name"]))
            continue
        # 处方药/无价：不写进 PDF（杜绝文件漏价），登记到 rx_excluded
        if unit_price is None or price_info.get("is_prescription"):
            rx_excluded.append(str(product["product_name"]))
            continue
        # 价格补充 组：协议起订量(C4) → 阶梯价(C1) → 计价单位(C6)，价格红线判定已在上面完成
        line = await resolve_line(product, price_info, qty, customer_id or None)
        if line["unit_price"] is None:
            rx_excluded.append(str(product["product_name"]))
            continue
        unit_price = line["unit_price"]
        line_notes.extend(line["notes"])
        line_total = unit_price * qty
        if price_info.get("promo_until"):   # #30 报价有效期不能长过活动
            promo_ends.append(str(price_info["promo_until"])[:10])
        margin_lines.append({"name": product["product_name"], "unit_price": unit_price,
                             "factory": price_info.get("factory_price")})
        items.append({
            "product_name": product["product_name"],
            "spec": product.get("spec", ""),
            "qty": qty,
            "unit_price": unit_price,
            "total": line_total,
            "unit": line["unit"],
            "tier_note": line["tier_note"],
        })
        item_keys.append((str(product.get("product_id") or ""), str(product["product_name"]), qty))
        total += line_total

    # 2.4 E7 本单特批折扣：先过特批闸（没批过 → 建审批单、不出单），放行后行价按折后价喂毛利闸、折后合计喂单笔成交额度闸。
    #     单据上每一行照旧印原单价，合计处写「原价合计 / 特批折扣 N% / 折后合计」。没给折扣 = 这一段整个不跑。
    disc: dict[str, Any] = {}
    if disc_pct is not None and items:
        _dgate, _dinfo = await _sd.gate(disc_pct, customer_id=customer_id, customer_name=str(customer["customer_name"]),
                                        lines=item_keys, lang=lang)
        if _dgate is not None:
            return _dgate
        margin_lines = [{**ln, "unit_price": _sd.discounted(ln["unit_price"], disc_pct)} for ln in margin_lines]
        disc = {"pct": disc_pct, **_sd.totals(total, disc_pct), "ticket": _dinfo.get("ticket"),
                "how": _dinfo.get("how") or ""}
        total = disc["total"]

    # 2.5 毛利审批闸（B5·#9）：低于出厂价/毛利率低于下限 → 非老板不出单、建审批单；老板照出单带警告
    from poc_pharma.shared.margin_gate import margin_gate
    _gate, margin_warnings = await margin_gate(
        margin_lines, doc_label="报价单", customer_id=customer_id,
        customer_name=str(customer["customer_name"]))
    if _gate is not None:
        return _gate
    # 2.6 单笔成交额度闸（组织架构）：毛利闸之后、出文件之前；没设额度 = 原样出单：这一单有毛利问题、毛利闸这次放行了（老板
    # 本人刚批过）→ margin_hit，额度闸认老板的批准不再另起额度单
    from poc_pharma.shared.margin_gate import check_margin
    from poc_pharma.shared.quota_gate import doc_cover, doc_gate
    _cover = doc_cover("报价", [cref, customer_id, customer["customer_name"]],
                       [(pid, res[0]["product_name"], qty)
                        for pid, res, qty in zip(product_ids, resolved, quantities) if res is not None])
    _qgate = await doc_gate("deal_amount", total, doc_label="报价单", customer_id=customer_id,
                            customer_name=str(customer["customer_name"]),
                            names=[str(i["product_name"]) for i in items], margin_hit=bool(check_margin(margin_lines)),
                            cover=_cover)
    if _qgate is not None:
        return _qgate
    from poc_pharma.shared import temp_exceptions as _tex
    _temp_note = _tex.turn_note()   # 这一单用到了本对话的临时口径（P11＝B：不印在单据上·只进内部说明与留痕）

    # 3. 构造报价单数据（#30：有效期=30 天 与 单内最早活动结束日 取短）
    _valid_until = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
    _validity_note = ""
    if promo_ends and min(promo_ends) < _valid_until:
        _valid_until = min(promo_ends)
        _validity_note = _t("validity", lang, d=_valid_until)
    quotation_data = {
        "company_name": company_name,
        "customer_name": customer["customer_name"],
        "customer_tier": customer.get("tier") or "新客户",
        "items": items,
        "total_amount": total,
        "valid_until": _valid_until,
        "sales_person": sales_person,
    }
    tax = money.tax_lines(total)          # C5：税率 0 → 不加 tax 键=文档一字不变
    if tax["tax_rate"] > 0:
        quotation_data["tax"] = tax
    if lang != "zh":                      # E3：英 / 马模板（中文不加这个键＝生成器走原来那段）
        quotation_data["lang"] = lang
    if disc:                              # E7：没折扣不加这个键＝生成器合计处与改前逐字节一样
        quotation_data["special_discount"] = {k: disc[k] for k in ("pct", "original_total", "discount_amount", "total")}

    # 4. 输出路径（E3：文件名不再带内部客户编号·中文也去掉；英「Quotation_」马「Sebut_Harga_」）
    output_dir = output_dir or _writable_output_dir()   # 不可写自动回落 /tmp
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_name = doc_lang.safe_name(customer["customer_name"])
    output_path = output_dir / f"{doc_lang.file_prefix('quotation', lang)}_{safe_name}_{timestamp}.pdf"

    # 5. 调生成器（同步函数，用 to_thread 包装）
    await asyncio.to_thread(generate_quotation_pdf, quotation_data, output_path)

    # 方案B：报价成功后自动记台账（失败不影响报价本身）
    try:
        from poc_pharma.agents.sales.capabilities.quotation_to_bitable import (
            record_quotation_to_bitable,
        )
        _dkw: dict[str, Any] = ({"discount_pct": disc["pct"], "approval_ticket": disc.get("ticket")} if disc else {})
        await record_quotation_to_bitable(
            customer_name=customer["customer_name"],
            total_amount=total,
            items_count=len(items),
            pdf_path=str(output_path),
            **_dkw,   # E7：本单特批折扣与审批单号（没折扣 = 调用与改前一字不差）
        )
    except Exception as e:  # noqa: BLE001 - 台账是附加功能，失败仅告警
        print(f"[报价台账] 记录失败（不影响报价）: {e}")
    from poc_pharma.feishu.ledger_links import ledger_link
    result: dict[str, Any] = {
        "pdf_path": str(output_path),
        "total_amount": total,
        "total_display": money.fmt(total),   # 带符号的合计（同事照抄这个·不再自己猜货币）
        "currency": money.currency(),
        "items_count": len(items),
        "customer_name": customer["customer_name"],
        "ledger_link": ledger_link("报价表"),
    }
    if is_new_customer:
        result["is_new_customer"] = True
        result["new_customer_note"] = _t("new_customer", lang)
    else:   # 中央英文录制实测：结果里没写是不是老客户，同事会自己猜（猜成 VIP / 猜成「还没建档、请 Iris 建档」）→ 写明
        result["customer_on_file"] = True
        result["customer_tier"] = str(customer.get("tier") or "")
    result["valid_until"] = _valid_until
    if _validity_note:
        result["validity_note"] = _validity_note
    if disc:              # E7：本单特批折扣（给同事据实转述：原价合计 / 折扣 / 折后合计·审批单号；单据上不印单号）
        result["special_discount"] = {k: disc[k] for k in ("pct", "original_total", "discount_amount", "total", "ticket")}
        result["special_discount_note"] = _sd.applied_note(disc["pct"], disc, lang, ticket=disc.get("ticket"),
                                                          how=str(disc.get("how") or ""))
        if disc.get("how") == "approved":   # 这次批准用掉（一张审批单只出一张折扣单·同一单号不再出第二张）
            from poc_pharma.shared.kb_tool import current_chat_id as _cc
            await _sd.mark_used(_cc.get() or "", int(disc.get("ticket") or 0))
    if margin_warnings:   # 老板发起：照出单，但把低毛利行列出来（底价只给老板）
        result["margin_warnings"] = margin_warnings
    if _temp_note:        # 按临时口径出的单：只给同事一句内部说明 + 留一条痕（单据与回复里不出现）
        result["internal_note"] = _tex.internal_note()
        _tex.log_output("quotation", output_path.name)
    if line_notes:        # C4：协议起订量不足等行级说明（英马换成对应说法·中文原样）
        result["notes"] = [doc_lang.line_note(n, lang) for n in line_notes]
    if tax["tax_rate"] > 0:   # C5
        result["tax"] = tax
    if off_shelf:
        result["off_shelf_excluded"] = off_shelf
        result["off_shelf_note"] = _t("off_shelf", lang) + doc_lang.join_names(off_shelf, lang)
    # C11-4：业务视图记一笔（金额只在不涉及受管制品时带·丢后台）
    from poc_pharma.shared import omni_events
    omni_events.document_nowait("quotation", customer_id=str(customer_id or ""),
                                customer_name=str(customer["customer_name"]), total=total,
                                items=[str(i["product_name"]) for i in items] + rx_excluded, excluded=len(rx_excluded),
                                valid_until=_valid_until, is_new=is_new_customer)
    if rx_excluded:
        # 交给 LLM 据实告知：这些处方药未列入报价单，需资质核验后人工报价
        result["is_prescription"] = True
        result["rx_excluded"] = rx_excluded
        result["compliance_note"] = _t("rx", lang) + doc_lang.join_names(rx_excluded, lang)
    return result
