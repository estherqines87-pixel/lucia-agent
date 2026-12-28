"""Iris 工具运行器（A-5，照 Aria 模式）。

Iris（客户运营）3 能力：跟进邮件 / 线索记录 / 客户分析。均不需 client，自查库。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.agents.client.capabilities.analytics_to_bitable import export_analytics_to_bitable
from poc_pharma.agents.client.capabilities.coffee_order import coffee_call, coffee_tools
from poc_pharma.agents.client.capabilities.customer_agreement_to_bitable import (
    sync_agreement_ledger,
)
from poc_pharma.agents.client.capabilities.customer_profile import (
    get_customer_profile,
    update_customer_profile,
)
from poc_pharma.agents.client.capabilities.follow_up import generate_follow_up_email
from poc_pharma.agents.client.capabilities.follow_up_gaps import list_follow_up_gaps
from poc_pharma.agents.client.capabilities.follow_up_to_bitable import record_follow_up_to_bitable
from poc_pharma.agents.client.capabilities.lead_recording import record_lead
from poc_pharma.agents.client.capabilities.lookup_customer import lookup_customer_by_id
from poc_pharma.agents.client.capabilities.outreach import run_outreach
from poc_pharma.agents.client.capabilities.sales_analytics import analyze_customers
from poc_pharma.agents.client.capabilities.schedule_visit import schedule_customer_visit
from poc_pharma.agents.client.capabilities.vip import set_customer_loyalty, vip_customer_brief
from poc_pharma.shared.deep_research import DEEP_RESEARCH_SCHEMA, deep_research_tool
from poc_pharma.shared.icp import icp_profile_page as _icp_profile_page
from poc_pharma.shared.icp import icp_review as _icp_review
from poc_pharma.shared.kb_tool import KB_TOOL_SCHEMA, search_knowledge_base
from poc_pharma.shared.subagent_tool import DELEGATE_SCHEMA, delegate_subtasks

CLIENT_TOOLS: list[dict[str, Any]] = [
    {
        "name": "generate_follow_up_email",
        "description": "为单个客户生成一封跟进邮件【草稿】：按客户 ID 查库后套固定模板，返回主题与正文给老板过目，不发送、不落任何台账。用户说 跟进邮件/写封邮件/回访邮件 时调用；customer_id 库里不存在会报错。scenario 只认五种，传别的直接报错，拿不准就省略走默认 follow_up。不要用于：记录已发生的跟进（record_follow_up_action）、登记线索沟通（record_lead）、批量给 VIP/老客发营销提醒（run_vip_outreach）。",
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_id": {"type": "string", "description": "客户 ID，如 C00143"},
                "scenario": {"type": "string", "description": "场景，仅这五种：follow_up（报价方案跟进·默认）/quotation_sent（报价单已发）/thank_you（致谢）/monthly_report（月度合作报告）/vip_anniversary（VIP 专属感谢函）；实现只认这五个键，传别的报错，拿不准就省略"},
            },
            "required": ["customer_id"],
        },
    },
    {
        "name": "record_lead",
        "description": "记录一条客户线索/沟通进「客户跟进台账」（真落盘）。用户说 记一下/录入线索/登记沟通 时调用。三个参数都必填。不要用于：生成跟进邮件（generate_follow_up_email）、安排拜访日程（schedule_customer_visit）。",
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_id": {"type": "string", "description": "客户 ID"},
                "contact_type": {"type": "string", "description": "联系方式，如 电话/微信/拜访"},
                "notes": {"type": "string", "description": "沟通内容记录"},
            },
            "required": ["customer_id", "contact_type", "notes"],
        },
    },
    {
        "name": "analyze_customers",
        "description": "只读统计客户群体分布：客户总数、按类型/按等级计数、VIP 数、有协议的 VIP 数、协议最多的前 5 个 VIP。无参数，结果只口头汇报。用户说 客户分析/客户分布/客户概况/有多少客户 时调用。不要用于：要写进飞书表格（export_analytics_to_bitable，它内部已含本分析）、逐客户名单判断谁被漏了（list_follow_up_gaps）、按画像打 A/B/C 级（icp_review）、看单个客户（get_customer_profile / vip_customer_brief）。",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "export_analytics_to_bitable",
        "description": "一步完成：自动跑客户群体分析，把「客户类型/客户等级」两个维度的分布（分类名称/客户数/占比）追加写入飞书「客户分析台账」多维表格，回复带台账链接。内部已含分析，不必先调 analyze_customers。无参数。用户说 整理到多维表格/导出表格/写进表格/客户分析做成表 时调用。不要用于：只想口头看分布不落表（analyze_customers）、同步协议价台账（sync_agreement_ledger）。本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "record_follow_up_action",
        "description": "把一次【已发生】的客户跟进留痕到飞书「客户跟进台账」，优先级自动打分。用户说 我刚跟进了XX/回访了XX 时调用。customer_name 须是客户名称，只有 ID 时先 lookup_customer_by_id；next_follow_up_date 解析不出留空。不要用于：邮件草稿（generate_follow_up_email）、安排未来拜访（schedule_customer_visit）、按 ID 登记线索（record_lead）。本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。",
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_name": {"type": "string", "description": "客户名称（如「XX商贸(华东-三店)」）。如果用户给的是客户ID（如C00143），先用 lookup_customer_by_id 查到客户名再调用。"},
                "follow_up_type": {"type": "string", "description": "跟进类型：电话/邮件/微信/线下/拜访 等"},
                "action": {"type": "string", "description": "跟进事项：你做了什么（如「提醒续约」「催款」「问候」「询问采购计划」）"},
                "result": {"type": "string", "description": "跟进结果：对方反应/进展（如「客户表示考虑」「已签字」「未接」「答应下周回复」）"},
                "next_follow_up_date": {"type": "string", "description": "下次跟进日期（YYYY-MM-DD 格式；没有就写「无」或省略，解析不出会留空）。可选字段。"},
            },
            "required": ["customer_name", "follow_up_type", "action", "result"],
        },
    },
    {
        "name": "lookup_customer_by_id",
        "description": "按客户 ID（如 C00143）查库拿基础信息：客户全名、联系人、电话、客户类型、客户等级；ID 不存在返回 error，只读不写。老板只给了客户 ID、而下一步工具要客户名称（record_follow_up_action / update_customer_profile 等）时先调本工具解析；老板问 C00143 是哪家 也用它。不要用于：按客户名查画像（get_customer_profile）、看分级与成交统计（vip_customer_brief）、群体统计（analyze_customers）。",
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_id": {"type": "string", "description": "客户ID，如 C00143"},
            },
            "required": ["customer_id"],
        },
    },
    {
        "name": "schedule_customer_visit",
        "description": "安排/登记一次【未来的】客户拜访：追加一行到飞书「客户拜访台账」（客户/时间/地点/事由，状态=待拜访），并尽力同步发起人飞书日历。用户说 安排拜访/明天去拜访XX 时调用。visit_time 换算成 YYYY-MM-DD HH:MM 或 YYYY-MM-DD，解析不出则时间留空且不建日历。不要用于：记录已发生的拜访/跟进（record_follow_up_action）、写邮件（generate_follow_up_email）。本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。",
        "input_schema": {
            "type": "object",
            "properties": {
                "customer": {"type": "string", "description": "要拜访的客户名称"},
                "visit_time": {"type": "string", "description": "拜访时间，尽量换算成 'YYYY-MM-DD HH:MM'（如用户说『明天下午3点』，按当前日期推算）；只给日期 'YYYY-MM-DD' 也行；实在没有就留空"},
                "location": {"type": "string", "description": "拜访地点（可选）"},
                "purpose": {"type": "string", "description": "拜访事由/目的（可选，如『签约』『回访』『介绍新品』）"},
            },
            "required": ["customer"],
        },
    },
    {
        "name": "update_customer_profile",
        "description": "录入/更新客户的长期【画像档案】到本地画像库，并尽力镜像飞书台账。只覆盖本次给的字段；除 customer 外至少再给一个画像字段，否则报错。用户说 记一下XX的画像/XX痛点是账期紧 时调用；只有 ID 时先 lookup_customer_by_id。不要用于：记一次跟进（record_follow_up_action）、标 新客/老客/VIP/流失（set_customer_loyalty）、读画像（get_customer_profile）。本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。",
        "input_schema": {
            "type": "object",
            "properties": {
                "customer": {"type": "string", "description": "客户名称（必填）"},
                "institution_type": {"type": "string", "description": "机构类型：连锁/单体门店/经销商/直客/其他（按行业实际填写）"},
                "scale_tier": {"type": "string", "description": "规模档：大/中/小（或门店数/员工数）"},
                "category_pref": {"type": "string", "description": "品类偏好：客户常采购的主力品类（按行业实际填写）"},
                "price_sensitivity": {"type": "string", "description": "价格敏感度：高/中/低"},
                "decision_maker": {"type": "string", "description": "决策人/对接人（角色或姓名）"},
                "cooperation_stage": {"type": "string", "description": "合作阶段：陌生/接触/试单/稳定/流失风险"},
                "pain_points": {"type": "string", "description": "核心痛点：如账期紧/怕断货/要资质"},
                "decision_psychology": {"type": "string", "description": "决策心理：重质量/重价格/重账期等"},
                "active_channel": {"type": "string", "description": "活跃渠道：飞书/电话/拜访"},
                "profile_notes": {"type": "string", "description": "自由画像备注（任何有助定制方案的信息）"},
            },
            "required": ["customer"],
        },
    },
    {
        "name": "icp_review",
        "description": "【ICP 客群分级盘点·只读】把画像库客户按显性规则打 A/B/C 级（合作阶段/机构类型/近90天成交额/价格敏感度，A≥70、B≥40，每分带理由），返回分布、A 级共性、优先跟进名单（B 级高分=潜力户）和逐客户打分。没录画像的客户不在范围，画像库为空回 graded=0。用户说 客户分级/盘一盘客户 时调用。不要用于：沉淀成知识库页（icp_profile_page 会自己跑盘点）、查超期/协议到期（list_follow_up_gaps）、群体分布（analyze_customers）。",
        "input_schema": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "最多盘点客户数，默认 200；实现从画像库最多读 500 条再按此截取"},
            },
        },
    },
    {
        "name": "icp_profile_page",
        "description": "生成【理想客户画像(ICP)页】并存入知识库：先自动跑 icp_review，再把 A 级共性、分层方法论、优先跟进建议拼成一页落库，之后检索「理想客户画像」可复用。无参数。画像库为空返回 error；落库失败时正文仍照给并标 stored_to_kb=false。用户说 生成客户画像页/沉淀一份 ICP 时调用。不要用于：只看分级不落库（icp_review）、录单个客户画像（update_customer_profile）。本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_customer_profile",
        "description": "按客户名称读取本地【画像档案】（机构类型/品类偏好/价格敏感度/合作阶段/痛点等十项），只读不写。做方案/话术前先了解客户再定制；用户说 给XX做个方案/XX客户什么情况 时先调。没建过画像返回 found=false，如实说没有、别编。只认客户名称，只有 ID 时先 lookup_customer_by_id。不要用于：看身份分级/成交统计（vip_customer_brief）、查联系人电话（lookup_customer_by_id）、写画像（update_customer_profile）。",
        "input_schema": {
            "type": "object",
            "properties": {
                "customer": {"type": "string", "description": "客户名称"},
            },
            "required": ["customer"],
        },
    },
    {
        "name": "set_customer_loyalty",
        "description": "人工【锁定/调整】一个客户的身份分级并写入本地画像库：loyalty 只认 新客/老客/VIP/流失，传别的报错；留空=取消人工锁定、恢复按成交自动判（0 单=新客、超期未下单=流失、达阈值=VIP、其余老客）。用户说 把XX标成VIP/XX是老客户/XX流失了/取消XX的VIP 时调用。不要用于：只是查某客户现在什么级别（vip_customer_brief）、录机构类型/痛点等画像字段（update_customer_profile）。本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。",
        "input_schema": {
            "type": "object",
            "properties": {
                "customer": {"type": "string", "description": "客户名称"},
                "loyalty": {"type": "string", "description": "身份分级：新客/老客/VIP/流失（留空=取消人工锁定、恢复自动判）"},
            },
            "required": ["customer"],
        },
    },
    {
        "name": "vip_customer_brief",
        "description": "拉一个客户的综合简报（只读）：身份分级（新客/老客/VIP/流失，标是否人工锁定）+ 成交统计（单数/累计单据额/最近下单）+ 画像 + 按身份给的专属服务框架，供你像专属客户经理那样给具体对接动作。用户说 XX是什么级别/怎么维护好VIP XX/XX该怎么跟进 时调用。只认客户名称，只有 ID 时先 lookup_customer_by_id。不要用于：改身份分级（set_customer_loyalty）、只看画像（get_customer_profile）、批量发营销提醒（run_vip_outreach）。",
        "input_schema": {
            "type": "object",
            "properties": {
                "customer": {"type": "string", "description": "客户名称"},
            },
            "required": ["customer"],
        },
    },
    {
        "name": "run_vip_outreach",
        "description": "发起一轮对 VIP/老客/流失客户（新客不打扰）的营销外呼，配固定由头话术（不含价格）。channel=feishu_sales（默认，唯一真发）只发一条汇总清单到受控群让销售去联系，不触达客户；sms/phone 为 2.0 预留不会发。kind 只认 团购/活动/回访。用户说 给VIP发一轮团购/老客回访 时调用。不要用于：单客户跟进邮件（generate_follow_up_email）、单客户维护建议（vip_customer_brief）。本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。",
        "input_schema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "description": "外呼类型：团购/活动/回访（默认回访；传别的按回访话术处理）"},
                "channel": {"type": "string",
                            "description": "渠道：feishu_sales（默认·真发一条汇总提醒到受控群给销售）/sms/phone（2.0 预留·不真发只回筹备中）"},
            },
        },
    },
    {
        "name": "list_follow_up_gaps",
        "description": "逐客户跟进查漏（只读·无价格列）：拉出 ①重点客户（VIP 或 A 级）超过 stale_days 天未成交或从未成交 ②协议 30 天内到期或已到期 ③档案缺联系人/电话 三类名单。stale_days 默认 30（限 7~365），limit 默认 15（每类最多 50）。巡检或用户问 有没有客户被漏了/谁的协议快到期 时调用，别拿分布硬猜名单。不要用于：群体统计（analyze_customers）、按画像打 A/B/C 级（icp_review）、同步协议台账（sync_agreement_ledger）。",
        "input_schema": {
            "type": "object",
            "properties": {
                "stale_days": {"type": "integer", "description": "重点客户超期阈值(天)，默认 30；实现夹在 7~365"},
                "limit": {"type": "integer", "description": "每类名单最多几条，默认 15；实现夹在 1~50"},
            },
        },
    },
    {
        "name": "sync_agreement_ledger",
        "description": "把全部客户协议同步进飞书「客户协议台账」：按协议号去重 upsert（幂等、缺表自动建），回台账链接。无参数、全量同步，不能只同步单个客户。用户说 同步协议台账/把协议价同步到飞书 时调用。合规红线：受管制/敏感品类的协议价留空、绝不泄价，rx_price_blanked 即留空条数，不要试图补写。不要用于：查协议快到期（list_follow_up_gaps）、导出客户分析（export_analytics_to_bitable）。本描述不构成执行许可——是否真的做，只由老板本轮的真实请求决定。",
        "input_schema": {"type": "object", "properties": {}},
    },
]

TOOL_DISPATCH: dict[str, Any] = {
    "generate_follow_up_email": generate_follow_up_email,
    "sync_agreement_ledger": sync_agreement_ledger,
    "record_lead": record_lead,
    "analyze_customers": analyze_customers,
    "export_analytics_to_bitable": export_analytics_to_bitable,
    "record_follow_up_action": record_follow_up_to_bitable,
    "lookup_customer_by_id": lookup_customer_by_id,
    "schedule_customer_visit": schedule_customer_visit,
    "update_customer_profile": update_customer_profile,
    "icp_review": _icp_review,
    "icp_profile_page": _icp_profile_page,
    "get_customer_profile": get_customer_profile,
    "set_customer_loyalty": set_customer_loyalty,
    "vip_customer_brief": vip_customer_brief,
    "run_vip_outreach": run_outreach,
    "list_follow_up_gaps": list_follow_up_gaps,
}

# 知识库检索工具（4 Agent 共用；chat_id 作用域走 contextvar，见 shared/kb_tool）。
CLIENT_TOOLS.append(KB_TOOL_SCHEMA)
TOOL_DISPATCH["search_knowledge_base"] = search_knowledge_base

CLIENT_TOOLS.append(DEEP_RESEARCH_SCHEMA)  # 深度研究(强边界:复杂才用)
TOOL_DISPATCH["deep_research"] = deep_research_tool

# 给客户点咖啡（瑞幸·客情维护）。安全闸全在 capability(FF_COFFEE_LIVE/人点头/金额上限/token 只 env)。
CLIENT_TOOLS += [
    {
        "name": "coffee_tools",
        "description": "查瑞幸下单服务当前有哪些功能、参数怎么填（只读、不碰钱），返回 mode=mock 或 real：演示模式给固定清单 search_stores/get_menu/preview_order/create_order/order_status；真实通道配齐时从下单服务现拉。无参数。要给客户点咖啡做客情时先调本工具，再用 coffee_call 按返回的功能名调用。不要用于：真正搜门店/看菜单/预览/下单（都走 coffee_call）、记客户跟进（record_follow_up_action）。",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "coffee_call",
        "description": "调瑞幸下单服务给客户点咖啡。读类（搜门店/看菜单/预览价格/查订单）直接调；真正『下单付款』类必须先把门店/商品/金额给老板看、老板说『确认下单』后再带 confirm=true 调用（碰真钱、需人点头、有单笔金额上限）。",
        "input_schema": {
            "type": "object",
            "properties": {
                "tool": {"type": "string", "description": "瑞幸功能名（来自 coffee_tools 返回的工具列表）"},
                "arguments": {"type": "object", "description": "该功能的参数（按 coffee_tools 的 schema 填）"},
                "confirm": {"type": "boolean", "description": "仅当老板已确认下单付款时传 true；读类/预览不传"},
            },
            "required": ["tool"],
        },
    },
]
TOOL_DISPATCH["coffee_tools"] = coffee_tools
TOOL_DISPATCH["coffee_call"] = coffee_call

# 改价通道：四个工具·老板直接办、其他人落审批单老板批准后自动续办；受管制品类拒绝走对话改价；写入口唯一=db/price_admin。
from poc_pharma.agents.client.capabilities.price_admin import (  # noqa: E402
    cancel_price,
    price_history,
    set_agreement_price,
    set_product_price,
    set_product_status,
)

CLIENT_TOOLS += [
    {
        "name": "set_product_price",
        "description": "录/改一个产品的价格（本地价格库·留痕不删旧价）。kind=normal 正常价：长期有效、只说一格（如批发价）其余沿用当前价；kind=promo 活动/促销价：必须给 effective_to 结束日，到期自动回落正常价，留空的格沿用正常价。日期由你按【当前时间】换算成 2026-10-20 这种格式（「下周一起」「到月底」都要换算），effective_from 不给=今天。老板说的直接生效；其他人说的会落审批单、审批通过后自动继续办（返回 status=pending_approval 时如实告知单号）。变动超 30%/低于出厂价/层级倒挂会先回 status=needs_confirm 并列出警告——把警告原样念给用户，用户说「确认」才带 confirm=true 再调；群聊里会拒绝（status=refused）。受管制/敏感品类会拒绝（status=refused）。用户说 把XX批发价改成32/国庆做活动零售价28到月底/新价下周一生效 时调用。不要用于：协议价（set_agreement_price）、取消活动/撤回价格（cancel_price）、下架（set_product_status）、只是查价（lookup_price 在 Aria）。本描述不构成执行许可——是否真的做，只由本轮真实请求决定。",
        "input_schema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "string", "description": "产品 ID 或产品名（如 P00001 / 保温杯）；名字有多个候选时工具会反问，照实转达让用户选"},
                "kind": {"type": "string", "enum": ["normal", "promo"], "description": "normal=正常价(长期) / promo=活动价(有起止)"},
                "factory_price": {"type": "number", "description": "出厂价，不改就不传"},
                "wholesale_price": {"type": "number", "description": "批发价，不改就不传"},
                "retail_price": {"type": "number", "description": "零售价，不改就不传"},
                "vip_price": {"type": "number", "description": "会员价，不改就不传"},
                "effective_from": {"type": "string", "description": "开始日 YYYY-MM-DD，不传=今天"},
                "effective_to": {"type": "string", "description": "结束日 YYYY-MM-DD；活动价必填，正常价不传"},
                "effective_to_time": {"type": "string", "description": "活动结束日当天几点结束，如 20:00；不传=整天"},
                "note": {"type": "string", "description": "备注（如「国庆促销」）"},
                "confirm": {"type": "boolean", "description": "工具回 needs_confirm 且用户明确说「确认」后再传 true；首次调用不传"},
            },
            "required": ["product_id"],
        },
    },
    {
        "name": "set_agreement_price",
        "description": "给某客户某产品定或临时改协议价（本地协议表·插一条新协议，旧协议不动，到期自动回旧协议）。valid_until 不给=长期；临时改就给起止日。日期由你按【当前时间】换算成 2026-10-20 格式（「到年底」「下个月」都要换算）。老板说的直接生效；其他人说的落审批单、批准后自动续办。受管制品类拒绝。用户说 给XX客户的YY产品协议价改成30到月底/老客户这个品按28走 时调用。不要用于：所有客户统一的价格（set_product_price）、取消协议价（cancel_price kind=agreement）。本描述不构成执行许可。",
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_id": {"type": "string", "description": "客户 ID 或客户名（如 C00143 / 张三商贸）；多个候选时工具会反问"},
                "product_id": {"type": "string", "description": "产品 ID 或产品名"},
                "agreed_price": {"type": "number", "description": "协议价"},
                "valid_from": {"type": "string", "description": "开始日 YYYY-MM-DD，不传=今天"},
                "valid_until": {"type": "string", "description": "结束日 YYYY-MM-DD，不传=长期"},
                "note": {"type": "string", "description": "备注"},
                "confirm": {"type": "boolean", "description": "工具回 needs_confirm 且用户明确说「确认」后再传 true；首次调用不传"},
            },
            "required": ["customer_id", "product_id", "agreed_price"],
        },
    },
    {
        "name": "cancel_price",
        "description": "取消价格（记录不删只打标记）。kind=promo 活动提前结束/取消未开始的活动→即刻起回正常价；kind=normal 撤回当前正常价→自动回上一条，一条不剩则如实没价；kind=agreement 取消某客户的协议价（要 customer_id）→回会员价/正常价。老板直接办、其他人走审批。受管制品类拒绝。用户说 活动提前结束/这个价录错了撤回/XX客户的协议价不做了 时调用。不要用于：改成新价（set_product_price/set_agreement_price）、下架（set_product_status）。本描述不构成执行许可。",
        "input_schema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "string", "description": "产品 ID 或产品名"},
                "kind": {"type": "string", "enum": ["promo", "normal", "agreement"], "description": "取消哪种价"},
                "customer_id": {"type": "string", "description": "kind=agreement 时必填：客户 ID 或客户名"},
            },
            "required": ["product_id", "kind"],
        },
    },
    {
        "name": "set_product_status",
        "description": "产品上架/临时下架/停售（只改状态不删记录）。off_shelf 临时下架可给 until 恢复日=到期自动回在售；discontinued 停售要人手改回；on_sale 恢复在售。下架后 AI 不报价、报价单合同跳过并注一行、历史单据照查。老板直接办、其他人走审批。用户说 XX先下架/下个月再上/这个品不卖了/重新上架 时调用。不要用于：断货（那是库存，不是下架）、改价。本描述不构成执行许可。",
        "input_schema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "string", "description": "产品 ID 或产品名"},
                "status": {"type": "string", "enum": ["on_sale", "off_shelf", "discontinued"], "description": "在售/临时下架/停售"},
                "until": {"type": "string", "description": "临时下架的恢复日 YYYY-MM-DD，可不传"},
            },
            "required": ["product_id", "status"],
        },
    },
]
TOOL_DISPATCH["set_product_price"] = set_product_price
TOOL_DISPATCH["set_agreement_price"] = set_agreement_price
TOOL_DISPATCH["cancel_price"] = cancel_price
TOOL_DISPATCH["set_product_status"] = set_product_status
CLIENT_TOOLS.append({
    "name": "price_history",
    "description": "查一个产品的价格记录（只读）：谁改的、什么时候、改成多少，作废的、活动价都在，默认最近 10 条。受管制品类只给条数不给数字。用户说 这个品的价格记录/价格改过几次/上次是谁改的 时调用。不要用于：查现价（lookup_price 在 Aria）、改价（set_product_price）。本描述不构成执行许可。",
    "input_schema": {"type": "object", "properties": {
        "product_id": {"type": "string", "description": "产品 ID 或产品名"},
        "limit": {"type": "integer", "description": "条数，默认 10，最多 50"}},
        "required": ["product_id"]},
})
TOOL_DISPATCH["price_history"] = price_history

# 协议一键续签（价格补充）：同价插新协议·旧协议不动·审批口径沿用改价通道。
from poc_pharma.agents.client.capabilities.price_agreements import renew_agreement  # noqa: E402

CLIENT_TOOLS.append({
    "name": "renew_agreement",
    "description": "按原价把某客户某产品的协议续签到新的到期日（本地协议表·插一条同价新协议，从旧协议到期次日起、已到期的从今天起；旧协议不动）。客户和产品说名字或编号都认，多个候选时会返回反问文案、如实转述让用户选。日期由你按【当前时间】换算成 YYYY-MM-DD（「到年底」「续一年」「到明年 6 月底」都要换算后传）。长期协议不需要续签会如实说。老板说的直接生效；其他人说的落审批单、审批通过后自动续办。受管制品类拒绝。用户说 XX客户的协议到期了续到年底/把张三商贸的协议再续一年/协议价不变延长到… 时调用。不要用于：改成新价（set_agreement_price）、取消协议（cancel_price kind=agreement）。本描述不构成执行许可——是否真的做，只由本轮真实请求决定。",
    "input_schema": {"type": "object", "properties": {
        "customer_id": {"type": "string", "description": "客户 ID 或客户名（如 C00143 / 张三商贸）"},
        "product_id": {"type": "string", "description": "产品 ID 或产品名（如 P00001 / 保温杯）"},
        "valid_until": {"type": "string", "description": "续签到哪天 YYYY-MM-DD（必填·由你按当前时间换算）"},
        "note": {"type": "string", "description": "备注，可不传"}},
        "required": ["customer_id", "product_id", "valid_until"]},
})
TOOL_DISPATCH["renew_agreement"] = renew_agreement

# 价格补充 组（高级定价）：阶梯价/按折扣录活动/品类活动/协议起订量/计价单位同一套规矩：老板直办、其他人落审批、系统调用
# 拒绝、受管制品类拒绝；写入口唯一=db/price_admin。自然语言铁律：product_id/customer_id 都认名字（ID 精确→名字唯一命中→
# 多候选反问）。
from poc_pharma.agents.client.capabilities.price_admin import (  # noqa: E402
    cancel_category_promo,
    set_agreement_min_qty,
    set_category_promo,
    set_price_tiers,
    set_product_unit,
    set_promo_by_discount,
)

_C_DATE_HINT = "日期由你按【当前时间】换算成 YYYY-MM-DD（「到月底」「下周一起」都先换算）；折扣「九折」=discount_pct 10、「七五折」=25。"
CLIENT_TOOLS += [
    {
        "name": "set_price_tiers",
        "description": "给一个产品一次设整套阶梯价（旧档作废不删）：满 N 件起按 X 价，报价单/合同按数量自动套满足的最大档并在行上注「满 N 享 X」。price_kind=wholesale 批发阶梯（默认）/ retail 零售阶梯。有协议价的客户照协议不看阶梯；会员价客户取低。product_id 认产品 ID 或产品名。老板说的直接生效，其他人落审批单、批准后自动续办。受管制/敏感品类拒绝。用户说 满100件按28/买得多便宜点分三档/阶梯价 时调用。不要用于：单一价格（set_product_price）、活动价（set_promo_by_discount）、协议价（set_agreement_price）。本描述不构成执行许可——是否真的做，只由本轮真实请求决定。",
        "input_schema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "string", "description": "产品 ID 或产品名（如 P00001 / 保温杯）"},
                "price_kind": {"type": "string", "enum": ["wholesale", "retail"], "description": "批发阶梯/零售阶梯，默认 wholesale"},
                "tiers": {"type": "array", "description": "档位列表，每档 {min_qty: 起订件数, price: 该档单价}",
                          "items": {"type": "object", "properties": {
                              "min_qty": {"type": "integer", "description": "满多少件起"},
                              "price": {"type": "number", "description": "该档单价"}},
                              "required": ["min_qty", "price"]}},
            },
            "required": ["product_id", "tiers"],
        },
    },
    {
        "name": "set_promo_by_discount",
        "description": "按折扣录活动价：以当前正常价为基数换算，discount_pct=10 是九折（便宜 10%）、25 是七五折；必须给 effective_to 结束日，到期自动回正常价；tiers 不给=批发价和零售价都打折，可只选 wholesale/retail/vip。回执会写「九折=新价（原价）」。product_id 认产品 ID 或产品名。" + _C_DATE_HINT + "老板直办、其他人走审批。受管制品类拒绝。用户说 国庆打九折到月底/全场八五折一周/这个品七折清一下 时调用。不要用于：直接给具体活动价（set_product_price kind=promo）、整个品类一起打折（set_category_promo）、取消活动（cancel_price）。本描述不构成执行许可。",
        "input_schema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "string", "description": "产品 ID 或产品名"},
                "discount_pct": {"type": "number", "description": "优惠百分比：10=九折，25=七五折"},
                "effective_to": {"type": "string", "description": "结束日 YYYY-MM-DD，必填（口语日期先换算）"},
                "effective_from": {"type": "string", "description": "开始日 YYYY-MM-DD，不传=今天"},
                "tiers": {"type": "array", "items": {"type": "string", "enum": ["wholesale", "retail", "vip"]},
                          "description": "打折的价格格，不传=批发+零售"},
                "note": {"type": "string", "description": "备注（如「国庆活动」）"},
            },
            "required": ["product_id", "discount_pct", "effective_to"],
        },
    },
    {
        "name": "set_category_promo",
        "description": "整个品类一起做活动：按折扣（discount_pct，各品按自己的正常价换算）或零售价统一设为 retail_price，二选一；必须给结束日。category 认口语（饮料/日用/耗材…），对不上会把现有品类列出来让你确认。敏感品类整类拒绝；品类内个别受管制品种和下架品自动跳过并在回执列出；同一批带「品类活动#时间戳」批次号。" + _C_DATE_HINT + "老板直办、其他人走审批。用户说 日用品全线九折到月底/饮料类零售价统一 5 块一周 时调用。不要用于：单个产品（set_promo_by_discount/set_product_price）、结束品类活动（cancel_category_promo）。本描述不构成执行许可。",
        "input_schema": {
            "type": "object",
            "properties": {
                "category": {"type": "string", "description": "品类名（口语也行，如 饮料/日用/耗材）"},
                "discount_pct": {"type": "number", "description": "优惠百分比：10=九折；与 retail_price 二选一"},
                "retail_price": {"type": "number", "description": "统一零售价；与 discount_pct 二选一"},
                "effective_from": {"type": "string", "description": "开始日 YYYY-MM-DD，不传=今天"},
                "effective_to": {"type": "string", "description": "结束日 YYYY-MM-DD，必填（口语日期先换算）"},
                "note": {"type": "string", "description": "备注"},
            },
            "required": ["category", "effective_to"],
        },
    },
    {
        "name": "cancel_category_promo",
        "description": "提前结束整个品类的活动价（逐品处理：进行中的即刻起结束、未开始的取消，现在起按正常价；受管制品种不动）。category 认口语品类名。老板直办、其他人走审批。用户说 日用品的活动提前结束/那个品类活动不做了 时调用。不要用于：单个产品的活动（cancel_price kind=promo）。本描述不构成执行许可。",
        "input_schema": {
            "type": "object",
            "properties": {"category": {"type": "string", "description": "品类名（口语也行）"}},
            "required": ["category"],
        },
    },
    {
        "name": "set_product_unit",
        "description": "设产品的计价单位（盒/瓶/件/箱…，最长 16 字；传空=清掉）：之后查产品、报价单、合同的单价后面带「/盒」。product_id 认产品 ID 或产品名。老板直办、其他人走审批。用户说 这个品按盒计价/单位改成瓶 时调用。不要用于：改规格 spec、改价。本描述不构成执行许可。",
        "input_schema": {
            "type": "object",
            "properties": {
                "product_id": {"type": "string", "description": "产品 ID 或产品名"},
                "unit": {"type": "string", "description": "计价单位，如 盒/瓶/件；空=清掉"},
            },
            "required": ["product_id", "unit"],
        },
    },
    {
        "name": "set_agreement_min_qty",
        "description": "给某客户某产品的协议价设最小起订量（min_qty，0 或不传=不限）：报价单/合同里数量不足起订量的那一行不用协议价、退回会员价/正常价并在结果里注明原因。要先有生效中的协议价。customer_id 认客户 ID 或客户名、product_id 认产品 ID 或产品名。老板直办、其他人走审批。受管制品类拒绝。用户说 XX客户的协议价要满 200 件才给/起订量 500 时调用。不要用于：改协议价本身（set_agreement_price）、阶梯价（set_price_tiers）。本描述不构成执行许可。",
        "input_schema": {
            "type": "object",
            "properties": {
                "customer_id": {"type": "string", "description": "客户 ID 或客户名（如 C00143 / 张三商贸）"},
                "product_id": {"type": "string", "description": "产品 ID 或产品名"},
                "min_qty": {"type": "integer", "description": "最小起订量；0=不限"},
            },
            "required": ["customer_id", "product_id"],
        },
    },
]
TOOL_DISPATCH["set_price_tiers"] = set_price_tiers
TOOL_DISPATCH["set_promo_by_discount"] = set_promo_by_discount
TOOL_DISPATCH["set_category_promo"] = set_category_promo
TOOL_DISPATCH["cancel_category_promo"] = cancel_category_promo
TOOL_DISPATCH["set_product_unit"] = set_product_unit
TOOL_DISPATCH["set_agreement_min_qty"] = set_agreement_min_qty

# 子Agent（拆活小助手·FF_SUBAGENTS 默认关）：需注入 client（小助手内部调 Claude）。
CLIENT_TOOLS.append(DELEGATE_SCHEMA)
TOOL_DISPATCH["delegate_subtasks"] = delegate_subtasks

# 长期目标（FF_GOALS 默认关·改闭包工厂）：agent 名锁进闭包——模型在 tool_input 里塞 agent 键也冒充不了别人（partial 关键
# 字会被 kwargs 覆盖=已废弃）。
from poc_pharma.shared.goal_tool import (  # noqa: E402
    GET_GOAL_SCHEMA,
    UPDATE_GOAL_SCHEMA,
    make_get_my_goal,
    make_update_my_goal,
)

CLIENT_TOOLS.append(GET_GOAL_SCHEMA)
CLIENT_TOOLS.append(UPDATE_GOAL_SCHEMA)
TOOL_DISPATCH["get_my_goal"] = make_get_my_goal("client")
TOOL_DISPATCH["update_my_goal"] = make_update_my_goal("client")


# 日常对话联网查公开信息（天气/新闻/汇率…·shared/web_lookup·FF_WEB_LOOKUP 老板可关）
from poc_pharma.shared.web_lookup import WEB_LOOKUP_SCHEMA, web_lookup  # noqa: E402

CLIENT_TOOLS.append(WEB_LOOKUP_SCHEMA)
TOOL_DISPATCH["web_lookup"] = web_lookup

# 查以前的对话（照 Claude 的 conversation_search / recent_chats·认人与范围全在 main）
from poc_pharma.shared.past_chats_tool import (  # noqa: E402
    RECENT_CHATS_SCHEMA,
    SEARCH_PAST_CHATS_SCHEMA,
    recent_chats,
    search_past_chats,
)

CLIENT_TOOLS += [SEARCH_PAST_CHATS_SCHEMA, RECENT_CHATS_SCHEMA]
TOOL_DISPATCH["search_past_chats"] = search_past_chats
TOOL_DISPATCH["recent_chats"] = recent_chats

# 读 Atlas 计算出的「客户流失风险与价值分层」（只读·本企业·不含价格与金额·shared/compute_insights·开关
# FF_COMPUTE_INSIGHTS）
from poc_pharma.shared import compute_insights as _ci  # noqa: E402

CLIENT_TOOLS.append(_ci.schema("client"))
TOOL_DISPATCH["team_insight"] = _ci.team_insight

# 查业务全景（客户 / 订单 / 项目在各系统和渠道里的动静与按凭证算的当前状态·认人、可见范围、价格红线全在 main）
from poc_pharma.shared.bizview_tool import BIZVIEW_LOOKUP_SCHEMA, bizview_lookup  # noqa: E402

CLIENT_TOOLS.append(BIZVIEW_LOOKUP_SCHEMA)
TOOL_DISPATCH["bizview_lookup"] = bizview_lookup
# 物流查询：查快递到哪了（shared/logistics·凭证配齐才点亮·没开通如实说）
from poc_pharma.shared.logistics_tool import TRACK_SHIPMENT_SCHEMA, track_shipment  # noqa: E402

CLIENT_TOOLS.append(TRACK_SHIPMENT_SCHEMA)
TOOL_DISPATCH["track_shipment"] = track_shipment

# CRM 工具（shared/crm_tool）——查已同步的 CRM 资料（只读·注入防护 + 污染标记 + 价格红线）；起草跟进 / 任务 / 商机变更（只出确认卡·人点确认才写）
from poc_pharma.shared import crm_tool as _crm  # noqa: E402

CLIENT_TOOLS.append(_crm.CRM_LOOKUP_SCHEMA)
TOOL_DISPATCH["lookup_crm"] = _crm.lookup_crm
CLIENT_TOOLS.append(_crm.CRM_LOG_ACTIVITY_SCHEMA)
TOOL_DISPATCH["log_to_crm"] = _crm.log_to_crm
TOOLS_NEED_CLIENT = {"delegate_subtasks"}


# 单据识别（shared/doc_tool → main doc_api）：名片 / 营业执照等拆字段存成「待确认」，本人在「单据识别」页确认后才入台账。
# 不是对话中枢 / 老板关了 FF_DOC_VISION → 整轮从工具表里拿掉（agent.py）。
from poc_pharma.shared import doc_tool as _doc_tool  # noqa: E402

CLIENT_TOOLS.extend(_doc_tool.schemas_for("client"))
TOOL_DISPATCH.update(_doc_tool.dispatch_for("client"))

async def run_tool(
    tool_name: str,
    tool_input: dict[str, Any],
    client: Any | None = None,
) -> dict[str, Any]:
    """执行一个工具调用（Iris 3 能力均不需 client，client 参数留作统一接口）。"""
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
    if tool_name in TOOLS_NEED_CLIENT:   # 子Agent：注入 client（小助手内部调 Claude）
        kwargs["anthropic_client"] = client
    # 工具异常统一 {error} 给 LLM（不炸穿成笼统「请再发一次」）：匿名统计记「执行结果」（质量+延迟·FF_DATA_FLYWHEEL 关→
    # no-op）。
    import time as _time
    _t0 = _time.monotonic()
    from poc_pharma.shared import progress
    progress.tool_begin("client", tool_name)   # 对话进度：开始用这项能力（完成/失败在 signals.record_tool_result·没人订阅=零开销）
    try:
        result: dict[str, Any] = await func(**kwargs)
    except Exception as exc:  # noqa: BLE001
        signals.record_tool_result("client", tool_name, exc=exc,
                                   latency_ms=int((_time.monotonic() - _t0) * 1000))
        print(f"[client] 工具 {tool_name} 执行失败: {type(exc).__name__}: {exc}")
        return {"error": f"工具「{tool_name}」执行出错，请稍后再试或换个说法（{type(exc).__name__}）"}
    signals.record_tool_result("client", tool_name, result,
                               latency_ms=int((_time.monotonic() - _t0) * 1000))
    return result
