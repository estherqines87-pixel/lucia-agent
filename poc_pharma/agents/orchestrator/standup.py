"""晨会互聊：4 个助理在互聊群像同事一样过一遍今天的业务。

流程（顺序编排，直发飞书群，不走 webhook → 与 防环正交，零风暴可能）：
1. Atlas （Atlas）查真实数据出晨会快报→ 以 Atlas 身份发群
2. Aria （Aria）读快报，回应今天的销售重点 → 以 Aria 身份发群
3. Iris （Iris）读快报，回应今天的客户跟进重点 → 以 Iris 身份发群
4. Nova （Nova）汇总三位发言，点出今天最重要的 1-2 件事 → 以 Nova 身份发群

边界纪律：晨会只做内部准备——盘点、认领、提醒；任何直接面向客户的发送/承诺动作绝不在晨会里自动执行，必须老板点头。

价格红线：三位 worker 的发言走各自 ask()（末轮 filter_rx_price 已过滤）；Nova 总结
再过一次 filter_rx_price（以三位发言为上下文）。处方药价不可能进群。

群地址：env FEISHU_AGENT_GROUP_CHAT_ID 优先，否则用最近活跃群（colleague 模块
在收到群消息时自动记录到 Redis）。两者都没有 → 打日志跳过，绝不报错。
"""

from __future__ import annotations

import asyncio
import os
from datetime import datetime
from zoneinfo import ZoneInfo

from poc_pharma.feishu.client import FeishuClient
from poc_pharma.feishu.colleague import agent_group_chat_id
from poc_pharma.shared.content_pack import text as content_text
from poc_pharma.shared.rx_filter import filter_rx_price

_TZ = ZoneInfo("Asia/Kuala_Lumpur")

# 各人设的飞书身份（env 变量名）
_IDENTITY_ENVS = {
    "cockpit": ("FEISHU_COCKPIT_APP_ID", "FEISHU_COCKPIT_APP_SECRET"),
    "sales": ("FEISHU_SALES_APP_ID", "FEISHU_SALES_APP_SECRET"),
    "client": ("FEISHU_CLIENT_APP_ID", "FEISHU_CLIENT_APP_SECRET"),
    "orchestrator": ("FEISHU_APP_ID", "FEISHU_APP_SECRET"),
    "concierge": ("FEISHU_CONCIERGE_APP_ID", "FEISHU_CONCIERGE_APP_SECRET"),
}

_PACING_SECONDS = 4.0  # 发言间隔：像同事一个接一个说话


def _session_words(now: datetime) -> tuple[str, str]:
    """按时段给 (问候语, 会议叫法)—— ：下午朋友召集开会，全员还喊「早上好」像演示。

    定时晨会 08:30 照旧「早上好/晨会」；老板任何时段手动召集(hold_standup 复用本流程)
    → 问候和会名跟着钟点走，像真同事。
    """
    h = now.hour
    if h < 12:
        return "早上好", "晨会"
    if h < 18:
        return "下午好", "下午碰头会"
    return "晚上好", "晚间碰头会"


async def _post_as(persona: str, chat_id: str, text: str) -> None:
    """以指定人设的飞书身份往群里发消息（统一走富卡片，和晨报/webhook 一致观感）。"""
    from poc_pharma.feishu.messages import send_rich_card

    id_env, secret_env = _IDENTITY_ENVS[persona]
    fc = FeishuClient(
        app_id=os.getenv(id_env, ""), app_secret=os.getenv(secret_env, ""), mock_mode=False
    )
    await send_rich_card(fc, chat_id, text)


def _get_nova():
    """拿 Nova 实例：优先进程内注册表（uvicorn 进程）；没有则现场构建（docker exec 手动触发用）。"""
    from poc_pharma.shared.agent_registry import get_agent

    nova = get_agent("orchestrator")
    if nova is not None:
        return nova
    from poc_pharma.agents.orchestrator.agent import PharmaOrchestratorAgent
    from poc_pharma.shared.llm_client import AsyncAnthropic
    from poc_pharma.shared.llm_fallback import wrap_with_fallback

    client = wrap_with_fallback(
        AsyncAnthropic(api_key=os.getenv("ANTHROPIC_API_KEY", "sk-mock-for-poc"),
                       timeout=90.0, max_retries=2)
    )
    return PharmaOrchestratorAgent(client)


