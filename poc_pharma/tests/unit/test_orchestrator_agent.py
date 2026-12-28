"""PharmaOrchestratorAgent 测试

Phase 2-4 基础测试。
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from poc_pharma.agents.orchestrator.agent import PharmaOrchestratorAgent


@pytest.fixture
def mock_anthropic() -> AsyncMock:
    """Mock Anthropic 客户端"""
    client = AsyncMock()
    mock_response = MagicMock()
    mock_response.stop_reason = "end_turn"
    text_block = MagicMock()
    text_block.type = "text"
    text_block.text = "中控调度回复测试"
    mock_response.content = [text_block]
    client.messages.create = AsyncMock(return_value=mock_response)
    return client


def test_agent_capabilities(mock_anthropic: AsyncMock) -> None:
    """Agent 4 大能力清单"""
    agent = PharmaOrchestratorAgent(mock_anthropic)
    caps = agent.get_capabilities()
    assert len(caps) == 4
    cap_ids = [c["id"] for c in caps]
    assert "intent_recognition" in cap_ids
    assert "multi_agent_coord" in cap_ids
    assert "risk_control" in cap_ids
    assert "task_state_mgmt" in cap_ids


@pytest.mark.asyncio
async def test_agent_ask(mock_anthropic: AsyncMock, monkeypatch: pytest.MonkeyPatch) -> None:
    """Agent ask 方法调 Claude（首调 auto·max_tokens 2048·要查数据没派工 → 强制重调一次）"""
    # 桩掉入口澄清门的 query_product（去 DB 耦合）：无需澄清 → 照常走 LLM
    monkeypatch.setattr(
        "poc_pharma.agents.orchestrator.agent.query_product",
        AsyncMock(return_value={"needs_clarification": False}),
    )
    agent = PharmaOrchestratorAgent(mock_anthropic)
    response = await agent.ask("我要看本周销售情况")
    assert response == "中控调度回复测试"
    # 首调 auto（回答上限按汇总轮 2048）；「销售情况」要查系统数据必须派工。只看消息就能定的「必须交同事」改在首调之前判 →
    # 首调直接 any，不再先 auto 答一遍、丢掉、再 any 重调（原来这里是两次调用·NOVA_PRECHECK_ROUTE=0 回原样·老路另有专测）。
    calls = mock_anthropic.messages.create.call_args_list
    # 这个替身对强制派工也回文字（新旗舰上会这样）——Nova 不再把它当最终答复，按领域合成一次转派（「销售情况」→ Atlas），第
    # 二次调用是 Atlas 的；Nova 自己仍只调一次
    assert len(calls) == 2
    assert calls[0].kwargs["tool_choice"] == {"type": "any"} and calls[0].kwargs["max_tokens"] == 2048
    assert calls[1].kwargs["tools"] != calls[0].kwargs["tools"]
    call_args = calls[0]
    # Prompt Caching 回归断言：system 为带 ephemeral 断点的内容块列表
    assert isinstance(call_args.kwargs["system"], list)
    assert call_args.kwargs["system"][0]["cache_control"]["type"] == "ephemeral"


@pytest.mark.asyncio
async def test_entry_clarify_short_circuits_before_llm(
    mock_anthropic: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """入口澄清门：命中多品类→代码直接反问,绕开 LLM(根治维C漂移)。

    断言:① 反问文案含两个品名 ② messages.create 完全没被调用(LLM 被绕开)。
    """
    monkeypatch.setattr(
        "poc_pharma.agents.orchestrator.agent.query_product",
        AsyncMock(return_value={
            "needs_clarification": True,
            "product_groups": ["维C银翘片", "维生素C片"],
        }),
    )
    agent = PharmaOrchestratorAgent(mock_anthropic)
    response = await agent.ask("查一下维C的价格")
    assert "维C银翘片" in response
    assert "维生素C片" in response
    assert "请问您要的是哪一种" in response
    # 关键:LLM 完全没被调用(澄清在入口代码层定夺)
    mock_anthropic.messages.create.assert_not_called()
