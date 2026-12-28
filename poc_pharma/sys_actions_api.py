"""对话里控制系统（a/b/c/d）。

三档：
- **直接办**（direct）：只影响自己、或只是查看——说一句就办，回复里写明改了什么。
- **确认卡**（confirm）：影响全公司或不好退回——AI 不执行，对话里出一张卡（改什么/改前/改后 +「确认 / 取消」），
  人点「确认」才由**前端调本模块的确认接口**执行（按钮不经 AI·10 分钟过期·只认发起人·只执行一次）。
- **本人办**（self）：密码/验证码/设备/删账号/密钥/文件——AI 不代办，只给一个「打开」按钮直达那一栏。

铁律（代码执行，不靠提示词）：
1. **认人只认登录身份**：AI 同事经内部接口（内部令牌）把**本会话的 chat_id** 交上来；只认 `dash:{企业}:{用户}:` 形状
   （由 main 用登录会话拼出·AI 改不了），据此从库里读出这个人和他的角色。飞书等其它入口暂不开放（回人话）。
2. **权限与界面按钮完全一致**：执行时直接调用界面按钮背后的**同一个接口函数**，角色闸与「再验身份」照常起作用。
3. **外来内容升档**：这一轮读过外部内容（会话带污染标记）→ 直接办一律升成确认卡。
4. 「先出方案」打开时，AI 侧工具闸只放行查询（`lucia_query`=read 档），`lucia_action` 不会执行。
5. 每次提议/执行都留痕（log_decision）。

对应：a 审批单可在对话里批（确认卡）·对外发布内容只能在内容中心预览里确认（→本人办）；b 删红线词/清空知识库/重置员工密
码=本人办；c 权限与界面一致；d 改已批准员工角色、客服每日预算=确认卡，恢复码重生成暂不做。
"""
from __future__ import annotations

import json
import re
import secrets
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

router = APIRouter()

CARD_TTL = 600            # 确认卡 10 分钟过期
TURN_TTL = 900            # 一轮对话里攒下的卡片（等 done 帧取走）
_DASH_RE = re.compile(r"^dash:(\d+):(\d+):")

# 角色（与界面守卫同口径：_boss_only / _biz_viewer / current_user）
BOSS = frozenset({"boss"})
BIZ = frozenset({"boss", "manager"})
ANY = frozenset()          # 空=任何登录用户

ROLES_CN = {"manager": "经理", "sales": "销售", "ops": "运营", "default": "只读"}   # 与界面「批准为」四个选项逐字一致

# 功能开关：界面上的名字（与前端 FLAG_DEFS / 成本与用量「后台自动任务」逐字一致）→ 键
FLAG_NAMES: dict[str, str] = {
    "权限管控": "FF_RBAC", "员工聊天边界": "FF_CHAT_BOUNDARY", "子助手协作": "FF_SUBAGENTS",
    "输出审查员": "FF_REVIEWER", "高危操作管控": "FF_TOOL_RISK", "长对话上下文压缩": "FF_CONTEXT_SQUEEZE",
    "自动记忆": "FF_AUTO_MEMORY", "员工活跃度记录": "FF_ACTIVITY_LOG", "监控异常告警": "FF_MONITOR_ALERTS",
    "本机识图（资料不出本机）": "FF_KB_VISION_LOCAL", "资料云端看图（更强·资料会发到云端）": "FF_KB_VISION",
    "素材本地优先（原片留在员工电脑）": "FF_CONTENT_LOCAL_FIRST", "长期目标续跑": "FF_GOALS",
    "联网查询": "FF_WEB_LOOKUP", "写程序算数": "FF_COMPUTE_SANDBOX",
    # 计算材料：界面没单独开关，老板可在对话里说「关闭拿知识库资料来算」
    "拿以前的文件来算": "FF_COMPUTE_MATERIALS", "拿知识库资料来算": "FF_COMPUTE_KB", "金额大写": "FF_AMOUNT_IN_WORDS",
    "计算异常提醒老板": "FF_COMPUTE_ALERTS", "计算结论共享给同事": "FF_COMPUTE_INSIGHTS", "计算出报告": "FF_COMPUTE_REPORT",
    "计算结果写回台账": "FF_COMPUTE_LEDGER",
    "私聊里也能写程序算数": "FF_COMPUTE_IM",   # （团队管理页同名开关·出厂关）
    "AI 同事月报": "FF_AI_MONTHLY_REPORT", "使用情况上报": "FF_HEALTH_BEACON", "工单与帮助中心": "FF_SUPPORT",
    "界面出错上报": "FF_UI_ERROR_REPORT",   # 员工与权限 / 团队管理里同名（shared/ui_error_relay）
    "资料段落背景": "FF_KB_CONTEXT",   # 知识库页 / 成本与用量里同名（shared/kb_contextual）
    # 记忆把关三项（与界面 FLAG_DEFS / 团队管理页逐字一致·shared/memory_guard）
    "业务做法交老板处理": "FF_MEMORY_BIZ_PRACTICE", "跳过流程计入行为监控": "FF_MEMORY_SKIP_WATCH",
    "记忆与公司规矩冲突提醒": "FF_MEMORY_RULE_CONFLICT",
    "客户对话事实整理": "FF_BIZ_FACTS",   # 员工与权限 / 团队管理 / 成本与用量里同名（shared/biz_facts）
    # 先想再答界面上没有开关——升级提醒里告诉老板「对 Nova 或 Esther 说『关闭先想再答』」，这里得认得这个名字
    "先想再答": "FF_THINKING",
    "早会互聊": "FF_MORNING_STANDUP", "遗漏巡检": "FF_LOOSE_ENDS", "白天动态": "FF_TEAM_PULSE",
    "办成事播报": "FF_TEAM_FEED", "秘书主动汇报": "FF_SECRETARY_REPORT",
    # 多模态识别（与界面 FLAG_DEFS 逐字一致·锁 test_v1106_sys_actions）
    "单据与表格识别": "FF_DOC_VISION", "对外发布前自动打码": "FF_PUBLISH_REDACT", "会议录音分人": "FF_DIARIZE",
    "AI 用语音回答": "FF_VOICE_REPLY", "上传时提醒重拍": "FF_PHOTO_HINT",
    # 短信 / 邮件面板写「渠道已被关闭（企业总开关）」，界面上没有这两个开关——老板在对话里对Nova / Esther 说「打开短信渠道 /
    # 打开邮件通道」就能开（面板提示改成这句）
    "短信渠道": "FF_SMS", "邮件通道": "FF_EMAIL_CHANNEL",
    # 修复收尾：关闭提示里说「对 Nova 或 Esther 说…」的另外几个渠道开关（界面上没有单独开关）
    "钉钉": "FF_DINGTALK", "更多聊天工具": "FF_IM_MORE", "电商订单同步": "FF_ECOM_SYNC", "收款对账": "FF_PAY_RECON",
    # AI 买家前台（出厂关·开关在设置页的「AI 买家前台」卡片上；对话里改照样弹确认卡）
    "AI 买家前台": "FF_AGENT_STOREFRONT",
    # 业务全景·信息不一致的两个子开关（与界面 FLAG_DEFS 逐字一致）
    "信息不一致时请客户确认": "FF_BIZVIEW_ASK_CUSTOMER", "来源可信度建议": "FF_BIZVIEW_TRUST_HINTS",
    "业务全景": "FF_BIZVIEW",   # C1（与界面 FLAG_DEFS 逐字一致）
    "员工看自己负责客户的金额": "FF_BIZVIEW_STAFF_MONEY",   # D2-1（与界面 FLAG_DEFS 逐字一致）
    # 数据中枢：与界面 FLAG_DEFS / 团队管理页 / 成本与用量同名
    "字段映射建议": "FF_FIELD_MAP_SUGGEST", "数据质量体检": "FF_DATA_HEALTH",
    # ERP 之上的经营增值（与界面 FLAG_DEFS / 团队管理页逐字一致）
    "经营提醒": "FF_BIZ_INSIGHTS", "凭证起草": "FF_VOUCHER_DRAFT", "自动发送催收消息": "FF_DUNNING_AUTO_SEND",
    "开放接口": "FF_OPEN_API",   # （出厂关·与界面 FLAG_DEFS / 团队管理页同名）
    "AI 工具接入": "FF_MCP_SERVER",   # （出厂关·员工在支持 MCP 的 AI 工具里接入 Lucia）
    "CRM 连接": "FF_CRM_CONNECT",   # （员工与权限页 / 团队管理页同名开关·出厂开）
}

