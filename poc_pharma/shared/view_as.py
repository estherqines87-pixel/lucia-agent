"""以某人的视角看：老板切到某个员工的视角，只读看他**能看什么、能让 AI 做什么**。

- **不登录成他**：不发会话、不借他的身份调任何接口；全部用现成判定现算——页面按与前端同一张角色表（`PAGES`·锁测试核对
  LiquidApp 的 HOME_MENU / MENU_ROLES）；AI 能力按 `rbac` 的真实规则（权限管控关着 = 全部能用·`rbac._enabled()`）+
  `capability_policy.decide_for`；额度按 `quota_policy.detail`；他发起的审批按 `org_route.plan` 走谁。
- **不显示他的聊天原文**、不显示个人指令内容（只说设没设）；不出任何价格与经营数字。
- 每次查看留痕 `view_as`（谁看了谁·不带内容）。
"""
from __future__ import annotations

from typing import Any

MSG: dict[str, str] = {
    "not_found": "找不到这个人（只能看本公司的成员）",
    "boss": "老板能看全部页面、能用全部能力，不受额度限制",
    "rbac_off": "「权限管控」关着：现在所有人都能让 AI 做全部的事（打开后才按角色和能力设置管）",
    "chat_own": "聊天原文：只看得到自己的",
    "factory_on": "看得到出厂价（底价）",
    "factory_off": "看不到出厂价（底价）",
    "biz_on": "看得到经营数据（销售额、库存、报表）",
    "biz_off": "看不到经营数据（销售额、库存、报表）",
    "disabled": "这个账号已停用：登录不了，AI 同事也不接他的话",
    "legacy": "只老板批（没设组织架构，或他的上级就是老板）",
    "regulated": "受管制品类的价格任何人都看不到（包括老板）",
}
# 侧栏页面 → 能看的角色（None = 所有人）；cond = 额外条件。必须与前端 LiquidApp 的 HOME_MENU / MENU_ROLES 一致（锁测试
# 核对）。cond 写 "cap:<能力组>" = 按能力出现：老板把这项能力开给谁，谁的侧栏就出现——与前端 MENU_CAPS 一致（同一把锁核
# 对）。
PAGES: list[tuple[str, tuple[str, ...] | None, str]] = [
    # 与 LiquidApp HOME_MENU 逐项同序、角色与 MENU_ROLES 一致（test_b4_view_as 锁·合并后补齐各批新页）
    ("对话中枢", None, ""), ("全局搜索", None, ""), ("经营概览", None, ""), ("经营周报", ("boss", "manager"), ""),
    ("台账中心", None, ""),
    ("销售协作", None, ""), ("价格管理", ("boss", "manager"), ""), ("内容中心", None, ""), ("客户管家", None, ""),
    ("业务全景", None, ""),   # 所有人能进·员工只看得到自己负责 / 接待过的客户；金额只给自己**负责**客户的白名单项（D2-1·企业可关·后端过滤）
    ("渠道与数据", ("boss", "manager"), ""),
    ("经营提醒", ("boss", "manager"), ""), ("凭证草稿", None, "cap:voucher"),   # 凭证草稿 按能力「凭证起草」出现
    ("项目交付", None, ""), ("市场调研", None, ""), ("深度研究", None, ""), ("知识库", None, ""), ("单据识别", None, ""),
    ("简历筛选", None, ""), ("分析工具", None, ""), ("助手与自动化", None, ""),
    ("审批中心", None, "org"), ("我的团队", None, "team"), ("组织管理", None, "org_admin"), ("AI 同事月报", ("boss", "manager"), ""), ("员工与权限", ("boss",), ""),
    ("团队管理", ("boss",), ""), ("行为监控", ("boss",), ""), ("安全值守", ("boss",), ""),
    ("成本与用量", ("boss",), ""), ("我的积分", ("boss",), ""),
    ("系统上线", None, ""), ("系统状态", ("boss",), ""),
    ("隔离与演练", ("boss",), ""), ("帮助与工单", None, ""),
    ("设置", None, ""),
]
COND_NOTE: dict[str, str] = {"org": "设了组织架构才有", "team": "有下属才有", "org_admin": "被指定为管理员或可以给下属开能力时才有",
                             "cap:voucher": "有「凭证起草」能力才有（出厂老板和经理有，老板可以开给别人）"}


def _cap_page_ok(cap: str, eid: Any, uid: Any, role: str) -> bool:
    """按能力出现的页面：这个人此刻有没有这项能力（与该页接口的准入同口径）。不认识的能力组 → 不出现。"""
    if cap == "voucher":
        from poc_pharma.shared import voucher_draft
        return voucher_draft.can_use_for(eid, uid, role)
    return False