async def run_morning_standup() -> bool:
    """跑一次晨会互聊。成功（至少发出快报）返回 True；没配群地址等 → False（打日志不抛）。"""
    # 晨会是多 Agent 依次互聊＝单次最贵的后台任务，原来**连开关都没有**——老板在成本面板上看得见它花钱却关不掉。补
    # FF_MORNING_STANDUP（默认开＝行为不变）。
    from poc_pharma.shared import runtime_flags
    if not runtime_flags.is_on("FF_MORNING_STANDUP", default=True):
        print("[晨会] FF_MORNING_STANDUP 已关（老板在成本面板关的），跳过")
        return False
    from poc_pharma.shared import lockdown
    if await lockdown.background_paused("晨会"):   # Argus 紧急锁定：定时往群里发的暂停
        return False
    from poc_pharma.shared.bg_quota import background_allowed
    if not await background_allowed("morning_standup"):
        return False   # 积分低水位，晨会给真业务让配额
    chat_id = await agent_group_chat_id()
    if not chat_id:
        print("[晨会] 未知互聊群地址（env FEISHU_AGENT_GROUP_CHAT_ID 未配且群里还没人发过言），跳过")
        return False
    now = datetime.now(_TZ)
    today = now.strftime("%Y-%m-%d")
    greet, meeting = _session_words(now)   # 下午召集→「下午好/下午碰头会」，不再满屏早上好
    try:
        nova = _get_nova()
    except Exception as exc:
        print(f"[晨会] 构建 agent 失败: {exc!r}")
        return False

    # 1) 先把 Atlas 快报算出来（真实数据：他的 ask 会自己调库存/经营工具）。
    #    刻意先算后开场——开场白发出去了快报却失败会冷场，先备好货再开会。
    try:
        briefing = await nova.workers["atlas"].ask(
            content_text("team_talk.standup_briefing").format(today=today, meeting=meeting)
        )
    except Exception as exc:
        print(f"[晨会] Atlas 快报失败: {exc!r}")
        return False
    if not (briefing or "").strip():
        print("[晨会] Atlas 快报为空，跳过本次晨会")
        return False

    # 0) Nova 开场主持——LLM 现场措辞（真人每天开场说法都不一样）；LLM 失败才落到轮换模板兜底。开场白无业务数据，输出照过价
    #    格红线 filter。
    _openers = (
        f"{greet}，各位～{today}，照例开个 10 分钟短会。 Atlas，先给大家过一遍数据？",
        f"{greet}！{today}的{meeting}开始～今天事不少，Atlas 先来说说最新的盘面 📊",
        f"{greet}各位～先听 Atlas 报个数，然后大家认领接下来的活。",
        f"{greet}！简短{meeting}走起。 Atlas，库存和经营那边最近有什么动静？",
        f"大家{greet}～{today}，会议照旧三件事：看数、认活、拍板。Atlas 先来。",
    )
    opener = ""
    try:
        _resp = await nova.client.messages.create(
            model=nova.model, max_tokens=120,
            system=content_text("team_talk.standup_open_sys"),
            messages=[{"role": "user", "content":
                       content_text("team_talk.standup_open").format(today=today, hhmm=now.strftime('%H:%M'), greet=greet, meeting=meeting)}],
        )
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(_resp, "orchestrator")
        opener = "".join(getattr(b, "text", "") for b in _resp.content
                         if getattr(b, "type", "") == "text").strip()
        if getattr(_resp, "stop_reason", "") == "max_tokens":
            opener = ""   # 被截断的半句开场白不如模板（复查吹毛项）
        opener = filter_rx_price(opener, opener)
    except Exception as exc:
        print(f"[晨会] LLM 开场失败(用兜底模板): {exc!r}")
    try:
        await _post_as("orchestrator", chat_id,
                       opener or _openers[now.timetuple().tm_yday % len(_openers)])
    except Exception as exc:
        print(f"[晨会] Nova 开场失败(继续): {exc!r}")

    await asyncio.sleep(_PACING_SECONDS)
    try:
        await _post_as("cockpit", chat_id, briefing)
    except Exception as exc:
        print(f"[晨会] 发 Atlas 快报失败: {exc!r}")
        return False

    # 1.5) Ann 客服快报（第 5 位同事·飞书 app 未配置则静默跳过——自动点亮式接入）
    if os.getenv("FEISHU_CONCIERGE_APP_ID", "").strip():
        await asyncio.sleep(_PACING_SECONDS)
        try:
            from poc_pharma.shared import internal_auth
            from poc_pharma.shared.http_client import get_client

            resp = await get_client().post(
                os.getenv("CONCIERGE_URL", "http://concierge:8000/ask"),
                json={"message": content_text("team_talk.standup_service").format(today=today, meeting=meeting), "chat_id": "standup"},
                timeout=120.0, headers=await internal_auth.headers(),   # T-09 内部服务令牌
            )
            an_say = str(resp.json().get("reply", ""))
            if an_say.strip():
                # Ann 常提「外部客服线索台账」却给不出可点链接 → 确定性补一条蓝链（不靠 LLM 自己写）
                from poc_pharma.agents.concierge.lead_bridge import lead_board_url
                # 回复里已有 feishu.cn 链接就不重复补；只在缺链接且拿得到 URL 时补（空 URL 不拼空链）。
                if "feishu.cn" not in an_say:
                    _lb_url = lead_board_url()
                    if _lb_url:
                        an_say = an_say.rstrip() + f"\n\n📋 完整记录见飞书[外部客服线索台账]({_lb_url})"
                await _post_as("concierge", chat_id, an_say)
        except Exception as exc:
            print(f"[晨会] Ann 客服快报失败(继续): {exc!r}")

    # 2)/3) Aria、Iris 回应——发言顺序按日轮换（人性化：不每天同一个排队顺序）。注意走 _ask_once 而非 ask：Atlas 快报里常含
    # 「处方药缺货」等词，入口风控是防「用户发起的敏感请求」的，会把这句内部转述误拦成资质核验话术（首跑）。晨会输入=系统生
    # 成的内部快报，非用户请求 → 跳过入口风控合规；价格红线不降级：_ask_once 末轮 filter_rx_price 照走，处方药价仍进不了群。
    async def _say_aria() -> None:
        try:
            aria_say = await nova.workers["aria"]._ask_once(
                content_text("team_talk.standup_say_sales").format(meeting=meeting, briefing=briefing[:800]),
                clarify=False,
            )
            if (aria_say or "").strip():
                await _post_as("sales", chat_id, aria_say)
        except Exception as exc:
            print(f"[晨会] Aria 回应失败(继续): {exc!r}")

    async def _say_iris() -> None:
        try:
            iris_say = await nova.workers["iris"]._ask_once(
                content_text("team_talk.standup_say_client").format(meeting=meeting, briefing=briefing[:800])
            )
            if (iris_say or "").strip():
                await _post_as("client", chat_id, iris_say)
        except Exception as exc:
            print(f"[晨会] Iris 回应失败(继续): {exc!r}")

    _turns = (_say_aria, _say_iris) if now.timetuple().tm_yday % 2 == 0 else (_say_iris, _say_aria)
    for _turn in _turns:
        await asyncio.sleep(_PACING_SECONDS)
        await _turn()

    # 3.5) 干活阶段（晨会不能只发信息必须干活）——表完态当场执行内部备料，产出走各自真实工具（话术入台账/跟进缺口清单），完
    #     成后在群里交付。边界铁律照旧：纯内部准备，绝不联系客户；处方药品类只盘点不备销售料。
    done_reports: list[str] = []

    async def _work_aria() -> None:
        try:
            r = await nova.workers["aria"]._ask_once(
                content_text("team_talk.standup_work_sales").format(meeting=meeting, briefing=briefing[:600]),
                clarify=False,
            )
            if (r or "").strip():
                await _post_as("sales", chat_id, f"✅ 备料完成交付：\n\n{r}")
                done_reports.append(f"Aria:{r[:120]}")
        except Exception as exc:
            print(f"[晨会] Aria 干活失败(继续): {exc!r}")

    async def _work_iris() -> None:
        try:
            r = await nova.workers["iris"]._ask_once(
                content_text("team_talk.standup_work_client").format(meeting=meeting, briefing=briefing[:600])
            )
            if (r or "").strip():
                await _post_as("client", chat_id, f"✅ 整理完成交付：\n\n{r}")
                done_reports.append(f"Iris:{r[:120]}")
        except Exception as exc:
            print(f"[晨会] Iris 干活失败(继续): {exc!r}")

    for _work in (_work_aria, _work_iris):
        await asyncio.sleep(_PACING_SECONDS)
        await _work()

    # 3.6) 项目进度看板：台账里有未完成项目 → Nova 开工前晒一眼；空则静默不发
    try:
        from poc_pharma.feishu.project_board import board_digest

        _digest = await board_digest()
        if _digest:
            await asyncio.sleep(_PACING_SECONDS)
            await _post_as("orchestrator", chat_id, _digest)
    except Exception as exc:
        print(f"[晨会] 项目进度看板失败(继续): {exc!r}")

    # 4) Nova 收口（直接用 LLM 总结，不走派工工具；输出再过一次价格红线过滤）
    await asyncio.sleep(_PACING_SECONDS)
    try:
        context = briefing + "\n" + "\n".join(done_reports)
        _done_text = "\n".join(done_reports) if done_reports else "（今天暂无备料产出）"
        resp = await nova.client.messages.create(
            model=nova.model,
            max_tokens=600,
            system=content_text("team_talk.standup_close_sys"),
            messages=[{
                "role": "user",
                "content": (
                    content_text("team_talk.standup_close").format(today=today, meeting=meeting, briefing=briefing[:600], done=_done_text[:500])
                ),
            }],
        )
        # 收口这次原来漏入账（开场那次有）——同一位同事口径
        from poc_pharma.shared.llm_cache import log_cache_usage
        log_cache_usage(resp, "orchestrator")
        summary = ""
        for block in resp.content:
            if getattr(block, "type", None) == "text":
                summary = str(block.text)
                break
        summary = filter_rx_price(summary, context)
        if summary.strip():
            await _post_as("orchestrator", chat_id, summary)
    except Exception as exc:
        print(f"[晨会] Nova 收口失败(继续): {exc!r}")
    print(f"[晨会] {today} 晨会互聊完成 | chat_id={chat_id}")
    return True
