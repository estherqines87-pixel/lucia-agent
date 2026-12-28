"""富卡片渲染测试：表格/提示块/署名脚注/回退，及「纯转换不增删内容」不变量。"""

from __future__ import annotations

import json

from poc_pharma.feishu.card_render import rich_card_content


def _card(text: str) -> dict:
    return json.loads(rich_card_content(text))


def _elements(text: str) -> list[dict]:
    return _card(text)["body"]["elements"]


def test_schema是2点0且纯文本回退单markdown元素():
    card = _card("你好，我是 Aria。")
    assert card["schema"] == "2.0"
    els = card["body"]["elements"]
    assert len(els) == 1 and els[0]["tag"] == "markdown"
    assert "Aria" in els[0]["content"]


def test_GFM表格转table组件_列与行齐全():
    text = (
        "| 品名 | 厂家 | VIP价 |\n"
        "|---|---|---|\n"
        "| 维生素C片 | 示例药业I | **¥42.96** |\n"
        "| 维生素C片 | 示例药业H | **¥20.31** |"
    )
    els = _elements(text)
    tables = [e for e in els if e["tag"] == "table"]
    assert len(tables) == 1
    t = tables[0]
    assert [c["display_name"] for c in t["columns"]] == ["品名", "厂家", "VIP价"]
    assert len(t["rows"]) == 2
    assert t["rows"][0]["c0"] == "维生素C片" and t["rows"][1]["c2"] == "**¥20.31**"


def test_高亮段按emoji映射底色():
    text = (
        "🔴 紧急预警：处方药断货。\n\n"
        "⚠️ 风险：中药积压。\n\n"
        "✅ 总结：系统正常。\n\n"
        "💡 建议：聚焦爆品。"
    )
    colors = [
        e["columns"][0]["background_style"] for e in _elements(text) if e["tag"] == "column_set"
    ]
    assert colors == ["red-50", "yellow-50", "green-50", "wathet-50"]


def test_署名行渲染为灰字脚注():
    els = _elements("查询完成。\n\n—— 销售助理 Aria")
    footer = els[-1]
    assert footer["tag"] == "markdown"
    assert footer["content"] == "<font color='grey'>—— 销售助理 Aria</font>"


def test_emoji在句尾不触发高亮块():
    """ACK「收到，正在为您处理…✅」这类句尾 emoji 不应变色块。"""
    els = _elements("收到，正在为您处理…✅")
    assert all(e["tag"] != "column_set" for e in els)


def test_流式半截表格_无分隔行时按普通文本走():
    els = _elements("| 品名 | 厂家 |")  # 表头刚吐出来、分隔行未到
    assert all(e["tag"] != "table" for e in els)
    assert els[0]["tag"] == "markdown"


def test_纯转换不变量_业务字符一个不丢不增():
    """价格红线正交的根基：渲染只是排版，数字/价格/品名既不能丢也不能多。"""
    text = (
        "库里查到 2 款：\n\n"
        "| 品名 | VIP价 |\n|---|---|\n| 维生素C片 | ¥42.96 |\n\n"
        "💡 建议优先复星。\n\n—— 销售助理 Aria"
    )
    rendered = rich_card_content(text)
    for token in ("维生素C片", "¥42.96", "2 款", "建议优先复星", "—— 销售助理 Aria"):
        assert token in rendered
    # 不无中生有价格：渲染结果里的 ¥ 数字只能来自原文
    import re
    assert set(re.findall(r"¥[\d.]+", rendered)) == {"¥42.96"}


def test_异常输入永不抛_整体回退():
    for weird in ("", None, "|||", "| a |\n|---|\n", "🔴" * 500):
        out = rich_card_content(weird)  # 不抛即过
        assert json.loads(out)["schema"] == "2.0"


def test_井号引用标记被剥掉_加粗保留():
    els = _elements("# 标题\n> 引用\n**重点** 保留")
    content = els[0]["content"]
    assert "#" not in content and ">" not in content
    assert "**重点**" in content
