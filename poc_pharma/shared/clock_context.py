"""「今天几号」注入块（全系统时间戳批）。

盘点发现：全仓没有任何地方把当前日期写进 AI 的提示词——Iris 的工具描述写着「按当前日期
推算」，却没人告诉它当前日期是哪天；「下周三前发货」「月底回款」全靠猜。

做法：每次调用现算一块文本。FF_CLOCK_CONTEXT 默认开；关=返回空列表（请求与没有这块时逐字节一致）。永不抛。

放在哪（长对话跨轮缓存修复）：原来排在 llm_cache.cached_system 的 system 末尾——精确到分钟，对话中枢在历史最后一条打了
消息级缓存断点，system 一变整段历史的缓存都作废，长对话每轮都在重写整段历史。现在由llm_cache.turn_request 每轮开工时取
一次、合进本轮用户消息末尾的「系统附加」块（历史断点之后·同一轮内不再变）；内容一字不改。对外客服 Ann 的公网面照旧排在
system 末尾（cached_system(inline_turn=True)）。
"""
from __future__ import annotations

from typing import Any


def _on() -> bool:
    try:
        from poc_pharma.shared.runtime_flags import is_on
        return is_on("FF_CLOCK_CONTEXT")
    except Exception:  # noqa: BLE001
        return True


def context_text() -> str:
    from poc_pharma.shared.clock import now_line
    return (
        f"【当前时间】现在是 {now_line()}。"
        "被问到今天几号、星期几、现在几点就直接答——这是系统给你的事实，不用查证、不要说「再确认」；"
        "凡涉及「今天/明天/下周/月底/几天前/到期没」一律按这个时间推算，不要猜日期；"
        "写进文件、合同、日程的日期以此为准。"
    )


def context_block(*, force: bool = False) -> list[dict[str, Any]]:
    """「当前时间」块：开关关或任何异常 → []（主链路零影响）。force=True 不看开关（Argus 问答原来就一直带时间）。"""
    try:
        if not force and not _on():
            return []
        return [{"type": "text", "text": context_text()}]
    except Exception:  # noqa: BLE001
        return []
