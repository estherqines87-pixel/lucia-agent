"""Nova 编排工具运行器（A-6，C 模式核心）。

Nova 不直接干活，而是把任务"转接"给三个 worker：
  route_to_aria   → 销售（报价/查价/话术/合同/PPT 等）
  route_to_iris   → 客户运营（跟进/线索/客户分析）
  route_to_atlas  → 经营（库存/经营建议/报表）
执行时调用对应 worker 的 ask()。
"""
from __future__ import annotations

from typing import Any

ROUTE_TOOLS: list[dict[str, Any]] = [
    {
        "name": "route_to_aria",
        "description": "把任务交给销售助理 Aria。涉及 报价/查产品/查价/话术/组合方案/合同/PPT/产品图/批量文案/价目表/短视频/剪视频（改镜头、字幕、速度、画幅、帧率，出预览和终版）/提交对外发布审批/这一单（这张报价单）再让价·再打折·特批折扣（Aria 带折扣重新出报价单，要不要审批由系统判） 时调用。task 必须自包含（品名保留用户原话，带上数量/客户等上下文），Aria 只看 task 开工。不要用于：客户跟进/线索记录（route_to_iris）、经营数据/库存/调研（route_to_atlas）。互不依赖的几件事可以在同一轮同时调用多个转派工具（会同时办）；后一件要用前一件的结果时，先派前一件，拿到回执后再派下一件，并把前一件的结果写进下一件的 task。",
        "input_schema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "要交给 Aria 的完整任务描述（自包含：品名用用户原话，带数量/客户等上下文）"},
            },
            "required": ["task"],
        },
    },
    {
        "name": "route_to_iris",
        "description": "把任务交给客户管家 Iris。涉及 客户跟进/发跟进邮件/记录线索/客户档案画像/客户分布分析/改价·活动价·协议价·上下架·协议续签（长期价格·老板直办、其他人落审批） 时调用。task 必须自包含（客户名/ID 用用户原话）。不要用于：查价/报价/合同、这一单（这张报价单）再让价或特批折扣（route_to_aria）、经营报表/库存（route_to_atlas）。互不依赖的几件事可以在同一轮同时调用多个转派工具（会同时办）；后一件要用前一件的结果时，先派前一件，拿到回执后再派下一件，并把前一件的结果写进下一件的 task。",
        "input_schema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "要交给 Iris 的完整任务描述"},
            },
            "required": ["task"],
        },
    },
    {
        "name": "route_to_atlas",
        "description": "把任务交给经营驾驶舱 Atlas。涉及 库存分析/经营建议/经营报表/财务月结对账/市场调研/竞品动态/机会池/在公司文件服务器或云存储里找文件、看文件（只读·只有老板和经理能用）/需要写程序算的统计·透视对账·预测销量·客户分群与流失·异常检测·财务测算·画图表·读 CAD 图纸（DWG·DXF）计数、面积与标注图（只在网页和桌面端对话里） 时调用。task 必须自包含。不要用于：单个客户的跟进与画像（route_to_iris）、给客户的报价与物料（route_to_aria）。互不依赖的几件事可以在同一轮同时调用多个转派工具（会同时办）；后一件要用前一件的结果时，先派前一件，拿到回执后再派下一件，并把前一件的结果写进下一件的 task。",
        "input_schema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "要交给 Atlas 的完整任务描述"},
            },
            "required": ["task"],
        },
    },
    {
        "name": "route_to_concierge",
        "description": (
            "把问题交给对外 AI 客服 Ann 的对内同事面。仅当老板问「客服那边有什么线索/外部客户咨询情况」、"
            "点名让 Ann 汇报或要客服接待动态时调用——Ann 会先查真实客服简报（会话量/消息量/最近外部线索）"
            "再答，你如实转禀，不替 Ann 编。task 必须自包含。不要用于：替外部客户直接答复（Ann 网页面自己接）、"
            "客户跟进与画像（route_to_iris）、报价物料（route_to_aria）、经营报表库存（route_to_atlas）。"
            "本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "要问/交给 Ann 的完整内容"},
            },
            "required": ["task"],
        },
    },
]


