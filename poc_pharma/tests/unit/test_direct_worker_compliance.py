"""直连专员路径·处方药价格红线测试（独立机器人=用户直连，绕过 Nova → worker 自带过滤）。

证明：①lookup_price 不再对处方药出价（堵聊天+文件漏价）②直连 Aria 末轮含价+处方药标记→被过滤。
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

import poc_pharma.agents.sales.agent as sales_agent
import poc_pharma.agents.sales.capabilities.price_lookup as price_lookup
from poc_pharma.agents.sales.agent import PharmaSalesAgent
from poc_pharma.shared.rx_filter import _PRICE_PATTERNS, _RX_SAFE_REPLY

# ── V2：lookup_price 处方药→null+标记；OTC 正常出价（不误伤）──

@pytest.mark.asyncio
async def test_lookup_price_rx_returns_no_price(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        price_lookup, "fetch_product_by_id",
        AsyncMock(return_value={"product_name": "某受管制产品", "category": "受管制品类"}),
    )
    out = await price_lookup.lookup_price("P00002")
    assert out["applicable_price"] is None
    assert out["is_prescription"] is True
    assert out["applicable_tier"] == "rx_blocked"
    assert "compliance_note" in out
    # 整个返回里不含任何价格 key 的数字
    for k in ("factory_price", "wholesale_price", "retail_price", "vip_price"):
        assert k not in out


@pytest.mark.asyncio
async def test_lookup_price_otc_preserves_price(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        price_lookup, "fetch_product_by_id",
        AsyncMock(return_value={"product_name": "维生素C片", "category": "OTC"}),
    )
    monkeypatch.setattr(
        price_lookup, "fetch_price_by_product",
        AsyncMock(return_value={
            "factory_price": 10, "wholesale_price": 13, "retail_price": 18, "vip_price": 11,
        }),
    )
    out = await price_lookup.lookup_price("P00158")
    assert out["applicable_price"] == 13.0  # OTC 正常出批发价
    assert not out.get("is_prescription")


# ── V1：直连 Aria，末轮含价 + 工具结果带处方药标记 → filter_rx_price 替换为零价安全话术 ──

def _text_resp(text: str) -> MagicMock:
    r = MagicMock(); r.stop_reason = "end_turn"
    b = MagicMock(); b.type = "text"; b.text = text
    r.content = [b]; r.usage = MagicMock(output_tokens=5)
    return r


def _tool_resp() -> MagicMock:
    r = MagicMock(); r.stop_reason = "tool_use"
    b = MagicMock(); b.type = "tool_use"; b.name = "lookup_price"; b.input = {"product_id": "P00002"}; b.id = "t1"
    r.content = [b]; r.usage = MagicMock(output_tokens=5)
    return r


@pytest.mark.asyncio
async def test_direct_aria_rx_price_filtered(monkeypatch: pytest.MonkeyPatch) -> None:
    """直连 Aria 问处方药价：即便模型末轮吐出价格，worker 输出过滤替换为零价安全话术。"""
    # 入口反问门：桩成无需澄清，直接走 LLM
    monkeypatch.setattr(sales_agent, "query_product", AsyncMock(return_value={"needs_clarification": False}))
    # 工具返回处方药标记（tool_results_text 带 is_prescription）
    monkeypatch.setattr(
        sales_agent, "run_tool",
        AsyncMock(return_value={"is_prescription": True, "compliance_note": "需资质", "applicable_price": None}),
    )
    client = AsyncMock()
    client.messages.create = AsyncMock(side_effect=[_tool_resp(), _text_resp("阿莫西林 批发价 ¥12.5/盒")])
    agent = PharmaSalesAgent(client)

    out = await agent.ask("阿莫西林多少钱")  # 直连(clarify 默认 True)
    assert out == _RX_SAFE_REPLY
    for pat in _PRICE_PATTERNS:
        assert pat.search(out) is None  # 零价格


@pytest.mark.asyncio
async def test_direct_aria_otc_price_preserved(monkeypatch: pytest.MonkeyPatch) -> None:
    """直连 Aria 问 OTC 价：工具结果无处方药标记 → 过滤 no-op，价格正常返回（不误伤）。"""
    monkeypatch.setattr(sales_agent, "query_product", AsyncMock(return_value={"needs_clarification": False}))
    monkeypatch.setattr(
        sales_agent, "run_tool",
        AsyncMock(return_value={"product_name": "维生素C片", "applicable_price": 9.9}),
    )
    client = AsyncMock()
    client.messages.create = AsyncMock(side_effect=[_tool_resp(), _text_resp("维生素C片 批发价 ¥9.9")])
    agent = PharmaSalesAgent(client)

    out = await agent.ask("维生素C片多少钱")
    assert "9.9" in out  # OTC 价格保留，未被误过滤
