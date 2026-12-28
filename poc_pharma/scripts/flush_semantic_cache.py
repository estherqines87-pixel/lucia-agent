"""手动清语义缓存（semantic_cache 模块 docstring 一直引用本脚本， 补上真身）。

用法（容器内跑）：
    docker exec pharma_orchestrator python -m poc_pharma.scripts.flush_semantic_cache

效果：版本号一跳，全部旧缓存条目永不再命中（不删键·靠版本隔离·零风险）。
改价后的自动失效已接在每日台账同步任务里（cockpit_sync_business_ledgers）；
本脚本是人工兜底：客户报「AI 报的价不对」时先跑这个，立刻排除缓存嫌疑。
"""
from __future__ import annotations

import asyncio


async def main() -> None:
    from poc_pharma.shared import semantic_cache
    ver = await semantic_cache.bump_version()
    print(f"语义缓存已失效（新版本 {ver}）——旧缓存条目全部不再命中。")


if __name__ == "__main__":
    asyncio.run(main())
