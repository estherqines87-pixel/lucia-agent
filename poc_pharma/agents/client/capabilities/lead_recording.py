"""能力 1: 客户跟进/线索记录（写飞书「客户跟进台账」）

原实现只构造 dict 返回（status: recorded）但什么都不落盘——用户以为记了，数据在返回值消亡后零痕迹（比写失败更糟，每次都
"成功地"丢）。现接入现成的 record_follow_up_to_bitable 真持久化；写失败如实返回 status: record_failed，绝不谎报成功。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from poc_pharma.db.db_client import fetch_customer_by_id
from poc_pharma.feishu.ledger_links import ledger_link

# 接触方式 → 跟进台账「跟进类型」单选值（写未知值会在飞书侧自动新建选项，统一成中文）
_CONTACT_TYPE_CN = {
    "phone": "电话",
    "visit": "拜访",
    "wechat": "微信",
    "email": "邮件",
}


async def record_lead(
    customer_id: str,
    contact_type: str,
    notes: str,
    contact_person: str = "Iris",
) -> dict[str, Any]:
    """记录客户跟进/线索 → 飞书「客户跟进台账」（真落盘）。

    Args:
        customer_id: 客户 ID
        contact_type: 接触方式（phone/visit/wechat/email 或中文）
        notes: 跟进备注
        contact_person: 跟进人（默认 Iris）

    Returns:
        {
            "lead_id": str,
            "recorded_at": str,
            "customer_name": str,
            "status": "recorded" | "record_failed" | "ledger_skipped"（托管企业·台账不在本企业）,
        }
    """
    customer = await fetch_customer_by_id(customer_id)
    if not customer:
        return {"error": f"客户 {customer_id} 不存在"}

    timestamp = datetime.now()
    lead_id = f"LEAD-{customer_id}-{timestamp.strftime('%Y%m%d%H%M%S')}"

    # 真持久化：复用客户跟进台账写入器（失败如实上报，让 LLM 告知用户人工补录）
    status = "recorded"
    skipped_note = ""
    try:
        from poc_pharma.agents.client.capabilities.follow_up_to_bitable import (
            record_follow_up_to_bitable,
        )
        out = await record_follow_up_to_bitable(
            customer_name=str(customer["customer_name"]),
            follow_up_type=_CONTACT_TYPE_CN.get(contact_type, str(contact_type)),
            action=f"线索记录（{contact_person}）",
            result=str(notes),
        )
        # 中央多租户·托管企业：台账在中央自家飞书 → 写入器跳过了，如实说没进台账
        if isinstance(out, dict) and out.get("ledger_skipped"):
            status = "ledger_skipped"
            skipped_note = str(out.get("note") or "")
    except Exception as exc:  # noqa: BLE001 - 台账写失败不该崩聊天链路，但必须如实报
        print(f"[线索记录] 台账写入失败，需人工补录 | {lead_id}: {exc!r}")
        status = "record_failed"

    return {
        "lead_id": lead_id,
        "customer_id": customer_id,
        "customer_name": customer["customer_name"],
        "contact_type": contact_type,
        "notes": notes,
        "contact_person": contact_person,
        "recorded_at": timestamp.isoformat(),
        "status": status,
        **(
            {"warning": "台账写入失败，本条线索未持久化，请提醒用户稍后重试或人工补录"}
            if status == "record_failed"
            else {"note": skipped_note} if status == "ledger_skipped"
            else {"ledger_link": ledger_link("客户跟进台账")}
        ),
    }
