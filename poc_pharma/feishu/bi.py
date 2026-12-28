"""飞书 BI - Mock

飞书组件 14/30
业界对照: Tableau / Power BI
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from poc_pharma.feishu.client import FeishuClient


class FeishuBI:
    """飞书 BI（商业智能）"""

    def __init__(self, client: FeishuClient | None = None) -> None:
        self.client = client or FeishuClient()

    async def create_dashboard(
        self,
        name: str,
        data_source: str,
        charts: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """创建仪表盘"""
        dashboard_id = f"bi_{datetime.now().strftime('%Y%m%d%H%M%S')}"
        return {
            "dashboard_id": dashboard_id,
            "name": name,
            "data_source": data_source,
            "charts_count": len(charts),
            "url": f"https://feishu.cn/bi/{dashboard_id}",
        }

    async def query_data(
        self,
        data_source: str,
        sql: str,
    ) -> dict[str, Any]:
        """查询 BI 数据"""
        return {
            "rows": [
                {"客户类型": "A 类", "数量": 50, "VIP率": "15%"},
                {"客户类型": "B 类", "数量": 100, "VIP率": "10%"},
                {"客户类型": "C 类", "数量": 50, "VIP率": "5%"},
            ],
            "count": 3,
        }

    async def list_dashboards(self) -> list[dict[str, Any]]:
        """列出仪表盘"""
        return [
            {"dashboard_id": "bi_sales", "name": "销售概览"},
            {"dashboard_id": "bi_customer", "name": "客户分析"},
            {"dashboard_id": "bi_inventory", "name": "库存分析"},
        ]
