"""C6-1 动作风险分级登记表——所有「AI 会自动做的动作」的唯一登记处。

三级：
- **low 低** = 全自动（追凭证 / 问客户 / 问负责人 / 更新内部状态 / 写跟进记录 / 生成待办……）；
- **medium 中** = 自动办 + 事后留痕、可撤销（更新 CRM 商机阶段 / 按模板给客户发确认……·撤销见 shared/ai_worklog）；
- **high 高** = 一键审批 / 确认卡（动钱 / 改价 / 合同 / 对外承诺 / 受管制品……）。

**平台底线（代码写死·谁都改不了）**：`FLOOR_HIGH` 里的动作永远是高，企业也降不下来；
**企业只能调更严**：企业覆盖只认比平台默认更高的级别（调回默认 = 删掉覆盖）——没有任何入口能把动作调得比平台默认更松。
不认识的动作 = 高（从严）。

谁读它：现有 `sys_actions_api` 三档执行器（直接办 / 确认卡 / 本人办·`sys_kind`——没有企业覆盖时与改前逐字节相同，锁对拍）、
C2 的冲突转行动、C3 的 CRM 回写（`decide` / `begin`）。熔断（C6-8·shared/auto_breaker）按这里登记的类别算上限；
AI 工作日志（C6-9·shared/ai_worklog）与价值报告按这里登记的名字 / 折算系数出数。

应急总闸 `FF_ACTION_RISK`（env·默认开）：关 = 企业覆盖一律不算（全部回平台默认）、熔断不拦；平台底线不受影响。
"""
from __future__ import annotations

from typing import Any

LEVELS: tuple[str, ...] = ("low", "medium", "high")
LEVEL_CN: dict[str, str] = {"low": "全自动", "medium": "自动办 · 事后可撤销", "high": "一键审批"}
MODES: dict[str, str] = {"low": "auto", "medium": "auto_undo", "high": "approval"}

# 熔断类别（C6-8）：对外消息 / 写外部系统 / 建单 / 通知。None = 不计入熔断（只影响自己 / 只读）。
CATEGORIES: dict[str, str] = {"external_msg": "对外消息", "external_write": "写外部系统", "ticket": "建单",
                              "notify": "通知"}

