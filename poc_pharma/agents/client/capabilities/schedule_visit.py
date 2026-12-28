"""能力：安排/登记客户拜访 → 飞书「客户拜访台账」+ best-effort 飞书日历日程。

薄封装 feishu/visit_board.add_visit（建表/写台账/同步日历的逻辑都在 visit_board）。
对接人自动取发起人 open_id（operator_context）；价格红线正交：拜访台账不经过任何价格链路。
"""
from __future__ import annotations

from typing import Any

from poc_pharma.feishu.visit_board import add_visit


async def schedule_customer_visit(
    customer: str,
    visit_time: str = "",
    location: str = "",
    purpose: str = "",
) -> dict[str, Any]:
    """把一次客户拜访登记到飞书台账并尝试同步发起人日历。"""
    out = await add_visit(
        customer=customer, visit_time=visit_time, location=location, purpose=purpose)
    # 时间戳：拜访登记成功也算一次联系 → 刷 customers.last_contact_at（fail-soft·失败不改回执）。
    if isinstance(out, dict) and "error" not in out:
        from poc_pharma.shared import customer_touch
        out["last_contact_updated"] = bool(
            await customer_touch.touch_contact(customer_name=str(customer or "")))
    return out
