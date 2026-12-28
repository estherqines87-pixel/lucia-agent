"""PharmaCockpitAgent 测试

Phase 2-3 基础测试。
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from poc_pharma.agents.cockpit.agent import PharmaCockpitAgent


@pytest.fixture
def mock_anthropic() -> AsyncMock:
    """Mock Anthropic 客户端"""
    client = AsyncMock()
    mock_response = MagicMock()
    mock_response.stop_reason = "end_turn"
    text_block = MagicMock()
    text_block.type = "text"
    text_block.text = "经营驾驶舱回复测试"
    mock_response.content = [text_block]
    client.messages.create = AsyncMock(return_value=mock_response)
    return client


def test_agent_capabilities(mock_anthropic: AsyncMock) -> None:
    """Agent 3 大能力清单"""
    agent = PharmaCockpitAgent(mock_anthropic)
    caps = agent.get_capabilities()
    assert len(caps) == 3
    cap_ids = [c["id"] for c in caps]
    assert "periodic_report" in cap_ids
    assert "inventory_advice" in cap_ids
    assert "management_advice" in cap_ids


@pytest.mark.asyncio
async def test_agent_ask(mock_anthropic: AsyncMock) -> None:
    """Agent ask 方法调 Claude（max_tokens 4096）"""
    agent = PharmaCockpitAgent(mock_anthropic)
    response = await agent.ask("本周销售情况怎么样？")
    assert response == "经营驾驶舱回复测试"
    mock_anthropic.messages.create.assert_called_once()
    # 验证 max_tokens 为 4096
    call_args = mock_anthropic.messages.create.call_args
    assert call_args.kwargs["max_tokens"] == 4096
    # Prompt Caching 回归断言：system 为带 ephemeral 断点的内容块列表
    assert isinstance(call_args.kwargs["system"], list)
    assert call_args.kwargs["system"][0]["cache_control"]["type"] == "ephemeral"


@pytest.mark.asyncio
async def test_sales_query_forces_analyze_sales(mock_anthropic: AsyncMock) -> None:
    """任务2：问销售→首轮 create 代码强制 tool_choice=analyze_sales（绕开 LLM 偏好）。"""
    agent = PharmaCockpitAgent(mock_anthropic)
    await agent.ask("这个月销售额多少？")
    call_args = mock_anthropic.messages.create.call_args
    assert call_args.kwargs["tool_choice"] == {"type": "tool", "name": "analyze_sales"}


@pytest.mark.asyncio
async def test_non_sales_query_no_force(mock_anthropic: AsyncMock) -> None:
    """非销售问法（库存/经营建议）不强制工具，保留 LLM 自主选择。"""
    agent = PharmaCockpitAgent(mock_anthropic)
    await agent.ask("帮我做个库存分析")
    call_args = mock_anthropic.messages.create.call_args
    assert "tool_choice" not in call_args.kwargs
