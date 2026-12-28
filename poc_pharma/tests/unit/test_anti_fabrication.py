"""防 AI 瞎编医药信息·承重测试：talk_track 查无即拒、不诱导临床、只注入核实事实。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

import poc_pharma.jinnang.product_knowledge as pk
from poc_pharma.agents.sales.capabilities.talk_track_gen import generate_talk_track
from poc_pharma.jinnang.product_knowledge import _UNVERIFIED_REPLY


def _echo_client() -> AsyncMock:
    """回显 prompt 的 mock client（response.text = 收到的 prompt，便于断言 prompt 内容）。"""
    client = AsyncMock()

    async def _create(**kwargs):
        prompt = kwargs["messages"][0]["content"]
        resp = MagicMock()
        block = MagicMock()
        block.text = "话术：" + prompt  # 回显
        resp.content = [block]
        resp.usage = MagicMock(output_tokens=5)
        return resp

    client.messages.create = AsyncMock(side_effect=_create)
    return client


@pytest.fixture
def kb(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(pk, "_cache", {
        "乙药": {  # 已核实、可外露、无临床
            "verified": True, "shareable_external": True,
            "selling_points": ["卖点B"], "indications": [], "clinical_data": [],
        },
        "丙处方药": {  # 处方药不可外露
            "verified": True, "shareable_external": False, "selling_points": ["须资质"],
        },
    })


# ── V1：查无核实资料 → 安全占位，绝不调 LLM 编医学内容 ──

@pytest.mark.asyncio
async def test_no_knowledge_refuses_without_calling_llm(kb) -> None:
    client = _echo_client()
    out = await generate_talk_track({"customer_name": "甲医院"}, "查无此药", anthropic_client=client)
    assert out["talk_track"] == _UNVERIFIED_REPLY
    assert out["knowledge_status"] == "unverified"
    client.messages.create.assert_not_called()  # 关键：没让 LLM 编


@pytest.mark.asyncio
async def test_rx_external_refuses_without_calling_llm(kb) -> None:
    """处方药对外→门控→走拒答，绝不调 LLM 编处方药临床。"""
    client = _echo_client()
    out = await generate_talk_track({"customer_name": "某诊所"}, "丙处方药", anthropic_client=client, external=True)
    assert out["talk_track"] == _UNVERIFIED_REPLY
    client.messages.create.assert_not_called()


# ── V2：有卖点无临床 → prompt 不出现"强调临床数据"、不留临床空槽 ──

@pytest.mark.asyncio
async def test_no_clinical_prompt_does_not_invite_clinical(kb) -> None:
    client = _echo_client()
    await generate_talk_track({"customer_name": "甲医院"}, "乙药", style="professional", anthropic_client=client)
    prompt = client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "强调临床数据" not in prompt          # 无临床时去掉诱导
    assert "【已核实临床数据】" not in prompt      # 无临床小标题（结构性省略）
    assert "卖点B" in prompt                      # 用了核实卖点


# ── V3：有知识 → prompt 含"只能使用核实资料"硬约束；返回带约束给汇总层 ──

@pytest.mark.asyncio
async def test_injects_constraint_into_prompt_and_return(kb) -> None:
    client = _echo_client()
    out = await generate_talk_track({"customer_name": "甲医院"}, "乙药", anthropic_client=client)
    prompt = client.messages.create.call_args.kwargs["messages"][0]["content"]
    assert "只能使用上面【已核实】资料" in prompt
    assert out["knowledge_status"] == "verified"
    assert "_compliance_constraint" in out  # 约束随返回 → 进 tool_result → 汇总层可见
