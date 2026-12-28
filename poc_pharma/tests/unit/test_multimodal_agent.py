"""多模态 agent 链路 test：content_blocks 进 LLM、但不绕过价格红线守卫。

证明：① 风控/空白守卫仍跑 derived_text(message)，content_blocks 不旁路；
     ② content_blocks 作为 user content 真喂进 messages.create（图片/PDF 被看到）。
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from poc_pharma.agents.client.agent import PharmaClientAgent
from poc_pharma.agents.cockpit.agent import PharmaCockpitAgent
from poc_pharma.agents.sales.agent import PharmaSalesAgent

_IMG_BLOCK = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}}


@pytest.fixture
def mock_anthropic() -> AsyncMock:
    client = AsyncMock()
    resp = MagicMock()
    resp.stop_reason = "end_turn"
    blk = MagicMock()
    blk.type = "text"
    blk.text = "看到了，这是回复"
    resp.content = [blk]
    client.messages.create = AsyncMock(return_value=resp)
    return client


async def test_risk_blocks_even_with_content_blocks(mock_anthropic: AsyncMock) -> None:
    """价格红线：带图也好，message 命中风控词(返点)→拦在 LLM 前，绝不调 Claude。"""
    agent = PharmaSalesAgent(mock_anthropic)
    reply = await agent.ask("这个大单给点返点", content_blocks=[_IMG_BLOCK])
    assert "审批" in reply  # 风控话术
    mock_anthropic.messages.create.assert_not_called()  # 没进 LLM


async def test_content_blocks_reach_llm(mock_anthropic: AsyncMock) -> None:
    """content_blocks 作为首轮 user content 真喂进 messages.create（图片被 Claude 看到）。"""
    agent = PharmaSalesAgent(mock_anthropic)
    reply = await agent.ask("帮我看看这张图", content_blocks=[_IMG_BLOCK])
    assert reply == "看到了，这是回复"
    mock_anthropic.messages.create.assert_called()
    sent = mock_anthropic.messages.create.call_args.kwargs["messages"][0]["content"]
    assert sent == [_IMG_BLOCK]  # 不是字符串，是内容块


@pytest.mark.parametrize("cls", [PharmaClientAgent, PharmaCockpitAgent])
async def test_workers_accept_content_blocks(cls, mock_anthropic: AsyncMock) -> None:
    """client/cockpit 也接受 content_blocks 且作为 user content 下发。"""
    agent = cls(mock_anthropic)
    reply = await agent.ask("看看这张图", content_blocks=[_IMG_BLOCK])
    assert reply == "看到了，这是回复"
    sent = mock_anthropic.messages.create.call_args.kwargs["messages"][0]["content"]
    assert sent == [_IMG_BLOCK]


class _FakeWorker:
    """记录 ask 收到的 content_blocks 的假专员。"""

    _last_pdf_paths: list = []

    def __init__(self) -> None:
        self.seen: dict = {}

    async def ask(self, task, clarify=True, content_blocks=None):  # noqa: ANN001
        self.seen = {"task": task, "blocks": content_blocks}
        return "专员已处理"


async def test_run_route_forwards_media_to_worker() -> None:
    """Nova 转派时把原始媒体连同 task 一起给专员（专员亲眼看到原图）。"""
    from poc_pharma.agents.orchestrator.tool_runner import run_route

    w = _FakeWorker()
    out = await run_route("route_to_aria", {"task": "看这产品图报个价"}, {"aria": w}, content_blocks=[_IMG_BLOCK])
    assert out["reply"] == "专员已处理"
    blocks = w.seen["blocks"]
    assert blocks[0] == _IMG_BLOCK                      # 原图在
    assert blocks[-1]["type"] == "text" and "报个价" in blocks[-1]["text"]  # 末尾带 task 文字


async def test_run_route_no_media_unchanged() -> None:
    """无媒体时 content_blocks=None，专员走纯文字（行为不变）。"""
    from poc_pharma.agents.orchestrator.tool_runner import run_route

    w = _FakeWorker()
    await run_route("route_to_aria", {"task": "查维C价格"}, {"aria": w})
    assert w.seen["blocks"] is None
