"""Agent 能力权限分级（RBAC——SOC2 CC6.x 最小权限）。

第 2 层权限：员工(以飞书 open_id 标识)能让 Agent 执行哪些工具。和飞书自带的组织架构/成员
权限(第 1 层 OA：能进哪个群、看哪个云文档)正交——本层管「能不能让 Aria 出合同 / 让 Atlas
看经营数据」，这是业务能力，飞书通讯录管不了，必须我们自己控。

定位铁律：运行时权限判断只用本模块的角色表，**绝不实时调飞书通讯录(contact) API**——AI 与权限
都攥在自己手里，飞书只当套件。成员→角色名单可一次性从飞书导入做初始值，但判定永远走这里。

数据流：复用 operator_context( )——飞书 sender open_id 经 /ask 透传进 contextvar，本模块 get_operator() 读出 → 查角色 →
判定工具放不放行。不改 4 Agent 的 ask 签名。

三条放行边界(正交于价格红线/风控两层——即使本层失效，Rx 价仍 0、大额仍走审批)：
- FF_RBAC 关：全旁路，行为同上线前。**出厂默认已改为开**（关着时员工让 Atlas 出财务报表、销售分析都能拿到）；老板可在
  「权限开关」里关，env 显式 FF_RBAC=0 仍优先。
- 空 operator(定时任务/晨会/无 sender)：放行——不是员工越权场景。
- 未知成员：落 RBAC_DEFAULT_ROLE(默认 default=只读)。

接入点：各 worker run_tool / Nova run_project_tool 开头 guard(tool_name)；route_to_* 不拦
(那是编排转发，真正的能力在 worker 执行时按发起人角色拦)。
"""

from __future__ import annotations

import json
import os

from poc_pharma.shared.operator_context import get_operator, get_web_uid

