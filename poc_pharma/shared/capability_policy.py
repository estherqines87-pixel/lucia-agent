"""权限设置：老板按角色、按人勾选能用哪些功能（c「老板来确认给经理什么权限，老板来确认给其他员工什么权限」）。

原状：每个角色能让 AI 做什么由我方出厂定死（`rbac.ROLE_TOOLS`），老板只能在批准新员工时选角色。
现在：把工具归成老板看得懂的「能力」（报价与产品资料、改价与上下架、客户资料与跟进……），老板可以
- 按角色开关某项能力（经理 / 销售 / 运营 / 只读）；
- 按人单独开关（跟随角色 / 允许 / 不允许），**个人设置优先于角色设置**。
没设过的保持出厂口径（逐字节同以前）。老板自己永远全部能用（不能把自己锁在外面）。

判定接在 `rbac.can_use` 里（同步·零 IO）：本模块进程内缓存，`refresh()` 由各进程周期刷新、`maybe_refresh()`
在每次请求入口按缓存库版本号检查（改完几秒内全进程生效）。权限管控（FF_RBAC）关着时 can_use 整体放行——
页面上会提示「权限管控关着时这里的设置不生效」。

组织架构：`decide` 的顺序扩成6a 老板对这个人设的「不允许」→ 拒（硬顶：任何下发、破例都越不过）6b 本对话的临时破例（能
  力类）→ 允许（会话号对得上、没过期没收回没用完、授予人此刻仍能用这个工具·shared/temp_exceptions）6c 老板对这个人设的
  「允许」→ 允许
  6d 上级 / 管理员下发的个人设置 → 设的值 AND 授予人此刻还算数（shared/org_grants.cap_grant_alive·递归到老板为止）
  6e 老板设的角色设置 → 值；都没有 → None（出厂表）。
个人行只有一条（主键企业 + 对象 + 能力），granted_by_uid 空 = 老板设的（与原来逐字节同义）。
没有下发行、没有破例、总闸 FF_ORG_POLICY 关 → 6b / 6d 一个都不进（与改前逐字节相同）。
"""
from __future__ import annotations

import time
from typing import Any

