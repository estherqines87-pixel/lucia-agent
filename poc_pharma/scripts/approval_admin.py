"""审批单管理 CLI（审批门的老板侧）。刻意不做公网端点——无鉴权变更面是洞。

用法（docker exec 进任一带 DB 的容器）：
  docker exec poc_pharma_main python -m poc_pharma.scripts.approval_admin list
  docker exec poc_pharma_main python -m poc_pharma.scripts.approval_admin list --all
  docker exec poc_pharma_main python -m poc_pharma.scripts.approval_admin approve 3 --by 老板 --comment 同意
  docker exec poc_pharma_main python -m poc_pharma.scripts.approval_admin reject 3 --by 老板 --comment 价格再谈
"""

from __future__ import annotations

import argparse
import asyncio

from dotenv import load_dotenv

from poc_pharma.shared import approval_gate


def _fmt(r: dict) -> str:
    head = f"#{r['ticket_id']} [{r['status']}] {r['agent']} | {r['created_at']:%m-%d %H:%M}"
    task = (r["task_text"] or "").replace("\n", " ")[:80]
    req = f" | 申请人:{r['requester']}" if r.get("requester") else ""  # 操作归因
    tail = f" | 决:{r['decided_by']} {r['comment']}" if r["status"] != "PENDING" else ""
    return f"{head} | {task}{req}{tail}"


async def main() -> int:
    load_dotenv()
    p = argparse.ArgumentParser(description="审批单管理")
    sub = p.add_subparsers(dest="cmd", required=True)
    lp = sub.add_parser("list", help="列审批单（默认只看 PENDING）")
    lp.add_argument("--all", action="store_true")
    for name in ("approve", "reject"):
        sp = sub.add_parser(name)
        sp.add_argument("ticket", type=int)
        sp.add_argument("--by", default="老板")
        sp.add_argument("--comment", default="")
    args = p.parse_args()

    if args.cmd == "list":
        rows = await approval_gate.list_requests(None if args.all else "PENDING")
        if not rows:
            print("（没有待办审批单）" if not args.all else "（没有任何审批单）")
        for r in rows:
            print(_fmt(r))
        return 0

    if args.cmd == "approve":
        # 对外发布单只能由老板在内容中心预览里确认——命令行只许驳回；查不到单子类型（数据库暂时不可用等）一律不批（fail-closed）
        kind = await approval_gate.agent_of(args.ticket)
        if kind is None:
            print(f"#{args.ticket} {approval_gate.LOOKUP_FAILED}")
            return 1
        if kind in approval_gate.PREVIEW_ONLY_AGENTS:
            print(f"#{args.ticket} {approval_gate.PREVIEW_ONLY_AGENTS[kind]}（命令行只能驳回这类单）")
            return 1
    row = await approval_gate.decide(
        args.ticket, approved=(args.cmd == "approve"), by=args.by, comment=args.comment
    )
    if row is None:
        print(f"#{args.ticket} 不存在或已被处理过")
        return 1
    if str(row.get("agent") or "") == "price_page":   # 价格页单：批准后的执行在后台任务里，等它跑完再退出
        from poc_pharma.shared import price_page_approval
        await price_page_approval.drain()
    if str(row.get("agent") or "") == "content_pub":  # 对外发布单（只能驳回）：等驳回的后台收尾（草稿置已驳回+通知）跑完再退出
        from poc_pharma.shared import publish_approval
        await publish_approval.drain()
    print("已更新：" + _fmt(row))
    # 命令行批复原来不续办、不回执（经办人永远等不到结果）——与界面/飞书同一条链：批准先替经办人续办，再按来源渠道回执经办人，
    # 老板那边收一句结果。结构化单（价格页/发布/账户）各自已处理，这里是空操作。
    approved = args.cmd == "approve"
    if str(row.get("agent") or "") not in approval_gate.STRUCTURED_AGENTS:
        if approved:
            print("正在替经办人续办（最长约 5 分钟）……")
        delivered = await approval_gate.notify_requester(row, approved=approved, by=args.by)
        print("结果已回给经办人。" if delivered else "结果没能送达经办人（已提醒老板）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
