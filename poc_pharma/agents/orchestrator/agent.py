"""PharmaOrchestratorAgent - 中控调度 Agent
Phase 3 + A-6 编排（C 模式核心）。
- Nova 持有 Aria/Iris/Atlas，用 tool use 把任务转接给对应 worker
- 同一轮里互不依赖的几个转派同时办（NOVA_PARALLEL_ROUTES·见 _run_round_tools）
- 答案就在眼前的直接答，查数据 / 改数据 / 对外的必须派工（首调 auto + shared/route_guard 代码兜底·NOVA_FORCE_ROUTE=1 回原样）
- 人设: Nova （10 年项目调度 + 多团队协同）
"""
from __future__ import annotations

import asyncio
import contextvars
import os
import re
import secrets
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from poc_pharma.agents.client.agent import PharmaClientAgent
from poc_pharma.agents.cockpit.agent import PharmaCockpitAgent
from poc_pharma.agents.concierge.agent import PharmaConciergeAgent
from poc_pharma.agents.orchestrator.tool_runner import (
    NOVA_TOOLS,
    PROJECT_TOOL_NAMES,
    ROUTE_MAP,
    filter_rx_price,
    risk_check,
    run_project_tool,
    run_route,
)
from poc_pharma.agents.sales.agent import PharmaSalesAgent
from poc_pharma.agents.sales.capabilities.product_query import (
    build_clarification,
    extract_product_term,
    query_product,
)
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.messages import FeishuMessages
from poc_pharma.jinnang.jinnang_loader import build_system_prompt, load_jinnang, load_static_prompt
from poc_pharma.shared import brain_tiers as _bt
from poc_pharma.shared import chat_memory, memory_context, thinking_mode, turn_lang
from poc_pharma.shared.clarify_session import is_answer_to, pop_pending, remember, resolve_selection
from poc_pharma.shared.latency import StepTimer
from poc_pharma.shared.llm_cache import cached_system, log_cache_usage, turn_request
from poc_pharma.shared.llm_client import AsyncAnthropic
from poc_pharma.shared.llm_retry import _BLANK_REPLY, reply_with_retry
from poc_pharma.shared.model_registry import effective_model
from poc_pharma.shared.secrecy_filter import scrub_secrets
from poc_pharma.shared.streaming import StreamGuard, create_maybe_stream
from poc_pharma.shared.team_roster import NAMES as _ROSTER_NAMES

# ── 同轮并行派工────────────────────────────
# 模型同一轮发出的几个转派＝它判断互不依赖的几件事 → 同时办；有先后的，模型本来就会这一轮派前一件、拿到回执下一轮再派后
# 一件（最多 5 轮）。**相邻的转派**并成一批同时办，其它工具（项目/流程/简历/晨会/联网/系统操作）是分隔点、按原顺序单独
# 办——它前面的转派全办完它才动，它后面的转派等它办完才开始，所以转派与其它工具之间的先后与原来逐字一致。一批只有一件 /
# NOVA_PARALLEL_ROUTES=1 → 在本任务里直接办，与改前逐字节相同（应急回退开关）。


def _parallel_routes_limit() -> int:
    """同一批最多几位同事同时办（env NOVA_PARALLEL_ROUTES·默认 3·写坏按 3·小于 1 按 1）。每次现读。"""
    try:
        n = int(os.getenv("NOVA_PARALLEL_ROUTES", "3"))
    except (TypeError, ValueError):
        n = 3
    return max(1, n)


# 单派直通（_passthrough）：用户原话里有这些说法＝可能还有下一步要接着派 → 不直通、照旧回 Nova 汇总
_MORE_STEPS = ("然后", "接着", "之后", "完了再", "再让", "再把", "再帮", "再给", "再发", "同时", "并且", "顺便",
               "另外", "还有", "以及", "最后", "一起", "分别", "对比", "汇总", "转告", "通知", "告诉他", "告诉她")
# 点到两位以上同事（显示名 / 岗位名）＝多人协作 → 不直通
_COLLEAGUE_NAMES = tuple(dict.fromkeys(x for k, v in _ROSTER_NAMES.items() if k != "orchestrator" for x in v))

# 直通跳过了 Nova 的「转述前核对」（hub_transcript.CHECK_RULE）——两种情况必须回 Nova 汇总：
# ① 同事回答的语言和用户说话的语言不一致（中文问、英文答）；② 附件读取内容里有多处计数（多张图 / 多个分图各自的数）。判
#    不了一律不直通（多一次汇总，不丢核对）。
_CJK_RE = re.compile(r"[㐀-鿿]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z]{2,}")
_COUNT_RE = re.compile(r"\d[\d,]*\s*(?:个|处|只|件|套|台|块|张|颗|根|条|盏|扇|樘|组|片|层)")


def _main_lang(text: str) -> str:
    """一段话的主要语言：zh / en / ms；没有可判的文字 → 空串。汉字数 ≥ 拉丁词数 → zh（中文里夹英文名照样算中文）。"""
    t = str(text or "")
    cjk = len(_CJK_RE.findall(t))
    lat = len(_LATIN_WORD_RE.findall(t))
    if not cjk and not lat:
        return ""
    if cjk >= lat:
        return "zh"
    from poc_pharma.shared.reply_lang import lang_of
    return lang_of(_CJK_RE.sub(" ", t))


