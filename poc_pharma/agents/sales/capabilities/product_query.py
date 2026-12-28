"""能力 1: 产品资料查询（接 PostgreSQL）"""
from __future__ import annotations

from typing import Any

from poc_pharma.db.db_client import (
    fetch_price_by_product,
    fetch_product_by_id,
    fetch_products_by_name,
)

# 处方药等管控品类：不直接给价格，必须先核验资质（合规红线）。收敛单一事实源（值逐字不变）：晨报/库存/KB 等消费方与查价
# 源头共用同一名单。
from poc_pharma.shared.rx_categories import (
    RX_CATEGORIES as _RX_CATEGORIES,  # noqa: F401 (兼容旧引用)
)
from poc_pharma.shared.rx_categories import sensitive_categories


def _extract_stem(product_name: str) -> str:
    """提取产品名主干：去掉末尾的 (优品)/(特惠)/(经典) 等括号修饰。
    例: "维生素C片 (优品)" -> "维生素C片"; "维C银翘片 (特惠)" -> "维C银翘片"。
    """
    import re as _re
    return _re.sub(r"\s*[\(（].*?[\)）]\s*$", "", product_name or "").strip()


def _group_stems(products: list) -> list:
    """统计查询结果里有几种不同的产品主干，按出现顺序去重返回。"""
    seen = []
    for p in products:
        stem = _extract_stem(p.get("product_name", ""))
        if stem and stem not in seen:
            seen.append(stem)
    return seen


# 去填充词列表：把用户原话里的"查/价格/多少钱"等动作词剥掉，留核心品名。
# 顺序与历史 Aria 入口预查一致（先长词后短词，避免"查询"被"查"截断）。
_FILLER_WORDS = (
    "查一下", "查询", "查", "的价格", "价格", "多少钱", "多少", "帮我", "报价", "看看", "请问",
)


def extract_product_term(text: str) -> str:
    """从用户原话提取核心品名（代码层，绕开 LLM 改写）。

    用于"入口产品名提取层"：在 Nova LLM 派工前，用原话判定是否需澄清。
    纯字符串处理，无 DB / 无 LLM。
    """
    q = (text or "").strip()
    for w in _FILLER_WORDS:
        q = q.replace(w, "")
    return q.strip()


# 反问文案的英文 / 马来语版（E2·与中文同一个意思；只放 term / 品名占位，不放任何价格）
_CLAR_I18N = {
    "en": {
        "head_term": "The \"{term}\" you're looking for matches **several different kinds of products**. "
                     "Which one do you mean?\n",
        "head": "Your search matches **several different kinds of products**. Which one do you mean? 👇\n",
        "tail": "\nReply with the number or the product name (e.g. \"1\" or just \"{first}\") and I'll quote it "
                "for you.\n\n— Aria, Sales Assistant",
    },
    "ms": {
        "head_term": "Carian \"{term}\" anda sepadan dengan **beberapa jenis produk yang berbeza**. "
                     "Yang mana satu anda maksudkan?\n",
        "head": "Carian anda sepadan dengan **beberapa jenis produk yang berbeza**. Yang mana satu anda maksudkan? 👇\n",
        "tail": "\nBalas dengan nombor atau nama produk (cth. \"1\" atau terus sebut \"{first}\"); saya akan "
                "berikan harganya.\n\n— Aria, Pembantu Jualan",
    },
}


def build_clarification(groups: list, term: str | None = None, lang: str | None = None) -> str:
    """命中多品类时的反问文案（代码直接拼，不靠 LLM 渲染）。

    合规不变式：只读 groups（产品主干名）与 term，**永不读取 products / price**，故该文案永远不含价格——处方药即便出现
    在 groups 里也只露品名（非价格信息，依规允许）。lang：不给 = 本轮用户原话的语种（shared/turn_lang·没登记 = 中文）；
    英文 / 马来语给对方语言的一版（落款同样按语种）。中文那一版逐字不变。
    """
    if lang is None:
        try:
            from poc_pharma.shared.turn_lang import current
            lang = current()
        except Exception:  # noqa: BLE001
            lang = "zh"
    if lang in _CLAR_I18N:
        t = _CLAR_I18N[lang]
        first_l = str(groups[0]) if groups else ""
        out = [t["head_term"].format(term=term) if term else t["head"]]
        out += [str(gi) + ". **" + str(gname) + "**" for gi, gname in enumerate(groups, 1)]
        out.append(t["tail"].format(first=first_l))
        return "\n".join(out)
    head = (
        "您要查的「" + str(term) + "」在库里命中了 **多类不同的产品**，请问您要的是哪一种？\n"
        if term
        else "您要查的关键词在库里命中了 **多类不同的产品**，请问您要的是哪一种？👇\n"
    )
    lines = [head]
    for gi, gname in enumerate(groups, 1):
        lines.append(str(gi) + ". **" + str(gname) + "**")
    first = str(groups[0]) if groups else ""
    lines.append(
        "\n回复序号或品名都行（如「1」或直接说\"" + first + "\"），我再为您报价。\n\n—— 销售助理 Aria"
    )
    return "\n".join(lines)


