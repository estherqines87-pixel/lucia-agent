"""Atlas (cockpit) 定时任务 - A3-P2 真实化版本
四个定时任务全部调用真实 capability + 发飞书群 + 蓝链：
- daily_inventory_check (每天09:00): 调 analyze_inventory，库存简报+蓝链
- weekly_report (每周一08:00): 调 periodic_report(weekly)，周报+PPTX+蓝链
- monthly_report (每月1号09:00): 调 periodic_report(monthly)，月报+PPTX+蓝链
- quarterly_report (每季度1号09:00): 调 periodic_report(quarterly)，季报+PPTX+蓝链（新加）
"""
from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.messages import FeishuMessages
from poc_pharma.shared.redis_bus import AgentMessageBus
from poc_pharma.shared.scheduler_base import AgentScheduler

# 飞书业务台账URL（蓝链跳转用）
FEISHU_BASE_URL = _ws.ledger_base_url()
URL_INVENTORY = f"{FEISHU_BASE_URL}?table={_ws.table_id('inventory')}"  # 库存建议台账
URL_REPORT = f"{FEISHU_BASE_URL}?table={_ws.table_id('periodic_report')}"  # 经营报告台账


async def _get_fc() -> FeishuClient:
    # 署名修复：Atlas 的定时晨报要用 Atlas(cockpit)身份发，否则群里署名错成「中控调度 Nova」(主 app)。cockpit app 没配时回
    # 落主 app(总比不发好)。
    return FeishuClient(
        app_id=os.getenv("FEISHU_COCKPIT_APP_ID") or os.getenv("FEISHU_APP_ID"),
        app_secret=os.getenv("FEISHU_COCKPIT_APP_SECRET") or os.getenv("FEISHU_APP_SECRET"),
        mock_mode=False,
    )


async def _send_to_feishu(text: str, file_paths: list[str] | None = None) -> None:
    """把消息+附件发到**受控**收件群。第12轮红①：普查#2 的回退原来用「最近活跃群」——那个 Redis 键随任何群的发言漂移，经营晨报
    /库存简报会投进最后有人说话的员工群。改走 report_chat_id（env→AI 团队群·bot+老板专属），没有受控群就宁可不发。"""
    from poc_pharma.feishu.team_chat import report_chat_id
    chat_id = await report_chat_id()
    if not chat_id:
        # 日志收敛：不打全文（经营数字/客户名不进容器日志），只记长度与首行
        head = text.splitlines()[0] if text else ""
        print(f"[Atlas 定时任务] 无受控收件群（env/AI 团队群都未知），未发送 | len={len(text)} 首行={head[:40]!r}")
        return
    fc = await _get_fc()
    msg = FeishuMessages(fc)
    # 晨报走富卡片（和 webhook 回复同款渲染），不再发裸 markdown 文本
    from poc_pharma.feishu.messages import send_rich_card
    await send_rich_card(fc, chat_id, text)
    if file_paths:
        for fp in file_paths:
            p = Path(fp)
            if p.exists():
                try:
                    await msg.send_file(chat_id, str(p), p.name)
                except Exception as e:  # noqa: BLE001
                    print(f"[Atlas 定时任务] 发附件失败: {e}")