# 「本人办」的去处：前端按 target 打开（页面名=左侧菜单原文；@ 开头=面板/弹窗）
OPEN_TARGETS: dict[str, tuple[str, str]] = {
    "password": ("@pw", "修改登录密码"),
    "two_factor": ("@profile:account", "二次验证"),
    "devices": ("@profile:devices", "设备与会话"),
    "sign_out_all": ("@profile:account", "在所有设备上退出登录"),
    "delete_account": ("@profile:account", "删除账户"),
    "avatar_upload": ("@profile:profile", "上传头像"),
    "reset_employee_password": ("员工与权限", "重置员工密码"),
    "kb_upload": ("知识库", "上传资料"),
    "kb_clear": ("知识库", "清空知识库"),
    "redline_remove": ("知识库", "删除红线词（在「价格红线」标签）"),
    "content_publish": ("内容中心", "对外发布内容的确认"),
    "price_import": ("价格管理", "导入价格表"),
    "connect_feishu": ("系统上线", "接入飞书"),
    "connect_channels": ("系统上线", "连接渠道与发布渠道"),
    "mcp_connection": ("设置", "MCP 连接信息"),
}

# 本人办的去处里只有老板/经理能进的页面（与前端 MENU_ROLES 同口径）
OPEN_TARGET_ROLES: dict[str, frozenset[str]] = {
    "reset_employee_password": BOSS, "kb_clear": BOSS, "redline_remove": BOSS, "kb_upload": BOSS,
    "price_import": BIZ, "mcp_connection": BOSS, "connect_feishu": BOSS, "connect_channels": BOSS,
}

LANGS = {"zh": "简体中文", "en": "English", "ms": "Bahasa Melayu"}


# ── 身份 ────────────────────────────────────────────────────────────────────
async def _user_from_chat(chat_id: str) -> dict[str, Any]:
    """chat_id → 登录用户（库里的真身份与角色）。不是网页/桌面对话 → ValueError(人话)。"""
    m = _DASH_RE.match(chat_id or "")
    if not m:
        raise ValueError("这类系统操作现在只能在 Lucia 网页版或桌面端的对话里说（飞书、企业微信、WhatsApp 等渠道里暂不支持）。")
    eid, uid = int(m.group(1)), int(m.group(2))
    from poc_pharma.db import db_client
    async with db_client.get_connection() as conn:
        row = await conn.fetchrow(
            "SELECT user_id, account, name, role, enterprise_id, status FROM app_users WHERE user_id=$1", uid)
    if not row or row["enterprise_id"] != eid or row["status"] != "active":
        raise ValueError("没认出你的账号，请重新登录后再说。")
    return {"user_id": int(row["user_id"]), "account": row["account"], "name": row["name"] or "",
            "role": row["role"] or "default", "enterprise_id": eid}


def _role_ok(user: dict[str, Any], roles: frozenset[str]) -> bool:
    return not roles or user.get("role") in roles


# ── 卡片存取（缓存库）────────────────────────────────────────────────────────
async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


async def _save_card(card: dict[str, Any], chat_id: str) -> None:
    r = await _redis()
    await r.set(f"sysact:card:{card['id']}", json.dumps(card, ensure_ascii=False), ex=CARD_TTL)
    await r.rpush(f"sysact:turn:{chat_id}", card["id"])
    await r.expire(f"sysact:turn:{chat_id}", TURN_TTL)


async def note_client_cards(chat_id: str, ok: bool) -> None:
    """ask-multi 每轮入口登记：这轮的界面能不能显示确认卡（旧界面拿不到卡，AI 却说「已弹出确认卡」）。"""
    try:
        r = await _redis()
        await r.set(f"sysact:caps:{chat_id}", "1" if ok else "0", ex=TURN_TTL)
    except Exception:  # noqa: BLE001
        pass


async def _client_has_cards(chat_id: str) -> bool:
    try:
        v = await (await _redis()).get(f"sysact:caps:{chat_id}")
        return (v.decode() if isinstance(v, bytes) else v) == "1"
    except Exception:  # noqa: BLE001
        return False


async def pop_turn_cards(chat_id: str, since: float = 0.0) -> list[dict[str, Any]]:
    """本轮对话里同事提出的卡片（done 帧带给前端）。取走即清；出错 → 空（不影响回复）。since=本轮开始时间：早于它的卡（上一轮
    没送到前端的）一律丢弃——原来会挂到下一轮无关回复下面，界面语言卡还会在下一轮被自动执行。"""
    if not chat_id:
        return []
    try:
        r = await _redis()
        key = f"sysact:turn:{chat_id}"
        ids = await r.lrange(key, 0, -1)
        await r.delete(key)
        out: list[dict[str, Any]] = []
        for i in ids or []:
            raw = await r.get(f"sysact:card:{i.decode() if isinstance(i, bytes) else i}")
            if raw:
                c = json.loads(raw)
                if since and float(c.get("created_at") or 0) < since - 1:
                    continue
                out.append(_public(c))
        return out[:10]
    except Exception:  # noqa: BLE001
        return []


