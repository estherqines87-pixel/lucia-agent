"""部署预热：把嵌入 + 二审复核模型下到共享卷并加载一遍，免得**第一个真实客户查询**时才现下 ~1G 模型(那一下会卡/回落)。部
署后跑一次即可。

模型缓存在共享命名卷(embed_cache)，预热任一容器=全员复用。
用法（容器内·rebuild_agents.sh 已自动调）：
  docker exec poc_pharma_orchestrator python -m poc_pharma.scripts.warmup_models
"""
from __future__ import annotations

import asyncio


async def main() -> int:
    # 1. 嵌入模型（小·快）
    try:
        from poc_pharma.shared.embeddings import embed_query
        await asyncio.to_thread(embed_query, "预热")
        print("✅ 嵌入模型已就绪")
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ 嵌入模型预热失败: {type(e).__name__}: {e}")

    # 2. 二审复核模型（大·~1G·首次下载到卷）
    try:
        from poc_pharma.shared import reranker
        if not reranker.enabled():
            print("· 二审已关闭(RERANK_ENABLED=0)，跳过")
            return 0
        out = await reranker.rerank("预热查询", [{"text": "预热文本"}], 1)
        if out is not None:
            print("✅ 二审复核模型已就绪（已缓存到共享卷，全员复用）")
        else:
            print("⚠️ 二审模型暂不可用（将回落原混合检索·不影响检索可用）")
    except Exception as e:  # noqa: BLE001
        print(f"⚠️ 二审模型预热失败(不影响检索): {type(e).__name__}: {e}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
