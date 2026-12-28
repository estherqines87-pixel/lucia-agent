"""永不下放（代码常量 + 测试锁·不靠提示词，也不靠界面不给按钮）。

这几类事任何「下放」都碰不到——管理员、代批人、有临时破例的人、上级，一律不能做；只认老板本人（底价可见仍按角色给经理）：
- 价格红线：受管制品类价格（价格红线·与权限无关）、低于出厂价成交、毛利率下限、出厂价（底价）可见性；
- 合规：风控第一行（受管制 / 资质核验）、内容对外发布的最终确认（只能在内容中心预览里点）、审查员 / 注入防护 / 员工监控等安全开关；
- 删公司数据：删除账户审批、历史会话硬删、知识库整库删除、导出全部数据、改短会话保留期、撤销整批价格导入；
- 充值与积分：CDK 兑换、积分相关的一切写操作；
- 改权限设置本身：改角色、停用 / 启用员工、权限开关（FF_*）、能力与额度的**角色级**设置、指定 / 收回管理员、组织设置、
  二次验证策略、邀请码、紧急锁定 / 解锁、一键收回、撤销组织导入。

实现：
- 下面 `NEVER_ENDPOINTS` 里的端点保持只老板（`_boss_only` / `_boss_only_stepup`），不接入任何「上级 / 管理员 / 代批」放行分支——
  锁 `test_org_phase4_1112` 逐个打开路由的依赖核对；
- 这两类结构化单（删除账户 / 对外发布）与带红线类 measure 的单建单时固定 legacy（shared/org_route.never_delegate），
  代批人碰不到（org_route.can_decide 第一行就返回），也不能在上面开临时破例；
- 临时破例与代批额度不认红线类 key（`NEVER_KEYS`）。
"""
from __future__ import annotations

import json
from typing import Any

# 结构化单：永远只老板批（与 org_route.NEVER_AGENTS 同一组·锁核对两边一致）
NEVER_AGENTS: frozenset[str] = frozenset({"account", "content_pub"})

# 红线类的量（与 org_route.REDLINE_ITEMS 同一组）：带这些 measure 的单永远只老板；临时破例 / 代批额度也不认这些 key。
# boss_only：不是价格数字、但按第 5.4 节只认老板本人的单（撤销整批价格导入；上级批过的改价执行前重算发现条件变了、
# 改建的那张单）——建单时带上它，链路算法第一行就回 legacy，代批人 / 临时破例都碰不到。
NEVER_KEYS: frozenset[str] = frozenset({"margin_redline", "below_factory", "margin_floor", "factory_price", "rx_price",
                                        "boss_only"})
BOSS_ONLY_MEASURE: dict[str, Any] = {"item": "boss_only", "value": None}


def jsonb_dict(v: Any) -> dict[str, Any] | None:
    """jsonb 列读回来的值 → 字典。asyncpg 默认不解码 jsonb：真库读回的是 JSON 文字（内存替身存的是字典），两种都认；
    bytes 也认。不是 JSON 对象 / 解析不了 → None（调用方按「没有数字」处理＝只会更严）。纯函数·绝不抛。"""
    try:
        if isinstance(v, (bytes, bytearray, memoryview)):
            v = bytes(v).decode("utf-8", "replace")
        if isinstance(v, str):
            v = json.loads(v)
    except (ValueError, TypeError):
        return None
    return dict(v) if isinstance(v, dict) else None


def measure_of(row: Any) -> dict[str, Any] | None:
    """审批单上能比的数（measure 列）：字典 / JSON 文字都认；没有 / 坏值 → None。"""
    try:
        raw = row.get("measure") if hasattr(row, "get") else None
    except Exception:  # noqa: BLE001
        return None
    return None if raw is None else jsonb_dict(raw)


def measure_unreadable(row: Any) -> bool:
    """measure 列有值却解析不出字典（数据坏了）——判红线的地方据此按「认不出就当红线」处理（宁严）。"""
    try:
        raw = row.get("measure") if hasattr(row, "get") else None
    except Exception:  # noqa: BLE001
        return True
    return raw is not None and jsonb_dict(raw) is None

# 永不下放的端点（方法 + 路径）：只老板（再验身的写操作 + 只读的总览）。新加这类端点记得登记（锁会提醒）
NEVER_ENDPOINTS: tuple[tuple[str, str], ...] = (
    # 改权限设置本身
    ("POST", "/api/dashboard/capabilities/role"),
    ("POST", "/api/dashboard/quota/role"),
    ("POST", "/api/dashboard/org/settings"),
    ("POST", "/api/dashboard/org/admins"),
    ("POST", "/api/dashboard/org/revoke"),
    ("POST", "/api/dashboard/org/import/{batch}/undo"),
    ("POST", "/api/dashboard/employees/approve"),          # 批准入职 + 定角色
    ("POST", "/api/dashboard/employees/disable"),          # 停用员工
    ("POST", "/api/dashboard/employees/reset-password"),
    ("POST", "/api/dashboard/flags"),                      # 权限开关（FF_*）
    # 删公司数据 / 充值与积分
    ("GET", "/api/dashboard/export-all"),
    ("POST", "/api/dashboard/redeem-cdk"),
    # 能力 / 额度的「老板那一层」（个人级由老板设时也只走这里；上级 / 管理员走 grant_api 另一组端点）
    ("POST", "/api/dashboard/capabilities/person"),
    ("POST", "/api/dashboard/quota/person"),
    # 企业规矩本身（动作分级调严 / 大额线调低 / 熔断上限与恢复 / 审批规则积木）
    ("POST", "/api/dashboard/governance/action-risk"),
    ("POST", "/api/dashboard/governance/risk-line"),
    ("POST", "/api/dashboard/governance/breaker"),
    ("POST", "/api/dashboard/governance/breaker/resume"),
    ("POST", "/api/dashboard/governance/rules"),
)

# 永不下放的 audit 事件前缀（变更记录里能查到谁做的；只老板能触发）
NEVER_EVENTS: tuple[str, ...] = ("org_admin_", "org_revoke_", "org_settings_set")


def never_key(key: str) -> bool:
    """临时破例 / 代批额度能不能认这个 key（红线类 → 不能）。"""
    return str(key or "") in NEVER_KEYS


def never_agent(agent: str) -> bool:
    return str(agent or "").strip().lower() in NEVER_AGENTS
