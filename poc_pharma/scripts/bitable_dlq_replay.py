"""台账死信重放 CLI：把写失败入队的台账记录补写回飞书。

用法（docker exec 进任一带 DB+飞书凭据的容器）：
  这一天（中央时区 0 点）之前进队、还没补写的标成「不补写」（行照留·不再自动补写）docker exec poc_pharma_main python
  -m poc_pharma.scripts.bitable_dlq_replay --undismiss # 撤销「不补写」

重放前会先修已知的坏字段（前「https://.feishu.cn」坏链接 → 通用域名·超链接值按表里真实的列类型改写，经营建议台账「文档
链接」列若是没数据的附件列会先改成超链接列）。平时不用手动跑：main 每小时自动补写最近 7 天、试过不到 5 次的（
bitable_dlq.replay_loop）。

注意 batch_create 非幂等：重放成功但标记失败的窗口可能产生重复行——宁重勿丢，重复行台账里肉眼可见，丢失看不见。
"""

from __future__ import annotations

import asyncio
import sys

from dotenv import load_dotenv

from poc_pharma.feishu import bitable_dlq


async def main() -> int:
    load_dotenv()
    if "--dismiss" in sys.argv:
        import datetime as dt
        i = sys.argv.index("--dismiss")
        try:
            day = dt.date.fromisoformat(sys.argv[i + 1])
        except (IndexError, ValueError):
            print("用法：--dismiss 2026-11-06 \"原因\"（这一天 0 点之前进队的标成不补写）")
            return 2
        note = sys.argv[i + 2] if len(sys.argv) > i + 2 else "老板定：不补写"
        from poc_pharma.shared import clock
        n = await bitable_dlq.dismiss(dt.datetime.combine(day, dt.time(0, 0), tzinfo=clock.tz()), note)
        print(f"已把 {day} 之前的 {n} 条积压标成「不补写」（行照留·撤销用 --undismiss）")
        return 0
    if "--undismiss" in sys.argv:
        n = await bitable_dlq.undismiss()
        print(f"已撤销 {n} 条「不补写」，它们回到积压")
        return 0
    if "--list" in sys.argv:
        items = await bitable_dlq.pending(100000)
        nd = await bitable_dlq.dismissed_count()
        if nd:
            print(f"（另有 {nd} 条老板定了不补写，不算积压）")
        if not items:
            print("✅ 死信队列无积压")
            return 0
        from collections import Counter
        kinds = Counter(str(it.get("last_error") or it["error"])[:60] for it in items)
        for msg, n in kinds.most_common(20):
            print(f"  {n:>5} 条  {msg}")
        first, last = items[0]["created_at"], items[-1]["created_at"]
        print(f"共 {len(items)} 条积压（{first:%m-%d} ~ {last:%m-%d}）——直接重放：去掉 --list 再跑一次")
        return 1
    res = await bitable_dlq.replay_all()
    if res.get("busy"):
        print("⏳ 后台正在自动补写，稍后再跑一次（两边同时补写会产生重复行）")
        return 1
    print(f"重放完成：积压 {res['pending']} 条 → 成功 {res['replayed']} / 失败 {res['failed']}")
    return 0 if res["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
