"""能力 5: 产品组合方案（Word）"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any

from poc_pharma.db.db_client import fetch_product_by_id
from poc_pharma.generators.docx_proposal import generate_proposal_docx
from poc_pharma.jinnang.product_knowledge import _DOC_PLACEHOLDER, knowledge_for_doc
from poc_pharma.shared import doc_lang
from poc_pharma.shared.company_identity import company_display_name
from poc_pharma.shared.output_files import writable_output_dir as _writable_output_dir

# 英文 / 马来语提问 → 方案标题与「待企业核实」占位按语种（中文与改前逐字一样）
_TITLE = {"zh": "{scenario} - 产品组合方案", "en": "{scenario} - Product Bundle Proposal",
          "ms": "{scenario} - Cadangan Pelan Kombinasi Produk"}
_PLACEHOLDER_I18N = {"en": "— (to be confirmed by the company)", "ms": "— (akan disahkan oleh syarikat)"}


async def generate_combo_proposal(
    customer_id: str,
    product_ids: list[str],
    scenario: str,
    sales_person: str = "Aria",
    company_name: str = "",
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """生成产品组合方案 Word

    Args:
        customer_id: 客户 ID
        product_ids: 产品 ID 列表
        scenario: 场景描述（如 "心血管科室常用药组合"）
        sales_person: 销售员
        company_name: 企业名
        output_dir: 输出目录

    Returns:
        {"docx_path": str, "products_count": int}
    """
    company_name = (company_name or "").strip() or await company_display_name()
    lang = await doc_lang.resolve()   # E3：本轮原话语种（判不出 = zh = 与改前一样）
    # 1. 查客户 + 产品
    # 工具描述承诺「客户 ID 或客户名」——接统一解析（名字唯一命中挂回；歧义/查无给人话原因让 AI 追问，绝不让老板被反复要 ID）。
    from poc_pharma.db.db_client import resolve_customer_ref
    customer, _why = await resolve_customer_ref(customer_id)
    if not customer:
        return {"error": _why}
    customer_id = str(customer.get("customer_id") or customer_id)

    products = []
    for pid in product_ids:
        p = await fetch_product_by_id(pid)
        if p:
            # 防编造：适应症/卖点 只从核实知识库取(external 门控处方药)；查无→占位，绝不现编。规格读真实 spec。
            kb = knowledge_for_doc(p.get("generic_name") or p["product_name"], external=True)
            products.append({
                "name": p["product_name"],
                "spec": p.get("spec") or _DOC_PLACEHOLDER,
                "indication": kb["indication"],
                "advantage": kb["selling"],
                "category": p["category"],
            })

    # 2. 构造方案数据
    proposal_data = {
        "company_name": company_name,
        "customer_name": customer["customer_name"],
        "title": doc_lang.pick(_TITLE, lang).format(scenario=scenario),
        "scenario": scenario,
        "products": products,
        "sales_person": sales_person,
    }
    if lang != "zh":   # E3：英 / 马模板（中文不加这个键＝生成器走原来那段）；占位换成对应语种（知识库原文照旧）
        proposal_data["lang"] = lang
        for prod in products:
            for k in ("spec", "indication", "advantage"):
                if prod.get(k) == _DOC_PLACEHOLDER:
                    prod[k] = _PLACEHOLDER_I18N[lang]

    # 3. 输出（E3：文件名不再带内部客户编号·中文也去掉；英「Proposal_」马「Cadangan_」）
    output_dir = output_dir or _writable_output_dir()   # 不可写自动回落 /tmp
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_name = doc_lang.safe_name(customer["customer_name"])
    output_path = output_dir / f"{doc_lang.file_prefix('proposal', lang)}_{safe_name}_{timestamp}.docx"

    await asyncio.to_thread(generate_proposal_docx, proposal_data, output_path)

    # 方案B：组合方案成功后自动记台账（失败不影响主体）
    try:
        from poc_pharma.agents.sales.capabilities.combo_proposal_to_bitable import (
            record_combo_proposal_to_bitable,
        )
        await record_combo_proposal_to_bitable(
            customer_name=customer["customer_name"],
            scenario=scenario,
            products_count=len(products),
            docx_path=str(output_path),
        )
    except Exception as e:  # noqa: BLE001 - 台账是附加功能，失败仅告警
        print(f"[组合方案台账] 记录失败（不影响主体）: {e}")
    from poc_pharma.feishu.ledger_links import ledger_link
    return {
        "docx_path": str(output_path),
        "products_count": len(products),
        "customer_name": customer["customer_name"],
        "scenario": scenario,
        "ledger_link": ledger_link("组合方案台账"),
    }
