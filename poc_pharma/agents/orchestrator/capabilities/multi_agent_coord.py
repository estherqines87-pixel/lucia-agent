"""能力 2: 多 Agent 协同（4 种模式）

Phase 4
- 单 Agent / 顺序 / 并行 / 条件分支
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any


async def coord_single(
    task_func: Callable[..., Awaitable[Any]],
    *args: Any,
    **kwargs: Any,
) -> dict[str, Any]:
    """模式 1: 单 Agent 任务"""
    result = await task_func(*args, **kwargs)
    return {
        "mode": "single",
        "result": result,
    }


async def coord_sequential(
    tasks: list[tuple[Callable[..., Awaitable[Any]], tuple[Any, ...], dict[str, Any]]],
) -> dict[str, Any]:
    """模式 2: 顺序协同（A → B → C，B 用 A 结果）

    tasks: [(func, args, kwargs), ...]
    """
    results = []
    previous_result = None

    for i, (func, args, kwargs) in enumerate(tasks):
        if previous_result is not None and "use_previous" in kwargs:
            kwargs = {**kwargs}
            kwargs.pop("use_previous", None)
            result = await func(*args, previous_result=previous_result, **kwargs)
        else:
            result = await func(*args, **kwargs)
        results.append(result)
        previous_result = result

    return {
        "mode": "sequential",
        "results": results,
        "steps": len(tasks),
    }


async def coord_parallel(
    tasks: list[Awaitable[Any]],
) -> dict[str, Any]:
    """模式 3: 并行协同（同时执行多个 task）"""
    results = await asyncio.gather(*tasks)
    return {
        "mode": "parallel",
        "results": list(results),
        "count": len(results),
    }


async def coord_conditional(
    condition: bool,
    if_task: Awaitable[Any],
    else_task: Awaitable[Any],
) -> dict[str, Any]:
    """模式 4: 条件分支"""
    if condition:
        result = await if_task
        chosen = "if"
    else:
        result = await else_task
        chosen = "else"

    return {
        "mode": "conditional",
        "chosen": chosen,
        "result": result,
    }