# 登记表：key → (名字, 平台默认级别, 熔断类别, 能不能由企业调, 每件折算几次手工操作, 每件折算几分钟)
# 折算系数只给价值报告（C6-9）做估算用，界面写明「估算」。
_R: dict[str, tuple[str, str, str | None, bool, int, int]] = {
    # ── 低：全自动 ──
    # 追凭证只在内部提醒负责人 + 记待办，不对外 → 归「通知」类（原来登记在「对外消息」，追满当天名额会把自动催收、邮件回执
    # 一起停掉）
    "chase_evidence": ("追凭证（验收单 / 回单 / 流水）", "low", "notify", True, 2, 5),
    "ask_customer": ("请客户确认（模板问句·不含价格与承诺）", "low", "external_msg", True, 1, 3),
    "ask_owner": ("问负责人 / 项目经理", "low", "notify", True, 1, 3),
    "internal_status_update": ("在 Lucia 里更新内部状态", "low", None, True, 1, 2),
    "follow_up_note": ("写跟进记录", "low", None, True, 1, 3),
    "create_todo": ("生成待办", "low", "notify", True, 1, 2),
    "conflict_resolved": ("信息不一致自动收敛（按企业规矩采用权威来源）", "low", None, True, 2, 5),
    "approval_autopass": ("额度内自动通过（老板设的额度以内）", "low", None, False, 1, 3),
    "approval_autoresume": ("审批通过后自动接着办", "low", None, False, 1, 3),
    "update_my_profile": ("改自己的个人资料（对话里说的）", "low", None, True, 1, 1),
    "set_language": ("切换界面语言", "low", None, False, 1, 1),
    # 老板打开「自动回执」后，收到来信自动回一封老板写死的固定文字（不经 AI·同一发件人 24 小时最多一封）。归「对外消息」类
    # = 计入这一类的每小时 / 每天上限与暂停；企业可以调严（调成一键审批 = 不再自动发）。
    "email_auto_receipt": ("收到来信后自动回固定回执（老板写好的文字）", "low", "external_msg", True, 1, 2),
    # ── 中：自动办 + 事后可撤销 ──
    "crm_update_stage": ("更新 CRM 商机阶段", "medium", "external_write", True, 1, 3),
    "crm_write_back": ("CRM 字段回写", "medium", "external_write", True, 1, 3),
    "customer_confirm_message": ("按模板给客户发确认消息", "medium", "external_msg", True, 1, 3),
    # 自动催收邮件——每封发出前问一次熔断（对外消息这一类的上限 / 暂停 / 紧急锁定都管得到它），发完记一条 AI 工作日志；企业
    # 调严成「一键审批」= 不再自动发（留给人在确认卡里发）
    "dunning_auto_send": ("给逾期客户自动发催收邮件（只发给人发过一次的客户）", "medium", "external_msg", True, 1, 5),
    # ── 高：一键审批（平台底线·永远不能降）──
    "money_movement": ("动钱（付款 / 退款 / 开票 / 入账）", "high", "external_write", False, 1, 10),
    "price_change": ("改价", "high", None, False, 1, 5),
    "contract": ("合同（起草后发出 / 改条款）", "high", "external_msg", False, 1, 15),
    "external_commitment": ("对外承诺（交期 / 折扣 / 条款）", "high", "external_msg", False, 1, 5),
    "restricted_product": ("受管制品类相关的报价或承诺", "high", None, False, 1, 5),
    # 对话里控制系统的确认卡类（影响全公司·sys_actions_api 的 confirm 档）——平台默认已是最高，企业也只能保持
    "set_flag": ("改功能开关", "high", None, False, 1, 1),
    "rotate_invite_code": ("换企业邀请码", "high", None, False, 1, 1),
    "approve_employee": ("批准员工加入 / 定角色", "high", None, False, 1, 1),
    "set_employee_role": ("改员工角色", "high", None, False, 1, 1),
    "decide_approval": ("批 / 驳审批单", "high", None, False, 1, 1),
    "set_kefu_budget": ("改对外客服每日上限", "high", None, False, 1, 1),
    "set_role_capability": ("按角色改能力权限", "high", None, False, 1, 1),
    "set_person_capability": ("按人改能力权限", "high", None, False, 1, 1),
    "set_market_region": ("改公司所在地区", "high", None, False, 1, 1),
    "create_assistant": ("建专项小助手", "high", None, False, 1, 1),
    "create_mini_app": ("建小应用", "high", None, False, 1, 1),
    "change_rule": ("改公司规矩（额度 / 审批设置 / 企业规矩 / 大额线）", "high", None, False, 1, 1),
}
# 平台底线：这些动作永远是高（与上表的默认一致·锁核对：表里默认改低会被测试抓到）
FLOOR_HIGH: frozenset[str] = frozenset({"money_movement", "price_change", "contract", "external_commitment",
                                        "restricted_product", "change_rule"})


def _rank(level: str) -> int:
    try:
        return LEVELS.index(level)
    except ValueError:
        return len(LEVELS) - 1


def policy_on() -> bool:
    from poc_pharma.shared.feature_flags import ff
    return ff("ACTION_RISK", True)


def known(key: str) -> bool:
    return str(key or "") in _R


def name_of(key: str) -> str:
    r = _R.get(str(key or ""))
    return r[0] if r else str(key or "")


def category_of(key: str) -> str | None:
    r = _R.get(str(key or ""))
    return r[2] if r else None


def factors(key: str) -> tuple[int, int]:
    """价值报告用的估算系数：(每件折算几次手工操作, 每件折算几分钟)。不认识的动作 = (1, 2)。"""
    r = _R.get(str(key or ""))
    return (r[4], r[5]) if r else (1, 2)


def platform_level(key: str) -> str:
    """平台默认级别（含底线）。不认识的动作 = 高（从严）。"""
    k = str(key or "")
    if k in FLOOR_HIGH:
        return "high"
    r = _R.get(k)
    return r[1] if r else "high"


def adjustable(key: str) -> bool:
    k = str(key or "")
    r = _R.get(k)
    return bool(r and r[3]) and k not in FLOOR_HIGH and platform_level(k) != "high"


def level_for(eid: int | None, key: str) -> str:
    """这家企业此刻这个动作的级别 = max(平台默认, 企业覆盖)。企业覆盖比平台默认还松的（数据被改坏）→ 不认。同步·零 IO。"""
    base = platform_level(key)
    if not policy_on() or eid is None:
        return base
    try:
        from poc_pharma.shared import governance
        ov = governance.risk_overrides(eid).get(str(key or ""))
    except Exception:  # noqa: BLE001
        ov = None
    if ov in LEVELS and _rank(ov) > _rank(base):
        return str(ov)
    return base


