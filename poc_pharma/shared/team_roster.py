"""AI 同事花名册——全系统一处定义（L 路）。

为什么要一处定义：网页对话中枢的分诊花名册（dashboard_api._ROSTER）、Esther 的 list_team、Nova 的 route_to_* 描述、五
份人设提示词里的「团队花名册」段，原来各写各的——分诊表把「简历筛选」写给 Aria，而简历工具只在 Nova 手里（老板被踢皮球）；
短视频/剪辑/价目表/改价/公司文件只读这些新能力也没人补。现在：
- 能力词在这里登记，并写明它背后的工具名（None=由代码/人设承接、不对应单个工具）；
- `dispatch_roster()` 给网页分诊、`team_list()` 给 Esther——程序化引用；
- route_to_* 描述与人设 .txt 是静态文本（.txt 经中央投射给所有客户，改它=改人设配置），由锁测试
  `tests/unit/test_team_roster.py` 核对：每条能力背后的工具真在对应同事的工具面里、各处都写了本表的关键能力词（CORE）、
  分诊表/list_team 与本表逐字节一致。行业中性（「项目是什么」）：这里只写能力，不写任何行业/品类/客户名。
"""
from __future__ import annotations

# key → (显示名, 职务)。显示名=英文名（飞书侧兼容中文昵称）。
NAMES: dict[str, tuple[str, str]] = {
    "sales": ("Aria", "销售助理"),
    "client": ("Iris", "客户管家"),
    "cockpit": ("Atlas", "经营驾驶舱"),
    "concierge": ("Ann", "AI 客服"),
    "secretary": ("Esther", "私人秘书"),
    "orchestrator": ("Nova", "中控调度"),
}

# key → ((能力词, 背后的工具名或 None), ...)。顺序=分诊表/介绍里的顺序。
SKILLS: dict[str, tuple[tuple[str, str | None], ...]] = {
    "sales": (
        ("报价单", "generate_quotation"),
        ("这一单再让价/特批折扣(带折扣重新出报价单)", "generate_quotation"),   # 不是长期协议价（那是 Iris）
        ("查产品/查价", "query_product"),
        ("推广话术", "generate_talk_track"),
        ("跟进话术", "generate_talk_track"),   # 原分诊表就有：Iris 自己都说这是 Aria 的专长
        ("产品组合", "generate_combo_proposal"),
        ("合同", "generate_contract"),
        ("产品图", "generate_product_image"),
        ("PPT", "generate_marketing_ppt"),
        ("企业海报与招商路演物料", "generate_enterprise_visual"),
        ("批量文案", "produce_content_batch"),
        ("价目表", "generate_price_list"),
        ("短视频(用素材库里的素材成片)", "create_short_video"),
        ("剪辑(改镜头/字幕/速度/画幅/帧率·出预览与终版)", "edit_video"),
        ("提交对外发布审批", "submit_for_publish"),
    ),
    "client": (
        ("客户跟进", "record_follow_up_action"),
        ("线索", "record_lead"),
        ("客户分析", "analyze_customers"),
        ("客户总数与VIP统计/客户名单", "analyze_customers"),
        ("客户画像", "update_customer_profile"),
        ("拜访安排", "schedule_customer_visit"),
        ("改价/活动价", "set_product_price"),
        ("协议价", "set_agreement_price"),
        ("上下架", "set_product_status"),
        ("协议续签(老板直办·其他人落审批)", "renew_agreement"),
        ("名片/营业执照拆字段建档(本人确认后入台账)", "extract_document_fields"),
    ),
    "cockpit": (
        ("库存", "analyze_inventory"),
        ("经营分析", "generate_management_advice"),
        ("业绩/销售额/营收(本月·上月对比)", "analyze_sales"),
        ("周月季报", "generate_periodic_report"),
        ("财务月结对账", "finance_monthly_close"),
        ("市场调研", "deep_research"),
        ("竞品动态", "record_market_watch"),
        ("机会池", "list_market_watch"),
        ("记市场观察", "record_market_watch"),
        ("竞品价对比与改价预演", "price_competitiveness"),
        ("公司文件服务器与云存储里找文件看文件(只读·限老板和经理)", "browse_company_files"),
        ("表格照片/扫描件还原成 Excel(保留原表图片·认不准的标黄)", "restore_table_excel"),
        ("发票/送货单/快递单/对账单拆字段(本人确认后入台账)", "extract_document_fields"),
        ("合同有没有盖章签字(只看有没有·不判真假)", "check_seal_signature"),
        ("手写笔记/白板照片认字(没认准的行标待核对)", "read_handwriting"),
        ("柱状图/折线图截图还原成数据表", "chart_to_table"),
    ),
    "concierge": (
        ("外部客户的产品咨询", "query_product"),
        ("服务问答", "search_knowledge_base"),
        ("知识库", "search_knowledge_base"),
        ("外部客户留资与线索", "leave_contact"),
    ),
    "secretary": (
        ("转达团队", "relay_in_group"),
        ("进展收拢", "check_my_updates"),
        ("介绍团队", "list_team"),
        ("团队资产", "find_team_assets"),
    ),
    "orchestrator": (
        ("项目进度", "update_project_progress"),
        ("开会", "hold_standup"),
        ("简历快评", "screen_resumes"),
        ("业务流程(交付协同/新客户开发)", "start_flow"),
        ("无法归类或需要多人协作的综合事务", None),
    ),
}

