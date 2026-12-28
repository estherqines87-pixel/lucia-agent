"""反问回放（修真 bug）：上一轮命中多品类反问、本轮答品名 → 用三轮历史喂 LLM，保住原始意图。

bug：用户「给我维C的话术」→ 反问 →「维C银翘片」→ 错给报价（意图丢失）。修法：反问时记住原话，下一轮把 [原话, 反问, 品
名] 三轮历史喂 LLM，让模型据原始意图作答。本测试断言：① 回放时 LLM 收到完整三轮历史(第一轮含原始意图) ② 菜单保活(选完
一项还能接着选另一项·换新话题才清掉) ③ 价格红线：回放路径末轮仍过 filter_rx_price
④ 命中反问时确实 remember 了原始意图 ⑤ 序号选择在代码层翻译成品名。全 mock，无 DB/LLM/网络。
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from poc_pharma.agents.orchestrator.agent import PharmaOrchestratorAgent
from poc_pharma.agents.sales.agent import PharmaSalesAgent
from poc_pharma.shared import clarify_session as cs


@pytest.fixture(autouse=True)
def _clean_store():
    cs._store.clear()
    yield
    cs._store.clear()


def _mock_client(text: str = "ok") -> AsyncMock:
    client = AsyncMock()
    resp = MagicMock()
    resp.stop_reason = "end_turn"
    tb = MagicMock()
    tb.type = "text"
    tb.text = text
    resp.content = [tb]
    client.messages.create = AsyncMock(return_value=resp)
    return client


@pytest.mark.asyncio
async def test_sales_replay_feeds_three_turn_history() -> None:
    """记住"卖维C的话术"反问 → 用户答"维C银翘片" → LLM 收到完整三轮历史(原始意图保留)。"""
    client = _mock_client("这是维C银翘片的销售话术…")
    cs.remember(
        "chat1",
        "给我一段卖维C的话术",
        "您要的「维C」命中多类… 1.维C银翘片 2.维生素C片",
        ["维C银翘片", "维生素C片"],
    )
    agent = PharmaSalesAgent(client)
    reply = await agent.ask("维C银翘片", session_id="chat1")
    assert reply == "这是维C银翘片的销售话术…"
    msgs = client.messages.create.call_args.kwargs["messages"]
    assert len(msgs) == 3
    assert msgs[0]["role"] == "user" and "话术" in msgs[0]["content"]  # 原始意图在历史里
    assert msgs[1]["role"] == "assistant"
    assert msgs[2]["role"] == "user" and msgs[2]["content"] == "维C银翘片"


@pytest.mark.asyncio
async def test_sales_replay_keeps_menu_alive() -> None:
    """菜单保活：选完一项后 pending 仍在（刷新 TTL），用户接着选另一项也认。"""
    client = _mock_client()
    cs.remember("chat1", "给我维C的话术", "clar", ["维C银翘片", "维生素C片"])
    agent = PharmaSalesAgent(client)
    await agent.ask("维C银翘片", session_id="chat1")
    p = cs.pop_pending("chat1")
    assert p is not None and p.groups == ["维C银翘片", "维生素C片"]


@pytest.mark.asyncio
async def test_sales_digit_selection_translated_to_group_name() -> None:
    """用户回「2」→ 代码层翻译成品名喂 LLM（绝不让 LLM 拿数字当品名查库）。"""
    client = _mock_client("维生素C片价格如下…")
    cs.remember("chat1", "维生素C多少钱", "clar 1.维C银翘片 2.维生素C片", ["维C银翘片", "维生素C片"])
    agent = PharmaSalesAgent(client)
    await agent.ask("2", session_id="chat1")
    msgs = client.messages.create.call_args.kwargs["messages"]
    assert len(msgs) == 3
    assert msgs[2]["content"] == "维生素C片"  # 「2」已被翻译成品名


@pytest.mark.asyncio
async def test_sales_select_one_then_two_both_work() -> None:
    """用户实测 bug 复现：回「1」出维C银翘片后再回「2」，必须出维生素C片（不再「没找到品名为2」）。"""
    client = _mock_client("好的")
    cs.remember("chat1", "维生素C多少钱", "clar 1.维C银翘片 2.维生素C片", ["维C银翘片", "维生素C片"])
    agent = PharmaSalesAgent(client)
    await agent.ask("1", session_id="chat1")
    assert client.messages.create.call_args.kwargs["messages"][2]["content"] == "维C银翘片"
    await agent.ask("2", session_id="chat1")  # 菜单保活 → 第二次选择仍走回放
    msgs = client.messages.create.call_args.kwargs["messages"]
    assert len(msgs) == 3 and msgs[2]["content"] == "维生素C片"


@pytest.mark.asyncio
async def test_sales_replay_still_runs_rx_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    """价格红线回归：回放路径末轮仍过 filter_rx_price（处方药 0 价红线不被回放绕过）。"""
    hit = {}

    def _spy(result: str, tool_text: str) -> str:
        hit["called"] = True
        return result

    monkeypatch.setattr("poc_pharma.agents.sales.agent.filter_rx_price", _spy)
    client = _mock_client("话术内容")
    cs.remember("chat1", "给维C的话术", "clar", ["维C银翘片", "维生素C片"])
    agent = PharmaSalesAgent(client)
    await agent.ask("维C银翘片", session_id="chat1")
    assert hit.get("called") is True


@pytest.mark.asyncio
async def test_sales_pre_check_remembers_intent(monkeypatch: pytest.MonkeyPatch) -> None:
    """命中反问时 remember 原始意图（供下一轮回放）；反问仍绕开 LLM。"""
    monkeypatch.setattr(
        "poc_pharma.agents.sales.agent.query_product",
        AsyncMock(return_value={
            "needs_clarification": True,
            "product_groups": ["维C银翘片", "维生素C片"],
        }),
    )
    client = _mock_client()
    agent = PharmaSalesAgent(client)
    reply = await agent.ask("给我一段卖维C的话术", session_id="chat1")
    assert "维C银翘片" in reply  # 返回反问文案
    client.messages.create.assert_not_called()  # 反问绕开 LLM
    p = cs.pop_pending("chat1")
    assert p is not None and "话术" in p.original_message


@pytest.mark.asyncio
async def test_sales_unrelated_reply_does_not_replay(monkeypatch: pytest.MonkeyPatch) -> None:
    """有 pending 但用户换了新问题（非答案）→ 不回放：清掉旧 pending，按全新意图走单轮。"""
    monkeypatch.setattr(
        "poc_pharma.agents.sales.agent.query_product",
        AsyncMock(return_value={"needs_clarification": False}),
    )
    client = _mock_client("已为您查询")
    cs.remember("chat1", "给我维C的话术", "clar", ["维C银翘片", "维生素C片"])
    agent = PharmaSalesAgent(client)
    await agent.ask("帮我查阿莫西林库存", session_id="chat1")
    msgs = client.messages.create.call_args.kwargs["messages"]
    assert len(msgs) == 1  # 单轮，不是三轮回放
    assert cs.pop_pending("chat1") is None  # 旧 pending 已被清掉


@pytest.mark.asyncio
async def test_orchestrator_replay_feeds_three_turn_history() -> None:
    """中控也支持回放：原始意图(合同) + 反问 + 品名 三轮历史喂 Nova LLM。"""
    client = _mock_client("已派工…")
    cs.remember(
        "chatX",
        "给我维C的合同",
        "clar 1.维C银翘片 2.维生素C片",
        ["维C银翘片", "维生素C片"],
    )
    agent = PharmaOrchestratorAgent(client)
    reply = await agent.ask("维C银翘片", session_id="chatX")
    assert reply == "已派工…"
    # 这个替身对强制派工也回文字（新旗舰上会这样）——Nova 不再把它当最终答复，按回放意图合成转派给 Aria；回放的三轮历史看
    # Nova 自己那一次（第一次调用）
    msgs = client.messages.create.call_args_list[0].kwargs["messages"]
    assert len(msgs) == 3
    assert "合同" in msgs[0]["content"]  # 原始意图保留
    assert msgs[2]["content"] == "维C银翘片"


@pytest.mark.asyncio
async def test_orchestrator_digit_selection_translated() -> None:
    """中控同款：序号选择翻译成品名再进派工 LLM。"""
    client = _mock_client("已派工…")
    cs.remember("chatX", "维生素C多少钱", "clar 1.维C银翘片 2.维生素C片", ["维C银翘片", "维生素C片"])
    agent = PharmaOrchestratorAgent(client)
    await agent.ask("第二个", session_id="chatX")
    msgs = client.messages.create.call_args_list[0].kwargs["messages"]   # Nova 自己那一次（之后是合成转派给 Aria）
    assert msgs[2]["content"] == "维生素C片"
    assert cs.pop_pending("chatX") is not None  # 菜单保活
