"""能力: 通过客户ID查客户基础信息（用于 record_follow_up_action 之前的客户名解析）。"""
from __future__ import annotations

from typing import Any

from poc_pharma.db.db_client import fetch_customer_by_id


async def lookup_customer_by_id(customer_id: str) -> dict[str, Any]:
    """通过客户ID查客户基础信息。

    Args:
        customer_id: 客户ID，如 C00143

    Returns:
        客户基础信息 dict，含 customer_name / contact_person / contact_phone 等
        如果客户不存在，返回 {"error": "客户XX不存在"}
    """
    customer = await fetch_customer_by_id(customer_id)
    if not customer:
        return {"error": f"客户 {customer_id} 不存在"}
    # 时间戳：带一行人话「最近联系：（8 天前）」/「从未记录联系」（老库没这列→.get 为 None=从未）。
    from poc_pharma.shared.customer_touch import contact_line
    return {
        "customer_id": customer_id,
        "customer_name": customer.get("customer_name", ""),
        "contact_person": customer.get("contact_person", ""),
        "contact_phone": customer.get("contact_phone", ""),
        "customer_type": customer.get("customer_type", ""),
        "customer_level": customer.get("customer_level", ""),
        "last_contact": contact_line(customer.get("last_contact_at")),
    }
