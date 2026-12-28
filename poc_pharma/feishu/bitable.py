"""飞书多维表格 - Mock

飞书组件 8/30
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from poc_pharma.feishu.client import FeishuClient


class FeishuBitable:
    """飞书多维表格（业务数据存储）"""

    def __init__(self, client: FeishuClient | None = None) -> None:
        self.client = client or FeishuClient()

    async def create_app(self, name: str) -> dict[str, Any]:
        """创建多维表格应用"""
        app_token = f"bascn_{datetime.now().strftime('%Y%m%d%H%M%S')}"
        return {
            "app_token": app_token,
            "name": name,
            "url": f"https://feishu.cn/base/{app_token}",
        }

    async def create_table(
        self,
        app_token: str,
        table_name: str,
        fields: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """创建数据表"""
        table_id = f"tbl_{datetime.now().strftime('%Y%m%d%H%M%S')}"
        return {
            "app_token": app_token,
            "table_id": table_id,
            "table_name": table_name,
            "fields_count": len(fields),
        }

    async def add_record(
        self,
        app_token: str,
        table_id: str,
        fields: dict[str, Any],
    ) -> dict[str, Any]:
        """添加记录"""
        record_id = f"rec_{datetime.now().strftime('%Y%m%d%H%M%S')}"
        return {
            "record_id": record_id,
            "fields": fields,
            "created_at": datetime.now().isoformat(),
        }

    async def query_records(
        self,
        app_token: str,
        table_id: str,
        filter_str: str | None = None,
    ) -> list[dict[str, Any]]:
        """查询记录"""
        return [
            {"record_id": "rec_001", "fields": {"客户": "示例客户A", "金额": 16020}},
            {"record_id": "rec_002", "fields": {"客户": "示例客户B", "金额": 8500}},
        ]
