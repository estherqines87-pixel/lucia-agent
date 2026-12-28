"""连续对话记忆（路标A）：按 (agent, chat_id) 记最近 N 轮，多轮追问不丢上下文。

设计约束：
- 存 Redis（键 chat_mem:{agent}:{chat_id}，LPUSH+LTRIM 封顶，2h TTL）：容器重启不丢、
  多副本天然共享；Redis 挂 = fail-open 无记忆（主链路照常，与 llm_budget 同款韧性）。
- 价格红线正交：只存「过滤后的最终安全文本」（assistant 侧已过 filter_rx_price 才入库），
  历史里不可能有处方药价格；新一轮回复照旧末轮过滤。本模块永不碰价格逻辑。
- token 控制：每条截断 + 最多 N 轮，喂给 LLM 的上下文有硬上限。
- 杀开关 FF_CHAT_MEMORY（默认开）：记忆引发问题时单独关，不回滚版本。
"""

from __future__ import annotations

import json
import os
from typing import Any

_redis: Any = None

MAX_TURNS = int(os.environ.get("CHAT_MEMORY_TURNS", "12"))      # 最近 N 轮（user+assistant 为一轮）
# 2h→7天。轮数封顶+单条截断兜住 token 上限。
TTL_SECONDS = int(os.environ.get("CHAT_MEMORY_TTL", "604800"))  # 7 天无新消息才视作新对话
_CLIP = 2000                                                     # 单条文本截断（防 token 爆炸）


def _enabled() -> bool:
    from poc_pharma.shared.feature_flags import ff

    return ff("CHAT_MEMORY", default=True)


async def _get_redis() -> Any:
    global _redis
    if _redis is None:
        import redis.asyncio as aioredis  # 懒导入

        _redis = aioredis.from_url(
            os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
            decode_responses=True, socket_connect_timeout=2, socket_timeout=2,
        )
    return _redis


def _key(agent: str, chat_id: str) -> str:
    return f"chat_mem:{agent}:{chat_id}"


# 自动记忆后台任务引用（防 GC·同 enterprise_visual_gen 模式）
_AUTO_MEM_TASKS: set = set()


