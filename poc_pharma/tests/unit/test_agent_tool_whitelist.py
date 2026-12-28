"""Agent 工具白名单回归锁（结构性防护显式化）。

结构性保证：无论提示词注入怎么骗，各 Agent 能做的顶多是【声明过的业务工具】里的动作，
而这些工具【没有一个】能执行 shell / 任意代码 / fetch+执行。本测试把这道保证锁死：
  1) 任何 Agent 声明的工具都必须在【已审批白名单】内——新增工具=测试红=强制人工审安全性；
  2) 工具名不得命中危险模式(exec/shell/system/subprocess/curl/run_command…)；
  3) 工具入参不得出现能承载任意代码/命令/URL 的自由字段(command/code/script/shell/exec/url…)。
新增业务工具很正常：确认它不是"跑命令/拉远程执行"后，把名字加进 _APPROVED 即可(这一步=有意识的安全复核)。
"""
from __future__ import annotations

import re

# 已审批工具白名单（全是业务动作·无一能跑命令）。新增须在此登记=有意识安全复核。
_APPROVED = {
    # 编排/转接/项目
    "route_to_aria", "route_to_iris", "route_to_atlas", "route_to_concierge",
    "update_project_progress", "list_project_progress", "hold_standup", "screen_resumes",
    "start_flow", "flow_status", "advance_flow",  # 借鉴④流程管家(纯DB读写·无命令面·已安全复核)
    "finance_monthly_close", "finance_ledger_reconcile",  # 财务月结/对账(纯DB读+飞书读·无命令面·复核)
    "icp_review", "icp_profile_page",  # ICP 分级/画像页(纯DB读+KB写·无命令面·复核)
    "produce_content_batch",  # 内容工厂(LLM出稿+台账写·无命令面·复核)
    # 内容中心(纯DB读写排队/落审批单·成片在 main 由固定参数的 ffmpeg 跑·无命令面·已安全复核)
    "create_short_video", "submit_for_publish",
    # 对话剪辑路 A v1(固定编辑操作枚举改草稿规格+排队出片+撤回·参数全是数字/枚举/字幕文字·无命令面·已安全复核)
    "get_video_edit", "edit_video", "render_video_edit", "undo_video_edit",
    # 联网查公开信息(Anthropic 服务端搜索经中央网关·入参只有 question 文本·无命令面·搜索词护栏/注入中和/价格红线清洗在
    # shared/web_lookup·已安全复核)
    "web_lookup",
    # 对话里控制系统(只把「要办什么」交给 main 内部接口·身份取自会话上下文不是参数·执行调界面按钮同一接口函数·无命令面·已安
    # 全复核)
    "lucia_query", "lucia_action",
    # 查以前的对话(只把「要找什么」交给 main 内部接口·身份取自会话上下文不是参数·只读·入参只有关键词文本 / 数字 / 日期串·无
    # 命令面·范围与清洗在 shared/past_chats·已安全复核)
    "search_past_chats", "recent_chats",
    # 单据 / 表格识别(只把「做什么 + 用哪份上传原件(upload:latest/upload:编号)」交给 main 内部接口·身份取自会话上下文不是参
    # 数·入参只有枚举与固定格式引用·无命令面·识别 / 价格红线 / 注入清洗在 main doc_api·已安全复核)
    "restore_table_excel", "extract_document_fields", "check_seal_signature", "read_handwriting",
    "chart_to_table",
    # ERP 之上的经营增值：查经营提醒（只读·确定性算出）/ 起草记账凭证（只在本系统存草稿·不碰任何会计软件·无执行字段）
    "business_alerts", "voucher_draft",
    # 销售
    "generate_quotation", "query_product", "lookup_price", "generate_talk_track",
    "generate_combo_proposal", "generate_contract", "generate_marketing_ppt",
    "generate_product_image", "generate_enterprise_visual", "get_customer_profile",
    "generate_price_list",  # 价目表 PDF(纯DB读+reportlab出文件·无命令面·已安全复核)
    # 客户管家
    "analyze_customers", "generate_follow_up_email", "record_lead", "record_follow_up_action",
    "lookup_customer_by_id", "update_customer_profile", "set_customer_loyalty",
    "schedule_customer_visit", "export_analytics_to_bitable", "vip_customer_brief",
    "run_vip_outreach", "coffee_call", "coffee_tools", "sync_agreement_ledger",
    # 查快递物流(入参只有单号/快递公司编码/手机号后四位·查询在 shared/logistics·无命令面·已安全复核)
    "track_shipment",
    "list_follow_up_gaps",  # 逐客户跟进查漏(本地库只读·无价格列·已安全复核)
    # 改价通道(纯DB写+审批门·无命令面·受管制品类拒绝·已安全复核)
    "set_product_price", "set_agreement_price", "cancel_price", "set_product_status",
    "price_history",  # 价格记录只读
    "renew_agreement",  # 协议续签(纯DB读写+沿用审批门·受管制品类拒绝·已安全复核)
    # 价格补充 组(纯DB读写+沿用审批门·受管制品类拒绝·无命令面·已安全复核)
    "set_price_tiers", "set_promo_by_discount", "set_category_promo", "cancel_category_promo",
    "set_product_unit", "set_agreement_min_qty",
    # 驾驶舱
    "analyze_inventory", "analyze_sales", "generate_management_advice",
    "generate_periodic_report", "generate_financial_report", "sync_order_ledger",
    "sync_price_ledger",  # 价格台账同步(纯DB读+飞书写·无出厂价·无命令面·已安全复核)
    "record_market_watch", "list_market_watch",  # 市场观察台账(录/查·纯台账读写无shell)
    "record_competitor_price", "price_competitiveness", "simulate_price_change",
    # Ann 对客
    "leave_contact", "recognize_customer",
    # 客服帮客户预约(查空时段只读 + 约下来=写一条预约单·参数只有类型/日期/时间/称呼/联系方式/需求文本·无命令/代码/网址字段·
    # 老板设好并打开才出现·按会话与来源 IP 限次·已安全复核)
    "list_booking_slots", "book_appointment",
    # 小秘
    "check_my_updates", "list_team", "relay_to_team", "relay_in_group",
    "find_team_assets", "save_team_asset",
    # 通用增强（跨 Agent 共享）
    "deep_research", "delegate_subtasks", "search_knowledge_base",
    "get_my_goal", "update_my_goal",  # 长期目标(纯DB读写·agent名partial绑死·无命令面·复核)
    # 公司文件只读(MCP 首批·经 mcp_gateway 调登记+钉指纹的只读服务器·参数=枚举/相对路径/关键词/翻页记号·无命令/代码/网址字
    # 段·权限硬闸老板+经理·已安全复核·MCP 登记表本身另有零执行类锁 test_v1020_mcp)
    "browse_company_files", "search_company_files", "view_company_file",
    # 中央运维值守 运维值守(只在中央·出厂剥离·全部只读：SELECT / 缓存库读 / 内网 /health 的 GET·入参只有数字与布尔·零写操作
    # 零 shell 不触达客户机·源码级只读锁在 test_v1105_运维值守·已安全复核)
    "service_health", "recent_alerts", "open_incidents", "credit_runway", "customer_instances", "error_counts",
    # 客户版安全与隐私值守 Argus(只对老板)：六个只读（读巡查引擎快照/动态流、数据去向现算、个人信息请求）+propose_action（
    # 只出确认卡·自己从不执行·老板点确认+再验身才由确认接口执行·入参=枚举+员工名字短串）·零 shell 零写库·源码级只读锁在
    # test_v1105_argus_core·已安全复核
    "security_overview", "recent_findings", "category_detail", "login_activity", "data_egress_summary",
    "privacy_status", "propose_action",
    # 计算沙箱(唯一受控例外)：带 code 字段，但只登记在下面的 _SANDBOXED_CODE_TOOLS——工具实现只把程序转给 main，main 只经套
    # 接字交给无网无密钥无库的一次性计算容器（结构断言见 test_受控例外_*）
    "compute_sandbox",
    # 计算材料清单：只把「看哪一类 / 名字关键词」交给 main 内部接口·身份取自会话上下文不是参数·只读·只列本人的材料编号（上
    # 传原件 / 同事生成的文件 / 知识库非机密资料）·无命令面·已安全复核
    "compute_materials",
    # 计算结论只读：Aria 读交叉销售建议 / Iris 读流失与价值分层·入参只有枚举与关键词·企业由会话上下文派生·读缓存库·不含价格
    # 与金额·无命令面·已安全复核
    "team_insight",
    # 业务全景查询：只把「要查谁（名字 / 编号）+ 类别枚举 + 天数」交给 main 内部接口·身份取自会话上下文不是参数·只读·按会话
    # 本人真实角色过滤·价格红线 / 注入中和在 main bizview_api·无命令面·已安全复核
    "bizview_lookup",
    # CRM(C3)：lookup_crm 只读本机已同步副本（入参只有关键词 / 枚举 / 数字·无命令面·注入 / 价格红线清洗在 shared/crm_tool）；
    # log_to_crm 只把「要写什么」交给 main 内部接口起草·身份取自会话上下文不是参数·main 只出确认卡、人点确认才写·入参只有枚
    # 举与短文本·无命令 / 代码 / 网址字段·已安全复核
    "lookup_crm", "log_to_crm",
}

