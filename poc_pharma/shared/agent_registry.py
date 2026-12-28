"""进程内 Agent 实例注册表。

为什么：scheduled_jobs 的注册函数签名是 (scheduler, bus)，拿不到 service_base 里
创建的 Agent 实例；晨会互聊等定时任务需要直接调用 agent.ask()（Nova 容器里持有
全部 3 个 worker）。改签名会动 4 个注册方，这里用最小的模块级注册表解耦。

每个容器单 Agent 单实例，进程内 dict 即可；测试可直接 set_agent 注入 mock。
"""

from __future__ import annotations

from typing import Any

_agents: dict[str, Any] = {}


def set_agent(name: str, agent: Any) -> None:
    _agents[name] = agent


def get_agent(name: str) -> Any | None:
    return _agents.get(name)