def _public(card: dict[str, Any]) -> dict[str, Any]:
    """给前端看的部分（不带执行参数以外的内部字段）。"""
    keep = ("id", "kind", "title", "lines", "target", "effect", "expires_at")
    return {k: card[k] for k in keep if k in card}


def _new_card(kind: str, user: dict[str, Any], action: str, params: dict[str, Any], title: str,
              lines: list[str], **extra: Any) -> dict[str, Any]:
    now = int(time.time())
    return {"id": secrets.token_urlsafe(12), "kind": kind, "action": action, "params": params,
            "title": title, "lines": lines, "uid": user["user_id"], "eid": user["enterprise_id"],
            "created_at": now, "expires_at": now + CARD_TTL, **extra}


def _audit(event: str, **fields: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **fields)
    except Exception:  # noqa: BLE001
        pass


# ── 查看（lucia_query·只读）──────────────────────────────────────────────────
async def _query(user: dict[str, Any], what: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    from poc_pharma import dashboard_api as d
    role = user.get("role")
    if what == "team":
        return await _query_team(user, str((params or {}).get("employee") or "").strip())
    if what == "my_profile":
        from poc_pharma.shared import user_profile
        row = await user_profile.get_row(int(user["user_id"])) or {}
        v = user_profile.view(row) if row else {}
        return {"我的资料": {"全名": v.get("display_name") or "", "称呼": v.get("preferred_name") or "",
                          "职务": v.get("job_role") or "", "给 Lucia 的个人指令": v.get("personal_instructions") or ""}}
    if what == "points":
        sub = await d.my_subscription(user=user)
        bal = sub.get("points_balance")
        return {"积分余额": bal if bal is not None else "暂时查不到"}
    if what in ("invite_code", "flags", "employees", "kb_files", "kefu_budget",
                "market_region") and role != "boss":
        return {"error": "这个只有老板能查看（和界面上一样）。"}
    if what == "approvals":
        # 逐级审批上线后上级也有「待我审批」——和界面审批中心同一道门（_approver_view：老板 / 本企业设了组织架构 / 老板此刻有效
        # 的代批人），非老板只看轮到自己批的（box=mine），老板照旧看全部待批。
        box = ""
        if role != "boss":
            try:
                await d._approver_view(user=user)
            except Exception:  # noqa: BLE001 - 403 或判不了 = 和界面一样进不去
                return {"error": "待审批只有老板和审批链上的上级能查看（和界面上一样）。"}
            box = "mine"
        rows = (await d.approvals_list(all=0, box=box, user=user)).get("items") or []
        return {"待审批": [{"单号": r.get("ticket"), "内容": r.get("task"), "原因": r.get("reason"),
                         "发起人": r.get("requester")} for r in rows[:10]], "共": len(rows)}
    if what == "invite_code":
        r = await d.list_employees(user=user)
        return {"企业邀请码": r.get("invite_code") or "暂无"}
    if what == "employees":
        r = await d.list_employees(user=user)
        return {"员工": [{"姓名": m.get("name") or m.get("account"), "账号": m.get("account"),
                        "角色": ROLES_CN.get(str(m.get("role")), m.get("role")), "状态": m.get("status")}
                       for m in (r.get("members") or [])[:50]]}
    if what == "flags":
        snap = (await d.get_flags(user=user)).get("flags") or {}
        return {"功能开关": {cn: ("开" if snap.get(k) else "关") for cn, k in FLAG_NAMES.items() if k in snap}}
    if what == "kb_files":
        r = await d.kb_files(user=user)
        files = r.get("items") or []
        return {"知识库资料": [f.get("name") or f.get("filename") or f.get("source") or "" for f in files[:30]],
                "共": len(files)}
    if what == "market_region":
        from poc_pharma.shared import market_region as mr
        code = await mr.enterprise_region(user["enterprise_id"])
        return {"公司所在地区（联网搜索默认范围）": mr.label(code) if code else "没设过（按提问的语言判断：中文搜中国）"}
    if what == "kefu_budget":
        from poc_pharma import kefu_budget_api as kb
        r = await kb.get_kefu_budget(user=user)
        return {"客服每日上限": r.get("caps"), "今天已用": r.get("usage")}
    return {"error": f"不认识要查的「{what}」"}


async def _query_team(user: dict[str, Any], employee: str) -> dict[str, Any]:
    """我的团队的工作记录（组织架构·「对话里问别的团队也挡住」）：团队集合与「我的团队」页同一个判定（team_api.team_for）——问
    到不在自己团队里的人一律「只能查看你团队里的人」，不靠提示词。只给工作元数据，没有任何聊天原文、没有账号。"""
    from poc_pharma import team_api
    from poc_pharma.shared import org_route
    await org_route.refresh()
    team = team_api.team_for(user)
    if not team:
        return {"error": "你名下没有团队成员（组织架构里没有人把你设成上级），查不了团队的工作记录。"}
    uid_filter: int | None = None
    if employee:
        try:
            m = await _find_member(user, employee)
        except ValueError as exc:
            return {"error": str(exc)}
        if int(m["user_id"]) not in team:
            return {"error": "只能查看你团队里的人（直属和间接下属）的工作记录。"}
        uid_filter = int(m["user_id"])
    try:
        data = await team_api.overview_for(user, 7, uid_filter)
    except team_api.TeamNotFoundError:
        return {"error": "只能查看你团队里的人（直属和间接下属）的工作记录。"}
    rows = [{"姓名": x["name"], "职务": x["title"], "部门": x["dept"], "用 AI 办事次数": x["activity_count"],
             "活跃天数": x["active_days"], "拦截与合规提醒": x["risk_total"], "发起审批": x["approvals_submitted"]}
            for x in data.get("members") or []]
    out: dict[str, Any] = {"团队近 7 天工作记录": rows[:50], "说明": data.get("note")}
    if data.get("activity_note"):
        out["活跃度"] = data["activity_note"]
    return out


# ── 提议 / 执行（lucia_action）───────────────────────────────────────────────
class _Spec:
    def __init__(self, kind: str, roles: frozenset[str], stepup: bool = False):
        self.kind, self.roles, self.stepup = kind, roles, stepup


SPECS: dict[str, _Spec] = {
    "update_my_profile": _Spec("direct", ANY),
    "set_language": _Spec("direct", ANY),
    "set_flag": _Spec("confirm", BOSS, stepup=True),
    "rotate_invite_code": _Spec("confirm", BOSS, stepup=True),
    "approve_employee": _Spec("confirm", BOSS, stepup=True),
    "set_employee_role": _Spec("confirm", BOSS, stepup=True),
    "decide_approval": _Spec("confirm", BOSS, stepup=True),
    "set_kefu_budget": _Spec("confirm", BOSS),
    "set_role_capability": _Spec("confirm", BOSS, stepup=True),     # c 权限设置：按角色
    "set_person_capability": _Spec("confirm", BOSS, stepup=True),   # c 权限设置：按人
    "set_market_region": _Spec("confirm", BOSS),                    # 联网搜索默认地区（公司所在地）
    "open_page": _Spec("self", ANY),
    # 说一句话建专项小助手（shared/biz_actions·执行调界面按钮同一个函数）
    "create_assistant": _Spec("confirm", BOSS),
    "create_mini_app": _Spec("confirm", BIZ),     # 说一句话生成小应用（只出数据描述·老板和经理能建）
    # 一句话改规矩：额度 / 审批路线 / 超时 / 额度内免审批 / 企业规矩 / 大额线 / 多少钱以上要老板批（shared/rule_by_chat·角
    # 色在那边按项核：只老板；个人额度另认老板指定的管理员 / 打开了下发的上级·按其范围）
    "change_rule": _Spec("confirm", ANY, stepup=True),
}

# Argus（安全值守）页面按钮 / Argus 问答发起的确认卡：紧急锁定、解除锁定、定点下线、个人信息到期删除。**单独一张表**——
# 不进 SPECS：Nova / Esther 的 lucia_action 工具只认 SPECS（`_propose` 只查它），它们提议不了这几项；确认接口两张表都认
# （_spec_of）。四项都要老板 + 再验身（开了二次验证的用验证码）。
ARGUS_SPECS: dict[str, _Spec] = {
    "argus_lock": _Spec("confirm", BOSS, stepup=True),
    "argus_unlock": _Spec("confirm", BOSS, stepup=True),
    "argus_kick": _Spec("confirm", BOSS, stepup=True),
    "argus_purge": _Spec("confirm", BOSS, stepup=True),
}


# 计算结果写回飞书台账（shared/compute_ledger）。**单独一张表**——只由 main 的计算接口在算完后提出（propose_in_turn），
# Nova / Esther 的 lucia_action 提议不了；老板 / 经理点「确认」才写（写全公司看得到的台账）。
COMPUTE_SPECS: dict[str, _Spec] = {
    "compute_ledger_write": _Spec("confirm", BIZ),
}

# CRM 有确认的回写（shared/crm_writeback）。**单独一张表**——只由 main 的 /api/internal/crm 在同事起草后提出（
# propose_in_turn），Nova / Esther 的 lucia_action 提议不了；角色不限（能不能起草已按能力「客户资料与跟进」核过），确认
# 接口只认发起人；改商机（碰钱）另要再验身份。
CRM_SPECS: dict[str, _Spec] = {
    "crm_write": _Spec("confirm", ANY),
    "crm_write_deal": _Spec("confirm", ANY, stepup=True),
}


def _biz_actions() -> frozenset[str]:
    try:
        from poc_pharma.shared import biz_actions
        return biz_actions.ACTIONS
    except Exception:  # noqa: BLE001
        return frozenset()


_BIZ_ACTIONS = _biz_actions()


def _biz_page_specs() -> dict[str, _Spec]:
    """里只由页面按钮发起的确认卡（如面谈纪要「更新客户资料」）：不进 SPECS = 同事提议不了；角色在这里放开，执行时由
    biz_actions 按本人 + 能力权限再核（与对话里同一道）。"""
    try:
        from poc_pharma.shared import biz_actions
        return {a: _Spec("confirm", ANY) for a in biz_actions.PAGE_ACTIONS}
    except Exception:  # noqa: BLE001
        return {}


PAGE_SPECS: dict[str, _Spec] = _biz_page_specs()


def _spec_of(action: str) -> _Spec | None:
    return (SPECS.get(action) or ARGUS_SPECS.get(action) or COMPUTE_SPECS.get(action)
            or CRM_SPECS.get(action) or PAGE_SPECS.get(action))


async def _find_member(user: dict[str, Any], who: str) -> dict[str, Any]:
    from poc_pharma.shared import webauth
    who = (who or "").strip()
    if not who:
        raise ValueError("是哪位员工？请说名字或账号。")
    members = [m for m in await webauth.list_enterprise_members(user["enterprise_id"])
               if str(m.get("status") or "active") != "disabled"]   # 已注销的不参与
    exact = [m for m in members if who in (str(m.get("account") or ""), str(m.get("name") or ""))]
    cands = exact or [m for m in members if who in str(m.get("name") or "") or who in str(m.get("account") or "")]
    if len(cands) == 1:
        return cands[0]
    if not cands:
        raise ValueError(f"没找到员工「{who}」。")
    raise ValueError("匹配到多位员工：" + "、".join(str(m.get("name") or m.get("account")) for m in cands[:5])
                     + "——请说清是哪一位。")


async def _propose(user: dict[str, Any], action: str, p: dict[str, Any], chat_id: str) -> dict[str, Any]:
    spec = SPECS.get(action)
    if spec is None:
        return {"error": f"这个操作现在还不能在对话里办：{action}"}
    if not _role_ok(user, spec.roles):
        return {"error": "这个只有老板能做（和界面上一样）。"}
    tainted = False
    try:
        from poc_pharma.shared import taint
        tainted = await taint.is_tainted(chat_id)
    except Exception:  # noqa: BLE001
        tainted = False

    if action == "update_my_profile":
        fields = {k: p[k] for k in ("display_name", "preferred_name", "job_role", "personal_instructions")
                  if isinstance(p.get(k), str)}
        if not fields:
            return {"error": "要改哪一项？全名、称呼、职务还是给 Lucia 的个人指令？"}
        names = {"display_name": "全名", "preferred_name": "称呼", "job_role": "职务",
                 "personal_instructions": "给 Lucia 的个人指令"}
        lines = [f"{names[k]} → {v[:200]}" for k, v in fields.items()]
        if "personal_instructions" in fields:
            # 个人指令会注入他之后的每一轮对话——被上传资料/截图里藏的一句话改写就成了持久注入通道。一律走确认卡，并把原来那段给他看
            # （整段替换会覆盖原有指令）。
            old = ""
            try:
                from poc_pharma.shared import user_profile
                row = await user_profile.get_row(int(user["user_id"])) or {}
                old = str((user_profile.view(row) if row else {}).get("personal_instructions") or "")
            except Exception:  # noqa: BLE001 - 读不到原值也照样出卡（只是少一行对照）
                old = ""
            lines.append(f"原来的个人指令：{old[:200] or '（空）'}")
            card = _new_card("confirm", user, action, fields, "修改我的个人资料", lines)
        elif not tainted and (kind := _risk_kind(user, action, spec.kind)) != "confirm":
            before = await _profile_before(user, fields) if kind == "direct_undo" else None
            res = await _execute(user, action, fields)
            _audit("sys_action_direct", action=action, uid=user["user_id"])
            await _worklog_direct(user, action, [names[k] for k in fields], before)
            return {"ok": True, "已办": "个人资料已改：" + "；".join(lines), **res}
        else:
            card = _new_card("confirm", user, action, fields, "修改我的个人资料", lines)
    elif action == "set_language":
        lang = str(p.get("language") or "").strip().lower()
        if lang not in LANGS:
            return {"error": "支持的界面语言：简体中文 / English / Bahasa Melayu"}
        if tainted:   # 读过外部内容后不自动切（防被网页/文件里的话触发）
            card = _new_card("open", user, "open_page", {"page": "settings_language"}, "切换界面语言",
                             [f"想切到 {LANGS[lang]}：在「偏好设置」里选一下就行。"], target="设置")
            await _save_card(card, chat_id)
            return {"ok": True, "已给出按钮": "已放了「打开 偏好设置」按钮，请对方自己选语言。"}
        if not await _client_has_cards(chat_id):
            return {"error": "你现在用的界面版本不能由我切换语言——在「设置 → 偏好设置」里选一下就行。"}
        card = _new_card("client", user, action, {"language": lang}, f"界面语言：{LANGS[lang]}",
                         [f"已切换为 {LANGS[lang]}"], effect={"lang": lang})
        await _save_card(card, chat_id)
        return {"ok": True, "已办": f"界面语言切换为 {LANGS[lang]}（对话框里已生效）"}
    elif action == "open_page":
        tgt = str(p.get("page") or "").strip()
        if tgt not in OPEN_TARGETS:
            return {"error": "这个页面不在清单里，请告诉对方界面位置。"}
        need = OPEN_TARGET_ROLES.get(tgt)
        if need and not _role_ok(user, need):
            return {"error": "那个页面只有老板/经理能进（和界面菜单一致）。"}
        target, label = OPEN_TARGETS[tgt]
        card = _new_card("open", user, action, {"page": tgt}, label,
                         ["这件事需要你本人在页面上操作，点下面按钮直接打开。"], target=target)
    elif action == "set_flag":
        name = str(p.get("flag") or "").strip()
        key = FLAG_NAMES.get(name) or (name if name in FLAG_NAMES.values() else "")
        if not key:
            return {"error": "没有这个开关。可以说的有：" + "、".join(FLAG_NAMES)}
        on = bool(p.get("on"))
        from poc_pharma import dashboard_api as d
        snap = (await d.get_flags(user=user)).get("flags") or {}
        cn = next((c for c, k in FLAG_NAMES.items() if k == key), key)
        before = "开" if snap.get(key) else "关"
        if bool(snap.get(key)) == on:   # 「现在：关 → 改成：关」也弹卡——改前改后一样就不弹
            return {"ok": True, "无需改动": f"「{cn}」现在已经是{before}着的，不用改。"}
        card = _new_card("confirm", user, action, {"name": key, "on": on}, f"{'打开' if on else '关闭'}「{cn}」",
                         [f"现在：{before}", f"改成：{'开' if on else '关'}", "影响全公司"])
    elif action == "rotate_invite_code":
        card = _new_card("confirm", user, action, {}, "换新企业邀请码",
                         ["旧邀请码立即失效", "已注册的员工不受影响"])
    elif action in ("approve_employee", "set_employee_role"):
        role = str(p.get("role") or "").strip().lower()
        if role not in ROLES_CN:
            return {"error": "角色可选：经理 / 销售 / 运营 / 只读（老板不能在对话里设）。"}
        try:
            m = await _find_member(user, str(p.get("employee") or ""))
        except ValueError as exc:
            return {"error": str(exc)}
        if m.get("role") == "boss":
            return {"error": "老板的角色不能在这里改。"}
        nm = str(m.get("name") or m.get("account"))
        pending = m.get("status") == "pending"
        if not pending and m.get("role") == role:
            return {"ok": True, "无需改动": f"{nm} 现在已经是{ROLES_CN[role]}了，不用改。"}
        title = f"批准 {nm} 加入，设为{ROLES_CN[role]}" if pending else f"把 {nm} 的角色改成{ROLES_CN[role]}"
        lines = [f"员工：{nm}（{m.get('account')}）",
                 f"现在：{'待审批' if pending else ROLES_CN.get(str(m.get('role')), m.get('role'))}",
                 f"改成：{ROLES_CN[role]}"]
        card = _new_card("confirm", user, "approve_employee", {"user_id": int(m["user_id"]), "role": role},
                         title, lines)
    elif action == "decide_approval":
        try:
            ticket = int(p.get("ticket") or 0)
        except (TypeError, ValueError):
            ticket = 0
        decision = str(p.get("decision") or "").strip().lower()
        if not ticket or decision not in ("approve", "reject"):
            return {"error": "请说清单号和「批准」还是「驳回」。"}
        from poc_pharma.shared import approval_gate
        rows = await approval_gate.list_requests("PENDING", eid=user["enterprise_id"])
        row = next((r for r in rows if int(r["ticket_id"]) == ticket), None)
        if row is None:
            return {"error": f"#{ticket} 不在待审批里（不存在或已处理）。"}
        if decision == "approve" and approval_gate.PREVIEW_ONLY_AGENTS.get(row["agent"]):
            target, label = OPEN_TARGETS["content_publish"]
            card = _new_card("open", user, "open_page", {"page": "content_publish"}, label,
                             [f"#{ticket} 是对外发布的内容，要在内容中心预览里亲眼看过再确认。"], target=target)
        else:
            cm = str(p.get("comment") or "")[:500]
            card = _new_card("confirm", user, action, {"ticket": ticket, "action": decision, "comment": cm},
                             f"{'批准' if decision == 'approve' else '驳回'}审批单 #{ticket}",
                             [f"内容：{str(row['task_text'] or '')[:160]}", f"原因：{row['reason'] or ''}"]
                             + ([f"批注：{cm}"] if cm else []))
    elif action == "set_kefu_budget":
        try:
            cap = int(p.get("points_cap"))
        except (TypeError, ValueError):
            return {"error": "每天最多多少积分？请说一个数。"}
        if cap < 0 or cap > 100_000_000:
            return {"error": "上限要在 1 到 1 亿积分之间。"}
        if cap == 0:
            return {"error": "0 在系统里表示「不限额」。要暂停对外客服，可以说「先下线」；要设上限请说一个具体数。"}
        from poc_pharma import kefu_budget_api as kb
        cur = (await kb.get_kefu_budget(user=user)).get("caps") or {}
        if cur.get("points_cap") == cap:
            return {"ok": True, "无需改动": f"对外客服每日上限现在就是 {cap}，不用改。"}
        card = _new_card("confirm", user, action, {"points_cap": cap}, "设置对外客服每日积分上限",
                         [f"现在：{cur.get('points_cap', '默认')}", f"改成：{cap}", "到顶后对外客服当天只回固定话术"])
    elif action == "set_market_region":
        from poc_pharma.shared import market_region as mr
        code = mr.parse(str(p.get("region") or ""))
        if not code:
            return {"error": "认不出这个地区。可以说：" + "、".join(mr.label(c) for c in mr.REGIONS) + "、全球"}
        cur = await mr.enterprise_region(user["enterprise_id"])
        if cur == code:
            return {"ok": True, "无需改动": f"公司所在地区现在就是「{mr.label(code)}」，不用改。"}
        card = _new_card("confirm", user, action, {"region": code}, f"公司所在地区设为「{mr.label(code)}」",
                         [f"现在：{mr.label(cur) if cur else '没设过'}", f"改成：{mr.label(code)}",
                          "以后联网查和深度研究默认搜这里；话里说「全球」或别的国家时按话里的"])
    elif action in ("set_role_capability", "set_person_capability"):
        from poc_pharma.shared import capability_policy as cp
        cap = str(p.get("capability") or "").strip()
        gkey = cap if cap in cp.GROUPS else next((g for g, (n, _d, _t) in cp.GROUPS.items() if n == cap), "")
        if not gkey:
            return {"error": "没有这项能力。可以设的有：" + "、".join(n for n, _d, _t in cp.GROUPS.values())}
        gname = cp.GROUPS[gkey][0]
        reset = bool(p.get("reset"))
        on = bool(p.get("on"))
        if action == "set_role_capability":
            role = str(p.get("role") or "").strip().lower()
            if role not in cp.ROLES:
                return {"error": "角色可选：经理 / 销售 / 运营 / 只读（老板永远全部能用）。"}
            st = (await cp.view(user["enterprise_id"]))["roles"][role][gkey]
            cur = st["on"]
            n_all = len(cp.GROUPS[gkey][2])
            partial = (not st["custom"]) and st.get("factory") == "partial"
            if (reset and not st["custom"]) or (not reset and cur == on):
                return {"ok": True, "无需改动": f"{cp.ROLE_CN[role]}的「{gname}」现在就是{'能用' if cur else '不能用'}，不用改。"}
            after = "恢复出厂" if reset else ("能用" if on else "不能用")
            card = _new_card("confirm", user, action,
                             {"role": role, "group": gkey, "allowed": None if reset else on},
                             f"{cp.ROLE_CN[role]}：「{gname}」{after}",
                             [f"现在：{'出厂只开了一部分' if partial else ('能用' if cur else '不能用')}",
                              f"改成：{after}" + (f"（这一组 {n_all} 项全部{'放开' if on else '关掉'}）" if not reset else ""),
                              f"影响所有{cp.ROLE_CN[role]}（单独设置过的人以单独设置为准）",
                              "权限管控要开着才生效"])
        else:
            try:
                m = await _find_member(user, str(p.get("employee") or ""))
            except ValueError as exc:
                return {"error": str(exc)}
            if m.get("role") == "boss":
                return {"error": "老板永远全部能用，不用单独设置。"}
            nm = str(m.get("name") or m.get("account"))
            after = "跟随角色" if reset else ("能用" if on else "不能用")
            card = _new_card("confirm", user, action,
                             {"user_id": int(m["user_id"]), "group": gkey, "allowed": None if reset else on},
                             f"{nm}：「{gname}」{after}",
                             [f"员工：{nm}（{ROLES_CN.get(str(m.get('role')), m.get('role'))}）", f"改成：{after}",
                              "只影响这一个人，优先于角色设置", "权限管控要开着才生效"])
    elif action == "change_rule":   # C6-3：规范化 + 改前 / 改后在 shared/rule_by_chat，出卡 / 执行仍在这里
        from poc_pharma.shared import rule_by_chat
        res = await rule_by_chat.propose(user, p, find_member=_find_member)
        if res.get("ok"):
            return res
        if not isinstance(res.get("card"), dict):
            return {"error": str(res.get("error") or "这个改动现在办不了")}
        rc = res["card"]
        card = _new_card("confirm", user, action, dict(rc["params"]), str(rc["title"]), list(rc["lines"]))
    elif action in _BIZ_ACTIONS:   # （shared/biz_actions）：规范化 + 卡片说明在那边，出卡 / 执行仍在这里
        from poc_pharma.shared import biz_actions
        res = await biz_actions.propose(user, action, p)
        if not isinstance(res.get("card"), dict):
            return {"error": str(res.get("error") or "这个操作暂不支持")}
        c = res["card"]
        card = _new_card("confirm", user, action, dict(c["params"]), str(c["title"]), list(c["lines"]))
    else:   # pragma: no cover - SPECS 与分支一一对应（测试锁）
        return {"error": "这个操作暂不支持"}

    if tainted and card["kind"] == "confirm":
        card["lines"] = ["⚠️ 这条操作是在读过外部资料（网页/上传文件/客户消息）之后提出的，请核对是不是你本人的意思"] + card["lines"]
    if not await _client_has_cards(chat_id):
        # 界面版本太旧显示不了卡片 → 不弹卡、如实说（不然 AI 说「已弹出确认卡」用户却看不到）
        where = OPEN_TARGETS.get(str(card.get("params", {}).get("page", "")), ("", ""))[0] if card["kind"] == "open" else ""
        return {"error": "你现在用的界面版本显示不了确认卡——请刷新网页（或更新桌面版）后再说一次；"
                         + (f"也可以直接到「{where.lstrip('@')}」页面自己操作。" if where and not where.startswith("@") else
                            "也可以直接到对应页面自己操作。")}
    await _save_card(card, chat_id)
    _audit("sys_action_proposed", action=card["action"], kind=card["kind"], uid=user["user_id"], tainted=tainted)
    if card["kind"] == "open":
        return {"ok": True, "已给出按钮": f"已在对话里放了「打开 {card['title']}」按钮，请对方自己在页面上办。"}
    return {"ok": True, "已弹确认卡": f"已在对话里弹出确认卡「{card['title']}」，对方点「确认」才会生效；"
                                      "请告诉对方去点确认，别说已经办好。"}


def _risk_kind(user: dict[str, Any], action: str, base_kind: str) -> str:
    """三档执行器读动作风险分级（shared/action_risk）——没有企业覆盖时原样返回 SPECS 的档（逐字节对拍）；企业把「直接办」的动
    作调严：中 = 照办 + 记一条可撤销 / 高 = 改出确认卡。读不了 = 原样。"""
    try:
        from poc_pharma.shared import action_risk
        return action_risk.sys_kind(user.get("enterprise_id"), action, base_kind)
    except Exception:  # noqa: BLE001
        return base_kind


async def _profile_before(user: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any] | None:
    """中风险（可撤销）时：改之前的原值（只取这次要改的几项）。读不到 → None（照办，只是这条不可撤销）。"""
    try:
        from poc_pharma.shared import user_profile
        row = await user_profile.get_row(int(user["user_id"])) or {}
        v = user_profile.view(row) if row else {}
        return {k: str(v.get(k) or "") for k in fields}
    except Exception:  # noqa: BLE001
        return None


async def _worklog_direct(user: dict[str, Any], action: str, field_names: list[str],
                          before: dict[str, Any] | None) -> None:
    """「直接办」的也进 AI 工作日志（只记改了哪几项·不记值）；中风险带上撤销办法。绝不抛。"""
    try:
        from poc_pharma.shared import ai_worklog
        uid = int(user["user_id"])
        await ai_worklog.record(user.get("enterprise_id"), action, actor="system", actor_uid=uid, owner_uid=uid,
                                summary="个人资料已改：" + "、".join(field_names), why="本人在对话里要求",
                                basis="平台规则：只影响自己的设置直接办",
                                undo=("profile_restore", {"uid": uid, "fields": before}) if before is not None else None)
    except Exception:  # noqa: BLE001
        pass


async def _execute(user: dict[str, Any], action: str, params: dict[str, Any]) -> dict[str, Any]:
    """真执行：调用界面按钮背后的同一个接口函数（角色闸已由调用方核过；再验身份由确认接口负责）。"""
    from poc_pharma import dashboard_api as d
    if action == "update_my_profile":
        from poc_pharma import profile_api as pa
        r = await pa.me_profile_update(pa.ProfileUpdateBody(**params), user=user)
        return {"profile": {k: r.get(k) for k in ("display_name", "preferred_name", "job_role") if k in r}}
    if action == "set_flag":
        return await d.set_flag(d.SetFlagBody(name=params["name"], on=bool(params["on"])), user=user)
    if action == "rotate_invite_code":
        return await d.rotate_invite_code(user=user)
    if action == "approve_employee":
        return await d.approve_employee(d.ApproveEmployeeBody(user_id=params["user_id"], role=params["role"]),
                                        user=user)
    if action == "decide_approval":
        return await d.approvals_decide(d.ApprovalDecideBody(**params), user=user)
    if action == "set_kefu_budget":
        from poc_pharma import kefu_budget_api as kb
        return await kb.set_kefu_budget(kb.KefuBudgetBody(points_cap=params["points_cap"]), user=user)
    if action == "set_market_region":
        from poc_pharma.shared import market_region as mr
        from poc_pharma.shared import tenant
        await mr.set_enterprise_region(user["enterprise_id"], params["region"])
        if not await tenant.is_multi_tenant():   # 单租户（客户机）：请求上下文没有企业号 → 同时写本机键
            await mr.set_enterprise_region(None, params["region"])
        return {"ok": True, "region": mr.label(params["region"])}
    if action == "set_role_capability":
        from poc_pharma import capability_api as ca
        return await ca.set_role_capability(ca.RoleCapBody(**params), user=user)
    if action == "set_person_capability":
        from poc_pharma import capability_api as ca
        return await ca.set_person_capability(ca.PersonCapBody(**params), user=user)
    if action == "change_rule":
        from poc_pharma.shared import rule_by_chat
        return await rule_by_chat.execute(user, params)
    if action in ARGUS_SPECS:
        return await _execute_argus(user, action, params)
    if action in CRM_SPECS:
        from poc_pharma.shared import crm_writeback
        return await crm_writeback.execute(user, params)
    if action in COMPUTE_SPECS:
        from poc_pharma.shared import compute_ledger
        res = await compute_ledger.write(user, params)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=str(res.get("error") or "没有写"))
        return res
    if action in _BIZ_ACTIONS or action in PAGE_SPECS:
        from poc_pharma.shared import biz_actions
        return await biz_actions.execute(user, action, params)
    raise HTTPException(status_code=400, detail="这个操作不能执行")


