"""X（推特）海外热门话题（应用端左上角下拉窗·每天只更新一次·最多 30 条）。

接入口径：X 官方 开放了 MCP（api.x.com/mcp），但我们是**定时拉取**不是对话式调用，直连同源 REST（GET
/2/trends/by/woeid/{woeid}）更省——每天整站只发 1 次请求。点亮方式与多模型 key 同款「配一个亮一个」：env
`X_BEARER_TOKEN` 配了才启用；没配 → enabled=False，前端连窗口都不露。`X_TRENDS_WOEID` 默认 1=全球（海外热门）。

成本口径（X 2026-02 起按量计费·无免费层）：每天 1 次 × ≤30 条 ≈ 美分级/天；
当日结果落 Redis 缓存，同一天绝不发第二次请求（防重复计费的硬闸）。
fail-open：拉取失败 → 回上一次缓存（带真实更新时间·诚实标注），没缓存 → 空列表。
价格红线/积分正交：纯外部公开数据，无价格、无内部口径；文案层不出现 token/模型字眼。
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any

_KEY = "x:trends:cache"
_CST = timezone(timedelta(hours=8))     # 「每天」按北京时间算


def enabled() -> bool:
    return bool((os.getenv("X_BEARER_TOKEN") or "").strip())


def _woeid() -> str:
    return (os.getenv("X_TRENDS_WOEID") or "1").strip() or "1"


async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


async def _fetch_remote() -> list[dict[str, Any]]:
    """真拉一次 X trends。异常上抛给调用方走缓存兜底。"""
    import httpx
    url = f"https://api.x.com/2/trends/by/woeid/{_woeid()}"
    headers = {"Authorization": f"Bearer {os.getenv('X_BEARER_TOKEN', '').strip()}"}
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get(url, headers=headers,
                        params={"max_trends": 30, "trend.fields": "trend_name,tweet_count"})
        r.raise_for_status()
        data = r.json().get("data") or []
    items = []
    for i, d in enumerate(data[:30]):
        name = str(d.get("trend_name") or "").strip()
        if not name:
            continue
        items.append({"rank": i + 1, "name": name, "posts": d.get("tweet_count")})
    return items


async def get_trends() -> dict[str, Any]:
    """当日热门（缓存优先·一天最多真拉 1 次）。永不抛异常。"""
    if not enabled():
        return {"enabled": False, "items": [], "updated_ts": 0}
    cached: dict[str, Any] | None = None
    today = datetime.now(_CST).strftime("%Y-%m-%d")
    try:
        r = await _redis()
        raw = await r.get(_KEY)
        if raw:
            d = json.loads(raw)
            if isinstance(d, dict) and isinstance(d.get("items"), list):
                cached = d
    except Exception:  # noqa: BLE001 - Redis 抖动：当没缓存处理
        cached = None
    if cached and cached.get("date") == today and cached["items"]:
        return {"enabled": True, "items": cached["items"], "updated_ts": int(cached.get("ts") or 0)}
    try:
        items = await _fetch_remote()
        if not items:
            raise RuntimeError("empty trends")
        fresh = {"date": today, "ts": int(time.time()), "items": items}
        try:
            r = await _redis()
            await r.set(_KEY, json.dumps(fresh, ensure_ascii=False), ex=7 * 86400)
        except Exception:  # noqa: BLE001 - 缓存写失败不影响本次返回
            pass
        return {"enabled": True, "items": items, "updated_ts": fresh["ts"]}
    except Exception:  # noqa: BLE001 - 拉取失败：回旧缓存（时间戳诚实），没有就空
        if cached and cached["items"]:
            return {"enabled": True, "items": cached["items"], "updated_ts": int(cached.get("ts") or 0)}
        return {"enabled": True, "items": [], "updated_ts": 0}