def _pages(role: str, *, org_on: bool, has_team: bool, org_admin: bool,
           eid: Any = None, uid: Any = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for name, roles, cond in PAGES:
        ok = roles is None or role in roles
        if ok and cond == "org":
            ok = role == "boss" or org_on
        elif ok and cond == "team":
            ok = has_team
        elif ok and cond == "org_admin":
            ok = role != "boss" and org_admin
        elif ok and cond.startswith("cap:"):
            ok = _cap_page_ok(cond[4:], eid, uid, role)
        out.append({"page": name, "visible": bool(ok), "note": COND_NOTE.get(cond, "") if cond else ""})
    return out


def _capabilities(eid: int, uid: int, role: str) -> list[dict[str, Any]]:
    from poc_pharma.shared import capability_policy as cp
    from poc_pharma.shared import rbac
    rbac_on = rbac._enabled()
    base = rbac.ROLE_TOOLS.get(role, rbac.ROLE_TOOLS["default"])
    out: list[dict[str, Any]] = []
    for key, (name, desc, tools) in cp.GROUPS.items():
        if role == "boss" or not rbac_on:
            n_ok = len(tools)
        else:
            n_ok = 0
            for tool in tools:
                v = cp.decide_for(eid, uid, role, tool)
                if (bool(v) if v is not None else (base == rbac._ALL or tool in base)):
                    n_ok += 1
        state = "all" if n_ok == len(tools) else ("partial" if n_ok else "none")
        out.append({"group": key, "name": name, "desc": desc, "state": state})
    return out


def _quotas(eid: int, uid: int, role: str) -> list[dict[str, Any]]:
    from poc_pharma.shared import quota_items
    from poc_pharma.shared import quota_policy as qp
    out: list[dict[str, Any]] = []
    for item in quota_items.WIRED:
        d = qp.detail(uid, item, None, eid=eid, role=role)
        lim = None if d is None else d["limit"]
        out.append({"item": item, "name": quota_items.ITEMS[item]["name"], "unit": quota_items.ITEMS[item]["unit"],
                    "limit": None if lim is None or lim == float("inf") else float(lim), "unlimited": lim == float("inf"),
                    "source": None if d is None else str(d.get("source") or ""),
                    "desc": qp.describe_source(item, d) if d is not None else "不适用（这一项没给他设额度，照原来的规则走）"})
    return out


async def view(eid: int, target_uid: int, *, viewer: dict[str, Any] | None = None) -> dict[str, Any]:
    """target 的视角（只读）。不在本企业 → LookupError。"""
    from poc_pharma.db import db_client
    from poc_pharma.shared import org, org_grants, org_route
    async with db_client.get_connection() as conn:
        try:
            from poc_pharma.shared import user_profile
            await user_profile.ensure_columns(conn)
        except Exception:  # noqa: BLE001
            pass
        row = await conn.fetchrow(
            "SELECT user_id, name, role, status, feishu_open_id, wecom_userid, enterprise_id, personal_instructions"
            " FROM app_users WHERE user_id=$1 AND enterprise_id=$2", int(target_uid), int(eid))
    if not row:
        raise LookupError(MSG["not_found"])
    u = dict(row)
    role = str(u.get("role") or "default")
    await org_route.refresh()
    snap = org_route.snap_for(eid)
    pid = snap["uid_pid"].get(int(target_uid)) if snap else None
    team: set[int] = set()
    if snap and pid is not None:
        team = {int(snap["people"][x]["user_id"]) for x in org.team_of(snap, pid) if org.counts_in_chain(snap, x)}
    try:
        org_admin = bool(org_grants.admin_row(int(eid), int(target_uid)))
    except Exception:  # noqa: BLE001
        org_admin = False
    settings = dict((snap or {}).get("settings") or {})
    if team and (settings.get("superiors_can_grant") or settings.get("superiors_can_delegate")):
        org_admin = True
    plan = org_route.plan(snap, requester_uid=int(target_uid), agent="sales", measure=None) if role != "boss" else None
    approvers = [org_route.name_of(snap, s["approver_uid"]) for s in plan["steps"]] if plan else []
    from poc_pharma.shared import rbac
    notes: list[str] = []
    if role == "boss":
        notes.append(MSG["boss"])
    if not rbac._enabled() and role != "boss":
        notes.append(MSG["rbac_off"])
    if str(u.get("status") or "") == "disabled":
        notes.append(MSG["disabled"])
    notes.append(MSG["regulated"])
    out = {
        "user": {"user_id": int(u["user_id"]), "name": str(u.get("name") or ""), "role": role,
                 "status": str(u.get("status") or "active"), "feishu_bound": bool(u.get("feishu_open_id")),
                 "wecom_bound": bool(u.get("wecom_userid")), "has_personal_instructions": bool(str(u.get("personal_instructions") or "").strip()),
                 "supervisor": approvers[0] if approvers else "", "team_size": len(team)},
        "pages": _pages(role, org_on=org_route.has_org(eid), has_team=bool(team), org_admin=org_admin,
                        eid=int(eid), uid=int(target_uid)),
        "capabilities": _capabilities(int(eid), int(target_uid), role),
        "quotas": _quotas(int(eid), int(target_uid), role),
        "approval_route": approvers or ([] if role == "boss" else [MSG["legacy"]]),
        "data": [MSG["biz_on"] if role in ("boss", "manager") else MSG["biz_off"],
                 MSG["factory_on"] if role in ("boss", "manager") else MSG["factory_off"],
                 MSG["chat_own"] if role != "boss" else "聊天原文：老板能在监控里看全公司的"],
        "notes": notes,
    }
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("view_as", enterprise_id=int(eid), target_uid=int(target_uid),
                     viewer_uid=(viewer or {}).get("user_id"))
    except Exception:  # noqa: BLE001
        pass
    return out


__all__ = ["MSG", "PAGES", "view"]