def _alternate(out: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """【角色交替消毒·】Anthropic 要求 user/assistant 严格交替。历史若混进半截对（如空回复条目被滤掉后剩单边），连续同角色会
    让后续每次调用 400 必败、持续到 TTL 过期（Iris 连答「没接住消息」2 小时）。这里强制修复成「user 开头、assistant 结
    尾、严格交替」，宁可丢一条也绝不递毒。"""
    clean: list[dict[str, Any]] = []
    for m in out:
        want = "user" if not clean or clean[-1]["role"] == "assistant" else "assistant"
        if m["role"] == want:
            clean.append(m)
    if clean and clean[-1]["role"] == "user":
        clean.pop()  # 末尾悬空的 user 半截对：丢掉，保证 history+新消息 仍交替
    return clean


async def _prime_habits(agent: str, chat_id: str | None) -> None:
    """相处习惯注入预取（同事性格养成·紧跟自动记忆之后：要拿它已注入的内容去重）。运维总闸 FF_COLLEAGUE_HABITS 关 → 什么都不
    做（与没有这一步逐字节相同）；任何失败 → 空块。"""
    try:
        from poc_pharma.shared import colleague_habits
        if colleague_habits.enabled():
            await colleague_habits.prime(agent, chat_id)
    except Exception:  # noqa: BLE001
        pass


async def _hub_history(agent: str, chat_id: str) -> list[dict[str, Any]] | None:
    """对话中枢会话（`dash:{企业}:{账号}:{会话}`·FF_CONVO_CONTINUITY）→ 整段对话记录（不分同事·不过期）；
    不在范围 → None（走原来的按同事分开的 Redis 路径）。读记录出任何异常 → 抛给调用方回落原路。"""
    from poc_pharma.shared import hub_transcript as _hub
    if not _hub.in_scope(agent, chat_id):
        _hub.clear_files()
        return None
    view = await _hub.load(agent, chat_id)
    clean = _alternate([m for m in view.messages
                        if m.get("role") in ("user", "assistant") and str(m.get("content") or "").strip()])
    # 这类会话**不再**过 context_squeeze（FF_CONTEXT_SQUEEZE 出厂开·超 9000 字只留 4 轮原文）：
    # hub_transcript 自己的前情摘要就是唯一一套压缩——两套叠在一起会把 48000 字预算的记录二次压扁、两份摘要打架。
    try:
        from poc_pharma.shared import auto_memory
        await auto_memory.prime(agent, chat_id)
    except Exception:  # noqa: BLE001
        pass
    await _prime_habits(agent, chat_id)
    await _hub.prime_files(view, clean)     # 「本对话的文件」+ 诚实规则（据最终历史判断内容在不在上文）
    return _hub.mark_cache(clean)


async def get_history(agent: str, chat_id: str | None) -> list[dict[str, str]]:
    """取最近 N 轮历史（时间正序的 role/content 列表）。任何异常 → 空列表（fail-open）。

    对话连续性：对话中枢会话（`dash:{企业}:{账号}:{会话}`）改走 hub_transcript 整段记录（前情摘要 + 最近若干轮·谁答的
    都在·最后一条带缓存断点=内容可能是块列表）；读不出来 → 回落下面原来的路径。"""
    if not chat_id or not _enabled():
        return []
    try:
        hub = await _hub_history(agent, chat_id)
        if hub is not None:
            return hub
    except Exception as exc:  # noqa: BLE001 - 对话记录读不出来：回落原来按同事分开的记忆
        print(f"[chat_memory] 对话记录读取失败，回落原路: {type(exc).__name__}")
        try:
            from poc_pharma.shared import hub_transcript as _hub
            _hub.clear_files()
        except Exception:  # noqa: BLE001
            pass
    try:
        r = await _get_redis()
        raw = await r.lrange(_key(agent, chat_id), 0, MAX_TURNS * 2 - 1)
        out: list[dict[str, str]] = []
        for item in reversed(raw):  # LPUSH 存的是新→旧，喂模型要旧→新
            try:
                d = json.loads(item)
                if d.get("role") in ("user", "assistant") and str(d.get("content") or "").strip():
                    out.append({"role": d["role"], "content": str(d["content"])[:_CLIP]})
            except Exception:
                continue
        clean: list[dict[str, str]] = _alternate(out)
        # 主动上下文压缩（FF_CONTEXT_SQUEEZE·默认关）：单点接线覆盖全部消费者；
        # 压缩层 fail-open，绝不影响历史本体。
        try:
            from poc_pharma.shared import context_squeeze
            clean = await context_squeeze.squeeze(agent, chat_id, clean)
        except Exception:  # noqa: BLE001
            pass
        # 自动记忆注入预取（FF_AUTO_MEMORY·默认关）：塞 contextvar → cached_system 追加块。
        try:
            from poc_pharma.shared import auto_memory
            await auto_memory.prime(agent, chat_id)
        except Exception:  # noqa: BLE001
            pass
        await _prime_habits(agent, chat_id)
        return clean
    except Exception:
        return []


async def append(agent: str, chat_id: str | None, user_text: str, assistant_text: str) -> None:
    """记一轮对话（user 原话 + 过滤后的最终回复）。任何异常 → 静默放弃（不影响回复）。

    assistant 为空也整对跳过——空回复入库会让历史出现连续 user 角色，后续每次 LLM 调用 400 必败直到 TTL，宁可不记这轮。

    先写**永久底账**(conversation_store·L1)——独立于本热缓存的 FF_CHAT_MEMORY 开关（即使热缓存关了，历史会话仍永久留底、
    可查），fire-and-forget 自带吞错不影响回复。
    """
    try:
        from poc_pharma.db import conversation_store
        await conversation_store.record_turn(agent, chat_id, user_text, assistant_text)
    except Exception:
        pass
    # 自动记忆（FF_AUTO_MEMORY·默认关）：同一咽喉顺路捕获值得长期记的条目（fire-and-forget）。
    try:
        import asyncio as _aio

        from poc_pharma.shared import auto_memory
        _t = _aio.create_task(auto_memory.maybe_capture(agent, user_text, assistant_text, chat_id=chat_id))
        _AUTO_MEM_TASKS.add(_t)
        _t.add_done_callback(_AUTO_MEM_TASKS.discard)
    except Exception:  # noqa: BLE001
        pass
    # 相处习惯（同事性格养成）：同一咽喉顺路学——只看用户原话，AI 的回复一个字都不传（fire-and-forget）。运维总闸
    # FF_COLLEAGUE_HABITS 关 → 连任务都不建。
    try:
        from poc_pharma.shared import colleague_habits
        if colleague_habits.enabled():
            import asyncio as _aio2
            _t2 = _aio2.create_task(colleague_habits.maybe_learn(agent, user_text, chat_id=chat_id))
            _AUTO_MEM_TASKS.add(_t2)
            _t2.add_done_callback(_AUTO_MEM_TASKS.discard)
    except Exception:  # noqa: BLE001
        pass
    # 反复想让 AI 跳过流程（不用审批 / 别提醒法务 / 不确认直接发）→ 只记次数与类别进员工行为监控，原话一个字不留（
    # shared/memory_guard.note_skip_ask）。总闸 MEMORY_GUARD=0 → 连任务都不建。
    try:
        from poc_pharma.shared import memory_guard
        if memory_guard.master_on():
            import asyncio as _aio3
            _t3 = _aio3.create_task(memory_guard.note_skip_ask(agent, user_text, chat_id=chat_id))
            _AUTO_MEM_TASKS.add(_t3)
            _t3.add_done_callback(_AUTO_MEM_TASKS.discard)
    except Exception:  # noqa: BLE001
        pass
    # AI 同事月度表现报告：用户这句是不是在纠正上一条回答——只判、只记次数，原话不出这一行。
    try:
        from poc_pharma.shared import ai_report
        ai_report.note_user_turn(agent, user_text, chat_id)
    except Exception:  # noqa: BLE001
        pass
    if (not chat_id or not _enabled() or not (user_text or "").strip()
            or not (assistant_text or "").strip()):
        return
    try:
        r = await _get_redis()
        key = _key(agent, chat_id)
        # 一问一答**单命令**原子写入——原先两次独立 LPUSH，并发追加(多任务派同一同事/聚合窗口交叠)会交错成张冠李戴的问答对。
        # LPUSH 多值=依次插头：user 先插、assistant 后插 → 保持「新→旧」读取正确。
        await r.lpush(
            key,
            json.dumps({"role": "user", "content": str(user_text)[:_CLIP]}, ensure_ascii=False),
            json.dumps({"role": "assistant", "content": str(assistant_text)[:_CLIP]},
                       ensure_ascii=False),
        )
        # 滑出活跃窗口的老对话 → 搬 L12 遗忘冷库（要用再语义召回）。FF_MEMORY_ROUTER 关 → 零开销跳过；全程 fail-open，绝不影响
        # 记忆写入。
        try:
            from poc_pharma.shared.auto_memory import is_external
            from poc_pharma.shared.feature_flags import ff
            # 对外客服公网会话的溢出不进遗忘冷库（公网 sid 派生不出企业 → 落 NULL 桶=内部同事可召回）
            if ff("MEMORY_ROUTER", default=True) and not is_external(agent):   # 与 memory_router 咽喉同默认
                overflow = await r.lrange(key, MAX_TURNS * 2, -1)
                if overflow:
                    from poc_pharma.shared import memory_router
                    for _item in overflow:
                        try:
                            _d = json.loads(_item)
                            await memory_router.archive_overflow(
                                chat_id, str(_d.get("content") or ""))
                        except Exception:
                            pass
        except Exception:
            pass
        await r.ltrim(key, 0, MAX_TURNS * 2 - 1)
        await r.expire(key, TTL_SECONDS)
    except Exception:
        pass