# 每位同事在【每一处花名册】都必须写到的关键能力词——锁测试逐处核对（route_to_* 描述、分诊表、
# list_team、三份 worker 人设的花名册段、Esther 人设的团队段、Nova 人设的协同对象段）。
# 只挑最能定位职责归属的词，措辞留给各处自己（不堆规则）。
CORE: dict[str, tuple[str, ...]] = {
    "sales": ("报价", "合同", "短视频", "价目表"),
    "client": ("客户", "跟进", "改价", "协议价"),
    "cockpit": ("库存", "经营", "市场调研", "公司文件"),
    "concierge": ("客服",),
    "secretary": ("转达",),
    "orchestrator": ("项目进度", "简历快评"),
}

_DISPATCH_ORDER = ("sales", "client", "cockpit", "concierge", "secretary", "orchestrator")

# 只对老板的同事（Argus 安全与隐私值守）：**不进**分诊花名册、Esther 的 list_team、其他同事的人设——员工看不到它、不能把
# 活派给它；它只在老板的 Dashboard「安全值守」页、通知中心与它自己的飞书私聊里出现。显示名映射（后端
# notify_format._AGENT_NAMES / 前端 notifyFormat.ts AGENT_NAMES / AgentPixel）按这里同步（锁在 test_v1105_argus_core）。
BOSS_ONLY: dict[str, tuple[str, str]] = {
    "argus": ("Argus", "安全值守"),
}


def display_names() -> dict[str, str]:
    """全部 AI 同事（含只对老板的）代号 → 显示名。"""
    out = {k: v[0] for k, v in NAMES.items()}
    out.update({k: v[0] for k, v in BOSS_ONLY.items()})
    return out


def skills(key: str) -> list[str]:
    """某位同事的能力词清单（去重保序）。"""
    out: list[str] = []
    for word, _tool in SKILLS.get(key, ()):
        if word not in out:
            out.append(word)
    return out


def skills_text(key: str, sep: str = "/") -> str:
    return sep.join(skills(key))


def dispatch_roster() -> str:
    """网页对话中枢任务分拣用的一行花名册：`sales=Aria(销售助理:报价单/...); client=Iris(...); ...`。"""
    parts = []
    for k in _DISPATCH_ORDER:
        name, title = NAMES[k]
        parts.append(f"{k}={name}({title}:{skills_text(k)})")
    return "; ".join(parts)


def team_list(exclude: tuple[str, ...] = ("secretary",)) -> list[dict[str, str]]:
    """Esther `list_team` 用：不含她自己；Nova 标「默认」（拿不准转给谁时的落点）。"""
    out: list[dict[str, str]] = []
    for k in ("orchestrator", "sales", "client", "cockpit", "concierge"):
        if k in exclude:
            continue
        name, title = NAMES[k]
        head = "中控/分诊·统筹协调（默认）" if k == "orchestrator" else title
        out.append({"key": k, "name": name, "role": f"{head}：{skills_text(k)}"})
    return out


__all__ = ["BOSS_ONLY", "CORE", "NAMES", "SKILLS", "dispatch_roster", "display_names", "skills", "skills_text", "team_list"]
