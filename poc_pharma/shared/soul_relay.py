"""人设配置回传必达（方案）——「不能传不回来」。

识别结果传中央失败不再静默丢弃：payload 入 Redis 待发件，后台定时重发，
中央 200 真收下才清。单企业实例只留**最新一份** payload（/soul/store 是幂等
upsert，旧识别结果没有重发价值，新的天然覆盖旧的）。

兜底层次（为什么 Redis 丢了也不致命）：知识库原料一直在本地 Postgres，
下次上传/点「我已全部上传完成」会重新识别再回传——本模块保证的是
「已识别成功但网络/中央抖动」这段不丢，不是唯一防线。

fail-open：Redis 不可用时 enqueue/flush 静默跳过，绝不影响上传主流程。
价格红线正交：payload 只有行业标签+公司画像字段，无任何价格。
"""
from __future__ import annotations

import json
import os
from typing import Any

_KEY = "soul:outbox"          # String：最新待发 payload（JSON）
_META = "soul:outbox:meta"    # Hash：attempts / last_err（观测用）
RETRY_SECONDS = int(os.getenv("SOUL_RELAY_RETRY", "600"))   # 默认 10 分钟一趟


async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


async def enqueue(payload: dict[str, Any], err: str = "") -> None:
    """回传失败时收留 payload（覆盖旧的：只重发最新识别结果）。"""
    try:
        r = await _redis()
        await r.set(_KEY, json.dumps(payload, ensure_ascii=False))
        await r.hset(_META, "last_err", (err or "")[:200])
    except Exception:  # noqa: BLE001 - Redis 不可用不拖累主流程
        pass


async def pending() -> dict[str, Any] | None:
    try:
        r = await _redis()
        raw = await r.get(_KEY)
        return json.loads(raw) if raw else None
    except Exception:  # noqa: BLE001
        return None


async def flush() -> dict[str, Any]:
    """重发一次：中央 200 收下（deliver 返回 ok）才清队列。"""
    payload = await pending()
    if not payload:
        return {"ok": True, "empty": True}
    from poc_pharma.shared import soul_builder
    res = await soul_builder.deliver(payload)
    try:
        r = await _redis()
        if res.get("ok"):
            await r.delete(_KEY)
            await r.delete(_META)
        else:
            await r.hincrby(_META, "attempts", 1)
            await r.hset(_META, "last_err", str(res.get("skipped") or "")[:200])
    except Exception:  # noqa: BLE001
        pass
    return res


async def loop() -> None:
    """后台常驻重发循环（main lifespan 启动·仅投射客户端有事做）。"""
    import asyncio
    while True:
        try:
            await flush()
        except Exception:  # noqa: BLE001 - 循环永不因单次异常退出
            pass
        try:                                     # #153：进化沉淀外发件搭同一趟车重发
            from poc_pharma.shared import soul_evolution
            await soul_evolution.flush_outbox()
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(RETRY_SECONDS)
