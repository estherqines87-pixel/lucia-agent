"""长期摘要记忆 L6。

把 N 天前的旧会话归纳成要点（主要话题/达成的结论/待跟进事项），**原文一律保留**——
只给会话打 `digested_at` 标记防重复归纳，从不删除。归纳结果加密存 `conversation_digests`，
老板可读。作用：省"上下文"、AI 记得更清爽、老板一眼看清历史沉淀。boss 触发。

价格红线正交：源对话已是 worker 过滤后的安全文本；归纳结果再过一遍 `filter_rx_price` 兜底；
摘要只给老板看、不外发。LLM 失败 → 不打标记（下次可重试）、返回错误，绝不静默丢数据。
"""
from __future__ import annotations

import os
from typing import Any

from poc_pharma.shared.content_pack import text as content_text

_DIGEST_DAYS = int(os.getenv("MEMORY_DIGEST_DAYS", "30"))     # 多少天前算「旧对话」
_DIGEST_LIMIT = int(os.getenv("MEMORY_DIGEST_LIMIT", "30"))   # 单次最多归纳几次会话
_PER_CONV_CLIP = 700                                          # 每次会话喂给归纳的字数上限
_DEADLINE = float(os.getenv("MEMORY_DIGEST_DEADLINE", "60"))

_SYS = content_text("memory.digest_sys")

# 摘要会注入全公司每个 AI 同事的上下文（memory_context L6）——这些会话一律不收：Esther（secretary·老板私人秘书）那边的对
# 话、秘书对接（WorkBuddy / 微信）、Esther 转达给同事的 relay 会话。与自动记忆「Esther 那边不进公司级」同口径（
# auto_memory.is_secretary_side）。
_PRIVATE_AGENTS = ("secretary",)
_PRIVATE_CHAT_LIKE = ("workbuddy-secretary%", "relay:%", "secretary-relay%")


def _private_clause(idx: int) -> tuple[str, list[Any]]:
    """排除老板私人那一侧会话的 WHERE 片段（参数从 $idx 起）。"""
    return (f" AND agent <> ALL(${idx}::text[]) AND NOT (chat_id LIKE ANY(${idx + 1}::text[]))",
            [list(_PRIVATE_AGENTS), list(_PRIVATE_CHAT_LIKE)])


def _digest_model() -> str:
    from poc_pharma.shared.model_registry import default_model, effective_model
    return effective_model(default_model())


# 防手抖：老板连点几下会同时跑好几个 Claude 归纳(费钱)。Redis NX 锁=同企业一次只跑一个。
async def _acquire_lock(enterprise_id: int | None) -> bool:
    """拿归纳锁；拿到 True、已被占 False；Redis 挂 → True(fail-open，不因锁不可用而禁用功能)。"""
    try:
        import redis.asyncio as aioredis
        r = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                              socket_connect_timeout=2, socket_timeout=2)
        return bool(await r.set(f"memdigest:lock:{enterprise_id}", "1", nx=True, ex=300))
    except Exception:  # noqa: BLE001
        return True


async def _release_lock(enterprise_id: int | None) -> None:
    try:
        import redis.asyncio as aioredis
        r = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                              socket_connect_timeout=2, socket_timeout=2)
        await r.delete(f"memdigest:lock:{enterprise_id}")
    except Exception:  # noqa: BLE001
        pass


def _ent_clause(enterprise_id: int | None, idx: int, multi: bool = False) -> tuple[str, list[Any]]:
    """企业过滤片段。企业隔离：多租户严格 enterprise_id=$idx（**去掉 OR IS NULL**·绝不把别家/无归属会话喂进某企业摘要）；单租
    户保留 OR IS NULL（自己历史·不破坏）。"""
    if enterprise_id is None:
        return "", []
    if multi:
        return f" AND enterprise_id = ${idx}", [enterprise_id]
    return f" AND (enterprise_id = ${idx} OR enterprise_id IS NULL)", [enterprise_id]


