"""Agent 能力权限分级（RBAC，第 2 层权限）。

正交于价格红线/风控：FF_RBAC 关 = 全旁路；开了才按发起人 open_id→角色→工具集判定（出厂默认开）。空 operator（定时/晨会
/无 sender）放行；未知成员落 default（只读）。越权返回友好话术 + 留痕。

设置发起人：测试内直接 current_operator.set(open_id)——同 task 上下文，guard 立即可见
（避免 sync fixture 设 contextvar 在 async test 跨 task 不可见的坑）。
"""

from __future__ import annotations

import json

import pytest

from poc_pharma.shared import rbac
from poc_pharma.shared.operator_context import current_operator


@pytest.fixture(autouse=True)
def _clear_rbac_cache():
    """每个用例前后清空进程内角色缓存——防台账测试的缓存残留污染环境变量类用例。结束时把发起人清回空（同步用例 set 的 operator
    留在主上下文里，会漏给后面别的测试文件·权限管控出厂开后更敏感）。"""
    rbac._ROLE_CACHE.clear()
    yield
    rbac._ROLE_CACHE.clear()
    current_operator.set("")

_MEMBERS = json.dumps({
    "ou_boss": "boss", "ou_mgr": "manager", "ou_sales": "sales", "ou_ops": "ops",
})


# ---------------- 放行边界（三条正交退路）----------------

def test_FF关_全放行(monkeypatch) -> None:
    monkeypatch.setenv("FF_RBAC", "0")  # 显式关（出厂默认开）
    current_operator.set("ou_stranger")
    for tool in ("generate_contract", "analyze_sales", "record_lead", "update_project_progress"):
        assert rbac.can_use(tool) is True
        assert rbac.guard(tool) is None


def test_空operator系统调用_放行(monkeypatch) -> None:
    monkeypatch.setenv("FF_RBAC", "1")
    current_operator.set("")  # 定时任务/晨会/无 sender
    assert rbac.can_use("generate_contract") is True
    assert rbac.guard("generate_contract") is None


def test_未知成员_落default只读(monkeypatch) -> None:
    monkeypatch.setenv("FF_RBAC", "1")
    monkeypatch.delenv("RBAC_MEMBERS", raising=False)
    current_operator.set("ou_stranger")          # 不在名单
    assert rbac.can_use("query_product") is True   # 只读放行
    assert rbac.can_use("lookup_price") is True    # 价格红线仍兜 Rx 0 价
    assert rbac.can_use("list_project_progress") is True
    assert rbac.can_use("record_lead") is False    # 写操作拦
    assert rbac.can_use("generate_contract") is False
    assert rbac.can_use("analyze_sales") is False  # 经营数据拦


# ---------------- 角色 → 工具边界 ----------------

def test_各角色工具边界(monkeypatch) -> None:
    monkeypatch.setenv("FF_RBAC", "1")
    monkeypatch.setenv("RBAC_MEMBERS", _MEMBERS)
    cases = [
        ("ou_boss", "generate_contract", True),    # 老板：全部
        ("ou_boss", "analyze_sales", True),
        ("ou_boss", "update_project_progress", True),
        ("ou_sales", "generate_quotation", True),  # 销售：报价/合同全套
        ("ou_sales", "generate_contract", True),
        ("ou_sales", "query_product", True),
        ("ou_sales", "analyze_sales", False),      # 销售看不到经营驾驶舱
        ("ou_sales", "update_project_progress", False),
        ("ou_mgr", "analyze_sales", True),         # 经理：经营 + 项目
        ("ou_mgr", "update_project_progress", True),
        ("ou_mgr", "generate_contract", False),    # 经理不直接出合同
        ("ou_ops", "record_lead", True),           # 运营：客户管家
        ("ou_ops", "analyze_customers", True),
        ("ou_ops", "generate_contract", False),
    ]
    for op, tool, expect in cases:
        current_operator.set(op)
        assert rbac.can_use(tool) is expect, f"{op} 用 {tool} 期望 {expect}"


def test_default角色可配(monkeypatch) -> None:
    monkeypatch.setenv("FF_RBAC", "1")
    monkeypatch.setenv("RBAC_DEFAULT_ROLE", "sales")  # 把未知成员默认角色改成销售
    monkeypatch.delenv("RBAC_MEMBERS", raising=False)
    current_operator.set("ou_new")
    assert rbac.can_use("generate_quotation") is True   # 现在默认=销售
    assert rbac.can_use("analyze_sales") is False        # 仍非经理


# ---------------- 成员名单解析鲁棒性 ----------------

def test_MEMBERS坏JSON不崩(monkeypatch) -> None:
    monkeypatch.setenv("RBAC_MEMBERS", "{这不是合法json")
    assert rbac._members() == {}
    assert rbac.role_of("ou_x") == "default"