async def _execute_argus(user: dict[str, Any], action: str, params: dict[str, Any]) -> dict[str, Any]:
    """Argus 四项（只由确认接口在核过发起人 + 老板 + 再验身之后调）。业务拒绝 → 400（确认卡可改正后再点）。"""
    from poc_pharma.shared import lockdown
    if action == "argus_lock":
        res = await lockdown.lock(user, reason=str(params.get("reason") or ""), channel="dashboard")
    elif action == "argus_unlock":
        res = await lockdown.unlock(user, channel="dashboard")
    elif action == "argus_kick":
        res = await lockdown.kick(user, target_uid=params.get("target_uid"),
                                  device_id=str(params.get("device_id") or ""), channel="dashboard")
    else:
        from poc_pharma.shared import argus_retention
        kind = str(params.get("kind") or "")
        if kind not in ("resume", "staff", "chat"):
            raise HTTPException(status_code=400, detail="不认识要删的这一类")
        res = await argus_retention.purge(user.get("enterprise_id"), kind,
                                          by=str(user.get("name") or user.get("account") or user.get("user_id")))
        res = {"ok": True, **res} if isinstance(res, dict) and "ok" not in res else res
    if isinstance(res, dict) and res.get("ok") is False:
        raise HTTPException(status_code=400, detail=str(res.get("error") or "没有执行"))
    return res


