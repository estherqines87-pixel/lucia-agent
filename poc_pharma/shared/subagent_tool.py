"""子Agent —— 会拆活的小助手。

一个 Agent 接到复杂任务时，可把它拆成几块、**并行派给轻量小助手**同时做，最后由父 Agent 汇总。
- 小助手 = 聚焦的 Claude 调用（默认便宜模型 Haiku·**无工具**·只按父 Agent 给的信息起草/分析一块）。
- 父 Agent（Opus/Sonnet）先用自己的工具查好事实 → 拆活派下去 → 拿回各块 → 汇总成完整回复。

**FF_SUBAGENTS 默认关 → 零变化**（关时本工具返回提示，Agent 自己直接做）。

价格红线正交（三层不依赖本模块）：小助手**不碰数据库、不递归调工具**（只看父 Agent 写进 instruction 的信息）→
无价格访问面；每块结果再过一遍 `filter_rx_price`；父 Agent 最终输出仍过 filter_rx_price + risk_check。
并发：小助手走**独立信号量**（不与父 Agent 抢同一个 LLM 闸 → 避免父等子、子等闸的死锁），并发可配。

模型（ay62）：**小助手与父 Agent 用同一个模型**（按企业当前模型 `effective_model` 解析）；`SUBAGENT_MODEL` env 设了才
覆盖（留作将来"按 Agent 混合模型"的钩子）。
"""
from __future__ import annotations

import asyncio
import os
from typing import Any

from poc_pharma.shared.content_pack import text as content_text

_MAX = int(os.getenv("SUBAGENT_MAX_TASKS", "4"))                       # 单次最多拆几块
_SUB_SEM = asyncio.Semaphore(int(os.getenv("SUBAGENT_CONCURRENCY", "8")))  # 小助手独立并发闸


def _sub_model() -> str:
    """小助手模型：默认与父/企业同款(effective_model)；SUBAGENT_MODEL 设了才覆盖。"""
    override = os.getenv("SUBAGENT_MODEL", "").strip()
    if override:
        return override
    from poc_pharma.shared.model_registry import default_model, effective_model
    return effective_model(default_model())
_SUB_DEADLINE = float(os.getenv("SUBAGENT_DEADLINE", "60"))

# 防幻觉（ay62 ：子Agent 也不许有任何幻觉）。小助手【没有任何查询工具】→ 结构上只能用父 Agent 写进 instruction 的信息；
# 再叠主 Agent 同一套通用合规铁律(pharma_base.yaml·单一来源)。
_SUB_BASE = content_text("review.sub_base")
# 父 Agent 花名（#15 soul 继承：子助手要知道自己在协助哪位同事，语气/团队感一致）。
# 本地定义避免 import usage_tracker 拖入 db 依赖链。
_PARENT_CN = {"orchestrator": "Nova·中控", "sales": "Aria·销售", "client": "Iris·客户管家",
              "cockpit": "Atlas·经营", "concierge": "Ann·客服", "secretary": "Esther·秘书"}
_compliance_cache: str | None = None
_thinking_cache: str | None = None


def _compliance_rules() -> list[str]:
    """读主 Agent 同一份通用合规铁律(单一来源)；读不到→空（仍有 _SUB_BASE 兜底）。

    改走 load_jinnang() 而非直读 universal/pharma_base.yaml——剥离态(客户镜像删了本地YAML)时它自动从中央投射，不再静默
    丢掉合规文本块；中央/开发机(本地有)照读本地=零变化。
    """
    try:
        from poc_pharma.jinnang.jinnang_loader import load_jinnang
        data = load_jinnang() or {}
        rules = data.get("compliance_rules", [])
        return [str(r) for r in rules] if isinstance(rules, list) else []
    except Exception:  # noqa: BLE001
        return []


def _compliance_block() -> str:
    """主 Agent 同套合规铁律文本块（进程内缓存一次）。"""
    global _compliance_cache
    if _compliance_cache is None:
        rules = _compliance_rules()
        _compliance_cache = ("\n" + content_text("persona.head_compliance") + "\n"
                             + "\n".join(f"- {r}" for r in rules)) if rules else ""
    return _compliance_cache