def test_MEMBERS非dict不崩(monkeypatch) -> None:
    monkeypatch.setenv("RBAC_MEMBERS", '["a","b"]')   # 合法 JSON 但非 dict
    assert rbac._members() == {}


# ---------------- 越权留痕（可追溯）----------------

def test_越权留痕_log加指标(monkeypatch) -> None:
    monkeypatch.setenv("FF_RBAC", "1")
    current_operator.set("ou_x")  # 未配 → default
    logged: list[str] = []
    monkeypatch.setattr("poc_pharma.shared.observability.log_decision",
                        lambda ev, **k: logged.append(ev))

    class _M:
        def labels(self, **k):
            return self

        def inc(self) -> None:
            logged.append("inc")
    monkeypatch.setattr("poc_pharma.shared.metrics.RBAC_DENIED", _M())

    out = rbac.guard("generate_contract")
    assert out is not None and out["rbac_denied"] is True
    assert "rbac_denied" in logged and "inc" in logged


def test_留痕异常_不影响拦截(monkeypatch) -> None:
    """log/指标抛异常也绝不能让越权操作漏过去。"""
    monkeypatch.setenv("FF_RBAC", "1")
    current_operator.set("ou_x")

    def _boom(*a, **k):
        raise RuntimeError("观测炸了")
    monkeypatch.setattr("poc_pharma.shared.observability.log_decision", _boom)
    out = rbac.guard("generate_contract")
    assert out is not None and out["rbac_denied"] is True  # 留痕炸了照样拦


# ---------------- 接入点集成（worker run_tool /Nova run_project_tool 真拦）----------------

async def test_sales_run_tool_越权直接拦不进func(monkeypatch) -> None:
    monkeypatch.setenv("FF_RBAC", "1")
    current_operator.set("ou_x")  # default：无合同权
    from poc_pharma.agents.sales import tool_runner
    out = await tool_runner.run_tool("generate_contract", {"customer": "X"})
    assert out.get("rbac_denied") is True   # 被 guard 拦，未进 generate_contract


async def test_nova_改项目进度_default被拦(monkeypatch) -> None:
    """default 改项目进度被拦——否则会真打飞书台账。"""
    monkeypatch.setenv("FF_RBAC", "1")
    current_operator.set("ou_x")  # default
    from poc_pharma.agents.orchestrator import tool_runner
    out = await tool_runner.run_project_tool("update_project_progress", {"project": "X"})
    assert out.get("rbac_denied") is True


async def test_cockpit_run_tool_FF关时放行(monkeypatch) -> None:
    """FF 关（老板在后台关掉 / env 写 0）时即便 default 也放行——既有行为不回归（这里只验 guard 旁路，不真跑库）。"""
    monkeypatch.setenv("FF_RBAC", "0")
    current_operator.set("ou_x")
    assert rbac.guard("analyze_sales") is None  # 旁路，run_tool 会照常进 func


# ---------------- 名单接飞书台账（缓存优先 + 刷新鲁棒性）----------------

def test_台账缓存优先于环境变量(monkeypatch) -> None:
    monkeypatch.setenv("FF_RBAC", "1")
    monkeypatch.setenv("RBAC_MEMBERS", '{"ou_a":"default"}')   # 环境变量说 default
    rbac._ROLE_CACHE.update({"ou_a": "boss"})                  # 飞书台账缓存说 boss
    current_operator.set("ou_a")
    assert rbac.role_of("ou_a") == "boss"                      # 缓存赢
    assert rbac.can_use("generate_contract") is True


def test_缓存空回落环境变量(monkeypatch) -> None:
    monkeypatch.setenv("FF_RBAC", "1")
    monkeypatch.setenv("RBAC_MEMBERS", '{"ou_b":"sales"}')
    assert rbac.role_of("ou_b") == "sales"                     # 缓存空（fixture 清了）→ 用环境变量


async def test_refresh_FF关_跳过不查台账(monkeypatch) -> None:
    monkeypatch.delenv("FF_RBAC", raising=False)
    called = {"n": 0}

    async def _load():
        called["n"] += 1
        return {"ou_x": "boss"}
    monkeypatch.setattr("poc_pharma.feishu.rbac_board.load_member_roles", _load)
    n = await rbac.refresh_roles_from_bitable()
    assert n == 0 and called["n"] == 0                          # FF 关：根本没碰台账


async def test_refresh_读到映射填缓存(monkeypatch) -> None:
    monkeypatch.setenv("FF_RBAC", "1")

    async def _load():
        return {"ou_1": "manager", "ou_2": "sales"}
    monkeypatch.setattr("poc_pharma.feishu.rbac_board.load_member_roles", _load)
    assert await rbac.refresh_roles_from_bitable() == 2
    current_operator.set("ou_1")
    assert rbac.can_use("analyze_sales") is True                # manager 看经营数据