# 能力 → (界面名, 一句说明, 工具)。工具名必须是真实登记过的（测试锁）。不在任何能力里的工具保持出厂口径。
GROUPS: dict[str, tuple[str, str, frozenset[str]]] = {
    "quote": ("报价与产品资料", "查产品和价格、出报价单、价目表、合同、方案、话术、PPT、产品图", frozenset({
        "query_product", "lookup_price", "generate_quotation", "generate_price_list", "generate_talk_track",
        "generate_combo_proposal", "generate_contract", "generate_marketing_ppt", "generate_product_image",
        "generate_enterprise_visual"})),
    "price_edit": ("改价与上下架", "改正常价、活动价、协议价，上下架，阶梯价、起订量（经理改价仍要老板审批）", frozenset({
        "set_product_price", "set_agreement_price", "cancel_price", "set_product_status", "renew_agreement",
        "set_price_tiers", "set_promo_by_discount", "set_category_promo", "cancel_category_promo",
        "set_product_unit", "set_agreement_min_qty", "price_history"})),
    "customers": ("客户资料与跟进", "看和改客户画像、记跟进、约拜访、VIP 简报、跟进邮件、客户分析、查 CRM 和起草写回 CRM", frozenset({
        "get_customer_profile", "lookup_customer_by_id", "update_customer_profile", "record_lead",
        "record_follow_up_action", "generate_follow_up_email", "schedule_customer_visit", "set_customer_loyalty",
        "vip_customer_brief", "list_follow_up_gaps", "analyze_customers", "icp_review", "icp_profile_page",
        "export_analytics_to_bitable", "track_shipment",
        "team_insight",      # 计算结论只读（交叉销售 / 流失与价值）——原来不在任何能力组、老板关不掉
        "lookup_crm", "log_to_crm"})),   # 查 CRM / 起草写回 CRM（只出确认卡）
    "outreach": ("批量触达与客情", "给一批客户统一发消息、点咖啡等客情动作", frozenset({
        "run_vip_outreach", "coffee_tools", "coffee_call"})),
    "biz_data": ("经营数据与报表", "销售额、库存、经营建议、财务报表、月结对账、竞品价与改价预演", frozenset({
        "analyze_sales", "analyze_inventory", "generate_management_advice", "generate_periodic_report",
        "generate_financial_report", "finance_monthly_close", "finance_ledger_reconcile", "sync_order_ledger",
        "sync_price_ledger", "record_market_watch", "list_market_watch", "record_competitor_price",
        "price_competitiveness", "simulate_price_change", "sync_agreement_ledger",
        "business_alerts"})),   # 经营提醒四栏（异常 / 补货 / 应收 / 比价·只读）
    # 凭证起草：只起草不记账·导出文件给会计导入·永远不写任何会计软件（出厂老板 + 经理·老板可按人 / 按角色开）
    "voucher": ("凭证起草", "根据确认过的发票、对账配上的收款起草凭证草稿（科目 + 借贷 + 摘要），导出成会计软件能导入的文件"
                "（只出草稿，不入账）", frozenset({"voucher_draft"})),
    "content": ("内容与发布", "写文案、做短视频、剪辑、提交发布审批", frozenset({
        "produce_content_batch", "create_short_video", "submit_for_publish", "get_video_edit", "edit_video",
        "render_video_edit", "undo_video_edit"})),
    "research": ("深度研究", "围绕一个题目查资料写研究报告", frozenset({"deep_research"})),
    "web": ("联网查询", "上网查天气、新闻、汇率等公开信息", frozenset({"web_lookup"})),
    "company_files": ("公司文件", "查看公司文件服务器和云存储里的文件（只读）", frozenset({
        "browse_company_files", "search_company_files", "view_company_file"})),
    "projects": ("项目与流程", "看和推进项目进度、交付流程、召集开会", frozenset({
        "update_project_progress", "list_project_progress", "start_flow", "advance_flow", "flow_status",
        "hold_standup"})),
    "hr": ("招聘简历", "筛简历、给简历打分", frozenset({"screen_resumes"})),
    "helpers": ("子助手拆活", "复杂任务自动拆给子助手并行处理", frozenset({"delegate_subtasks"})),
    # 计算沙箱：出厂老板与经理能用；判定除 can_use 外，main 的 compute_api 另有不看 FF_RBAC 的独立硬闸
    "compute": ("写程序算数", "让 AI 同事自己写程序处理上传的文件和查出的数据：统计、画图表、读 CAD 图纸"
                "（只在隔离环境里算，不联网、不碰数据库）", frozenset({"compute_sandbox", "compute_materials"})),
    # 单据 / 表格识别五个工具原来不在任何能力组里（老板关不掉）。出厂人人可用（_READONLY）→ 出厂口径不变；写公司飞书台账另
    # 按「经营数据与报表」那一档判（doc_records.ledger_allowed）C1业务全景查询：出厂人人可用（_READONLY）→ 出厂口径不变；
    # main 按角色过滤可见范围与金额
    "bizview": ("业务全景", "查某个客户、订单、项目在各系统和渠道里最近发生了什么、现在到哪一步（员工只看得到自己负责的客户）",
                frozenset({"bizview_lookup"})),
    "docs": ("单据与表格识别", "从照片、扫描件里还原表格、拆票据字段、认手写、查盖章签字、把图表截图还原成数据", frozenset({
        "restore_table_excel", "extract_document_fields", "check_seal_signature", "read_handwriting",
        "chart_to_table"})),
}
TOOL_GROUP: dict[str, str] = {t: g for g, (_n, _d, ts) in GROUPS.items() for t in ts}
ROLES: tuple[str, ...] = ("manager", "sales", "ops", "default")   # 老板永远全部
ROLE_CN = {"manager": "经理", "sales": "销售", "ops": "运营", "default": "只读"}

