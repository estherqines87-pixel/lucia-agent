"""飞书飞行社 - Mock

飞书组件 16/30
飞书内部的社区/论坛（员工交流 + 公司动态）
业界对照: Workplace by Meta / Slack 频道
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from poc_pharma.feishu.client import FeishuClient


class FeishuFeixingCommunity:
    """飞书飞行社（企业社区）"""

    def __init__(self, client: FeishuClient | None = None) -> None:
        self.client = client or FeishuClient()

    async def post(
        self,
        topic_id: str,
        title: str,
        content: str,
        author_id: str,
    ) -> dict[str, Any]:
        """发布动态/帖子"""
        post_id = f"post_{datetime.now().strftime('%Y%m%d%H%M%S')}"
        return {
            "post_id": post_id,
            "topic_id": topic_id,
            "title": title,
            "author_id": author_id,
            "content_preview": content[:100],
            "posted_at": datetime.now().isoformat(),
            "likes": 0,
            "comments": 0,
        }

    async def list_topics(self) -> list[dict[str, Any]]:
        """列出话题（频道）"""
        return [
            {"topic_id": "topic_announce", "name": "公司公告", "posts_count": 23},
            {"topic_id": "topic_sales", "name": "销售经验分享", "posts_count": 156},
            {"topic_id": "topic_customer", "name": "客户成功案例", "posts_count": 45},
            {"topic_id": "topic_tech", "name": "技术分享", "posts_count": 78},
        ]

    async def list_posts(
        self,
        topic_id: str,
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """列出帖子"""
        return [
            {
                "post_id": "post_001",
                "title": "本月 VIP 客户突破 17 家！",
                "author": "Iris",
                "likes": 23,
                "comments": 8,
            },
            {
                "post_id": "post_002",
                "title": "Q2 销售目标解读",
                "author": "Atlas",
                "likes": 45,
                "comments": 12,
            },
        ]

    async def like(self, post_id: str, user_id: str) -> dict[str, Any]:
        """点赞"""
        return {"post_id": post_id, "user_id": user_id, "action": "liked"}