async def propose_card(user: dict[str, Any], action: str, params: dict[str, Any], title: str,
                       lines: list[str]) -> dict[str, Any]:
    """页面按钮 / Argus 问答用：建一张确认卡（不进任何对话轮次）→ 返回给前端看的卡片。
    执行仍走 /api/dashboard/sys-actions/{id}/confirm（只认发起人·老板·再验身·只执行一次·10 分钟过期）。"""
    spec = _spec_of(action)
    if spec is None or spec.kind != "confirm":
        raise ValueError("unknown action")
    if not _role_ok(user, spec.roles):
        raise PermissionError("role")
    card = _new_card("confirm", user, action, dict(params or {}), title, list(lines))
    r = await _redis()
    await r.set(f"sysact:card:{card['id']}", json.dumps(card, ensure_ascii=False), ex=CARD_TTL)
    _audit("sys_action_proposed", action=action, kind="confirm", uid=user.get("user_id"), tainted=False, via="page")
    return _public(card)


async def propose_in_turn(user: dict[str, Any], action: str, params: dict[str, Any], title: str,
                          lines: list[str], chat_id: str) -> dict[str, Any]:
    """main 自己的接口（计算写回台账）在对话这一轮里弹一张确认卡（随 done 帧给前端）。界面显示不了卡 / 角色不对 → {"error":
    人话}；弹了 → {"ok": True}。执行仍走确认接口（只认发起人·只执行一次·10 分钟）。"""
    spec = COMPUTE_SPECS.get(action) or CRM_SPECS.get(action)
    if spec is None or spec.kind != "confirm":
        return {"error": "这个操作不能弹确认卡"}
    if not _role_ok(user, spec.roles):
        return {"error": "这一步要老板或经理在对话里确认。"}
    if not await _client_has_cards(chat_id):
        return {"error": "你现在用的界面版本显示不了确认卡——请刷新网页（或更新桌面版）后再说一次。"}
    card = _new_card("confirm", user, action, dict(params or {}), title, list(lines))
    await _save_card(card, chat_id)
    _audit("sys_action_proposed", action=action, kind="confirm", uid=user.get("user_id"), tainted=False,
           via="crm" if action in CRM_SPECS else "compute")
    return {"ok": True}


