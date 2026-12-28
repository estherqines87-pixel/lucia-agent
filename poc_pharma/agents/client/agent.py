"""PharmaClientAgent - 客户管家 Agent
Phase 3 + A-5 tool use。
- 知识包（3 层）+ 角色（client_role）双层加载
- ask() 支持工具调用（tool use 方式1）
- 人设: Iris （8 年医药客户运营经验）
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from poc_pharma.agents.client.tool_runner import CLIENT_TOOLS, run_tool
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.messages import FeishuMessages
from poc_pharma.jinnang.jinnang_loader import build_system_prompt, load_jinnang, load_static_prompt
from poc_pharma.shared import brain_tiers as _bt
from poc_pharma.shared import chat_memory, memory_context, thinking_mode, turn_lang
from poc_pharma.shared.answer_verifier import audit_provenance, confidence_note
from poc_pharma.shared.llm_cache import cached_system, log_cache_usage, turn_request
from poc_pharma.shared.llm_client import AsyncAnthropic
from poc_pharma.shared.llm_retry import _BLANK_REPLY, reply_with_retry
from poc_pharma.shared.model_registry import effective_model
from poc_pharma.shared.number_grounding import soften_ungrounded
from poc_pharma.shared.provenance import append_provenance
from poc_pharma.shared.risk_control import risk_check
from poc_pharma.shared.rx_filter import filter_rx_price
from poc_pharma.shared.secrecy_filter import scrub_secrets
from poc_pharma.shared.streaming import StreamGuard, create_maybe_stream


class PharmaClientAgent:
    """客户管家 Agent（人设: Iris）"""

    AGENT_ROLE = "client_role"

    def __init__(
        self,
        anthropic_client: AsyncAnthropic,
        model: str = _bt.agent_model(),
    ) -> None:
        self.client = anthropic_client
        self.model = model
        self.system_prompt = self._build_system_prompt()

    def _build_system_prompt(self) -> str:
        """构建 system prompt: 知识包+角色 + 静态业务描述"""
        jinnang = load_jinnang(agent_role=self.AGENT_ROLE)
        dynamic_part = build_system_prompt(jinnang)
        static_path = Path(__file__).parent / "prompts" / "client_system.txt"
        static_part = load_static_prompt(static_path, "agents/client/prompts/client_system.txt")
        return f"{dynamic_part}\n\n---\n\n{static_part}"

    @turn_lang.scoped   # E2：登记本轮用户原话的语种（固定回复 / 尾注按它选中英马·Nova 转派那一跳不覆盖）
    async def ask(self, message: str, feishu_chat_id: str | None = None, session_id: str | None = None,
                  content_blocks: list[dict[str, Any]] | None = None, on_stream: Any = None) -> str:
        """对外入口：自动重试 + 永不空回复（专员 attempts=1）。

        session_id：接收以保持 /ask 统一调用；客户管家无产品多品类反问，故不使用。
        content_blocks: 多模态输入；传了就当 user content 喂 LLM，message 仍是 derived_text（价格红线靠它过风控）。
        """
        async def _send_fb(txt: str) -> None:
            if feishu_chat_id:
                try:
                    await self._send_to_feishu(feishu_chat_id, txt)
                except Exception:
                    pass

        # 鲁棒性：空/纯空格入口拦截（不进 LLM）
        if not (message and message.strip()):
            await _send_fb(_BLANK_REPLY)
            return _BLANK_REPLY
        # 风控全路径一致（直连 worker 也拦敏感词）
        # 试验场只读轮只判试问原句（草稿块是参考材料）；真实对话整条照判（route_guard.risk_words）
        from poc_pharma.shared import route_guard as _rg
        _risk_text = _rg.risk_words(message)
        # E12：风控先看懂整段对话再决定（受管制品类照旧硬拦；关键词 / 金额线 / 智能判断只当提醒，交给宪法分类器读上下文后定；
        # 判断不可用照原判）。RISK_CONTEXT=0 → 与原来逐字节同一条路（risk_check → 智能判断引擎第二道眼·只增不减）。
        from poc_pharma.shared import risk_context as _rctx
        from poc_pharma.shared.kb_tool import current_chat_id as _cur_chat
        _blocked, _reason = await _rctx.decide(
            _risk_text, chat_id=session_id or feishu_chat_id or _cur_chat.get() or "", agent="client", check=risk_check)
        if _blocked and _rg.plan_hold():
            # 只读轮（先出方案 / 试验场）判定照旧拦，但不核销批过的单、不按额度免审批、不建审批单（建的单批准后「自动续办」会不带先
            # 出方案标记把原话重发＝只读轮变真执行）
            _reason = _rg.plan_hold_reason(_reason)
            await _send_fb(_reason)
            return _reason
        if _blocked:
            # 审批闭环：老板已批过的单 → 核销放行一次（原来批准后重发照拦=死循环）G2 ：经 Nova 派工时会话回落进程内 current_chat_id；
            # Nova 刚核销过这句 → dispatch_cleared 放行不建第二张单
            from poc_pharma.shared.approval_gate import consume_approved, dispatch_cleared
            from poc_pharma.shared.kb_tool import current_chat_id
            _chat = session_id or feishu_chat_id or current_chat_id.get() or ""
            if dispatch_cleared(message) or await consume_approved(_chat, message):
                _blocked = False
            else:   # ③b 额度内免审批（组织架构）：只认金额线、企业开关出厂关、照样落一张 CONSUMED 单留痕
                from poc_pharma.shared.quota_gate import autopass_amount_line
                if await autopass_amount_line(_chat, message, _reason, agent="client"):
                    _blocked = False
        if _blocked:
            # 审批门：审批类拦截自动建审批单附工单号；判定不变(仍拦)，建单失败原样返回
            from poc_pharma.shared.approval_gate import attach_approval_ticket
            _reason = await attach_approval_ticket(_reason, agent="client", task=message, chat_id=_chat)
            await _send_fb(_reason)
            return _reason

        # 流式回调只给第一次尝试（重试帧序会乱）；重试时整段返回
        _stream_box = {"cb": on_stream}

        def _take_stream() -> Any:
            cb = _stream_box["cb"]
            _stream_box["cb"] = None
            return cb

        return await reply_with_retry(
            lambda: self._ask_once(message, feishu_chat_id, content_blocks, session_id,
                                   on_stream=_take_stream()),
            _send_fb,
            attempts=1,
            backoff=0.8,
            deadline=thinking_mode.reply_deadline(model=effective_model(self.model)),   # 先想再答关着 = None（原默认）
            label="client",
        )

    async def _ask_once(self, message: str, feishu_chat_id: str | None = None,
                        content_blocks: list[dict[str, Any]] | None = None,
                        session_id: str | None = None, on_stream: Any = None) -> str:
        """处理客户运营问题（tool use 方式1）。feishu_chat_id 不为空则把回复发飞书群。"""
        messages: list[dict[str, Any]] = [{"role": "user", "content": content_blocks or message}]
        # 【对话记忆·路标A】最近 N 轮历史前置（Redis,fail-open）。只含过滤后安全文本。
        _history = await chat_memory.get_history("client", session_id)
        await memory_context.prime("client", session_id)  # 长期记忆 L1/L6 预取
        from poc_pharma.shared import memory_router as _mr
        await _mr.prime("client", session_id, query=message)  # 13 层记忆路由（FF_MEMORY_ROUTER 默认关）
        if _history:
            messages = _history + messages
        # 本轮的 system 与 messages（唯一出口 llm_cache.turn_request）：会变的块合进本轮用户消息末尾，本轮各次请求同用
        _sys, messages = turn_request(cached_system(self.system_prompt), messages)
        result = ""
        tools_called: set[str] = set()  # D1 溯源用
        tool_results_text = ""  # 处方药价格红线：跨轮累积工具结果，供输出过滤判定处方药标记
        guard = StreamGuard(on_stream)
        from poc_pharma.shared import (
            doc_tool,  # 单据识别：不是对话中枢 / 开关关着 → 本轮不出现
        )
        _tools = await doc_tool.tools_for_turn(CLIENT_TOOLS)
        # 多轮 tool use 循环：直到 Claude 不再要调工具为止（最多10轮防死循环）
        for _turn in range(10):
            # 【流式·A2】只有工具结果已回（filter 判定材料在手）才开闸；首轮一律不推流
            guard.tool_results_text = tool_results_text
            _m = effective_model(self.model)   # 先想再答（FF_THINKING）：每轮同一份思考设置·关着=原参数
            response = await create_maybe_stream(
                self.client, guard if tool_results_text else None,
                model=_m, system=_sys,
                tools=_tools, messages=messages,
                **thinking_mode.request_kwargs(2048, model=_m),
            )
            log_cache_usage(response, "client")
            if response.stop_reason != "tool_use":
                # 没有再调工具 = 终轮，提取最终回复
                for block in response.content:
                    if getattr(block, "type", None) == "text":
                        result = str(block.text)
                        break
                break
            # 还要调工具：跑工具并把结果喂回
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
        # 本轮一个工具都没真执行、回答里却有价格 / 受管制品名 → 凭印象说的，换成固定话术（代码兜底·与 Aria / Atlas 同一道）。
        # Iris 首调不强制，所以用户自己这一轮给的数字（改价前的反问、照用户材料写的话）不算。
        if not tools_called:
            from poc_pharma.shared import forced_tool_guard
            if forced_tool_guard.workers_on():
                _why = await forced_tool_guard.needs_data_reply(
                    result, given=forced_tool_guard.given_text(message, content_blocks))
                if _why:
                    forced_tool_guard.note("client", _why)
                    result = forced_tool_guard.no_data_reply(message)   # 按用户这句话的语种给（中 / 英 / 马）
        # 处方药价格红线·输出兜底（直连专员路径也加固）。 Iris 当前无价格工具→多为 no-op，防御性留存。
        result = filter_rx_price(result, tool_results_text)
        # 价格红线文本侧（受管制品名 + 价格同现 → 抹价·只调用不改）——没调工具编出的价格没有结构化标记，filter 认不出
        from poc_pharma.shared import rx_scrub
        result = await rx_scrub.scrub_text(result)
        result = scrub_secrets(result)  # 保密闸：藏模型/架构/密钥（价格红线正交·filter 之后）
        # 【D1 防幻觉增强·非硬门槛】金额无出处→留痕+软提示；数据查询类回复标注来源
        result = soften_ungrounded(result, tool_results_text, agent="client")
        result = append_provenance(result, tools_called)
        # 【防线6 可审计溯源 + 防线7 置信核验· 】纯留痕/软提示·不改正文·不碰像真人
        audit_provenance(result, tool_results_text, tools_called, agent="client")
        result = confidence_note(result, tool_results_text, tools_called, agent="client")
        # 【没调工具不许说已办·真机抓到】动作宣称无工具出处 → 追加纠正行（确定性·零 LLM）
        from poc_pharma.shared.action_claim_guard import guard_action_claims, note_tools
        result = guard_action_claims(result, tools_called)
        note_tools(tools_called)   # 经 Nova 派来时：本轮真执行过的工具记进 Nova 的本轮集合（Nova 出口据此核「已办」）
        await chat_memory.append("client", session_id, message, result)  # 只收过滤后文本
        if feishu_chat_id and result:
            await self._send_to_feishu(feishu_chat_id, result)
        return result

    async def _send_to_feishu(self, chat_id: str, text: str) -> None:
        """把回复发到飞书群（手机版也会收到通知）。"""
        fc = FeishuClient(
            app_id=os.getenv("FEISHU_APP_ID"),
            app_secret=os.getenv("FEISHU_APP_SECRET"),
            mock_mode=False,
        )
        await FeishuMessages(fc).send_text(chat_id, text)

    def get_capabilities(self) -> list[dict[str, Any]]:
        """获取 3 大能力清单"""
        return [
            {"id": "lead_recording", "name": "客户跟进记录", "version": "v1.0"},
            {"id": "follow_up", "name": "自动跟进", "version": "v1.0"},
            {"id": "sales_analytics", "name": "销售分析", "version": "v1.0"},
        ]
