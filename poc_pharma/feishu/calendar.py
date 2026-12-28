"""飞书日历（从 mock 升级为真调 calendar/v4 API + mock 回退）。

定位：飞书只当套件——日历是"日程载体"，AI 判断（理解"明天拜访客户A"）用 Claude。
`create_event` 真调飞书日历 API 建日程，需企业在飞书后台开 `calendar:calendar` scope；
`mock_mode` 客户端 / 未配 scope / 任何失败 → 由调用方 best-effort 兜底（见 visit_board），
绝不阻断主流程（拜访台账才是确定可用的核心，日历是锦上添花）。

飞书组件 9/30（原 mock）， 真接。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from poc_pharma.feishu.client import FeishuClient


class FeishuCalendar:
    """飞书日历。"""

    def __init__(self, client: FeishuClient | None = None) -> None:
        self.client = client or FeishuClient()

    async def create_event(
        self,
        title: str,
        start_time: str,
        end_time: str,
        attendees: list[str] | None = None,
        location: str = "",
    ) -> dict[str, Any]:
        """创建飞书日历日程。

        Args:
            title: 日程标题
            start_time / end_time: unix 秒时间戳（字符串）
            attendees: 参与人 open_id 列表（加进来让日程出现在其个人日历）
            location: 地点

        Returns:
            {"event_id": ..., "title": ...}；失败抛异常（由调用方 best-effort 兜）。

        需飞书后台开 `calendar:calendar` scope。mock_mode 客户端直接返回假日程（测试/演示）。
        """
        if getattr(self.client, "mock_mode", False):
            return {"event_id": f"evt_mock_{title[:8]}", "title": title, "mock": True}

        from poc_pharma.feishu.client import FEISHU_BASE
        from poc_pharma.shared.http_client import get_client

        token = await self.client.get_tenant_access_token()
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

        # 1. 取主日历 calendar_id（POST primary）
        cal = (await get_client().post(
            f"{FEISHU_BASE}/calendar/v4/calendars/primary",
            headers=headers, json={}, timeout=15.0)).json()
        if cal.get("code") != 0:
            raise RuntimeError(f"获取主日历失败（日历权限未开通）: "
                               f"{cal.get('code')} {cal.get('msg')}")
        cals = cal.get("data", {}).get("calendars", [])
        calendar_id = cals[0]["calendar"]["calendar_id"] if cals else ""
        if not calendar_id:
            raise RuntimeError("未找到主日历（日历权限未开通）")

        # 2. 建日程
        body: dict[str, Any] = {
            "summary": title,
            "start_time": {"timestamp": str(start_time), "timezone": "Asia/Kuala_Lumpur"},
            "end_time": {"timestamp": str(end_time), "timezone": "Asia/Kuala_Lumpur"},
        }
        if location:
            body["location"] = {"name": location}
        ev = (await get_client().post(
            f"{FEISHU_BASE}/calendar/v4/calendars/{calendar_id}/events",
            headers=headers, json=body, timeout=15.0)).json()
        if ev.get("code") != 0:
            raise RuntimeError(f"日程创建失败: {ev.get('code')} {ev.get('msg')}")
        event_id = ev["data"]["event"]["event_id"]

        # 3. 把发起员工加为参与人（让日程出现在他个人日历）；失败不影响日程本身
        if attendees:
            try:
                await get_client().post(
                    f"{FEISHU_BASE}/calendar/v4/calendars/{calendar_id}/events/{event_id}"
                    f"/attendees?user_id_type=open_id",
                    headers=headers,
                    json={"attendees": [{"type": "user", "user_id": a} for a in attendees]},
                    timeout=15.0)
            except Exception as exc:  # noqa: BLE001
                print(f"[calendar] 添加参与人失败(忽略，日程已建): {exc!r}")

        return {"event_id": event_id, "title": title, "calendar_id": calendar_id}

    async def list_events(
        self,
        start: str | None = None,
        end: str | None = None,
    ) -> list[dict[str, Any]]:
        """列出事件（仍为 mock，暂未接入 Agent；保留接口）。"""
        now = datetime.now()
        return [
            {
                "event_id": "evt_001",
                "title": "客户拜访 - 示例客户",
                "start_time": (now + timedelta(days=1)).isoformat(),
            },
            {
                "event_id": "evt_002",
                "title": "月度经营会议",
                "start_time": (now + timedelta(days=7)).isoformat(),
            },
        ]
