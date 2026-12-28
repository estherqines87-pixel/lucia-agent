"""额度项登记表（组织架构·代码常量）。

额度 = 能算出数的一类限制：某人这一项能自己办多大（自办额度 = 审批额度，同一个数——也是他在逐级审批里能终审多大）。没设
额度 = 这一项对此人不生效，走原来的规则（金额线 ¥50,000 走老板、改价一律审批……逐字段同原来）。

锁（test_quota_1112）：
- 登记表 ↔ 调用点对拍：WIRED 里每一项在 SITES 登记的每个文件里都真有落点（标记字符串真出现）；不在 WIRED 的项
  （outreach_size 预留）任何业务文件都不许出现；
- 永不下放（第 5.4 节）：毛利闸（低于出厂价 / 毛利下限）、受管制品类、出厂价可见性不接任何额度——这几处源码不许 import
  额度模块，额度再大也越不过。
"""
from __future__ import annotations

from typing import Any

# key → 界面名 / 单位 / 上下限 / 一句说明（单位：yuan 元 · pct 百分比 0~100 · people 人）
ITEMS: dict[str, dict[str, Any]] = {
    "deal_amount": {"name": "单笔成交金额", "unit": "yuan", "min": 0.0, "max": 9_999_999_999.0,
                    "desc": "报价单 / 合同的合计金额；打开「额度内免审批」后也管对话里超过大额审批线的那句话"},
    "discount_pct": {"name": "让价幅度", "unit": "pct", "min": 0.0, "max": 100.0,
                     "desc": "协议价 / 续签 / 按折扣做活动 / 品类活动 / 阶梯价，比当前正常价便宜多少（%）"},
    "price_change_pct": {"name": "改正常价幅度", "unit": "pct", "min": 0.0, "max": 100.0,
                         "desc": "改正常价（含价格页导入），和原正常价相比涨跌多少（%·取绝对值）"},
    "gift_spend": {"name": "客情单笔", "unit": "yuan", "min": 0.0, "max": None,
                   "desc": "给客户点咖啡等客情动作单笔多少钱（只能比系统上限更低）"},
    # 预留·v1 不接（第 5.3 节查实：批量触达现在只把清单发进销售群提醒人，还没有对客户直发的渠道）
    "outreach_size": {"name": "批量触达人数", "unit": "people", "min": 0.0, "max": 100_000.0,
                      "desc": "预留：等真有对客户群发再接"},
}
WIRED: tuple[str, ...] = ("deal_amount", "discount_pct", "price_change_pct", "gift_spend")
RESERVED: tuple[str, ...] = ("outreach_size",)

# 真实落点（相对 poc_pharma/ 的路径, 必须出现在那个文件里的标记）——锁按它逐个核对
SITES: dict[str, tuple[tuple[str, str], ...]] = {
    "deal_amount": (
        ("agents/sales/capabilities/quotation_gen.py", 'doc_gate("deal_amount"'),
        ("agents/sales/capabilities/contract_gen.py", 'doc_gate("deal_amount"'),
        ("shared/quota_gate.py", 'AUTOPASS_ITEM = "deal_amount"'),
        ("agents/orchestrator/agent.py", "autopass_amount_line("),
        ("agents/sales/agent.py", "autopass_amount_line("),
        ("agents/client/agent.py", "autopass_amount_line("),
        ("agents/cockpit/agent.py", "autopass_amount_line("),
        ("agents/secretary/agent.py", "autopass_amount_line("),
    ),
    "discount_pct": (
        ("agents/client/capabilities/price_admin.py", '"item": "discount_pct"'),
        ("agents/client/capabilities/price_agreements.py", "_agreement_measure("),
        ("agents/sales/capabilities/special_discount.py", '"item": "discount_pct"'),   # E7 报价单本单特批折扣
    ),
    "price_change_pct": (
        ("agents/client/capabilities/price_admin.py", '"item": "price_change_pct"'),
        ("price_api.py", '"item": "price_change_pct"'),
    ),
    "gift_spend": (
        ("agents/client/capabilities/coffee_order.py", 'tool_check("gift_spend"'),
    ),
}

# 永不下放（第 5.4 节·3「价格红线四样永远只老板」）：这些文件里不许出现任何额度判定
NEVER_FILES: tuple[str, ...] = (
    "shared/margin_gate.py",                          # 低于出厂价 / 毛利下限
    "agents/sales/capabilities/price_lookup.py",      # 受管制品类 0 价（价格红线）
    "shared/rx_filter.py", "shared/rx_scrub.py", "shared/rx_categories.py",
    "shared/risk_control.py",                         # 风控判定本身一字不改
)


def gift_cap() -> float:
    """客情单笔的系统硬顶（COFFEE_MAX_CNY·与点咖啡工具同一个函数）：额度只能比它更低，超不过。"""
    try:
        from poc_pharma.agents.client.capabilities.coffee_order import _spend_cap
        return float(_spend_cap())
    except Exception:  # noqa: BLE001 - 读不到就按出厂默认
        return 100.0


def upper(item: str) -> float | None:
    """这一项能设的最大值（客情 = 系统硬顶）。"""
    if item == "gift_spend":
        return gift_cap()
    v = ITEMS.get(item, {}).get("max")
    return float(v) if v is not None else None


def label(item: str) -> str:
    return str(ITEMS.get(item, {}).get("name") or item)


def fmt(item: str, v: float | None) -> str:
    """给人看的数：金额 ¥12,345（有小数才带两位）·百分比 8%·人数 300 人。"""
    if v is None:
        return ""
    unit = ITEMS.get(item, {}).get("unit")
    if unit == "pct":
        return f"{float(v):g}%"
    if unit == "people":
        return f"{int(v)} 人"
    f = float(v)
    return f"¥{f:,.0f}" if f == int(f) else f"¥{f:,.2f}"
