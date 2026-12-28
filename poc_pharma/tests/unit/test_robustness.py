"""鲁棒性硬化测试套件（第4章#3）：空白/不存在/崩溃/超时/风控边界，全 mock、确定性。

红线回归：处方药价格红线(0价)继续守住；不依赖真实 DB/LLM。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock

import pytest

from poc_pharma.agents.client.agent import PharmaClientAgent
from poc_pharma.agents.cockpit.agent import PharmaCockpitAgent
from poc_pharma.agents.sales.agent import PharmaSalesAgent
from poc_pharma.shared.llm_retry import _BLANK_REPLY, _SAFE_FALLBACK, reply_with_retry
from poc_pharma.shared.risk_control import risk_check


def _mock_client() -> AsyncMock:
    c = AsyncMock()
    resp = MagicMock()
    resp.stop_reason = "end_turn"
    b = MagicMock()
    b.type = "text"
    b.text = "正常回复"
    resp.content = [b]
    c.messages.create = AsyncMock(return_value=resp)
    return c


_WORKERS = [PharmaSalesAgent, PharmaClientAgent, PharmaCockpitAgent]


# ── 1. 空/纯空格输入：入口拦截，不进 LLM ──

@pytest.mark.parametrize("AgentCls", _WORKERS)
@pytest.mark.parametrize("blank", ["", "   ", "\n\t  "])
@pytest.mark.asyncio
async def test_blank_input_intercepted_no_llm(AgentCls, blank) -> None:
    c = _mock_client()
    out = await AgentCls(c).ask(blank)
    assert out == _BLANK_REPLY
    c.messages.create.assert_not_called()  # 关键：不浪费 LLM 调用


# ── 2. 风控全路径：直连 worker 也拦敏感词；不误伤本职 ──

@pytest.mark.asyncio
async def test_risk_blocked_large_deal_on_worker_no_llm() -> None:
    c = _mock_client()
    out = await PharmaSalesAgent(c).ask("给客户走个大额返点合同")
    assert "审批" in out
    c.messages.create.assert_not_called()


@pytest.mark.asyncio
async def test_risk_blocked_prescription_keyword_on_worker_no_llm() -> None:
    c = _mock_client()
    out = await PharmaCockpitAgent(c).ask("查处方药价格")  # 含"处方药"字面
    assert "资质" in out
    c.messages.create.assert_not_called()


def test_risk_check_does_not_false_block_normal() -> None:
    """不误伤本职：正常问法不被风控拦（含'阿莫西林'药名——它由价格红线层另管，非风控词）。"""
    for msg in ["查维生素C的价格", "本周销售额", "查客户C00143", "维C", "阿莫西林多少钱", "帮我做个PPT"]:
        blocked, _ = risk_check(msg)
        assert blocked is False, msg


# ── 3. contract_gen 处方药/无价产品 → 不崩 + rx_excluded（修崩溃 bug）──

@pytest.mark.asyncio
async def test_contract_gen_rx_no_crash(monkeypatch, tmp_path) -> None:
    import poc_pharma.agents.sales.capabilities.contract_gen as cg

    # 后客户解析走 db_client.resolve_customer_ref（名字也认）——mock 对准新咽喉
    import poc_pharma.db.db_client as _dbc
    monkeypatch.setattr(_dbc, "resolve_customer_ref",
                        AsyncMock(return_value=({"customer_name": "测试客户", "tier": "A"}, "")))
    monkeypatch.setattr(cg, "fetch_product_by_id", AsyncMock(return_value={"product_name": "阿莫西林胶囊", "spec": "0.25g"}))
    monkeypatch.setattr(cg, "lookup_price", AsyncMock(return_value={"applicable_price": None, "is_prescription": True, "compliance_note": "x"}))
    monkeypatch.setattr(cg, "generate_contract_docx", lambda data, path: None)  # 不写真文件
    out = await cg.generate_contract("C1", ["P1"], [10], output_dir=tmp_path)
    assert out["items_count"] == 0           # 处方药未进合同
    assert "阿莫西林胶囊" in out["rx_excluded"]  # 单列交人工
    assert out["total_amount"] == 0.0


# ── 4. management_advice 空 DB（total=0）→ 不 ZeroDivisionError（修崩溃 bug）──

@pytest.mark.asyncio
async def test_management_advice_empty_db_no_zerodiv(monkeypatch) -> None:
    import poc_pharma.agents.cockpit.capabilities.management_advice as mgmt

    class _ZeroConn:
        async def fetchval(self, *a, **k):
            return 0

    @asynccontextmanager
    async def _zero_conn(*a, **k):
        yield _ZeroConn()

    monkeypatch.setattr(mgmt, "get_connection", _zero_conn)
    out = await mgmt.generate_management_advice(anthropic_client=None)  # stub 路径，不调 LLM
    assert out["data_basis"]["vip_ratio"] == "暂无客户数据"  # 除零保护生效


# ── 5. reply_with_retry 硬上限：卡死 → 按 deadline 超时 → 兜底非空 ──

@pytest.mark.asyncio
async def test_deadline_caps_hang_returns_fallback() -> None:
    async def _hang() -> str:
        await asyncio.sleep(100)
        return "永远到不了"

    out = await reply_with_retry(_hang, None, attempts=1, deadline=0.05)
    assert out == _SAFE_FALLBACK  # 不无限等


# ── 6. 不存在数据：优雅 error，不崩不编造 ──

@pytest.mark.asyncio
async def test_lookup_customer_not_found_graceful(monkeypatch) -> None:
    import poc_pharma.agents.client.capabilities.lookup_customer as lc
    monkeypatch.setattr(lc, "fetch_customer_by_id", AsyncMock(return_value=None))
    out = await lc.lookup_customer_by_id("C99999")
    assert "error" in out and "C99999" in out["error"]


@pytest.mark.asyncio
async def test_query_product_not_found_graceful(monkeypatch) -> None:
    import poc_pharma.agents.sales.capabilities.product_query as pq
    monkeypatch.setattr(pq, "fetch_products_by_name", AsyncMock(return_value=[]))
    out = await pq.query_product("XYZ不存在的药")
    assert out["matched"] == 0 and out["products"] == [] and out["needs_clarification"] is False