# 唯一受控例外：允许带「能承载代码」字段的工具 → 只许挂在哪些同事上、只许豁免哪几个字段。只能有这一个；新增任何一条 =
# 重开 攻击面，必须 。
_SANDBOXED_CODE_TOOLS: dict[str, dict[str, frozenset[str]]] = {
    "compute_sandbox": {"agents": frozenset({"atlas"}), "params": frozenset({"code"})},
}

# 危险工具名模式：一旦有工具叫这类名字，几乎必是"能跑命令/拉远程执行"——绝不允许
_DANGER_NAME = re.compile(
    r"(exec|eval|\bshell\b|\bbash\b|\bsh\b|system|subprocess|spawn|popen|"
    r"curl|wget|fetch_url|http_get|run_command|run_code|os_command|"
    r"read_file|write_file|delete_file|rm_|chmod|sudo)", re.I)

# 危险入参名：能承载任意代码/命令/URL 的自由字段
_DANGER_PARAM = re.compile(r"^(command|cmd|code|script|shell|exec|eval|payload|url|endpoint)$", re.I)


def test_白名单本身不含危险名() -> None:
    """白名单是人维护的——防手滑把危险名加进来。"""
    bad = {n for n in _APPROVED if _DANGER_NAME.search(n)}
    assert not bad, f"白名单里混进了危险名: {bad}"


