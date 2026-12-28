"""主动上下文压缩（立项、全清令落地）。

长对话逼近窗口前主动压缩：**早期轮次蒸馏成一段要点摘要**（保留关键事实/决定/数字结论/
未完成事项），**近期轮次原文保留**——聊得久也不断档，不再只靠 MAX_TURNS 硬砍最旧丢上下文。

设计边界：
- 只动「会话内」注入的 history（chat_memory.get_history 出口单点接线·六 Agent 全覆盖），
  **不动长期记忆层**（memory_router L1-L12 / conversation_store 永久底账零改动·正交）。
- 企业级开关 `FF_CONTEXT_SQUEEZE`（runtime_flags·Dashboard 面板可开关·**默认关**=行为与
  今天完全一致）。
- fail-open：蒸馏失败/超时/Redis 不在 → 原样返回，绝不因压缩弄丢对话。
- 摘要按 (agent, chat_id, 旧轮条数) 缓存进 Redis（7 天 TTL）——同一段旧轮只蒸一次；
  L1 记忆层/转派上下文等二次读取零额外 LLM 开销。
- 价格红线：摘要属纯文本链路 → 出口先 filter_rx_price 再 rx_scrub 双保险（经验沉淀同款口径）。
"""
from __future__ import annotations

import os
from typing import Any

from poc_pharma.shared import brain_tiers as _bt

_THRESHOLD = int(os.getenv("CTX_SQUEEZE_THRESHOLD", "9000"))   # 历史总字数超此才动手
_KEEP_TURNS = int(os.getenv("CTX_SQUEEZE_KEEP_TURNS", "4"))    # 最近 N 轮原文保留
_SUM_CAP = 1200                                                # 摘要硬上限（字符）
_MODEL = os.getenv("CTX_SQUEEZE_MODEL") or _bt.LITE            # 便宜快档·env 可换
_TTL = int(os.getenv("CHAT_MEMORY_TTL", "604800"))             # 与会话记忆同寿命

_client: Any = None


def _enabled() -> bool:
    from poc_pharma.shared import runtime_flags
    return runtime_flags.is_on("FF_CONTEXT_SQUEEZE")


def _client_get() -> Any:
    global _client
    if _client is None:
        from poc_pharma.shared.llm_client import AsyncAnthropic
        _client = AsyncAnthropic(api_key=os.getenv("ANTHROPIC_API_KEY", ""))
    return _client


async def squeeze(agent: str, chat_id: str, history: list[dict[str, str]]) -> list[dict[str, str]]:
    """压缩会话历史。开关关/不够长/任何失败 → 原样返回（fail-open）。

    产出保持 Anthropic 交替约束：[user(早期摘要), assistant(收到)] + 近期原文（user 开头
    assistant 结尾——入参已经 chat_memory 交替消毒，切尾取偶数条不破坏交替）。"""
    try:
        if not _enabled() or not history or not chat_id:
            return history
        keep_n = max(1, _KEEP_TURNS) * 2
        if len(history) <= keep_n + 2:
            return history
        total = sum(len(str(m.get("content") or "")) for m in history)
        if total <= _THRESHOLD:
            return history
        old, keep = history[:-keep_n], history[-keep_n:]
        summary = await _summarize(agent, chat_id, old)
        if not summary:
            return history
        return [
            {"role": "user", "content": ("【早前对话交接摘要】以下是本会话更早轮次的工作交接"
                                         "（基于它继续，避免重复已完成的工作）：" + summary)},
            {"role": "assistant", "content": "收到，我记得此前的进展，请继续。"},
        ] + keep
    except Exception:  # noqa: BLE001 - 压缩层任何问题都不许碰坏原历史
        return history


async def _summarize(agent: str, chat_id: str, old: list[dict[str, str]]) -> str:
    """蒸馏早期轮次 → 要点摘要。带 Redis 缓存（同段旧轮只蒸一次）；失败 → 空串。"""
    cache_key = f"ctx_squeeze:{agent}:{chat_id}:{len(old)}"
    r = None
    try:
        from poc_pharma.shared.chat_memory import _get_redis
        r = await _get_redis()
        hit = await r.get(cache_key)
        if hit:
            return hit if isinstance(hit, str) else hit.decode("utf-8")
    except Exception:  # noqa: BLE001 - 缓存不在就现蒸
        r = None
    transcript = "\n".join(
        f"{'老板' if m.get('role') == 'user' else '我'}：{str(m.get('content') or '')[:800]}"
        for m in old)
    # 写方按「交接摘要」四要点产出、读方注入时带"另一段对话的交接"前缀（见 squeeze 的注入格式）——写读两端语义配套，摘要是给
    # "接手的自己"看的工作交接，不是给用户看的总结。保词原则：关键名词/数字/原话保留可检索的原文，不转述成漂亮但查不到的措
    # 辞。
    prompt = (
        "这是一次上下文交接压缩：把下面的早期多轮对话压缩成不超过 400 字的交接摘要，"
        "供接手的 AI 无缝继续工作。只保留四类内容：已确认的关键事实、做过的决定、"
        "给出的数字结论、未完成事项（含明确的下一步）。用条目式短句，不要客套不要展开。"
        "客户名/产品名/金额/日期等关键词保留**原文**，不要改写或概括成别的说法。\n\n"
        f"{transcript}")
    try:
        from poc_pharma.shared.model_registry import follow_assigned
        msg = await _client_get().messages.create(
            model=follow_assigned(_MODEL), max_tokens=800,          # 跟着服务方后台指派走（没指派＝原便宜档）
            messages=[{"role": "user", "content": prompt}])
        # 托管直连原来不入账——积分明细写「长对话整理」
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(msg, "squeeze")
        text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text").strip()
        if not text:
            return ""
        # 价格红线双保险：结构化承重门先过，纯文本侧 rx_scrub 补缝（品名+价格同现→抹价）
        from poc_pharma.shared import rx_scrub
        from poc_pharma.shared.rx_filter import filter_rx_price
        text = await rx_scrub.scrub_text(filter_rx_price(text, "")[:_SUM_CAP])
        if r is not None:
            try:
                await r.set(cache_key, text, ex=_TTL)
            except Exception:  # noqa: BLE001
                pass
        return text
    except Exception:  # noqa: BLE001 - LLM 不可用（如余额耗尽）→ 不压缩，对话照常
        return ""