# 工具名 → worker 字典里的键
ROUTE_MAP = {
    "route_to_aria": "aria",
    "route_to_iris": "iris",
    "route_to_atlas": "atlas",
    "route_to_concierge": "concierge",
}

# ── 项目进度台账工具：Nova 专管，登记/更新自动落台账，状态跳变自动群提醒 ──
PROJECT_TOOLS: list[dict[str, Any]] = [
    {
        "name": "update_project_progress",
        "description": (
            "登记或更新「项目进度台账」里的企业项目——你自己办，不派工。仅当老板/同事明确说"
            "「立项/某项目做完了/卡住了/更新进度」时调用。project 是唯一键，同名即更新。"
            "status 不传=维持原状；变为已完成或紧急/阻塞时代码自动在同事群提醒。"
            "progress 解析得出百分比才写进度条，否则并进最新动态；note 截 200 字。"
            "不要用于：按步骤走的业务流程（start_flow/advance_flow）、客户线索（route_to_iris）。"
            "本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "项目名（台账唯一键，同名即更新）"},
                "status": {
                    "type": "string",
                    "enum": ["进行中", "已完成", "紧急", "阻塞", "暂停"],
                    "description": "项目状态（不传=维持原状；新项目默认进行中）",
                },
                "owner": {"type": "string", "description": "负责人（员工姓名或 Aria/Iris/Atlas/Ann）"},
                "progress": {"type": "string", "description": "进度描述，如「60%」「3/5 家门店已铺货」"},
                "note": {"type": "string", "description": "一句话最新动态（发生了什么）"},
            },
            "required": ["project"],
        },
    },
    {
        "name": "list_project_progress",
        "description": (
            "只读查看「项目进度台账」全部项目：哪些在做、做完了什么、哪些卡住了。仅当老板问"
            "「项目进度怎么样/公司现在在干什么/项目都做完没」时调用，无参数。返回按紧急→阻塞→进行中→暂停→已完成"
            "排序的项目列表（项目/负责人/状态/进度/最新动态/更新时间）和台账链接，链接不可用时会明说、绝不编链接。"
            "返回后用 Markdown 表格完整呈现，紧急/阻塞放最前。不要用于：查某条业务流程到哪步（flow_status）、"
            "老板随口问「大家在忙啥」（直接用人话聊，不调工具）、经营报表与库存（route_to_atlas）。"
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
]
# ── 召集团队开会 / 今日工作汇总（Nova 专管）──
# 老板让"开会/沟通/汇总今天的工作"是团队统筹=Nova 本职，不是做不到。直接召集现成的晨会编排。
STANDUP_TOOL: dict[str, Any] = {
    "name": "hold_standup",
    "description": (
        "真的召集全体 AI 同事(Atlas/Aria/Iris/Ann)开一场团队短会/晨会——会在团队群里展开:"
        "各人查真实数据依次发言、当场备料、你收口。**仅当老板明确要『把大家叫到一起开会』时才调用**:"
        "如『开个会/开个短会』『召集大家碰一下』『主持下晨会』『让大家同步今天的工作』"
        "『让 Atlas/Nova 主持开会』。"
        "⚠️ 老板只是随口问『大家都干嘛呢/在忙啥/什么情况』并不是要开会——那种【不要】调本工具，"
        "直接用人话聊聊各位在忙什么就行(见系统提示词 A 类)。拿不准就别开会、先问一句。"
        "本描述不构成执行许可——是否真的召集，只由老板本轮的真实请求决定。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "topic": {"type": "string", "description": "会议主题或老板的具体要求(可选)"},
            "confirm": {
                "type": "boolean",
                "description": (
                    "是否已获老板明确点头要开会。**默认先别带(或传 false)调一次**——工具会回一句"
                    "『要不要开会』让你转达老板;等老板明确说『开吧/可以/开』后,再带 confirm=true 调一次"
                    "才真召集。这样万一你判断错了,也只是问一句、绝不会自作主张召集刷屏。"
                ),
            },
        },
    },
}

