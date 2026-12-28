"""流式响应：LLM 边生成边把「安全快照」推给上游，飞书卡片打字机式更新。

价格红线设计（最高优先级，飞书上显示的每一帧都必须过滤）：
1. 句级缓冲：delta 攒到句界（。！？\n）才考虑外推——价格写法（¥128/45.5元）不会被句界拆开。
2. 帧帧过滤：每次外推前对「至今全文」跑 filter_rx_price——触发即整帧替换为合规话术并永久封口。
3. 尾部保险：缓冲尾部若以 ¥/￥/数字/小数点 结尾（价格可能尚未写完），该句押后到下一帧。
4. 推流时机由 Agent 控制：只有「工具结果已回来」（filter 判定材料齐了）才允许开闸；
   首轮前言一律不推（非流式现状本来也不显示它）。
5. 杀开关 FF_STREAMING（默认开）；任何环节失败 → 上游回退整段发送，回复绝不丢。

快照模式：对外回调拿到的是「安全全文快照」（非增量），上游直接整卡 PATCH，实现最简、
乱序/丢帧天然无害（下一帧全量覆盖）。
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any

from poc_pharma.shared.rx_filter import filter_rx_price
from poc_pharma.shared.secrecy_filter import scrub_secrets

OnSnapshot = Callable[[str], Awaitable[None]]

_SENTENCE_END = ("。", "！", "？", "\n", "；", "!", "?")
_UNSAFE_TAIL = re.compile(r"[¥￥\d.]$")  # 价格可能没写完，押后


class StreamGuard:
    """delta 进 → 安全全文快照出。tool_results_text 由 Agent 在工具结果回来后注入。"""

    def __init__(self, on_snapshot: OnSnapshot | None):
        self.on_snapshot = on_snapshot
        self.tool_results_text = ""
        self._buf = ""        # 全部已收文本
        self._pushed = 0      # 已外推的安全前缀长度
        self._dead = False    # 价格红线触发后永久封口

    @property
    def enabled(self) -> bool:
        return self.on_snapshot is not None and not self._dead

    async def feed(self, delta: str) -> None:
        """收一段 delta；攒到句界且尾部安全时，外推过滤后的全文快照。"""
        if not self.enabled or not delta:
            return
        self._buf += delta
        # 找最后一个句界；句界后的尾巴留到下一帧
        cut = max((self._buf.rfind(ch) for ch in _SENTENCE_END), default=-1)
        if cut < 0 or cut + 1 <= self._pushed:
            return
        head = self._buf[: cut + 1]
        if _UNSAFE_TAIL.search(head.rstrip()):
            return  # 句尾像没写完的价格 → 押后
        await self._push(head)

    async def _push(self, snapshot: str) -> None:
        # 帧帧过滤：触发即整帧替换 + 封口（后续 delta 全部丢弃，最终全文由 Agent 末轮过滤）
        safe = filter_rx_price(snapshot, self.tool_results_text)
        if safe != snapshot:
            self._dead = True
            snapshot = safe   # 价格红线这次给的替换句本身（按本轮语种·中文与原来那句逐字节相同）
        else:
            # 保密闸：流式途中若开始自曝模型/架构/密钥 → 立即整帧替换+封口（价格红线正交）
            secret_safe = scrub_secrets(snapshot)
            if secret_safe != snapshot:
                self._dead = True
                snapshot = secret_safe
        try:
            await self.on_snapshot(snapshot)  # type: ignore[misc]
            self._pushed = len(snapshot) if not self._dead else self._pushed
        except Exception:
            # 推送通道坏了 → 静默降级为非流式（最终全文照常返回）
            self._dead = True


async def create_maybe_stream(
    client: Any, guard: StreamGuard | None, **kwargs: Any
) -> Any:
    """guard 开着就走 SDK 流式（text delta 喂 guard），否则普通 create。返回完整 message。

    非 Anthropic 模型（OpenAI 兼容）→ 直接走非流式 create（经 llm_fallback 分流到适配器）：
    跨家流式帧格式不一、翻译复杂，先不做流式；最终全文照常返回、价格红线末轮过滤照常。
    """
    from poc_pharma.shared import model_registry
    if (guard is None or not guard.enabled
            or model_registry.is_openai_compatible(str(kwargs.get("model", "")))):
        return await client.messages.create(**kwargs)
    try:
        async with client.messages.stream(**kwargs) as s:
            async for event in s:
                # 只有正文增量（text_delta）进 guard：思考增量（thinking_delta / signature_delta）永不外推——
                # 先想再答（FF_THINKING）开着时思考内容绝不会漏到用户眼前，价格红线帧过滤照旧只看正文。
                if (
                    getattr(event, "type", "") == "content_block_delta"
                    and getattr(getattr(event, "delta", None), "type", "") == "text_delta"
                ):
                    await guard.feed(event.delta.text)
            return await s.get_final_message()
    except AttributeError:
        # 老 SDK / mock 客户端没有 stream → 回退普通 create（测试 mock 仅实现 create）
        return await client.messages.create(**kwargs)
    except Exception as exc:
        # 先想再答兜底：流式开流就被 400 拒（报错提到 thinking）→ 去掉思考走普通 create 一次（这时还没推过任何帧）。
        # 其余错误原样抛（上层 reply_with_retry 照旧兜底）。不带 thinking 的请求走不到这条分支的重发。
        from poc_pharma.shared import thinking_mode as tm
        if guard._pushed or not tm.is_thinking_rejection(exc, kwargs):
            raise
        tm.note_rejection(str(kwargs.get("model") or ""), exc)
        return await client.messages.create(**tm.without_thinking(kwargs))
