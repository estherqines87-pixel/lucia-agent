"""对客知识库种子内容安全闸（任务3）。

Ann （对外 AI 客服）的知识库内容直接进客户对话。这批 .md 是会被检索复述的对客资料——
必须守住两条线，且**以测试钉死**，防止以后有人往里塞进价格数字或内部术语：

1. 价格红线正交：对客内容里**绝不出现任何价格数字**（¥/元/出厂价:数 等）——处方药价格红线要求 0 价，
   且对客本就不该贴具体单价；说明性的「不公开价格」这类无数字文字允许。
2. 对外口径：绝不出现内部术语（Lucia/知识包/soul/店长/后台/复核/独占 等演示禁词）。

注：本测只看种子文件本身；运行时即便漏网，出口 filter_rx_price 仍是最后一道。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from poc_pharma.shared.kb_tool import _PRICE_PAT

_KB_DIR = Path(__file__).resolve().parents[2] / "agents" / "concierge" / "kb_content"
_FILES = sorted(_KB_DIR.glob("*.md"))

# 演示版规矩里的内部术语黑名单（「演示版规矩」同口径）
_FORBIDDEN_TERMS = ["Lucia", "知识包", "soul", "店长", "后台", "复核", "Boss 独占", "Nova", "Aria", "Iris", "Atlas"]


@pytest.mark.parametrize("f", _FILES, ids=[f.name for f in _FILES])
def test_kb_content_no_price_numbers(f: Path):
    """价格红线正交：对客内容绝不含价格数字。"""
    text = f.read_text(encoding="utf-8")
    m = _PRICE_PAT.search(text)
    assert m is None, f"{f.name} 含价格数字「{m.group(0) if m else ''}」——对客内容禁贴具体价格"


@pytest.mark.parametrize("f", _FILES, ids=[f.name for f in _FILES])
def test_kb_content_no_internal_terms(f: Path):
    """对外口径：绝不暴露内部术语。"""
    text = f.read_text(encoding="utf-8")
    hit = [t for t in _FORBIDDEN_TERMS if t in text]
    assert not hit, f"{f.name} 含内部术语 {hit}——对客内容禁用内部叫法"
