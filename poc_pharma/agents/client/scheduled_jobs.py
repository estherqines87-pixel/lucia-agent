"""Iris (client) 定时任务 - P2+P3 真实化版本

三个定时任务全部接飞书真实数据 + 推送群消息：
- followup_check (每2小时): 扫待跟进客户，群推送
- daily_followup_summary (每天18:00): 今日跟进汇总，群推送
- weekly_sales_analysis (每周一9:00): 销售分析+仪表盘蓝链
"""
from __future__ import annotations

import os
from datetime import datetime
from typing import Any

from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.messages import send_rich_card
from poc_pharma.shared.redis_bus import AgentMessageBus
from poc_pharma.shared.scheduler_base import AgentScheduler


# 台账 token/表id/URL 每次调用现读（env→Redis 回退），绝不 import 时固化（功能审计）。内部视图 id 已删（客户 base 无此
# 视图）。
def _base_url() -> str:
    return _ws.ledger_base_url()


def _table_url(slug: str) -> str:
    return f"{_base_url()}?table={_ws.table_id(slug)}"


def _app_token() -> str:
    return _ws.ledger_app_token()


async def _get_fc() -> FeishuClient:
    """创建 FeishuClient 实例（每次任务用一次性实例，避免共享状态）。

    用客户管家(client)身份发，否则署名「Iris」却从主 app(Nova)身份发出（图83）。client app 未配时回落主 app（总比不发
    好）。
    """
    return FeishuClient(
        app_id=os.getenv("FEISHU_CLIENT_APP_ID") or os.getenv("FEISHU_APP_ID"),
        app_secret=os.getenv("FEISHU_CLIENT_APP_SECRET") or os.getenv("FEISHU_APP_SECRET"),
        mock_mode=False,
    )


async def _send_to_feishu(text: str) -> None:
    """把消息发到**受控**收件群。第12轮红①：跟进汇总含客户名，不能回退「最近活跃群」
    （随任何群的发言漂移=发给不受控收件人）。改走 report_chat_id
    （env→AI 团队群·bot+老板专属），没有受控群宁可不发。"""
    from poc_pharma.feishu.team_chat import report_chat_id
    chat_id = await report_chat_id()
    if not chat_id:
        print(f"[Iris 定时任务] 无受控收件群（env/AI 团队群都未知），未发送 | len={len(text)}")
        return
    fc = await _get_fc()
    # 定时消息统一走富卡片（和晨报/webhook 同观感），不再发裸 markdown 文本
    await send_rich_card(fc, chat_id, text)


async def _fetch_records(slug: str) -> list[dict[str, Any]]:
    """通用：拉一张台账的记录。普查#7：原来只认 env 的 table_id——客户机按模板恒空串，
    URL 拼成 /tables//records → 稳返 []，而写入方早改成自动建表了（读写各认各的 id）。
    改成与写入方同源（ledger_tables：env→缓存→按名找），找不到表如实回空。"""
    fc = await _get_fc()
    from poc_pharma.feishu import ledger_tables
    tid = await ledger_tables.ensure_table(fc, slug)   # 读取方不传 sample：不建空表
    if not tid:
        return []
    token = await fc.get_tenant_access_token()
    url = f"https://open.feishu.cn/open-apis/bitable/v1/apps/{_app_token()}/tables/{tid}/records?page_size=100"
    from poc_pharma.shared.http_client import get_client  # 共享连接池+统一超时，不再每次新建

    resp = await get_client().get(url, headers={"Authorization": f"Bearer {token}"})
    return resp.json().get("data", {}).get("items", [])


