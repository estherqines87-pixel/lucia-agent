"""中控调度 - Nova - 独立微服务入口

Phase 1 沙箱隔离 + Phase 2 互聊 + Phase 3 自主工作。
- 容器: poc_pharma_orchestrator
- 端口: 8104 (外) / 8000 (内)
"""

from __future__ import annotations

from poc_pharma.agents.orchestrator.agent import PharmaOrchestratorAgent
from poc_pharma.agents.orchestrator.scheduled_jobs import register_orchestrator_jobs
from poc_pharma.shared.llm_client import AsyncAnthropic
from poc_pharma.shared.service_base import create_agent_service


def _create_orchestrator_agent(client: AsyncAnthropic) -> PharmaOrchestratorAgent:
    """PharmaOrchestratorAgent 工厂"""
    return PharmaOrchestratorAgent(anthropic_client=client)


app = create_agent_service(
    agent_name="orchestrator",
    agent_factory=_create_orchestrator_agent,
    port=8104,
    jobs_registrar=register_orchestrator_jobs,
)
