"""深度研究工具（落地方案 增值升级）：跨多份文档综合，给带出处的精准答案。

与普通检索的区别：普通=一问一查一答；深度研究=把复杂问题**拆成几个子问题→各自检索→
汇总多篇资料综合成一个带引用的答案**。适合"对比/综述/多跳"类问题。

2.0 增强（FF_RESEARCH_V2 默认关=回 行为）：
- 反思补查：综合前让模型自查「还缺什么角度」→ 最多补一轮检索（多跳/对比类明显提质）；
- 编号引用：资料按来源编号 [1][2]，答案内可引用 + 文末来源清单（更像正经研究报告）。
始终生效（语义不变的纯提速）：子问题**并行**检索（原来串行）。
progress 回调：research(..., progress=fn) 每个阶段回报（plan/search/reflect/synthesize/done），
供前端流式直播研究过程；不传=零变化。

价格红线正交：检索本就排除机密(sensitivity<>confidential)+ Rx 名标记；综合答案出口过 filter_rx_price。
防手抖：Redis 锁。LLM 失败/无资料 → 友好返回，不崩。
"""
from __future__ import annotations

import asyncio
import json
import os
from typing import Any

from poc_pharma.shared.content_pack import text as content_text

_DEPOSIT_TASKS: set = set()   # 研究沉淀 fire-and-forget 任务持引用防 GC


class _SkipDepositError(Exception):
    """联网材料跳过沉淀的控制流哨兵（被外层 except 吞掉=静默跳过）。"""

_MAX_SUBQ = int(os.getenv("RESEARCH_MAX_SUBQUERIES", "4"))
_PER_Q_TOPK = int(os.getenv("RESEARCH_PER_QUERY_TOPK", "4"))
_DEADLINE = float(os.getenv("RESEARCH_DEADLINE", "90"))
_REFLECT_MAX = int(os.getenv("RESEARCH_REFLECT_MAX", "2"))   # 反思补查子问题上限


def _v2() -> bool:
    """2.0 增强（反思补查+编号引用）开关。默认开（FF_RESEARCH_V2=0 一键回旧）；统一走 ff()（原直读 getenv=全仓唯一不走
    feature_flags 咽喉的 FF_，登记口径不一致）。"""
    from poc_pharma.shared.feature_flags import ff
    return ff("RESEARCH_V2", default=True)


def _model() -> str:
    from poc_pharma.shared.model_registry import default_model, effective_model
    return effective_model(default_model())


# 共享工具 schema（接进 Iris/Aria/Atlas）。强边界：只在复杂/跨多篇时用，简单查一篇仍用 search_knowledge_base。
DEEP_RESEARCH_SCHEMA: dict[str, Any] = {
    "name": "deep_research",
    "description": (
        "【深度研究·跨多篇资料综合】当用户的问题需要**综合多篇资料 / 对比 / 综述 / 把几方面凑一起讲**时用"
        "（例：『把咱们的资质+配送+合作政策综合起来给客户讲讲』『对比 A 方案和 B 方案』『系统梳理一下 XX』）。"
        "它会把问题拆成几个子问题、跨多篇资料检索、综合成带出处的答案（较慢，约 10-20 秒）。"
        "**简单查一篇资料 / 查个具体事实，仍用 search_knowledge_base，不要用本工具**（那个更快）。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "要深入研究的复杂问题（原话即可）"},
        },
        "required": ["query"],
    },
}


