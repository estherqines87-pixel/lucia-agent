"""RBAC 系统白名单 / Dashboard「权限开关」预留接口（ay59）。

权限走系统白名单（不以飞书台账为源）：Dashboard set_role 写入运行时白名单（最高优先，
压过台账与环境变量）+ 本地持久化。正交价格红线/风控。
"""
from __future__ import annotations

import json

import pytest

from poc_pharma.shared import rbac, rbac_admin
from poc_pharma.shared.operator_context import current_operator


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    """隔离：临时白名单文件 + 清空运行时白名单/台账缓存（防泄漏到别的用例）。"""
    monkeypatch.setenv("RBAC_WHITELIST_FILE", str(tmp_path / "wl.json"))
    rbac._ADMIN_ROLES.clear()
    rbac._ROLE_CACHE.clear()
    rbac._MEMBER_NAMES.clear()
    tok = current_operator.set("")
    yield
    current_operator.reset(tok)              # 复位，别把 operator 串给后面的用例
    rbac._ADMIN_ROLES.clear()
    rbac._ROLE_CACHE.clear()
    rbac._MEMBER_NAMES.clear()


def test_set_role_打开能力_最高优先(monkeypatch) -> None:
    monkeypatch.setenv("FF_RBAC", "1")
    monkeypatch.setenv("RBAC_MEMBERS", json.dumps({"ou_x": "default"}))  # env 里只是只读
    r = rbac_admin.set_role("ou_x", "sales")
    assert r["ok"] and r["role"] == "sales"
    assert rbac.role_of("ou_x") == "sales"          # Dashboard 压过 env
    current_operator.set("ou_x")
    assert rbac.can_use("generate_quotation") is True  # 现在是销售，能出报价


def test_revoke_回落env(monkeypatch) -> None:
    monkeypatch.setenv("RBAC_MEMBERS", json.dumps({"ou_x": "default"}))
    rbac_admin.set_role("ou_x", "boss")
    assert rbac.role_of("ou_x") == "boss"
    rbac_admin.revoke("ou_x")
    assert rbac.role_of("ou_x") == "default"        # 关闭特设权限 → 回落 env


def test_set_role_校验空与未知角色() -> None:
    assert "error" in rbac_admin.set_role("", "sales")
    assert "error" in rbac_admin.set_role("ou_x", "superadmin")


def test_持久化往返(monkeypatch) -> None:
    rbac_admin.set_role("ou_p", "manager")          # 写盘
    rbac._ADMIN_ROLES.clear()                        # 模拟重启清内存
    assert rbac_admin.load() >= 1                    # 从盘载回
    assert rbac.role_of("ou_p") == "manager"


def test_list_roster_显示有效角色与来源(monkeypatch) -> None:
    monkeypatch.setenv("RBAC_MEMBERS", json.dumps({"ou_env": "sales"}))
    rbac._ROLE_CACHE.update({"ou_bit": "ops"})       # 旧台账来源
    rbac_admin.set_role("ou_dash", "boss")
    roster = {r["open_id"]: r for r in rbac_admin.list_roster()}
    assert roster["ou_dash"]["source"] == "dashboard"
    assert roster["ou_bit"]["source"] == "bitable"
    assert roster["ou_env"]["source"] == "env"


def test_台账压不过dashboard() -> None:
    rbac._ROLE_CACHE.update({"ou_y": "ops"})         # 台账说 ops
    rbac_admin.set_role("ou_y", "boss")              # Dashboard 说 boss
    assert rbac.role_of("ou_y") == "boss"            # 系统白名单赢


def test_展示名_登记_持久化_花名册() -> None:
    rbac_admin.set_role("ou_n", "sales", name="Aria")
    assert rbac.name_of("ou_n") == "Aria"
    rbac._ADMIN_ROLES.clear()
    rbac._MEMBER_NAMES.clear()                        # 模拟重启清内存
    rbac_admin.load()                                # 从盘载回（含名字）
    assert rbac.name_of("ou_n") == "Aria"
    roster = {r["open_id"]: r for r in rbac_admin.list_roster()}
    assert roster["ou_n"]["name"] == "Aria"
    rbac_admin.revoke("ou_n")                        # 撤权连名字一起清
    assert rbac.name_of("ou_n") == ""
