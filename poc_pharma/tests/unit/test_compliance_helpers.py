"""合规价格红线逻辑全面测试（只测不改）：filter_rx_price + risk_check。

⚠️ 本文件只验证现有行为，不修改任何产品代码。处方药价格拦截是合规价格红线，
   多覆盖一些分支 = 防回归，确保未来改动若碰坏这条线，CI 立刻报红。
"""

from __future__ import annotations

from poc_pharma.agents.orchestrator.tool_runner import (
    _PRICE_PATTERNS,
    _RX_MARKERS,
    _RX_SAFE_REPLY,
    filter_rx_price,
    risk_check,
)

# ──────────────────────────────────────────────────────────────────────
# filter_rx_price：处方药标记 + 价格 → 替换为零价安全话术；否则原样返回
# ──────────────────────────────────────────────────────────────────────

def test_rx_marker_is_prescription_plus_price_blocked() -> None:
    """tool_results 含 is_prescription + 回复含价格 → 拦截为安全话术。"""
    out = filter_rx_price("阿莫西林批发价 ¥12.5/盒", "{'is_prescription': True}")
    assert out == _RX_SAFE_REPLY


def test_rx_marker_compliance_note_plus_price_blocked() -> None:
    """compliance_note 标记同样触发。"""
    out = filter_rx_price("零售价 88 元", "...compliance_note: 需资质...")
    assert out == _RX_SAFE_REPLY


def test_rx_marker_but_no_price_passes_through() -> None:
    """处方药标记在，但回复里没有价格数字 → 原样返回（不误伤非价格信息）。"""
    text = "阿莫西林为处方药，需先核验《医疗机构执业许可证》等资质。"
    assert filter_rx_price(text, "{'is_prescription': True}") == text


def test_otc_price_without_marker_passes_through() -> None:
    """无处方药标记（OTC）+ 有价格 → 原样返回（OTC 正常报价，不该被拦）。"""
    text = "维生素C片 批发价 5.00 元，零售价 ¥9.9。"
    assert filter_rx_price(text, "{'matched': 3, 'products': [...]}") == text


def test_no_marker_no_price_passes_through() -> None:
    text = "您好，请问需要查询哪款产品？"
    assert filter_rx_price(text, "{}") == text


def test_chinese_word_处方药_without_structural_marker_not_blocked() -> None:
    """关键回归：tool_results 文本含'处方药'三字但无结构化标记 →不触发拦截（避免 OTC 回复提到这三字被误伤）。价格红线只认结构
    化标记。"""
    assert _RX_MARKERS == ("compliance_note", "is_prescription")
    text = "维C银翘片 批发价 ¥6.5"
    # tool_results 文本里只是普通提到"处方药"三字，没有结构化标记
    assert filter_rx_price(text, "用户问的不是处方药相关，OTC 正常") == text


def test_safe_reply_is_idempotent() -> None:
    """对已是安全话术的文本再过滤一次 → 不变（安全话术本身无价格数字）。"""
    assert filter_rx_price(_RX_SAFE_REPLY, "{'is_prescription': True}") == _RX_SAFE_REPLY


def test_empty_result_with_marker_passes_through() -> None:
    """空回复 + 处方药标记 → has_price=False → 原样返回空串（交上层兜底）。"""
    assert filter_rx_price("", "{'is_prescription': True}") == ""


def test_safe_reply_contains_no_price() -> None:
    """合规价格红线：安全话术绝不含价格 → 二次保险。"""
    for pat in _PRICE_PATTERNS:
        assert pat.search(_RX_SAFE_REPLY) is None


def test_various_price_patterns_all_trigger_when_rx() -> None:
    """各种价格写法 + 处方药标记都应被拦截。"""
    rx = "{'is_prescription': True}"
    for priced in [
        "￥ 30",          # 全角¥ + 空格
        "12 元",          # 数字 + 元
        "9.9元",          # 小数 + 元
        "出厂价：5",       # 价名 + 全角冒号 + 数字
        "批发价 12",       # 价名 + 数字
        "VIP 价: 88",     # VIP 价
        "单价3",          # 单价
    ]:
        assert filter_rx_price(f"该药{priced}", rx) == _RX_SAFE_REPLY, priced


# ──────────────────────────────────────────────────────────────────────
# risk_check：任务文本命中敏感词则拦截
# ──────────────────────────────────────────────────────────────────────

def test_risk_check_each_prescription_keyword_blocks() -> None:
    for kw in ["处方药", "处方", "管制", "麻醉"]:
        blocked, reason = risk_check(f"帮客户处理{kw}的事")
        assert blocked is True
        assert "资质" in reason


def test_risk_check_each_deal_keyword_blocks() -> None:
    for kw in ["大额", "特批", "特殊渠道", "返点", "回扣"]:
        blocked, reason = risk_check(f"这单走{kw}")
        assert blocked is True
        assert "审批" in reason


def test_risk_check_empty_passes() -> None:
    blocked, reason = risk_check("")
    assert blocked is False
    assert reason == ""


def test_risk_check_normal_task_passes() -> None:
    blocked, reason = risk_check("查一下维生素C的批发价并报个价")
    assert blocked is False
    assert reason == ""


def test_risk_check_substring_match() -> None:
    """敏感词作为子串出现也拦截。"""
    blocked, _ = risk_check("给个回扣方案")
    assert blocked is True


def test_risk_check_first_rule_wins() -> None:
    """同时命中两条规则时，按规则顺序返回第一条（处方药优先）。"""
    blocked, reason = risk_check("处方药大额特批")
    assert blocked is True
    assert "资质" in reason  # 规则1（处方药）先命中
