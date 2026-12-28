"""工具结果裁剪行为锁。

核心不变量：裁剪只影响模型可见的 messages；价格红线判定材料 tool_results_text 恒为全文
（六个 agent 的接线顺序=累加在前、裁剪在后，源码顺序锁钉死）。
"""
from __future__ import annotations

import pathlib
import re

from poc_pharma.shared.tool_clip import clip_tool_result


def test_不超限原样返回() -> None:
    s = "短结果" * 10
    assert clip_tool_result(s) is s


def test_超限保头保尾并诚实标注() -> None:
    s = "H" * 9000 + "【中段秘密】" + "T" * 9000
    out = clip_tool_result(s)
    assert len(out) < len(s)
    assert out.startswith("H") and out.endswith("T")
    assert "中间省略" in out and f"原始共 {len(s)} 字符" in out
    assert "【中段秘密】" not in out          # 中段确实被裁


def test_显式上限与关闭() -> None:
    s = "x" * 100
    assert clip_tool_result(s, 50) == s       # 上限太小、标注不划算 → 不裁（永不变长）
    long = "y" * 5000
    assert len(clip_tool_result(long, 500)) < 5000   # 正常上限生效
    assert clip_tool_result(long, 0) == long          # 0=关闭


def test_价格红线用全文_裁剪版会漏标记_证明顺序承重() -> None:
    """Rx 标记在被裁掉的中段：全文判定必须拦价、裁剪版会漏——所以累加必须在裁剪前。"""
    from poc_pharma.shared.rx_filter import filter_rx_price

    full = "A" * 9000 + '"is_prescription": true, "compliance_note": "受管制"' + "B" * 9000
    clipped = clip_tool_result(full)
    assert "is_prescription" not in clipped   # 标记确实在中段被裁
    answer = "这款产品单价是 128 元，需要来一箱吗？"
    assert "128" not in filter_rx_price(answer, full)      # 全文判定：拦
    assert "128" in filter_rx_price(answer, clipped)       # 裁剪版：漏（反证顺序不可倒）


def test_六agent接线顺序锁_累加在前裁剪在后() -> None:
    root = pathlib.Path(__file__).resolve().parents[2] / "agents"
    hits = 0
    for f in root.glob("*/agent.py"):
        src = f.read_text()
        for m in re.finditer(r"tool_results_text \+=[^\n]*\n", src):
            tail = src[m.end():m.end() + 300]
            assert "clip_tool_result(_tr" in tail, \
                f"{f}: 累加行后 300 字符内未见裁剪接线（或顺序被调换）"
            hits += 1
        # 反向：裁剪绝不能出现在累加之前（同一循环内）
        for m in re.finditer(r"clip_tool_result\(_tr", src):
            before = src[max(0, m.start() - 400):m.start()]
            assert "tool_results_text +=" in before, \
                f"{f}: 裁剪行前 400 字符内未见累加——价格红线材料可能拿到裁剪版"
    assert hits == 7, f"应有 7 处接线（6 agent·concierge 两循环），实见 {hits}"