# ── 工具按 Agent 归组（工具名跨 Agent 唯一）──
_SALES = frozenset({
    "generate_quotation", "query_product", "lookup_price", "generate_talk_track",
    "generate_combo_proposal", "generate_contract", "generate_marketing_ppt",
    "produce_content_batch",  # 内容工厂批量出稿(合规双闸)
    "create_short_video", "submit_for_publish",  # 内容中心：做短视频/提交发布审批(只提交不发布)
    # 对话剪辑：读/改剪辑描述·出草稿预览或终版·撤回(只改自己能编辑的草稿·不提交不发布)
    "get_video_edit", "edit_video", "render_video_edit", "undo_video_edit",
    "generate_product_image", "generate_enterprise_visual",
    "deep_research",  # 深度研究(跨多篇综合·复杂才用)
    "delegate_subtasks",  # 子Agent(拆活小助手)
    "generate_price_list",  # 价目表 PDF(价格补充·出厂价不列·受管制只回条数)
})
_CLIENT = frozenset({
    "generate_follow_up_email", "record_lead", "analyze_customers",
    "export_analytics_to_bitable", "record_follow_up_action", "lookup_customer_by_id",
    "schedule_customer_visit", "update_customer_profile", "get_customer_profile",
    "set_customer_loyalty", "vip_customer_brief",  # VIP 建档分级 + 专属服务简报
    "run_vip_outreach",  # VIP/老客定时营销外呼(团购/活动/回访·提醒销售)
    "list_follow_up_gaps",  # 逐客户跟进查漏(明细·无价格列·价格红线正交)
    "track_shipment",  # 查快递物流（单号查轨迹·无价格无经营数据）
    "icp_review", "icp_profile_page",  # ICP 客群分级/画像页(显性规则·单据级金额)
    "coffee_tools", "coffee_call",  # 给客户点咖啡(客情；碰真钱另有人点头+限额闸)
    "deep_research",  # 深度研究
    "delegate_subtasks",  # 子Agent
})
_COCKPIT = frozenset({
    "analyze_sales", "analyze_inventory", "generate_management_advice",
    "generate_periodic_report", "generate_financial_report",  # 财务报表(boss/manager)
    "finance_monthly_close", "finance_ledger_reconcile",  # 财务月结/总账对账(财务分析批·同组)
    "record_market_watch", "list_market_watch",  # 市场观察台账
    "sync_price_ledger",  # 价格台账同步(无出厂价·受管制品类整行不进)
    # 销售订单台账同步（原来不在任何角色表里，权限管控默认开后经理也用不了）：全公司订单号/客户/成交额整批写进飞书表＝经营
    # 数据（老板+经理），与能力设置「经营数据与报表」同组；定时任务无身份照常放行
    "sync_order_ledger",
    # 价格补充 组：改价预演(只读)·受管制品类拒绝
    "record_competitor_price", "price_competitiveness", "simulate_price_change",
    "deep_research",  # 深度研究
    "delegate_subtasks",  # 子Agent
    # ERP 之上的经营增值：查经营提醒四栏（经营数据）/ 起草记账凭证（只起草·能力「凭证起草」）——出厂老板 + 经理
    "business_alerts", "voucher_draft",
})
_PROJECT = frozenset({"update_project_progress", "list_project_progress", "hold_standup"})
# 业务流程管家（借鉴④）：启动/人工推进=业务角色；查进度=只读级
_FLOW = frozenset({"start_flow", "advance_flow"})
_HR = frozenset({"screen_resumes"})  # HR 简历筛选（boss/manager/hr 可用）
# 基础只读：查产品 / 查价(价格红线仍兜 Rx 0 价) / 查客户 / 看项目看板 / 查知识库。无任何写/生成/经营数据。
_READONLY = frozenset({
    "query_product", "lookup_price", "lookup_customer_by_id",
    "list_project_progress", "search_knowledge_base", "flow_status",
    "get_my_goal",   # 长期目标读取（漏登记=FF_RBAC 开时员工全被拦）
    "web_lookup",    # 联网查公开信息（天气/新闻/汇率…·人人可用·搜索词不带公司数据）
    # 对话里控制系统：工具层人人可用，**真正的权限在 main 按界面按钮同一套守卫判**（sys_actions_api）
    "lucia_query", "lucia_action",
    # （权限管控出厂改开）：小秘的两个只读工具原来不在任何角色表里——开了就全员被拦。花名册（AI 同事介绍）与团队资产查找（模
    # 板/话术复用·设计上就是全员可用）。
    "list_team", "find_team_assets",
    # 查以前的对话：人人可用——只查得到**会话本人**自己的对话中枢对话（认人与范围在 main·past_chats_api）
    "search_past_chats", "recent_chats",
    # 单据 / 表格识别：人人可用——只读得到**会话本人**在这段对话里上传的原件（认人与范围在 main·doc_api）；拆出的字段要本人
    # 在「单据识别」页确认后才入台账（入台账的权限在 doc_api 另判）
    "restore_table_excel", "extract_document_fields", "check_seal_signature", "read_handwriting",
    "chart_to_table",
    # 业务全景查询：人人可用——main 那头按会话本人的真实角色过滤（老板 / 经理全部·员工只自己负责的客户·金额价格只给老板 / 经
    # 理）；老板可在能力权限「业务全景」里按角色 / 按人关
    "bizview_lookup",
})
# 往团队资产库里攒东西（产出方用）：经理 / 销售 / 运营。只读员工与 HR 不给。
_ASSET_WRITE = frozenset({"save_team_asset"})
# 计算结论只读（Aria 交叉销售 / Iris 流失与价值分层·不含价格与金额）：里面有本企业客户名与流失风险——审计 / ：原来放在人
# 人可用的 _READONLY（HR / 只读员工也能看、老板关不掉）；现在只给销售 / 运营 / 经理（老板全放行），并归进能力「客户资料
# 与跟进」（capability_policy·老板可按角色 / 按人关）
_INSIGHT_READ = frozenset({"team_insight"})
# CRM（查已同步的资料 / 起草回写·只出确认卡）——归能力「客户资料与跟进」；出厂销售 / 运营 / 经理（老板全放行），只读员工
# 与 HR 不给（CRM 里有客户联系人与商机金额）。main 的 /api/internal/crm 起草时另有不看 FF_RBAC 的独立能力硬闸。
_CRM = frozenset({"lookup_crm", "log_to_crm"})

