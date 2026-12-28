"""员工聊天边界（P1-e ③·老板自由聊、员工办活可以但纯闲聊不陪）。

**模型驱动，非关键词**：只给 Agent 追加一句「对话对象是谁」的 system 上下文，由模型自己自然把握
分寸（什么算闲聊、怎么礼貌带回），不写死任何关键词。老板/系统/认不出 → 不加任何约束（=自由）。

正交价格红线/风控：本层只是多给一句 system 指引，**绝不碰价格/审批/RBAC 工具判定逻辑**——
即便它判断飘了，处方药仍 0 价、大额仍审批、越权工具仍被 rbac.guard 拦。

开关 `FF_CHAT_BOUNDARY` 默认关。**必须与 FF_RBAC + 绑定/名单一起开**：否则 role_of 认不出老板
（落 default）会把老板也按员工对待。默认关确保未配置时零行为变化。
"""
from __future__ import annotations

from poc_pharma.shared.operator_context import get_operator

# 老板/厂商 = 自由聊（不加约束）；其余(含未知/未绑定) = 员工，办活可以、纯闲聊礼貌带回。
_FREE_ROLES = frozenset({"boss", "vendor"})

_EMPLOYEE_HINT = (
    "【当前对话对象是公司员工（非老板）】工作相关的请求，按你的职责和权限尽力办好；"
    "若对方只是闲聊、或聊与工作无关的话题，就友好地一句带过、把话题轻轻带回工作，不展开陪聊。"
    "语气依然亲切自然，别生硬、别像机器人。"
)


def _enabled() -> bool:
    # 运行时开关(老板 Dashboard 可控)；Redis 没设过→回落环境变量。
    from poc_pharma.shared import runtime_flags
    return runtime_flags.is_on("FF_CHAT_BOUNDARY")


def sender_context_block() -> list[dict[str, object]]:
    """给 system 追加的「对话对象」上下文块。

    返回 [] = 不加任何约束（老板自由聊 / 关 / 系统场景 / 认不出）；
    返回 [block] = 员工：办活可以、纯闲聊礼貌带回。
    """
    if not _enabled():
        return []
    op = get_operator()
    if not op:                       # 定时任务/晨会/无 sender：不是员工对话场景，放行
        return []
    try:
        from poc_pharma.shared import rbac
        role = rbac.role_of(op)
    except Exception:                # noqa: BLE001 - 认不出角色绝不影响主流程
        return []
    if role in _FREE_ROLES:          # 老板/厂商：自由聊
        return []
    return [{"type": "text", "text": _EMPLOYEE_HINT}]
