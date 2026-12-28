"""飞书任务 - Mock

飞书组件 12/30
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from poc_pharma.feishu.client import FeishuClient

# Mock 任务存储
_task_store: dict[str, dict[str, Any]] = {}


class FeishuTask:
    """飞书任务"""

    def __init__(self, client: FeishuClient | None = None) -> None:
        self.client = client or FeishuClient()

    async def create_task(
        self,
        title: str,
        assignee_id: str,
        due_date: str | None = None,
        description: str = "",
    ) -> dict[str, Any]:
        """创建任务"""
        task_guid = f"task_{datetime.now().strftime('%Y%m%d%H%M%S')}"
        task = {
            "task_guid": task_guid,
            "title": title,
            "assignee_id": assignee_id,
            "due_date": due_date or (datetime.now() + timedelta(days=7)).strftime("%Y-%m-%d"),
            "description": description,
            "status": "pending",
            "created_at": datetime.now().isoformat(),
        }
        _task_store[task_guid] = task
        return task

    async def complete_task(self, task_guid: str) -> dict[str, Any]:
        """完成任务"""
        if task_guid not in _task_store:
            return {"error": "任务不存在"}
        _task_store[task_guid]["status"] = "completed"
        return _task_store[task_guid]

    async def list_tasks(self, assignee_id: str | None = None) -> list[dict[str, Any]]:
        """列出任务"""
        tasks = list(_task_store.values())
        if assignee_id:
            tasks = [t for t in tasks if t["assignee_id"] == assignee_id]
        return tasks
