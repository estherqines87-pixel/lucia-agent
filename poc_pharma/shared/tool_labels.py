"""工具名 → 老板能看懂的能力名（一处定义·能力权限页与对话进度共用）。

原来这张表写在 dashboard_api（角色能力范围可点开）；「对话中枢一步步显示进度」要在各位同事的容器里就地把「用了哪项能力」
换成人话标签（工具名绝不出容器）——同事容器不加载 dashboard_api，所以表搬到这里，dashboard_api 原名 `_TOOL_LABELS` 照旧
从这里取（能力页口径逐字不变）。

只许标准库、零 import（各镜像都带 shared/）。没登记的工具不外显（不泄内部词汇）：
- 能力权限页只认 `TOOL_LABELS`；
- 对话进度认 `TOOL_LABELS` ∪ `PROGRESS_EXTRA_LABELS`（后者是不进能力目录、但对话里会用到的几项），两表都没有 → 统一说「用一项能力」。
三语译文由前端词典给（锁：test_i18n_coverage_1013 / test_progress_steps_1108）。
"""
from __future__ import annotations

# 工具名 → 老板能看懂的能力名（角色能力范围可点开）。没登记的工具不外显（不泄内部词汇）。
TOOL_LABELS: dict[str, str] = {
    "generate_quotation": "生成报价单", "query_product": "查产品", "lookup_price": "查价格",
    "generate_price_list": "生成价目表",
    "generate_talk_track": "销售话术", "generate_combo_proposal": "组合方案",
    "generate_contract": "起草合同", "generate_marketing_ppt": "营销演示",
    "produce_content_batch": "内容工厂",
    "create_short_video": "做短视频", "submit_for_publish": "提交发布审批",   # 内容中心
    "get_video_edit": "查看剪辑描述", "edit_video": "对话剪辑视频", "render_video_edit": "出草稿预览或终版",
    "undo_video_edit": "撤回剪辑",   # 对话剪辑
    "generate_product_image": "产品图", "generate_enterprise_visual": "企业视觉图",
    "deep_research": "深度研究", "delegate_subtasks": "拆解子任务",
    "generate_follow_up_email": "客户跟进邮件", "record_lead": "记录销售线索",
    "analyze_customers": "客户分析", "export_analytics_to_bitable": "分析入台账",
    "list_follow_up_gaps": "客户跟进查漏",
    # 改价通道：老板直办、其他角色落审批
    "set_product_price": "录/改产品价格", "set_agreement_price": "改客户协议价",
    "cancel_price": "取消价格/活动", "set_product_status": "产品上下架",
    "price_history": "查价格记录",
    "renew_agreement": "协议一键续签", "sync_price_ledger": "同步价格台账", "sync_order_ledger": "同步订单台账", "sync_agreement_ledger": "同步协议台账",   # 价格补充/B7
    # 价格补充 组（高级定价）
    "set_price_tiers": "设阶梯价", "set_promo_by_discount": "按折扣录活动价",
    "set_category_promo": "品类活动", "cancel_category_promo": "结束品类活动",
    "set_product_unit": "设计价单位", "set_agreement_min_qty": "协议起订量",
    "record_competitor_price": "记竞品价", "price_competitiveness": "竞品价对比",
    "simulate_price_change": "改价预演",
    "record_follow_up_action": "记录跟进动作", "lookup_customer_by_id": "查客户档案",
    "schedule_customer_visit": "安排客户拜访", "update_customer_profile": "更新客户画像",
    "icp_review": "客群分级盘点", "icp_profile_page": "理想客户画像页",
    "get_customer_profile": "查客户画像", "set_customer_loyalty": "客户分级",
    "vip_customer_brief": "VIP 客户简报", "run_vip_outreach": "VIP 营销提醒",
    "coffee_tools": "客情关怀", "coffee_call": "客情关怀下单",
    "analyze_sales": "销售分析", "analyze_inventory": "库存分析",
    "generate_management_advice": "经营建议", "generate_periodic_report": "周期报表",
    "generate_financial_report": "财务报表",
    "finance_monthly_close": "财务月结",
    "finance_ledger_reconcile": "总账对账",
    "record_market_watch": "记市场观察", "list_market_watch": "查市场观察清单",
    "update_project_progress": "更新项目进度", "list_project_progress": "查项目看板",
    "start_flow": "启动业务流程", "flow_status": "查流程进度", "advance_flow": "推进流程步骤",
    "get_my_goal": "查看长期目标", "update_my_goal": "更新长期目标状态",
    "web_lookup": "联网查公开信息",
    "lookup_crm": "查客户管理系统",       # （进度标签不许出现英文词·锁 test_progress_steps_1108）
    "log_to_crm": "起草写回客户管理系统",  # （只出确认卡）
    "track_shipment": "查快递物流",   # # 天气/新闻/汇率…
    "lucia_query": "查看系统设置", "lucia_action": "操作系统设置",   # 对话里控制系统
    "search_past_chats": "查以前的对话", "recent_chats": "看最近的对话",   # 查以前的对话（只查本人）
    "compute_sandbox": "写程序算数",   # 计算沙箱（隔离计算容器·老板与经理出厂能用）
    "compute_materials": "查可用的材料",   # 计算材料清单（只列本人的）
    "bizview_lookup": "查业务全景",   # 客户 / 订单 / 项目在各系统和渠道里的动静与当前状态
    "team_insight": "查计算结论",   # Aria 交叉销售 / Iris 流失与价值（只读）
    "restore_table_excel": "表格还原成电子表格",   # （保留原表图片·认不准标黄·标签不许带英文）
    "extract_document_fields": "单据拆字段",     # （本人确认后才入台账）
    "check_seal_signature": "查盖章签字",        # （只看有没有·不判真假）
    "read_handwriting": "认手写字",              # （白板拉平·没认准的行标待核对）
    "chart_to_table": "图表还原成数据",          # （只柱状 / 折线·不做 3D）
    "business_alerts": "查经营提醒",             # 异常 / 补货 / 应收 / 比价四栏（确定性算出·只读）
    "voucher_draft": "起草凭证草稿",             # 只起草不记账·不写任何会计软件
    "hold_standup": "召集开会", "screen_resumes": "简历筛选",
    "search_knowledge_base": "查知识库",
    # 小秘的团队工具（权限管控出厂开后进了角色表·能力页要有人话名）
    "list_team": "查看 AI 同事分工", "find_team_assets": "查团队资产", "save_team_asset": "存团队资产",
    # 公司文件只读（MCP 首批）
    "browse_company_files": "浏览公司文件", "search_company_files": "搜索公司文件",
    "view_company_file": "查看公司文件内容",
}

