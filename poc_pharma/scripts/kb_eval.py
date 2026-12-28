"""知识库检索评测闭环（Tier-2）：金标问答集 → 真实嵌入检索 → recall@k / MRR。

衡量「传一堆资料后反复问，能不能查准」。用真实 fastembed 模型 + 真实 Postgres
（专用 chat_id，跑完即清，不污染业务数据）。

用法（容器内，有 GPU/模型缓存）：
  docker exec poc_pharma_main python -m poc_pharma.scripts.kb_eval
或本地（装了 fastembed + 能连库）：
  source .venv/bin/activate && python -m poc_pharma.scripts.kb_eval

退出码：recall@3 < 阈值(默认 0.8) → 1，便于接 CI/定时回归。
"""

from __future__ import annotations

import asyncio
import os

from dotenv import load_dotenv

from poc_pharma.db.db_client import get_connection
from poc_pharma.shared import knowledge_base as kb

EVAL_CHAT = "__kb_eval__"
TOP_K = int(os.getenv("KB_EVAL_TOPK", "3"))
RECALL_THRESHOLD = float(os.getenv("KB_EVAL_RECALL_MIN", "0.8"))

# 金标语料：单企业内部常见文档（退货/物流/发票/保修/合规）。每篇一个来源。
GOLDEN_DOCS = [
    ("退货政策.txt",
     "退货政策\n本公司支持七天无理由退货，药品需未拆封、包装完整、不影响二次销售。"
     "处方药一经售出不退不换。退货运费由买方承担，质量问题除外。"),
    ("物流时效.txt",
     "物流与配送\n默认顺丰陆运，华东地区隔日达，偏远地区 3-5 个工作日。"
     "冷链药品全程 2-8℃ 温控，附温度记录。满 5000 元包邮。"),
    ("发票说明.txt",
     "发票与对账\n支持开具增值税专用发票与普通发票，月结客户每月 5 日统一开票。"
     "发票抬头与开户信息以合同登记为准，红冲需先退回原票。"),
    ("售后保修.txt",
     "售后与质量\n器械类产品保修一年，非人为损坏免费维修。"
     "药品质量问题凭批号与购买凭证 48 小时内响应，按规定召回与赔付。"),
]

# 金标问答：问题 → 期望命中的来源。覆盖同义/口语化问法。
GOLDEN_QA = [
    ("买的药能退吗，怎么退货", "退货政策.txt"),
    ("处方药可以退换吗", "退货政策.txt"),
    ("发货多久能到，包邮吗", "物流时效.txt"),
    ("冷链药品怎么保证温度", "物流时效.txt"),
    ("能开增值税专票吗，什么时候开", "发票说明.txt"),
    ("器械坏了保修多久", "售后保修.txt"),
    ("药品有质量问题找谁，多久响应", "售后保修.txt"),
]


async def _clear() -> None:
    async with get_connection() as conn:
        await conn.execute("DELETE FROM kb_chunks WHERE chat_id=$1", EVAL_CHAT)
        await conn.execute("DELETE FROM kb_sources WHERE chat_id=$1", EVAL_CHAT)


async def main() -> int:
    load_dotenv()
    await kb.ensure_kb_schema()
    await _clear()
    print(f"== 知识库检索评测 == model={os.getenv('EMBED_MODEL', 'BAAI/bge-small-zh-v1.5')} top_k={TOP_K}")

    total_chunks = 0
    for name, text in GOLDEN_DOCS:
        res = await kb.ingest_document(EVAL_CHAT, name, text)
        total_chunks += res.get("chunks", 0)
    print(f"入库：{len(GOLDEN_DOCS)} 篇 / {total_chunks} 片\n")

    hit, rr_sum = 0, 0.0
    for q, expect in GOLDEN_QA:
        hits = await kb.search(EVAL_CHAT, q, top_k=TOP_K)
        rank = next((i + 1 for i, h in enumerate(hits) if h["source_name"] == expect), 0)
        ok = rank != 0
        hit += int(ok)
        rr_sum += (1.0 / rank) if rank else 0.0
        top = hits[0]["source_name"] if hits else "—"
        mark = "✅" if ok else "❌"
        print(f"{mark} rank={rank or '>k'} top={top:<12} 期望={expect:<12} | {q}")

    n = len(GOLDEN_QA)
    recall = hit / n
    mrr = rr_sum / n
    print(f"\nrecall@{TOP_K} = {recall:.2f}  ({hit}/{n})   MRR = {mrr:.3f}")
    await _clear()

    ok = recall >= RECALL_THRESHOLD
    print(("✅ 通过" if ok else "❌ 未达阈值") + f"（阈值 recall@{TOP_K} ≥ {RECALL_THRESHOLD}）")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
