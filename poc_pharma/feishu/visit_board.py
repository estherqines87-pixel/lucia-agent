"""客户拜访台账：员工行程/客户拜访 → 飞书多维表格台账 + best-effort 飞书日历日程。

愿景：飞书生态当套件——日历/日程和多维表格实时挂钩，员工行程、客户拜访都落台账可查；AI 判断（理解"明天下午拜访客户A"）
用 Claude，飞书只当"存表格 + 记日程"的载体。

设计（参考 project_board，但拜访是逐次发生的事件 → append 而非按名 upsert）：
1. 与销售业务台账同 base，自动建表"客户拜访台账"（幂等，进程内缓存 table_id）。
2. 对接人=发起人 open_id（复用 operator_context，人员字段，渲染成员头像）。
3. best-effort 建飞书日历日程：真成功才记 event_id 并在回复里说"已同步日历"；
   失败/无 calendar scope/mock → 静默只 log，**绝不阻断台账写入**（台账是确定可用的核心）。

价格红线正交：本台账只存客户/时间/地点/事由，**绝不写药品价格**（价格根本不经过这条链路）。
"""

from __future__ import annotations

import os
from typing import Any

from poc_pharma.feishu import workspace as _ws
from poc_pharma.feishu.bitable_values import ms_timestamp, now_ms


# 台账 token/URL 每次现读（env→Redis），绝不 import 时固化（同 project_board 修复）。
def _app_token() -> str:
    return _ws.ledger_app_token()


def _board_url() -> str:
    return _ws.ledger_base_url()


def _board_link() -> str:
    u = _board_url()
    return f"[客户拜访台账]({u})" if u else "客户拜访台账（链接暂不可用，请先在后台完成飞书接入）"


_TABLE_NAME = "客户拜访台账"
# 字段类型化：拜访时间/登记时间=日期、对接人=人员(type 11)、状态=单选
_FIELDS = [
    {"field_name": "客户", "type": 1},
    {"field_name": "拜访时间", "type": 5},
    {"field_name": "地点", "type": 1},
    {"field_name": "事由", "type": 1},
    {"field_name": "对接人", "type": 11},
    {"field_name": "状态", "type": 3, "property": {"options": [
        {"name": "待拜访", "color": 0}, {"name": "已完成", "color": 1}, {"name": "已取消", "color": 2},
    ]}},
    {"field_name": "登记时间", "type": 5},
]
STATUSES = ("待拜访", "已完成", "已取消")

_table_id_box: dict[str, str] = {}


def _client() -> Any:
    from poc_pharma.feishu.client import FeishuClient

    return FeishuClient(app_id=os.getenv("FEISHU_APP_ID"),
                        app_secret=os.getenv("FEISHU_APP_SECRET"), mock_mode=False)


def _calendar_client() -> Any:
    """日历用开了 `calendar:calendar` scope 的 app（Iris=FEISHU_CLIENT_APP_ID）。

    台账写入用主 app（有 bitable 权限），但日历 scope 单独开在某个 app 上——可用
    FEISHU_CALENDAR_APP_ID 显式指定，否则回落 Iris(FEISHU_CLIENT_APP_ID)，再回落主 app。
    """
    from poc_pharma.feishu.client import FeishuClient

    app_id = (os.getenv("FEISHU_CALENDAR_APP_ID") or os.getenv("FEISHU_CLIENT_APP_ID")
              or os.getenv("FEISHU_APP_ID"))
    secret = (os.getenv("FEISHU_CALENDAR_APP_SECRET") or os.getenv("FEISHU_CLIENT_APP_SECRET")
              or os.getenv("FEISHU_APP_SECRET"))
    return FeishuClient(app_id=app_id, app_secret=secret, mock_mode=False)