async def deep_research_tool(query: str = "", chat_id: str | None = None) -> dict[str, Any]:
    """Agent 工具入口：scope=公司知识库(internal)+当前会话**双 scope 合并**，与search_knowledge_base 同口径（第13轮红⑤：原来
    只查会话 scope——公司知识库全落internal，飞书/聊天里点深研永远「没找到资料」，付费 SKU 一个入口通一个入口哑·研究沉
    淀也落进一次性会话 scope=资产散失。修 search_knowledge_base 时漏了这里）。"""
    # 计费只按积分：所有企业都能用；每次的模型用量与联网按次搜索照常按积分扣（本工具跑在 /ask 里，积分用尽/透支封顶由
    # service_base._blocked_by_points 在入口拦）。
    from poc_pharma.shared.kb_tool import current_chat_id
    cid = chat_id or current_chat_id.get("")
    base_internal = os.getenv("KB_INTERNAL_SCOPE", "internal")
    try:
        from poc_pharma.shared.kb_tool import _internal_scope
        internal = await _internal_scope(base_internal, cid)
    except Exception:  # noqa: BLE001 派生失败→裸 internal 向后兼容(同 kb_tool 口径)
        internal = base_internal
    scopes = [internal] + ([cid] if cid and cid not in (internal, base_internal) else [])
    scopes = [s for s in scopes if s]
    if not scopes:
        return {"error": "当前没有可检索的知识库资料。"}
    # 主 scope=internal：检索合并两边，沉淀落公司知识库（不再散在一次性会话里）。
    return await research(query, scope=scopes[0], extra_scopes=scopes[1:])


async def _emit(progress: Any, stage: str, **detail: Any) -> None:
    """进度直播（fail-open）：progress 可为同步/异步 callable(stage, detail)。回调挂了不拖研究。"""
    if progress is None:
        return
    try:
        r = progress(stage, detail)
        if hasattr(r, "__await__"):
            await r
    except Exception:  # noqa: BLE001
        pass


# ── 调研方法论（市场调研三件套之①）。
# 只加提示词不动引擎；非市场类研究(如药品资料/内部制度)零变化——防止章法框架带偏普通问答。
_MARKET_HINTS = ("竞品", "市场", "调研", "行业", "友商", "对手", "趋势", "商业模式",
                 "定价策略", "渠道", "标杆", "对比分析")
_METHOD_BLOCK = content_text("research.method_market")


# ── 财务方法论（财务分析批·对标财报解读/估值复核模板）：财务类课题才注入。
_FIN_HINTS = ("财报", "财务分析", "估值", "利润率", "毛利", "现金流", "资产负债",
              "损益", "营收分析", "成本结构", "盈利能力")
_FIN_METHOD_BLOCK = content_text("research.method_finance")


def method_block(query: str) -> str:
    """财务类 → 财务章法；其余 → 空串（零影响）。"""
    q = query or ""
    if any(w in q for w in _FIN_HINTS):
        return _FIN_METHOD_BLOCK
    return _METHOD_BLOCK if any(w in q for w in _MARKET_HINTS) else ""


def _parse_json_list(raw: str, cap: int) -> list[str]:
    """LLM 回的 JSON 字符串数组 → 清洗后的列表。解析失败交给调用方兜底。"""
    if raw.startswith("```"):
        raw = raw.split("```", 2)[1].lstrip("json").strip() if "```" in raw[3:] else raw.strip("`")
    return [str(q).strip() for q in json.loads(raw) if str(q).strip()][:cap]


async def _decompose(client: Any, query: str) -> list[str]:
    """把复杂问题拆成 2-4 个检索子问题。失败/简单 → 就用原问题。"""
    sys = content_text("research.decompose_sys").format(n=_MAX_SUBQ)
    try:
        resp = await asyncio.wait_for(
            client.messages.create(model=_model(), max_tokens=400, system=sys,
                                    messages=[{"role": "user", "content": query}]),
            timeout=_DEADLINE)
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(resp, "deep_research")   # 补计费(原绕过咽喉=白送)
        raw = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text").strip()
        return _parse_json_list(raw, _MAX_SUBQ) or [query]
    except Exception:  # noqa: BLE001
        return [query]


