"""会话污染标记（记忆防注入）。

外部不可信内容一旦进入某会话（注入命中被中和的输入 / 联网检索材料），该会话打上「污染」标记；长期记忆管道（经验沉淀语
料、主题页蒸馏）遇到污染会话即跳过——防止漏网的注入文本借沉淀/蒸馏持久化、之后被逐轮复读（粒度=整个会话、且不可逆）。

定位=防御纵深提醒层（非承重）：价格红线/47 工具白名单/RBAC 仍独立兜底；承重的价格红线
清洗（rx_scrub / topic_pages._sanitize / experience 出口过滤）在沉淀出口仍逐字执行，
与本层正交。fail-open：Redis 不可用时 mark 静默失败、查询按未污染处理——绝不因
标记系统故障阻断业务主链路（与 injection_guard 同定位）。

键空间 = 会话 chat_id（飞书 oc_* / Dashboard dash:{eid}:{uid} / 深研 scope）。
TTL 100 天 > 经验沉淀语料窗口 90 天（pull_corpus days=90），保证语料期内标记不失效。
"""
from __future__ import annotations

import os
from typing import Any

_TTL = int(os.getenv("TAINT_TTL_SEC", str(100 * 86400)))
_PREFIX = "taint:conv:"


def _key(chat_id: str) -> str:
    return f"{_PREFIX}{chat_id}"


_client: Any = None


async def _redis() -> Any:
    """模块级缓存客户端（别每次新建连接池弃置——本函数挂在每条飞书消息的注入体检主链上，泄漏按消息量线性累积）。"""
    global _client
    if _client is None:
        import redis.asyncio as aioredis
        _client = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                                    decode_responses=True, socket_connect_timeout=2,
                                    socket_timeout=2)
    return _client


async def mark_tainted(chat_id: str, source: str) -> None:
    """给会话打污染标记（幂等·只增不减）。绝不抛：标记失败不反噬业务链路。"""
    cid = (chat_id or "").strip()
    if not cid:
        return
    try:
        r = await _redis()
        k = _key(cid)
        await r.sadd(k, (source or "unknown")[:60])
        await r.expire(k, _TTL)
    except Exception:  # noqa: BLE001 fail-open：标记层非承重
        pass


async def is_tainted(chat_id: str) -> bool:
    """会话是否被污染。Redis 不可用 → False（fail-open·出口价格红线清洗仍独立兜底）。"""
    cid = (chat_id or "").strip()
    if not cid:
        return False
    try:
        r = await _redis()
        return bool(await r.exists(_key(cid)))
    except Exception:  # noqa: BLE001
        return False


async def tainted_subset(chat_ids: list[str]) -> set[str]:
    """批量查：返回其中被污染的 chat_id 集合（pipeline 单次往返）。失败 → 空集。"""
    ids = [c for c in dict.fromkeys(chat_ids) if (c or "").strip()]
    if not ids:
        return set()
    try:
        r = await _redis()
        pipe = r.pipeline()
        for c in ids:
            pipe.exists(_key(c))
        flags = await pipe.execute()
        return {c for c, f in zip(ids, flags) if f}
    except Exception:  # noqa: BLE001
        return set()
