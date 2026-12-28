"""客户管家 - Iris - 独立微服务入口

Phase 1 沙箱隔离 + Phase 2 互聊 + Phase 3 自主工作。
- 容器: poc_pharma_client
- 端口: 8102 (外) / 8000 (内)
"""

from __future__ import annotations

from poc_pharma.agents.client.agent import PharmaClientAgent
from poc_pharma.agents.client.scheduled_jobs import register_client_jobs
from poc_pharma.shared.llm_client import AsyncAnthropic
from poc_pharma.shared.service_base import create_agent_service


def _create_client_agent(client: AsyncAnthropic) -> PharmaClientAgent:
    """PharmaClientAgent 工厂"""
    return PharmaClientAgent(anthropic_client=client)


app = create_agent_service(
    agent_name="client",
    agent_factory=_create_client_agent,
    port=8102,
    jobs_registrar=register_client_jobs,
)