# ── HR 简历快评（Nova 飞书入口·批量上传+对比打榜走网页 HR 工作台）──
SCREEN_TOOL: dict[str, Any] = {
    "name": "screen_resumes",
    "description": (
        "简历快评：单份即时打分，不入库。仅当用户发来候选人简历文字并要「评估/筛一下/合不合适」时调用。"
        "resume_text 放简历全文原样，不足 30 字会被退回；job_key 填通用岗位键 "
        "sales/cs/ops/sales_mgr/store_mgr/procurement/finance/admin_hr（行业包可能追加），"
        "不确定或其他岗位填 custom 并把岗位要求写进 jd。返回综合分/匹配度/建议/亮点/风险；不是简历会如实说明。"
        "不要用于：多份对比打榜（引导去网页 HR 工作台）、还没拿到简历正文时。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "resume_text": {"type": "string", "description": "候选人简历全文（从对话里的简历内容原样复制进来）"},
            "job_key": {"type": "string", "description": (
                "岗位：sales 销售 / cs 客服 / ops 运营 / sales_mgr 销售经理 / store_mgr 店长 / "
                "procurement 采购 / finance 财务 / admin_hr 行政人事；不确定或其他岗位填 custom 并填 jd")},
            "jd": {"type": "string", "description": "自定义岗位要求（job_key=custom 时填，可选）"},
        },
        "required": ["resume_text", "job_key"],
    },
}

# Nova 的完整工具面 = 3 个派工转接 + 2 个项目进度 + 召集开会 + HR 简历快评

# ── 业务流程管家工具（借鉴④·SOP 引擎 P1）：Nova 专管 ──
FLOW_TOOLS: list[dict[str, Any]] = [
    {
        "name": "start_flow",
        "description": (
            "启动自动盯进度的业务流程。仅当老板明确说「启动 XX 开发流程/进交付/立调研」时调用。"
            "template 只有三个：new_customer（新客户开发·默认·画像/协议/首单靠台账自动推进）、"
            "project_delivery（项目交付协同）、market_research（市场调研），后两者人工确认。"
            "不要用于：单个项目登记（update_project_progress）、查或推进流程（flow_status/advance_flow）。"
            "本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
        ),
        "input_schema": {"type": "object", "properties": {
            "customer": {"type": "string", "description": "客户名（流程主体）"},
            "template": {"type": "string", "description": "流程模板，默认 new_customer（新客户开发）"},
        }, "required": ["customer"]},
    },
    {
        "name": "flow_status",
        "description": (
            "只读查业务流程进度。仅当老板问「XX 客户的流程到哪步了/现在有哪些流程在跑」时调用。"
            "customer 给了=查该主体的流程（含已完成，最新在前）；不给=列本企业最近更新的流程，最多 20 条。"
            "返回每条的模板名/主体/状态（running/done/cancelled）/进度 x/y/当前步骤/更新时间，没有流程会明说。"
            "不要用于：项目进度台账里的单个项目（list_project_progress）、启动或推进流程（start_flow/advance_flow）、"
            "经营数据（route_to_atlas）。"
        ),
        "input_schema": {"type": "object", "properties": {
            "customer": {"type": "string", "description": "客户名（可空=列最近的流程）"}}},
    },
    {
        "name": "advance_flow",
        "description": (
            "人工确认推进某主体的流程一步（拜访/报价这类无台账凭据的步），全程留痕。"
            "仅当老板/同事明确说「XX 那步做完了，推进」并给依据时调用；note 写清谁确认、做了什么（存 200 字），"
            "只能是老板/同事的真实陈述，不能拿推测充数。只推当前一步；没有进行中的流程会返回 error。"
            "能自动核到凭据的步（画像/协议/首单）不用调。不要用于：启动或查流程（start_flow/flow_status）、"
            "项目登记（update_project_progress）。本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
        ),
        "input_schema": {"type": "object", "properties": {
            "customer": {"type": "string", "description": "客户名"},
            "note": {"type": "string", "description": "完成依据（如：已上门拜访，对接人王主任）"},
        }, "required": ["customer", "note"]},
    },
]

