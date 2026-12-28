"""飞书能力按需加载器（渐进式披露）

核心思想：Agent 不一次背全部飞书组件，按当前任务（能力）只取需要的子集。
- CAPABILITY_FEISHU_MAP：每个 Agent 能力 → 它需要的飞书组件名
- get_required_feishu(capability_id)：查某能力需要哪些飞书组件（只返回名字）
- load_feishu_components(capability_id, client)：真正实例化需要的组件（按需 new）
"""
from __future__ import annotations

from typing import Any

# 能力 → 所需飞书组件。飞书是"出口"：产文本只需发消息，产文件还需 drive 传文件。
CAPABILITY_FEISHU_MAP: dict[str, list[str]] = {
    # Aria（销售）8 能力
    "product_query": ["messages"],
    "price_lookup": ["messages"],
    "talk_track_gen": ["messages"],
    "combo_proposal": ["messages"],
    "quotation_gen": ["messages", "drive"],
    "contract_gen": ["messages", "drive"],
    "marketing_ppt_gen": ["messages", "drive"],
    "product_image_gen": ["messages", "drive"],
    # Iris（客户）3 能力
    "follow_up": ["messages", "calendar"],
    "lead_recording": ["messages", "bitable"],
    "sales_analytics": ["messages", "drive"],
    # Atlas（经营）3 能力
    "inventory_advice": ["messages"],
    "management_advice": ["messages"],
    "periodic_report": ["messages", "drive"],
}


def get_required_feishu(capability_id: str) -> list[str]:
    """查某能力需要哪些飞书组件（只返回组件名列表，不实例化）。

    未登记的能力返回空列表（保守：不知道就不给，避免越权加载）。
    """
    return CAPABILITY_FEISHU_MAP.get(capability_id, [])


def load_feishu_components(
    capability_id: str,
    client: Any | None = None,
) -> dict[str, Any]:
    """按需实例化某能力所需的飞书组件（这才是"按需加载"的核心）。

    只 new 出该能力需要的组件，不碰其它 20+ 个组件。

    Returns:
        {组件名: 组件实例}，例如 {"messages": FeishuMessages(...), "drive": FeishuDrive(...)}
    """
    required = get_required_feishu(capability_id)
    loaded: dict[str, Any] = {}
    for name in required:
        if name == "messages":
            from poc_pharma.feishu.messages import FeishuMessages
            loaded[name] = FeishuMessages(client)
        elif name == "drive":
            from poc_pharma.feishu.drive import FeishuDrive
            loaded[name] = FeishuDrive(client)
        elif name == "calendar":
            from poc_pharma.feishu.calendar import FeishuCalendar
            loaded[name] = FeishuCalendar(client)
        elif name == "bitable":
            from poc_pharma.feishu.bitable import FeishuBitable
            loaded[name] = FeishuBitable(client)
    return loaded
