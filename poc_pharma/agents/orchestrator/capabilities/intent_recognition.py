"""能力 1: 意图识别（Claude API）

Phase 4
- 用户消息 → 识别意图 → 路由到对应 Agent
"""

from __future__ import annotations

import os
from typing import Any

from poc_pharma.shared import brain_tiers as _bt
from poc_pharma.shared.llm_client import AsyncAnthropic

# 置信度阈值门（「不确定绝不执行」）：低于阈值 → 不路由给专员，转 fallback + needs_human。注：当前主路由走 Nova
# tool-use（其不确定性由代码级歧义反问+risk_check 兜底）；本门守住仍在用 recognize_intent 的调用方（关键词/降级路径），
# 保证低置信不静默执行。
INTENT_MIN_CONFIDENCE = float(os.getenv("INTENT_MIN_CONFIDENCE", "0.6"))


def _gate(result: dict[str, Any]) -> dict[str, Any]:
    """低置信 → fallback + needs_human=True（转人工），绝不带着不确定去执行。"""
    if result.get("confidence", 0.0) < INTENT_MIN_CONFIDENCE:
        return {**result, "target_agent": "fallback", "needs_human": True}
    return {**result, "needs_human": False}


# 意图 → Agent 映射
INTENT_TO_AGENT = {
    "product_query": "sales",
    "price_inquiry": "sales",
    "generate_quotation": "sales",
    "generate_proposal": "sales",
    "generate_contract": "sales",
    "generate_marketing": "sales",
    "follow_up_customer": "client",
    "customer_analysis": "client",
    "monthly_report": "cockpit",
    "inventory_advice": "cockpit",
    "management_advice": "cockpit",
    "unknown": "fallback",
}


# 关键词规则（fallback - 无 Claude 时）
KEYWORD_RULES = {
    "product_query": ["产品", "成分", "适用", "规格"],
    "price_inquiry": ["价格", "报价", "多少钱"],
    "generate_quotation": ["报价单", "出报价"],
    "generate_proposal": ["方案", "组合"],
    "generate_contract": ["合同", "签约"],
    "follow_up_customer": ["跟进", "联系客户"],
    "customer_analysis": ["客户分析", "分布"],
    "monthly_report": ["月报", "周报", "经营报告"],
    "inventory_advice": ["库存", "存货"],
}


async def recognize_intent(
    user_message: str,
    anthropic_client: AsyncAnthropic | None = None,
    model: str = _bt.STD,
) -> dict[str, Any]:
    """识别用户意图

    Args:
        user_message: 用户消息
        anthropic_client: Claude client（可选）
        model: 模型

    Returns:
        {"intent": str, "target_agent": str, "confidence": float, "method": str}
    """
    # 1. 关键词匹配（无 Claude 时）
    if anthropic_client is None:
        for intent, keywords in KEYWORD_RULES.items():
            if any(kw in user_message for kw in keywords):
                return _gate({
                    "intent": intent,
                    "target_agent": INTENT_TO_AGENT[intent],
                    "confidence": 0.7,
                    "method": "keyword",
                    "user_message": user_message,
                })
        return _gate({
            "intent": "unknown",
            "target_agent": "fallback",
            "confidence": 0.0,
            "method": "keyword",
            "user_message": user_message,
        })

    # 2. Claude API 推理
    intent_list = ", ".join(INTENT_TO_AGENT.keys())
    prompt = (
        f"识别以下用户消息的意图，从以下选项中选 1 个:\n"
        f"{intent_list}\n\n"
        f"用户消息: {user_message}\n\n"
        f"只输出意图名称，无其他内容。"
    )

    # 全仓 33 个 LLM 直调点里唯一无异常保护的（当前无生产调用方，但谁复用谁炸）——失败回落 unknown 走门裁决，与关键词路径同
    # 口径。
    try:
        response = await anthropic_client.messages.create(
            model=model,
            max_tokens=64,
            messages=[{"role": "user", "content": prompt}],
        )
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(response, "orchestrator")   # 补计费
        from poc_pharma.shared.model_compat import first_block
        text_content = first_block(response)   # 按块类型取（5.5 回复开头可能是思考块）
        intent = str(text_content.text).strip() if hasattr(text_content, "text") else "unknown"
    except Exception as exc:  # noqa: BLE001
        print(f"[intent] LLM 识别失败(回落 unknown): {type(exc).__name__}")
        intent = "unknown"

    if intent not in INTENT_TO_AGENT:
        intent = "unknown"

    return _gate({
        "intent": intent,
        # unknown 置信给 0（模型没认出意图），命中则 0.9；门统一裁决是否转人工
        "target_agent": INTENT_TO_AGENT[intent],
        "confidence": 0.0 if intent == "unknown" else 0.9,
        "method": "llm",
        "user_message": user_message,
    })