_ALL = "*"  # boss 全放行哨兵

# 海外通道陌生人的只读身份（channels/router 在 CHANNEL_STAFF_UNBOUND=readonly 时发的「通道名:16 位哈希」）。原来这种身
# 份走普通 RBAC——权限管控（FF_RBAC）关着时 can_use 一律放行=全世界任何一个WhatsApp/Telegram 号都能让 AI 团队出合同、看
# 经营数据、建审批单。现在：这类身份**永远**按只读判，不看 FF_RBAC、不看老板的能力勾选（那是给自己员工设的），只读集合
# 里再去掉「对话里操作系统」。通道名单统一从 im_channels 取（钉钉 / LINE / Zalo / Slack / Teams 的陌生人同样恒只读）
from poc_pharma.shared.im_channels import STRANGER_RE as _STRANGER_RE  # noqa: E402

# 查以前的对话也去掉：陌生人的会话号本来就不是对话中枢，main 那头也会拒——这里再加一道计算结论也去掉：里面有本企业的客户
# 名与流失风险——陌生人绝不能看
_STRANGER_TOOLS = _READONLY - {"lucia_action", "search_past_chats", "recent_chats", "team_insight", "bizview_lookup"}


def is_stranger_readonly(key: str | None = None) -> bool:
    """当前（或给定）发起人是不是海外通道陌生人的只读身份。"""
    k = subject_key() if key is None else str(key or "")
    return bool(_STRANGER_RE.match(k))

# 角色 → 允许的工具集（"*"=全部）。改这里即调权限边界；新增工具记得归类。
ROLE_TOOLS: dict[str, frozenset[str] | str] = {
    "boss": _ALL,                                                       # 老板：全部
    # 经理(高管)：经营数据+项目+查（ay58 确认：经营数据可见范围=boss+manager）
    "manager": _COCKPIT | _PROJECT | _FLOW | _READONLY | _HR | _ASSET_WRITE | _INSIGHT_READ | _CRM
    | frozenset({"analyze_customers", "get_customer_profile", "list_follow_up_gaps",
                 "track_shipment",   # 查快递物流
                 "update_my_goal",   # 目标标记=管理动作（boss 全放行天然含）
                 # 改价通道：经理可发起但落审批单、老板批准才生效（工具内二次把关）
                 "set_product_price", "set_agreement_price", "cancel_price",
                 "set_product_status", "price_history",
                 "renew_agreement",   # 协议续签：同协议价口径·经理发起落审批
                 # 价格补充 组：同改价通道口径·经理发起落审批、老板批准才生效
                 "set_price_tiers", "set_promo_by_discount", "set_category_promo",
                 "cancel_category_promo", "set_product_unit", "set_agreement_min_qty",
                 # 公司文件只读（MCP 首批）：与服务器文件夹导入同口径＝老板 + 经理；工具内另有不看 FF_RBAC 的硬闸（
                 # shared/mcp_gateway.call）
                 "browse_company_files", "search_company_files", "view_company_file",
                 # 客户协议台账同步（Iris·原来不在任何角色表里）：全部客户的协议价整批写进飞书表（受管制品类留空）＝价格与经营数据，归老
                 # 板 + 经理，与能力设置「经营数据与报表」同组；销售/运营不给
                 "sync_agreement_ledger",
                 # 计算沙箱（只挂 Atlas）：写程序算数＝老板 + 经理出厂能用，其他角色不能用；老板可在能力权限里按人开（能力项 compute）。
                 # main 的 compute_api 另有不看 FF_RBAC 的独立硬闸（同一口径）
                 "compute_sandbox", "compute_materials"}),
    # 销售：销售全套 + 客户跟进 + 拜访 + 画像 + VIP + 客情(咖啡) + 人人都有的只读基础。（权限管控出厂改开）：原来销售没并
    # _READONLY——查知识库/项目看板/流程进度/自己的目标都会被拦（只补了联网查与对话里查看/操作系统三项）。现在整组并进来，以
    # 后 _READONLY 加东西销售自动跟上。
    "sales": _SALES | _READONLY | _ASSET_WRITE | _INSIGHT_READ | _CRM | frozenset({
        "record_lead", "record_follow_up_action", "generate_follow_up_email",
        "lookup_customer_by_id", "schedule_customer_visit",
        "update_customer_profile", "get_customer_profile",
        "set_customer_loyalty", "vip_customer_brief", "list_follow_up_gaps",
        "coffee_tools", "coffee_call", "start_flow", "advance_flow",
        "track_shipment",   # 查快递物流
    }),
    "ops": _CLIENT | _PROJECT | _FLOW | _READONLY | _ASSET_WRITE | _INSIGHT_READ | _CRM,   # 运营：客户管家 + 项目
    "hr": _HR | _READONLY,                                             # HR：简历筛选 + 只读
    "default": _READONLY,                                              # 未知/基础员工：只读
}


