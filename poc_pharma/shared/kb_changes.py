"""知识库变动流水（的记忆侧）。

入库/删除/改密级时记一条到 Redis 列表；memory_context 注入时取最近几条，
让 Agent「知道」知识库刚变过（老板问"资料传好了吗"能答上来，而不是失忆）。

单企业私有部署 = 实例级一条流水（不分 scope 细账，够用且简单）。
全程 fail-silent：Redis 不在/超时 → 记不上/读不到，绝不反噬入库与主链路。
价格红线正交：只记「资料名 + 动作 + 时间」元数据，绝不记正文/价格。
"""
from __future__ import annotations

import json
import os
import time
from typing import Any

_KEY = "qk:kb:changes"
_MAX = 30              # 只留最近 30 条
_TTL = 7 * 24 * 3600   # 7 天自动淡忘

_redis: Any = None

_ACTION_LABEL = {"ingest": "已入库", "delete": "已删除", "sensitivity": "密级已调整",
                 "clear": "整库已清空",
                 # 取代链的两个动作原来没标签——流水里显示英文裸码
                 "supersede": "已作废(被新版取代)", "restore": "已捞回(恢复检索)"}


async def _get_redis() -> Any:
    global _redis
    if _redis is None:
        import redis.asyncio as aioredis

        _redis = aioredis.from_url(os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
                                   socket_connect_timeout=2, socket_timeout=2)
    return _redis


def _sanitize_name(name: str) -> str:
    """文件名进记忆注入前消毒（防线4 口径·安全层覆盖）：内容入库已过 injection_guard，但**文件名**也会经本流水注入 Agent 上下
    文——恶意命名（换行伪造指令/零宽字符/反引号）在这里剥掉；语义类注入由数据框定（《》包裹+「背景资料」定性）+ 价格红
    线/无危险工具正交兜底。"""
    s = (name or "")[:120]
    for ch in ("\n", "\r", "\t", "`", "​", "‌", "‍", "﻿"):
        s = s.replace(ch, " ")
    return s.strip()


async def record(action: str, source_name: str, *, scope: str = "") -> None:
    """记一条变动（fail-silent）。action: ingest/delete/sensitivity/clear。"""
    try:
        r = await _get_redis()
        item = json.dumps({"a": action, "s": _sanitize_name(source_name),
                           "scope": (scope or "")[:60], "ts": int(time.time())},
                          ensure_ascii=False)
        await r.lpush(_KEY, item)
        await r.ltrim(_KEY, 0, _MAX - 1)
        await r.expire(_KEY, _TTL)
    except Exception:  # noqa: BLE001 - 流水绝不反噬入库主链路
        pass


def _age_label(ts: int) -> str:
    d = max(0, int(time.time()) - ts)
    if d < 3600:
        return "刚刚"
    if d < 86400:
        return f"{d // 3600}小时前"
    return f"{d // 86400}天前"


async def recent_lines(limit: int = 3) -> list[str]:
    """最近几条变动的人话行（给 memory_context 注入用）。读不到 → []。"""
    try:
        r = await _get_redis()
        raw = await r.lrange(_KEY, 0, max(0, limit - 1))
    except Exception:  # noqa: BLE001
        return []
    lines: list[str] = []
    for b in raw or []:
        try:
            o = json.loads(b if isinstance(b, str) else b.decode("utf-8"))
            label = _ACTION_LABEL.get(o.get("a", ""), o.get("a", ""))
            name = o.get("s") or "（整库）"
            lines.append(f"《{name}》{label}（{_age_label(int(o.get('ts', 0)))}）")
        except Exception:  # noqa: BLE001 - 单条坏数据跳过
            continue
    return lines
