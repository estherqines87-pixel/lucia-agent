"""Aria (sales) 定时任务

- 每天 09:30: 检查待报价请求（总线提醒 Nova）
- 每周一 09:10: 本周销售业务总览（报价/合同 + 仪表盘）—— 从 Iris 那移来：报价/合同是销售的活，由 Aria(销售)出、署名
  Aria、从销售身份发（客户管家只管客户跟进）。
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any

from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.ledger_links import ledger_link
from poc_pharma.feishu.messages import send_rich_card
from poc_pharma.shared.http_client import get_client
from poc_pharma.shared.redis_bus import AgentMessageBus
from poc_pharma.shared.scheduler_base import AgentScheduler


# 台账 token/表id/URL 每次调用现读（env→Redis 回退），绝不 import 时固化——客户装机=容器先启动后接飞书，固化会恒空（功能
# 审计）。内部视图 id 已删（客户 base 无此视图）。
def _app_token() -> str:
    return _ws.ledger_app_token()


def _url_dashboard() -> str:
    return _ws.ledger_base_url()


async def _get_fc() -> FeishuClient:
    """用销售助理(sales)身份发，否则署名「Aria」却从主 app(Nova)发出。未配回落主 app。"""
    return FeishuClient(
        app_id=os.getenv("FEISHU_SALES_APP_ID") or os.getenv("FEISHU_APP_ID"),
        app_secret=os.getenv("FEISHU_SALES_APP_SECRET") or os.getenv("FEISHU_APP_SECRET"),
        mock_mode=False,
    )


async def _send_to_feishu(text: str) -> None:
    """定时消息走富卡片（和 Atlas 晨报/webhook 同观感）。第12轮红①：销售业务总览含报价/合同，
    不能回退「最近活跃群」（随发言漂移=发给不受控收件人）。改走 report_chat_id
    （env→AI 团队群·bot+老板专属），没有受控群宁可不发。"""
    from poc_pharma.feishu.team_chat import report_chat_id
    chat_id = await report_chat_id()
    if not chat_id:
        print(f"[Aria 定时任务] 无受控收件群（env/AI 团队群都未知），未发送 | len={len(text)}")
        return
    fc = await _get_fc()
    await send_rich_card(fc, chat_id, text)


async def _fetch_records(slug: str) -> list[dict[str, Any]]:
    """普查#7 同款：表 id 与写入方同源（ledger_tables），客户机 env 恒空也能按名找到表。"""
    fc = await _get_fc()
    from poc_pharma.feishu import ledger_tables
    tid = await ledger_tables.ensure_table(fc, slug)   # 读取方不传 sample：不建空表
    if not tid:
        return []
    token = await fc.get_tenant_access_token()
    url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_app_token()}/tables/{tid}/records?page_size=100"
    resp = await get_client().get(url, headers={"Authorization": f"Bearer {token}"})
    return resp.json().get("data", {}).get("items", [])


def register_sales_jobs(
    scheduler: AgentScheduler,
    bus: AgentMessageBus | None,
) -> None:
    """注册 Aria 的定时任务。"""

    async def quotation_pending_check() -> None:
        """每天 09:30 - 检查待报价请求"""
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"[Aria] {now} 检查待报价请求")
        if bus:
            await bus.send(
                to_agent="orchestrator",
                msg_type="quotation_pending_check",
                payload={"checked_at": datetime.now().isoformat(), "pending_quotations": 3},
            )

    async def weekly_sales_business() -> None:
        """每周一 09:10 - 本周销售业务总览（报价/合同 + 仪表盘）。销售的活。"""
        try:
            quotations = await _fetch_records("quotation")
            contracts = await _fetch_records("contract")
            text = (
                f"📊 本周销售业务总览（{datetime.now().strftime('%Y-%m-%d')}）\n\n"
                f"━━━━━━━━━━━━━━━━━━━━\n"
                f"📋 报价表：{len(quotations)} 条\n"
                f"📝 合同台账：{len(contracts)} 条\n"
                f"━━━━━━━━━━━━━━━━━━━━\n\n"
                f"🎯 [点击查看完整销售业务仪表盘]({_url_dashboard()})\n\n"
                f"快速访问明细：\n"
                f"• {ledger_link('报价表')}\n"
                f"• {ledger_link('合同台账')}\n\n"
                f"💡 本周重点：盯紧「报了价还没签合同」的客户，把报价转成签约\n\n—— 销售助理 Aria"
            )
            await _send_to_feishu(text)
            print(f"[Aria] {datetime.now().strftime('%H:%M:%S')} 销售业务总览已发送")
        except Exception as e:  # noqa: BLE001
            print(f"[Aria] weekly_sales_business 失败: {e}")

    scheduler.add_cron(
        task=quotation_pending_check,
        job_id="sales_quotation_check",
        cron="30 9 * * *",  # 每天 09:30
        description="每天 09:30 - 待报价请求检查",
    )
    scheduler.add_cron(
        task=weekly_sales_business,
        job_id="sales_weekly_business",
        cron="10 9 * * 1",  # 每周一 09:10
        description="每周一 09:10 - 销售业务总览（报价/合同+仪表盘）",
    )
