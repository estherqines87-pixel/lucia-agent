"""能力 4: 任务状态管理（内存版）

Phase 4
- 创建/查询/更新任务状态
- 业界 + 应该用 Redis
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

# 内存任务存储（PoC 简化版）
_task_store: dict[str, dict[str, Any]] = {}


async def create_task(
    task_type: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """创建任务"""
    timestamp = datetime.now()
    task_id = f"TASK-{task_type}-{timestamp.strftime('%Y%m%d%H%M%S')}"

    task = {
        "task_id": task_id,
        "task_type": task_type,
        "status": "pending",
        "payload": payload,
        "created_at": timestamp.isoformat(),
        "updated_at": timestamp.isoformat(),
        "result": None,
    }
    _task_store[task_id] = task
    return task


async def update_task(
    task_id: str,
    status: str,
    result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """更新任务状态"""
    if task_id not in _task_store:
        return {"error": f"任务 {task_id} 不存在"}

    _task_store[task_id]["status"] = status
    _task_store[task_id]["updated_at"] = datetime.now().isoformat()
    if result is not None:
        _task_store[task_id]["result"] = result

    return _task_store[task_id]


async def get_task(task_id: str) -> dict[str, Any]:
    """查询任务"""
    if task_id not in _task_store:
        return {"error": f"任务 {task_id} 不存在"}
    return _task_store[task_id]


async def list_tasks(
    status: str | None = None,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """列出任务"""
    tasks = list(_task_store.values())
    if status:
        tasks = [t for t in tasks if t["status"] == status]
    return tasks[-limit:]
