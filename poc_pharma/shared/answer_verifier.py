"""答案核验（防线7 置信度/拒答 + 防线6 可审计溯源）。

防线4「强制基于检索」是 prompt 自觉；本模块是它的**代码事后兜底**：

- 防线7（置信度/拒答）：回复里报了**金额**，但本轮一个数据查询工具都没调、也没有任何
  工具结果做依据 → 高度疑似凭训练知识/记忆脑补 → 尾部软提示「⚠️ 建议人工核对」+留痕。
  **只盯金额**（最高危、最不该凭空说），数量/裸数字不纳入（误报会打扰像真人）。
  **FF_ANSWER_VERIFY 默认关** → 默认回复一字不改、完全不碰像真人；要更严的企业才开。

- 防线6（可审计溯源）：每条**数据查询类**回复落一条可审计核验记录（agent / 调了哪些
  数据工具 / 有无依据），把「溯源」从给用户看的一行字，升级成可举证的核验台账
  （监管/客户要求信息可举证溯源时可查）。**纯留痕、不改回复**。

全程不改写正文（价格红线才硬兜）、不进 prompt = 不影响 Agent 自然语言风格。价格红线正交。
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable

# 金额（¥xx / xx元）——防线7 只盯它
_MONEY_RE = re.compile(r"[¥￥]\s*[\d,]+(?:\.\d+)?|[\d,]+(?:\.\d+)?\s*元")

# 数据查询类工具（与 provenance._SOURCE_NAMES 同一组概念 + deep_research）
_DATA_QUERY_TOOLS = frozenset({
    "query_product", "lookup_price", "analyze_inventory", "analyze_sales",
    "analyze_customers", "search_knowledge_base", "deep_research",
    "get_customer_profile", "vip_customer_brief",
})

_VERIFY_NOTE = "⚠️ 这条数据我没查到实时依据，建议人工核对"
# 按本轮用户原话的语种给（shared/turn_lang·没登记 / 判不出 = 上面中文原句）
_VERIFY_NOTE_I18N = {
    "zh": _VERIFY_NOTE,
    "en": "⚠️ I couldn't find live data backing this figure; please double-check it",
    "ms": "⚠️ Saya tidak menemui data langsung yang menyokong angka ini; sila semak semula",
}


def _has_money(text: str) -> bool:
    return bool(_MONEY_RE.search(text or ""))


def _used_data_tool(tools_called: Iterable[str] | None) -> bool:
    return any(str(t) in _DATA_QUERY_TOOLS for t in (tools_called or ()))


def audit_provenance(
    reply: str, tool_results_text: str, tools_called: Iterable[str] | None, agent: str = "?",
) -> None:
    """防线6：数据查询类回复落可审计核验记录（只留痕、不改回复）。失败不阻断。"""
    data_tools = sorted({str(t) for t in (tools_called or ()) if str(t) in _DATA_QUERY_TOOLS})
    if not data_tools:
        return
    try:
        from poc_pharma.shared.observability import log_decision

        log_decision("answer_provenance", agent=agent, data_tools=data_tools,
                     has_grounding=bool((tool_results_text or "").strip()))
    except Exception:  # noqa: BLE001
        pass


def confidence_note(
    reply: str, tool_results_text: str, tools_called: Iterable[str] | None, agent: str = "?",
) -> str:
    """防线7：回复报金额却完全无依据（没调数据工具 + 无工具结果）→ 软提示 + 留痕。

    FF_ANSWER_VERIFY 默认关（= 回复原样返回，像真人零变化）。幂等。绝不改写正文。
    """
    if os.getenv("FF_ANSWER_VERIFY", "0") != "1":
        return reply
    if not (reply or "").strip() or any(n in reply for n in _VERIFY_NOTE_I18N.values()):
        return reply
    # 有任何依据（调过数据工具 或 有工具结果）→ 不管
    if _used_data_tool(tools_called) or (tool_results_text or "").strip():
        return reply
    # 没报金额（闲聊/非业务）→ 零打扰，绝不污染像真人
    if not _has_money(reply):
        return reply
    try:
        from poc_pharma.shared.observability import log_decision

        log_decision("ungrounded_reply", agent=agent)
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared.turn_lang import pick
        note = pick(_VERIFY_NOTE_I18N)
    except Exception:  # noqa: BLE001
        note = _VERIFY_NOTE
    return reply.rstrip() + "\n\n" + note
