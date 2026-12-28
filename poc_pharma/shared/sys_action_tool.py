"""AI 同事的「系统操作」工具（对话里控制系统·Nova / Esther 挂）。

同事只负责**听懂要办什么**；认人、查权限、分档（直接办/确认卡/本人办）、执行全在 main 的
`/api/internal/sys-action`（`poc_pharma/sys_actions_api.py`）——这里只把**本会话的 chat_id**（来自上下文，
不是模型填的参数）连同要办的事交上去。模型入参里没有任何身份字段，冒充不了别人。
"""
from __future__ import annotations

import os
from typing import Any

_MAIN = os.getenv("MAIN_URL", "http://main:8000").rstrip("/")

LUCIA_QUERY_SCHEMA: dict[str, Any] = {
    "name": "lucia_query",
    "description": (
        "查看 Lucia 系统里的设置和状态（只读）：积分余额、待审批单、企业邀请码、功能开关现状、员工名单、"
        "知识库资料清单、对外客服每日上限、我的团队近 7 天工作记录。\n"
        "何时用：对方问「还剩多少积分」「有什么要我批的」「邀请码多少」「自动记忆开着吗」「我团队这周干了什么」等。\n"
        "积分余额与团队工作记录谁都能问（团队只认组织架构里他名下的人，问到别的团队工具会拒绝）；"
        "待审批：老板查全部待批，审批链上的上级（或老板的代批人）查轮到自己批的；其余只有老板能查——"
        "别人问时工具会如实拒绝，照实转告即可。团队工作记录只有次数与类别，没有任何聊天内容。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "what": {"type": "string",
                     "enum": ["points", "approvals", "invite_code", "flags", "employees", "kb_files", "kefu_budget",
                              "market_region", "team"],
                     "description": "points=积分余额 approvals=待审批 invite_code=邀请码 flags=功能开关 "
                                    "employees=员工名单 kb_files=知识库资料 kefu_budget=对外客服每日上限 "
                                    "market_region=公司所在地区（联网搜索默认范围） team=我的团队近 7 天工作记录"},
            "employee": {"type": "string", "description": "team：只看团队里某一位（名字或账号）；不填=整个团队"},
        },
        "required": ["what"],
    },
}

