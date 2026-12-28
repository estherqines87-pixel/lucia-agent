"""飞书 OKR - Mock

飞书组件 13/30
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from poc_pharma.feishu.client import FeishuClient


class FeishuOKR:
    """飞书 OKR"""

    def __init__(self, client: FeishuClient | None = None) -> None:
        self.client = client or FeishuClient()

    async def create_okr(
        self,
        user_id: str,
        period: str,
        objective: str,
        key_results: list[str],
    ) -> dict[str, Any]:
        """创建 OKR"""
        okr_id = f"okr_{datetime.now().strftime('%Y%m%d%H%M%S')}"
        return {
            "okr_id": okr_id,
            "user_id": user_id,
            "period": period,
            "objective": objective,
            "key_results": [
                {"kr_id": f"kr_{i}", "text": kr, "progress": 0}
                for i, kr in enumerate(key_results)
            ],
            "created_at": datetime.now().isoformat(),
        }

    async def update_kr_progress(
        self,
        okr_id: str,
        kr_id: str,
        progress: int,
    ) -> dict[str, Any]:
        """更新 KR 进度"""
        return {
            "okr_id": okr_id,
            "kr_id": kr_id,
            "progress": progress,
            "updated_at": datetime.now().isoformat(),
        }

    async def list_okrs(self, user_id: str, period: str | None = None) -> list[dict[str, Any]]:
        """列出 OKR"""
        return [
            {
                "okr_id": "okr_q2_001",
                "user_id": user_id,
                "period": "2026Q2",
                "objective": "拓展 100 家新客户",
                "progress": 35,
            },
        ]