def _enabled() -> bool:
    # 改为运行时开关(老板 Dashboard 可控·Redis 跨进程)；Redis 没设过→回落环境变量。
    from poc_pharma.shared import runtime_flags
    return runtime_flags.is_on("FF_RBAC")


# Dashboard「权限开关」写入的系统白名单（权限走系统白名单 + Dashboard 开关，不以飞书台账为源）。运行时**最高优先**——
# Dashboard 设的角色永远压过台账与环境变量，由shared/rbac_admin.py 管理(set_role/revoke/list_roster + 本地持久化)。
# Dashboard 直接调那里。
_ADMIN_ROLES: dict[str, str] = {}

# open_id → 展示名（Dashboard 设角色时顺手登记）。员工监控板/花名册显示用——身份用我们自己白名单里的名字，**绝不实时调飞
# 书通讯录(contact) API**。由 rbac_admin 维护。
_MEMBER_NAMES: dict[str, str] = {}

# 进程内角色缓存：旧的飞书「员工权限台账」来源（现已降级为可选/将弃用，优先级低于Dashboard 白名单）。不填台账也完全不影
# 响——系统白名单才是权威。
_ROLE_CACHE: dict[str, str] = {}

# 注册员工角色缓存（P1-e）：来自 app_users——员工网页注册 + 老板审批分配角色 + 飞书认领绑定 open_id 后，open_id→角色 自
# 动入此缓存（我们自己的库，非飞书通讯录）。优先级在台账/env 之上、Dashboard 白名单之下（手动改仍最高）。由
# refresh_roles_from_app_users() 周期刷新 + 绑定即刷。
_USER_ROLES: dict[str, str] = {}

# 已停用账号（老板在「员工与权限」里停用离职员工）：open_id 与 web:{user_id} 两把键。由 refresh_roles_from_app_users()
# 一并维护；service_base /ask 入口据此直接回绝（飞书/网页/绑定通道同一咽喉）。
_DISABLED: set[str] = set()

# 已绑定的飞书 open_id → 绑定所经的应用 app_id（空=老绑定没记）。由 refresh_roles_from_app_users 维护。
_BIND_APP: dict[str, str] = {}


def bind_app_of(open_id: str) -> str:
    """这个 open_id 属于哪个飞书应用（绑定时记的）；不知道 → ""。"""
    return _BIND_APP.get(str(open_id or ""), "")


def _env_boss_ids() -> dict[str, str]:
    """装机时配好的老板身份（WorkBuddy / 微信等秘书对接用的代办身份）→ boss，**只在秘书对接请求里认**（
    caller_identity.bridge_boss_ids·原来所有 role_of 都认——飞书「批准 N」、出厂价、全部工具、Esther 转达与读消息·存量
    客户这里填的常是人类秘书本人，那个人在飞书里就成了老板）。最低优先级：账号表/白名单里有这个 open_id 就以那边为准。
    飞书里认老板靠账号表 + union_id 换算。"""
    try:
        from poc_pharma.shared import caller_identity
        return dict.fromkeys(caller_identity.bridge_boss_ids(), "boss")
    except Exception:  # noqa: BLE001
        return {}