async def compact_old(
    enterprise_id: int | None, *, older_than_days: int | None = None,
    created_by: str = "", anthropic_client: Any = None,
) -> dict[str, Any]:
    """归纳「未归纳过的旧对话」。返回 {ok, conv_count, summary} 或 {error}。原文不删。

    防手抖：同企业同一时刻只跑一个（Redis 锁）；正在跑时再点 → 提示稍候，不重复烧 token。
    """
    if not await _acquire_lock(enterprise_id):
        return {"note": "正在整理中，请稍候片刻再看结果"}
    try:
        return await _compact_old_locked(enterprise_id, older_than_days, created_by, anthropic_client)
    finally:
        await _release_lock(enterprise_id)


async def _compact_old_locked(
    enterprise_id: int | None, older_than_days: int | None,
    created_by: str, anthropic_client: Any,
) -> dict[str, Any]:
    from poc_pharma.db import db_client
    from poc_pharma.shared import field_crypto, tenant
    from poc_pharma.shared.rx_filter import filter_rx_price
    days = int(older_than_days if older_than_days is not None else _DIGEST_DAYS)

    # 企业隔离：多租户 + 无企业归属 → 拒绝（防 legacy token 把全库会话喂 LLM 归纳）。
    multi = await tenant.is_multi_tenant()
    if multi and enterprise_id is None:
        return {"error": "无法确定企业归属，已拒绝整理（防止跨企业混淆记忆）"}

    # 1. 取未归纳的旧会话（+ 它们的消息）。老板私人那一侧（Esther / 秘书对接 / 转达）不收（见 _private_clause）
    ec, ep = _ent_clause(enterprise_id, 2, multi=multi)
    pc, pp = _private_clause(2 + len(ep))
    async with db_client.get_connection() as conn:
        convs = await conn.fetch(
            f"SELECT id, agent, title, last_at FROM conversations "
            f"WHERE digested_at IS NULL AND last_at < now() - ($1::int || ' days')::interval{ec}{pc} "
            f"ORDER BY last_at LIMIT {_DIGEST_LIMIT}", days, *ep, *pp)
        if not convs:
            return {"ok": True, "conv_count": 0, "summary": "", "older_than_days": days,
                    "note": f"只整理 {days} 天以前、还没整理过的对话；目前没有"}
        ids = [c["id"] for c in convs]
        msgs = await conn.fetch(
            "SELECT conversation_id, role, content_enc FROM chat_messages "
            "WHERE conversation_id = ANY($1::bigint[]) ORDER BY conversation_id, id", ids)

    # 2. 拼归纳素材（解密 + 截断）
    by_conv: dict[int, list[str]] = {}
    for m in msgs:
        line = ("用户：" if m["role"] == "user" else "AI：") + field_crypto.decrypt(m["content_enc"] or "")
        by_conv.setdefault(m["conversation_id"], []).append(line)
    blocks: list[str] = []
    for c in convs:
        body = "\n".join(by_conv.get(c["id"], []))[:_PER_CONV_CLIP]
        blocks.append(f"【会话{c['id']}·{c['agent']}】\n{body}")
    material = "\n\n".join(blocks)

    # 3. 调 Claude 归纳
    try:
        import asyncio
        client = anthropic_client
        if client is None:
            from poc_pharma.shared.llm_client import AsyncAnthropic
            client = AsyncAnthropic(internal=True)
        resp = await asyncio.wait_for(
            client.messages.create(
                model=_digest_model(), max_tokens=1500, system=_SYS,
                messages=[{"role": "user", "content": material}]),
            timeout=_DEADLINE)
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(resp, "memory")   # 补成本账(系统任务·不扣分只记成本)
        summary = "".join(
            getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text").strip()
    except Exception as e:  # noqa: BLE001 LLM 失败 → 不打标记，可重试
        return {"error": f"归纳失败，请稍后重试（{type(e).__name__}）"}
    if not summary:
        return {"error": "归纳结果为空，请稍后重试"}
    # 价格红线兜底（修正）：filter_rx_price(summary,"") 无结构化标记恒不触发＝空转，真正生效的是文本侧 rx_scrub（摘要要长期
    # 存库并注入上下文，必须抹掉品名+价格同现）。
    summary = filter_rx_price(summary, "")
    try:
        from poc_pharma.shared import rx_scrub
        summary = await rx_scrub.scrub_text(summary)
    except Exception:  # noqa: BLE001 - 清洗失败不阻断归纳（出口承重门仍在）
        pass

    # 4. 存摘要 + 标记已归纳（原文不删）
    async with db_client.get_connection() as conn:
        async with conn.transaction():
            await conn.execute(
                "INSERT INTO conversation_digests(enterprise_id, summary_enc, conv_count, "
                "covered_from, covered_to, created_by) VALUES($1,$2,$3,$4,$5,$6)",
                enterprise_id, field_crypto.encrypt(summary), len(convs),
                convs[0]["last_at"], convs[-1]["last_at"], created_by or None)
            await conn.execute(
                "UPDATE conversations SET digested_at=now() WHERE id = ANY($1::bigint[])", ids)
    return {"ok": True, "conv_count": len(convs), "summary": summary,
            **_covered_detail(convs, days)}


# 花名（界面展示用·与各处 _PERSONA 同口径）
_AGENT_NAME = {"sales": "Aria", "client": "Iris", "cockpit": "Atlas", "orchestrator": "Nova",
               "concierge": "Ann", "secretary": "Esther"}


def _iso(v: Any) -> str | None:
    try:
        return v.isoformat() if v is not None else None
    except Exception:  # noqa: BLE001
        return None


def _covered_detail(convs: list[Any], days: int) -> dict[str, Any]:
    """本次整理了哪些对话（只读展示·不影响归纳与存档）：花名/标题(解密·截 40 字)/最后时间。"""
    from poc_pharma.shared import field_crypto
    items: list[dict[str, Any]] = []
    for c in convs:
        try:
            title = field_crypto.decrypt(c["title"] or "")
        except Exception:  # noqa: BLE001 - 解不开就原样
            title = str(c["title"] or "")
        agent = str(c["agent"] or "")
        items.append({"id": c["id"], "agent": agent, "agent_name": _AGENT_NAME.get(agent, agent),
                      "title": title[:40], "last_at": _iso(c["last_at"])})
    return {"conversations": items, "covered_from": _iso(convs[0]["last_at"]),
            "covered_to": _iso(convs[-1]["last_at"]), "older_than_days": days}


async def list_digests(enterprise_id: int | None, limit: int = 20) -> list[dict[str, Any]]:
    """列已生成的归纳摘要（解密供老板看）。多租户严格按企业（隔离）。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import field_crypto, tenant
    multi = await tenant.is_multi_tenant()
    if multi and enterprise_id is None:
        return []
    ec, ep = _ent_clause(enterprise_id, 1, multi=multi)
    where = ec.replace(" AND ", "WHERE ", 1) if ec else ""
    async with db_client.get_connection() as conn:
        rows = await conn.fetch(
            f"SELECT id, summary_enc, conv_count, covered_from, covered_to, created_at "
            f"FROM conversation_digests {where} ORDER BY created_at DESC LIMIT {int(limit)}", *ep)
    return [{
        "id": r["id"], "conv_count": r["conv_count"],
        "summary": field_crypto.decrypt(r["summary_enc"] or ""),
        "covered_from": r["covered_from"].isoformat() if r["covered_from"] else None,
        "covered_to": r["covered_to"].isoformat() if r["covered_to"] else None,
        "created_at": r["created_at"].isoformat() if r["created_at"] else None,
    } for r in rows]
