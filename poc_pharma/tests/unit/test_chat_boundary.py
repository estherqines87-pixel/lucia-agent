"""员工聊天边界（P1-e ③）测试。

老板/系统/未开关/认不出 → 不加约束（空块=自由聊）；员工 → 追加「办活可以、纯闲聊带回」上下文块。
模型驱动：只验"加不加这句上下文"，不验模型怎么发挥。正交价格红线：块里绝无价格逻辑。
"""
from __future__ import annotations

import pytest

from poc_pharma.shared import chat_boundary, rbac
from poc_pharma.shared.operator_context import current_operator


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.delenv("FF_CHAT_BOUNDARY", raising=False)
    rbac._ADMIN_ROLES.clear()
    rbac._USER_ROLES.clear()
    tok = current_operator.set("")
    try:
        yield
    finally:
        current_operator.reset(tok)
        rbac._ADMIN_ROLES.clear()
        rbac._USER_ROLES.clear()


def test_boundary_disabled_no_block():
    current_operator.set("ou_emp")
    rbac._ADMIN_ROLES["ou_emp"] = "sales"
    assert chat_boundary.sender_context_block() == []      # 开关默认关


def test_boundary_employee_adds_block(monkeypatch):
    monkeypatch.setenv("FF_CHAT_BOUNDARY", "1")
    current_operator.set("ou_emp")
    rbac._ADMIN_ROLES["ou_emp"] = "sales"
    blocks = chat_boundary.sender_context_block()
    assert len(blocks) == 1 and "员工" in blocks[0]["text"]
    assert "价" not in blocks[0]["text"]                   # 价格红线正交：边界文案无价格字样


def test_boundary_boss_free(monkeypatch):
    monkeypatch.setenv("FF_CHAT_BOUNDARY", "1")
    current_operator.set("ou_boss")
    rbac._ADMIN_ROLES["ou_boss"] = "boss"
    assert chat_boundary.sender_context_block() == []      # 老板自由聊


def test_boundary_no_operator_system(monkeypatch):
    monkeypatch.setenv("FF_CHAT_BOUNDARY", "1")
    current_operator.set("")                               # 定时/晨会/无 sender
    assert chat_boundary.sender_context_block() == []


def test_boundary_unknown_as_employee(monkeypatch):
    monkeypatch.setenv("FF_CHAT_BOUNDARY", "1")
    current_operator.set("ou_stranger")                    # 未绑定/未知 → default → 员工
    assert len(chat_boundary.sender_context_block()) == 1


def test_cached_system_off_unchanged():
    from poc_pharma.shared.llm_cache import cached_system
    blocks = cached_system("hello")
    assert len(blocks) == 1 and blocks[0]["text"] == "hello"
    assert blocks[0]["cache_control"]["type"] == "ephemeral"


def test_cached_system_on_employee_appends(monkeypatch):
    from poc_pharma.shared.llm_cache import cached_system
    monkeypatch.setenv("FF_CHAT_BOUNDARY", "1")
    current_operator.set("ou_emp")
    rbac._ADMIN_ROLES["ou_emp"] = "ops"
    blocks = cached_system("hello")
    assert len(blocks) == 2                                # 缓存块 + 边界块
    assert blocks[0]["cache_control"]["type"] == "ephemeral"   # 前缀缓存断点仍在第一块
    assert "cache_control" not in blocks[1]
