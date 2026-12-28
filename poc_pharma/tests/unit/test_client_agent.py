"""PharmaClientAgent 测试

Phase 2-2 基础测试。
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from poc_pharma.agents.client.agent import PharmaClientAgent


@pytest.fixture
def mock_anthropic() -> AsyncMock:
    """Mock Anthropic 客户端"""
    client = AsyncMock()
    mock_response = MagicMock()
    mock_response.stop_reason = "end_turn"
    text_block = MagicMock()
    text_block.type = "text"
    text_block.text = "客户管家回复测试"
    mock_response.content = [text_block]
    client.messages.create = AsyncMock(return_value=mock_response)
    return client


def test_agent_capabilities(mock_anthropic: AsyncMock) -> None:
    """Agent 3 大能力清单"""
    agent = PharmaClientAgent(mock_anthropic)
    caps = agent.get_capabilities()
    assert len(caps) == 3
    cap_ids = [c["id"] for c in caps]
    assert "lead_recording" in cap_ids
    assert "follow_up" in cap_ids
    assert "sales_analytics" in cap_ids


@pytest.mark.asyncio
async def test_agent_ask(mock_anthropic: AsyncMock) -> None:
    """Agent ask 方法调 Claude"""
    agent = PharmaClientAgent(mock_anthropic)
    response = await agent.ask("张老板上次问了什么？")
    assert response == "客户管家回复测试"
    mock_anthropic.messages.create.assert_called_once()
    # Prompt Caching 回归断言：system 为带 ephemeral 断点的内容块列表
    call_args = mock_anthropic.messages.create.call_args
    assert isinstance(call_args.kwargs["system"], list)
    assert call_args.kwargs["system"][0]["cache_control"]["type"] == "ephemeral"