async def _ensure_table(fc: Any) -> str:
    """同名表存在→复用；不存在→建（幂等，进程内缓存 table_id）。"""
    if "tid" in _table_id_box:
        return _table_id_box["tid"]
    from poc_pharma.feishu.client import FEISHU_BASE
    from poc_pharma.shared.http_client import get_client

    token = await fc.get_tenant_access_token()
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    resp = await get_client().get(
        f"{FEISHU_BASE}/bitable/v1/apps/{_app_token()}/tables?page_size=100",
        headers=headers, timeout=15.0)
    for t in resp.json().get("data", {}).get("items", []):
        if t.get("name") == _TABLE_NAME:
            _table_id_box["tid"] = t["table_id"]
            return t["table_id"]
    resp = await get_client().post(
        f"{FEISHU_BASE}/bitable/v1/apps/{_app_token()}/tables",
        headers=headers, json={"table": {"name": _TABLE_NAME, "fields": _FIELDS}}, timeout=15.0)
    tid = resp.json()["data"]["table_id"]
    _table_id_box["tid"] = tid
    print(f"[visit_board] 已自动创建台账表 {_TABLE_NAME} → {tid}")
    return tid


async def _best_effort_calendar(title: str, start_ms: int, location: str) -> str | None:
    """best-effort 建飞书日历日程；无 scope/失败/mock → 返回 None（只 log，不阻断台账）。"""
    try:
        from poc_pharma.feishu.calendar import FeishuCalendar
        from poc_pharma.shared.operator_context import operator_open_id_for

        start_s = start_ms // 1000
        cal = _calendar_client()
        op = operator_open_id_for(getattr(cal, "app_id", ""))   # 日程用的是日历应用的令牌：open_id 要属于它
        attendees = [op] if op.startswith("ou_") else None
        ev = await FeishuCalendar(cal).create_event(
            title=title, start_time=str(start_s), end_time=str(start_s + 3600),
            attendees=attendees, location=location)
        return ev.get("event_id") if not ev.get("mock") else None
    except Exception as exc:  # noqa: BLE001
        print(f"[visit_board] 日历日程创建失败(忽略，台账已写): {exc!r}")
        return None


async def add_visit(
    customer: str,
    visit_time: str = "",
    location: str = "",
    purpose: str = "",
    with_calendar: bool = True,
) -> dict[str, Any]:
    """登记一次客户拜访（append 一条）+ best-effort 同步飞书日历。

    Args:
        customer: 客户名（必填）
        visit_time: 拜访时间（"YYYY-MM-DD HH:MM" 优先；解析不出→台账留空、不建日历）
        location: 地点（可选）
        purpose: 拜访事由（可选）
        with_calendar: 是否尝试同步飞书日历（默认 True）
    """
    customer = (customer or "").strip()
    if not customer:
        return {"error": "客户名不能为空"}
    if not _ws.ledger_write_allowed():
        # 中央多租户·托管企业：拜访台账与日历都在中央自家飞书 → 两样都不写，如实说
        when = (visit_time or "").strip() or "（时间待定）"
        return {"reply": (f"本企业没有接入飞书台账，这次拜访（「{customer}」· {when}）没有登记进客户拜访台账，"
                          "也没有同步飞书日历；回复里不要说已登记。"),
                "customer": customer, "visit_time": when, "calendar_event": None, "board_url": "",
                "recorded": False, "ledger_skipped": True}

    from poc_pharma.shared.operator_context import operator_field_value

    fc = _client()
    tid = await _ensure_table(fc)
    visit_ms = ms_timestamp(visit_time)

    record: dict[str, Any] = {
        "客户": customer,
        "地点": str(location or "").strip(),
        "事由": str(purpose or "").strip(),
        "状态": "待拜访",
        "登记时间": now_ms(),
    }
    if visit_ms is not None:
        record["拜访时间"] = visit_ms
    op_field = operator_field_value()
    if op_field is not None:  # 真实飞书发起人 → 写人员字段；定时/异常 → 留空
        record["对接人"] = op_field

    await fc.write_bitable_records(_app_token(), tid, [record])

    event_id = None
    if with_calendar and visit_ms is not None:
        event_id = await _best_effort_calendar(f"客户拜访 - {customer}", visit_ms, location)

    when = (visit_time or "").strip() or "（时间待定）"
    reply = (f"✅ 已登记拜访：「{customer}」· {when}"
             + (f" · {location}" if location else "")
             + (f" · {purpose}" if purpose else "")
             + ("\n📅 已同步到你的飞书日历" if event_id else "")
             + f"\n📊 详情见飞书{_board_link()}")
    return {"reply": reply, "customer": customer, "visit_time": when,
            "calendar_event": event_id, "board_url": _board_url()}