def _thinking_block() -> str:
    """主 Agent 同套 U型思考准则（thinking_principles）——子助手也是团队一员，继承同样的
    「不懂就说不懂绝不硬编 / 想清楚就做到底别只宣布不交付 / 抓本质」。与 compliance 同源
    走 load_jinnang（剥离态中央投射不落盘）。进程内缓存一次。"""
    global _thinking_cache
    if _thinking_cache is None:
        rules: list[str] = []
        try:
            from poc_pharma.jinnang.jinnang_loader import load_jinnang
            data = load_jinnang() or {}
            r = data.get("thinking_principles", [])
            rules = [str(x) for x in r] if isinstance(r, list) else []
        except Exception:  # noqa: BLE001
            rules = []
        _thinking_cache = ("\n\n【理解与思考准则（U型思考·与团队一致）】\n"
                           + "\n".join(f"- {r}" for r in rules)) if rules else ""
    return _thinking_cache


def _sub_system(parent_agent: str = "") -> str:
    """小助手系统提示（#15 soul 继承）= 父 Agent 团队身份/口径 + 「无工具·只用给定信息·绝不编」
    + 主 Agent 同套 U型思考准则 + 同套合规铁律。父身份+U型思考+合规让子助手语气/思路/团队感/
    专业口径与主 Agent 一致（继承 soul），但结构上仍无工具、无库、无独立记忆——价格红线/防幻觉三层
    不依赖本层。"""
    persona = _PARENT_CN.get(str(parent_agent or ""), "")
    head = (content_text("review.sub_head").format(persona=persona)
            if persona else "")
    return head + _SUB_BASE + _thinking_block() + _compliance_block()

DELEGATE_SCHEMA: dict[str, Any] = {
    "name": "delegate_subtasks",
    "description": (
        "把一个复杂任务【拆成几块、并行交给小助手同时做】，再由你汇总，效率更高。"
        "当一个请求能拆成多块相对独立的子活时用（例：同时起草报价说明+配套话术+风险提示；或多个产品分别分析）。"
        "**先用你自己的工具查好事实数据**（报价/库存/客户等），把每块需要的信息**写进该块 instruction**——"
        "小助手没有查库能力，只按你给的信息起草/分析。最多 4 块；拆 2 块以上才值得用。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "shared_context": {
                "type": "string",
                "description": ("【所有子块共享的背景】把这次任务的共同上下文写一次——客户/项目是谁、"
                                "你已查到的关键事实、要统一的口径。小助手都会先读它再做各自那块（相互告知，"
                                "不必每块重复写）。选填但强烈建议填。"),
            },
            "subtasks": {
                "type": "array",
                "description": "要并行做的子任务（2-4 块）",
                "items": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "description": "这块的简短名（如『配套话术』）"},
                        "instruction": {"type": "string", "description": "这块要做什么 + 该块特有的信息（共同背景写 shared_context 即可）"},
                    },
                    "required": ["title", "instruction"],
                },
            },
        },
        "required": ["subtasks"],
    },
}


async def _run_one(client: Any, instruction: str, *, parent_agent: str = "",
                   shared_context: str = "") -> str:
    """跑一块：独立并发闸 + 超时 + 异常兜底；结果过 filter_rx_price（价格红线）。

    #15 交接：shared_context = 父 Agent 写的共同背景（它用自己的工具/记忆查好后下发），
    拼在这块 instruction 前 → 所有子块共享同一背景 = 相互告知。父 Agent 的输出本身已过价格红线，
    写进背景的内容不含 Rx 价；子块结果再过一次 filter_rx_price 兜底。"""
    from poc_pharma.shared.rx_filter import filter_rx_price
    text = ""
    ctx = (f"【本次任务的共同背景（团队已知信息，据此来做，缺的仍不许编）】\n{shared_context.strip()}\n\n"
           if str(shared_context or "").strip() else "")
    user_msg = ctx + instruction
    try:
        async with _SUB_SEM:
            resp = await asyncio.wait_for(
                client.messages.create(
                    model=_sub_model(), max_tokens=1200, system=_sub_system(parent_agent),
                    messages=[{"role": "user", "content": user_msg}],
                ),
                timeout=_SUB_DEADLINE,
            )
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(resp, "subagent")   # 补计费
        text = "".join(
            getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text"
        ).strip()
    except Exception:  # noqa: BLE001 单块失败不拖累其他块
        text = ""
    # 价格红线：子块产出是纯文本、无结构化标记 → filter_rx_price 恒不触发＝空转；这段会拼进主 Agent 上下文并可能被复述，故
    # 补文本侧 rx_scrub。
    out = filter_rx_price(text or "（这块暂时没做出来，请你直接补上或重试）", "")
    try:
        from poc_pharma.shared import rx_scrub
        out = await rx_scrub.scrub_text(out)
    except Exception:  # noqa: BLE001 - 清洗失败不拖累子块产出（出口承重门仍在）
        pass
    return out


