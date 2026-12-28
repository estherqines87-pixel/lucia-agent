"""飞书群管理 - Mock

飞书组件 5/30
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from poc_pharma.feishu.client import FeishuClient


class FeishuChats:
    """飞书群组管理"""

    def __init__(self, client: FeishuClient | None = None) -> None:
        self.client = client or FeishuClient()

    async def create_chat(
        self,
        name: str,
        members: list[str],
        chat_type: str = "private",
    ) -> dict[str, Any]:
        """创建群组"""
        chat_id = f"oc_chat_{datetime.now().strftime('%Y%m%d%H%M%S')}"
        await self.client.call_api("POST", "/open-apis/im/v1/chats", {"name": name})
        return {
            "chat_id": chat_id,
            "name": name,
            "chat_type": chat_type,
            "members_count": len(members),
            "created_at": datetime.now().isoformat(),
        }

    async def add_members(self, chat_id: str, user_ids: list[str]) -> dict[str, Any]:
        """添加群成员"""
        await self.client.call_api("POST", f"/open-apis/im/v1/chats/{chat_id}/members", {"id_list": user_ids})
        return {"chat_id": chat_id, "added": len(user_ids)}

    async def list_chats(self) -> list[dict[str, Any]]:
        """列出群组"""
        return [
            {"chat_id": "oc_sales_chat", "name": "销售部"},
            {"chat_id": "oc_mgr_chat", "name": "管理层"},
            {"chat_id": "oc_customer_chat", "name": "客户群"},
        ]
