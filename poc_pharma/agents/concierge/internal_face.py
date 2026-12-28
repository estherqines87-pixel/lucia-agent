"""Ann 对内面的数据工具：客服简报——真实统计 + 最近外部线索。

确定性取数零编造：会话/消息量来自 Redis（chat_mem:concierge:*），
线索来自「外部客服线索台账」（与告警/落档同一来源）。任何一路失败给空值不抛。
"""

from __future__ import annotations

import os
from typing import Any

from poc_pharma.agents.concierge.lead_bridge import _app_token, _ensure_table


async def get_service_brief() -> dict[str, Any]:
    """客服窗口简报：{sessions, messages, recent_leads[≤8]}。"""
    sessions = messages = 0
    try:
        import redis.asyncio as aioredis

        r = aioredis.from_url(
            os.getenv("REDIS_URL", "redis://poc_pharma_redis:6379/0"),
            decode_responses=True, socket_connect_timeout=2, socket_timeout=2,
        )
        async for key in r.scan_iter("chat_mem:concierge:*", count=100):
            sessions += 1
            messages += int(await r.llen(key) or 0) // 2
        await r.aclose()
    except Exception:
        pass

    leads: list[dict[str, str]] = []
    try:
        from poc_pharma.feishu.client import FEISHU_BASE, FeishuClient
        from poc_pharma.shared.http_client import get_client

        fc = FeishuClient(app_id=os.getenv("FEISHU_APP_ID"),
                          app_secret=os.getenv("FEISHU_APP_SECRET"), mock_mode=False)
        tid = await _ensure_table(fc)
        token = await fc.get_tenant_access_token()
        # 普查#16：原来只取第一页 8 条且无排序——「第一页 8 条 ≠ 最近 8 条」，台账攒到几百条后
        # 老板问"最近有什么线索"，Ann 可能念的是三个月前那 8 条。改成翻页收全（有界 ≤10 页）
        # 后按「时间」（写入方 now_ms 的毫秒数）本地倒排取 8——不赌飞书的默认返回顺序。
        rows: list[dict[str, Any]] = []
        page_token = ""
        truncated = True   # 翻页上限打满还有下页 → 简报要说明只看了一部分，不装全量
        for _ in range(10):
            url = (f"{FEISHU_BASE}/bitable/v1/apps/{_app_token()}/tables/{tid}/records"
                   f"?page_size=200" + (f"&page_token={page_token}" if page_token else ""))
            resp = await get_client().get(url, headers={"Authorization": f"Bearer {token}"},
                                          timeout=15.0)
            data = resp.json().get("data", {}) or {}
            rows.extend(data.get("items") or [])
            page_token = data.get("page_token") or ""
            if not data.get("has_more") or not page_token:
                truncated = False
                break

        def _ts(item: dict[str, Any]) -> float:
            v = (item.get("fields") or {}).get("时间")
            try:
                return float(v)
            except (TypeError, ValueError):
                return 0.0

        for item in sorted(rows, key=_ts, reverse=True)[:8]:
            f = item.get("fields", {})
            def _s(v: Any) -> str:
                if isinstance(v, list):
                    return "".join(x.get("text", "") for x in v if isinstance(x, dict))
                return str(v or "")
            leads.append({k: _s(f.get(k)) for k in ("时间", "类型", "客户原话", "联系方式", "状态")})
    except Exception:
        truncated = False
    note = "线索全量见飞书「外部客服线索台账」"
    if leads and truncated:
        note = (f"台账较大，本次只翻了前 {len(rows)} 条里的最新 8 条（可能有更新的没看到）；" + note)
    return {"sessions": sessions, "messages": messages, "recent_leads": leads, "note": note}