# 复核:此名单是 agent.py 分发的「非转接工具」总入口——漏一个=该工具在真实链路彻底不可达
PROJECT_TOOL_NAMES = ({t["name"] for t in PROJECT_TOOLS} | {t["name"] for t in FLOW_TOOLS}
                      | {"hold_standup", "screen_resumes", "web_lookup", "lucia_query", "lucia_action",
                         "search_past_chats", "recent_chats", "bizview_lookup"})

# 联网查公开信息（天气/新闻/汇率…·shared/web_lookup）：查看/操作 Lucia 系统（认人·权限·分档全在 main·sys_actions_api）：
# 查以前的对话（照 Claude 的 conversation_search / recent_chats·认人与范围全在 main） C1：查业务全景（认人、可见范围、
# 价格红线全在 main·bizview_api）
from poc_pharma.shared.bizview_tool import BIZVIEW_LOOKUP_SCHEMA  # noqa: E402
from poc_pharma.shared.past_chats_tool import (  # noqa: E402
    RECENT_CHATS_SCHEMA,
    SEARCH_PAST_CHATS_SCHEMA,
)
from poc_pharma.shared.sys_action_tool import LUCIA_ACTION_SCHEMA, LUCIA_QUERY_SCHEMA  # noqa: E402
from poc_pharma.shared.web_lookup import WEB_LOOKUP_SCHEMA  # noqa: E402

NOVA_TOOLS: list[dict[str, Any]] = (ROUTE_TOOLS + PROJECT_TOOLS + FLOW_TOOLS
                                    + [STANDUP_TOOL, SCREEN_TOOL, WEB_LOOKUP_SCHEMA,
                                       LUCIA_QUERY_SCHEMA, LUCIA_ACTION_SCHEMA,
                                       SEARCH_PAST_CHATS_SCHEMA, RECENT_CHATS_SCHEMA, BIZVIEW_LOOKUP_SCHEMA])

_standup_tasks: set[Any] = set()  # fire-and-forget 引用防 GC


async def _run_standup(topic: str = "") -> dict[str, Any]:
    """老板召集开会：在团队群里真实开一次晨会(复用 run_morning_standup)。后台跑、立即回话。"""
    from poc_pharma.feishu.colleague import agent_group_chat_id

    chat_id = await agent_group_chat_id()
    if not chat_id:
        return {"reply": (
            "我想召集大家在团队群里碰个会，但现在还没找到团队群——需要先把几位同事拉进同一个飞书群"
            "(群里有人发过言，或配好团队群)。要不你直接在这儿说今天的重点，我先帮你汇总、记进台账？\n\n"
            "—— 中控调度 Nova"
        )}
    import asyncio

    from poc_pharma.agents.orchestrator.standup import run_morning_standup
    task = asyncio.get_running_loop().create_task(run_morning_standup())
    _standup_tasks.add(task)
    task.add_done_callback(_standup_tasks.discard)
    extra = f"（主题：{topic.strip()}）" if topic.strip() else ""
    return {"reply": (
        f"收到老板，我这就召集大家在团队群里开个短会{extra}——Atlas 先过今天的数据盘面，"
        "Aria、Iris 认领并当场备料，我最后收口汇总。几十秒就好，去团队群里看 📋\n\n"
        "—— 中控调度 Nova"
    )}


