"""工具风险四级标注（借鉴③·对标"每个操作分只读/操作/审批/高危"）。

风控从「看钱」升级到「看动作」：每个 Agent 工具标风险档——
  read   只读查询（放行）
  op     常规操作/生成草稿/写台账（放行）
  money  涉钱承诺（报价/合同/真实下单）——放行但留痕；金额审批仍由既有
         APPROVAL_AMOUNT_CNY 阈值逻辑独立承重（本层绝不碰钱路判定）
  danger 高危动作（批量对外触达等）——开关开时只许 boss/manager

开关 FF_TOOL_RISK（runtime_flags·默认关=零行为变化）；开着但认不出角色
（未开 RBAC/无 operator·如定时任务）→ 放行只留痕（绝不误伤系统级任务）。
与价格红线/RBAC 正交：本层只加"动作档位"这一个维度，价格/角色判定原封不动。
完整性锁：白名单里每个工具必须在 TIERS 显式分档（测试钉死·新工具=强制分档）。
"""
from __future__ import annotations

from typing import Any

TIERS: dict[str, str] = {
    # ── read 只读查询 ──
    "query_product": "read", "lookup_price": "read", "get_customer_profile": "read",
    "list_project_progress": "read", "analyze_customers": "read", "analyze_inventory": "read",
    "analyze_sales": "read", "lookup_customer_by_id": "read", "search_knowledge_base": "read",
    "check_my_updates": "read", "list_team": "read", "vip_customer_brief": "read",
    "list_follow_up_gaps": "read", "coffee_tools": "read", "recognize_customer": "read",
    "find_team_assets": "read", "flow_status": "read", "list_market_watch": "read",
    "get_my_goal": "read",  # 长期目标读取
    "web_lookup": "read",  # 联网查公开信息(只读·搜索词护栏在 shared/web_lookup)
    "track_shipment": "read",  # 查快递物流(只读·单号查轨迹·查询在 shared/logistics)
    "lookup_crm": "read",      # 查已同步的 CRM 资料(只读·本机副本)
    "log_to_crm": "op",  # 起草 CRM 回写(只出确认卡·人点确认才写·「先出方案」时不起草)
    # 计算沙箱(程序只在无网无密钥无库的一次性容器里跑·改不了任何业务数据·权限硬闸在 main 的 compute_api)
    "compute_sandbox": "op",
    "compute_materials": "read",   # 计算材料清单（只读·只列本人的）
    "bizview_lookup": "read",      # 业务全景查询（只读·main 按角色过滤）
    "team_insight": "read",        # 计算结论只读（不含价格与金额）
    "lucia_query": "read",  # 对话里查看系统设置(权限在 main 按界面同口径判)
    # 查以前的对话(只读·只查会话本人·认人与范围在 main)：先出方案时也放行
    "search_past_chats": "read", "recent_chats": "read",
    # 单据 / 表格识别：查盖章签字 / 认手写只回文字＝读。表格还原 Excel / 图表还原数据会**出文件**、拆票据字段会**写一份待确
    # 认单据**（都可能走云端扣积分）→ 与价目表（generate_price_list）同档 op：「先出方案」时不执行，只说打算怎么做
    "check_seal_signature": "read", "read_handwriting": "read",
    "restore_table_excel": "op", "extract_document_fields": "op", "chart_to_table": "op",
    # 查经营提醒只读；起草凭证只在本系统里存草稿（不记账·不写任何会计软件）＝ op
    "business_alerts": "read", "voucher_draft": "op",
    "get_video_edit": "read",  # 对话剪辑：读剪辑描述
    # 公司文件只读(MCP 首批)：浏览/搜索/查看·不能改删传
    "browse_company_files": "read", "search_company_files": "read", "view_company_file": "read",
    # ── op 常规操作/生成/写台账 ──
    "route_to_aria": "op", "route_to_iris": "op", "route_to_atlas": "op",
    "route_to_concierge": "op", "update_project_progress": "op", "hold_standup": "op",
    "screen_resumes": "op", "generate_talk_track": "op", "generate_combo_proposal": "op",
    "generate_marketing_ppt": "op", "generate_product_image": "op",
    "produce_content_batch": "op",  # 内容工厂(出稿不对外发送)
    "generate_enterprise_visual": "op", "generate_follow_up_email": "op",
    "record_lead": "op", "record_follow_up_action": "op", "update_customer_profile": "op",
    "icp_review": "op", "icp_profile_page": "op",  # ICP 分级/画像页(纯读+KB写)
    "set_customer_loyalty": "op", "schedule_customer_visit": "op",
    "export_analytics_to_bitable": "op", "sync_agreement_ledger": "op",
    "generate_management_advice": "op", "generate_periodic_report": "op",
    "generate_financial_report": "op", "sync_order_ledger": "op", "record_market_watch": "op",
    "finance_monthly_close": "op", "finance_ledger_reconcile": "op",  # 财务月结/对账(纯读)
    "leave_contact": "op", "relay_to_team": "op", "relay_in_group": "op",
    "list_booking_slots": "read", "book_appointment": "op",   # 客服帮客户预约（只记时间与联系方式）
    "save_team_asset": "op", "lucia_action": "op",  # 对话里操作系统(先出方案时不执行)
    "deep_research": "op", "delegate_subtasks": "op",
    "start_flow": "op", "advance_flow": "op",
    "update_my_goal": "op",  # 长期目标标记complete/blocked(仅动自己目标·非钱非对外)
    "generate_price_list": "op",  # 价目表 PDF(纯读+出文件·不承诺价格·受管制不列)
    "create_short_video": "op",  # 内容中心成片(只写草稿库排队·不对外)
    # 对话剪辑(固定编辑操作改草稿规格/排队出片/撤回·不对外·无命令面)
    "edit_video": "op", "render_video_edit": "op", "undo_video_edit": "op",
    # ── money 涉钱承诺（留痕·金额审批阈值另有既有逻辑承重）──
    "generate_quotation": "money", "generate_contract": "money", "coffee_call": "money",
    # 改价通道：碰价格表=money 留痕；老板直办/其他人落审批在工具内承重
    "set_product_price": "money", "set_agreement_price": "money", "cancel_price": "money",
    "set_product_status": "money",
    "renew_agreement": "money",  # 协议续签：同价插新协议=碰价格表
    "sync_price_ledger": "op",   # 价格台账同步：只搬运·无出厂价
    "price_history": "read",  # 价格记录只读
    # 价格补充 组：碰价格表=money；对比/预演=只读
    "set_price_tiers": "money", "set_promo_by_discount": "money", "set_category_promo": "money",
    "cancel_category_promo": "money", "set_agreement_min_qty": "money",
    "set_product_unit": "op", "record_competitor_price": "op",
    "price_competitiveness": "read", "simulate_price_change": "read",
    # ── danger 高危（批量对外触达真实客户）──
    "run_vip_outreach": "danger",
    # 对外发布审批(内容中心)：工具只落审批单、绝不直接发；仍按「对外」最高档管
    "submit_for_publish": "danger",
}

