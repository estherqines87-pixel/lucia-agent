"""知识包加载器测试 + Agent 角色测试

Phase 2
- 3 层知识包合并 (9 测试)
- 知识包 + Agent 角色合并 (新增测试)
"""

from __future__ import annotations

import pytest

from poc_pharma.jinnang.jinnang_loader import (
    _deep_merge,
    load_jinnang,
)


# 默认知识包包已从医药翻转为通用——本文件测的是【医药皮】的内容，显式钉医药三件套，不再依赖默认（CI 无 .env 时默认=通用
# 会假红）。
@pytest.fixture(autouse=True)
def _pin_pharma_packs(monkeypatch):
    monkeypatch.setenv("JINNANG_UNIVERSAL", "pharma_base")
    monkeypatch.setenv("JINNANG_INDUSTRY", "pharma_wholesale")
    monkeypatch.setenv("JINNANG_STORE", "demo_company")
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)


# ===== 测试（向后兼容）=====
def test_deep_merge_simple() -> None:
    """简单合并测试"""
    base = {"a": 1, "b": 2}
    override = {"b": 3, "c": 4}
    result = _deep_merge(base, override)
    assert result == {"a": 1, "b": 3, "c": 4}


def test_deep_merge_nested() -> None:
    """嵌套 dict 递归合并"""
    base = {"persona": {"industry": "pharma", "tone": "formal"}}
    override = {"persona": {"tone": "professional", "language": "zh-CN"}}
    result = _deep_merge(base, override)
    assert result["persona"]["industry"] == "pharma"
    assert result["persona"]["tone"] == "professional"
    assert result["persona"]["language"] == "zh-CN"


# ===== 新增测试（agent_role）=====
def test_load_jinnang_invalid_role_raises() -> None:
    """无效角色文件抛 FileNotFoundError"""
    with pytest.raises(FileNotFoundError):
        load_jinnang(agent_role="unknown_role")


def test_4_agents_have_different_personas() -> None:
    """4 个 Agent 加载后人设不同"""
    sales = load_jinnang(agent_role="sales_role")
    client = load_jinnang(agent_role="client_role")
    cockpit = load_jinnang(agent_role="cockpit_role")
    orchestrator = load_jinnang(agent_role="orchestrator_role")

    names = [
        sales["persona"]["name"],
        client["persona"]["name"],
        cockpit["persona"]["name"],
        orchestrator["persona"]["name"],
    ]
    assert names == ["Aria", "Iris", "Atlas", "Nova"]
    # 4 个完全不同
    assert len(set(names)) == 4