async def _run_resume_quickscreen(tool_input: dict[str, Any]) -> dict[str, Any]:
    """飞书简历快评：单份即时评分（不入库；批量上传 + 对比打榜走网页 HR 工作台）。价格红线正交。"""
    from poc_pharma.shared import job_templates, resume_screener

    rt = str(tool_input.get("resume_text", "")).strip()
    if len(rt) < 30:
        return {"reply": "没看到完整简历内容——把候选人简历（PDF/Word/图片或文字）发我，再说要评估哪个岗位就行。"}
    job = job_templates.get_job(str(tool_input.get("job_key", "custom")), str(tool_input.get("jd", "")))
    res = await resume_screener.score_resume(rt, job)
    if res.get("status") != "done":
        return {"reply": f"这份简历我没评估成功（{res.get('error_note', '解析失败')}），换一份或转成文字再发我。"}
    hl = "\n".join(f"  ✅ {h}" for h in res.get("highlights", [])[:3]) or "  —"
    rk = "\n".join(f"  ⚠️ {r}" for r in res.get("risks", [])[:3]) or "  （无明显风险）"
    reply = (
        f"📋 简历快评 · {job.get('title', '岗位')}\n"
        f"候选人：{res.get('name') or '（未填姓名）'}\n"
        f"综合匹配：{res.get('score')} 分 · {res.get('match_level')}匹配 · {res.get('recommendation')}\n"
        f"亮点：\n{hl}\n风险/疑点：\n{rk}\n"
        f"💡 {res.get('reason', '')}\n\n"
        f"（要一次筛多份 + 候选人对比打榜，用网页 HR 工作台更顺手）"
    )
    return {"reply": reply}


async def run_project_tool(tool_name: str, tool_input: dict[str, Any]) -> dict[str, Any]:
    """执行项目进度工具 / 召集开会（不可用 → 返回错误说明，绝不抛崩对话）。

    外层薄包装只做匿名统计「执行结果」信号（质量+延迟·FF_DATA_FLYWHEEL 关→no-op）；业务在 _run_project_tool_inner（分
    支多·各自返回 {error}，包装层统一判质量）。
    """
    import time as _time

    from poc_pharma.shared import progress, signals
    _t0 = _time.monotonic()
    progress.tool_begin("orchestrator", tool_name)   # 对话进度：开始用这项能力（完成/失败在 signals.record_tool_result·没人订阅=零开销）
    result = await _run_project_tool_inner(tool_name, tool_input)
    signals.record_tool_result("orchestrator", tool_name, result,
                               latency_ms=int((_time.monotonic() - _t0) * 1000))
    return result