# 只在对话进度里出现、不进能力目录的几项：Esther 的转达三件（老板专属·不在角色能力表里）、Argus 的只读查询与确认卡提议
# （只对老板）。能力权限页不读这张表——加进来不会改变老板看到的能力清单。
PROGRESS_EXTRA_LABELS: dict[str, str] = {
    "check_my_updates": "查看团队新消息",
    "relay_in_group": "拿到团队群里协调",
    "relay_to_team": "私下转给同事",
    "security_overview": "查看安全概况",
    "recent_findings": "查看最近发现的问题",
    "category_detail": "查看问题明细",
    "login_activity": "查看登录情况",
    "data_egress_summary": "查看数据去向",
    "privacy_status": "查看个人信息保护情况",
    "propose_action": "准备确认卡",
}


def progress_label(tool: str) -> str:
    """对话进度用的人话标签；两张表都没有 → 空串（调用方换成统一的「用一项能力」）。"""
    t = str(tool or "")
    return TOOL_LABELS.get(t) or PROGRESS_EXTRA_LABELS.get(t) or ""


def progress_labels() -> frozenset[str]:
    """对话进度里工具类步骤允许出现的全部标签（出口检查用）。"""
    return frozenset(TOOL_LABELS.values()) | frozenset(PROGRESS_EXTRA_LABELS.values())
