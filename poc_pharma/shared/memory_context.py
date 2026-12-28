"""分层记忆·长期注入 L1/L6。

对话记忆分三层，此前只注入了短期层：
- **L0 短期**（chat_memory·Redis·最近 12 轮）——各 Agent 已前置进 messages（本模块不碰）。
- **L1 长期**（conversation_store·Postgres 加密·永久底账）——历史全量。本模块取「本对话过去聊过
  的话题」补进上下文，让 AI 记得 12 轮窗口之外聊过什么。
- **L6 摘要**（memory_digest·conversation_digests）——老板「整理旧对话」归纳的要点。本模块取
  最新一条注入，给 AI 一份「历史沉淀概览」。

**注入接缝**：仿 `chat_boundary.sender_context_block` 的 contextvar 模式——各 Agent 在读 L0历史处顺手 `await
prime(agent, chat_id)` 异步预取并塞进 contextvar；`llm_cache.cached_system`同步 `context_block()` 追加到 system 缓存断
点**之后**（不破前缀缓存）。（长对话跨轮缓存修复）：「知识库最近变动」带「刚刚 / N 小时前」、谁传资料都会变 → 拆出来走
`turn_block()`（llm_cache.turn_request 合进本轮用户消息末尾的「系统附加」块）；摘要与话题同一对话里基本不变，照旧留
system。

**分区（隔离 + 优化）**：
- 摘要层按 **enterprise** 过滤（多租户/中央总控视角不串企业；单实例私有部署 eid=None 即本库全量）。
- 长期层按 **chat_id** 过滤（同一飞书会话/同一 Dashboard 用户线程），绝不跨会话/跨用户串记忆。
- 可信企业 ID 优先从 `dash:{eid}:{uid}` 派生（后端签发·前端不可伪造），否则不做企业过滤（本库即本企业）。

**价格红线正交**：注入内容来自已过滤的安全文本（L1 存 worker 过滤后回复、L6 归纳时已过 filter_rx_price），
本模块只读、再兜一道 filter_rx_price，绝不碰价格逻辑。**任何异常 → 空块**（fail-open，主链路照常）。

杀开关 `FF_MEMORY_CONTEXT`（默认开）：空租户/无历史 → 空块 → 行为零变化；出问题可单独关。
"""
from __future__ import annotations

import asyncio
import contextvars
import os
import time
from typing import Any

# 预取的长期记忆文本（prime 写入、context_block 读取）。task-local，每次请求独立。
_MEM: contextvars.ContextVar[str] = contextvars.ContextVar("qk_memory_ctx", default="")
# 「知识库最近变动」（每轮可能变 → turn_block 读、进本轮用户消息末尾）
_TURN: contextvars.ContextVar[str] = contextvars.ContextVar("qk_memory_ctx_turn", default="")
_KB_CLIP = 400                                                   # 「知识库最近变动」一段的硬上限

_DIGEST_CLIP = int(os.getenv("MEMORY_CTX_DIGEST_CLIP", "600"))   # 摘要注入字数上限
_TOPIC_CLIP = 40                                                 # 单条话题标题截断
_TOPIC_LIMIT = int(os.getenv("MEMORY_CTX_TOPICS", "5"))          # 最多注入几条历史话题
_BLOCK_CLIP = int(os.getenv("MEMORY_CTX_BLOCK_CLIP", "1200"))    # 整块硬上限（token 兜底）

# 热路径优化：长期记忆变动很慢（摘要=老板手动整理·话题=会话推进），多轮快聊无需每条消息都查 2 次库。按 (agent, chat_id)
# 短 TTL 缓存合成块，省 DB 往返。
_CACHE_TTL = int(os.getenv("MEMORY_CTX_CACHE_TTL", "60"))        # 秒；0=禁用缓存
_MAX_CACHE = 512                                                 # 缓存条目上限（防无界增长）
_cache: dict[str, tuple[float, str]] = {}
# 热路径硬超时：pool.acquire() 无超时，DB 卡/连接池耗尽会 hang（try/except 救不了挂起）。
# 用 wait_for 给整段 DB 取数封顶，超时=降级空块，才是真 fail-open。
_DB_TIMEOUT = float(os.getenv("MEMORY_CTX_DB_TIMEOUT", "2"))


def _enabled() -> bool:
    from poc_pharma.shared.feature_flags import ff

    return ff("MEMORY_CONTEXT", default=True)


def _eid_from_chat_id(chat_id: str | None) -> int | None:
    """从 Dashboard 派生的 chat_id `dash:{eid}:{uid}` 解析可信企业 ID（前端不可伪造）。
    非 dash 前缀（飞书原生 chat_id）→ None：单实例私有部署即本库全量，不做企业过滤。"""
    if chat_id and chat_id.startswith("dash:"):
        parts = chat_id.split(":")
        if len(parts) >= 3 and parts[1].isdigit():
            return int(parts[1])
    return None


