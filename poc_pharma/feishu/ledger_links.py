"""台账跳转链接统一登记（每个台账被提到都要给可点蓝链）。

所有销售业务台账同一个 base；这里集中登记各台账的可点 URL。capability 记完账后在回复里
拼上 `ledger_link(名)`，飞书富卡片(card_render)会渲染成可点蓝链。
价格红线正交：链接只是跳转，处方药价仍 0、不受影响。
中央多租户：托管企业的网页会话拿到的是空链接（workspace.links_allowed·台账是中央自家飞书的）→
这里的 ledger_link/ledger_footer 降级成「台账暂不可用·这次没有记台账」（托管企业的数据本就不写进台账），
不外给中央的 app_token。
"""
from __future__ import annotations

from poc_pharma.feishu import workspace as _ws

# 台账名 → slug（纯静态映射·不涉及 env/Redis·可安全模块级）。URL 每次调用时**现读**（走 _ws.ledger_base_url/table_url：
# env→Redis 回退），**绝不 import 时固化**——修：原 BASE/_TABLES 是 import 时求值，而 ledger_links 早于
# ensure_ledger_base 加载 → 恒空 →所有 capability 记账蓝链全失效、飞书里也找不到台账入口。
_NAME_SLUG: dict[str, str] = {
    "报价表": "quotation",
    "合同台账": "contract",
    "客户跟进台账": "follow_up",
    "组合方案台账": "combo",
    "产品图台账": "product_image",
    "营销PPT台账": "marketing_ppt",
    "企业视觉物料台账": "enterprise_visual",
    "库存建议台账": "inventory",
    "经营报告台账": "periodic_report",
    "经营建议台账": "management_advice",
    "客户分析台账": "analytics",
    "销售订单台账": "sales_order",
    "客户协议台账": "customer_agreement",
}


def ledger_url(name: str) -> str:
    """台账名 → 可点 URL（每次现读 base token：env→Redis 回退；有 table_id 精确到表，否则 base 级）。"""
    slug = _NAME_SLUG.get(name)
    return _ws.table_url(slug) if slug else _ws.ledger_base_url()


def all_links() -> list[dict[str, str]]:
    """全部已登记台账的 {name, url}（URL 现读；未接飞书 → url 空串如实返回）。

    给 2.0 台账中心「打开=秒开飞书」用（不绕 LLM 要链接——绕一圈会被分诊到无台账权限的同事、答"我没有"）。价格红线正交：
    只是跳转链接。
    """
    return [{"name": n, "url": ledger_url(n)} for n in _NAME_SLUG]


def ledger_link(name: str) -> str:
    """台账名 → markdown 蓝链 [名](url)，回复里直接拼。

    URL 为空（未接飞书/Redis 瞬断）→ **诚实降级为纯文本**，绝不输出 `[名]()` 空链——空 markdown 链正是诱发模型编造假链
    接的病灶（与 project_board._board_link 同口径）。中央多租户·托管企业：这家的业务数据压根不写进台账（台账在中央自家
    飞书）——如实说「这次没有记台账」，别让它去「完成飞书接入」（托管企业接不了）。
    """
    if not _ws.links_allowed():
        return f"「{name}」（台账暂不可用：本企业没有接入飞书台账，这次没有记台账）"
    url = ledger_url(name)
    if not url:
        return f"「{name}」（台账链接暂不可用，请先在后台完成飞书接入）"
    return f"[{name}]({url})"


def ledger_footer(name: str) -> str:
    """统一的"详情见飞书台账"脚注行（与 project_board/visit_board 同款观感）。
    托管企业（同上）：不写「已记入」——那条数据确实没进台账。"""
    if not _ws.links_allowed():
        return f"\n\n📊 飞书台账暂不可用：本企业没有接入飞书台账，这次没有记进「{name}」（结果本身不受影响）"
    url = ledger_url(name)
    if not url:
        return f"\n\n📊 内容已记入「{name}」（链接暂不可用，完成飞书接入后可直达）"
    return f"\n\n📊 详情见飞书[{name}]({url})"
