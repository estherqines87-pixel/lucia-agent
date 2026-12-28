"""飞书能力按需加载器测试（渐进式披露）

验证：每个能力只加载它需要的飞书组件，不多给、不漏给。
"""
from __future__ import annotations

from poc_pharma.feishu.capability_loader import (
    CAPABILITY_FEISHU_MAP,
    get_required_feishu,
    load_feishu_components,
)


def test_text_capability_only_messages() -> None:
    """产文本的能力（查价格）只需 messages。"""
    assert get_required_feishu("price_lookup") == ["messages"]
    assert get_required_feishu("product_query") == ["messages"]


def test_file_capability_messages_and_drive() -> None:
    """产文件的能力（报价单）需要 messages + drive。"""
    assert get_required_feishu("quotation_gen") == ["messages", "drive"]
    assert get_required_feishu("contract_gen") == ["messages", "drive"]


def test_unknown_capability_returns_empty() -> None:
    """未登记的能力返回空（保守：不越权加载）。"""
    assert get_required_feishu("xxx_not_exist") == []


def test_load_only_required_components() -> None:
    """按需加载：只实例化需要的组件，键名正确。"""
    loaded = load_feishu_components("quotation_gen", None)
    assert set(loaded.keys()) == {"messages", "drive"}

    loaded2 = load_feishu_components("price_lookup", None)
    assert set(loaded2.keys()) == {"messages"}


def test_load_unknown_loads_nothing() -> None:
    """未登记能力不加载任何组件。"""
    assert load_feishu_components("xxx_not_exist", None) == {}


def test_aria_eight_capabilities_all_mapped() -> None:
    """Aria 的 8 个能力全部登记在映射表里。"""
    aria_caps = [
        "product_query", "price_lookup", "quotation_gen", "talk_track_gen",
        "combo_proposal", "contract_gen", "marketing_ppt_gen", "product_image_gen",
    ]
    for cap in aria_caps:
        assert cap in CAPABILITY_FEISHU_MAP, f"{cap} 未登记"


def test_iris_follow_up_needs_calendar() -> None:
    """Iris 跟进：发消息 + 约日程。"""
    assert get_required_feishu("follow_up") == ["messages", "calendar"]


def test_iris_lead_recording_needs_bitable() -> None:
    """Iris 线索记录：发消息 + 存飞书多维表。"""
    assert get_required_feishu("lead_recording") == ["messages", "bitable"]
    loaded = load_feishu_components("lead_recording", None)
    assert set(loaded.keys()) == {"messages", "bitable"}


def test_atlas_advice_text_only() -> None:
    """Atlas 库存/经营建议：纯文本，只需 messages。"""
    assert get_required_feishu("inventory_advice") == ["messages"]
    assert get_required_feishu("management_advice") == ["messages"]


def test_atlas_report_needs_drive() -> None:
    """Atlas 周期报表：做文件，需 messages + drive。"""
    assert get_required_feishu("periodic_report") == ["messages", "drive"]


def test_all_iris_atlas_capabilities_mapped() -> None:
    """Iris + Atlas 6 个业务能力全部登记。"""
    caps = [
        "follow_up", "lead_recording", "sales_analytics",
        "inventory_advice", "management_advice", "periodic_report",
    ]
    for cap in caps:
        assert cap in CAPABILITY_FEISHU_MAP, f"{cap} 未登记"