async def _search_many(scopes: str | list[str], queries: list[str], seen: set[tuple],
                       chunks: list[dict[str, Any]]) -> None:
    """多个子问题 × 多个 scope **并行**检索，按 (scope,来源,片号) 去重并入 chunks。
    单个子问题失败不拖垮整体。第13轮红⑤：支持多 scope（公司库+会话）合并检索。"""
    from poc_pharma.shared import knowledge_base as kb

    _sc = [scopes] if isinstance(scopes, str) else [s for s in scopes if s]

    async def _one(sc: str, sq: str) -> list[dict[str, Any]]:
        try:
            return await kb.search(sc, sq, top_k=_PER_Q_TOPK)
        except Exception:  # noqa: BLE001
            return []

    for hits in await asyncio.gather(*[_one(sc, sq) for sc in _sc for sq in queries]):
        for h in hits:
            k = (h.get("source_name"), h.get("chunk_idx"))
            if k not in seen:
                seen.add(k)
                chunks.append(h)


async def _reflect(client: Any, query: str, subqs: list[str],
                   chunks: list[dict[str, Any]]) -> list[str]:
    """2.0 反思补查：综合前自查「还缺什么角度没查到」→ 最多补 _REFLECT_MAX 个检索问题。失败→[]。"""
    try:
        digest = "\n".join(f"- [{c.get('source_name')}] {str(c.get('text', ''))[:100]}"
                           for c in chunks[:10])
        sys = content_text("research.reflect_sys").format(n=_REFLECT_MAX)
        resp = await asyncio.wait_for(
            client.messages.create(model=_model(), max_tokens=300, system=sys,
                                    messages=[{"role": "user", "content":
                                               f"问题：{query}\n已拆子问题：{subqs}\n已检索到：\n{digest}"}]),
            timeout=_DEADLINE)
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(resp, "deep_research")
        raw = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text").strip()
        return _parse_json_list(raw, _REFLECT_MAX)
    except Exception:  # noqa: BLE001
        return []


def _web_enabled() -> bool:
    """联网检索 lane。默认关：FF_RESEARCH_WEB=1 才点亮。走 Anthropic 服务端 web_search 工具（经中央网关代理·出口可控·计费照
    usage 走 log_cache_usage）。"""
    from poc_pharma.shared.feature_flags import ff
    return ff("RESEARCH_WEB", default=False)


def _web_domain_filter() -> dict:
    """联网检索的域名过滤参数。

    env `RESEARCH_WEB_ALLOWED_DOMAINS`（逗号分隔）设了 → 只允许这些域（白名单优先·
    结构性削攻击面）；未设 → 退而用 `RESEARCH_WEB_BLOCKED_DOMAINS` 黑名单；都没设 →
    不限（行为与今天一致）。厂商可按客户行业配白名单（如医药行业只放行监管/行业站点）。"""
    allowed = [d.strip() for d in os.getenv("RESEARCH_WEB_ALLOWED_DOMAINS", "").split(",") if d.strip()]
    if allowed:
        return {"allowed_domains": allowed}
    blocked = [d.strip() for d in os.getenv("RESEARCH_WEB_BLOCKED_DOMAINS", "").split(",") if d.strip()]
    if blocked:
        return {"blocked_domains": blocked}
    return {}


def _web_tool_type() -> str:
    """web_search 服务端工具版本：默认 20250305（直接搜）；要试动态过滤版设 env RESEARCH_WEB_TOOL_TYPE=web_search_20260209。"""
    # 新版（会自己写程序连搜）6 次额度一下用光、搜到 10 个来源却写「额度用完无法检索」，一次 192 秒；旧版直接搜 41–49 秒出
    # 完整要点、地区参数照样生效 → 默认旧版，要试新版设 env。
    return os.getenv("RESEARCH_WEB_TOOL_TYPE", "web_search_20250305")


_WEB_MAX_USES = int(os.getenv("RESEARCH_WEB_MAX_USES", "6"))   # 每次深研最多搜网次数（成本闸）
# 联网调用独立时限（服务端 web_search 是多轮工具循环，单跑 27-44s·深研全流程前面已连发多个 LLM 调用，网关速率闸下排队+
# 重试会把共用 90s 的 _DEADLINE 耗尽 → 恒超时）
_WEB_DEADLINE = float(os.getenv("RESEARCH_WEB_DEADLINE", "150"))