def decide(eid: int | None, key: str) -> dict[str, Any]:
    """给 C2 / C3 等调用方：{"key", "name", "level", "mode": auto|auto_undo|approval, "platform", "category"}。"""
    lv = level_for(eid, key)
    return {"key": str(key or ""), "name": name_of(key), "level": lv, "mode": MODES[lv],
            "platform": platform_level(key), "category": category_of(key)}


def sys_kind(eid: int | None, action: str, base_kind: str) -> str:
    """sys_actions_api 三档执行器读这里：base_kind = SPECS 里的档（direct / confirm / self）。
    - self（本人办）/ confirm（确认卡）→ 原样（确认卡已是最严、不会被调松）；
    - direct → 按级别：low = direct（原样）/ medium = direct_undo（照办 + 记一条可撤销）/ high = confirm（改成确认卡）。
    没有企业覆盖时一律返回 base_kind（锁对拍）。"""
    if base_kind != "direct":
        return base_kind
    lv = level_for(eid, action)
    if _rank(lv) <= _rank(platform_level(action)):
        return base_kind
    return "direct_undo" if lv == "medium" else "confirm"


def validate_override(key: str, level: Any) -> str | None:
    """企业要把 key 设成 level：None / 与平台默认相同 = 删掉覆盖（回默认）；比默认更严 = 认；更松 / 不可调 → GovError。"""
    from poc_pharma.shared.governance import GovError
    k = str(key or "")
    if k not in _R:
        raise GovError("没有这个自动动作")
    if level in (None, "", "default"):
        return None
    if level not in LEVELS:
        raise GovError("级别只能是 全自动 / 自动办 · 事后可撤销 / 一键审批")
    base = platform_level(k)
    if level == base:
        return None
    if not adjustable(k):
        raise GovError("这个动作的级别是平台定的，不能调整")
    if _rank(str(level)) < _rank(base):
        raise GovError("企业只能把自动动作调得更严，不能比平台默认更松")
    return str(level)


async def set_level(eid: int, key: str, level: Any, *, by_uid: int | None) -> dict[str, Any]:
    v = validate_override(key, level)
    from poc_pharma.shared import governance
    await governance.set_risk_override(int(eid), str(key), v, by_uid=by_uid)
    return decide(int(eid), key)


def view(eid: int | None) -> dict[str, Any]:
    """「自动化分级」页：每个动作的平台默认 / 此刻级别 / 能不能调 / 熔断类别。"""
    items = []
    for k, (name, _lv, cat, _adj, _m, _t) in _R.items():
        items.append({"key": k, "name": name, "platform": platform_level(k), "level": level_for(eid, k),
                      "adjustable": adjustable(k), "floor": k in FLOOR_HIGH, "category": cat,
                      "category_name": CATEGORIES.get(cat or "", "")})
    return {"items": items, "levels": [{"key": lv, "name": LEVEL_CN[lv]} for lv in LEVELS],
            "enabled": policy_on()}


async def begin(eid: int | None, key: str) -> dict[str, Any]:
    """C2 / C3 等在**自动执行前**调：级别 + 熔断（C6-8）。返回 decide(...) 多两个键：
    allowed（False = 这一类自动操作此刻暂停 / 到上限 / 紧急锁定中，调用方别执行、照实告诉人）与 reason（人话）。
    mode=approval 的动作调用方要走审批 / 确认卡，不能自己执行。绝不抛：判不了 → allowed=False（宁可不自动做）。"""
    d = decide(eid, key)
    d["allowed"], d["reason"] = True, ""
    if d["mode"] == "approval":
        d["allowed"], d["reason"] = False, "这件事要老板一键审批，不能自动办"
        return d
    try:
        from poc_pharma.shared import auto_breaker
        ok, why = await auto_breaker.check(eid, d["category"], d["key"])
    except Exception:  # noqa: BLE001
        ok, why = False, "自动操作状态暂时判断不了，这次先不自动办"
    if not ok:
        d["allowed"], d["reason"] = False, why
    return d


__all__ = ["CATEGORIES", "FLOOR_HIGH", "LEVELS", "LEVEL_CN", "MODES", "adjustable", "begin", "category_of", "decide",
           "factors", "known", "level_for", "name_of", "platform_level", "set_level", "sys_kind", "validate_override",
           "view"]
