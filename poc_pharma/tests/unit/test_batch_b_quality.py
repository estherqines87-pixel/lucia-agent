"""质量基建行为锁：LLM 协议校验器 + 模型可见上下文投影。"""
from __future__ import annotations

import pytest

from poc_pharma.tests.llm_protocol import render_model_visible, validate_request


def test_合法多轮工具序列通过() -> None:
    validate_request([
        {"role": "user", "content": "查维C价格"},
        {"role": "assistant", "content": [
            {"type": "text", "text": "我查一下"},
            {"type": "tool_use", "id": "t1", "name": "lookup_price", "input": {}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "12.5"}]},
        {"role": "assistant", "content": "维C 12.5 元"},
    ])


def test_孤儿tool_use被抓() -> None:
    with pytest.raises(AssertionError, match="漏回填|未回填"):
        validate_request([
            {"role": "user", "content": "查"},
            {"role": "assistant", "content": [
                {"type": "tool_use", "id": "t1", "name": "x", "input": {}}]},
            {"role": "user", "content": [{"type": "text", "text": "无关回复"}]},
        ])


def test_无配对tool_result被抓() -> None:
    with pytest.raises(AssertionError, match="无配对"):
        validate_request([
            {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "ghost", "content": "x"}]},
        ])


def test_空content被抓() -> None:
    with pytest.raises(AssertionError, match="为空"):
        validate_request([{"role": "user", "content": ""}])


def test_首条非user被抓() -> None:
    with pytest.raises(AssertionError, match="首条"):
        validate_request([{"role": "assistant", "content": "hi"}])


def test_cached_system_投影结构() -> None:
    """模型可见投影：cached_system 的块结构+缓存标记可被快照锁住（改注入=diff 可见）。"""
    from poc_pharma.shared.llm_cache import cached_system

    sys_blocks = cached_system("你是销售助理 Aria。价格红线规则……")
    view = render_model_visible(sys_blocks, [{"role": "user", "content": "在吗"}])
    assert "S0" in view and "+cache" in view, f"cached_system 应产出带缓存标记的块:\n{view}"
    assert "00:user/text: 在吗" in view


def test_投影_工具轮形态() -> None:
    view = render_model_visible("sys", [
        {"role": "user", "content": "查"},
        {"role": "assistant", "content": [
            {"type": "tool_use", "id": "t1", "name": "lookup_price", "input": {}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "null"}]},
    ])
    assert "01:assistant/tool_use: id=t1 name=lookup_price" in view
    assert "02:user/tool_result: for=t1" in view