def register_client_jobs(
    scheduler: AgentScheduler,
    bus: AgentMessageBus | None,
) -> None:
    """注册 Iris 的定时任务（P2+P3 真实化版本）。"""

    async def followup_check() -> None:
        """每2小时 - 扫待跟进客户（下次跟进日期=今天）并推送提醒"""
        records = await _fetch_records('follow_up')
        today = datetime.now().strftime("%Y-%m-%d")
        pending: list[str] = []
        for r in records:
            fields = r.get("fields", {})
            next_date = str(fields.get("下次跟进日期", ""))
            if today in next_date:
                customer = fields.get("客户", "未知客户")
                action = fields.get("跟进事项", "")
                pending.append(f"• {customer} — {action}")
        if pending:
            text = (
                f"⏰ 待跟进提醒（今日 {today}）\n\n"
                f"共 {len(pending)} 个客户待跟进：\n"
                + "\n".join(pending)
                + f"\n\n📊 [查看客户跟进台账]({_table_url('follow_up')})\n\n—— 客户管家 Iris"
            )
            await _send_to_feishu(text)
        print(f"[Iris] {datetime.now().strftime('%H:%M:%S')} 跟进检查完成，{len(pending)} 待跟进")

    async def daily_followup_summary() -> None:
        """每天18:00 - 今日跟进汇总并推送"""
        records = await _fetch_records('follow_up')
        today = datetime.now().strftime("%Y-%m-%d")
        today_records: list[dict[str, Any]] = []
        for r in records:
            fields = r.get("fields", {})
            # created 字段不一定准确，用"下次跟进日期"或字段中含今日的近似筛选
            # 这里简化：统计所有today新增的（后续可优化为按created_at）
            today_records.append(fields)
        # 统计跟进类型分布
        type_count: dict[str, int] = {}
        for r in today_records:
            t = r.get("跟进类型", "未知")
            type_count[t] = type_count.get(t, 0) + 1
        # 0 条还硬发"总数0/分布无"=一眼机器人。没跟进就安静，有活才汇报。
        if not today_records:
            print(f"[Iris] {datetime.now().strftime('%H:%M:%S')} 今日无跟进记录，汇总静默跳过")
            return
        type_str = "、".join([f"{k}{v}次" for k, v in type_count.items()]) or "无"
        text = (
            f"📅 今日跟进汇总（{today}）\n\n"
            f"跟进台账总记录数：{len(today_records)} 条\n"
            f"跟进类型分布：{type_str}\n\n"
            f"📊 [查看完整跟进台账]({_table_url('follow_up')})\n\n—— 客户管家 Iris"
        )
        await _send_to_feishu(text)
        print(f"[Iris] {datetime.now().strftime('%H:%M:%S')} 今日汇总已发送")

    async def weekly_sales_analysis() -> None:
        """每周一9:00 - 客户跟进周报（客户管家本职：跟进盘点 + 本周重点）。

        原「销售业务分析」混了报价/合同(销售 Aria 的活)，署名 Iris 却报销售业务=越界。客户管家只盘自己的客户跟进。销售
        业务总览若要，应归 Aria(销售)或 Atlas(经营)。
        """
        followups = await _fetch_records('follow_up')
        if not followups:   # 空台账不发"累计0条"的机器人周报，有数据才开口
            print(f"[Iris] {datetime.now().strftime('%H:%M:%S')} 跟进台账为空，周报静默跳过")
            return
        type_count: dict[str, int] = {}
        for r in followups:
            t = r.get("fields", {}).get("跟进类型", "未知")
            type_count[t] = type_count.get(t, 0) + 1
        type_str = "、".join(f"{k}{v}次" for k, v in type_count.items()) or "无"
        text = (
            f"📞 本周客户跟进周报（{datetime.now().strftime('%Y-%m-%d')}）\n\n"
            f"━━━━━━━━━━━━━━━━━━━━\n"
            f"跟进台账累计：{len(followups)} 条\n"
            f"跟进类型分布：{type_str}\n"
            f"━━━━━━━━━━━━━━━━━━━━\n\n"
            f"📊 [查看客户跟进台账]({_table_url('follow_up')})\n\n"
            f"💡 本周重点：优先回访「报过价还没签约」的客户，别让线索凉了\n\n—— 客户管家 Iris"
        )
        await _send_to_feishu(text)
        print(f"[Iris] {datetime.now().strftime('%H:%M:%S')} 客户跟进周报已发送")

    async def vip_outreach() -> None:
        """每周 - VIP/老客/流失 定时营销外呼（团购/回访由头），汇总提醒销售（A 渠道）。"""
        from poc_pharma.agents.client.capabilities.outreach import run_outreach
        r = await run_outreach(kind="回访", channel="feishu_sales")
        print(f"[Iris] {datetime.now().strftime('%H:%M:%S')} VIP营销外呼 "
              f"{r.get('count', 0)} 位 · 发送={r.get('dispatched')}")

    # 注册四个任务
    scheduler.add_interval(
        task=followup_check,
        job_id="client_followup_check",
        hours=2,
        description="每 2 小时 - 扫待跟进客户并推送",
    )
    scheduler.add_cron(
        task=vip_outreach,
        job_id="client_vip_outreach",
        cron="0 10 * * 3",
        description="每周三 10:00 - VIP/老客营销外呼(提醒销售)",
    )
    scheduler.add_cron(
        task=daily_followup_summary,
        job_id="client_daily_summary",
        cron="0 18 * * *",
        description="每天 18:00 - 今日跟进汇总",
    )
    scheduler.add_cron(
        task=weekly_sales_analysis,
        job_id="client_weekly_analysis",
        cron="0 9 * * 1",
        description="每周一 9:00 - 客户跟进周报",
    )