# ── 内部接口：AI 同事 → main ───────────────────────────────────────────────────
class _InternalBody(BaseModel):
    model_config = ConfigDict(extra="ignore")
    chat_id: str = ""
    op: str = ""                      # query | action
    what: str = ""
    action: str = ""
    params: dict[str, Any] = {}


async def _internal_ok(request: Request) -> None:
    """内部接口准入：同事服务的内部服务令牌（`internal_auth`·Nova/Esther 的 lucia_* 工具带的就是它）+ 不带转发头 + 来源回环/
    私网。不过 → 403（不说明原因）。（上线实测）：加固时误换成自愈接口那套令牌（x-selfheal-token），调用方带的是内部服
    务令牌→ 对话里改设置/查积分全部 403；测试把守卫整个替身掉了没抓到。现在令牌按调用方实际带的认，测试用真请求头走一
    遍。"""
    from poc_pharma.shared import internal_auth, selfheal
    host = getattr(getattr(request, "client", None), "host", None)
    if any(request.headers.get(h) for h in selfheal._FWD_HEADERS) or not selfheal._client_ok(host):
        raise HTTPException(status_code=403, detail="forbidden")
    if not await internal_auth.check(request.headers):
        raise HTTPException(status_code=403, detail="forbidden")


@router.post("/api/internal/sys-action")
async def internal_sys_action(body: _InternalBody, request: Request) -> dict[str, Any]:
    await _internal_ok(request)
    try:
        user = await _user_from_chat(body.chat_id)
    except ValueError as exc:
        return {"error": str(exc)}
    if body.op == "action" and ":sys:api" in str(body.chat_id or ""):
        # 开放接口进来的对话（外部系统代账号调用）只能查、不能改系统设置——确认卡也没人能点
        return {"error": "经开放接口进来的请求不能改系统设置或权限；请老板在 Lucia 网页版或桌面端里办。"}
    try:
        if body.op == "query":
            return await _query(user, body.what, dict(body.params or {}))
        if body.op == "action":
            return await _propose(user, body.action, dict(body.params or {}), body.chat_id)
    except HTTPException as exc:
        return {"error": str(exc.detail)}
    return {"error": "未知操作"}


