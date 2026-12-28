"""PharmaSecretaryAgent —— 小秘（老板私人秘书）Agent。

第 6 个 Agent。脑子=Claude，人格=老板私人秘书：不直接做业务，而是把老板需求转达给飞书团队
（relay_to_team）、拉团队推送（check_my_updates）。多入口：飞书 @小秘 / 飞书 Agent 给它发 /
WorkBuddy 经 /ask 打到它。

价格红线正交：input 过 risk_check、output 过 filter_rx_price、知识包 universal 层（pharma_base 4 条
合规铁律）照常加载——换通道不破处方药 0 价红线。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from poc_pharma.agents.secretary.tool_runner import SECRETARY_TOOLS, run_tool
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.messages import FeishuMessages
from poc_pharma.jinnang.jinnang_loader import build_system_prompt, load_jinnang, load_static_prompt
from poc_pharma.shared import brain_tiers as _bt
from poc_pharma.shared import chat_memory, memory_context, thinking_mode, turn_lang
from poc_pharma.shared.llm_cache import cached_system, log_cache_usage, turn_request
from poc_pharma.shared.llm_client import AsyncAnthropic
from poc_pharma.shared.llm_retry import _BLANK_REPLY, reply_with_retry
from poc_pharma.shared.model_registry import effective_model
from poc_pharma.shared.risk_control import risk_check
from poc_pharma.shared.rx_filter import filter_rx_price
from poc_pharma.shared.secrecy_filter import scrub_secrets


class PharmaSecretaryAgent:
    """老板私人秘书 Agent（人设: 小秘）"""

    AGENT_ROLE = "secretary_role"   # 知识包无此角色文件→只继承 universal/industry/store(价格红线在 universal)

    def __init__(
        self,
        anthropic_client: AsyncAnthropic,
        model: str = _bt.agent_model(),
    ) -> None:
        self.client = anthropic_client
        self.model = model
        self.system_prompt = self._build_system_prompt()

    def _build_system_prompt(self) -> str:
        """知识包 universal/industry/store(价格红线铁律) + 小秘人格静态提示。无专属 jinnang 角色文件。"""
        jinnang = load_jinnang()   # 不带 agent_role：继承 universal(pharma_base 价格红线)+industry+store
        dynamic_part = build_system_prompt(jinnang)
        static_path = Path(__file__).parent / "prompts" / "secretary_system.txt"
        static_part = load_static_prompt(static_path, "agents/secretary/prompts/secretary_system.txt")
        return f"{dynamic_part}\n\n---\n\n{static_part}"

    @turn_lang.scoped   # E2：登记本轮用户原话的语种（固定回复 / 尾注按它选中英马·Nova 转派那一跳不覆盖）
    async def ask(self, message: str, feishu_chat_id: str | None = None,
                  session_id: str | None = None,
                  content_blocks: list[dict[str, Any]] | None = None, on_stream: Any = None) -> str:
        """对外入口：空拦截 + 风控 + 自动重试/永不空回复（专员 attempts=1）。"""
        async def _send_fb(txt: str) -> None:
            if feishu_chat_id:
                try:
                    await self._send_to_feishu(feishu_chat_id, txt)
                except Exception:  # noqa: BLE001
                    pass

        if not (message and message.strip()):
            await _send_fb(_BLANK_REPLY)
            return _BLANK_REPLY
        # 试验场只读轮只判试问原句（草稿块是参考材料）；真实对话整条照判（route_guard.risk_words）
        from poc_pharma.shared import route_guard as _rg
        _risk_text = _rg.risk_words(message)
        # E12：风控先看懂整段对话再决定（受管制品类照旧硬拦；关键词 / 金额线 / 智能判断只当提醒，交给宪法分类器读上下文后定；
        # 判断不可用照原判）。RISK_CONTEXT=0 → 与原来逐字节同一条路（risk_check → 智能判断引擎第二道眼·只增不减）。
        from poc_pharma.shared import risk_context as _rctx
        from poc_pharma.shared.kb_tool import current_chat_id as _cur_chat
        _blocked, _reason = await _rctx.decide(
            _risk_text, chat_id=session_id or feishu_chat_id or _cur_chat.get() or "", agent="secretary", check=risk_check)
        if _blocked and _rg.plan_hold():
            # 只读轮（先出方案 / 试验场）判定照旧拦，但不核销批过的单、不按额度免审批、不建审批单（建的单批准后「自动续办」会不带先
            # 出方案标记把原话重发＝只读轮变真执行）
            _reason = _rg.plan_hold_reason(_reason)
            await _send_fb(_reason)
            return _reason
        if _blocked:
            # 审批闭环：老板已批过的单 → 核销放行一次（原来批准后重发照拦=死循环）G2 ：与四位专员同口径——会话回落进程内
            # current_chat_id；派工链里 Nova 刚核销过这句 → 不二次拦
            from poc_pharma.shared.approval_gate import consume_approved, dispatch_cleared
            from poc_pharma.shared.kb_tool import current_chat_id
            _chat = session_id or feishu_chat_id or current_chat_id.get() or ""
            if dispatch_cleared(message) or await consume_approved(_chat, message):
                _blocked = False
            else:   # ③b 额度内免审批（组织架构）：只认金额线、企业开关出厂关、照样落一张 CONSUMED 单留痕
                from poc_pharma.shared.quota_gate import autopass_amount_line
                if await autopass_amount_line(_chat, message, _reason, agent="secretary"):
                    _blocked = False
        if _blocked:
            from poc_pharma.shared.approval_gate import attach_approval_ticket
            _reason = await attach_approval_ticket(_reason, agent="secretary", task=message, chat_id=_chat)
            await _send_fb(_reason)
            return _reason

        return await reply_with_retry(
            lambda: self._ask_once(message, feishu_chat_id, content_blocks, session_id),
            _send_fb, attempts=1, backoff=0.8, label="secretary",
            deadline=thinking_mode.reply_deadline(model=effective_model(self.model)),   # 先想再答关着 = None（原默认）
        )

    async def _ask_once(self, message: str, feishu_chat_id: str | None = None,
                        content_blocks: list[dict[str, Any]] | None = None,
                        session_id: str | None = None) -> str:
        messages: list[dict[str, Any]] = [{"role": "user", "content": content_blocks or message}]
        _history = await chat_memory.get_history("secretary", session_id)
        await memory_context.prime("secretary", session_id)  # 长期记忆 L1/L6 预取
        from poc_pharma.shared import memory_router as _mr
        await _mr.prime("secretary", session_id, query=message)  # 13 层记忆路由（FF_MEMORY_ROUTER 默认关）
        if _history:
            messages = _history + messages
        # 本轮的 system 与 messages（唯一出口 llm_cache.turn_request）：会变的块合进本轮用户消息末尾，本轮各次请求同用
        _sys, messages = turn_request(cached_system(self.system_prompt), messages)
        result = ""
        tool_results_text = ""
        tools_called: set[str] = set()   # 出口核「已办」用
        for _turn in range(8):   # 多轮 tool use（转达可能要追问/多次转达）
            _m = effective_model(self.model)   # 先想再答（FF_THINKING）：每轮同一份思考设置·关着=原参数
            response = await self.client.messages.create(
                model=_m,
                system=_sys,
                tools=SECRETARY_TOOLS, messages=messages,
                **thinking_mode.request_kwargs(2048, model=_m),
            )
            log_cache_usage(response, "secretary")
            if response.stop_reason != "tool_use":
                for block in response.content:
                    if getattr(block, "type", None) == "text":
                        result = str(block.text)
                        break
                break
            messages.append({"role": "assistant", "content": response.content})
            tool_results: list[dict[str, Any]] = []
            for block in response.content:
                if getattr(block, "type", None) == "tool_use":
                    tools_called.add(str(block.name))
                    out = await run_tool(block.name, dict(block.input), client=self.client)
                    tool_results.append({"type": "tool_result", "tool_use_id": block.id, "content": str(out)})
            messages.append({"role": "user", "content": tool_results})
            tool_results_text += "".join(str(tr.get("content", "")) for tr in tool_results)
            from poc_pharma.shared.tool_clip import clip_tool_result
            for _tr in tool_results:  # 模型可见裁剪（价格红线材料上一行已取全文·messages 共享此引用）
                _tr["content"] = clip_tool_result(_tr["content"])
        # 本轮一个工具都没真执行（没转达团队、没查系统）、回答里却有价格 / 受管制品名 →凭印象说的，换成固定话术（代码兜底·与
        # Aria / Atlas 同一道）。用户自己这一轮给的数字（照材料写一段话、总结文件）不算。经营数字那一项去掉了——Esther 是老板的
        # 主入口，「有 7 位 AI 同事」「还有 3 件事没办完」「把刚才的汇总精简一下」都没调工具、都带数字，整段被换成「确认不了」
        # 且重发还是一样。只留价格与受管制品名两条。
        if not tools_called:
            from poc_pharma.shared import forced_tool_guard
            if forced_tool_guard.workers_on():
                _why = await forced_tool_guard.needs_data_reply(
                    result, given=forced_tool_guard.given_text(message, content_blocks))
                if _why:
                    forced_tool_guard.note("secretary", _why)
                    result = forced_tool_guard.no_data_reply(message)
        # 价格红线·输出兜底：团队转回的内容已合规，这里再过一道（处方药 0 价）。
        result = filter_rx_price(result, tool_results_text)
        # 价格红线文本侧（受管制品名 + 价格同现 → 抹价·只调用不改 rx_scrub）
        from poc_pharma.shared import rx_scrub
        result = await rx_scrub.scrub_text(result)
        result = scrub_secrets(result)  # 保密闸：藏模型/架构/密钥（价格红线正交·filter 之后）
        # 本轮一个工具都没执行却说「已…」→ 末尾追加系统核对行（确定性·零 LLM）
        from poc_pharma.shared.action_claim_guard import guard_action_claims
        result = guard_action_claims(result, tools_called, any_tool=True)
        await chat_memory.append("secretary", session_id, message, result)
        if feishu_chat_id and result:
            await self._send_to_feishu(feishu_chat_id, result)
        return result

    async def _send_to_feishu(self, chat_id: str, text: str) -> None:
        """以小秘自己的飞书身份发（FEISHU_SECRETARY_APP_ID，未配回退默认 app）。"""
        fc = FeishuClient(
            app_id=os.getenv("FEISHU_SECRETARY_APP_ID") or os.getenv("FEISHU_APP_ID"),
            app_secret=os.getenv("FEISHU_SECRETARY_APP_SECRET") or os.getenv("FEISHU_APP_SECRET"),
            mock_mode=False,
        )
        await FeishuMessages(fc).send_text(chat_id, text)

    def get_capabilities(self) -> list[dict[str, Any]]:
        return [
            {"id": "relay_to_team", "name": "转达团队", "version": "v1.0"},
            {"id": "check_my_updates", "name": "团队消息", "version": "v1.0"},
        ]