async def _run_project_tool_inner(tool_name: str, tool_input: dict[str, Any]) -> dict[str, Any]:
    from poc_pharma.feishu import project_board
    from poc_pharma.shared import rbac

    denied = rbac.guard(tool_name)  # RBAC：改项目进度需 manager+，查看(list)default 即可
    if denied is not None:
        return denied
    from poc_pharma.shared import tool_risk
    denied = tool_risk.guard(tool_name)  # 借鉴③ 动作风险闸(高危只许管理者·FF_TOOL_RISK 默认关)
    if denied is not None:
        return denied
    from poc_pharma.shared.employee_monitor import record_activity
    record_activity(tool_name)  # 正向活跃度(FF_ACTIVITY_LOG 默认关→no-op)

    if tool_name == "hold_standup":  # 召集开会 → 先问一句、老板点头(confirm)才真开(防自作主张刷屏)
        if not tool_input.get("confirm"):
            return {"reply": (
                "要我现在把大家召集到团队群里开个短会吗？"
                "（Atlas 过今天的数据、AriaIris 认领备料、我收口，几十秒就完）"
                "——你说一声「开吧」我就召集。"
            )}
        try:
            return await _run_standup(tool_input.get("topic", "") or "")
        except Exception as exc:  # noqa: BLE001
            return {"error": f"召集开会暂时没成功，请稍后再试: {exc}"}

    if tool_name == "web_lookup":  # 联网查公开信息（搜索词护栏/注入防护/价格红线清洗都在模块里）
        from poc_pharma.shared.web_lookup import web_lookup
        return await web_lookup(**tool_input)

    if tool_name in ("lucia_query", "lucia_action"):  # 对话里控制系统（main 认人/判权/分档）
        from poc_pharma.shared import sys_action_tool as _sat
        return await (_sat.lucia_query if tool_name == "lucia_query" else _sat.lucia_action)(**tool_input)

    if tool_name in ("search_past_chats", "recent_chats"):  # 查以前的对话（main 认人·只查会话本人）
        from poc_pharma.shared import past_chats_tool as _pct
        return await (_pct.search_past_chats if tool_name == "search_past_chats" else _pct.recent_chats)(**tool_input)

    if tool_name == "bizview_lookup":  # 查业务全景（main 认人·按角色过滤·价格红线）
        from poc_pharma.shared.bizview_tool import bizview_lookup
        return await bizview_lookup(**tool_input)

    if tool_name == "screen_resumes":  # HR 简历快评（飞书单份即时；批量打榜走网页）
        try:
            return await _run_resume_quickscreen(tool_input)
        except Exception as exc:  # noqa: BLE001
            return {"error": f"简历快评暂时不可用，请稍后再试: {exc}"}

    try:
        if tool_name in ("start_flow", "flow_status", "advance_flow"):
            from poc_pharma.shared import flow_engine, tenant
            from poc_pharma.shared.operator_context import get_operator
            _op = get_operator() or ""
            from poc_pharma.shared.kb_tool import current_chat_id as _ccid
            _cid = ""
            try:
                _cid = _ccid.get() or ""
            except Exception:  # noqa: BLE001
                pass
            _eid = await tenant.current_eid(chat_id=_cid or None, operator=_op or None)
            if tool_name == "start_flow":
                return await flow_engine.create_flow(
                    tool_input.get("template") or "new_customer",
                    tool_input.get("customer", ""), _op, eid=_eid)
            if tool_name == "flow_status":
                rows = await flow_engine.flow_status(tool_input.get("customer", ""), eid=_eid)
                return {"flows": rows, "count": len(rows)} if rows else \
                    {"reply": "目前没有进行中的业务流程", "flows": [], "count": 0}
            return await flow_engine.manual_advance(
                tool_input.get("customer", ""), tool_input.get("note", ""), _op, eid=_eid)
    except Exception as exc:  # noqa: BLE001
        return {"error": f"流程操作暂时不可用: {exc}"}

    try:
        if tool_name == "update_project_progress":
            return await project_board.upsert_project(
                tool_input.get("project", ""),
                status=tool_input.get("status"),
                owner=tool_input.get("owner"),
                progress=tool_input.get("progress"),
                note=tool_input.get("note"),
            )
        if tool_name == "list_project_progress":
            from poc_pharma.feishu import workspace as _ws
            if not _ws.links_allowed():   # 中央多租户·托管企业：台账是中央自家的
                return {"reply": project_board.HOSTED_NOTE, "projects": [], "count": 0}
            items = await project_board.list_board()
            if not items:
                return {"reply": "项目进度台账目前是空的（还没有登记任何项目）",
                        "projects": [], "count": 0}
            _burl = project_board.board_url()
            return {"reply": "", "projects": items, "count": len(items),
                    "board_url": _burl or "台账链接暂不可用（未接飞书），回复中不要编造链接"}
    except Exception as exc:
        return {"error": f"项目进度台账暂时不可用，请稍后再试: {exc}"}
    return {"error": f"未知项目工具: {tool_name}"}


def _hub_delegated() -> Any:
    """对话中枢会话里转派：被派的同事眼前没有对话上文 → 缺文件内容向 Nova 要，不叫用户重传（shared/hub_transcript）。"""
    try:
        from poc_pharma.shared.hub_transcript import delegated
        return delegated()
    except Exception:  # noqa: BLE001 - 换不了块就照原样派工
        import contextlib
        return contextlib.nullcontext()