def _task_lines(tasks: list[dict[str, Any]]) -> str:
    return "\n".join(f"  {'①②③④⑤⑥'[i] if i < 6 else '·'} {str(t.get('title', ''))[:24]}"
                     for i, t in enumerate(tasks))


async def _post_progress(tasks: list[dict[str, Any]]) -> tuple[str, str] | None:
    """拆活时往当前会话推一条【可更新】的「处理中 + 小助手清单」进度卡(best-effort)。

    以当前 Agent 的飞书身份(group_post)发到 current_chat_id；身份未配/无 chat_id → 静默跳过。
    返回 (persona, message_id) 供做完后就地更新成「✅完成」；失败/跳过 → None。
    """
    try:
        from poc_pharma.shared.kb_tool import current_chat_id
        from poc_pharma.shared.operator_context import get_agent
        chat_id = current_chat_id.get("")
        agent = get_agent()
        if not chat_id or not agent:
            return None
        text = (f"🔄 收到~这个活我拆成 {len(tasks)} 块，正派小助手们**同时**处理中：\n{_task_lines(tasks)}\n"
                "稍等一下下，做完我一并给你完整的 ✍️")
        from poc_pharma.feishu.group_post import post_progress_card
        msg_id = await post_progress_card(agent, chat_id, text)
        return (agent, msg_id) if msg_id else None
    except Exception:  # noqa: BLE001 进度提示失败绝不影响真正干活
        return None


async def _finish_progress(handle: tuple[str, str] | None, tasks: list[dict[str, Any]]) -> None:
    """小助手全干完 → 就地把那张进度卡更新成「✅完成」收尾(动态·并指向上方完整答案)。"""
    if not handle:
        return
    try:
        agent, msg_id = handle
        text = (f"✅ {len(tasks)} 个小助手 + 我都处理完啦！下面这几块都齐了：\n{_task_lines(tasks)}\n"
                "完整内容见上方 👆")
        from poc_pharma.feishu.group_post import update_card_as_persona
        await update_card_as_persona(agent, msg_id, text)
    except Exception:  # noqa: BLE001 收尾提示失败不影响已给出的答案
        pass


async def delegate_subtasks(
    subtasks: list[dict[str, Any]] | None = None, shared_context: str = "",
    anthropic_client: Any = None,
) -> dict[str, Any]:
    """并行派发子任务给小助手。FF_SUBAGENTS 关→提示自己做。返回各块结果供父 Agent 汇总。

    #15：子助手继承父 Agent 身份/口径(soul)+共享背景(shared_context·相互告知)——见 _run_one。"""
    from poc_pharma.shared import runtime_flags
    if not runtime_flags.is_on("FF_SUBAGENTS"):
        return {"note": "子Agent（拆活小助手）暂未开启，请你自己直接完成该任务。"}
    tasks = [
        t for t in (subtasks or [])
        if isinstance(t, dict) and str(t.get("instruction", "")).strip()
    ][:_MAX]
    if not tasks:
        return {"error": "没有有效的子任务（每块需要 instruction）"}
    if anthropic_client is None:
        return {"error": "子Agent 不可用（缺 client），请自己直接完成。"}
    from poc_pharma.shared.operator_context import get_agent
    parent = get_agent()   # 父 Agent 身份 → 子助手继承团队口径
    print(f"[subagent] {parent or '?'} 拆 {len(tasks)} 块并行：{[str(t.get('title', ''))[:20] for t in tasks]}")
    _progress = await _post_progress(tasks)  # 先推「处理中+小助手清单」可更新卡，免得用户以为崩了
    results = await asyncio.gather(
        *[_run_one(anthropic_client, str(t["instruction"]),
                   parent_agent=parent, shared_context=str(shared_context or ""))
          for t in tasks],
        return_exceptions=True,
    )
    await _finish_progress(_progress, tasks)  # 全干完 → 就地把进度卡更新成「✅完成·见上方」
    out = [
        {"title": str(t.get("title", f"子任务{i + 1}")),
         "result": r if isinstance(r, str) else "（这块没做出来）"}
        for i, (t, r) in enumerate(zip(tasks, results))
    ]
    return {"results": out, "note": "各小助手已并行完成，请你据此汇总成给用户的完整、连贯回复。"}
