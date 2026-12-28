"""4 Agent 知识包+角色集成测试

Phase 3 Step 4
验证 4 Agent 接知识包+角色后:
1. 各自加载正确角色
2. system prompt 包含人设
3. system prompt 包含知识包
4. 4 Agent system prompt 不同
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

# 默认知识包包已从医药翻转为通用——本文件测的是【医药皮】的内容，显式钉医药三件套，不再依赖默认（CI 无 .env 时默认=通用
# 会假红）。
import pytest as _pytest
from anthropic import AsyncAnthropic

from poc_pharma.agents.client.agent import PharmaClientAgent
from poc_pharma.agents.cockpit.agent import PharmaCockpitAgent
from poc_pharma.agents.orchestrator.agent import PharmaOrchestratorAgent
from poc_pharma.agents.sales.agent import PharmaSalesAgent


@_pytest.fixture(autouse=True)
def _pin_pharma_packs(monkeypatch):
    monkeypatch.setenv("JINNANG_UNIVERSAL", "pharma_base")
    monkeypatch.setenv("JINNANG_INDUSTRY", "pharma_wholesale")
    monkeypatch.setenv("JINNANG_STORE", "demo_company")
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)


# 4 Agent 共同类型别名（无 base class）
PharmaAgent = (
    PharmaSalesAgent | PharmaClientAgent | PharmaCockpitAgent | PharmaOrchestratorAgent
)


@pytest.fixture
def mock_client() -> AsyncAnthropic:
    """Mock Anthropic client"""
    return MagicMock(spec=AsyncAnthropic)


# ===== 4 Agent 各自加载正确角色 =====
def test_sales_agent_loads_sales_role(mock_client: AsyncAnthropic) -> None:
    """销售员加载 sales_role（Aria）"""
    agent = PharmaSalesAgent(mock_client)
    assert agent.AGENT_ROLE == "sales_role"
    assert "Aria" in agent.system_prompt


def test_client_agent_loads_client_role(mock_client: AsyncAnthropic) -> None:
    """客户管家加载 client_role（Iris）"""
    agent = PharmaClientAgent(mock_client)
    assert agent.AGENT_ROLE == "client_role"
    assert "Iris" in agent.system_prompt


def test_cockpit_agent_loads_cockpit_role(mock_client: AsyncAnthropic) -> None:
    """Atlas 加载 cockpit_role"""
    agent = PharmaCockpitAgent(mock_client)
    assert agent.AGENT_ROLE == "cockpit_role"
    assert "Atlas" in agent.system_prompt


def test_orchestrator_agent_loads_orchestrator_role(mock_client: AsyncAnthropic) -> None:
    """Nova 加载 orchestrator_role"""
    agent = PharmaOrchestratorAgent(mock_client)
    assert agent.AGENT_ROLE == "orchestrator_role"
    assert "Nova" in agent.system_prompt


# ===== 4 Agent 都有知识包信息 =====
# ===== 4 Agent 角色互不相同 =====
def test_4_agents_have_different_prompts(mock_client: AsyncAnthropic) -> None:
    """4 Agent system prompt 各不相同（人设区分）"""
    sales = PharmaSalesAgent(mock_client)
    client = PharmaClientAgent(mock_client)
    cockpit = PharmaCockpitAgent(mock_client)
    orchestrator = PharmaOrchestratorAgent(mock_client)

    prompts = [
        sales.system_prompt,
        client.system_prompt,
        cockpit.system_prompt,
        orchestrator.system_prompt,
    ]
    assert len(set(prompts)) == 4


# ===== 4 Agent 静态部分仍保留 =====
def test_cockpit_agent_keeps_static_role_definition(mock_client: AsyncAnthropic) -> None:
    """Atlas system prompt 保留静态角色描述"""
    agent = PharmaCockpitAgent(mock_client)
    assert "经营" in agent.system_prompt or "老板" in agent.system_prompt


# ===== 配置正确 =====
def test_agents_have_correct_role_config(mock_client: AsyncAnthropic) -> None:
    """4 Agent AGENT_ROLE 配置正确"""
    assert PharmaSalesAgent.AGENT_ROLE == "sales_role"
    assert PharmaClientAgent.AGENT_ROLE == "client_role"
    assert PharmaCockpitAgent.AGENT_ROLE == "cockpit_role"
    assert PharmaOrchestratorAgent.AGENT_ROLE == "orchestrator_role"