_DANGER_ALLOWED_ROLES = ("boss", "manager")


def tier_of(tool_name: str) -> str:
    """未登记的工具按 op（CI 完整性锁保证出厂前必已显式分档，这里只是运行时兜底）。"""
    return TIERS.get(tool_name, "op")


def guard(tool_name: str) -> dict[str, Any] | None:
    """分发前的动作风险闸：放行 → None；高危越权 → 友好话术 dict（与 rbac.guard 同形）。"""
    # 「先出方案」：本轮只放行只读（代码强制·不在下方 try 里——这道闸不 fail-open）
    from poc_pharma.shared import plan_mode
    planned = plan_mode.guard(tool_name)
    if planned:
        return planned
    tier = tier_of(tool_name)
    if tier in ("read", "op"):
        return None
    try:
        from poc_pharma.shared.observability import log_decision
        if tier == "money":
            log_decision("money_tool_used", tool=tool_name)
            return None
        # danger：开关关=零变化；开着看角色；认不出角色(定时任务/未开RBAC)=放行只留痕
        from poc_pharma.shared import runtime_flags
        if not runtime_flags.is_on("FF_TOOL_RISK"):
            return None
        from poc_pharma.shared.operator_context import get_operator
        from poc_pharma.shared.rbac import role_of
        op = get_operator() or ""
        role = role_of(op) if op else ""
        if not op or not role or role in _DANGER_ALLOWED_ROLES:
            log_decision("danger_tool_used", tool=tool_name, role=role or "system")
            return None
        log_decision("danger_tool_denied", tool=tool_name, role=role)
        return {
            "risk_denied": True,
            "error": "该操作属于高风险动作，需要管理者本人来执行；请让老板或经理确认后操作。",
        }
    except Exception:  # noqa: BLE001 - 风险层故障绝不拦断业务（RBAC/价格红线独立承重）
        return None