SQL_ALL = "SELECT enterprise_id, subject, group_key, allowed, granted_by_uid FROM capability_policy"
SQL_UPSERT = ("INSERT INTO capability_policy(enterprise_id, subject, group_key, allowed, updated_by, granted_by_uid) "
              "VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT (enterprise_id, subject, group_key) DO UPDATE "
              "SET allowed=EXCLUDED.allowed, updated_by=EXCLUDED.updated_by, granted_by_uid=EXCLUDED.granted_by_uid, "
              "updated_at=now()")

# 进程内缓存：{eid: {("role", role, group): bool, ("user", uid, group): bool}}；oid→uid 映射
_CACHE: dict[Any, dict[tuple[str, str, str], bool]] = {}
# 组织架构：上级 / 管理员下发的个人行 {eid: {("user", uid, group): 授予人账号}}（老板设的行不在这里）
_GRANTED: dict[Any, dict[tuple[str, str, str], int]] = {}
_OID_UID: dict[str, int] = {}
MAX_DEPTH = 5   # 授予人的能力再追授予人：最多几层

# 表结构：原来只由代码自愈建表；granted_by_uid（谁设的·NULL = 老板）。三保险：迁移 0035 开头两句 / schema.sql / 这里同
# 一份（锁 test_org_phase4_1112）。
_DDL: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS capability_policy ("
    " enterprise_id INTEGER NOT NULL, subject TEXT NOT NULL, group_key TEXT NOT NULL,"
    " allowed BOOLEAN NOT NULL, updated_by TEXT DEFAULT '', updated_at TIMESTAMPTZ DEFAULT now(),"
    " PRIMARY KEY (enterprise_id, subject, group_key))",
    "ALTER TABLE capability_policy ADD COLUMN IF NOT EXISTS granted_by_uid BIGINT",
)
_VER: dict[str, Any] = {"ver": None, "checked": 0.0, "loaded": 0.0}
_CHECK_EVERY = 3.0


def group_of(tool: str) -> str | None:
    return TOOL_GROUP.get(tool)


def default_state(role: str, group: str) -> str:
    """出厂口径（界面显示用）：all=这组工具全部能用 / partial=只开了一部分 / none=都不能用。判定仍按工具逐个走出厂表。原来「
    任一能用就显示开」——只读的「客户资料与跟进」出厂只开 14 项里 1 项却显示开，老板关了再开就整组 14 项全放开。"""
    from poc_pharma.shared import rbac
    base = rbac.ROLE_TOOLS.get(role, rbac.ROLE_TOOLS["default"])
    if base == rbac._ALL:
        return "all"
    tools = GROUPS[group][2]
    have = len(tools & base)   # type: ignore[operator]
    return "all" if have == len(tools) else ("partial" if have else "none")


def default_allowed(role: str, group: str) -> bool:
    """只有出厂整组都能用才算「开」（部分能用算不开，界面另标「出厂部分」）。"""
    return default_state(role, group) == "all"


def _eid_now(subject_key: str = "") -> Any:
    """这次判定按哪家企业的设置：请求上下文登记的企业号优先；取不到时——

    - 单租户客户机（每台机器一家）：缓存里只有一家就是它（逐字节同以前）；
    - 中央多租户：**绝不看缓存里有几家**（缓存只放设过权限的企业，中央上很容易只有一家——A 企业老板给「只读」打开的能力
      会放行 B 企业的飞书员工，A 关掉的也会锁住 B）。只认两种能说清归属的：
      ① 会话号里带企业（网页 `dash:{eid}:…`，含 Esther 转达 `relay:dash:{eid}:…`）；
      ② 中央自家的渠道（飞书 / 企微 / 秘书接入等非网页会话·与 tenant.request_eid / workspace.session_is_home 同口径）
         → 中央自家企业（`CENTRAL_HOME_ENTERPRISE_ID`·没配 = None）。网页身份却没有网页会话号 → 说不清是哪家 → None。
      说不清 → None：不套任何企业的设置，调用方走出厂表。"""
    try:
        from poc_pharma.shared.runtime_flags import _current_eid
        eid = _current_eid.get()
    except Exception:  # noqa: BLE001
        eid = None
    if eid is not None:
        return eid
    try:
        from poc_pharma.shared import tenant
        multi = tenant.is_multi_tenant_sync()
    except Exception:  # noqa: BLE001
        return None   # 连租户模式都判不了 → 不套任何企业的设置（出厂表）
    if not multi:
        return next(iter(_CACHE)) if len(_CACHE) == 1 else None
    return _multi_tenant_eid(subject_key)