LUCIA_ACTION_SCHEMA: dict[str, Any] = {
    "name": "lucia_action",
    "description": (
        "替对方操作 Lucia 系统（对方在对话里说「把我的称呼改成…」「把自动记忆关了」「41 号驳回」「小李改成经理」"
        "「销售不能改价」「给小李开经营数据」等）。\n"
        "系统会自己决定怎么办：改自己的资料、切界面语言=直接办好；影响全公司的（开关、邀请码、批员工、改角色、"
        "批审批单、客服上限）=在对话里弹确认卡，对方点「确认」才生效——这时要告诉对方去点确认，绝不说已经办好；"
        "说「建一个报销助手 / HR 答疑助手」= action=create_assistant（弹确认卡·只有老板能建）；"
        "说「做一个巡检表 / 报名表 / 请假审批」= action=create_mini_app（只给字段和步骤的数据描述，弹确认卡·老板和经理能建）；\n"
        "老板说公司规矩怎么定：「5 万以上的单子要我批」= action=change_rule, rule_kind=approval_threshold, amount=50000；"
        "「张三让价上限改成 8%」= rule_kind=quota, employee=张三, quota_item=discount_pct, limit=8；"
        "「以后验收都以客户签字为准」= rule_kind=company_rule, rule_text=原话, rule_field=验收状态, rule_source=客户签字的验收单；"
        "「额度内的单子自动通过」= rule_kind=autopass, on=true；「审批直达能终审的人」= rule_kind=route_mode, route_mode=direct；"
        "「大额审批线改成 3 万」= rule_kind=risk_line, amount=30000——都弹确认卡（写明改前改后，确认时要再验证身份），"
        "只有老板能改（管理员只能改自己管理范围里的人的额度）；价格红线、受管制品、风控判定本身改不了；\n"
        "密码、二次验证、设备、删账户、上传文件、清空知识库、删红线词、对外发布确认、接渠道=只能本人办，"
        "用 action=open_page 给对方一个直达按钮。\n"
        "不要用：改价（找 Iris）、查业务数据（用业务工具）。权限与界面按钮完全相同，做不了就照实说。"
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "action": {"type": "string",
                       "enum": ["update_my_profile", "set_language", "set_flag", "rotate_invite_code",
                                "approve_employee", "set_employee_role", "decide_approval", "set_kefu_budget",
                                "set_role_capability", "set_person_capability", "set_market_region", "open_page",
                                "create_assistant", "create_mini_app", "change_rule"]},
            "display_name": {"type": "string", "description": "update_my_profile：全名"},
            "preferred_name": {"type": "string", "description": "update_my_profile：希望怎么称呼（如 王总）"},
            "job_role": {"type": "string", "description": "update_my_profile：职务代码 owner_exec/sales/service/finance/hr/operations/engineering/other"},
            "personal_instructions": {"type": "string", "description": "update_my_profile：给 Lucia 的个人指令（整段替换）"},
            "language": {"type": "string", "enum": ["zh", "en", "ms"], "description": "set_language"},
            "flag": {"type": "string", "description": "set_flag：开关在界面上的名字，如「自动记忆」「联网查询」「早会互聊」"},
            "on": {"type": "boolean", "description": "set_flag / change_rule·autopass：true=打开 false=关闭"},
            "employee": {"type": "string", "description": "approve_employee / set_employee_role / change_rule·quota：员工名字或账号"},
            "role": {"type": "string", "enum": ["manager", "sales", "ops", "default"],
                     "description": "经理/销售/运营/只读"},
            "ticket": {"type": "integer", "description": "decide_approval：审批单号"},
            "decision": {"type": "string", "enum": ["approve", "reject"], "description": "decide_approval"},
            "comment": {"type": "string", "description": "decide_approval：批注（可空）"},
            "points_cap": {"type": "integer", "description": "set_kefu_budget：对外客服每天最多花多少积分"},
            "capability": {"type": "string",
                           "description": "set_role_capability / set_person_capability：能力名，如「改价与上下架」「经营数据与报表」"
                                          "「客户资料与跟进」「报价与产品资料」「内容与发布」「联网查询」「深度研究」「公司文件」"
                                          "「项目与流程」「招聘简历」「批量触达与客情」「子助手拆活」"},
            "reset": {"type": "boolean", "description": "set_role_capability=恢复出厂；set_person_capability=跟随角色；"
                                                       "change_rule·quota=恢复跟随角色 / 不设"},
            "region": {"type": "string", "description": "set_market_region：公司所在地区，如「中国」「马来西亚」「新加坡」「全球」"},
            "assistant_name": {"type": "string", "description": "create_assistant：助手名字，如「报销助手」「HR 答疑助手」"},
            "assistant_purpose": {"type": "string", "description": "create_assistant：这个助手管什么、怎么答（对方原话概括）"},
            "assistant_capabilities": {"type": "array", "items": {"type": "string"},
                                       "description": "create_assistant：要挂的能力名，如「查公司资料」「客户资料与跟进」"
                                                      "「经营数据与报表」「报价与产品资料」；只查资料就填「查公司资料」"},
            "assistant_kb": {"type": "array", "items": {"type": "string"},
                             "description": "create_assistant：要挂的资料名（知识库里的文件名或其中几个字）；全部资料填「全部」；不挂资料不填"},
            "assistant_roles": {"type": "array", "items": {"type": "string", "enum": ["manager", "sales", "ops", "default"]},
                                "description": "create_assistant：除老板外谁能用（经理/销售/运营/只读）；不填=只有老板"},
            "app_name": {"type": "string", "description": "create_mini_app：小应用名字，如「门店巡检表」「活动报名表」「请假审批」"},
            "app_kind": {"type": "string", "enum": ["form", "checklist", "approval"],
                         "description": "create_mini_app：form=表单 checklist=检查表（巡检）approval=要审批的流程"},
            "app_fields": {"type": "array", "items": {"type": "string"},
                           "description": "create_mini_app：要填的字段，每项写「名称」或「名称:类型」或「名称:单选:选项1/选项2」；"
                                          "类型可写 文字/多行文字/数字/日期/单选/多选/是 / 否/检查项（正常 / 异常）"},
            "app_steps": {"type": "array", "items": {"type": "string"},
                          "description": "create_mini_app：审批步骤（只 approval 用），按顺序写「经理」「老板」或「上级」"},
            "app_roles": {"type": "array", "items": {"type": "string", "enum": ["manager", "sales", "ops", "default"]},
                          "description": "create_mini_app：谁能填（不填=全员）"},
            "rule_kind": {"type": "string",
                          "enum": ["quota", "route_mode", "step_timeout", "autopass", "company_rule", "risk_line",
                                   "approval_threshold"],
                          "description": "change_rule：quota=某人或某角色的额度 route_mode=审批路线 step_timeout=每一级超时 "
                                         "autopass=额度内免审批 company_rule=企业规矩（以什么为准） risk_line=大额审批线 "
                                         "approval_threshold=多少钱以上要老板批"},
            "quota_item": {"type": "string", "enum": ["deal_amount", "discount_pct", "price_change_pct", "gift_spend"],
                           "description": "change_rule·quota：deal_amount=单笔成交金额 discount_pct=让价幅度 "
                                          "price_change_pct=改正常价幅度 gift_spend=客情单笔"},
            "limit": {"type": "number", "description": "change_rule·quota：额度数（金额填元、幅度填百分数如 8）；恢复跟随角色用 reset=true"},
            "amount": {"type": "number", "description": "change_rule·risk_line / approval_threshold：金额（元），如 5 万填 50000"},
            "route_mode": {"type": "string", "enum": ["stepwise", "direct"],
                           "description": "change_rule·route_mode：stepwise=逐级审批 direct=直达能终审的人"},
            "timeout_hours": {"type": "integer", "description": "change_rule·step_timeout：每一级超时几个小时（0=只催办）"},
            "rule_text": {"type": "string", "description": "change_rule·company_rule：老板要定的规矩（原话概括）"},
            "rule_field": {"type": "string", "description": "change_rule·company_rule：针对什么信息，如「验收状态」「回款」（必填·没说清就先问）"},
            "rule_source": {"type": "string", "description": "change_rule·company_rule：以什么为准，如「客户签字的验收单」「银行流水」（必填·没说清就先问）"},
            "page": {"type": "string",
                     "enum": ["password", "two_factor", "devices", "sign_out_all", "delete_account", "avatar_upload",
                              "reset_employee_password", "kb_upload", "kb_clear", "redline_remove",
                              "content_publish", "price_import", "connect_feishu", "connect_channels",
                              "mcp_connection"],
                     "description": "open_page：要本人办的那件事"},
        },
        "required": ["action"],
    },
}


def _chat_id() -> str:
    try:
        from poc_pharma.shared.kb_tool import current_chat_id
        return current_chat_id.get() or ""
    except Exception:  # noqa: BLE001
        return ""


async def _call(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        from poc_pharma.shared import internal_auth
        from poc_pharma.shared.http_client import get_client
        resp = await get_client().post(f"{_MAIN}/api/internal/sys-action", json=payload,
                                       headers=await internal_auth.headers(), timeout=20.0)
        if resp.status_code != 200:
            return {"error": "系统操作这会儿没连上，请稍后再试。"}
        data = resp.json()
        return data if isinstance(data, dict) else {"error": "系统操作返回异常"}
    except Exception:  # noqa: BLE001
        return {"error": "系统操作这会儿没连上，请稍后再试。"}


async def lucia_query(what: str = "", employee: str = "", **_: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"chat_id": _chat_id(), "op": "query", "what": str(what or "")}
    if employee:
        payload["params"] = {"employee": str(employee)[:80]}
    return await _call(payload)


async def lucia_action(action: str = "", **params: Any) -> dict[str, Any]:
    return await _call({"chat_id": _chat_id(), "op": "action", "action": str(action or ""), "params": params})
