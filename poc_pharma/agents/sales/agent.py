"""PharmaSalesAgent - 医药销售助理 Agent
Phase 3 升级版本 + A-3 tool use。
- 知识包（3 层）+ 角色（sales_role）双层加载
- ask() 支持工具调用（tool use 方式1）
"""
from __future__ import annotations

import contextvars
import os
from pathlib import Path
from typing import Any

from poc_pharma.agents.sales.capabilities.product_query import (
    build_clarification,
    extract_product_term,
    query_product,
)
from poc_pharma.agents.sales.tool_runner import SALES_TOOLS, run_tool
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.messages import FeishuMessages
from poc_pharma.jinnang.jinnang_loader import build_system_prompt, load_jinnang, load_static_prompt
from poc_pharma.shared import brain_tiers as _bt
from poc_pharma.shared import chat_memory, memory_context, semantic_cache, thinking_mode, turn_lang
from poc_pharma.shared.answer_verifier import audit_provenance, confidence_note
from poc_pharma.shared.clarify_session import is_answer_to, pop_pending, remember, resolve_selection
from poc_pharma.shared.latency import StepTimer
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

# （保密性）：本次请求生成的 PDF 路径。原来挂实例属性 self._last_pdf_paths，Nova 单进程并发派两笔工时 A 在 await 期间被
# B 覆盖 → A 的报价 PDF（含金额）可能发进 B 的会话。contextvar 按 asyncio 任务隔离（Nova await worker.ask 与读取在同一
# 任务内，天然成对）。
_LAST_PDF_VAR: contextvars.ContextVar[list[str] | None] = contextvars.ContextVar(
    "aria_last_pdf_paths", default=None
)