async def _web_search(client: Any, query: str, subqs: list[str], region: str = ""
                      ) -> tuple[str, list[str], Any]:
    """外网检索：一次带 web_search 服务端工具的调用，拿「带来源 URL 的要点」。

    返回 (材料文本, 来源URL列表, resp)；失败/无结果 → ("", [], None)，绝不拖垮本地检索主链。计费不在本函数做——本函数可
    能跑在独立线程的独立 loop 里（见 research 内注释），log_cache_usage 的落库会跨 loop 用 asyncpg 连接=必崩，resp 交
    回主 loop 计费。价格红线正交：web 材料与 KB 材料合进同一综合调用，出口照过 filter_rx_price + scrub_secrets。
    """
    sys = content_text("research.web_sys")
    # 地区由 market_region.resolve 定（问题明说 > 公司设置 > 提问语言）
    tool: dict[str, Any] = {"type": _web_tool_type(), "name": "web_search",
                            "max_uses": _WEB_MAX_USES, **_web_domain_filter()}
    if region:
        from poc_pharma.shared import market_region
        sys += "\n" + market_region.instruction(region)
        tool = market_region.tool_with_location(tool, region)
    q_text = "主问题：" + query + ("\n子问题：" + "；".join(subqs[:4]) if subqs else "")
    resp = None
    # 上游 web_search 偶发抖动（limit exceeded/超时·实测约 1/3 概率）→ 快速重试一次
    for _attempt in range(2):
        try:
            resp = await asyncio.wait_for(
                client.messages.create(
                    model=_model(), max_tokens=2000, system=sys,
                    tools=[tool],
                    messages=[{"role": "user", "content": q_text}]),
                timeout=_WEB_DEADLINE)
            break
        except Exception:  # noqa: BLE001 - 首试失败重试一次；再失败走下方统一回落
            resp = None
    try:
        if resp is None:
            return ("", [], None)
        text = "".join(getattr(b, "text", "") for b in resp.content
                       if getattr(b, "type", "") == "text").strip()
        urls: list[str] = []
        for b in resp.content:   # 服务端检索结果块：success 的 content 是列表，error 是对象——先分支
            if getattr(b, "type", "") == "web_search_tool_result":
                c = getattr(b, "content", None)
                if isinstance(c, list):
                    for r in c:
                        u = getattr(r, "url", "") or (r.get("url", "") if isinstance(r, dict) else "")
                        if u and u not in urls:
                            urls.append(u)
        return (text, urls[:10], resp) if text else ("", [], resp)
    except Exception:  # noqa: BLE001 - 外网 lane 任何失败都静默回落纯本地（主链不受影响）
        return ("", [], None)