async def run_route(
    tool_name: str,
    tool_input: dict[str, Any],
    workers: dict[str, Any],
    content_blocks: list[dict[str, Any]] | None = None,
    chat_id: str | None = None,
    approval_cleared: bool = False,
    user_message: str | None = None,
) -> dict[str, Any]:
    """执行一个转接：把 task 交给对应 worker 的 ask()。

    Args:
        tool_name: route_to_aria / route_to_iris / route_to_atlas
        tool_input: {"task": "要派的任务"}
        workers: {"aria": Aria 实例, "iris": ..., "atlas": ...}content_blocks: 用户发的原始多模态内容（图片/PDF/视频帧）。
        有则连同 task 一起给专员，让专员也亲眼看到原图/原件（不只看 Nova 改写的文字）。价格红线不变：task 仍过
        risk_check。chat_id: 会话 id：对话前情（FF_HANDOFF_CONTEXT·默认开）从这里取，放进转派材料。approval_cleared:
        Nova 入口已替老板批过的这句 task 核销放行。True → 派工期间在进程内标记这句原话已放行，专员入口的同一道风控不再
        把它拦回去建第二张单；False（默认·绝大多数派工）→ 零变化，专员照常自己判。user_message: Nova 这一轮收到的整条
        消息（含附件读取内容与诚实提示·转派交代完整）。

    给对内专员的内容块= 原生块（照旧）+ 一个「转派材料」文字块（本轮原话与附件读取内容 + 对话前情·
    shared/handoff_context）+ task 文字块。材料**只在内容块里**、不拼进 task 字符串：专员入口的风控 / Jev 只判 task，
    dispatch_clearance 的「整段包含」核销也只认 task——材料里的敏感词既不触发二次风控、也蹭不到放行。专员有块时用块喂模
    型（Aria clarify=False 那条也一样）。Ann 走 ask_internal（只收 task）照旧不带材料。原生块与材料都没有 → 不传块（专
    员走纯文字，行为不变）。
    """
    key = ROUTE_MAP.get(tool_name)
    if key is None:
        return {"ok": False, "error": f"未知转接工具: {tool_name}",
                "next_step": "检查工具名后重派，或换一位对口同事；绝不虚构结果"}
    worker = workers.get(key)
    if worker is None:
        return {"ok": False, "worker": key, "error": f"worker 未就位: {key}",
                "next_step": "该同事暂不可用；若这件事必须办，换一位对口同事或如实告知老板稍后再试"}
    task = tool_input.get("task", "")
    core_task = str(task or "")   # Nova 核销放行的就是这句原话（加框前）——专员入口按「整段包含」认
    material = ""
    # 转派材料（fail-open）：只给对内专员；Ann（对外/内部转达）保持干净输入
    if key != "concierge":
        from poc_pharma.shared.handoff_context import context_pack, material_text
        material = material_text(user_message, await context_pack(chat_id))
        # 协作契约 P2（🅲#7·worker 自述）：没办完的部分/风险必须显式自述——原来回执只有
        # ok/reply，「大体办了但有尾巴」会被当全成，Nova 汇总时尾巴静默蒸发。
        task = core_task + ("\n\n【回执要求】若这件事有没办完的部分、或有需要老板注意的风险，"
                            "请在回复最后单独起一行、以「【未完成/风险】」开头写明；全部办妥就不写这一行。")
    # 专员看到 [原图/原件（有就带）+ 转派材料（有就带）+ Nova 派的 task 文字]；两样都没有 → None(走纯文字，行为不变)。
    blocks: list[dict[str, Any]] | None = None
    if content_blocks or material:
        blocks = list(content_blocks or [])
        if material:
            blocks.append({"type": "text", "text": material})
        blocks.append({"type": "text", "text": task})
    # 澄清(命中多品类→反问)已在 Nova 入口按【用户原话】判定；这里给 Aria 的 task 是被 Nova LLM
    # 改写过的词，不能再据此重判（否则"维生素C"被改写成"维C"会误反问）。故走全链路时关掉 Aria 自带澄清。
    # Iris/Atlas 的 ask() 无 clarify 参数，保持原调用。
    # （借鉴·交付回执 schema）：转派失败原来裸冒异常到编排循环＝整轮崩；现改结构化失败回执，且自带下一步建议（附带项），由
    # Nova 决定重派/换人/如实上报。Nova 已为这句话核销审批 → 派工期间进程内标记放行（with 块结束即清·不泄到下一次派工）；未
    # 核销（默认）→ 传空串=不标记，专员入口行为逐字节不变。
    from poc_pharma.shared import progress
    from poc_pharma.shared.approval_gate import dispatch_clearance
    # 对话进度：「转给 X」（只带同事显示名·不带任务原文与事由）；并发派工各件在自己的上下文副本里发，订阅对象是同一个 → 汇
    # 进同一条流。没人订阅 → 0（下面 route_end 直接返回）。
    _psid = progress.route_begin(key)
    try:
        with dispatch_clearance(core_task if approval_cleared else ""):
            with _hub_delegated():   # 对话中枢：被派的同事缺文件内容向 Nova 要（不并进上一行=源码锁认原样）
                if key == "aria":
                    reply = await worker.ask(task, clarify=False, content_blocks=blocks)
                elif key == "concierge":
                    # Ann 走对内同事面 ask_internal（对外网页面是另一套工具/记忆·不掺入内部调度）。
                    reply = await worker.ask_internal(task)
                else:
                    reply = await worker.ask(task, content_blocks=blocks)
    except Exception as exc:  # noqa: BLE001
        # 异常原文（主机名/驱动名/HTTP url）是内部拓扑——只给类名，明细进日志
        print(f"[run_route] {key} 转派失败: {type(exc).__name__}: {exc}")
        progress.route_end(_psid, key, False)
        return {"ok": False, "worker": key,
                "error": f"同事服务暂时没接住（{type(exc).__name__}）",
                "next_step": "若仍需要这位同事办这件事，可换个说法重新指派一次或换一位对口同事；"
                             "办不成就如实告知老板，绝不虚构结果"}
    progress.route_end(_psid, key, True)
    # 从实例属性改 contextvar 读取器（并发派工时实例属性会被另一请求覆盖→PDF 串号）
    _take = getattr(worker, "take_last_pdf_paths", None)
    pdf_paths = list(_take() or []) if callable(_take) else []
    # 协作契约 P2：把 worker 自述的「未完成/风险」提为回执独立字段（正文原样保留），
    # Nova 汇总时结构化引用、绝不吞掉；无自述=不带字段（回执瘦身）。
    unfinished = ""
    try:
        _tails = [ln.strip() for ln in str(reply).splitlines()
                  if ln.strip().startswith("【未完成/风险】")]
        if _tails:
            unfinished = _tails[-1][len("【未完成/风险】"):].strip()[:300]
    except Exception:  # noqa: BLE001
        pass
    # 交付回执：ok=成没成 / reply=做了什么 / pdf_paths=产出物；失败态另有 error+next_step
    out = {"worker": key, "ok": True, "reply": reply, "pdf_paths": pdf_paths}
    if unfinished:
        out["unfinished"] = unfinished
    return out


# ── A-6.3 代码层硬风控（敏感词规则）──
# 已迁到 poc_pharma/shared/risk_control.py（Nova + 3 worker 直连共用）；这里再导出保持现有导入不破。
from poc_pharma.shared.risk_control import RISK_RULES, risk_check  # noqa: E402,F401

# ── 输出层合规过滤：处方药回复禁止出现价格（防线 3）──
# 已迁到 poc_pharma/shared/rx_filter.py（Nova + 3 worker 直连路径共用）；这里再导出保持现有导入不破。
from poc_pharma.shared.rx_filter import (  # noqa: E402,F401
    _PRICE_PATTERNS,
    _RX_MARKERS,
    _RX_SAFE_REPLY,
    filter_rx_price,
)
