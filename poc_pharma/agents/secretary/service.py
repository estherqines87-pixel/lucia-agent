"""小秘（秘书）- 独立微服务入口。

- 容器: poc_pharma_secretary
- 端口: 8105 (外) / 8000 (内)
- 老板私人秘书：转达飞书团队 + 拉团队推送。多入口（飞书@/agent发/WorkBuddy 经 /ask）。
"""
from __future__ import annotations

from poc_pharma.agents.secretary.agent import PharmaSecretaryAgent
from poc_pharma.shared.llm_client import AsyncAnthropic
from poc_pharma.shared.service_base import create_agent_service


def _create_secretary_agent(client: AsyncAnthropic) -> PharmaSecretaryAgent:
    return PharmaSecretaryAgent(anthropic_client=client)


app = create_agent_service(
    agent_name="secretary",
    agent_factory=_create_secretary_agent,
    port=8105,
)