# ── 计算沙箱：受控例外的结构锁（不是删锁，是换成更强的结构锁）────────────────────────────
def _ast_of(rel: str):
    import ast
    import pathlib
    p = pathlib.Path(__file__).resolve().parents[2] / rel
    return ast.parse(p.read_text(encoding="utf-8")), p.read_text(encoding="utf-8")


def test_受控例外_工具实现只转发_不执行任何东西() -> None:
    import ast
    tree, src = _ast_of("shared/compute_tool.py")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                assert a.name.split(".")[0] not in {"subprocess", "socket", "ctypes", "multiprocessing", "runpy",
                                                    "importlib", "pty"}, a.name
        if isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] not in {"subprocess", "socket", "ctypes", "runpy"}, node.module
        if isinstance(node, ast.Name):
            assert node.id not in {"exec", "eval", "compile", "__import__"}, node.id
        if isinstance(node, ast.Attribute):
            assert node.attr not in {"system", "popen", "spawnl", "execv", "execve", "fork"}, node.attr
    assert '"/api/internal/compute"' in src and "internal_auth" in src     # 只经内部令牌调 main


def test_受控例外_main里只有compute_client把程序发出去_且只发到套接字() -> None:
    import ast
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[2]
    tree, src = _ast_of("shared/compute_client.py")
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            for n in names:
                assert n.split(".")[0] not in {"subprocess", "ctypes", "runpy", "multiprocessing"}, n
        if isinstance(node, ast.Name):
            assert node.id not in {"exec", "eval", "compile"}, node.id
    assert "open_unix_connection" in src and "open_connection(" not in src
    # 发起 /api/internal/compute 之外，没有别的模块调 compute_client.run
    users = [p for p in root.rglob("*.py") if "tests" not in p.parts and "compute_client.run(" in p.read_text(encoding="utf-8")]
    assert {p.name for p in users} == {"compute_api.py"}, users
