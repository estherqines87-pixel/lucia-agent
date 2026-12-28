"""D1 防幻觉增强版测试：答案溯源 + 数字落地核对。全 mock 零网络。"""

from __future__ import annotations

from poc_pharma.shared.number_grounding import find_ungrounded_amounts, soften_ungrounded
from poc_pharma.shared.provenance import append_provenance, source_line

# ── 答案溯源 ──

def test_数据查询类工具_标注来源() -> None:
    line = source_line({"query_product", "analyze_inventory"})
    assert "产品价格库" in line and "库存数据" in line and "实时查询" in line


def test_生成器类工具_不标来源() -> None:
    assert source_line({"generate_quotation", "generate_marketing_ppt"}) == ""
    assert source_line(set()) == ""


def test_溯源行幂等_不重复追加() -> None:
    r1 = append_provenance("三款维生素C片如下。\n\n—— 销售助理 Aria", {"query_product"})
    assert "📊 数据来源：产品价格库" in r1
    r2 = append_provenance(r1, {"query_product"})
    assert r2 == r1  # 已有溯源行不再加
    assert append_provenance("", {"query_product"}) == ""  # 空回复不动


# ── 数字落地核对 ──

_TOOLS = "{'product_name': '维生素C片', 'price': {'factory_price': 37.36, 'retail_price': 67.25}}"


def test_有出处金额_不动() -> None:
    reply = "出厂价 ¥37.36，零售 ¥67.25。"
    assert find_ungrounded_amounts(reply, _TOOLS) == []
    assert soften_ungrounded(reply, _TOOLS) == reply


def test_无出处金额_软提示加留痕_不拦截不改写() -> None:
    reply = "出厂价 ¥37.36，会员价 ¥88.88。"  # 88.88 工具结果里没有=疑似编造
    bad = find_ungrounded_amounts(reply, _TOOLS)
    assert bad == ["88.88"]
    out = soften_ungrounded(reply, _TOOLS, agent="sales")
    assert "¥88.88" in out  # 非硬门槛：原文保留不改写
    assert "以系统台账实时数据为准" in out  # 软提示追加
    assert soften_ungrounded(out, _TOOLS) == out  # 幂等


def test_整数与小数写法互认() -> None:
    # 工具结果 37.36；回复写 ¥37（整数近似）→ 认出处不误报
    assert find_ungrounded_amounts("大约 ¥37 一盒", _TOOLS) == []
    # 工具结果 67.25；回复 67.25 元 → 认
    assert find_ungrounded_amounts("零售 67.25 元", _TOOLS) == []


def test_无工具结果_不核对不误报() -> None:
    assert find_ungrounded_amounts("月费 ¥2999。", "") == []
    assert soften_ungrounded("月费 ¥2999。", "") == "月费 ¥2999。"


def test_千分位归一() -> None:
    tools = "{'total_amount': 49334.18}"
    assert find_ungrounded_amounts("合计 ¥49,334.18", tools) == []