class PharmaSalesAgent:
    """医药销售助理 Agent"""

    AGENT_ROLE = "sales_role"

    def __init__(
        self,
        anthropic_client: AsyncAnthropic,
        model: str = _bt.agent_model(),
    ) -> None:
        self.client = anthropic_client
        self.model = model
        self.system_prompt = self._build_system_prompt()

    def _build_system_prompt(self) -> str:
        """构建完整 system prompt（动态知识包+角色 / 静态业务描述）"""
        jinnang = load_jinnang(agent_role=self.AGENT_ROLE)
        dynamic_part = build_system_prompt(jinnang)
        static_path = Path(__file__).parent / "prompts" / "sales_system.txt"
        static_part = load_static_prompt(static_path, "agents/sales/prompts/sales_system.txt")
        return f"{dynamic_part}\n\n---\n\n{static_part}"

    def take_last_pdf_paths(self) -> list[str]:
        """本次请求生成的 PDF 路径（Nova 派工后取走转发）。

        contextvar 按 asyncio 任务隔离——Nova await 本实例 ask() 与本读取同任务成对，并发派工绝不互相串（修「A 客户报价
        PDF 进 B 会话」）。
        """
        return list(_LAST_PDF_VAR.get() or [])

    @turn_lang.scoped   # E2：登记本轮用户原话的语种（固定回复 / 尾注按它选中英马·Nova 转派那一跳不覆盖）
    async def ask(
        self,
        message: str,
        feishu_chat_id: str | None = None,
        clarify: bool = True,
        session_id: str | None = None,
        content_blocks: list[dict[str, Any]] | None = None,
        on_stream: Any = None,
    ) -> str:
        """对外入口：自动重试 + 永不空回复。专员 attempts=1（Nova 重试已连带重跑专员，
        专员不重复重试，但仍有兜底=永不返回空串）。clarify 必须透传以守住维C路由契约。

        session_id（=飞书 chat_id）：反问后记住原始意图，下一轮用户只答品名时历史回放（不丢意图）。
        content_blocks: 多模态输入（图片/PDF 等 Claude 内容块）。传了就当 user content 喂 LLM；
            message 仍是 derived_text（转写/抽取文字）——空白守卫+风控+反问预查都跑 message，价格红线靠它。
        """
        async def _send_fb(txt: str) -> None:
            if feishu_chat_id:
                try:
                    await self._send_to_feishu(feishu_chat_id, txt)
                except Exception:
                    pass

        # 鲁棒性：空/纯空格输入入口拦截（不进 LLM，省掉必败的 400 调用）
        if not (message and message.strip()):
            await _send_fb(_BLANK_REPLY)
            return _BLANK_REPLY
        # 风控全路径一致：直连 worker 也拦敏感词（大额/返点/处方药等）。处方药价格价格红线另由数据层 null 价 + filter_rx_price
        # 独立守住，与此正交。试验场只读轮只判试问原句（草稿块是参考材料）；真实对话整条照判（route_guard.risk_words）
        from poc_pharma.shared import route_guard as _rg
        _risk_text = _rg.risk_words(message)
        # E12：风控先看懂整段对话再决定（受管制品类照旧硬拦；关键词 / 金额线 / 智能判断只当提醒，交给宪法分类器读上下文后定；
        # 判断不可用照原判）。RISK_CONTEXT=0 → 与原来逐字节同一条路（risk_check → 智能判断引擎第二道眼·只增不减）。
        from poc_pharma.shared import risk_context as _rctx
        from poc_pharma.shared.kb_tool import current_chat_id as _cur_chat
        _blocked, _reason = await _rctx.decide(
            _risk_text, chat_id=session_id or feishu_chat_id or _cur_chat.get() or "", agent="sales", check=risk_check)
        if _blocked and _rg.plan_hold():
            # 只读轮（先出方案 / 试验场）判定照旧拦，但不核销批过的单、不按额度免审批、不建审批单（建的单批准后「自动续办」会不带先
            # 出方案标记把原话重发＝只读轮变真执行）
            _reason = _rg.plan_hold_reason(_reason)
            await _send_fb(_reason)
            return _reason
        if _blocked:
            # 审批闭环：老板已批过的单 → 核销放行一次（原来批准后重发照拦=死循环）G2 ：经 Nova 派工时 session_id 不传下来，会话回落
            # 进程内 current_chat_id（Nova 进程里就是老板会话）→ 核销/建单都落在真实会话上；Nova 刚替这句话核销过 →
            # dispatch_cleared 直接放行，不建第二张单。
            from poc_pharma.shared.approval_gate import consume_approved, dispatch_cleared
            from poc_pharma.shared.kb_tool import current_chat_id
            _chat = session_id or feishu_chat_id or current_chat_id.get() or ""
            if dispatch_cleared(message) or await consume_approved(_chat, message):
                _blocked = False
            else:   # ③b 额度内免审批（组织架构）：只认金额线、企业开关出厂关、照样落一张 CONSUMED 单留痕
                from poc_pharma.shared.quota_gate import autopass_amount_line
                if await autopass_amount_line(_chat, message, _reason, agent="sales"):
                    _blocked = False
        if _blocked:
            # 审批门：审批类拦截自动建审批单附工单号；判定不变(仍拦)，建单失败原样返回
            from poc_pharma.shared.approval_gate import attach_approval_ticket
            _reason = await attach_approval_ticket(_reason, agent="sales", task=message, chat_id=_chat)
            await _send_fb(_reason)
            return _reason

        # 流式回调只给第一次尝试（重试帧序会乱）；重试时整段返回，上游最终 PATCH 全文兜住
        _stream_box = {"cb": on_stream}

        def _take_stream() -> Any:
            cb = _stream_box["cb"]
            _stream_box["cb"] = None
            return cb

        return await reply_with_retry(
            lambda: self._ask_once(message, feishu_chat_id, clarify, session_id, content_blocks,
                                   on_stream=_take_stream()),
            _send_fb,
            attempts=1,
            backoff=0.8,
            deadline=thinking_mode.reply_deadline(model=effective_model(self.model)),   # 先想再答关着 = None（原默认）
            label="sales",
        )

    async def _ask_once(
        self,
        message: str,
        feishu_chat_id: str | None = None,
        clarify: bool = True,
        session_id: str | None = None,
        content_blocks: list[dict[str, Any]] | None = None,
        on_stream: Any = None,
    ) -> str:
        """处理销售员的问题（支持 tool use 方式1）。

        feishu_chat_id 不为空时，把最终回复同时发到该飞书群/会话。
        clarify: 是否在 Aria 内做"命中多品类→反问"判定。直连(8101)默认 True；
            走 Nova 全链路时由 run_route 传 False——因为澄清已在 Nova 入口按用户原话判定，
            Aria 拿到的是被 Nova LLM 改写过的 task，不应再据此重判（否则维生素C 会被误反问）。
        session_id: 飞书 chat_id，用于反问后的历史回放（保住原始意图）。
        """
        timer = StepTimer("sales")
        guard = StreamGuard(on_stream)  # 流式帧守卫（on_stream=None 时为 no-op）
        _history: list[dict[str, Any]] | None = None   # 本轮对话历史（查语义缓存前若已取过就复用）
        # 【反问回放】上一轮命中多品类反问、本轮在答品名 → 用完整三轮历史喂 LLM，保住原始意图
        # （话术/合同/组合方案不再被默认成报价）。价格红线正交：末轮回复仍过 filter_rx_price。
        pending = pop_pending(session_id)
        if pending and is_answer_to(message, pending.groups):
            turn_lang.refine(pending.original_message)   # E2：只回了「1」→ 按反问前那句原话的语种（英文用户尾注不落回中文）
            # 序号选择（「2」「第二个」）→ 代码层翻译成品名再进 LLM（原话查询纪律会照查该词，绝不让 LLM 拿数字当品名查库）。修「回1
            # 能查、回2变查品名2」。
            _answer = resolve_selection(message, pending.groups) or message
            messages: list[dict[str, Any]] = [
                {"role": "user", "content": pending.original_message},
                {"role": "assistant", "content": pending.clar_text},
                {"role": "user", "content": content_blocks or _answer},
            ]
            clarify = False  # 歧义已在回放中解决，跳过下面两道澄清门
            # 菜单保活：选完一项后把反问上下文存回去（刷新 TTL），用户接着选另一项也认
            remember(session_id, pending.original_message, pending.clar_text, pending.groups)
        else:
            # 【代码预查·强制澄清】用用户原话直查产品,不经 LLM 改写查询词。
            # 命中多品类(needs_clarification)→代码直接反问,确保100%稳定,不依赖LLM判断。
            if clarify:
                _q = extract_product_term(message)
                # 【短答放行·】短消息+本会话有对话历史 ≈ 在回答上一轮（LLM 自由反问的选款/确认没有 pending 可回放，比如"维生素C片有3款
                # 选哪款"后用户答「优品」）——此时绝不让强制澄清门把它当新品名劫走（否则查"优品"命中14类，语境全丢），放行给 LLM 带记忆
                # 理解。「维C 必反问」不变式不破：真查询由 LLM 调 query_product 后在环门兜底。
                if _q and len(message.strip()) <= 8:
                    try:
                        if await chat_memory.get_history("sales", session_id):
                            _q = ""
                    except Exception:  # noqa: BLE001 - 记忆不可用→维持原门（宁多反问不丢价格红线）
                        pass
                if _q:
                    try:
                        _pre = await query_product(_q)
                        if _pre.get("needs_clarification") and _pre.get("product_groups"):
                            _LAST_PDF_VAR.set([])
                            _reply = build_clarification(_pre["product_groups"], _q)
                            # 记住原始意图，供下一轮用户只答品名时历史回放（修「答品名丢意图」bug）
                            remember(session_id, message, _reply, _pre["product_groups"])
                            # 反问也入对话记忆：pending 过期/被消费后，LLM 仍能靠历史懂「2」指什么
                            await chat_memory.append("sales", session_id, message, _reply)
                            if feishu_chat_id:
                                try:
                                    await self._send_to_feishu(feishu_chat_id, _reply)
                                except Exception:
                                    pass
                            return _reply
                    except Exception:
                        pass
            # 【语义缓存·D2】纯文本+非回放轮才查（上下文相关轮次绝不用缓存）。
            # 准入极窄（只缓存过「纯查价」的合规回复），命中=同品名+0.97 相似度双闸。
            # 先取本轮历史再查缓存——对话中枢会话 / 带着前情的轮次不读也不写（原来先查缓存后读历史、写缓存只看附件：A 带前情的回复会
            # 给同企业同档的 B）。
            if not content_blocks:
                _history = await chat_memory.get_history("sales", session_id)
                _cached = await semantic_cache.get("sales", message, chat_id=session_id, history=_history)
                if _cached:
                    timer.mark("semcache_hit")
                    timer.done()
                    await chat_memory.append("sales", session_id, message, _cached)
                    if feishu_chat_id:
                        await self._send_to_feishu(feishu_chat_id, _cached)
                    return _cached
            messages = [{"role": "user", "content": content_blocks or message}]
        # 【对话记忆·路标A】最近 N 轮历史前置（Redis,fail-open）。价格红线正交：历史只含过滤后安全文本。
        if _history is None:   # 查缓存那一步已经取过就不再取第二遍
            _history = await chat_memory.get_history("sales", session_id)
        await memory_context.prime("sales", session_id)  # 长期记忆 L1/L6 预取（塞 contextvar，cached_system 追加）
        from poc_pharma.shared import memory_router as _mr
        await _mr.prime("sales", session_id, query=message)  # 13 层记忆路由（FF_MEMORY_ROUTER 默认关）
        if _history:
            messages = _history + messages
        # 本轮的 system 与 messages（唯一出口 llm_cache.turn_request）：会变的块合进本轮用户消息末尾，本轮各次请求同用
        _sys, messages = turn_request(cached_system(self.system_prompt), messages)
        timer.mark("precheck")

        # 先想再答（FF_THINKING）：首调仍强制选工具（any），同一工具循环每次请求同一份思考设置（见 shared/thinking_mode）
        _m = effective_model(self.model)
        response = await self.client.messages.create(
            model=_m,
            system=_sys,
            tools=SALES_TOOLS,
            tool_choice={"type": "any"},
            messages=messages,
            **thinking_mode.request_kwargs(2048, model=_m),
        )
        timer.mark("llm1")
        log_cache_usage(response, "sales")
        result = ""
        tool_results_text = ""  # 处方药价格红线：输出过滤需基于工具结果里的 is_prescription/compliance_note 标记
        tools_called: set[str] = set()  # D1 溯源 + D2 缓存准入都用
        pdf_paths: list[str] = []
        _LAST_PDF_VAR.set(pdf_paths)
        # 工具循环（根治「答一半」）：反复「调工具 → 回模型」直到模型给出最终文字答复，不再卡在固定两轮里把模型后续想发起的查询
        # 丢掉（那正是「我先查一下…」答半截的根因）。价格红线正交：tool_results_text 累加每一轮，filter_rx_price 只要见任一轮
        # Rx 标记就拦价。
        _max_tool_rounds = 5
        _round = 0
        while response.stop_reason == "tool_use" and _round < _max_tool_rounds:
            _round += 1
            messages.append({"role": "assistant", "content": response.content})
            tool_results: list[dict[str, Any]] = []
            for block in response.content:
                if getattr(block, "type", None) == "tool_use":
                    tools_called.add(str(block.name))
                    # 推送目标：容器模式 /ask 把飞书 chat_id 传成 session_id；直连用 feishu_chat_id；皆无→None。
                    # Dashboard(dash:)/秘书接入(workbuddy) 会话不是飞书 chat——传下去会让出图类工具误走
                    # 「异步推回飞书」分支（推不到且不返回 *_path→前端永远收不到图）。这类会话按 None
                    # 处理→工具走同步出图返回 image_path→output_files 打包 base64 随 /ask 带回前端。
                    _push_chat = feishu_chat_id or session_id
                    if _push_chat and str(_push_chat).startswith(("dash:", "workbuddy")):
                        _push_chat = feishu_chat_id
                    tool_out = await run_tool(
                        block.name, dict(block.input),
                        client=self.client, feishu_chat_id=_push_chat,
                    )
                    if isinstance(tool_out, dict):
                        # 【代码层强制澄清】query_product 命中多品类→代码直接反问（不靠 LLM 渲染，必反问）；
                        # clarify=False(走 Nova 全链路)跳过——澄清已在 Nova 入口按原话判定。
                        if clarify and tool_out.get("needs_clarification") and tool_out.get("product_groups"):
                            _LAST_PDF_VAR.set([])
                            _clar = build_clarification(tool_out["product_groups"])
                            # 在环反问同样要存回放+入记忆（此前只有入口门存，在环反问后用户答品名 → pending 空 → 又被入口门当新查询劫走）
                            remember(session_id, message, _clar, tool_out["product_groups"])
                            try:
                                await chat_memory.append("sales", session_id, message, _clar)
                            except Exception:  # noqa: BLE001
                                pass
                            return _clar
                        for _k, _v in tool_out.items():
                            if _k.endswith("_path") and _v:
                                pdf_paths.append(str(_v))
                                # Dashboard 出图=飞书：登记产出物，随 /ask 响应 base64 带回前端渲染
                                from poc_pharma.shared import output_files
                                output_files.record(str(_v))
                                # 文件已落盘=不可逆副作用：重试层失败也不整体重跑（防重复 PDF）
                                from poc_pharma.shared.llm_retry import mark_side_effect
                                mark_side_effect()
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": str(tool_out),
                    })
            messages.append({"role": "user", "content": tool_results})
            tool_results_text += "".join(str(tr.get("content", "")) for tr in tool_results)  # 累加全轮（价格红线）
            from poc_pharma.shared.tool_clip import clip_tool_result
            for _tr in tool_results:  # 模型可见裁剪（价格红线材料上一行已取全文·messages 共享此引用）
                _tr["content"] = clip_tool_result(_tr["content"])
            timer.mark("tools")
            # 【流式·A2】工具结果已齐（filter 判定材料在手）才开闸；guard 帧帧过滤保价格红线
            guard.tool_results_text = tool_results_text
            _m = effective_model(self.model)
            response = await create_maybe_stream(
                self.client, guard,
                model=_m,
                system=_sys,
                tools=SALES_TOOLS,
                messages=messages,
                **thinking_mode.request_kwargs(2048, model=_m),
            )
            timer.mark("llm2")
            log_cache_usage(response, "sales")
        # 循环结束：response 已是最终非工具答复（或达 _MAX_TOOL_ROUNDS 上限）→ 取文字
        for block in response.content:
            if getattr(block, "type", None) == "text":
                result = str(block.text)
                break
        # 首调本来强制必查，新旗舰把强制选工具改成 auto 后模型可能一个工具都不调就直接答——这时回答里的价格 / 受管制品名都是凭空
        # 的（没有工具结果=filter_rx_price 认不出）→ 换成固定话术（代码兜底·不靠提示词）
        if not tools_called:
            from poc_pharma.shared import forced_tool_guard
            _why = await forced_tool_guard.needs_data_reply(result)
            if _why:
                forced_tool_guard.note("sales", _why)
                result = forced_tool_guard.no_data_reply()   # E2：按本轮用户原话的语种（没登记 = 中文原句）
        # 处方药价格红线·输出兜底（直连专员也绕不过 Nova 那道过滤了）：
        # 末轮回复若含价格且工具结果带处方药标记 → 替换为零价合规话术。维C 反问早 return 在此之前(只列品名无价)。
        result = filter_rx_price(result, tool_results_text)
        # 价格红线文本侧（受管制品名 + 价格同现 → 抹价·只调用不改 rx_scrub）
        from poc_pharma.shared import rx_scrub
        result = await rx_scrub.scrub_text(result)
        result = scrub_secrets(result)  # 保密闸：藏模型/架构/密钥（价格红线正交·filter 之后）
        # 【D1 防幻觉增强·非硬门槛】①金额无出处→留痕+软提示 ②数据查询类回复标注来源
        result = soften_ungrounded(result, tool_results_text, agent="sales")
        result = append_provenance(result, tools_called)
        # 【防线6 可审计溯源 + 防线7 置信核验· 】纯留痕/软提示·不改正文·不碰像真人
        audit_provenance(result, tool_results_text, tools_called, agent="sales")
        result = confidence_note(result, tool_results_text, tools_called, agent="sales")
        # 本轮一个工具都没执行却说「已改好 / 已生效」→ 末尾追加系统核对行（确定性·零 LLM）
        from poc_pharma.shared.action_claim_guard import guard_action_claims, note_tools
        result = guard_action_claims(result, tools_called, any_tool=True)
        note_tools(tools_called)   # 经 Nova 派来时记进 Nova 的本轮集合
        timer.mark("filter")
        timer.done()
        # 【语义缓存·D2 写入】五道准入在 put 内（只缓存纯查价的合规回复）；
        # 丢后台——首次写触发 bge 加载（数十秒），绝不拖累本次回复
        if not content_blocks:
            semantic_cache.put_async("sales", message, result, tools_called, chat_id=session_id, history=_history)
        # 记忆只收「过滤后」的最终文本（处方药价不可能入历史）
        await chat_memory.append("sales", session_id, message, result)
        if feishu_chat_id and result:
            await self._send_to_feishu(feishu_chat_id, result, pdf_paths)
        return result

    async def _send_to_feishu(
        self, chat_id: str, text: str, pdf_paths: list[str] | None = None
    ) -> None:
        """把回复发到飞书：先发文字，再发产出的 PDF（按需创建真模式 client）。"""
        fc = FeishuClient(
            app_id=os.getenv("FEISHU_APP_ID"),
            app_secret=os.getenv("FEISHU_APP_SECRET"),
            mock_mode=False,
        )
        msg = FeishuMessages(fc)
        await msg.send_text(chat_id, text)
        for pdf in pdf_paths or []:
            await msg.send_file(chat_id, pdf, Path(pdf).name)

    def get_capabilities(self) -> list[dict[str, Any]]:
        """获取能力清单（用于 Dashboard 展示）"""
        return [
            {"id": "product_query", "name": "产品资料查询", "version": "v1.0"},
            {"id": "price_lookup", "name": "价格体系调用", "version": "v1.0"},
            {"id": "quotation_gen", "name": "报价单生成", "version": "v1.0"},
            {"id": "talk_track_gen", "name": "推广话术生成", "version": "v1.0"},
            {"id": "combo_proposal", "name": "产品组合方案", "version": "v1.0"},
            {"id": "enterprise_visual", "name": "企业视觉物料（海报/企业PPT/招商/路演BP）", "version": "v1.0"},
        ]