def register_cockpit_jobs(
    scheduler: AgentScheduler,
    bus: AgentMessageBus | None,
) -> None:
    """注册 Atlas 的定时任务（A3-P2 真实化版）"""

    async def daily_inventory_check() -> None:
        """每日 09:00 - 库存简报"""
        now = datetime.now().strftime("%H:%M:%S")
        print(f"[Atlas] {now} 执行每日库存检查")
        try:
            from poc_pharma.agents.cockpit.capabilities.inventory_advice import analyze_inventory
            result = await analyze_inventory()
            cats = result.get("categories", [])
            cats_str = " / ".join(f"{c['name']}{c['count']}" for c in cats[:5])
            text = (
                f"📦 大家早～今日库存概览（{datetime.now().strftime('%Y-%m-%d')}）\n\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"{result.get('summary', '')}\n"
                f"重点品类：{cats_str}\n"
                f"━━━━━━━━━━━━━━━━━━━━\n\n"
                f"📊 [查看库存建议台账]({URL_INVENTORY})\n\n"
                f"—— 经营顾问 Atlas"
            )
            await _send_to_feishu(text)
            print(f"[Atlas] {datetime.now().strftime('%H:%M:%S')} 库存简报已发送")
        except Exception as e:  # noqa: BLE001
            print(f"[Atlas] daily_inventory_check 失败: {e}")

    async def morning_dashboard() -> None:
        """每日 08:00 - 经营驾驶舱晨报 (D任务)"""
        now = datetime.now().strftime("%H:%M:%S")
        print(f"[Atlas] {now} 推送经营驾驶舱晨报")
        try:
            from poc_pharma.agents.cockpit.capabilities.morning_briefing import (
                generate_morning_briefing,
            )
            result = await generate_morning_briefing()
            await _send_to_feishu(result["briefing_text"])
            kpis = result["kpis"]
            print(f"[Atlas] {datetime.now().strftime('%H:%M:%S')} 晨报已发送 (断货{kpis['out_of_stock']}/VIP{kpis['vip_count']}/总客户{kpis['total_customers']})")
        except Exception as e:  # noqa: BLE001
            print(f"[Atlas] morning_dashboard 失败: {e}")


    async def weekly_report() -> None:
        """每周一 08:00 - 周报"""
        now = datetime.now().strftime("%H:%M:%S")
        print(f"[Atlas] {now} 生成周报")
        try:
            from poc_pharma.agents.cockpit.capabilities.periodic_report import (
                generate_periodic_report,
            )
            result = await generate_periodic_report(period="weekly")
            pptx_path = result.get("pptx_path", "")
            kpis = result.get("kpis", {})
            text = (
                f"📊 本周经营周报已生成（{datetime.now().strftime('%Y-%m-%d')}）\n\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"客户总数：{kpis.get('total_customers', 0)}\n"
                f"VIP：{kpis.get('vip_count', 0)}（{kpis.get('vip_ratio', '0%')}）\n"
                f"产品：{kpis.get('total_products', 0)} SKU\n"
                f"协议：{kpis.get('agreements', 0)} 份\n"
                f"━━━━━━━━━━━━━━━━━━━━\n\n"
                f"📎 完整周报PPTX见附件\n"
                f"📊 [查看经营报告台账]({URL_REPORT})\n\n"
                f"—— 经营顾问 Atlas"
            )
            await _send_to_feishu(text, [pptx_path] if pptx_path else None)
            print(f"[Atlas] {datetime.now().strftime('%H:%M:%S')} 周报已发送")
        except Exception as e:  # noqa: BLE001
            print(f"[Atlas] weekly_report 失败: {e}")

    async def monthly_report() -> None:
        """每月 1 号 09:00 - 月报"""
        now = datetime.now().strftime("%H:%M:%S")
        print(f"[Atlas] {now} 生成月报")
        try:
            from poc_pharma.agents.cockpit.capabilities.periodic_report import (
                generate_periodic_report,
            )
            result = await generate_periodic_report(period="monthly")
            pptx_path = result.get("pptx_path", "")
            kpis = result.get("kpis", {})
            text = (
                f"📊 本月经营月报已生成（{datetime.now().strftime('%Y-%m-%d')}）\n\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"客户总数：{kpis.get('total_customers', 0)}\n"
                f"VIP：{kpis.get('vip_count', 0)}（{kpis.get('vip_ratio', '0%')}）\n"
                f"产品：{kpis.get('total_products', 0)} SKU\n"
                f"协议：{kpis.get('agreements', 0)} 份\n"
                f"━━━━━━━━━━━━━━━━━━━━\n\n"
                f"📎 完整月报PPTX见附件\n"
                f"📊 [查看经营报告台账]({URL_REPORT})\n\n"
                f"—— 经营顾问 Atlas"
            )
            await _send_to_feishu(text, [pptx_path] if pptx_path else None)
            print(f"[Atlas] {datetime.now().strftime('%H:%M:%S')} 月报已发送")
        except Exception as e:  # noqa: BLE001
            print(f"[Atlas] monthly_report 失败: {e}")

    async def quarterly_report() -> None:
        """每季度 1 号 09:00 - 季报（新加）"""
        now = datetime.now().strftime("%H:%M:%S")
        print(f"[Atlas] {now} 生成季报")
        try:
            from poc_pharma.agents.cockpit.capabilities.periodic_report import (
                generate_periodic_report,
            )
            result = await generate_periodic_report(period="quarterly")
            pptx_path = result.get("pptx_path", "")
            kpis = result.get("kpis", {})
            text = (
                f"📊 本季度经营季报已生成（{datetime.now().strftime('%Y-%m-%d')}）\n\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"客户总数：{kpis.get('total_customers', 0)}\n"
                f"VIP：{kpis.get('vip_count', 0)}（{kpis.get('vip_ratio', '0%')}）\n"
                f"产品：{kpis.get('total_products', 0)} SKU\n"
                f"协议：{kpis.get('agreements', 0)} 份\n"
                f"━━━━━━━━━━━━━━━━━━━━\n\n"
                f"📎 完整季报PPTX见附件\n"
                f"📊 [查看经营报告台账]({URL_REPORT})\n\n"
                f"—— 经营顾问 Atlas"
            )
            await _send_to_feishu(text, [pptx_path] if pptx_path else None)
            print(f"[Atlas] {datetime.now().strftime('%H:%M:%S')} 季报已发送")
        except Exception as e:  # noqa: BLE001
            print(f"[Atlas] quarterly_report 失败: {e}")

    async def monitor_scan() -> None:
        """第6条：扫员工行为监控板，高危未核实 → 告警 on-call/HR/老板。

        FF_MONITOR_ALERTS 默认关 → scan_and_alert 内部直接跳过（挂着无害）。
        """
        try:
            from poc_pharma.db import db_client
            from poc_pharma.shared import employee_monitor as em
            async with db_client.get_connection() as conn:
                res = await em.scan_and_alert(conn, days=7)
            print(f"[Atlas] 员工监控扫描: {res}")
        except Exception as e:  # noqa: BLE001
            print(f"[Atlas] monitor_scan 失败: {e}")

    async def history_retention_purge() -> None:
        """按各企业留存设置清掉过期历史会话。默认所有企业 0=永久不删 → 空跑无害。"""
        try:
            from poc_pharma.db import conversation_store
            n = await conversation_store.purge_expired()
            if n:
                print(f"[Atlas] 历史会话留存清扫：删除 {n} 次过期会话")
        except Exception as e:  # noqa: BLE001
            print(f"[Atlas] history_retention_purge 失败: {e}")

    async def sync_business_ledgers() -> None:
        """每日 03:00 - 把订单/客户协议从 DB 同步进飞书台账（幂等 upsert·缺表自动建）。
        ★价格红线★：客户协议里处方药/管制/麻醉品类的协议价在源头置空，绝不写进可见台账。"""
        try:
            from poc_pharma.agents.client.capabilities.customer_agreement_to_bitable import (
                sync_agreement_ledger,
            )
            from poc_pharma.agents.cockpit.capabilities.sales_order_to_bitable import (
                sync_order_ledger,
            )
            o = await sync_order_ledger()
            a = await sync_agreement_ledger()
            print(f"[Atlas] 台账同步：订单 {o.get('synced')}/{o.get('total')}，"
                  f"协议 {a.get('synced')}/{a.get('total')}（受限品类协议价留空 {a.get('rx_price_blanked')} 条）")
            # 价格可能随台账同步变化 → 跳语义缓存版本，旧价缓存永不再命中（semantic_cache 规范要求的 bump_version 此前全仓零调用点=
            # 改价后最长 4h 报旧价）。
            try:
                from poc_pharma.shared import semantic_cache
                await semantic_cache.bump_version()
            except Exception:  # noqa: BLE001 - 缓存失效失败不影响同步本身（TTL 兜底仍在）
                pass
        except Exception as e:  # noqa: BLE001 - 同步失败不拖垮调度器
            print(f"[Atlas] sync_business_ledgers 失败: {e}")

    # 注册任务
    scheduler.add_cron(
        task=daily_inventory_check,
        job_id="cockpit_daily_inventory",
        cron="0 9 * * *",
        description="每日 09:00 - 库存简报",
    )
    scheduler.add_cron(
        task=sync_business_ledgers,
        job_id="cockpit_sync_business_ledgers",
        cron="0 3 * * *",
        description="每日 03:00 - 订单/客户协议台账同步（合规红线：受限品类协议价留空）",
    )
    scheduler.add_cron(
        task=history_retention_purge,
        job_id="cockpit_history_retention",
        cron="0 4 * * *",
        description="每日 04:00 - 历史会话留存清扫（默认永久不删则空跑）",
    )
    scheduler.add_cron(
        task=weekly_report,
        job_id="cockpit_weekly_report",
        cron="0 8 * * 1",
        description="每周一 08:00 - 周报",
    )
    scheduler.add_cron(
        task=monthly_report,
        job_id="cockpit_monthly_report",
        cron="0 9 1 * *",
        description="每月 1 号 09:00 - 月报",
    )
    scheduler.add_cron(
        task=quarterly_report,
        job_id="cockpit_quarterly_report",
        cron="0 9 1 1,4,7,10 *",
        description="每季度 1 号 09:00 - 季报（新加）",
    )

    scheduler.add_cron(
        task=morning_dashboard,
        job_id="cockpit_morning_dashboard",
        cron="0 8 * * *",
        description="每日 08:00 - 经营驾驶舱晨报 (D任务)",
    )

    scheduler.add_cron(
        task=monitor_scan,
        job_id="cockpit_monitor_scan",
        cron="30 9 * * *",
        description="每日 09:30 - 员工行为监控扫描+告警 (FF_MONITOR_ALERTS 关则空跑)",
    )
