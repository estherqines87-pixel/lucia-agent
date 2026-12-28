"""销售助理 - Aria - 独立微服务入口

Phase 1 沙箱隔离 + Phase 2 互聊 + Phase 3 自主工作。
- 容器: poc_pharma_sales
- 端口: 8101 (外) / 8000 (内)
"""

from __future__ import annotations

from poc_pharma.agents.sales.agent import PharmaSalesAgent
from poc_pharma.agents.sales.scheduled_jobs import register_sales_jobs
from poc_pharma.shared.llm_client import AsyncAnthropic
from poc_pharma.shared.service_base import create_agent_service


def _create_sales_agent(client: AsyncAnthropic) -> PharmaSalesAgent:
    """PharmaSalesAgent 工厂"""
    return PharmaSalesAgent(anthropic_client=client)


app = create_agent_service(
    agent_name="sales",
    agent_factory=_create_sales_agent,
    port=8101,
    jobs_registrar=register_sales_jobs,
)
