"""Iris 内部 VIP 服务：客户身份分级建档 + VIP 专属服务简报。

set_customer_loyalty：老板/Iris 手动把客户标成 新客/老客/VIP/流失（留空=恢复自动判）。
vip_customer_brief：拉客户身份+成交统计+画像+按身份给的服务框架，Iris 据此给"专属客户经理"式建议。

价格红线正交：只用成交单据级数据(非单价)；下游回复仍过 filter_rx_price。
"""
from __future__ import annotations

from typing import Any

_HINT = {
    "VIP": "高规格对接：主动定期回访、记住其偏好与专属政策、优先响应、给老客户专属关怀与续约/扩品建议。",
    "老客": "维护复购：按周期提醒复购、推关联品类、关注满意度，逐步往 VIP 培育。",
    "新客": "建立信任：先了解需求与顾虑、给资质/案例打消顾虑、引导首单，别急着压单。",
    "流失": "唤回：了解上次为何中断、给回归关怀/专属优惠由头、低压力重建联系。",
}


async def set_customer_loyalty(customer: str = "", loyalty: str = "") -> dict[str, Any]:
    """给客户建档/调整身份分级：新客/老客/VIP/流失（留空=恢复按成交自动判）。"""
    from poc_pharma.db import customer_loyalty
    return await customer_loyalty.set_loyalty(customer, loyalty)


async def vip_customer_brief(customer: str = "") -> dict[str, Any]:
    """拉某客户的身份分级 + 成交统计 + 画像 + 专属服务框架，供 Iris 给"专属客户经理"式建议。"""
    name = (customer or "").strip()
    if not name:
        return {"error": "请给客户名称"}
    from poc_pharma.db import customer_loyalty, customer_profile, db_client
    from poc_pharma.shared import operator_context, tenant
    lo = await customer_loyalty.loyalty_for(name)
    try:
        # 企业归因：多租户下按 operator 派生 eid，绝不读别家同名客户画像。
        _eid = await tenant.current_eid(operator=operator_context.get_operator() or None)
        async with db_client.get_connection() as conn:
            prof = await customer_profile.get_profile(conn, name, eid=_eid)
    except Exception:  # noqa: BLE001
        prof = None
    return {
        "customer": name,
        "身份分级": lo.get("loyalty", ""),
        "是否人工锁定": bool(lo.get("override")),
        "成交单数": lo.get("orders", 0),
        "累计成交额": lo.get("amount", 0.0),     # 单据级总额(非单价·价格红线正交)
        "最近下单": lo.get("last"),
        "画像": prof or {},
        "专属服务框架": _HINT.get(lo.get("loyalty", ""), "按客户实际情况灵活对接。"),
    }
