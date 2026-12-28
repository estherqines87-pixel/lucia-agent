"""飞书视频会议 - Mock

飞书组件 11/30
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from poc_pharma.feishu.client import FeishuClient


class FeishuVC:
    """飞书视频会议"""

    def __init__(self, client: FeishuClient | None = None) -> None:
        self.client = client or FeishuClient()

    async def create_meeting(
        self,
        topic: str,
        start_time: str,
        duration_minutes: int = 60,
        attendees: list[str] | None = None,
    ) -> dict[str, Any]:
        """创建视频会议"""
        meeting_id = f"vc_{datetime.now().strftime('%Y%m%d%H%M%S')}"
        return {
            "meeting_id": meeting_id,
            "topic": topic,
            "start_time": start_time,
            "duration": duration_minutes,
            "join_url": f"https://feishu.cn/vc/j/{meeting_id}",
            "attendees_count": len(attendees) if attendees else 0,
        }

    async def end_meeting(self, meeting_id: str) -> dict[str, Any]:
        """结束会议"""
        return {"meeting_id": meeting_id, "status": "ended"}

    async def get_meeting_recording(self, meeting_id: str) -> dict[str, Any]:
        """获取会议录制"""
        return {
            "meeting_id": meeting_id,
            "recording_url": f"https://feishu.cn/vc/recording/{meeting_id}",
            "duration": 60,
            "transcript_available": True,
        }