def _multi_tenant_eid(subject_key: str) -> int | None:
    """中央多租户下请求上下文没登记企业号时，从会话号认归属（同步·零 IO）。认不出 → None。"""
    try:
        from poc_pharma.shared import tenant
        from poc_pharma.shared.kb_tool import current_chat_id
        inner = tenant.unwrap_relay(current_chat_id.get("") or "")
        if inner is None:
            return None                     # 转达会话收成哈希尾：认不出原会话
        if inner.startswith("dash:"):
            return tenant.eid_from_chat_id(inner)
        if str(subject_key or "").startswith("web:"):
            return None                     # 网页账号却没带网页会话号：说不清是哪家
        return tenant.home_eid_sync()
    except Exception:  # noqa: BLE001
        return None


def decide(subject_key: str, role: str, tool: str) -> bool | None:
    """老板的设置怎么说：True/False；没设过/不归任何能力 → None（调用方走出厂表）。同步·零 IO。组织架构：顺序 6a~6e（见文件头）；
    没有下发行、没有破例 → 与原来逐字节相同。"""
    g = TOOL_GROUP.get(tool)
    if g is None or role == "boss":
        return None
    pol = _CACHE.get(_eid_now(subject_key))
    eid = _eid_now(subject_key) if (_GRANTED or _phase4_any()) else None
    exc = _exception_for(eid, subject_key, g, tool) if _phase4_any() else None
    if not pol and exc is None:
        return None
    pol = pol or {}
    uid: int | None = None
    if subject_key.startswith("web:"):
        try:
            uid = int(subject_key[4:])
        except ValueError:
            uid = None
    else:
        uid = _OID_UID.get(subject_key)
        if uid is None and exc is not None:
            uid = exc.get("grantee_uid")
    if uid is not None:
        key = ("user", str(uid), g)
        v = pol.get(key)
        granter = (_GRANTED.get(eid) or {}).get(key) if v is not None else None
        if v is not None and granter is None:
            if v is False:
                return False                    # 6a 老板设的「不允许」：任何下发、破例都越不过
            if exc is not None:
                return True                     # 6b（老板设的允许本来也放行·结果相同）
            return v                            # 6c
        if exc is not None:
            return True                         # 6b 本对话的临时破例
        if v is not None and granter is not None:
            if not _org_on():
                return pol.get(("role", role, g))   # 总闸 FF_ORG_POLICY 关：下发行当不存在（数据保留·回到老板 / 角色口径）
            # 6d 上级 / 管理员下发：设的值 AND 授予人此刻还算数（设计稿 5.1·授予人被调低 / 停用 → 他开出去的当场跟着关）
            return bool(v) and _grant_alive(eid, granter, g, tool, 0, uid)
    return pol.get(("role", role, g))           # 6e


def decide_for(eid: Any, uid: int, role: str, tool: str, *, depth: int = 0) -> bool | None:
    """授予人（某个账号）此刻对这个工具的设置怎么说（给 shared/org_grants 追授予人用·**不带临时破例**·深度上限）。"""
    g = TOOL_GROUP.get(tool)
    if g is None or role == "boss" or depth > MAX_DEPTH:
        return None
    pol = _CACHE.get(eid) or _CACHE.get(int(eid) if eid is not None else None) or {}
    key = ("user", str(int(uid)), g)
    v = pol.get(key)
    if v is not None:
        granter = (_GRANTED.get(eid) or {}).get(key)
        if granter is None:
            return v
        if not _org_on():
            return pol.get(("role", role, g))
        return bool(v) and _grant_alive(eid, granter, g, tool, depth, int(uid))
    return pol.get(("role", role, g))


