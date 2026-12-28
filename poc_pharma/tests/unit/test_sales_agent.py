"""PharmaSalesAgent 测试

Phase 2-1 基础测试。
Mock Anthropic 客户端避免真调 API。
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from poc_pharma.agents.sales.agent import PharmaSalesAgent


@pytest.fixture
def mock_anthropic() -> AsyncMock:
    """Mock Anthropic 客户端"""
    client = AsyncMock()
    mock_response = MagicMock()
    mock_response.stop_reason = "end_turn"
    text_block = MagicMock()
    text_block.type = "text"
    text_block.text = "销售助理回复测试"
    mock_response.content = [text_block]
    client.messages.create = AsyncMock(return_value=mock_response)
    return client


def test_agent_capabilities(mock_anthropic: AsyncMock) -> None:
    """Agent 能力清单（含新增企业视觉物料）"""
    agent = PharmaSalesAgent(mock_anthropic)
    caps = agent.get_capabilities()
    assert len(caps) == 6
    cap_ids = [c["id"] for c in caps]
    assert "product_query" in cap_ids
    assert "price_lookup" in cap_ids
    assert "quotation_gen" in cap_ids
    assert "talk_track_gen" in cap_ids
    assert "combo_proposal" in cap_ids
    assert "enterprise_visual" in cap_ids


@pytest.mark.asyncio
async def test_agent_ask(mock_anthropic: AsyncMock) -> None:
    """Agent ask 方法调 Claude"""
    agent = PharmaSalesAgent(mock_anthropic)
    response = await agent.ask("双盐酸氟桂利嗪批发价多少？")
    assert response == "销售助理回复测试"
    mock_anthropic.messages.create.assert_called_once()
    # Prompt Caching 回归断言：system 必须是带 ephemeral 断点的内容块列表（防退回字符串）
    system_arg = mock_anthropic.messages.create.call_args.kwargs["system"]
    assert isinstance(system_arg, list)
    assert system_arg[0]["cache_control"]["type"] == "ephemeral"
