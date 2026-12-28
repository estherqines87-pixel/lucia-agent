"""能力 4: 推广话术生成（调知识库，不现编）

防 AI 瞎编产品信息（第10章）：话术里的 卖点/参数/适用/效果 只能来自企业核实的知识库；
查不到 → 直接安全占位，**绝不调 LLM 编医学内容**。命中 → 只把核实事实喂给 LLM 组织语言，
并随返回带上硬约束，让 agent 汇总层也不得新增医学声明。与价格价格红线正交（不碰价格）。
"""

from __future__ import annotations

from typing import Any

from poc_pharma.jinnang.product_knowledge import (
    _EXAMPLE_DISCLAIMER,
    _FACTS_CONSTRAINT,
    _UNVERIFIED_REPLY,
    get_product_knowledge,
    has_clinical,
    render_facts_block,
)
from poc_pharma.shared import brain_tiers as _bt
from poc_pharma.shared.claim_guard import soften_absolute_claims
from poc_pharma.shared.content_pack import text as content_text
from poc_pharma.shared.llm_client import AsyncAnthropic


async def generate_talk_track(
    customer_profile: dict[str, Any],
    product_name: str,
    style: str = "professional",
    anthropic_client: AsyncAnthropic | None = None,
    model: str = _bt.STD,
    external: bool = True,
) -> dict[str, Any]:
    """生成客户推广话术（基于核实知识库，杜绝编造）。

    Args:
        customer_profile: 客户画像 dict（含 name/type/tier 等）
        product_name: 产品名（按通用名归一查知识库）
        style: 风格（professional / friendly / data_driven）
        anthropic_client: Claude client（可选，测试时 mock）
        model: 模型
        external: 是否面向外部客户（默认 True=安全，门控处方药临床/疗效）

    Returns:
        {"talk_track": str, "style": str, "tokens_used": int,
         "knowledge_status": "verified"|"unverified", "_compliance_constraint": str}
    """
    if anthropic_client is None:
        return {
            "talk_track": "[stub - 需要 anthropic_client]",
            "style": style,
            "tokens_used": 0,
        }

    # 【调知识库】查不到核实资料 → 安全占位，绝不调 LLM 编医学内容
    kb = get_product_knowledge(product_name, external=external)
    if kb is None:
        return {
            "talk_track": _UNVERIFIED_REPLY,
            "style": style,
            "tokens_used": 0,
            "knowledge_status": "unverified",
            "_compliance_constraint": _FACTS_CONSTRAINT,
        }

    facts = render_facts_block(kb)

    # 风格提示：仅在【真有核实临床数据】时才允许"强调临床数据"，否则去掉这条诱导（杜绝无中生有）
    if has_clinical(kb):
        professional_desc = "专业严谨，强调已核实的数据和合规要素"
    else:
        professional_desc = "专业严谨，只陈述已核实资料，不涉及未提供的临床/疗效"
    style_desc = {
        "professional": professional_desc,
        "friendly": "亲和温暖，强调长期合作和服务",
        "data_driven": "数据驱动，强调 ROI 和经济价值（不涉及未提供的临床/疗效）",
    }.get(style, professional_desc)

    customer_name = customer_profile.get("customer_name", "客户")
    customer_type = customer_profile.get("customer_type", "")
    tier = customer_profile.get("tier", "")

    prompt = content_text("business.talk_track_prompt").format(facts=facts, constraint=_FACTS_CONSTRAINT, customer_name=customer_name, customer_type=customer_type, tier=tier, product_name=product_name, style_desc=style_desc)

    response = await anthropic_client.messages.create(
        model=model,
        max_tokens=1024,
        messages=[{"role": "user", "content": prompt}],
    )

    from poc_pharma.shared.llm_cache import log_cache_usage
    log_cache_usage(response, "sales")   # 补计费(内部二次调用原不入账)
    from poc_pharma.shared.model_compat import first_block
    text_content = first_block(response)   # 按块类型取（5.5 回复开头可能是思考块）
    talk_track = str(text_content.text) if hasattr(text_content, "text") else str(text_content)

    # 二级兜底：万一 LLM 漏出绝对化/疗效保证用语 → 追加合规软化说明
    talk_track = soften_absolute_claims(talk_track)

    # 示例数据：输出带免责，绝不被当成真临床资料
    if kb.get("example"):
        talk_track = _EXAMPLE_DISCLAIMER + "\n" + talk_track

    return {
        "talk_track": talk_track,
        "style": style,
        "tokens_used": response.usage.output_tokens if hasattr(response, "usage") else 0,
        "knowledge_status": "verified",
        # 随返回带上硬约束 → 进入 tool_result → agent 汇总层也看到"不得新增医学声明"
        "_compliance_constraint": _FACTS_CONSTRAINT,
    }
