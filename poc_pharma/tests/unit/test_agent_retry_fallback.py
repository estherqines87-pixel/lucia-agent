"""4 Agent 自动重试 + 永不空回复 + 合规不被碰坏 的端到端单测（mock LLM）。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from poc_pharma.agents.client.agent import PharmaClientAgent
from poc_pharma.agents.cockpit.agent import PharmaCockpitAgent
from poc_pharma.agents.orchestrator.agent import PharmaOrchestratorAgent
from poc_pharma.agents.orchestrator.tool_runner import _PRICE_PATTERNS, _RX_SAFE_REPLY
from poc_pharma.agents.sales.agent import PharmaSalesAgent
from poc_pharma.shared.llm_retry import _SAFE_FALLBACK


def _text_resp(text: str) -> MagicMock:
    r = MagicMock()
    r.stop_reason = "end_turn"
    b = MagicMock()
    b.type = "text"
    b.text = text
    r.content = [b]
    return r


def _tool_resp(name: str = "route_to_aria", task: str = "x", tid: str = "t1") -> MagicMock:
    r = MagicMock()
    r.stop_reason = "tool_use"
    b = MagicMock()
    b.type = "tool_use"
    b.name = name
    b.input = {"task": task}
    b.id = tid
    r.content = [b]
    return r


def _mock_client(create: AsyncMock) -> AsyncMock:
    c = AsyncMock()
    c.messages.create = create
    return c


# ── 空回复 → 兜底（永不石沉大海）──

@pytest.mark.asyncio
async def test_orchestrator_empty_returns_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Nova 末轮空 + 无专员可转述 → 重试(attempts=2)耗尽 → 友好兜底。"""
    monkeypatch.setattr(
        "poc_pharma.agents.orchestrator.agent.query_product",
        AsyncMock(return_value={"needs_clarification": False}),
    )
    create = AsyncMock(return_value=_text_resp(""))
    agent = PharmaOrchestratorAgent(_mock_client(create))
    out = await agent.ask("随便问问")
    assert out == _SAFE_FALLBACK
    assert create.await_count == 2  # attempts=2，跑满两次


@pytest.mark.asyncio
async def test_sales_empty_returns_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """专员(Aria) attempts=1：空 → 不重试，直接友好兜底。"""
    monkeypatch.setattr(
        "poc_pharma.agents.sales.agent.query_product",
        AsyncMock(return_value={"needs_clarification": False}),
    )
    create = AsyncMock(return_value=_text_resp(""))
    agent = PharmaSalesAgent(_mock_client(create))
    out = await agent.ask("查个东西")
    assert out == _SAFE_FALLBACK
    assert create.await_count == 1


@pytest.mark.asyncio
async def test_cockpit_empty_returns_fallback() -> None:
    create = AsyncMock(return_value=_text_resp(""))
    agent = PharmaCockpitAgent(_mock_client(create))
    out = await agent.ask("经营怎么样")
    assert out == _SAFE_FALLBACK
    assert create.await_count == 1


@pytest.mark.asyncio
async def test_client_empty_returns_fallback() -> None:
    create = AsyncMock(return_value=_text_resp(""))
    agent = PharmaClientAgent(_mock_client(create))
    out = await agent.ask("客户情况")
    assert out == _SAFE_FALLBACK
    assert create.await_count == 1


# ── Nova 结构性空回复根治：末轮没人话 → 转述真实专员回复 ──

@pytest.mark.asyncio
async def test_orchestrator_relays_worker_reply_when_final_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "poc_pharma.agents.orchestrator.agent.query_product",
        AsyncMock(return_value={"needs_clarification": False}),
    )
    monkeypatch.setattr(
        "poc_pharma.agents.orchestrator.agent.run_route",
        AsyncMock(return_value={"worker": "aria", "reply": "专员真实回复内容", "pdf_paths": []}),
    )
    create = AsyncMock(side_effect=[_tool_resp(), _text_resp("")])  # 首轮派工，末轮空
    agent = PharmaOrchestratorAgent(_mock_client(create))
    out = await agent.ask("帮我问问销售")
    assert out == "专员真实回复内容"  # 末轮空→转述专员真实回复，非空、不兜底


# ── 合规价格红线：重试/包装器不绕过 filter_rx_price ──

@pytest.mark.asyncio
async def test_filter_rx_still_applies_through_wrapper(monkeypatch: pytest.MonkeyPatch) -> None:
    """tool_results 含处方药标记 + 模型末轮出价 → filter_rx_price 仍替换为零价安全话术。"""
    monkeypatch.setattr(
        "poc_pharma.agents.orchestrator.agent.query_product",
        AsyncMock(return_value={"needs_clarification": False}),
    )
    monkeypatch.setattr(
        "poc_pharma.agents.orchestrator.agent.run_route",
        AsyncMock(return_value={"worker": "aria", "reply": "X", "is_prescription": True, "pdf_paths": []}),
    )
    create = AsyncMock(side_effect=[_tool_resp(), _text_resp("阿莫西林出厂价 ¥12.5/盒")])
    agent = PharmaOrchestratorAgent(_mock_client(create))
    out = await agent.ask("阿莫西林多少钱")
    assert out == _RX_SAFE_REPLY  # 命中处方药过滤 → 安全话术
    for pat in _PRICE_PATTERNS:  # 双保险：输出零价格
        assert pat.search(out) is None


# ── sales clarify 透传（守 run_route 契约 / 维C 路由）──

@pytest.mark.asyncio
async def test_sales_clarify_threaded_through_wrapper(monkeypatch: pytest.MonkeyPatch) -> None:
    """clarify=True→入口反问；clarify=False→跳过反问走 LLM。证明包装器把 clarify 透传进 _ask_once。"""
    monkeypatch.setattr(
        "poc_pharma.agents.sales.agent.query_product",
        AsyncMock(return_value={"needs_clarification": True, "product_groups": ["甲药", "乙药"]}),
    )
    create = AsyncMock(return_value=_text_resp("正常报价回复"))

    # clarify=True（默认）：入口命中多品类→反问，不调 LLM
    agent1 = PharmaSalesAgent(_mock_client(create))
    out_true = await agent1.ask("查个药")
    assert "请问您要的是哪一种" in out_true

    # clarify=False：跳过入口反问 → 走 LLM → 返回模型文本
    agent2 = PharmaSalesAgent(_mock_client(create))
    out_false = await agent2.ask("查个药", clarify=False)
    assert out_false == "正常报价回复"
