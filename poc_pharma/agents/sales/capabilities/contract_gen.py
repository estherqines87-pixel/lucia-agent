"""能力 7: 销售合同生成"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any

from poc_pharma.agents.sales.capabilities.line_pricing import resolve_line
from poc_pharma.agents.sales.capabilities.price_lookup import lookup_price
from poc_pharma.db.db_client import fetch_product_by_id
from poc_pharma.generators.contract_drafter import generate_contract_docx
from poc_pharma.shared import doc_lang, money
from poc_pharma.shared.company_identity import company_display_name
from poc_pharma.shared.output_files import writable_output_dir as _writable_output_dir

# 工具结果里给同事看的固定说明按本轮原话语种（中文那一句与改前逐字一样）
_T: dict[str, dict[str, str]] = {
    "off_shelf": {"zh": "以下产品已下架，未列入合同：",
                  "en": "The following products are discontinued and were not included in the contract: ",
                  "ms": "Produk berikut telah dihentikan dan tidak dimasukkan dalam kontrak: "},
    "rx": {"zh": "以下为受管制/敏感或暂无价格的产品，未列入合同价格，需先核验相应资质后由人工处理：",
           "en": "The following are regulated/sensitive products or products without a price, and were not priced in "
                 "the contract; after the relevant licences are verified, they must be handled manually: ",
           "ms": "Produk berikut ialah kategori terkawal/sensitif atau belum ada harga, dan tidak diletakkan harga dalam "
                 "kontrak; selepas lesen berkaitan disahkan, ia perlu diuruskan secara manual: "},
}

SERIAL_KIND = "contract_no"   # biz_docs 的 kind：一条 = 发出去的一个合同编号（ref = 日期）


async def next_contract_no() -> str:
    """合同编号：`CONTRACT-<日期>-<当天第几份>`，如 CONTRACT-20261124-001——不再带内部客户编号（原来 CONTRACT-<客户编号>-<日期
    >：客户看得到内部编号、同一客户同一天两份撞号）；中英马同一种。流水号按「本次调用所属企业 × 本地日期」由
    biz_store.next_serial 在库里发（咨询锁 + 同一事务·两份同时出不撞号·不加迁移）。库不可用 → 时分秒 + 两位随机数（
    CONTRACT-20261124-15301247·位数不同、与流水号分得开），绝不让合同出不来。"""
    import secrets

    from poc_pharma.db.db_client import _resolve_eid
    from poc_pharma.shared import biz_store
    from poc_pharma.shared.clock import now_local
    now = now_local()
    day = now.strftime("%Y%m%d")
    try:
        eid = await _resolve_eid(None)   # 与读客户 / 产品 / 价格同一个归属判定（多租户认不出 = None 桶·不碰别家的号）
        n = await biz_store.store().next_serial(SERIAL_KIND, eid, day)
        return f"CONTRACT-{day}-{n:03d}"
    except Exception:  # noqa: BLE001 - 发号失败绝不拦合同
        return f"CONTRACT-{day}-{now.strftime('%H%M%S')}{secrets.randbelow(100):02d}"


async def generate_contract(
    customer_id: str,
    product_ids: list[str],
    quantities: list[int],
    validity_months: int = 12,
    company_name: str = "",
    sales_person: str = "Aria",
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """生成销售合同初稿"""
    company_name = (company_name or "").strip() or await company_display_name()
    lang = await doc_lang.resolve()   # E3：本轮原话语种（判不出 = zh = 与改前一样）
    # 工具描述承诺「客户 ID 或客户名」——接统一解析（名字唯一命中挂回；歧义/查无给人话原因让 AI 追问，绝不让老板被反复要 ID）。
    from poc_pharma.db.db_client import resolve_customer_ref
    cref = customer_id   # 解析前的说法（老板本人批过的原话单里写的可能就是它·额度闸覆盖判定用）
    customer, _why = await resolve_customer_ref(customer_id)
    if not customer:
        return {"error": _why}
    customer_id = str(customer.get("customer_id") or customer_id)

    products = []
    total = 0.0
    rx_excluded: list[str] = []  # 处方药价格红线 + 鲁棒性：无价/处方药不进合同（不崩、不泄价），单列交人工资质核验
    off_shelf: list[str] = []    # 下架品（价格模型）：不进合同、注一行；普通业务跳过与价格红线无关
    line_notes: list[str] = []   # C4 协议起订量不足等行级说明（给 AI 据实告知）
    margin_lines: list[dict[str, Any]] = []   # B5 毛利闸：非管制品的 成交价 vs 出厂价（Rx 品已 None 价·进不来）
    asked: list[tuple[Any, Any, Any]] = []   # (编号, 品名, 数量)：额度闸覆盖判定用
    for pid, qty in zip(product_ids, quantities):
        p = await fetch_product_by_id(pid)
        if not p:
            continue
        asked.append((pid, p["product_name"], qty))
        price_info = await lookup_price(pid, customer_id)
        unit_price = price_info.get("applicable_price")
        if price_info.get("off_shelf"):   # 下架：跳过并单列（价格红线判定在 lookup 内先行）
            off_shelf.append(str(p["product_name"]))
            continue
        # 处方药(applicable_price=None)/无价产品(error,无该key)→跳过，避免 None*qty / KeyError 崩溃
        if unit_price is None or price_info.get("is_prescription"):
            rx_excluded.append(str(p["product_name"]))
            continue
        # 价格补充 组：协议起订量(C4) → 阶梯价(C1) → 计价单位(C6)，价格红线判定已在上面完成
        line = await resolve_line(p, price_info, qty, customer_id)
        if line["unit_price"] is None:
            rx_excluded.append(str(p["product_name"]))
            continue
        unit_price = line["unit_price"]
        line_notes.extend(line["notes"])
        line_total = unit_price * qty
        margin_lines.append({"name": p["product_name"], "unit_price": unit_price,
                             "factory": price_info.get("factory_price")})
        products.append({
            "name": p["product_name"],
            "spec": p.get("spec", ""),
            "qty": qty,
            "unit_price": unit_price,
            "total": line_total,
            "unit": line["unit"],
            "tier_note": line["tier_note"],
        })
        total += line_total

    # 毛利审批闸（B5·#9）：低于出厂价/毛利率低于下限 → 非老板不出合同、建审批单；老板照出带警告
    from poc_pharma.shared.margin_gate import margin_gate
    _gate, margin_warnings = await margin_gate(
        margin_lines, doc_label="合同", customer_id=customer_id,
        customer_name=str(customer["customer_name"]))
    if _gate is not None:
        return _gate
    # 单笔成交额度闸（组织架构）：毛利闸之后、出文件之前；没设额度 = 原样出合同：毛利闸这次因为老板本人批过才放行 →
    # margin_hit，额度闸认老板的批准不再另起额度单
    from poc_pharma.shared.margin_gate import check_margin
    from poc_pharma.shared.quota_gate import doc_cover, doc_gate
    _qgate = await doc_gate("deal_amount", total, doc_label="合同", customer_id=customer_id,
                            customer_name=str(customer["customer_name"]),
                            names=[str(i["name"]) for i in products], margin_hit=bool(check_margin(margin_lines)),
                            cover=doc_cover("合同", [cref, customer_id, customer["customer_name"]], asked))
    if _qgate is not None:
        return _qgate
    from poc_pharma.shared import temp_exceptions as _tex
    _temp_note = _tex.turn_note()   # 用到了本对话的临时口径（P11＝B：不印在合同上·只进内部说明与留痕）

    contract_data = {
        "contract_no": await next_contract_no(),   # E8-3：流水号（在两道闸之后才发号·被闸拦下不占号）
        "party_a": customer["customer_name"],
        "party_b": company_name,
        "products": products,
        "total_amount": total,
        "validity_months": validity_months,
        "sales_person": sales_person,
    }
    tax = money.tax_lines(total)          # C5：税率 0 → 不加 tax 键=文档一字不变
    if tax["tax_rate"] > 0:
        contract_data["tax"] = tax
    if lang != "zh":                      # E3：英 / 马模板（中文不加这个键＝生成器走原来那段）
        contract_data["lang"] = lang

    # E3：文件名不再带内部客户编号（中文也去掉）；英「Sales_Contract_」马「Kontrak_Jualan_」
    output_dir = output_dir or _writable_output_dir()   # 不可写自动回落 /tmp
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_name = doc_lang.safe_name(customer["customer_name"])
    output_path = output_dir / f"{doc_lang.file_prefix('contract', lang)}_{safe_name}_{timestamp}.docx"

    await asyncio.to_thread(generate_contract_docx, contract_data, output_path)

    # 方案B：合同成功后自动记台账（失败不影响合同本身）
    try:
        from poc_pharma.agents.sales.capabilities.contract_to_bitable import (
            record_contract_to_bitable,
        )
        await record_contract_to_bitable(
            customer_name=customer["customer_name"],
            total_amount=total,
            items_count=len(products),
            docx_path=str(output_path),
        )
    except Exception as e:  # noqa: BLE001 - 台账是附加功能，失败仅告警
        print(f"[合同台账] 记录失败（不影响合同）: {e}")
    from poc_pharma.feishu.ledger_links import ledger_link
    result: dict[str, Any] = {
        "contract_path": str(output_path),
        "contract_no": contract_data["contract_no"],
        "total_amount": total,
        "items_count": len(products),
        "ledger_link": ledger_link("合同台账"),
    }
    if margin_warnings:   # 老板发起：照出合同，但把低毛利行列出来（底价只给老板）
        result["margin_warnings"] = margin_warnings
    if _temp_note:        # 按临时口径出的合同：只给同事一句内部说明 + 留一条痕（合同与回复里不出现）
        result["internal_note"] = _tex.internal_note()
        _tex.log_output("contract", output_path.name)
    if line_notes:        # C4：协议起订量不足等行级说明（英马换成对应说法·中文原样）
        result["notes"] = [doc_lang.line_note(n, lang) for n in line_notes]
    if tax["tax_rate"] > 0:   # C5
        result["tax"] = tax
    if off_shelf:
        result["off_shelf_excluded"] = off_shelf
        result["off_shelf_note"] = doc_lang.pick(_T["off_shelf"], lang) + doc_lang.join_names(off_shelf, lang)
    # C11-4：业务视图记一笔（金额只在不涉及受管制品时带·丢后台）
    from poc_pharma.shared import omni_events
    omni_events.document_nowait("contract", customer_id=str(customer_id or ""),
                                customer_name=str(customer["customer_name"]), total=total,
                                items=[str(i["name"]) for i in products] + rx_excluded, excluded=len(rx_excluded),
                                ref=str(contract_data["contract_no"]))
    if rx_excluded:
        # 据实告知：处方药/无价产品未列入合同，需资质核验后人工处理
        result["is_prescription"] = True
        result["rx_excluded"] = rx_excluded
        result["compliance_note"] = doc_lang.pick(_T["rx"], lang) + doc_lang.join_names(rx_excluded, lang)
    return result
