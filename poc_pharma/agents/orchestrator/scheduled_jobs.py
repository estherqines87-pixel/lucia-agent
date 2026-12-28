"""Nova (orchestrator) 定时任务

Phase 3 - 中控调度自主工作。
"""

from __future__ import annotations

from datetime import datetime

from poc_pharma.shared.redis_bus import AgentMessageBus
from poc_pharma.shared.scheduler_base import AgentScheduler


def register_orchestrator_jobs(
    scheduler: AgentScheduler,
    bus: AgentMessageBus | None,
) -> None:
    """注册 Nova 的定时任务

    业务规则:
    - 每 5 分钟: 健康巡检
    - 每天 23:00: 当日总结
    """

    async def health_patrol() -> None:
        """每 5 分钟 - 健康巡检"""
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"[Nova] {now} 健康巡检")

        if bus:
            await bus.broadcast(
                msg_type="health_patrol_ping",
                payload={
                    "from": "orchestrator",
                    "patrol_at": datetime.now().isoformat(),
                    "check": "alive",
                },
            )

    async def daily_summary() -> None:
        """每天 23:00 - 当日总结"""
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        print(f"[Nova] {now} 当日总结")

        if bus:
            await bus.broadcast(
                msg_type="daily_summary_request",
                payload={
                    "date": datetime.now().strftime("%Y-%m-%d"),
                    "request": "请各 Agent 提交当日工作总结",
                },
            )

    async def morning_standup() -> None:
        """工作日 08:30 - 晨会互聊：4 个助理在互聊群像同事一样过今天的业务。"""
        from poc_pharma.agents.orchestrator.standup import run_morning_standup
        await run_morning_standup()

    async def secretary_report() -> None:
        """每 5 分钟 - 小秘收拢团队完成情况、主动私信老板。FF_SECRETARY_REPORT 默认关 + 没配老板 open_id → 内部直接跳过（零打扰）。
        中央多租户：只汇报中央自家企业（CENTRAL_HOME_ENTERPRISE_ID）那一桶；没配 → 不汇报。"""
        from poc_pharma.shared import tenant
        if await tenant.is_multi_tenant() and tenant.home_eid_sync() is None:
            return
        from poc_pharma.shared.secretary_outbox import report_to_boss
        await report_to_boss()

    async def team_pulse() -> None:
        """每天 15:00 - 日间团队冒泡（不能只有晨会，得像真员工每天沟通）。FF_TEAM_PULSE 默认关；值班同事按日轮换、有话才说、一次
        一条零风暴。"""
        from poc_pharma.agents.orchestrator.team_pulse import run_team_pulse
        await run_team_pulse("pm")

    async def loose_ends_am() -> None:
        """每天 11:00 - 遗漏巡检上午场：有漏才行动，干净则完全静默。"""
        from poc_pharma.agents.orchestrator.loose_ends import run_loose_ends
        await run_loose_ends("am")

    async def loose_ends_pm() -> None:
        """每天 16:30 - 遗漏巡检下午场。"""
        from poc_pharma.agents.orchestrator.loose_ends import run_loose_ends
        await run_loose_ends("pm")

    # 注册任务
    async def flow_patrol() -> None:
        """每天 09:30 - 业务流程巡检（借鉴④）：凭据自动推进 + 卡步点名。零流程/零发现=静默。"""
        try:
            from poc_pharma.shared import tenant
            if await tenant.is_multi_tenant():
                return   # 复核:中央多租户栈不群播(各家客户名会混进一个群·隔离铁律)
            from poc_pharma.shared.flow_engine import scan_and_advance
            r = await scan_and_advance()
            lines = list(r.get("advanced") or [])
            for s in (r.get("stuck") or [])[:5]:
                lines.append(f"⏰「{s['subject']}」{s['flow']}卡在「{s['step']}」{s['idle_days']}天了"
                             f"（对口：{s['role'] or '未定'}）——麻烦跟进一下")
            if not lines:
                return
            # 第12轮红①同批：流程动态含项目/客户信息，同样只发受控群（env→AI 团队群），
            # 不用「最近活跃群」（随发言漂移）。
            from poc_pharma.feishu.messages import FeishuMessages
            from poc_pharma.feishu.project_board import _client
            from poc_pharma.feishu.team_chat import report_chat_id
            chat_id = await report_chat_id()
            if chat_id:
                await FeishuMessages(_client()).send_text(chat_id, "📋 流程动态\n" + "\n".join(lines[:8]))
        except Exception as exc:  # noqa: BLE001 - 巡检失败绝不影响调度器
            print(f"[流程巡检] 失败(忽略): {type(exc).__name__}")

    async def goals_continuation() -> None:
        # 长期目标空闲续跑（FF_GOALS 默认关·积分低水位自动让路·员工忙则跳过本轮）
        from poc_pharma.shared import goals
        n = await goals.run_continuations()
        if n:
            print(f"[goals] 本轮续跑触发 {n} 个长期目标")

    scheduler.add_interval(
        task=goals_continuation,
        job_id="orchestrator_goals_continuation",
        minutes=30,
        description="每 30 分钟 - 长期目标空闲续跑（FF_GOALS 关则空跑）",
    )

    scheduler.add_interval(
        task=health_patrol,
        job_id="orchestrator_health_patrol",
        minutes=5,
        description="每 5 分钟 - 健康巡检广播",
    )

    scheduler.add_cron(
        task=daily_summary,
        job_id="orchestrator_daily_summary",
        cron="0 23 * * *",  # 每天 23:00
        description="每天 23:00 - 当日总结广播",
    )

    scheduler.add_cron(
        task=morning_standup,
        job_id="orchestrator_morning_standup",
        cron="30 8 * * *",  # 每天 08:30（Agent 互聊每天都要有，不只工作日）
        description="每天 08:30 - 晨会互聊（Atlas 快报→Aria/Iris 回应→Nova 拍板）",
    )

    scheduler.add_interval(
        task=secretary_report,
        job_id="secretary_report_to_boss",
        minutes=5,
        description="每 5 分钟 - 小秘收拢团队完成情况主动汇报老板（FF_SECRETARY_REPORT 关则空跑）",
    )

    scheduler.add_cron(
        task=team_pulse,
        job_id="orchestrator_team_pulse",
        cron="0 15 * * *",  # 每天 15:00 - 日间冒泡（FF_TEAM_PULSE 关则空跑；没话说静默）
        description="每天 15:00 - 日间团队冒泡（值班同事按日轮换·真数据·有话才说）",
    )

    scheduler.add_cron(
        task=loose_ends_am,
        job_id="orchestrator_loose_ends_am",
        cron="0 11 * * *",  # 每天 11:00 - 遗漏巡检（FF_LOOSE_ENDS 关则空跑；干净静默）
        description="每天 11:00 - 遗漏巡检（超期跟进/项目卡点·有漏才行动）",
    )

    scheduler.add_cron(
        task=loose_ends_pm,
        job_id="orchestrator_loose_ends_pm",
        cron="30 16 * * *",  # 每天 16:30 - 遗漏巡检下午场
        description="每天 16:30 - 遗漏巡检下午场（收尾前最后一遍查漏）",
    )

    scheduler.add_cron(
        task=flow_patrol,
        job_id="orchestrator_flow_patrol",
        cron="30 9 * * *",  # 每天 09:30 - 业务流程巡检（凭据自动推进·卡步点名·零发现静默）
        description="每天 09:30 - 业务流程巡检（借鉴④ SOP·台账凭据推进不听自述）",
    )

    # ── 全系统时间戳 组：有时间戳但没人盯的三处·stall_watch 统一巡检 ──
    # 三条都是 fail-soft：模块内整体吞错；这里再兜一层，绝不让调度器因提醒失败掉任务。
    async def ts_b_approval_remind() -> None:
        """每小时 - 待审批单挂超过一天没批 → 按企业汇总催老板一次（写 reminded_at 防重复）。"""
        try:
            from poc_pharma.shared.stall_watch import remind_pending_approvals
            await remind_pending_approvals()
        except Exception as exc:  # noqa: BLE001
            print(f"[审批超时提醒] 失败(忽略): {type(exc).__name__}")
        try:   # 组织架构：按上级走的单——24 小时催当前这一级、满 step_timeout_h 自动上送一级
            from poc_pharma.shared import approval_chain
            await approval_chain.sweep()
        except Exception as exc:  # noqa: BLE001
            print(f"[逐级审批催办] 失败(忽略): {type(exc).__name__}")
        try:   # 组织架构：到期的代批标收回并通知双方、到点的临时破例落「到期」留痕、不成立的下发当场收回（兜底）
            from poc_pharma.shared import delegation, org_grants, temp_exceptions
            await delegation.sweep()
            await temp_exceptions.sweep()
            await org_grants.reconcile_all()
        except Exception as exc:  # noqa: BLE001
            print(f"[代批 / 临时破例巡检] 失败(忽略): {type(exc).__name__}")

    async def ts_b_goal_stall() -> None:
        """每天 10:00 - 长期目标 7 天没进展 → 提醒老板一次（写 stall_notified_at）。"""
        try:
            from poc_pharma.shared.stall_watch import check_goal_stalls
            await check_goal_stalls()
        except Exception as exc:  # noqa: BLE001
            print(f"[目标停滞提醒] 失败(忽略): {type(exc).__name__}")

    async def ts_b_flow_stall() -> None:
        """每天 10:05 - 客户流程 14 天没动 → 提醒老板一次（写 stall_notified_at）。"""
        try:
            from poc_pharma.shared.stall_watch import check_flow_stalls
            await check_flow_stalls()
        except Exception as exc:  # noqa: BLE001
            print(f"[流程停滞提醒] 失败(忽略): {type(exc).__name__}")

    scheduler.add_interval(
        task=ts_b_approval_remind,
        job_id="ts_b_approval_remind",
        hours=1,
        description="每小时 - 待审批单超时提醒（挂超 APPROVAL_REMIND_HOURS=24h·只催一次·48h 后再催）",
    )

    scheduler.add_cron(
        task=ts_b_goal_stall,
        job_id="ts_b_goal_stall",
        cron="0 10 * * *",  # 每天 10:00 - 长期目标停滞（GOALS_STALL_DAYS=7·零发现静默）
        description="每天 10:00 - 长期目标停滞提醒（7 天没进展通知老板一次）",
    )

    scheduler.add_cron(
        task=ts_b_flow_stall,
        job_id="ts_b_flow_stall",
        cron="5 10 * * *",  # 每天 10:05 - 客户流程停滞（FLOW_STALL_DAYS=14·零发现静默）
        description="每天 10:05 - 客户流程停滞提醒（14 天没动通知老板一次）",
    )

    # ── 全系统时间戳 组：闲置账号提醒（account_watch 模块内整体 fail-soft·这里再兜一层）──
    async def ts_a_account_idle_scan() -> None:
        """每天 10:10 - 员工账号 ACCOUNT_IDLE_DAYS=90 天没登录 → 按企业通知老板一次（30 天内不重复）。"""
        try:
            from poc_pharma.shared.account_watch import scan_idle_accounts
            r = await scan_idle_accounts()
            if r.get("notified"):
                print(f"[闲置账号] 已提醒 {r['notified']} 个账号（{r.get('enterprises')} 家企业）")
        except Exception as exc:  # noqa: BLE001
            print(f"[闲置账号提醒] 失败(忽略): {type(exc).__name__}")

    scheduler.add_cron(
        task=ts_a_account_idle_scan,
        job_id="ts_a_account_idle_scan",
        cron="10 10 * * *",  # 每天 10:10 - 闲置账号（ACCOUNT_IDLE_DAYS=0 关·零发现静默）
        description="每天 10:10 - 闲置员工账号提醒（90 天没登录通知老板一次·30 天内不重复）",
    )

    # ── 全系统时间戳 组：密钥年龄提醒（只看 *_SET_AT 日期·绝不碰密钥值）──
    async def ts_d_secret_age() -> None:
        """每天 09:20 - 钥匙用超过 SECRET_ROTATE_DAYS（默认 365）天 → 提醒厂商换一把（30 天内不重复）。"""
        try:
            from poc_pharma.shared.secret_age import check_and_notify
            await check_and_notify()
        except Exception as exc:  # noqa: BLE001
            print(f"[密钥年龄提醒] 失败(忽略): {type(exc).__name__}")

    scheduler.add_cron(
        task=ts_d_secret_age,
        job_id="ts_d_secret_age",
        cron="20 9 * * *",  # 每天 09:20 - 没配 *_SET_AT 的钥匙=未知不提醒；零超期静默
        description="每天 09:20 - 密钥年龄提醒（超过 SECRET_ROTATE_DAYS 天提醒厂商换钥匙·30 天内不重复）",
    )

    # ── 价格补充 组：价格日历提醒 + 每周价格体检（模块内整体 fail-soft·这里再兜一层）──
    async def pb_price_calendar() -> None:
        """每天 09:00 - 明天结束的活动 / 明天生效的新正常价 → 按企业提醒老板一次（写 reminded_at）。"""
        try:
            from poc_pharma.shared.price_watch import remind_price_calendar
            await remind_price_calendar()
        except Exception as exc:  # noqa: BLE001
            print(f"[价格日历提醒] 失败(忽略): {type(exc).__name__}")

    async def pb_price_health() -> None:
        """每周一 09:30 - 价格体检（无有效价/零售低于批发/会员高于批发/一年没改/活动过期无兜底）→ 汇总老板。"""
        try:
            from poc_pharma.shared.price_health import weekly_check
            await weekly_check()
        except Exception as exc:  # noqa: BLE001
            print(f"[价格体检] 失败(忽略): {type(exc).__name__}")

    scheduler.add_cron(
        task=pb_price_calendar,
        job_id="pb_price_calendar",
        cron="0 9 * * *",  # 每天 09:00 - 明天要变的价先说一声（零发现静默·受管制品类不出数字）
        description="每天 09:00 - 价格日历提醒（明天结束的活动/明天生效的新价·每条只提醒一次）",
    )

    scheduler.add_cron(
        task=pb_price_health,
        job_id="pb_price_health",
        cron="30 9 * * 1",  # 每周一 09:30 - 价格健康体检（PRICE_STALE_DAYS=365·零发现静默）
        description="每周一 09:30 - 价格健康体检（最多点名 8 个品·受管制品类只计数）",
    )


