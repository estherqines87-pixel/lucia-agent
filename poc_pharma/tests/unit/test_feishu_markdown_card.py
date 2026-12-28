"""markdown_card_content / tidy_feishu_markdown：飞书卡片 content 串。

老板要的是「正常人能看」的消息，不是程序员文档：卡片里不能出现
星号 * / 井号 # / 引用 > / 三连横线 ---。这些 LLM 常不听提示，由代码兜底清掉；
而 emoji、`- 列表项`、`[名称](URL)` 链接、中文标点都要原样保留。这里只校验
content 串本身，不发真实请求。
"""
from __future__ import annotations

import json

from poc_pharma.feishu.messages import markdown_card_content, tidy_feishu_markdown


def test_returns_valid_interactive_card_json() -> None:
    card = json.loads(markdown_card_content("报价单 ¥15,328"))
    assert card["elements"][0]["tag"] == "markdown"
    assert card["config"]["wide_screen_mode"] is True


def test_cjk_not_ascii_escaped() -> None:
    # ensure_ascii=False：中文直接出现在串里，不是 \uXXXX
    assert "阿莫西林" in markdown_card_content("阿莫西林")


def test_strips_all_asterisks() -> None:
    # **加粗**/*斜体* 标记全清，文字照留
    out = tidy_feishu_markdown("**报价单 ¥15,328**，*仅供参考*")
    assert "*" not in out
    assert "报价单 ¥15,328" in out and "仅供参考" in out


def test_strips_horizontal_rule_lines() -> None:
    # 整行 --- / *** / ___ 横线删掉，内容保留
    out = tidy_feishu_markdown("报价\n\n---\n\n维C ¥67\n***\n___")
    lines = out.splitlines()
    assert "---" not in lines and "***" not in lines and "___" not in lines
    assert "报价" in out and "维C ¥67" in out


def test_strips_heading_and_quote_markers() -> None:
    out = tidy_feishu_markdown("# 报价\n## 明细\n> 提示：仅供参考\n正文")
    assert "#" not in out and ">" not in out
    assert "报价" in out and "明细" in out and "提示：仅供参考" in out and "正文" in out


def test_keeps_list_dashes_links_emoji_and_dot() -> None:
    # 列表项、链接、emoji、间隔号「·」都不动（这些正常人看着没问题）
    text = "📦 维C片\n- 出厂¥37 · 批发¥48\n- 看[报价台账](https://x.cn)"
    out = tidy_feishu_markdown(text)
    assert out == text


def test_star_bullet_becomes_dash() -> None:
    # 行首 "* " 当列表符 → 转 "- "，不会被去星号误删
    out = tidy_feishu_markdown("* 维C片\n* 库存 201盒")
    assert out == "- 维C片\n- 库存 201盒"


def test_plain_text_unchanged() -> None:
    text = "库里有 3 款维生素C片，给您一览👇"
    assert tidy_feishu_markdown(text) == text