def _attach_counts(message: str, words: str) -> int:
    """附件读取内容（整条消息去掉用户自己说的话）里有几处计数（同样的数出现在两处也算两处）。"""
    msg = str(message or "")
    att = msg.replace(words, "", 1) if words and words in msg else (msg if words != msg else "")
    return len(_COUNT_RE.findall(att))


def _merge_child_context(ctx: contextvars.Context) -> None:
    """并发派工时每件在自己的一份上下文里跑（contextvar 互不串号）；派工途中写下、而本任务之后还要读的
    两样带回来：
    - 副作用标记（llm_retry）：任一件已写台账/出文件 → Nova 外层失败时不整体重跑（防重复台账行/重复文件）；
    - 本轮产出文件（output_files）：网页/应用端回复附件由入口在 Nova 返回后统一打包。
    其余（各同事自己的记忆注入块、放行标记、Aria 的 PDF 路径）只在那一件里用，不带回。绝不抛。"""
    try:
        from poc_pharma.shared import llm_retry
        if ctx.get(llm_retry._SIDE_EFFECTS, False):
            llm_retry.mark_side_effect()
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared import output_files
        for p in ctx.get(output_files._FILES, None) or []:
            output_files.record(p)
    except Exception:  # noqa: BLE001
        pass


class PharmaOrchestratorAgent:
    """中控调度 Agent（人设: Nova，持全表调度三个 worker）"""

    AGENT_ROLE = "orchestrator_role"

    def __init__(
        self,
        anthropic_client: AsyncAnthropic,
        model: str = _bt.agent_model(),
    ) -> None:
        self.client = anthropic_client
        self.model = model
        self.system_prompt = self._build_system_prompt()
        # Nova 创建并持有三个 worker（用同一个 client）
        self.workers: dict[str, Any] = {
            "aria": PharmaSalesAgent(anthropic_client, model),
            "iris": PharmaClientAgent(anthropic_client, model),
            "atlas": PharmaCockpitAgent(anthropic_client, model),
            # Ann 纳入调度：走对内同事面 ask_internal， Nova 能把它接上来带话
            "concierge": PharmaConciergeAgent(anthropic_client, model),
        }

    def _build_system_prompt(self) -> str:
        """构建 system prompt: 知识包+角色 + 静态业务描述"""
        jinnang = load_jinnang(agent_role=self.AGENT_ROLE)
        dynamic_part = build_system_prompt(jinnang)
        static_path = Path(__file__).parent / "prompts" / "orchestrator_system.txt"
        static_part = load_static_prompt(static_path, "agents/orchestrator/prompts/orchestrator_system.txt")
        return f"{dynamic_part}\n\n---\n\n{static_part}"

    @turn_lang.scoped   # E2：登记本轮用户原话的语种（固定回复 / 尾注按它选中英马·Nova 转派那一跳不覆盖）
    async def ask(self, message: str, feishu_chat_id: str | None = None, session_id: str | None = None,
                  content_blocks: list[dict[str, Any]] | None = None, on_stream: Any = None) -> str:
        """对外入口：自动重试 + 永不空回复。卡住/超时/空 → 再试(共2次)，耗尽→友好兜底。

        合规：只在空/异常时重试，每次都原样重跑 _ask_once(含 filter_rx_price 合规过滤)；
        兜底是固定无价文案。故重试不可能让处方药泄价。

        session_id（=飞书 chat_id）：反问后记住原始意图，下一轮历史回放（不丢意图）。content_blocks: 多模态输入；Nova
        自己的路由 LLM 能看到图/PDF；派工给 worker 时原生块照旧透传，另附「转派材料」块（本轮整条 message 含附件读取内
        容 + 对话前情）——风控按 task 逐条拦不变，价格红线正交。
        """
        async def _send_fb(txt: str) -> None:
            if feishu_chat_id:
                try:
                    await self._send_to_feishu(feishu_chat_id, txt)
                except Exception:
                    pass

        # 鲁棒性：空/纯空格入口拦截（不进 LLM）。Nova 的敏感词风控在 _ask_once 派工前按 task 逐条拦，保持不变。
        if not (message and message.strip()):
            await _send_fb(_BLANK_REPLY)
            return _BLANK_REPLY

        # 流式回调只给第一次尝试（重试帧序会乱）；重试时整段返回
        _stream_box = {"cb": on_stream}

        def _take_stream() -> Any:
            cb = _stream_box["cb"]
            _stream_box["cb"] = None
            return cb

        return await reply_with_retry(
            lambda: self._ask_once(message, feishu_chat_id, session_id, content_blocks,
                                   on_stream=_take_stream()),
            _send_fb,
            attempts=2,
            backoff=0.8,
            deadline=thinking_mode.reply_deadline(lead=True, model=effective_model(self.model)),   # 先想再答关着 = None（原默认）
            label="orchestrator",
        )

    async def _ask_once(self, message: str, feishu_chat_id: str | None = None, session_id: str | None = None,
                        content_blocks: list[dict[str, Any]] | None = None, on_stream: Any = None) -> str:
        """编排：判断转接给哪个 worker，执行后汇总（tool use 方式1）。

        feishu_chat_id 不为空时，把汇总结果发到该飞书群/会话。
        session_id: 飞书 chat_id，用于反问后的历史回放（保住原始意图）。
        """
        timer = StepTimer("orchestrator")
        # 本轮各位同事真正执行过的工具从零记起（出口按它核「已改好 / 已生效」·action_claim_guard）
        from poc_pharma.shared.action_claim_guard import begin_turn
        begin_turn()
        _replay_task = ""   # 反问回放轮：强制派工落空时合成转派给 Aria 的 task（原话 + 这次选的）
        # 【反问回放】上一轮命中多品类反问、本轮在答品名 → 用完整三轮历史喂 Nova LLM，
        # 让它据"原话(话术/合同/组合) + 反问 + 品名"派对工种、派对意图；不丢意图。价格红线正交：末轮仍过 filter。
        pending = pop_pending(session_id)
        replay = bool(pending and is_answer_to(message, pending.groups))
        if replay:
            turn_lang.refine(pending.original_message)   # E2：只回了「1」→ 按反问前那句原话的语种（英文用户尾注不落回中文）
            # 序号选择（「2」「第二个」）→ 代码层翻译成品名（数字绝不当品名派工）
            _answer = resolve_selection(message, pending.groups) or message
            messages: list[dict[str, Any]] = [
                {"role": "user", "content": pending.original_message},
                {"role": "assistant", "content": pending.clar_text},
                {"role": "user", "content": content_blocks or _answer},
            ]
            _replay_task = f"{pending.original_message}（用户在候选里选的是：{_answer}）"
            # 菜单保活：选完一项后把反问上下文存回去（刷新 TTL），接着选另一项也认
            remember(session_id, pending.original_message, pending.clar_text, pending.groups)
        else:
            # 【入口产品名提取层·代码强制】在 Nova LLM 派工前,用【用户原话】判定是否需澄清,
            # 彻底绕开"Nova 改写 query"的随机性(根治维C/维生素C 误反问)。命中多品类→直接反问。
            # 合规护栏:build_clarification 只露品名、永不露价;处方药=单主干不触发,照常走数据层拦截。
            # try/except 兜底:DB 不可用时跳过本门、照常走 LLM(单测无 DB 时也靠它)。
            _term = extract_product_term(message)
            if _term:
                try:
                    _pre = await query_product(_term)
                    if _pre.get("needs_clarification") and _pre.get("product_groups"):
                        _clar = build_clarification(_pre["product_groups"], _term)
                        # 记住原始意图，供下一轮用户只答品名时历史回放
                        remember(session_id, message, _clar, _pre["product_groups"])
                        # 反问也入对话记忆：pending 过期/被消费后，LLM 仍能靠历史懂「2」指什么
                        await chat_memory.append("orchestrator", session_id, message, _clar)
                        if feishu_chat_id:
                            try:
                                await self._send_to_feishu(feishu_chat_id, _clar)
                            except Exception:
                                pass
                        return _clar
                except Exception:
                    pass

            messages = [{"role": "user", "content": content_blocks or message}]
        # 【对话记忆·路标A】最近 N 轮历史前置（Redis,fail-open）。只含过滤后安全文本。
        _history = await chat_memory.get_history("orchestrator", session_id)
        await memory_context.prime("orchestrator", session_id)  # 长期记忆 L1/L6 预取
        from poc_pharma.shared import memory_router as _mr
        await _mr.prime("orchestrator", session_id, query=message)  # 13 层记忆路由（FF_MEMORY_ROUTER 默认关）
        if _history:
            messages = _history + messages
        # 本轮的 system 与 messages（唯一出口 llm_cache.turn_request）：system 同一对话里基本不变、本轮内不再重算；每轮会变的（
        # 当前时间 / 按本轮问题捞回的记忆等）合进本轮用户消息末尾＝对话中枢历史缓存断点之后。下面每次请求都用这两样。
        _sys, messages = turn_request(cached_system(self.system_prompt), messages)
        timer.mark("precheck")
        # 先想再答（FF_THINKING·Claude 模式）：同一个工具循环每次请求带同一份思考设置。首调由强制派工（any）改 auto——这一次就可
        # 能是最终回答，回答上限按汇总轮给（2048）。代码兜底（shared/route_guard）：首调没调任何工具、而这一轮要查系统数据 /要
        # 动数据 / 碰受管制品类 / 风控要拦 / 回答里有价格或「已办成」→ 丢弃这次回答，以 any 重调一次（同一份思考设置）。
        # NOVA_FORCE_ROUTE=1 或反问回放轮（答品名·必须交 Aria）→ 与改前逐字节一致（any + 1024·不过兜底）。
        from poc_pharma.shared import route_guard
        _forced_first = replay or route_guard.force_route_env()
        # 只看消息就能定「必须交同事」的那几条在首调之前判——命中则首调直接 any，不再先答一遍、事后判出再整个丢掉重调（同一份思
        # 考设置与回答上限＝原来那次重调的样子·结果一致）。
        _pre_why = "" if _forced_first else route_guard.must_route_before(message, content_blocks)
        if _pre_why:
            print(f"[orchestrator] 这一轮必须交同事（{_pre_why}）→ 首调直接派工")
            try:
                from poc_pharma.shared.observability import log_decision
                log_decision("nova_force_route", reason=_pre_why[:40], when="before")
            except Exception:  # noqa: BLE001
                pass
        _m = effective_model(self.model)
        _first_kw = thinking_mode.request_kwargs(1024 if _forced_first else 2048, model=_m)
        _forced = bool(_forced_first or _pre_why)   # 这一次本来要求强制派工（新旗舰上被改成 auto·见 forced_tool_guard）
        response = await self.client.messages.create(
            model=_m,
            system=_sys,
            tools=NOVA_TOOLS,
            tool_choice={"type": "any"} if _forced else {"type": "auto"},
            messages=messages,
            **_first_kw,
        )
        timer.mark("llm1")
        log_cache_usage(response, "orchestrator")
        if not _forced_first and not _pre_why and response.stop_reason != "tool_use":
            _why = route_guard.must_route(message, content_blocks, self._text_of(response))
            if _why:
                print(f"[orchestrator] 首调没派工但这一轮必须交同事（{_why}）→ 丢弃这次回答，强制派工重调一次")
                try:
                    from poc_pharma.shared.observability import log_decision
                    log_decision("nova_force_route", reason=_why[:40])
                except Exception:  # noqa: BLE001
                    pass
                response = await self.client.messages.create(
                    model=_m,
                    system=_sys,
                    tools=NOVA_TOOLS,
                    tool_choice={"type": "any"},
                    messages=messages,
                    **_first_kw,
                )
                _forced = True
                timer.mark("llm1_forced")
                log_cache_usage(response, "orchestrator")
        # 要求了强制派工、这次回应里却一个工具都没调（新旗舰把 any 改成 auto 后会这样；网关替旧版改写时同样）——绝不把这段文字当
        # 最终答复：先用 must_route 再核一遍，核过可以直接答的照常给；仍必须交同事 → 按领域合成一次转派（照样过下面派工那一道风
        # 控 / 审批）；挑不出该交谁 → 抛错交重试层（用尽给固定话术）。
        _synthetic = False
        if _forced and not self._has_tool_use(response):
            response, _synthetic = self._forced_miss(response, message, content_blocks, _replay_task)
        result = ""
        passthrough_text = ""   # 单派且答完整：同事的回答直接给用户（见 _passthrough）
        pdf_paths: list[str] = []
        worker_replies: list[str] = []  # 收集专员真实回复,供"末轮没出人话"时转述兜底
        tool_results_text = ""  # 价格红线：跨轮累积工具结果，供输出过滤判定处方药标记
        guard = StreamGuard(on_stream)
        # 工具循环（根治「答一半」）：反复「派工/办事→回模型」直到出最终人话，不卡在两轮里丢掉后续派工（如"同时问销售和库存"要
        # route 两个专员）。价格红线正交：filter 见任一轮 Rx 标记即拦。
        _max_tool_rounds = 5
        _round = 0
        _msg_cleared_once = False   # 用户原话核销放行每轮只此一次（别的派工蹭不上那张单）
        # 转派材料把用户整条原话交给专员，而 Nova 原来只对自己写的派工句做风控——原话里有返点 / 大额、派工句里没写，就绕过了审批。
        # 派工时对用户自己说的话（不含附件读取内容）也跑一遍 risk_check（只调用·判定不改）：原话命中而派工句没命中 → 先看原话老
        # 板批过没有（放行窗 / 已批准的单），批过 → 这一轮原话算放行（派工句照原样派·不改派、不加放行标记）；没批过 → 额度内免
        # 审批按两句里较大的金额判，再不行按原话建单。
        _own = route_guard.own_words(message, content_blocks).strip() if message else ""
        _own_risk: tuple[bool, str] | None = None
        _own_ok = False   # 这一轮用户原话已经被老板批过（核销 / 放行窗 / 额度内免审批）→ 后面的派工不再按原话拦
        # 本轮当场核销的那张单是老板本人终审的 → (单号, 原文, 会话)；派工期间交给工具层审批闸（approval_gate.original_cover），
        # 结构化请求的关键字段都在原文里才不再另起第二张单。上级 / 代批人批的 / 放行窗命中 → None。
        _cover: tuple[int, str, str] | None = None
        # 只读轮（先出方案 / 试验场）风控照样拦，但不核销、不按额度免审批、不建审批单（见 route_guard.plan_hold）
        _hold = route_guard.plan_hold()
        while response.stop_reason == "tool_use" and _round < _max_tool_rounds:
            _round += 1
            if not _synthetic:   # 合成的转派不进发给模型的历史（这一轮办完直接交回答·不再调模型）
                messages.append({"role": "assistant", "content": response.content})
            tool_results: list[dict[str, Any]] = []
            # 第一段：按原顺序逐个判定（风控 → Jev → 核销 → 改派原文 → 建单·逻辑与顺序原样）；
            # 被拦的当场定下回执，放行的记下待办。第二段（_run_round_tools）才真正去办。
            _items: list[dict[str, Any]] = []
            for block in response.content:
                if getattr(block, "type", None) == "tool_use":
                    raw_input = dict(block.input)
                    # 项目工具无 task 字段 → 把全部入参文本拼起来过同一道风控（口径一致）
                    task = raw_input.get("task", "") or " ".join(
                        str(v) for v in raw_input.values() if v
                    )
                    # E12：风控先看懂整段对话再决定（受管制品类照旧硬拦；关键词 / 金额线 / 智能判断只当提醒，交给宪法分类器读上下文
                    # 后定；判断不可用照原判）。RISK_CONTEXT=0 → 与原来逐字节同一条路（risk_check → 智能判断引擎·只增不减）。
                    from poc_pharma.shared import risk_context as _rctx
                    blocked, reason = await _rctx.decide(task, chat_id=session_id or "", agent="orchestrator",
                                                         check=risk_check)
                    _by_msg = False   # 拦下的依据是用户原话（派工句本身没命中）
                    _material = block.name in ROUTE_MAP and ROUTE_MAP[block.name] != "concierge"   # 这一件会带转派材料
                    _msg = (message or "").strip()
                    if not blocked and _material and _own and not _own_ok:
                        if _own_risk is None:   # 用户原话：同一套「先看懂再定」（这一道原来不问智能判断引擎·照旧不问）
                            _own_risk = await _rctx.decide(_own, chat_id=session_id or "", agent="orchestrator",
                                                           check=risk_check, escalate=False)
                        if _own_risk[0] and _hold:
                            blocked, reason, _by_msg = True, _own_risk[1], True
                        elif _own_risk[0]:
                            from poc_pharma.shared.approval_gate import consume_approved as _consume
                            _ohit = await _consume(session_id or "", _own)
                            if not _ohit and _msg and _msg != _own:
                                _ohit = await _consume(session_id or "", _msg)
                            if _ohit:
                                _own_ok = True   # 原话老板批过：这件照原样派（派工句本身没命中风控·不改派、不加放行标记）
                                _cover = _cover or await self._boss_cover(_ohit, session_id)
                            else:
                                blocked, reason, _by_msg = True, _own_risk[1], True
                    _cleared = False   # 本条派工是否靠「老板批过」放行（专员入口据此不再二次拦）
                    _swapped = False   # 放行的是审批单原文、不是 Nova 改写的 task
                    if blocked and not _by_msg and not _hold:   # 按原话拦的上面已经查过核销，直接去额度 / 建单
                        # 审批闭环：老板已批过的单 → 核销放行一次（原来批准后重发照拦=死循环）
                        from poc_pharma.shared.approval_gate import consume_approved
                        _thit = await consume_approved(session_id or "", task)
                        if _thit:
                            blocked = False   # task 本身与批过的那句同句（≥0.9·关键字段全等）
                            _cleared = True
                            _own_ok = True
                            _cover = _cover or await self._boss_cover(_thit, session_id)
                        elif (_msg and _msg != task.strip() and block.name in ROUTE_MAP
                              and not _msg_cleared_once):
                            # Nova 改写的 task 与单子原话措辞不同就对不上——续办重发的是原话，所以 task 没核销上再拿用户原话核销一次。核销上的是「原
                            # 话」，放行的就只能是批过的那段原文——原来把 Nova 改写的 task 整段标成已放行，措辞/数量/区域/价格与老板批的不一样（模型
                            # 改写出错或被注入）也照派、专员入口直接放过。现在改派审批单原文（task 作废），每轮只此一次；项目/系统类工具的结构化入
                            # 参换不了原文 → 不走这条（照常拦、重新走审批）。放行窗命中与 DB 核销都带回那张单的原文；万一没带（拿不到批过的是哪段）
                            # → 不放行、照常建单。
                            _hit = await consume_approved(session_id or "", _msg)
                            _approved = str((_hit or {}).get("task_text") or "").strip()
                            if _hit and _approved:
                                _msg_cleared_once = True
                                _own_ok = True
                                _cover = _cover or await self._boss_cover(_hit, session_id)
                                if _approved != task.strip():
                                    task = _approved
                                    raw_input = {**raw_input, "task": _approved}
                                    _swapped = True
                                blocked = False
                                _cleared = True
                    if blocked and not _hold:
                        # ③b 额度内免审批（组织架构）：只认金额线、企业开关出厂关、照样落一张 CONSUMED 单留痕；放行的就是这句 task（专员入口凭
                        # dispatch_cleared 不再二次拦·不建第二张单）
                        from poc_pharma.shared.quota_gate import autopass_amount_line
                        _also = (task if _by_msg else _own) if _material else ""   # 两句里较大的金额
                        if await autopass_amount_line(session_id or "", _own if _by_msg else task, reason,
                                                      agent="nova", amount_also=_also):
                            blocked = False
                            _cleared = True
                            _own_ok = _own_ok or _by_msg   # 原话本身按额度放行过：这一轮后面的派工不再按原话拦
                    if blocked:
                        # 审批门：审批类拦截自动建审批单附工单号；判定不变(仍拦)。原话命中的按原话建单（老板批的就是用户说的那句）
                        if _hold:
                            reason = route_guard.plan_hold_reason(reason)
                        else:
                            from poc_pharma.shared.approval_gate import attach_approval_ticket
                            reason = await attach_approval_ticket(
                                reason, agent="nova", task=_own if _by_msg else task, chat_id=session_id or ""
                            )
                        # a：与失败回执同构（ok/next_step）——否则 LLM 把纪律拦截当普通失败套用「换个说法重派」=改写绕闸（授权源唯一化的反面）
                        routed = {"ok": False, "风控拦截": reason, "已派工": False,
                                  "next_step": "这是纪律拦截：等老板审批或如实转达原因，绝不改写重派"}
                        _items.append({"block": block, "raw_input": raw_input, "blocked": True,
                                       "cleared": False, "swapped": False, "routed": routed})
                    else:
                        _items.append({"block": block, "raw_input": raw_input, "blocked": False,
                                       "cleared": _cleared, "swapped": _swapped, "routed": None})
            # 第二段：去办。相邻转派一批同时办（上限 NOVA_PARALLEL_ROUTES），其它工具按原顺序单独办。整条 message（含附件读取内容）
            # 随转派进专员的「转派材料」块（不拼进 task）
            from poc_pharma.shared.approval_gate import original_cover
            with original_cover(_cover):
                await self._run_round_tools(_items, content_blocks, session_id, message=message)
            # Nova 自己办的（项目 / 流程 / 系统操作等·非转派）记进本轮集合；转派的由各同事出口自己记
            from poc_pharma.shared.action_claim_guard import note_tools
            note_tools({str(_it["block"].name) for _it in _items
                        if not _it["blocked"] and _it["block"].name not in ROUTE_MAP})
            # 回执按 tool_use 原顺序收（pdf_paths / worker_replies / tool_results 顺序与原来一致）
            for _it in _items:
                block, routed = _it["block"], _it["routed"]
                if _it["swapped"] and isinstance(routed, dict):
                    routed["说明"] = "这件事老板批过：已按审批单原文派工，没有用改写后的说法"
                if isinstance(routed, dict):
                    if routed.get("pdf_paths"):
                        pdf_paths.extend(routed["pdf_paths"])
                    _wr = routed.get("reply") or routed.get("风控拦截") or ""
                    if str(_wr).strip():
                        worker_replies.append(str(_wr))
                # 回执 JSON 化——str(dict) 的 Python repr 对模型是噪音，规整 JSON 才是可靠契约（ok/reply/pdf_paths/error/next_step 字段
                # 语义见 run_route）
                try:
                    import json as _json
                    _receipt = _json.dumps(routed, ensure_ascii=False, default=str)
                except Exception:  # noqa: BLE001
                    _receipt = str(routed)
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": _receipt,
                })
            if not _synthetic:
                messages.append({"role": "user", "content": tool_results})
            timer.mark("tools")
            tool_results_text += "".join(str(tr.get("content", "")) for tr in tool_results)
            from poc_pharma.shared.tool_clip import clip_tool_result
            for _tr in tool_results:  # 模型可见裁剪（价格红线材料上一行已取全文·messages 共享此引用）
                _tr["content"] = clip_tool_result(_tr["content"])
            # 【流式·A2】工具(专员)结果已齐才开闸；guard 帧帧过滤保价格红线
            guard.tool_results_text = tool_results_text
            if _synthetic:
                # 合成的那次转派办完：同事的回答（或拦截话术）直接作答（下面「末轮没出人话→转述专员回复」那条接住），不再调模型
                print("[orchestrator] 强制派工落空 → 已按领域替她派工，同事的回答直接交回")
                break
            # 这一轮只派了一位同事、他已经完整答好 → 他的回答直接给用户，Nova 不再整段重写一遍（实测每题省一整次调用·约 27 积分 / 8
            # 秒）。价格红线过滤 / 保密闸 / 记忆照旧在循环后做。
            _pt = self._passthrough(_round, _items, message, content_blocks)
            if _pt:
                passthrough_text = _pt
                print("[orchestrator] 单派一位同事且已答完整 → 直接交回答（不再整理一遍）")
                break
            _m = effective_model(self.model)
            response = await create_maybe_stream(
                self.client, guard,
                model=_m,
                system=_sys,
                tools=NOVA_TOOLS,
                messages=messages,
                **thinking_mode.request_kwargs(2048, model=_m),
            )
            timer.mark("llm2")
            log_cache_usage(response, "orchestrator")
        result = passthrough_text or self._text_of(response)
        # 【结构性空回复根治】末轮只派工/没说人话→result 为空,改用已查到的真实专员回复转述兜底。
        # 仍在 filter_rx_price 之前,合规过滤照常生效;无专员回复则保持空,交上层重试/兜底。
        if not result.strip() and worker_replies:
            result = "\n\n".join(worker_replies)
        # 输出层合规过滤：处方药回复若含价格，拦截替换（永远是返回前最后一步）
        result = filter_rx_price(result, tool_results_text)
        # 价格红线文本侧（受管制品名 + 价格同现 → 抹价·只调用不改 rx_scrub）——Nova 出口原来没接
        from poc_pharma.shared import rx_scrub
        result = await rx_scrub.scrub_text(result)
        result = scrub_secrets(result)  # 保密闸：藏模型/架构/密钥（价格红线正交·filter 之后）
        # 本轮（Nova 自己 + 派去的同事）一个工具都没真正执行却说「已改好 / 已生效」→ 末尾追加系统核对行
        from poc_pharma.shared.action_claim_guard import guard_action_claims, turn_tools
        result = guard_action_claims(result, turn_tools(), any_tool=True)
        timer.mark("filter")
        timer.done()
        # 记忆只收「过滤后」的最终文本（处方药价不可能入历史）
        await chat_memory.append("orchestrator", session_id, message, result)
        if feishu_chat_id and result:
            await self._send_to_feishu(feishu_chat_id, result, pdf_paths)
        return result

    @staticmethod
    def _passthrough(round_no: int, items: list[dict[str, Any]], message: str,
                     content_blocks: list[dict[str, Any]] | None) -> str:
        """第一轮只派了一位同事、他已完整答好 → 返回他的回答（直接给用户）；否则空串（照旧回 Nova 汇总）。

        只在这些都成立时直通：开关开（NOVA_PASSTHROUGH 默认开·=0 回原样）/ 第一轮 / 这一轮只有一个工具调用且是转派 /
        没被风控拦 / 回执 ok 且有正文 / 同事没自述「未完成/风险」（那种要 Nova 结构化转达）/
        用户原话里没有「然后 / 再 / 同时」这类还有下一步的说法、也没点到两位以上同事（要接着派的留给 Nova）。
        永不抛：判不了 → 空串（回原路）。"""
        try:
            if os.getenv("NOVA_PASSTHROUGH", "1").strip() == "0" or round_no != 1 or len(items) != 1:
                return ""
            it = items[0]
            r = it.get("routed")
            if it.get("blocked") or it["block"].name not in ROUTE_MAP or not isinstance(r, dict):
                return ""
            reply = str(r.get("reply") or "").strip()
            if not r.get("ok") or not reply or r.get("unfinished") or r.get("error"):
                return ""
            from poc_pharma.shared.route_guard import own_words
            words = own_words(str(message or ""), content_blocks)
            if any(m in words for m in _MORE_STEPS):
                return ""
            if sum(1 for n in _COLLEAGUE_NAMES if n in words) >= 2:
                return ""
            ul, rl = _main_lang(words), _main_lang(reply)
            if ul and rl and ul != rl:       # 语言对不上 → 回 Nova 按用户的语言整理
                return ""
            if _attach_counts(message, words) >= 2:   # 附件里多处计数 → 回 Nova 核对后再转述
                return ""
            return reply
        except Exception:  # noqa: BLE001
            return ""

    @staticmethod
    def _has_tool_use(response: Any) -> bool:
        return any(getattr(b, "type", None) == "tool_use" for b in (getattr(response, "content", None) or []))

    def _forced_miss(self, response: Any, message: str, content_blocks: list[dict[str, Any]] | None,
                     replay_task: str) -> tuple[Any, bool]:
        """强制派工落空：返回 (要接着走的回应, 是不是合成的转派)。

        ① must_route 再核一遍（用户原话 + 这次的文字）：核过可以直接答（如 NOVA_FORCE_ROUTE=1 下的寒暄）→ 原回应照常；
        ② 仍必须交同事 → 合成一次转派（反问回放轮交 Aria·task 带原话与选项；其余按 route_guard.synth_route 挑对口同事·
           task = 用户自己说的话）；合成的这次转派照样过派工那一道风控 / 审批，办完同事的回答直接作答；
        ③ 挑不出该交谁 → 抛 ForcedToolMissedError（重试层再试一次，用尽给固定话术）。绝不把这段文字当最终答复。"""
        from poc_pharma.shared import forced_tool_guard, route_guard
        why = route_guard.must_route(message, content_blocks, self._text_of(response))
        if not why and replay_task:
            why = "反问回放"
        if not why:
            return response, False
        tool = "route_to_aria" if replay_task else route_guard.synth_route(message, content_blocks, why)
        forced_tool_guard.note("orchestrator", f"{why}→{tool or '无'}")
        if not tool:
            raise forced_tool_guard.ForcedToolMissedError(why)
        task = replay_task or route_guard.own_words(message, content_blocks).strip() or str(message or "")
        block = SimpleNamespace(type="tool_use", id=f"toolu_qk_{secrets.token_hex(8)}", name=tool,
                                input={"task": task})
        print(f"[orchestrator] 强制派工落空（{why}）→ 按领域合成转派 {tool}")
        return SimpleNamespace(stop_reason="tool_use", content=[block], usage=None), True

    @staticmethod
    async def _boss_cover(hit: Any, session_id: str | None) -> tuple[int, str, str] | None:
        """这次核销是不是「当场核销了一张老板本人终审的单」：是 → (单号, 单子原文, 会话)，交给本轮派工期间的工具层审批闸；
        放行窗命中（不是这一轮核销的）/ 上级或代批人批的 / 查不了 → None（工具层照常按自己的规则审）。"""
        if not isinstance(hit, dict) or hit.get("grace"):
            return None
        try:
            tid = int(hit.get("ticket_id") or 0)
        except (TypeError, ValueError):
            return None
        text = str(hit.get("task_text") or "").strip()
        if not tid or not text:
            return None
        from poc_pharma.shared.approval_gate import decided_by_boss
        if not await decided_by_boss(tid):
            return None
        return (tid, text, str(session_id or ""))

    @staticmethod
    def _text_of(response: Any) -> str:
        """一次模型回应里的第一段文字（思考块不算）；没有 → 空串。"""
        for block in getattr(response, "content", None) or []:
            if getattr(block, "type", None) == "text":
                return str(block.text)
        return ""

    async def _run_round_tools(self, items: list[dict[str, Any]],
                               content_blocks: list[dict[str, Any]] | None,
                               session_id: str | None, message: str | None = None) -> None:
        """第二段：把第一段放行的工具办掉，结果写回各自的 item["routed"]。

        分批：相邻的转派（ROUTE_MAP）并成一批同时办；其它工具是分隔点，按原顺序单独办——先办完它前面那批，再办它，再开
        始它后面的转派。被拦的不执行、也不打断前后的同一批。
        """
        limit = _parallel_routes_limit()
        batch: list[dict[str, Any]] = []

        async def _flush() -> None:
            if not batch:
                return
            if len(batch) == 1 or limit <= 1:
                for it in batch:   # 只有一件 / 应急回退：本任务里直接办（与改前逐字节相同）
                    it["routed"] = await self._route_one(it, content_blocks, session_id, message)
            else:
                await self._route_batch(batch, limit, content_blocks, session_id, message)
            batch.clear()

        for it in items:
            if it["blocked"]:
                continue
            name = it["block"].name
            if name in ROUTE_MAP:
                batch.append(it)
                continue
            await _flush()
            if name in PROJECT_TOOL_NAMES:
                # 项目进度台账等：Nova 自己办，不派工
                it["routed"] = await run_project_tool(name, it["raw_input"])
            else:
                # 未知工具名：照旧交 run_route 回结构化错误
                it["routed"] = await self._route_one(it, content_blocks, session_id, message)
        await _flush()

    async def _route_one(self, it: dict[str, Any], content_blocks: list[dict[str, Any]] | None,
                         session_id: str | None, message: str | None = None) -> Any:
        """办一件转派。透传原始媒体 → 被派的专员也能亲眼看到原图/原件（不只 Nova 改写的文字）；message（本轮整条消息·含附件读取内
        容）+ chat_id（对话前情）→ 专员的「转派材料」块；approval_cleared 只给第一段核销上的那一件。"""
        _cleared = bool(it["cleared"])
        return await run_route(
            it["block"].name, it["raw_input"], self.workers,
            content_blocks=content_blocks, chat_id=session_id,
            approval_cleared=_cleared, user_message=message,
        )

    async def _route_batch(self, batch: list[dict[str, Any]], limit: int,
                           content_blocks: list[dict[str, Any]] | None,
                           session_id: str | None, message: str | None = None) -> None:
        """一批转派同时办（最多 limit 件同时在跑）。

        每件一个独立任务、各带一份上下文副本：审批放行标记（dispatch_clearance）、Aria 的 PDF 路径、
        各同事的记忆注入块都只在自己那件里，互不串号；办完把副作用标记与产出文件带回（_merge_child_context）。
        一件抛错只记成那一件的失败回执，不拖垮其它件（已办成的不会因整轮重跑而重办）。
        Nova 这一轮被取消（外层超时）→ 各件随之取消，不留孤儿任务。
        """
        sem = asyncio.Semaphore(limit)

        async def _one(it: dict[str, Any]) -> Any:
            async with sem:
                from poc_pharma.shared import output_files
                output_files.reset()   # 本件自己的产出清单（只在本件上下文）→ 办完按原顺序并回
                try:
                    return await self._route_one(it, content_blocks, session_id, message)
                except Exception as exc:  # noqa: BLE001
                    key = ROUTE_MAP.get(it["block"].name, "")
                    print(f"[nova-parallel] {key} 转派失败: {type(exc).__name__}: {exc}")
                    return {"ok": False, "worker": key,
                            "error": f"同事服务暂时没接住（{type(exc).__name__}）",
                            "next_step": "若仍需要这位同事办这件事，可换个说法重新指派一次或换一位对口同事；"
                                         "办不成就如实告知老板，绝不虚构结果"}

        ctxs = [contextvars.copy_context() for _ in batch]
        tasks = [asyncio.create_task(_one(it), context=ctx) for it, ctx in zip(batch, ctxs, strict=True)]
        try:
            results = await asyncio.gather(*tasks)
        except BaseException:
            for t in tasks:   # 取消 / 意外中断：没办完的一并收掉，不留孤儿任务在后台继续派工
                t.cancel()
            raise
        for it, ctx, res in zip(batch, ctxs, results, strict=True):
            it["routed"] = res
            _merge_child_context(ctx)

    async def _send_to_feishu(
        self, chat_id: str, text: str, pdf_paths: list[str] | None = None
    ) -> None:
        """把汇总结果发到飞书：先发文字，再发 worker 产出的 PDF。"""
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
        """获取 4 大能力清单"""
        return [
            {"id": "intent_recognition", "name": "意图识别", "version": "v1.0"},
            {"id": "multi_agent_coord", "name": "多 Agent 协同", "version": "v1.0"},
            {"id": "risk_control", "name": "风控", "version": "v1.0"},
            {"id": "task_state_mgmt", "name": "任务状态管理", "version": "v1.0"},
        ]