async def research(
    query: str, scope: str = "internal", *, anthropic_client: Any = None,
    progress: Any = None, extra_scopes: list[str] | None = None, eid: Any = None,
) -> dict[str, Any]:
    """深度研究：拆子问题→并行检索→(2.0 反思补查)→综合成带出处的答案。返回 {answer, sources, sub_queries}。

    scope=主 scope（锁与沉淀都挂它）；extra_scopes=检索时额外合并的 scope
    （第13轮红⑤：Agent 工具入口传 [会话]，与 search_knowledge_base 双 scope 口径对齐）。"""
    q = (query or "").strip()
    if not q:
        return {"error": "请输入要研究的问题"}
    if not await _lock(scope):
        return {"note": "正在研究中，请稍候"}
    try:
        from poc_pharma.shared.rx_filter import filter_rx_price
        client = anthropic_client
        if client is None:
            from poc_pharma.shared.llm_client import AsyncAnthropic
            client = AsyncAnthropic(internal=True)   # 机器生成的子问题,分池防刷真实对话窗
        await _emit(progress, "plan")
        subqs = await _decompose(client, q)
        await _emit(progress, "search", sub_queries=subqs)
        # 联网 lane 并行起跑（三轮实测定位）：单调 27-44s 恒成功、进主流程恒超时——web 调用的网络读被反复饿死直至上游断连重试打
        # 满时限。故隔离到**独立线程的独立 loop**（新 client），与主流程完全解耦；失败仍静默回落（函数内吞）。
        web_task = None
        region = ""
        if _web_enabled():
            await _emit(progress, "web_search")
            try:
                from poc_pharma.shared import market_region
                region = await market_region.resolve(q, eid)   # eid：深研页（main 进程）由调用方传企业号
            except Exception:  # noqa: BLE001 - 判不出地区 → 不限（原行为）
                region = ""

            def _web_in_thread() -> tuple[str, list[str], Any]:
                from poc_pharma.shared.llm_client import AsyncAnthropic
                return asyncio.run(_web_search(AsyncAnthropic(internal=True), q, subqs, region))

            web_task = asyncio.create_task(asyncio.to_thread(_web_in_thread))
        seen: set[tuple] = set()
        chunks: list[dict[str, Any]] = []
        _all_scopes = [scope] + [s for s in (extra_scopes or []) if s and s != scope]
        await _search_many(_all_scopes, subqs, seen, chunks)
        # 2.0 反思补查（FF）：综合前自查缺口 → 补一轮并行检索。补查也计费。
        extra: list[str] = []
        if _v2() and chunks:
            await _emit(progress, "reflect", chunks=len(chunks))
            extra = await _reflect(client, q, subqs, chunks)
            if extra:
                await _emit(progress, "search_more", queries=extra)
                await _search_many(_all_scopes, extra, seen, chunks)
        # 联网 lane 收口（起跑在上方·与本地检索并行）；计费回主 loop 做（线程里落库必崩）
        web_material, web_urls, _web_resp = (await web_task) if web_task is not None else ("", [], None)
        if _web_resp is not None:
            from poc_pharma.shared.llm_cache import log_cache_usage
            log_cache_usage(_web_resp, "deep_research_web")
        if web_material:
            # 外部网络材料进入本研究会话 → 打污染标记（scope 常=会话 chat_id）。长期记忆管道（主题页蒸馏/经验语料）见标记即跳过；研
            # 究答案本身出口仍走rx_scrub（价格红线正交·此标记只管"别沉淀"，不管"别回答"）。
            try:
                from poc_pharma.shared import taint
                await taint.mark_tainted(scope, "web_search")
                for _s in (extra_scopes or []):
                    await taint.mark_tainted(_s, "web_search")
            except Exception:  # noqa: BLE001 标记层非承重
                pass
        # 计费只按积分。
        if not chunks and not web_material:
            hint = ("资料库里没找到相关内容，建议先建库或换个问法"
                    if not _web_enabled() else
                    "资料库和网络检索都没找到相关内容，建议换个问法或补充资料")
            return {"error": hint, "sub_queries": subqs}
        # 价格红线：深度研究走 kb.search 原始检索，绕开了 kb_tool 的「Rx 名+价」标记——这里补上同一套检测：任一片含处方药名+价格
        # → 给 filter_rx_price 传结构化标记，综合答案里的价格被兜掉。
        rx_marker = ""
        try:
            from poc_pharma.shared.kb_tool import _PRICE_PAT, _rx_product_names
            rx_names = await _rx_product_names()
            if rx_names and any(_PRICE_PAT.search(c.get("text", ""))
                                and any(n in c.get("text", "") for n in rx_names) for c in chunks):
                rx_marker = "is_prescription compliance_note 受管制品类 依规不展示价格"
        except Exception:  # noqa: BLE001 检测失败不阻断(默认无标记·答案仍过 filter)
            pass
        await _emit(progress, "synthesize", chunks=len(chunks))
        # 每片截断，防 token 爆（多片综合时尤其重要）。2.0=按来源编号 [1][2]，1.0=按来源名。
        use = chunks[:20]
        src_order: list[str] = []
        if _v2():
            for c in use:
                s = str(c.get("source_name"))
                if s not in src_order:
                    src_order.append(s)
            idx = {s: i + 1 for i, s in enumerate(src_order)}
            material = "\n\n".join(
                f"[{idx[str(c.get('source_name'))]}] 来源：{c.get('source_name')}\n{c.get('text', '')[:1200]}"
                for c in use)
            if web_material:
                material += "\n\n[W] 网络公开信息（外部检索·引用时标 [W] 并给来源网址）：\n" + web_material[:4000]
            sys = (content_text("research.answer_numbered_sys")
                   + method_block(q))
        else:
            material = "\n\n".join(f"[来源：{c.get('source_name')}]\n{c.get('text', '')[:1200]}"
                                   for c in use)
            if web_material:
                material += "\n\n[来源：网络公开信息]\n" + web_material[:4000]
            sys = (content_text("research.answer_named_sys") + method_block(q))
        resp = await asyncio.wait_for(
            client.messages.create(model=_model(), max_tokens=2000, system=sys,
                                   messages=[{"role": "user", "content": f"问题：{q}\n\n资料：\n{material}"}]),
            timeout=_DEADLINE)
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(resp, "deep_research")   # 补计费
        answer = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text").strip()
        answer = filter_rx_price(answer, rx_marker)   # 价格红线兜底(检索含Rx名+价→rx_marker 触发兜掉)
        if web_material:
            # 价格红线纵深（联网 lane 专属）：网络材料无结构化 Rx 标记，filter_rx_price 会空转——
            # 补文本侧清洗（品名+价格同现→抹价），受管制品类在任何路径 0 价（第一红线）。
            from poc_pharma.shared import rx_scrub
            answer = await rx_scrub.scrub_text(answer)
        # 保密兜底：深度研究是员工可直接下指令的 LLM 输出面（"研究一下你自己用什么模型"）→过保密闸(自曝模型/架构/密钥→整条换保
        # 密话术)。价格红线正交、fail-open。
        from poc_pharma.shared.secrecy_filter import scrub_secrets
        answer = scrub_secrets(answer)
        # 防幻觉「数字落地核对」(补齐第3道·拿原文片当出处池)：综合答案里的金额若在检索到的原文里找不到出处→留痕+尾部软提示，不
        # 拦不改写（同 D1 口径，价格红线才硬兜）。多篇综合最易瞎编数字，且 Agent 层核对会被工具结果"洗白"，故补在工具内。
        answer = _ground_numbers(answer, material)
        if _v2() and src_order:
            sources = src_order   # 2.0：来源按引用编号排序 + 文末清单（与答案里 [n] 对得上）
            answer = answer.rstrip() + "\n\n📚 来源\n" + "\n".join(
                f"[{i + 1}] {s}" for i, s in enumerate(src_order))
        else:
            sources = sorted({str(c.get("source_name")) for c in chunks if c.get("source_name")})
        if web_urls:
            sources = list(sources) + [f"网络来源 {u}" for u in web_urls]
        if web_material and region:
            from poc_pharma.shared import market_region
            answer = (answer.rstrip() + f"\n\n🌐 联网搜索范围：{market_region.label(region)}"
                      + ("" if region == market_region.GLOBAL else "（要看全球的，说一声「搜全球」）"))
        if _web_enabled() and not web_material:
            # 诚实性：联网开着但这次没取到（上游抖动/超时·静默回落本地）——要说，否则老板以为结论已含外部行情（上游 web_search 偶发
            # limit 抖动）。
            answer = (answer.rstrip()
                      + "\n\n⚠️ 本次联网检索未成功（稍后重试即可），以上结论仅基于本地资料。")
        out = {"answer": answer, "sources": sources, "sub_queries": subqs + extra,
               "chunks_used": len(chunks)}
        if web_material:
            out["web_used"] = True
        # 研究成果自动沉淀(KB2.0·定案v2):答案给老板,成果静默进沉淀区。用「研究沉淀-」前缀（与上传资料区分·检索不再按付费档位过
        # 滤）; fire-and-forget:沉淀失败绝不影响研究交付。
        if web_material:
            # （意图兑现）：含外部网络材料的研究成果**不进知识库沉淀**——外来内容一旦沉淀会被检索/蒸馏长期复读（scope 打标法无消费方
            # =空转，这里直接拦）。
            print("[deep_research] 本次含联网材料，按纪律跳过自动沉淀")
        try:
            if web_material:
                raise _SkipDepositError()
            import asyncio as _aio

            async def _deposit() -> None:
                try:
                    from poc_pharma.shared import knowledge_base, rx_scrub, soul_evolution
                    body = f"研究问题:{q}\n\n{answer}\n\n依据资料:" + "、".join(
                        str(s) for s in (sources or [])[:10])
                    body = await rx_scrub.scrub_text(body)   # 价格红线:落库前文本侧清洗(品名+价同现→抹价)
                    await knowledge_base.ingest_document(
                        scope, f"{soul_evolution.RESEARCH_KB_PREFIX}{q[:40]}",
                        body, kind="research", uploaded_by="深度研究")
                except Exception:  # noqa: BLE001
                    pass
            t = _aio.get_running_loop().create_task(_deposit())
            _DEPOSIT_TASKS.add(t)
            t.add_done_callback(_DEPOSIT_TASKS.discard)
        except Exception:  # noqa: BLE001
            pass
        await _emit(progress, "done", chunks=len(chunks))
        return out
    finally:
        await _release(scope)


