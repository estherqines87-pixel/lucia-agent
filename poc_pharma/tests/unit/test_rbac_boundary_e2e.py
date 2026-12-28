"""端到端联测：老板在 Dashboard 一键打开权限管控的真实路径。

单层测试已分散在 test_day58_rbac / test_chat_boundary / test_runtime_flags；本文件把它们按「真正会经历的开启路径」串成
一条：

    runtime_flags.set_flag(...)  ← Dashboard 开关写的就是这个(走 Redis，非 env)
        ↓ 各 Agent 进程刷新循环拉进缓存
    rbac.guard(tool)             ← worker 分发前的能力闸
    chat_boundary.sender_context_block()  ← cached_system 注入的对话对象上下文

验证矩阵（开关 ON 后）：
- 员工(sales)：越权工具被拦 + 聊天被注入「办活可以、闲聊带回」边界块；本职工具放行。
- 老板(boss) ：全工具放行 + 自由聊(无边界块)。
- 系统(无 operator·定时/晨会)：放行 + 无边界块（不是员工越权场景）。关掉时：全旁路——行为与上线前完全一致（出厂默认开）。

正交价格红线：本测只验「能力闸 + 边界注入」是否随开关联动；价格/审批由价格红线/风控独立兜底，不在此。
"""
from __future__ import annotations

import pytest

from poc_pharma.shared import chat_boundary, rbac, runtime_flags
from poc_pharma.shared.operator_context import current_operator


class _FakeRedis:
    """够用的 Redis 替身：set/get 一个内存 dict（runtime_flags 只用到这两个）。"""

    def __init__(self) -> None:
        self.kv: dict = {}

    async def set(self, k, v, **kw):
        self.kv[k] = v
        return True

    async def get(self, k):
        return self.kv.get(k)


@pytest.fixture
def live(monkeypatch):
    """模拟生产：Redis 接管开关 + 清空各缓存 + 登记两个已知成员（老板 + 销售）。"""
    runtime_flags._CACHE.clear()
    rbac._ADMIN_ROLES.clear()
    rbac._USER_ROLES.clear()
    rbac._ROLE_CACHE.clear()

    fr = _FakeRedis()

    async def _gr():
        return fr

    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _gr)
    for k in runtime_flags.TOGGLEABLE:
        monkeypatch.delenv(k, raising=False)
    # 本测只验「边界块」的增减：「今天几号」块（默认开）显式关掉，块数断言才只看边界块
    monkeypatch.setenv("FF_CLOCK_CONTEXT", "0")
    monkeypatch.delenv("RBAC_MEMBERS", raising=False)
    monkeypatch.delenv("RBAC_DEFAULT_ROLE", raising=False)

    # 老板审批分配的角色（白名单=最高优先；模拟「Dashboard 设角色」）
    rbac._ADMIN_ROLES["ou_boss"] = "boss"
    rbac._ADMIN_ROLES["ou_sales"] = "sales"

    tok = current_operator.set("")
    try:
        yield fr
    finally:
        current_operator.reset(tok)
        runtime_flags._CACHE.clear()
        rbac._ADMIN_ROLES.clear()
        rbac._USER_ROLES.clear()


def _as(open_id: str):
    """把当前请求的发起人切成某人（飞书 sender open_id 经 operator_context 透传的等价）。"""
    current_operator.set(open_id)


# ── 开关关闭（老板在后台关掉）：全旁路，行为同上线前 ─────────────────────────

async def test_off_everything_bypassed(live):
    await runtime_flags.set_flag("FF_RBAC", False)       # 出厂默认开，关=老板主动关
    _as("ou_sales")
    # 关时：越权工具也放行（guard 返回 None），聊天边界不注入
    assert rbac.guard("analyze_sales") is None
    assert chat_boundary.sender_context_block() == []


# ── 老板一键打开 FF_RBAC（Dashboard → runtime_flags.set_flag）后的能力闸 ──

async def test_on_employee_denied_beyond_role(live):
    await runtime_flags.set_flag("FF_RBAC", True)        # ← Dashboard 开关写的就是这条
    _as("ou_sales")
    denied = rbac.guard("analyze_sales")                 # 销售越权看经营数据
    assert denied is not None and denied.get("rbac_denied") is True
    assert "权限" in denied["error"]


async def test_on_employee_allowed_within_role(live):
    await runtime_flags.set_flag("FF_RBAC", True)
    _as("ou_sales")
    assert rbac.guard("generate_quotation") is None      # 报价=销售本职 → 放行
    assert rbac.guard("query_product") is None           # 查产品=基础只读 → 放行


async def test_on_boss_all_allowed(live):
    await runtime_flags.set_flag("FF_RBAC", True)
    _as("ou_boss")
    assert rbac.guard("analyze_sales") is None            # 老板=*，全放行
    assert rbac.guard("generate_contract") is None


async def test_on_system_operator_allowed(live):
    await runtime_flags.set_flag("FF_RBAC", True)
    _as("")                                               # 定时/晨会/无 sender
    assert rbac.guard("analyze_sales") is None            # 系统场景放行（非员工越权）


# ── 跨进程：老板在 A 进程点开关，Agent 进程靠 refresh 拉到 ────────────────

async def test_other_process_picks_up_flag_via_refresh(live):
    await runtime_flags.set_flag("FF_RBAC", False)        # 老板在 A 进程把权限管控关掉
    runtime_flags._CACHE.clear()                          # 模拟 Agent 进程还没拉
    _as("ou_sales")
    assert rbac.guard("analyze_sales") is not None        # 还没拉到 → 出厂默认(开)→越权被拦
    await runtime_flags.refresh()                         # Agent 的 60s 刷新循环
    assert rbac.guard("analyze_sales") is None            # 拉到了「关」→ 全旁路


# ── 打开 FF_CHAT_BOUNDARY 后的聊天边界（与 RBAC 同源开关）───────────────

async def test_on_boundary_employee_injected(live):
    await runtime_flags.set_flag("FF_CHAT_BOUNDARY", True)
    _as("ou_sales")
    blocks = chat_boundary.sender_context_block()
    assert len(blocks) == 1 and "员工" in blocks[0]["text"]
    assert "价" not in blocks[0]["text"]                  # 价格红线正交：边界文案无价格字样


async def test_on_boundary_boss_free(live):
    await runtime_flags.set_flag("FF_CHAT_BOUNDARY", True)
    _as("ou_boss")
    assert chat_boundary.sender_context_block() == []     # 老板自由聊


async def test_on_boundary_system_free(live):
    await runtime_flags.set_flag("FF_CHAT_BOUNDARY", True)
    _as("")
    assert chat_boundary.sender_context_block() == []     # 系统场景不注入


# ── cached_system 端到端：开关开 + 员工 → system 多一块边界，缓存断点不破 ──

async def test_on_cached_system_appends_for_employee(live):
    from poc_pharma.shared.llm_cache import cached_system
    await runtime_flags.set_flag("FF_CHAT_BOUNDARY", True)
    _as("ou_sales")
    blocks = cached_system("system prompt")
    assert len(blocks) == 2                               # 缓存块 + 边界块
    assert blocks[0]["cache_control"]["type"] == "ephemeral"   # 前缀缓存断点仍在第一块
    assert "cache_control" not in blocks[1]


async def test_on_cached_system_unchanged_for_boss(live):
    from poc_pharma.shared.llm_cache import cached_system
    await runtime_flags.set_flag("FF_CHAT_BOUNDARY", True)
    _as("ou_boss")
    blocks = cached_system("system prompt")
    assert len(blocks) == 1                               # 老板：与关时完全一致（单块）
