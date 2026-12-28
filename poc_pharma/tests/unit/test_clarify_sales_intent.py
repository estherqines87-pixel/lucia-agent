"""任务1+2 代码层强制：纯函数单测（无 DB / 无 LLM）。

- extract_product_term / build_clarification：维C 入口澄清门用（任务1）
- is_sales_query：Atlas 强制 analyze_sales 用（任务2）
"""

from __future__ import annotations

from poc_pharma.agents.cockpit.tool_runner import is_sales_query
from poc_pharma.agents.sales.capabilities.product_query import (
    build_clarification,
    extract_product_term,
)


def test_extract_product_term_strips_fillers() -> None:
    """剥掉查/价格/多少钱等动作词，留核心品名"""
    assert extract_product_term("查一下维C的价格") == "维C"
    assert extract_product_term("帮我查维生素C多少钱") == "维生素C"
    assert extract_product_term("维C银翘片报价") == "维C银翘片"


def test_extract_product_term_keeps_non_product_text() -> None:
    """非产品问法不含填充词时原样返回（不会误剥）"""
    assert extract_product_term("我要看本周销售情况") == "我要看本周销售情况"


def test_build_clarification_has_groups_and_no_price() -> None:
    """反问文案含品名与提示语；合规护栏：绝不含价格符号/字样"""
    text = build_clarification(["维C银翘片", "维生素C片"], "维C")
    assert "维C" in text
    assert "维C银翘片" in text
    assert "维生素C片" in text
    assert "请问您要的是哪一种" in text
    # 合规：永不渲染价格
    for token in ("¥", "￥", "元", "出厂价", "批发价", "零售价", "协议价", "VIP"):
        assert token not in text


def test_build_clarification_without_term() -> None:
    """不传 term 时走通用文案，仍含品名、仍无价格"""
    text = build_clarification(["A药", "B药"])
    assert "A药" in text and "B药" in text
    assert "元" not in text and "¥" not in text


def test_is_sales_query_hits_sales_words() -> None:
    """销售类问法命中"""
    assert is_sales_query("本周销售情况怎么样？") is True
    assert is_sales_query("这个月销售额多少") is True
    assert is_sales_query("订单情况如何") is True
    assert is_sales_query("客单价多少") is True


def test_is_sales_query_misses_non_sales() -> None:
    """库存/经营建议/报表 不误命中（否则会错误强制 analyze_sales）"""
    assert is_sales_query("帮我做个库存分析") is False
    assert is_sales_query("给点经营建议") is False
    assert is_sales_query("生成本月经营报表") is False
    assert is_sales_query("销售报表") is False  # 报表应走周期报表,不被裸"销售"劫持