async def _attach_prices(products: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """给每个产品补上价格（4 级价），一次查全，省去模型二次调用查价工具。

    合规：处方药等管控品类不返回价格，改为资质核验提示，
    从数据源头阻止处方药报价（不依赖关键词或模型自觉）。
    """
    from poc_pharma.shared.rx_categories import refresh_extra
    await refresh_extra()   # Fix1：查价前刷企业叠加名单(读Redis·≤1ms)→价格红线可配零传播窗口
    enriched: list[dict[str, Any]] = []
    for p in products:
        pid = p.get("product_id")
        item = dict(p)
        # 处方药/管控品类：不给价格，给合规提示
        if str(p.get("category", "")) in sensitive_categories():
            item["price"] = None
            item["is_prescription"] = True
            item["compliance_note"] = (
                "受管制/敏感品类，依规不可向无资质渠道报价或销售；"
                "如客户为持证机构，需先核验相应经营/采购资质，"
                "核验通过后由人工走合规流程报价。请勿提供价格。"
            )
            enriched.append(item)
            continue
        # 下架（价格模型·在价格红线判定之后）：临时下架未到恢复日/停售 → 不给价、标注
        from poc_pharma.db.db_client import is_off_shelf
        if is_off_shelf(p):
            item["price"] = None
            item["off_shelf"] = True
            until = p.get("off_shelf_until")
            item["note"] = ("已停售" if str(p.get("status")) == "discontinued"
                            else f"已临时下架（{until} 起恢复）" if until else "已临时下架")
            enriched.append(item)
            continue
        # 计价单位（价格补充·在价格红线/下架分支之后）：「每盒」给 AI 报价时带上
        unit = str(p.get("unit") or "").strip()
        item["price_unit"] = f"每{unit}" if unit else ""
        # 非管控品类：正常补价格
        if pid:
            price = await fetch_price_by_product(str(pid))
            if price:
                item["price"] = {
                    "factory_price": price.get("factory_price"),
                    "wholesale_price": price.get("wholesale_price"),
                    "retail_price": price.get("retail_price"),
                    "vip_price": price.get("vip_price"),
                }
            else:
                item["price"] = None
        enriched.append(item)
    return enriched


async def query_product(
    product_name_or_id: str,
    limit: int = 20,
) -> dict[str, Any]:
    """查询产品资料（含价格，一次返回）

    支持:
    - 按 product_id 精确查询（如 "P00001"）
    - 按名称模糊查询（产品名关键字）

    受管制/敏感品类不返回价格，返回 compliance_note 提示。

    Returns:
        {
            "matched": int,
            "products": [{..., "price": {...} 或 None, "compliance_note": ...}],
            "query": str,
        }
    """
    # 精确查询（product_id 格式: P + 5 位数字）
    if product_name_or_id.startswith("P") and len(product_name_or_id) >= 4:
        p = await fetch_product_by_id(product_name_or_id)
        if p:
            products = await _attach_prices([p])
            return {
                "matched": 1,
                "products": products,
                "query": product_name_or_id,
            }
    # 模糊查询
    products = await fetch_products_by_name(product_name_or_id, limit=limit)
    products = await _attach_prices(products)
    stems = _group_stems(products)
    return {
        "matched": len(products),
        "products": products,
        "query": product_name_or_id,
        "needs_clarification": len(stems) >= 2,
        "product_groups": stems,
    }
