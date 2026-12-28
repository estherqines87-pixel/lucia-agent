"""答案溯源（防幻觉 增强版）：回复尾部自动标注数据来源。

口径：增强版防幻觉，但**不作为上线硬门槛、不追求完美**——关键安全仍由价格红线三层防线兜底。本模块是确定性增强：只要本轮
调用过「数据查询类」工具，就在回复末尾追加一行「📊 数据来源：xxx · 实时查询」，让老板知道数字从哪来（可信度+可排查性）。

纯追加静态安全文本（不含价格不含业务数字），在 filter_rx_price 之后执行=价格红线正交。
生成器类工具（报价/合同/PPT）不标——它们已有台账链接溯源。

E2（英文客户实测）：英文提问的回复结尾原来是「📊 数据来源：产品价格库 · 实时查询」——这一行与来源名都按本轮用户原话的语
种出中 / 英 / 马（shared/turn_lang·没登记 / 判不出 = 中文原样·逐字不变）。
"""

from __future__ import annotations

# 数据查询类工具 → 人话来源名（生成器类刻意不在表里）。中文那一列与原来逐字相同。
_SOURCE_NAMES_I18N: dict[str, dict[str, str]] = {
    "query_product": {"zh": "产品价格库", "en": "Product price list", "ms": "Senarai harga produk"},
    "analyze_inventory": {"zh": "库存数据", "en": "Inventory data", "ms": "Data inventori"},
    "analyze_sales": {"zh": "订单数据", "en": "Order data", "ms": "Data pesanan"},
    "analyze_customers": {"zh": "客户档案库", "en": "Customer records", "ms": "Rekod pelanggan"},
    "search_knowledge_base": {"zh": "企业知识库", "en": "Company knowledge base",
                              "ms": "Pangkalan pengetahuan syarikat"},
    "deep_research": {"zh": "深度研究·跨多篇综合", "en": "Deep research · combined from multiple sources",
                      "ms": "Penyelidikan mendalam · digabung daripada pelbagai sumber"},
}
# 向后兼容（旧调用 / 测试读中文表）
_SOURCE_NAMES: dict[str, str] = {k: v["zh"] for k, v in _SOURCE_NAMES_I18N.items()}

_PREFIX = "📊 数据来源："
_PREFIX_I18N = {"zh": _PREFIX, "en": "📊 Data source: ", "ms": "📊 Sumber data: "}
_SUFFIX_I18N = {"zh": " · 实时查询", "en": " · live lookup", "ms": " · semakan langsung"}
_JOIN_I18N = {"zh": "、", "en": ", ", "ms": ", "}


def _lang(lang: str | None) -> str:
    if lang in _PREFIX_I18N:
        return str(lang)
    try:
        from poc_pharma.shared.turn_lang import current
        lg = current()
        return lg if lg in _PREFIX_I18N else "zh"
    except Exception:  # noqa: BLE001
        return "zh"


def source_line(tool_names: list[str] | set[str], lang: str | None = None) -> str:
    """调过的数据查询类工具 → 溯源行；没调过 → 空串（不加噪声）。lang 不给 = 本轮语种（没登记 = 中文）。"""
    lg = _lang(lang)
    seen: list[str] = []
    for t in tool_names:
        names = _SOURCE_NAMES_I18N.get(str(t))
        name = (names.get(lg) or names["zh"]) if names else ""
        if name and name not in seen:
            seen.append(name)
    if not seen:
        return ""
    return f"{_PREFIX_I18N[lg]}{_JOIN_I18N[lg].join(seen)}{_SUFFIX_I18N[lg]}"


def append_provenance(reply: str, tool_names: list[str] | set[str], lang: str | None = None) -> str:
    """回复尾部追加溯源行。已有溯源行（任一语种）/空回复 → 原样返回（幂等，不重复标）。"""
    if not (reply or "").strip():
        return reply
    if any(p in reply for p in _PREFIX_I18N.values()):
        return reply
    line = source_line(tool_names, lang)
    if not line:
        return reply
    return reply.rstrip() + "\n\n" + line