def _env_members() -> dict[str, str]:
    """环境变量 RBAC_MEMBERS=JSON 的 open_id→角色 映射（兜底来源）。解析失败/非 dict → 空。"""
    raw = os.getenv("RBAC_MEMBERS", "").strip()
    if not raw:
        return _env_boss_ids()
    try:
        data = json.loads(raw)
        members = {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
        return {**_env_boss_ids(), **members}
    except Exception:
        return _env_boss_ids()


def _members() -> dict[str, str]:
    """open_id → 角色。优先级：Dashboard 白名单(权威) > 注册员工(app_users) > 飞书台账(旧) > 环境变量。

    合并而非覆盖：高优先级覆盖低优先级的同 open_id。注册员工(网页注册+老板审批+飞书绑定)自动入册；在 Dashboard 手动改
    角色永远压过一切；台账/env 仅兜底。
    """
    return {**_env_members(), **_ROLE_CACHE, **_USER_ROLES, **_ADMIN_ROLES}


def role_of(open_id: str) -> str:
    """成员 → 角色；未知成员落 RBAC_DEFAULT_ROLE(默认 default)。"""
    return _members().get(open_id, os.getenv("RBAC_DEFAULT_ROLE", "default"))


def name_of(open_id: str) -> str:
    """成员 → 展示名（白名单登记的；没登记返回空串）。绝不调飞书通讯录反查。"""
    return _MEMBER_NAMES.get(open_id, "")


async def refresh_roles_from_bitable() -> int:
    """从飞书「员工权限台账」刷新进程内角色缓存。FF 关 → 跳过；读失败/读空 → 保留旧缓存。

    返回当前缓存条数。由各 Agent 的 service_base lifespan 定时调（启动即载 + 每 5 分钟）。
    读空不清缓存（防台账临时抖动把全员打成 default）。

    权限管控出厂改开后：只有**有人明确打开过**（env / 老板后台表过态）才读台账——台账是已降级的旧来源，读它会在客户飞书
    里自动建表；靠出厂默认开着的实例不碰飞书，角色全从账号表认。
    """
    if not _enabled():
        return 0
    try:
        from poc_pharma.shared import runtime_flags
        if runtime_flags.origin("FF_RBAC") == "default":
            return len(_ROLE_CACHE)
    except Exception:  # noqa: BLE001
        return len(_ROLE_CACHE)
    try:
        from poc_pharma.feishu.rbac_board import load_member_roles
        mapping = await load_member_roles()
        if mapping:                       # 只在读到非空时整体替换
            _ROLE_CACHE.clear()
            _ROLE_CACHE.update(mapping)
    except Exception as exc:  # noqa: BLE001 - 刷新失败保留旧缓存，绝不影响判定
        print(f"[rbac] 角色台账刷新失败(保留旧缓存): {exc!r}")
    return len(_ROLE_CACHE)


async def refresh_roles_from_app_users() -> int:
    """从 app_users 刷新「已绑定飞书 open_id + 在职」的 open_id→角色（P1-e）。

    这是我们自己的库（非飞书通讯录，守住决策5铁律）。读空不清缓存（防 DB 抖动把全员打成
    default）。不受 FF_RBAC 限制——只是载我们自己的数据；FF 仍只管 can_use 是否启用判定。
    由 service_base/main lifespan 周期调（启动即载 + 每 5 分钟）+ 绑定成功后即时调一次。
    """
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            # 原来 WHERE 限定 feishu_open_id<>''，**网页注册未绑飞书的员工整批不入表**，于是 RBAC 对他们无角色可查。改为取全部在职
            # 用户，同时登记两把键：
            # ①飞书 open_id（老路径，行为不变）②web:{user_id}（网页会话身份线）。
            rows = await conn.fetch(
                "SELECT user_id, feishu_open_id, role, name FROM app_users WHERE status='active'"
            )
        if rows:
            roles: dict[str, str] = {}
            names: dict[str, str] = {}
            for r in rows:
                oid = str(r["feishu_open_id"] or "")
                if oid:
                    roles[oid] = r["role"]
                    if r["name"]:
                        names[oid] = r["name"]
                roles[f"web:{r['user_id']}"] = r["role"]
                if r["name"]:
                    names[f"web:{r['user_id']}"] = r["name"]
            # 个人资料批：本人填了「全名」→ 晨会/通知等叫人处用它。单独一条查询、失败即忽略（老库无 display_name 列时绝不连累上面的
            # 角色刷新）。只影响展示名，与角色判定无关。
            try:
                async with db_client.get_connection() as conn:
                    drows = await conn.fetch(
                        "SELECT user_id, feishu_open_id, display_name FROM app_users "
                        "WHERE status='active' AND COALESCE(display_name,'')<>''")
                for d in drows:
                    nm = str(d["display_name"] or "").strip()
                    if nm:
                        names[f"web:{d['user_id']}"] = nm
                        if d["feishu_open_id"]:
                            names[str(d["feishu_open_id"])] = nm
            except Exception:  # noqa: BLE001
                pass
            _USER_ROLES.clear()
            _USER_ROLES.update(roles)
            _MEMBER_NAMES.update(names)
            # 停用名单：单独查、失败保留旧名单（绝不因一次抖动把停用的人放回来·也不误锁）
            try:
                async with db_client.get_connection() as conn:
                    drows = await conn.fetch(
                        "SELECT user_id, feishu_open_id FROM app_users WHERE status='disabled'")
                dis: set[str] = set()
                for d in drows:
                    dis.add(f"web:{d['user_id']}")
                    if d["feishu_open_id"]:
                        dis.add(str(d["feishu_open_id"]))
                try:   # 企业微信没绑飞书的人，操作者身份是 wecom:<userid>（老库没这列就跳过）
                    async with db_client.get_connection() as conn:
                        wrows = await conn.fetch(
                            "SELECT wecom_userid FROM app_users WHERE status='disabled' "
                            "AND COALESCE(wecom_userid,'')<>''")
                    for w in wrows:
                        dis.add(f"wecom:{w['wecom_userid']}")
                except Exception:  # noqa: BLE001
                    pass
                _DISABLED.clear()
                _DISABLED.update(dis)
            except Exception:  # noqa: BLE001
                pass
            # 绑定所经的飞书应用（open_id 按应用分命名空间）：拿一个应用的令牌按 open_id 写人员字段/私信，
            # open_id 必须属于这个应用，否则飞书拒（整行台账写不进）。单独查、老库没这列就跳过。
            try:
                async with db_client.get_connection() as conn:
                    brows = await conn.fetch(
                        "SELECT feishu_open_id, COALESCE(feishu_bind_app_id,'') AS bind_app FROM app_users "
                        "WHERE COALESCE(feishu_open_id,'')<>''")
                _BIND_APP.clear()
                _BIND_APP.update({str(b["feishu_open_id"]): str(b["bind_app"] or "") for b in brows})
            except Exception:  # noqa: BLE001
                pass
    except Exception as exc:  # noqa: BLE001 - 刷新失败保留旧缓存，绝不影响判定
        print(f"[rbac] app_users 角色刷新失败(保留旧缓存): {exc!r}")
    return len(_USER_ROLES)


def subject_key() -> str:
    """判定主体：飞书 open_id 优先；没有则用网页会话身份 web:{user_id}；都没有＝真·系统调用。

    原来只看 open_id，网页注册未绑飞书的员工 open_id 为空 → 被当成「定时任务/系统调用」放行**全部**工具（实测靠价格红
    线+产品知识+Nova 正交挡下、未被利用）。
    """
    op = get_operator()
    if op:
        return op
    wid = get_web_uid()
    return f"web:{wid}" if wid else ""


def subject_disabled() -> bool:
    """当前发起人是不是已停用的账号（飞书 open_id 或网页身份任一命中即算）。不看 FF_RBAC——停用就是停用。"""
    op = get_operator()
    wid = get_web_uid()
    return bool((op and op in _DISABLED) or (wid and f"web:{wid}" in _DISABLED))


def sees_factory_price() -> bool:
    """当前发起人看不看得到出厂价（底价）：老板 / 经理 / 系统调用看得到，其余看不到。与 Aria 查价工具裁出厂价（
    agents/sales/tool_runner._hide_factory_price）、Iris 改价工具同一口径；不看 FF_RBAC（底价按角色裁一直是常开的）。
    语义缓存按它分两档存取。"""
    subj = subject_key()
    return (not subj) or role_of(subj) in ("boss", "manager")


def can_use(tool_name: str) -> bool:
    """当前发起人是否有权用该工具。FF 关 / 无任何身份(系统) → 一律放行；已停用的账号一律不放（不看 FF）；
    海外通道陌生人只读身份例外（恒按只读·不看 FF 与能力勾选）。"""
    if subject_disabled():
        return False
    key = subject_key()
    if is_stranger_readonly(key):    # 不受 FF_RBAC 与能力勾选影响
        return tool_name in _STRANGER_TOOLS
    if not _enabled():
        return True
    if not key:                      # 定时任务/晨会/无 sender：放行
        return True
    role = role_of(key)
    # 权限设置（c）：老板按角色/按人勾选过的能力优先；没设过 → 出厂表（逐字节同以前）
    try:
        from poc_pharma.shared import capability_policy
        v = capability_policy.decide(key, role, tool_name)
        if v is not None:
            return v
    except Exception:  # noqa: BLE001 - 设置读不到 → 出厂表
        pass
    allowed = ROLE_TOOLS.get(role, ROLE_TOOLS["default"])
    return allowed == _ALL or tool_name in allowed


def _observe_denied(tool_name: str, role: str) -> None:
    """越权留痕(可追溯谁/越什么权)；懒导入 + 全程吞错，绝不影响拦截本身。"""
    try:
        from poc_pharma.shared.metrics import RBAC_DENIED
        from poc_pharma.shared.observability import log_decision
        RBAC_DENIED.labels(role=role, tool=tool_name).inc()
        log_decision("rbac_denied", tool=tool_name, role=role,
                     note="发起人角色无该工具权限，已拦截")
    except Exception:
        pass


def guard(tool_name: str) -> dict[str, object] | None:
    """工具分发前的权限闸：放行 → None；越权 → denied dict(留痕后返回友好话术)。

    返回 {error} 让下游 LLM 用人话转述(口径=权限不足请联系管理员)，与 run_tool 既有异常
    返回同形，各分发点一行接入即可。
    """
    try:   # 专项小助手：助手对话里只许用助手挂的那几项（只会更少·不是助手对话 → None）
        from poc_pharma.shared import custom_assistants
        narrowed = custom_assistants.guard_tool(tool_name)
    except Exception:  # noqa: BLE001
        narrowed = None
    if narrowed is not None:
        return narrowed
    if can_use(tool_name):
        try:   # 组织架构：这次是靠本对话的临时破例（能力类）才放行的 → 记一次使用（留痕·「只用 1 次」即时扣）
            from poc_pharma.shared import temp_exceptions
            temp_exceptions.note_tool_use(tool_name)
        except Exception:  # noqa: BLE001
            pass
        return None
    _observe_denied(tool_name, role_of(subject_key()))   # 留痕角色与判定同源（含网页身份）
    try:   # 安全巡检 S3：越权计数（只告警不封·角色误配也会触发）
        from poc_pharma.shared import abuse_guard
        abuse_guard.note_nowait("rbac_deny")
    except Exception:  # noqa: BLE001
        pass
    return {
        "rbac_denied": True,
        "error": "该操作超出你当前的权限范围，无法执行；如需使用请联系管理员开通对应权限。",
    }