def _org_on() -> bool:
    try:
        from poc_pharma.shared import org_grants
        return org_grants.policy_on()
    except Exception:  # noqa: BLE001
        return False


def _phase4_any() -> bool:
    """有没有任何临时破例数据（没有 → 6b 一句都不算）。"""
    try:
        from poc_pharma.shared import org_grants
        return bool(org_grants._S["exc"])
    except Exception:  # noqa: BLE001
        return False


def _exception_for(eid: Any, subject_key: str, group: str, tool: str) -> dict[str, Any] | None:
    """6b：本对话给这个人开的能力类临时破例（同步·零 IO）。没有 / 出错 → None。"""
    try:
        from poc_pharma.shared import temp_exceptions
        return temp_exceptions.capability_row(eid, subject_key, group, tool)
    except Exception:  # noqa: BLE001
        return None


def _grant_alive(eid: Any, granter: int, group: str, tool: str, depth: int, target: int | None = None) -> bool:
    """下发行此刻算不算数：授予人还算数，且被下发的人（target）此刻仍在他团队 / 管理员范围里（org_grants.cap_grant_alive）。"""
    try:
        from poc_pharma.shared import org_grants
        return org_grants.cap_grant_alive(eid, granter, group, tool, depth, target)
    except Exception:  # noqa: BLE001 - 判不了 = 这条下发不算数（宁严）
        return False


# ── 存取 ─────────────────────────────────────────────────────────────────────
_ENSURED: dict[str, bool] = {"ok": False}


async def _ensure(conn: Any) -> None:
    """每进程只建一次（原来每次 refresh——每进程每分钟——都跑一遍，其中补列那句每次都要拿表的排他锁）。经 ddl_guard 排队执行（
    全库同一把咨询锁·逐句）；没建好下次再试。"""
    if _ENSURED["ok"]:
        return
    from poc_pharma.shared import ddl_guard
    await ddl_guard.run(conn, _DDL, label="能力设置")
    _ENSURED["ok"] = True


async def refresh() -> int:
    """从库里载入全部企业的设置 + 飞书身份到账号的映射。读失败保留旧缓存（绝不把大家都放开或都锁死）。"""
    try:
        from poc_pharma.db import db_client
        async with db_client.get_connection() as conn:
            await _ensure(conn)
            rows = await conn.fetch(SQL_ALL)
            users = await conn.fetch(
                "SELECT user_id, feishu_open_id FROM app_users WHERE COALESCE(feishu_open_id,'')<>''")
        new: dict[Any, dict[tuple[str, str, str], bool]] = {}
        granted: dict[Any, dict[tuple[str, str, str], int]] = {}
        for r in rows:
            kind, _, who = str(r["subject"]).partition(":")
            if kind in ("role", "user") and r["group_key"] in GROUPS:
                new.setdefault(r["enterprise_id"], {})[(kind, who, r["group_key"])] = bool(r["allowed"])
                g = r["granted_by_uid"] if "granted_by_uid" in r else None
                if kind == "user" and g is not None:
                    granted.setdefault(r["enterprise_id"], {})[(kind, who, r["group_key"])] = int(g)
        _CACHE.clear()
        _CACHE.update(new)
        _GRANTED.clear()
        _GRANTED.update(granted)
        _OID_UID.clear()
        _OID_UID.update({str(u["feishu_open_id"]): int(u["user_id"]) for u in users})
        _VER["loaded"] = time.time()
        return sum(len(v) for v in new.values())
    except Exception as exc:  # noqa: BLE001
        print(f"[capability] 权限设置刷新失败(保留旧缓存): {type(exc).__name__}")
        return -1


async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