async def test_refresh_读失败保留旧缓存(monkeypatch) -> None:
    monkeypatch.setenv("FF_RBAC", "1")
    rbac._ROLE_CACHE.update({"ou_old": "boss"})

    async def _boom():
        raise RuntimeError("台账挂了")
    monkeypatch.setattr("poc_pharma.feishu.rbac_board.load_member_roles", _boom)
    assert await rbac.refresh_roles_from_bitable() == 1
    assert rbac._ROLE_CACHE.get("ou_old") == "boss"             # 读失败旧缓存还在


async def test_refresh_读空不清旧缓存(monkeypatch) -> None:
    monkeypatch.setenv("FF_RBAC", "1")
    rbac._ROLE_CACHE.update({"ou_old": "manager"})

    async def _empty():
        return {}
    monkeypatch.setattr("poc_pharma.feishu.rbac_board.load_member_roles", _empty)
    await rbac.refresh_roles_from_bitable()
    assert rbac._ROLE_CACHE.get("ou_old") == "manager"          # 台账抖动读空不误清


async def test_load_member_roles_只收合法行(monkeypatch) -> None:
    """rbac_board.load_member_roles：open_id 与合法角色都填了才收，其余忽略。"""
    from poc_pharma.feishu import rbac_board

    class _FC:
        async def get_tenant_access_token(self):
            return "tok"
    monkeypatch.setattr(rbac_board, "_client", lambda: _FC())

    async def _tid(_fc):
        return "tbl"
    monkeypatch.setattr(rbac_board, "_ensure_table", _tid)

    class _Resp:
        def json(self):
            return {"data": {"items": [
                {"fields": {"open_id": "ou_a", "角色": "boss"}},
                {"fields": {"open_id": "ou_b", "角色": "sales"}},
                {"fields": {"open_id": "", "角色": "manager"}},        # 缺 open_id → 忽略
                {"fields": {"open_id": "ou_c", "角色": "无效角色"}},    # 非法角色 → 忽略
            ]}}

    class _HC:
        async def get(self, *a, **k):
            return _Resp()
    monkeypatch.setattr("poc_pharma.shared.http_client.get_client", lambda: _HC())

    assert await rbac_board.load_member_roles() == {"ou_a": "boss", "ou_b": "sales"}


# ── P1-e：RBAC 读 app_users（注册员工 open_id→角色）──
async def test_app_users_角色源_注册员工覆盖与优先级(monkeypatch):
    from contextlib import asynccontextmanager

    rbac._USER_ROLES.clear()
    rbac._MEMBER_NAMES.clear()
    rbac._ADMIN_ROLES.clear()

    class _Conn:
        async def fetch(self, sql, *a):
            assert "feishu_open_id" in sql and "app_users" in sql
            # 起同时查 user_id（网页身份键 web:{user_id} 也要登记）
            return [{"user_id": 11, "feishu_open_id": "ou_emp", "role": "sales", "name": "Aria"},
                    {"user_id": 12, "feishu_open_id": "ou_boss", "role": "boss", "name": "张总"}]

    @asynccontextmanager
    async def _gc(dsn=None):
        yield _Conn()

    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", _gc)
    try:
        n = await rbac.refresh_roles_from_app_users()
        assert n == 4          # 2 人 × 2 把键（open_id + web:{user_id}）
        assert rbac.role_of("ou_emp") == "sales"        # 注册员工自动入册
        assert rbac.name_of("ou_emp") == "Aria"          # 展示名也登记（不调通讯录）
        # Dashboard 白名单（手动）压过注册角色
        rbac._ADMIN_ROLES["ou_emp"] = "manager"
        assert rbac.role_of("ou_emp") == "manager"
    finally:
        rbac._USER_ROLES.clear()
        rbac._MEMBER_NAMES.clear()
        rbac._ADMIN_ROLES.clear()


async def test_app_users_读空不清缓存(monkeypatch):
    from contextlib import asynccontextmanager

    rbac._USER_ROLES.clear()
    rbac._USER_ROLES["ou_old"] = "sales"   # 已有旧缓存

    class _Conn:
        async def fetch(self, sql, *a):
            return []                       # 读空

    @asynccontextmanager
    async def _gc(dsn=None):
        yield _Conn()

    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", _gc)
    try:
        await rbac.refresh_roles_from_app_users()
        assert rbac._USER_ROLES.get("ou_old") == "sales"   # 读空不清（防抖）
    finally:
        rbac._USER_ROLES.clear()
