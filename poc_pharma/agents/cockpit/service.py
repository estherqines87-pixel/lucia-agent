"""经营驾驶舱 - Atlas - 独立微服务入口

Phase 1 沙箱隔离 + Phase 2 互聊 + Phase 3 自主工作。
- 容器: poc_pharma_cockpit
- 端口: 8103 (外) / 8000 (内)
"""

from __future__ import annotations

from poc_pharma.agents.cockpit.agent import PharmaCockpitAgent
from poc_pharma.agents.cockpit.scheduled_jobs import register_cockpit_jobs
from poc_pharma.shared.llm_client import AsyncAnthropic
from poc_pharma.shared.service_base import create_agent_service


def _create_cockpit_agent(client: AsyncAnthropic) -> PharmaCockpitAgent:
    """PharmaCockpitAgent 工厂"""
    return PharmaCockpitAgent(anthropic_client=client)


app = create_agent_service(
    agent_name="cockpit",
    agent_factory=_create_cockpit_agent,
    port=8103,
    jobs_registrar=register_cockpit_jobs,
)
