"""Atlas 工具运行器（A-5.2，照 Aria 模式）。

Atlas（经营驾驶舱）3 能力：库存分析 / 经营建议 / 周期报表。
经营建议需 client（内部调 Claude），其余自查库。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.agents.cockpit.capabilities.finance_close import ledger_reconcile, monthly_close
from poc_pharma.agents.cockpit.capabilities.financial_report import generate_financial_report
from poc_pharma.agents.cockpit.capabilities.inventory_advice import analyze_inventory
from poc_pharma.agents.cockpit.capabilities.management_advice import generate_management_advice
from poc_pharma.agents.cockpit.capabilities.periodic_report import generate_periodic_report
from poc_pharma.agents.cockpit.capabilities.sales_analysis import analyze_sales
from poc_pharma.agents.cockpit.capabilities.sales_order_to_bitable import sync_order_ledger
from poc_pharma.feishu.market_watch_board import list_market_watch, record_market_watch
from poc_pharma.feishu.price_ledger import sync_price_ledger
from poc_pharma.shared.deep_research import DEEP_RESEARCH_SCHEMA, deep_research_tool
from poc_pharma.shared.kb_tool import KB_TOOL_SCHEMA, search_knowledge_base
from poc_pharma.shared.subagent_tool import DELEGATE_SCHEMA, delegate_subtasks

COCKPIT_TOOLS: list[dict[str, Any]] = [
    {
        "name": "analyze_sales",
        "description": (
            "查真实订单表销售统计：总额/订单数/客单价/已成交额、状态分布、近 6 个月趋势、TOP5 销售员与客户；全时段无参数。"
            "仅当老板问「销售额/销售情况/订单情况/业绩/卖了多少/营收/成交」要数字时调用。"
            "不要用于：库存（analyze_inventory）、指定天数回款率（generate_financial_report）、"
            "月结（finance_monthly_close）、要文件（generate_periodic_report）、要建议（generate_management_advice）。"
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "analyze_inventory",
        "description": (
            "按真实 stock 字段做库存体检：按类别统计与建议、缺货（0）/危急（<10）/偏低（<50）/积压（>3000）清单、"
            "TOP5 急需补货与积压风险，成功后自动记入库存建议台账；无参数。"
            "仅当老板要「库存分析/库存建议/进货建议/缺货/补货」时调用。"
            "不要用于：销售数字（analyze_sales）、经营建议（generate_management_advice）、周期报表文件（generate_periodic_report）。"
            "受管制品类进价由系统自动置空+合规提示，不要试图绕过。"
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "generate_management_advice",
        "description": "基于近期真实经营数据生成管理建议。用户说 经营建议/管理建议/怎么经营 时调用。focus_area 仅当老板明确聚焦某一块时才传。不要用于：要具体数字/报表（analyze_sales 或 generate_periodic_report）。",
        "input_schema": {
            "type": "object",
            "properties": {
                "focus_area": {"type": "string", "description": "关注领域：overall/sales/customer/inventory（仅这四种），默认 overall"},
            },
        },
    },
    {
        "name": "generate_periodic_report",
        "description": (
            "生成周期经营报告 PPT（4 页：封面/核心 KPI/品类分布/经营建议，自动记入经营报告台账）。"
            "KPI 只有客户数、VIP 占比、产品数、协议价数与品类分布，不含销售额与回款。"
            "仅当老板要「月报/周报/经营报表/周期报告」文件时调用。"
            "period 只进标题与文件名，用 weekly/monthly/quarterly，默认 monthly。"
            "不要用于：要销售或回款数字（analyze_sales/generate_financial_report）、建议（generate_management_advice）。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "period": {"type": "string", "description": "周期，weekly/monthly/quarterly，默认 monthly（只进标题与文件名）"},
            },
        },
    },
    {
        "name": "generate_financial_report",
        "description": (
            "财务概览（近 period_days 天）：订单数/营收/已回款/待回款/客单价/回款率、月度趋势、TOP5 销售员与客户；只返回数据。"
            "仅当老板问「财务报表/营收/回款/财务概览/这段时间收入多少/客单价/回款率」时调用。"
            "period_days 默认 180，最小 1。基于订单单据级金额，不含任何受管制品类单价。"
            "不要用于：单个自然月的关账判断（finance_monthly_close）、与飞书台账逐单对差（finance_ledger_reconcile）、"
            "全时段销售明细（analyze_sales）。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "period_days": {"type": "integer", "description": "统计天数，默认 180"},
            },
        },
    },
    {
        "name": "finance_monthly_close",
        "description": (
            "某自然月的月结单：开单/回款/应收合计 + 异常清单（非正金额单据、超 30 天未回款挂账、状态不在白名单），"
            "账面干净才建议关账；只出判断，不改任何数据。"
            "仅当老板说「月结/关账/月底对一下账/这个月能不能关账」时调用。"
            "month 格式 YYYY-MM，缺省=上一个自然月，格式不对会返回 error。基于订单单据级金额，不含任何受管制品类单价。"
            "不要用于：任意天数区间的概览（generate_financial_report）、与飞书台账对差（finance_ledger_reconcile）。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "month": {"type": "string", "description": "月份 YYYY-MM，缺省=上一个自然月"},
            },
        },
    },
    {
        "name": "finance_ledger_reconcile",
        "description": (
            "总账对账：先查内账自洽（重复单号/非正金额），再把内账订单与飞书「销售订单台账」逐单对差"
            "（台账漏记/台账幽灵/金额不一致）；只读不改。"
            "仅当老板说「对账/账对不对/台账和系统对一下/核账」时调用。"
            "days 是对差窗口天数，默认 90，最小 1；幽灵单按全量内账判定。"
            "飞书未接或台账不存在时只查内账并返回 checked=false，要如实说明，不要说成已对过台账。"
            "不要用于：月度关账判断（finance_monthly_close）、把订单写进台账（sync_order_ledger）。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "days": {"type": "integer", "description": "对差窗口天数，默认 90"},
            },
        },
    },
    {
        "name": "record_market_watch",
        "description": (
            "记一条市场观察进飞书「市场观察台账」（机会池/竞品动态清单；缺表自动建，状态默认观察中，登记人自动取发起人）。"
            "仅当老板说「记一下竞品动态/XX 出新品了记一下/记进观察清单/记个机会点」时调用。"
            "subject 必填；kind 只认 竞品动态/行业趋势/政策变化/用户反馈/市场数据/机会点，其他值按竞品动态；"
            "summary/impact/source 可留空，来源尽量填。"
            "不要用于：查看清单（list_market_watch）、记订单或客户信息。"
            "本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "subject": {"type": "string", "description": "观察对象（竞品名/行业主题/政策名）"},
                "kind": {"type": "string", "description": "类型（竞品动态/行业趋势/政策变化/用户反馈/市场数据/机会点），默认 竞品动态"},
                "summary": {"type": "string", "description": "一句话摘要（发生了什么）"},
                "impact": {"type": "string", "description": "影响判断（是否影响原有结论，可留空）"},
                "source": {"type": "string", "description": "来源（链接/报告名/渠道）"},
            },
            "required": ["subject"],
        },
    },
    {
        "name": "list_market_watch",
        "description": (
            "拉取市场观察清单（新→旧），拿到后按竞品/行业/政策分组出变化摘要，逐条判断是否影响原有调研结论并点明需重估的项；只读不写。"
            "仅当老板问「市场最近有什么变化/竞品有什么动态/机会池里有什么/观察清单」时调用。"
            "keyword 可选，按子串过滤观察对象/类型/摘要/影响判断/来源/状态；limit 默认 30，最小 1。"
            "清单为空时如实说还没记过，不要编内容。"
            "不要用于：新增记录（record_market_watch）、做一次新的市场调研（deep_research）。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "关键词过滤（可选）"},
                "limit": {"type": "integer", "description": "最多几条，默认 30"},
            },
        },
    },
    {
        "name": "sync_order_ledger",
        "description": (
            "把本企业全部销售订单同步进飞书「销售订单台账」多维表格（字段：订单号/客户编号/客户名称/金额/状态/销售员/下单日期；"
            "幂等，按订单号去重，缺表自动建）；无参数，返回同步条数。"
            "仅当老板说「同步订单台账/更新订单台账/把订单同步到飞书/刷新销售订单台账」时调用。"
            "金额为单据级成交额，不含任何单价。"
            "不要用于：看销售数字（analyze_sales）、对账找差异（finance_ledger_reconcile）。"
            "本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "sync_price_ledger",
        "description": (
            "把本地价格库同步进飞书「价格台账」多维表格（一品一行：产品ID/品名/规格/批发价/零售价/会员价/"
            "生效日期/活动截止日期/状态/更新时间；幂等，按产品ID去重，缺表自动建）；无参数，返回同步条数。"
            "台账**不含出厂价**；受管制品类整行不进（价格不显示）。"
            "仅当老板说「同步价格台账/把价格表同步到飞书/刷新价格台账」时调用。"
            "不要用于：查某个品的现价（lookup_price 在 Aria）、改价（Iris 的 set_product_price）。"
            "本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
        ),
        "input_schema": {"type": "object", "properties": {}},
    },
]

TOOL_DISPATCH: dict[str, Any] = {
    "sync_price_ledger": sync_price_ledger,   # 价格补充
    "record_market_watch": record_market_watch,
    "list_market_watch": list_market_watch,
    "analyze_sales": analyze_sales,
    "analyze_inventory": analyze_inventory,
    "generate_management_advice": generate_management_advice,
    "generate_periodic_report": generate_periodic_report,
    "generate_financial_report": generate_financial_report,
    "sync_order_ledger": sync_order_ledger,
    "finance_monthly_close": monthly_close,
    "finance_ledger_reconcile": ledger_reconcile,
}

# 知识库检索工具（4 Agent 共用；chat_id 作用域走 contextvar，见 shared/kb_tool）。
COCKPIT_TOOLS.append(KB_TOOL_SCHEMA)
TOOL_DISPATCH["search_knowledge_base"] = search_knowledge_base

COCKPIT_TOOLS.append(DEEP_RESEARCH_SCHEMA)  # 深度研究(强边界:复杂才用)
TOOL_DISPATCH["deep_research"] = deep_research_tool

# 价格补充 组（价对比 / C9 改价预演）：本地表·只读分析·受管制品类拒绝。自然语言铁律：product_id 认产品 ID 或产品名（ID
# 精确→名字唯一命中→多候选反问）。
from poc_pharma.agents.cockpit.capabilities.price_watch import (  # noqa: E402
    price_competitiveness,
    record_competitor_price,
    simulate_price_change,
)

COCKPIT_TOOLS += [
    {
        "name": "record_competitor_price",
        "description": (
            "记一条竞品价进本地竞品价表（每条独立留痕，不覆盖；与飞书「市场观察台账」无关）。"
            "product_id 认产品 ID 或产品名；competitor 竞品/对手名必填；source 来源（链接/渠道/听谁说的）尽量填。"
            "受管制/敏感品类拒绝。仅当老板说「XX 家这个品卖 25 记一下/竞品价记一下/对手降到 30 了」时调用。"
            "不要用于：记非价格的竞品动态（record_market_watch）、看对比（price_competitiveness）。"
            "本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "string", "description": "产品 ID 或产品名"},
                "competitor": {"type": "string", "description": "竞品/对手名"},
                "price": {"type": "number", "description": "竞品价（数字）"},
                "source": {"type": "string", "description": "来源，可留空"},
            },
            "required": ["product_id", "competitor", "price"],
        },
    },
    {
        "name": "price_competitiveness",
        "description": (
            "竞品价对比（只读）：我方今日批发价 vs 各竞品最新价的均值，给「高/低 X%」。"
            "product_id 认产品 ID 或产品名，不给=有竞品记录的全部产品。受管制品类不比（如实说）。"
            "仅当老板问「我们价格有没有竞争力/比对手贵多少/竞品价对比」时调用。没记过竞品价要如实说还没记。"
            "不要用于：记竞品价（record_competitor_price）、预演改价（simulate_price_change）。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {"product_id": {"type": "string", "description": "产品 ID 或产品名，可不传"}},
        },
    },
    {
        "name": "simulate_price_change",
        "description": (
            "改价预演（只读·绝不改库）：批发价改成 new_wholesale_price 之后，单位毛利、库存货值、月销售额/毛利怎么变。"
            "系统订单只有单据级金额、没有按产品的成交明细，所以算不出该品近 90 天真实销量——老板给了 monthly_qty（月销量）就按它算，"
            "没给就按每 100 件给敏感度并如实说明；报价台账不记具体产品，列不出含该品的报价单，也如实说。"
            "product_id 认产品 ID 或产品名。受管制品类拒绝。仅当老板问「如果批发价改成 30 会怎样/涨 2 块影响多大/预演一下」时调用。"
            "不要用于：真改价（Iris 的 set_product_price）、竞品对比（price_competitiveness）。"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "string", "description": "产品 ID 或产品名"},
                "new_wholesale_price": {"type": "number", "description": "预演的新批发价"},
                "monthly_qty": {"type": "integer", "description": "月销量（老板给的）；不给=按每 100 件看敏感度"},
            },
            "required": ["product_id", "new_wholesale_price"],
        },
    },
]
TOOL_DISPATCH["record_competitor_price"] = record_competitor_price
TOOL_DISPATCH["price_competitiveness"] = price_competitiveness
TOOL_DISPATCH["simulate_price_change"] = simulate_price_change

# 子Agent（拆活小助手·FF_SUBAGENTS 默认关）。
COCKPIT_TOOLS.append(DELEGATE_SCHEMA)
TOOL_DISPATCH["delegate_subtasks"] = delegate_subtasks

# 长期目标（FF_GOALS 默认关·改闭包工厂）：agent 名锁进闭包——模型在 tool_input 里塞 agent 键也冒充不了别人（partial 关键
# 字会被 kwargs 覆盖=已废弃）。
from poc_pharma.shared.goal_tool import (  # noqa: E402
    GET_GOAL_SCHEMA,
    UPDATE_GOAL_SCHEMA,
    make_get_my_goal,
    make_update_my_goal,
)

COCKPIT_TOOLS.append(GET_GOAL_SCHEMA)
COCKPIT_TOOLS.append(UPDATE_GOAL_SCHEMA)
TOOL_DISPATCH["get_my_goal"] = make_get_my_goal("cockpit")
TOOL_DISPATCH["update_my_goal"] = make_update_my_goal("cockpit")

# 公司文件只读访问（MCP 接入首批）：浏览 / 按名字搜 / 查看文件。经 shared/mcp_gateway（唯一 MCP 出入口）调隔离容器里登
# 记过的只读服务器；权限硬闸只给老板和经理（不看 FF_RBAC），返回内容过注入防护 + 污染标记 + 价格红线。
from poc_pharma.shared.mcp_tool import (  # noqa: E402
    BROWSE_SCHEMA,
    SEARCH_SCHEMA,
    VIEW_SCHEMA,
    browse_company_files,
    search_company_files,
    view_company_file,
)

COCKPIT_TOOLS += [BROWSE_SCHEMA, SEARCH_SCHEMA, VIEW_SCHEMA]
TOOL_DISPATCH["browse_company_files"] = browse_company_files
TOOL_DISPATCH["search_company_files"] = search_company_files
TOOL_DISPATCH["view_company_file"] = view_company_file


# 日常对话联网查公开信息（天气/新闻/汇率…·shared/web_lookup·FF_WEB_LOOKUP 老板可关）
from poc_pharma.shared.web_lookup import WEB_LOOKUP_SCHEMA, web_lookup  # noqa: E402

COCKPIT_TOOLS.append(WEB_LOOKUP_SCHEMA)
TOOL_DISPATCH["web_lookup"] = web_lookup

# 查以前的对话（照 Claude 的 conversation_search / recent_chats·认人与范围全在 main）
from poc_pharma.shared.past_chats_tool import (  # noqa: E402
    RECENT_CHATS_SCHEMA,
    SEARCH_PAST_CHATS_SCHEMA,
    recent_chats,
    search_past_chats,
)

COCKPIT_TOOLS += [SEARCH_PAST_CHATS_SCHEMA, RECENT_CHATS_SCHEMA]
TOOL_DISPATCH["search_past_chats"] = search_past_chats
TOOL_DISPATCH["recent_chats"] = recent_chats

# 查业务全景（客户 / 订单 / 项目在各系统和渠道里的动静与按凭证算的当前状态·认人、可见范围、价格红线全在 main）
from poc_pharma.shared.bizview_tool import BIZVIEW_LOOKUP_SCHEMA, bizview_lookup  # noqa: E402

COCKPIT_TOOLS.append(BIZVIEW_LOOKUP_SCHEMA)
TOOL_DISPATCH["bizview_lookup"] = bizview_lookup
# ERP 之上的经营增值：查经营提醒四栏（只读·确定性算出）/ 起草记账凭证（只起草·不写任何会计软件）。出厂老板 + 经理（
# rbac._COCKPIT·能力「经营数据与报表」/「凭证起草」）；工具里另按 sees_factory_price 再判一次（权限管控关着时也只给老板
# 经理）。
from poc_pharma.shared.insights import ALERTS_TOOL_SCHEMA, business_alerts_tool  # noqa: E402
from poc_pharma.shared.voucher_draft import VOUCHER_TOOL_SCHEMA, voucher_draft_tool  # noqa: E402

COCKPIT_TOOLS += [ALERTS_TOOL_SCHEMA, VOUCHER_TOOL_SCHEMA]
TOOL_DISPATCH["business_alerts"] = business_alerts_tool
TOOL_DISPATCH["voucher_draft"] = voucher_draft_tool
# CRM 工具（shared/crm_tool）——查已同步的 CRM 资料（只读·注入防护 + 污染标记 + 价格红线）
from poc_pharma.shared import crm_tool as _crm  # noqa: E402

COCKPIT_TOOLS.append(_crm.CRM_LOOKUP_SCHEMA)
TOOL_DISPATCH["lookup_crm"] = _crm.lookup_crm

# 单据 / 表格识别（shared/doc_tool → main doc_api）：表格照片还原成 Excel（保留原表图片·认不准标黄）等。工具只转交「做
# 什么 + 用哪份上传原件」；不是对话中枢 / 老板关了 FF_DOC_VISION → 整轮从工具表里拿掉（agent.py）。
from poc_pharma.shared import doc_tool as _doc_tool  # noqa: E402

COCKPIT_TOOLS.extend(_doc_tool.schemas_for("cockpit"))
TOOL_DISPATCH.update(_doc_tool.dispatch_for("cockpit"))

# （只给 Atlas）：写程序算数——工具只把程序与输入引用转给 main，main 再交给无网无密钥无库的一次性计算容器（
# shared/compute_tool·compute_api）。放在工具表最后：不可用时整轮从工具表里拿掉（agent.py·tools_for_turn）。
from poc_pharma.shared.compute_tool import (  # noqa: E402
    COMPUTE_SCHEMA,
    MATERIALS_SCHEMA,
    compute_materials,
    compute_sandbox,
)

# 材料清单：挨着计算工具、与它同进同出（tools_for_turn 一起拿掉）；计算工具仍在最后
COCKPIT_TOOLS.append(MATERIALS_SCHEMA)
TOOL_DISPATCH["compute_materials"] = compute_materials
COCKPIT_TOOLS.append(COMPUTE_SCHEMA)
TOOL_DISPATCH["compute_sandbox"] = compute_sandbox

# 需要注入 anthropic_client 的工具（内部要调 Claude）
TOOLS_NEED_CLIENT = {"generate_management_advice", "delegate_subtasks"}


# 销售意图关键词：命中即代码强制走 analyze_sales（LLM 偏好 management_advice、提示词压不住，
# 故用代码检测 + tool_choice API 级强制）。刻意不放裸"销售"二字，避免劫持"销售报表"(应走周期报表)。
# 也刻意避开 库存/经营建议/报表 的措辞，防误命中。
SALES_INTENT_KEYWORDS: tuple[str, ...] = (
    "销售额", "销售情况", "销售数据", "订单", "业绩", "卖了多少",
    "营收", "成交", "客单价", "营业额", "销量", "gmv", "GMV",
)


def is_sales_query(text: str) -> bool:
    """判断是否在问销售数字（用于强制 analyze_sales）。纯字符串匹配，无 DB / 无 LLM。"""
    t = text or ""
    return any(kw in t for kw in SALES_INTENT_KEYWORDS)


async def run_tool(
    tool_name: str,
    tool_input: dict[str, Any],
    client: Any | None = None,
) -> dict[str, Any]:
    """执行一个工具调用（经营建议需注入 client）。"""
    from poc_pharma.shared import rbac
    denied = rbac.guard(tool_name)  # RBAC：越权→友好话术(留痕)，不进工具
    if denied is not None:
        return denied
    from poc_pharma.shared import tool_risk
    denied = tool_risk.guard(tool_name)  # 借鉴③ 动作风险闸(高危只许管理者·FF_TOOL_RISK 默认关)
    if denied is not None:
        return denied
    from poc_pharma.shared.employee_monitor import record_activity
    record_activity(tool_name)  # 正向活跃度(FF_ACTIVITY_LOG 默认关→no-op)
    from poc_pharma.shared import signals
    func = TOOL_DISPATCH.get(tool_name)
    if func is None:
        return {"error": f"未知工具: {tool_name}"}
    kwargs = dict(tool_input)
    if tool_name in TOOLS_NEED_CLIENT:
        kwargs["anthropic_client"] = client
    # 工具异常统一 {error} 给 LLM（不炸穿成笼统「请再发一次」）：匿名统计记「执行结果」（质量+延迟·FF_DATA_FLYWHEEL 关→
    # no-op）。
    import time as _time
    _t0 = _time.monotonic()
    from poc_pharma.shared import progress
    progress.tool_begin("cockpit", tool_name)   # 对话进度：开始用这项能力（完成/失败在 signals.record_tool_result·没人订阅=零开销）
    try:
        result: dict[str, Any] = await func(**kwargs)
    except Exception as exc:  # noqa: BLE001
        signals.record_tool_result("cockpit", tool_name, exc=exc,
                                   latency_ms=int((_time.monotonic() - _t0) * 1000))
        print(f"[cockpit] 工具 {tool_name} 执行失败: {type(exc).__name__}: {exc}")
        return {"error": f"工具「{tool_name}」执行出错，请稍后再试或换个说法（{type(exc).__name__}）"}
    signals.record_tool_result("cockpit", tool_name, result,
                               latency_ms=int((_time.monotonic() - _t0) * 1000))
    return result
