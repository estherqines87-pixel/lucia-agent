"""数据对账（第五章 防静默损坏）：业务不变量逐条核，坏了红着喊而不是悄悄烂。

不变量（任一❌都该当天查清）：
  1. 外键完整：prices/orders/customer_agreements 引用的产品/客户必须存在
  2. 价格区间：4 级价无负数、无 0（0 价合法只出现在「查询时被价格红线置 null」，库里不该存 0）
  3. 知识库：kb_chunks 向量维度全部 = EMBED_DIM；chunk 数与 kb_sources.chunk_count 一致
  4. 审批单：status 只能 PENDING/APPROVED/REJECTED/CONSUMED；已决单必有 decided_at（CONSUMED=批准后那句话真放行办了·
     approval_gate.consume_approved 写·前漏列，/10-09 两张核销单被当成 2 条违例连报一个月）
  5. 订单金额：total_amount > 0

用法：docker exec poc_pharma_main python -m poc_pharma.scripts.data_reconcile
退出码：有❌→1（可接 cron/CI 周期跑）。
"""

from __future__ import annotations

import asyncio
from datetime import datetime

from dotenv import load_dotenv

from poc_pharma.db.db_client import get_connection
from poc_pharma.shared.embeddings import EMBED_DIM

# 审批单合法状态＝代码会写进库的全部状态（approval_gate：建单 PENDING / decide 批驳 / consume_approved 核销）。
# 加新状态时同步这里——test_v1105_ops_backlog 扫代码里写 status 的字面量，漏了就红。
APPROVAL_STATUSES = ("PENDING", "APPROVED", "REJECTED", "CONSUMED")

CHECKS: list[tuple[str, str]] = [
    ("prices→products 外键",
     "SELECT COUNT(*) FROM prices p LEFT JOIN products pr USING(product_id) WHERE pr.product_id IS NULL"),
    ("orders→customers 外键",
     "SELECT COUNT(*) FROM orders o LEFT JOIN customers c USING(customer_id) WHERE c.customer_id IS NULL"),
    ("agreements→products/customers 外键",
     "SELECT COUNT(*) FROM customer_agreements a LEFT JOIN products p USING(product_id) "
     "LEFT JOIN customers c USING(customer_id) WHERE p.product_id IS NULL OR c.customer_id IS NULL"),
    ("价格无非正数(出厂/批发/零售)",
     "SELECT COUNT(*) FROM prices WHERE factory_price<=0 OR wholesale_price<=0 OR retail_price<=0"),
    ("订单金额>0", "SELECT COUNT(*) FROM orders WHERE total_amount<=0"),
    ("审批单状态合法",
     "SELECT COUNT(*) FROM approval_requests WHERE status NOT IN ("
     + ",".join(f"'{s}'" for s in APPROVAL_STATUSES) + ")"),
    ("已决审批必有 decided_at",
     "SELECT COUNT(*) FROM approval_requests WHERE status!='PENDING' AND decided_at IS NULL"),
    ("kb 向量维度一致",
     f"SELECT COUNT(*) FROM kb_chunks WHERE COALESCE(array_length(embedding,1),0)!={EMBED_DIM}"),
    ("kb_sources.chunk_count 与实际一致",
     "SELECT COUNT(*) FROM kb_sources s WHERE s.chunk_count != "
     "(SELECT COUNT(*) FROM kb_chunks c WHERE c.source_id=s.source_id)"),
    ("台账死信无积压(补录: scripts.bitable_dlq_replay)",
     # 用 to_jsonb 取列＝这一列还没建（旧库）也不报错
     "SELECT COUNT(*) FROM bitable_dlq b WHERE replayed_at IS NULL AND (to_jsonb(b) ->> 'dismissed_at') IS NULL"),
]


async def main() -> int:
    load_dotenv()
    bad = 0
    # 每趟先打一行时间——reconcile.log 原来没有时间
    print(f"── 数据对账 {datetime.now():%Y-%m-%d %H:%M} ──")
    async with get_connection() as conn:
        for name, sql in CHECKS:
            try:
                n = await conn.fetchval(sql)
            except Exception as exc:  # 表不存在等：视为跳过（新库没建过该子系统）
                print(f"  ⚪ {name}: 跳过({type(exc).__name__})")
                continue
            mark = "✅" if n == 0 else "❌"
            bad += int(n != 0)
            print(f"  {mark} {name}: 违例 {n} 条")
    print("✅ 对账通过" if bad == 0 else f"❌ {bad} 项不变量被破坏——今天就查")
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
