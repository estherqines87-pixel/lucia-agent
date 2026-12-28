"""语义缓存失效（D2 严格失效机制）：价格/政策一变，跑这个——版本号一跳，全部旧缓存永不再命中。

用法（宿主机或容器内皆可）：
  REDIS_URL=redis://localhost:6380/0 PYTHONPATH=. python scripts/flush_semantic_cache.py
任何改价格/改政策的流程（如台账价格调整、合规口径更新）做完后必须跑一次。
"""

from __future__ import annotations

import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from poc_pharma.shared import semantic_cache  # noqa: E402


async def main() -> None:
    v = await semantic_cache.bump_version()
    print(f"语义缓存已整体失效（新版本号 {v}）——旧缓存自此永不再命中，自然过期清理。")


if __name__ == "__main__":
    asyncio.run(main())