async def _fetch_digest(conn: Any, eid: int | None) -> str:
    """最新一条 L6 摘要。企业隔离：

    - 多租户中央栈：eid 有值 → 只取本企业（**去掉 OR IS NULL**，NULL 摘要=厂商/无归属，绝不注入
      到某企业 Agent 上下文）；eid=None → 返回空（fail-closed，绝不把全库最新摘要串给无法归属的会话）。
    - 单租户客户机：`OR enterprise_id IS NULL` 安全（NULL 就是自己历史未归属数据），保留不破坏。"""
    from poc_pharma.shared import field_crypto, tenant

    multi = await tenant.is_multi_tenant()
    if multi:
        if eid is None:
            return ""                                   # 中央无法归属 → 不给摘要（绝不串）
        row = await conn.fetchrow(
            "SELECT summary_enc FROM conversation_digests "
            "WHERE enterprise_id = $1 ORDER BY created_at DESC LIMIT 1", eid)
    elif eid is None:
        row = await conn.fetchrow(
            "SELECT summary_enc FROM conversation_digests ORDER BY created_at DESC LIMIT 1")
    else:
        row = await conn.fetchrow(
            "SELECT summary_enc FROM conversation_digests "
            "WHERE enterprise_id = $1 OR enterprise_id IS NULL "
            "ORDER BY created_at DESC LIMIT 1", eid)
    if not row:
        return ""
    return field_crypto.decrypt(row["summary_enc"] or "")


async def _fetch_topics(conn: Any, agent: str, chat_id: str) -> list[str]:
    """本会话线程过去聊过的话题标题（L1·按 chat_id 分区·倒序去重）。"""
    from poc_pharma.shared import field_crypto

    rows = await conn.fetch(
        "SELECT title FROM conversations WHERE chat_id = $1 AND agent = $2 "
        "ORDER BY last_at DESC LIMIT $3", chat_id, agent, _TOPIC_LIMIT + 3)
    seen: set[str] = set()
    out: list[str] = []
    for r in rows:
        t = field_crypto.decrypt(r["title"] or "").strip().replace("\n", " ")
        if not t:
            continue
        t = t[:_TOPIC_CLIP]
        if t in seen:
            continue
        seen.add(t)
        out.append(t)
        if len(out) >= _TOPIC_LIMIT:
            break
    return out


def _compose(digest: str, topics: list[str]) -> str:
    """把摘要 + 话题拼成一小段长期记忆上下文（system 常驻部分）；全空 → 空串。"""
    from poc_pharma.shared.rx_filter import filter_rx_price

    parts: list[str] = []
    if digest.strip():
        parts.append("【历史沉淀·摘要】\n" + digest.strip()[:_DIGEST_CLIP])
    if topics:
        parts.append("【过去聊过的话题】" + "；".join(topics))
    if not parts:
        return ""
    block = (
        "以下是这段对话之外的历史记忆（供你记得来龙去脉，不必主动复述，"
        "除非对方问起或明显相关）：\n" + "\n".join(parts)
    )
    # 价格红线兜底：注入进上下文的历史再过一道价格过滤（内容本已是过滤后安全文本）
    return filter_rx_price(block, "")[:_BLOCK_CLIP]


def _compose_kb(kb_lines: list[str] | None) -> str:
    """「知识库最近变动」一段（每轮可能变 → 本轮用户消息末尾）；没有 → 空串。知识库刚变过要「记得」——老板问"资料传好了吗"能答
    上来。"""
    if not kb_lines:
        return ""
    from poc_pharma.shared.rx_filter import filter_rx_price

    block = "【知识库最近变动（供你记得资料近况，不必主动复述，除非对方问起）】" + "；".join(kb_lines)
    return filter_rx_price(block, "")[:_KB_CLIP]


