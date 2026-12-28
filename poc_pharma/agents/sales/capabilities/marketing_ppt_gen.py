"""能力 6: 营销 PPT 生成"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any

from pptx import Presentation

from poc_pharma.db.db_client import fetch_product_by_id
from poc_pharma.jinnang.product_knowledge import _DOC_PLACEHOLDER, knowledge_for_doc
from poc_pharma.shared.output_files import writable_output_dir as _writable_output_dir

DEFAULT_THEME = "产品推广"
# ── 英文 / 马来语版：对外文件，按本轮原话语种（doc_lang）出。
# 不替企业编（中文同改）：原来「关于我们」写死「10+ 年行业经验 / 300+ 产品线 / 200+ 客户」、结尾写死「联系电话:
# 4000-000-000」——都不是企业的真数据却印在发给客户的 PPT 上。现在三种语言同一口径：「关于我们」= 企业名 + 公司简介待企
# 业核实（不写任何数字）；结尾只写企业名（系统里没有真实热线 → 不印电话）。
_ZH_PROFILE = "公司简介：—（待企业核实）"
_M_TEXT: dict[str, dict[str, str]] = {
    "en": {"theme": "Product Promotion", "for": "Prepared for {c}", "about": "About Us",
           "profile": "Company profile — to be confirmed by the company",
           "cat": "Category", "spec": "Spec", "selling": "Highlights", "use": "Suitable for",
           "end": "We look forward to working with you"},
    "ms": {"theme": "Promosi Produk", "for": "Disediakan untuk {c}", "about": "Tentang Kami",
           "profile": "Profil syarikat — akan disahkan oleh syarikat",
           "cat": "Kategori", "spec": "Spesifikasi", "selling": "Kelebihan", "use": "Sesuai untuk",
           "end": "Kami menantikan kerjasama dengan anda"},
}


def _build_latin(lang: str, theme: str, customer: dict[str, Any], products: list[dict[str, Any]], company: str,
                 output_dir: Path) -> Path:
    """英 / 马营销演示稿：页数与中文版一样（封面 / 关于我们 / 每个产品一页·最多 7 个 / 结尾）；拉丁字体 + 东亚字体，
    按占位框估字号防溢出（generators/pptx_text）。卖点 / 适用说明仍只取核实资料（资料原文不翻译·占位换语种）。"""
    from poc_pharma.generators.pptx_text import BODY_SIZES, TITLE_SIZES, put
    from poc_pharma.shared import doc_lang
    tx = _M_TEXT[lang]
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[0])
    put(slide.shapes.title, tx["theme"] if theme.strip() in ("", DEFAULT_THEME) else theme, TITLE_SIZES)
    if len(slide.placeholders) > 1:
        put(slide.placeholders[1], tx["for"].format(c=customer["customer_name"]), BODY_SIZES)
    layout = prs.slide_layouts[1]
    slide = prs.slides.add_slide(layout)
    put(slide.shapes.title, tx["about"], TITLE_SIZES)
    if len(slide.placeholders) > 1:
        put(slide.placeholders[1], f"{company}\n{tx['profile']}", BODY_SIZES, body=True)
    for p in products[:7]:
        kb = knowledge_for_doc(p.get("generic_name") or p["product_name"], external=True)
        slide = prs.slides.add_slide(layout)
        put(slide.shapes.title, str(p["product_name"]), TITLE_SIZES)
        if len(slide.placeholders) > 1:
            body = (f"{doc_lang.kb_fixed(kb['disclaimer'], lang)}{tx['cat']}: {p['category']}\n"
                    f"{tx['spec']}: {p.get('spec') or doc_lang.kb_fixed(_DOC_PLACEHOLDER, lang)}\n"
                    f"{tx['selling']}: {doc_lang.kb_fixed(kb['selling'], lang)}\n"
                    f"{tx['use']}: {doc_lang.kb_fixed(kb['indication'], lang)}")
            put(slide.placeholders[1], body, BODY_SIZES, body=True)
    slide = prs.slides.add_slide(layout)
    put(slide.shapes.title, tx["end"], TITLE_SIZES)
    if len(slide.placeholders) > 1:
        put(slide.placeholders[1], company, BODY_SIZES, body=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    # 文件名不带内部客户编号（与 E3 报价单 / 合同同一口径）
    out = output_dir / f"{doc_lang.file_prefix('marketing', lang)}_{doc_lang.safe_name(customer['customer_name'])}_{stamp}.pptx"
    prs.save(str(out))
    return out


async def generate_marketing_ppt(
    customer_id: str,
    product_ids: list[str],
    theme: str = "产品推广",
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """生成营销 PPT（10 页）

    Args:
        customer_id: 客户 ID
        product_ids: 产品 ID 列表
        theme: PPT 主题
        output_dir: 输出目录

    Returns:
        {"pptx_path": str, "pages": int}
    """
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
            products.append(p)

    from poc_pharma.shared import doc_lang
    from poc_pharma.shared.company_identity import company_display_name
    lang = await doc_lang.resolve()   # E8-4：本轮原话语种（判不出 → 界面语言 → 上一句 → 中文）
    company = await company_display_name(lang=lang)   # 「关于我们」与结尾只写企业名（不编企业数据）

    # 同步生成 PPT
    def _generate() -> Path:
        prs = Presentation()

        # 封面
        title_layout = prs.slide_layouts[0]
        slide = prs.slides.add_slide(title_layout)
        slide.shapes.title.text = theme
        if len(slide.placeholders) > 1:
            slide.placeholders[1].text = f"为 {customer['customer_name']} 定制"

        # 公司介绍
        layout = prs.slide_layouts[1]
        slide = prs.slides.add_slide(layout)
        slide.shapes.title.text = "关于我们"
        if len(slide.placeholders) > 1:
            slide.placeholders[1].text = f"{company}\n{_ZH_PROFILE}"   # E8 修：原来写死编造的年限 / 产品线 / 客户数

        # 产品介绍（每个产品 1 页）
        # 防编造：卖点/适用说明 只从核实知识库取（按通用名，external 门控受管制品类）；
        # 查无→占位"—（待企业核实）"，绝不现编。规格读真实字段 spec。
        for p in products[:7]:  # 最多 7 个产品
            kb = knowledge_for_doc(p.get("generic_name") or p["product_name"], external=True)
            slide = prs.slides.add_slide(layout)
            slide.shapes.title.text = p["product_name"]
            if len(slide.placeholders) > 1:
                slide.placeholders[1].text = (
                    f"{kb['disclaimer']}类别: {p['category']}\n"
                    f"规格: {p.get('spec') or _DOC_PLACEHOLDER}\n"
                    f"卖点: {kb['selling']}\n"
                    f"适用说明: {kb['indication']}"
                )

        # 结尾
        slide = prs.slides.add_slide(layout)
        slide.shapes.title.text = "期待与您合作"
        if len(slide.placeholders) > 1:
            slide.placeholders[1].text = company   # E8 修：原来写死假热线 4000-000-000（系统里没有真实热线就不印）

        # 输出
        nonlocal output_dir
        output_dir = output_dir or _writable_output_dir()   # 不可写自动回落 /tmp
        output_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        safe_name = customer["customer_name"].replace("/", "_").replace(" ", "")
        # E8 修：文件名不带内部客户编号（原来 营销方案_<客户>_<客户编号>_<时间>·内部编号不念给用户）
        output_path = output_dir / f"营销方案_{safe_name}_{timestamp}.pptx"
        prs.save(str(output_path))
        return output_path

    if lang != "zh":
        output_path = await asyncio.to_thread(_build_latin, lang, theme, customer, products, company,
                                              output_dir or _writable_output_dir())
    else:
        output_path = await asyncio.to_thread(_generate)

    # 方案B：营销PPT成功后自动记台账（失败不影响主体）
    try:
        from poc_pharma.agents.sales.capabilities.marketing_ppt_to_bitable import (
            record_marketing_ppt_to_bitable,
        )
        await record_marketing_ppt_to_bitable(
            customer_name=customer["customer_name"],
            theme=theme,
            products_count=len(products),
            pptx_path=str(output_path),
        )
    except Exception as e:  # noqa: BLE001 - 台账是附加功能，失败仅告警
        print(f"[营销PPT台账] 记录失败（不影响主体）: {e}")
    from poc_pharma.feishu.ledger_links import ledger_link
    return {
        "pptx_path": str(output_path),
        "pages": len(products) + 3,
        "customer_name": customer["customer_name"],
        "ledger_link": ledger_link("营销PPT台账"),
    }