async def maybe_refresh() -> None:
    """请求入口调：每 3 秒最多看一次缓存库版本号，变了才重载（老板改完几秒内各进程生效）。组织架构：代批 / 临时破例 / 管理员
    的缓存同一个版本号，一起看（各自 3 秒最多一次·读失败保留旧缓存）。"""
    try:
        from poc_pharma.shared import org_grants
        await org_grants.maybe_refresh()
    except Exception:  # noqa: BLE001
        pass
    try:   # 企业规矩（动作分级 / 大额线 / 审批规则 / 熔断）与这里同一个版本号，一起看
        from poc_pharma.shared import governance
        await governance.maybe_refresh()
    except Exception:  # noqa: BLE001
        pass
    now = time.time()
    if now - float(_VER["checked"]) < _CHECK_EVERY:
        return
    _VER["checked"] = now
    try:
        v = await (await _redis()).get("capability:ver")
    except Exception:  # noqa: BLE001
        return
    if v != _VER["ver"] or not _VER["loaded"]:
        if await refresh() >= 0:   # 刷新失败不记版本号——下一次请求再试（原来要等 60 秒周期刷新）
            _VER["ver"] = v
            # 老板改角色 / 停用员工也跳这个版本号 → 各进程顺手重读账号表里的角色与停用名单（原来要等 60 秒刷新循环；降级、停用几秒
            # 内全进程生效）。失败不影响上面的能力设置。
            try:
                from poc_pharma.shared import rbac
                await rbac.refresh_roles_from_app_users()
            except Exception:  # noqa: BLE001
                pass


async def _bump() -> None:
    try:
        await (await _redis()).incr("capability:ver")
    except Exception:  # noqa: BLE001
        pass


async def bump_roles() -> None:
    """改了某人的角色 / 停用了某人：本进程立刻重读账号表，再跳版本号让其它进程几秒内跟上。"""
    try:
        from poc_pharma.shared import rbac
        await rbac.refresh_roles_from_app_users()
    except Exception:  # noqa: BLE001
        pass
    await _bump()


async def set_rule(eid: int, subject: str, group: str, allowed: bool | None, by: str = "",
                   granted_by: int | None = None) -> None:
    """subject='role:manager' 或 'user:123'；allowed=None=恢复默认（删掉这条设置）。granted_by（组织架构）：上级 / 管理员下发
    时 = 授予人账号（只许个人行·权限核对在 shared/org_grants）；老板设的不传（= NULL：覆盖掉原来的下发行时也一并清成老
    板设的）。"""
    if granted_by is not None and not subject.startswith("user:"):
        raise ValueError("设置对象不对")
    if group not in GROUPS:
        raise ValueError("没有这项能力")
    kind, _, who = subject.partition(":")
    if kind == "role" and who not in ROLES:
        raise ValueError("角色只能是经理 / 销售 / 运营 / 只读")
    if kind not in ("role", "user") or not who:
        raise ValueError("设置对象不对")
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        await _ensure(conn)
        if allowed is None:
            await conn.execute(
                "DELETE FROM capability_policy WHERE enterprise_id=$1 AND subject=$2 AND group_key=$3",
                eid, subject, group)
        else:
            await conn.execute(SQL_UPSERT, eid, subject, group, bool(allowed), by[:80], granted_by)
    await refresh()
    await _bump()


async def view(eid: int) -> dict[str, Any]:
    """给界面：能力清单 + 各角色现在开没开（含是不是老板改过）+ 每个人的单独设置。"""
    await refresh()
    pol = _CACHE.get(eid, {})
    roles = {r: {g: {"on": pol.get(("role", r, g), default_allowed(r, g)),
                     "custom": ("role", r, g) in pol,
                     "factory": default_state(r, g)} for g in GROUPS} for r in ROLES}
    people: dict[str, dict[str, bool]] = {}
    for (kind, who, g), v in pol.items():
        if kind == "user":
            people.setdefault(who, {})[g] = v
    out: dict[str, Any] = {"groups": [{"key": g, "name": n, "desc": d} for g, (n, d, _t) in GROUPS.items()],
                           "roles": roles, "people": people}
    # 组织架构：哪些个人行是上级 / 管理员下发的（只在有下发行时才多这一个键·没有 = 返回逐字段同原来）
    granted: dict[str, dict[str, int]] = {}
    for (kind, who, g), by in (_GRANTED.get(eid) or {}).items():
        if kind == "user":
            granted.setdefault(who, {})[g] = int(by)
    if granted:
        out["granted"] = granted
    return out
