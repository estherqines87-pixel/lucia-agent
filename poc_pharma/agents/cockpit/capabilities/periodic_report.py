"""能力 1: 周/月/季报自动生成（调 pptx_report）

Phase 3
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from pathlib import Path
from typing import Any

from pptx import Presentation

from poc_pharma.db.db_client import get_connection
from poc_pharma.shared.company_identity import company_display_name
from poc_pharma.shared.output_files import writable_output_dir as _writable_output_dir

# ── 英文 / 马来语版：内部报告，在英 / 马对话里让 Atlas 出周报时按本轮原话语种（doc_lang）；
# 定时任务（周一 08:00 推群）没有原话 = 中文＝下面原来那段（逐字节不变）。数据（品类名等）原样。
_PERIOD_I18N: dict[str, dict[str, str]] = {
    "weekly": {"en": "Weekly", "ms": "Mingguan"}, "monthly": {"en": "Monthly", "ms": "Bulanan"},
    "quarterly": {"en": "Quarterly", "ms": "Suku Tahunan"},
}
_R_TEXT: dict[str, dict[str, str]] = {
    "en": {"title": "{p} Business Report", "kpi": "Key KPIs", "customers": "Total customers: {n}",
           "vip": "VIP customers: {n} ({r})", "products": "Total products: {n}", "agreements": "VIP agreed prices: {n}",
           "cats": "Product categories", "advice": "Recommendations",
           "a1": "{i}. VIP customers make up {r}; consider upgrading regular customers",
           "a2": "{i}. Main categories: {c}; consider stronger bundle marketing",
           "a3": "{i}. There are {n} VIP agreed prices; review and renew them regularly"},
    "ms": {"title": "Laporan Perniagaan {p}", "kpi": "KPI Utama", "customers": "Jumlah pelanggan: {n}",
           "vip": "Pelanggan VIP: {n} ({r})", "products": "Jumlah produk: {n}", "agreements": "Harga perjanjian VIP: {n}",
           "cats": "Taburan kategori produk", "advice": "Cadangan",
           "a1": "{i}. Pelanggan VIP merangkumi {r}; pertimbangkan untuk menaik taraf pelanggan biasa",
           "a2": "{i}. Kategori utama: {c}; pertimbangkan pemasaran pakej yang lebih kukuh",
           "a3": "{i}. Terdapat {n} harga perjanjian VIP; semak dan perbaharui secara berkala"},
}


def _build_latin(lang: str, period: str, company_name: str, kpis: dict[str, Any], categories: dict[Any, Any],
                 output_path: Path) -> Path:
    """英 / 马周期报告：与中文版同样四页（封面 / 核心 KPI / 品类分布 / 经营建议）；拉丁字体 + 估字号防溢出。"""
    from poc_pharma.generators.pptx_text import BODY_SIZES, TITLE_SIZES, put
    tx = _R_TEXT[lang]
    p = _PERIOD_I18N.get(period, {}).get(lang) or period.upper()
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[0])
    put(slide.shapes.title, tx["title"].format(p=p), TITLE_SIZES)
    if len(slide.placeholders) > 1:
        put(slide.placeholders[1], f"{company_name}\n{datetime.now().strftime('%Y-%m-%d')}", BODY_SIZES)
    layout = prs.slide_layouts[1]
    slide = prs.slides.add_slide(layout)
    put(slide.shapes.title, tx["kpi"], TITLE_SIZES)
    if len(slide.placeholders) > 1:
        put(slide.placeholders[1], "\n".join([
            tx["customers"].format(n=kpis["total_customers"]),
            tx["vip"].format(n=kpis["vip_count"], r=kpis["vip_ratio"]),
            tx["products"].format(n=kpis["total_products"]),
            tx["agreements"].format(n=kpis["agreements"])]), BODY_SIZES, body=True)
    slide = prs.slides.add_slide(layout)
    put(slide.shapes.title, tx["cats"], TITLE_SIZES)
    if len(slide.placeholders) > 1:
        put(slide.placeholders[1], "\n".join(f"{k}: {v}" for k, v in categories.items()), BODY_SIZES, body=True)
    slide = prs.slides.add_slide(layout)
    put(slide.shapes.title, tx["advice"], TITLE_SIZES)
    if len(slide.placeholders) > 1:
        top = list(categories.items())[:2]
        advice = [tx["a1"].format(i=1, r=kpis["vip_ratio"])]
        if top:
            advice.append(tx["a2"].format(i=2, c=", ".join(f"{k} ({v})" for k, v in top)))
        advice.append(tx["a3"].format(i=len(advice) + 1, n=kpis["agreements"]))
        put(slide.placeholders[1], "\n".join(advice), BODY_SIZES, body=True)
    prs.save(str(output_path))
    return output_path


async def generate_periodic_report(
    period: str = "monthly",
    output_dir: Path | None = None,
    company_name: str = "",
) -> dict[str, Any]:
    """生成周期性经营报告（PPT）

    Args:
        period: weekly / monthly / quarterly
        output_dir: 输出目录
        company_name: 企业名

    Returns:
        {"pptx_path": str, "kpis": dict, "period": str}
    """
    company_name = (company_name or "").strip() or await company_display_name()
    # F3 多租户隔离（补漏）：原来全表无过滤——中央多租户栈上周报会把所有企业的客户/产品/协议聚成一份。单租户 tenant_and 恒空
    # =零改动；解析不出→空（宁空不串）。
    from poc_pharma.shared import operator_context, tenant
    _eid = await tenant.current_eid(operator=operator_context.get_operator() or None)

    def _t() -> tuple[str, list[Any]]:
        p: list[Any] = []
        return tenant.tenant_and(_eid, p), p

    # 1. 收集 KPI 数据
    async with get_connection() as conn:
        f, p = _t()
        total_customers = await conn.fetchval(f"SELECT COUNT(*) FROM customers WHERE TRUE{f}", *p)
        f, p = _t()
        total_products = await conn.fetchval(f"SELECT COUNT(*) FROM products WHERE TRUE{f}", *p)
        f, p = _t()
        vip_count = await conn.fetchval(
            f"SELECT COUNT(*) FROM customers WHERE is_vip = TRUE{f}", *p)
        f, p = _t()
        agreements = await conn.fetchval(
            f"SELECT COUNT(*) FROM customer_agreements WHERE TRUE{f}", *p)

        # 产品类别分布
        f, p = _t()
        category_rows = await conn.fetch(
            f"SELECT category, COUNT(*) cnt FROM products WHERE TRUE{f} "
            "GROUP BY category ORDER BY cnt DESC", *p
        )
        categories = {r["category"]: r["cnt"] for r in category_rows}

    kpis = {
        "total_customers": total_customers,
        "total_products": total_products,
        "vip_count": vip_count,
        # 空租户/空库 0 客户时除零会让整份周报文件难产——0 客户如实显 0%
        "vip_ratio": f"{vip_count / total_customers * 100:.1f}%" if total_customers else "0%",
        "agreements": agreements,
        "categories": categories,
    }

    # 2. 生成 PPT
    def _generate() -> Path:
        prs = Presentation()

        # 封面
        title_layout = prs.slide_layouts[0]
        slide = prs.slides.add_slide(title_layout)
        slide.shapes.title.text = f"{period.upper()} 经营报告"
        if len(slide.placeholders) > 1:
            slide.placeholders[1].text = f"{company_name}\n{datetime.now().strftime('%Y-%m-%d')}"

        # KPI 概览
        layout = prs.slide_layouts[1]
        slide = prs.slides.add_slide(layout)
        slide.shapes.title.text = "核心 KPI"
        if len(slide.placeholders) > 1:
            slide.placeholders[1].text = (
                f"总客户数: {total_customers}\n"
                f"VIP 客户: {vip_count} ({kpis['vip_ratio']})\n"
                f"产品总数: {total_products}\n"
                f"VIP 协议价数: {agreements}"
            )

        # 产品类别
        slide = prs.slides.add_slide(layout)
        slide.shapes.title.text = "产品类别分布"
        if len(slide.placeholders) > 1:
            cat_text = "\n".join([f"{k}: {v} 个" for k, v in categories.items()])
            slide.placeholders[1].text = cat_text

        # 经营建议
        slide = prs.slides.add_slide(layout)
        slide.shapes.title.text = "经营建议"
        if len(slide.placeholders) > 1:
            top_cats = list(categories.items())[:2]
            advice = [f"1. VIP 客户占比 {kpis['vip_ratio']}，可推进普通客户升级"]
            if top_cats:
                advice.append("2. 主力品类：" + "、".join(f"{k}（{v} 个）" for k, v in top_cats)
                              + "，可加强组合营销")
            advice.append(f"{len(advice)+1}. 已有 {agreements} 份 VIP 协议价，建议定期复核与续签")
            slide.placeholders[1].text = "\n".join(advice)

        # 输出
        nonlocal output_dir
        output_dir = output_dir or _writable_output_dir()   # 不可写自动回落 /tmp
        output_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_path = output_dir / f"report_{period}_{timestamp}.pptx"
        prs.save(str(output_path))
        return output_path

    from poc_pharma.shared import doc_lang
    lang = await doc_lang.resolve()   # E8-4：英 / 马对话里出的周报按语种（定时任务没有原话 = zh = 原来那段）
    if lang != "zh":
        out_dir = output_dir or _writable_output_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        output_path = out_dir / f"report_{period}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pptx"
        output_path = await asyncio.to_thread(_build_latin, lang, period, company_name, kpis, categories, output_path)
    else:
        output_path = await asyncio.to_thread(_generate)

    # 方案B：周期报告成功后自动记台账（失败不影响主体）
    try:
        from poc_pharma.agents.cockpit.capabilities.periodic_report_to_bitable import (
            record_periodic_report_to_bitable,
        )
        await record_periodic_report_to_bitable(
            period=period,
            kpis=kpis,
            company_name=company_name,
            pptx_path=str(output_path),
        )
    except Exception as e:  # noqa: BLE001 - 台账是附加功能，失败仅告警
        print(f"[经营报告台账] 记录失败（不影响主体）: {e}")
    return {
        "pptx_path": str(output_path),
        "kpis": kpis,
        "period": period,
        "pages": 4,
    }