async def prime(agent: str, chat_id: str | None) -> None:
    """异步预取本 (agent, chat_id) 的长期记忆（L1 话题 + L6 摘要），塞进 contextvar。

    **全程 fail-open**：关开关 / 任何异常（含开关读取本身出错）/ DB 超时 → 空串
    （context_block 即返回 []），绝不把异常/挂起冒泡进 Agent 主链路。
    **无 chat_id → 直接返回不动 _MEM**：入口 Agent 每请求是独立 task（contextvar 默认空），
    而进程内嵌套调用（Nova→worker 不传 session_id）此时若强清会抹掉父级已预取的记忆，故不清。
    热路径：短 TTL 缓存命中则不查库；DB 段 wait_for 硬超时。
    """
    try:
        if not _enabled() or not chat_id:
            return
        # 缓存命中（多轮快聊省 2 次 DB 查询）
        now = time.monotonic()
        key = f"{agent}:{chat_id}"
        if _CACHE_TTL > 0:
            hit = _cache.get(key)
            if hit is not None and hit[0] > now:
                _MEM.set(hit[1])
                _TURN.set(hit[2])
                return

        # 安全红线：对外客服(Ann/concierge)是**公网面**——绝不给它注入 L6内部经营摘要(digest)。外部会话 chat_id 非 dash: 前缀 →
        # eid=None → 原逻辑会取全库最新digest(内部对话归纳)灌进公网客服 system，外部客户诱导即可能带出内部信息。故 concierge一
        # 律跳过 digest；L1 话题层按 (agent, chat_id) 已隔离、无跨界，保留。
        _external = agent == "concierge"
        # 对话连续性：对话中枢会话已经带着整段对话记录（hub_transcript）——L1「本对话过去聊过的话题」与完整记录重复 → 跳过；L6
        # 摘要（老板「整理旧对话」归纳的跨对话要点）照旧。
        _hub = False
        try:
            from poc_pharma.shared import hub_transcript
            _hub = hub_transcript.in_scope(agent, chat_id)
        except Exception:  # noqa: BLE001
            _hub = False

        async def _fetch() -> tuple[str, list[str]]:
            from poc_pharma.db import db_client
            eid = _eid_from_chat_id(chat_id)
            async with db_client.get_connection() as conn:   # acquire 无超时→整段 wait_for 封顶
                digest = "" if _external else await _fetch_digest(conn, eid)
                return digest, ([] if _hub else await _fetch_topics(conn, agent, chat_id))

        digest, topics = await asyncio.wait_for(_fetch(), timeout=_DB_TIMEOUT)
        # 知识库近况：对外客服(concierge)绝不注入——内部资料动向属内部信息
        kb_lines: list[str] = []
        if not _external:
            try:
                from poc_pharma.shared import kb_changes
                kb_lines = await asyncio.wait_for(kb_changes.recent_lines(3), timeout=1.5)
            except Exception:  # noqa: BLE001 - 拿不到就不注入
                kb_lines = []
        block = _compose(digest, topics)
        kb_block = _compose_kb(kb_lines)
        # 价格红线文本侧：_compose 里的 filter_rx_price(block,"") 因无结构化标记**恒不触发**（has_rx 永远 False），是空转的装饰。
        # 记忆块会整段注入 prompt、可能被LLM 复述，故在此 async 处补真正生效的 rx_scrub（品名+价格同现→抹价）。两段都过。
        try:
            from poc_pharma.shared import rx_scrub
            block = await rx_scrub.scrub_text(block)
            kb_block = await rx_scrub.scrub_text(kb_block) if kb_block else ""
        except Exception:  # noqa: BLE001 - 清洗失败不阻断记忆注入（承重门仍在出口）
            pass
        _MEM.set(block)
        _TURN.set(kb_block)
        if _CACHE_TTL > 0:
            if len(_cache) >= _MAX_CACHE:      # 防无界增长：满了清空重来（简单可靠）
                _cache.clear()
            _cache[key] = (now + _CACHE_TTL, block, kb_block)
    except Exception:  # noqa: BLE001 - 记忆预取绝不影响主链路（含开关读取/DB 超时）
        _MEM.set("")
        _TURN.set("")


def context_block() -> list[dict[str, object]]:
    """给 system 追加的「长期记忆」上下文块（同步·读 contextvar·摘要 + 话题）。

    返回 [] = 无长期记忆（空租户/未 prime/已关）；返回 [block] = 追加历史记忆。
    """
    text = _MEM.get()
    if not text:
        return []
    return [{"type": "text", "text": text}]


def turn_block() -> list[dict[str, object]]:
    """「知识库最近变动」块（每轮可能变·llm_cache.turn_request 合进本轮用户消息末尾）。没有 → []。"""
    text = _TURN.get()
    return [{"type": "text", "text": text}] if text else []


def reset() -> None:
    """清空当前上下文的长期记忆（防御性：非 prime 路径不残留上一请求的值）。"""
    _MEM.set("")
    _TURN.set("")


# ── memory_router 增量接入：给分层路由 L2/L10 提供的公开取数助手 ──
# 复用本模块的 _fetch_* + 连接 + wait_for 硬超时 + fail-open，不重复实现 DB 逻辑。
async def fetch_topics_text(agent: str, chat_id: str | None) -> str:
    """本会话过去聊过的话题（供 memory_router 的 L2 会话摘要）。fail-open → 空串。"""
    try:
        if not chat_id:
            return ""

        async def _f() -> list[str]:
            from poc_pharma.db import db_client
            async with db_client.get_connection() as conn:
                return await _fetch_topics(conn, agent, chat_id)

        topics = await asyncio.wait_for(_f(), timeout=_DB_TIMEOUT)
        return "；".join(topics) if topics else ""
    except Exception:  # noqa: BLE001
        return ""


async def fetch_digest_text(chat_id: str | None) -> str:
    """最新历史沉淀摘要（供 memory_router 的 L10 长期蒸馏）。fail-open → 空串。"""
    try:
        async def _f() -> str:
            from poc_pharma.db import db_client
            eid = _eid_from_chat_id(chat_id)
            async with db_client.get_connection() as conn:
                return await _fetch_digest(conn, eid)

        digest = await asyncio.wait_for(_f(), timeout=_DB_TIMEOUT)
        return (digest or "").strip()[:_DIGEST_CLIP]
    except Exception:  # noqa: BLE001
        return ""