_GROUND_NOTE = "💡 以上数字以原始资料为准"
# 按本轮用户原话的语种给（shared/turn_lang·没登记 / 判不出 = 上面中文原句）
_GROUND_NOTE_I18N = {
    "zh": _GROUND_NOTE,
    "en": "💡 The figures above are subject to the original sources",
    "ms": "💡 Angka di atas tertakluk kepada sumber asal",
}


def _ground_numbers(answer: str, material: str) -> str:
    """综合答案里「原文找不到出处的金额」→ 留痕 + 尾部软提示（幂等）。价格红线(Rx 0 价)正交。

    复用已验证的 number_grounding.find_ungrounded_amounts（去千分位+整数/小数互认）；
    出处池=本轮检索到的原文片（material）。检测/留痕失败一律不阻断（默认放行答案）。
    """
    if not answer or any(n in answer for n in _GROUND_NOTE_I18N.values()):
        return answer
    try:
        from poc_pharma.shared.number_grounding import find_ungrounded_numbers
        bad = find_ungrounded_numbers(answer, material)   # 金额+业务数量(防线5)统一核对
    except Exception:  # noqa: BLE001 核对失败不阻断
        return answer
    if not bad:
        return answer
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("ungrounded_amount", agent="deep_research", amounts=bad[:5], count=len(bad))
    except Exception:  # noqa: BLE001
        pass
    try:
        from poc_pharma.shared.turn_lang import pick
        note = pick(_GROUND_NOTE_I18N)
    except Exception:  # noqa: BLE001
        note = _GROUND_NOTE
    return answer.rstrip() + "\n\n" + note


async def _lock(scope: str) -> bool:
    try:
        import redis.asyncio as aioredis
        r = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                              socket_connect_timeout=2, socket_timeout=2)
        # 联网 lane 重试后最坏 300s+，锁 120s 会中途过期→并行双跑+误删他人锁。盖住最坏值。
        return bool(await r.set(f"research:lock:{scope}", "1", nx=True, ex=600))
    except Exception:  # noqa: BLE001
        return True


async def _release(scope: str) -> None:
    try:
        import redis.asyncio as aioredis
        r = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                              socket_connect_timeout=2, socket_timeout=2)
        await r.delete(f"research:lock:{scope}")
    except Exception:  # noqa: BLE001
        pass