# ── 确认 / 取消：前端按钮（登录会话）──────────────────────────────────────────
async def _load(card_id: str) -> tuple[Any, dict[str, Any] | None]:
    r = await _redis()
    raw = await r.get(f"sysact:card:{card_id}")
    return r, (json.loads(raw) if raw else None)


def _current_user_dep() -> Any:
    from poc_pharma.dashboard_api import current_user
    return current_user


@router.post("/api/dashboard/sys-actions/{card_id}/confirm")
async def confirm_card(card_id: str, user: dict[str, Any] = Depends(_current_user_dep())) -> dict[str, Any]:
    r, card = await _load(card_id)
    if card is None or card.get("kind") != "confirm":
        raise HTTPException(status_code=410, detail="这张确认卡已过期，请在对话里再说一次。")
    if int(card["uid"]) != int(user.get("user_id") or -1) or card["eid"] != user.get("enterprise_id"):
        raise HTTPException(status_code=403, detail="只有发起的人能确认这张卡。")
    spec = _spec_of(card["action"])
    if spec is None or not _role_ok(user, spec.roles):
        raise HTTPException(status_code=403, detail="无权访问此功能")
    if spec.stepup:
        from poc_pharma.shared import stepup
        await stepup.require_recent(user)          # 428 → 前端 withReauth 弹框验身后重放
    if not await r.set(f"sysact:done:{card_id}", "1", nx=True, ex=CARD_TTL):
        raise HTTPException(status_code=409, detail="这张卡已经处理过了。")
    if not await r.get(f"sysact:card:{card_id}"):   # 拿锁前一刻被取消 → 不执行
        await r.delete(f"sysact:done:{card_id}")
        raise HTTPException(status_code=410, detail="这张确认卡已取消或过期，请在对话里再说一次。")
    try:
        res = await _execute(user, card["action"], card["params"])
    except HTTPException:
        await r.delete(f"sysact:done:{card_id}")   # 没办成（如 428 之外的业务拒绝）→ 允许改正后再点
        raise
    except Exception as exc:   # 非业务异常（库/缓存抖动）也释放，并如实说可能已部分生效
        await r.delete(f"sysact:done:{card_id}")
        _audit("sys_action_error", action=card["action"], err=type(exc).__name__)
        raise HTTPException(status_code=500, detail="这次没办完，可能已部分生效——请到对应页面看一眼再决定要不要重试。") from None
    await r.delete(f"sysact:card:{card_id}")
    _audit("sys_action_confirmed", action=card["action"], uid=user.get("user_id"))
    return {"ok": True, "title": card["title"], "result": res}


@router.post("/api/dashboard/sys-actions/{card_id}/cancel")
async def cancel_card(card_id: str, user: dict[str, Any] = Depends(_current_user_dep())) -> dict[str, Any]:
    r, card = await _load(card_id)
    if card is None:
        return {"ok": True}
    if int(card["uid"]) != int(user.get("user_id") or -1):
        raise HTTPException(status_code=403, detail="只有发起的人能取消这张卡。")
    await r.delete(f"sysact:card:{card_id}")
    _audit("sys_action_cancelled", action=card["action"], uid=user.get("user_id"))
    return {"ok": True}
