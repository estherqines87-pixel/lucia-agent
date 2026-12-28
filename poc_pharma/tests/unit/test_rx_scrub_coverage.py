"""价格红线文本侧覆盖锁（反编译对抗审计立锁）。

**为什么要这把锁**：纯文本链路上写 `filter_rx_price(text, "")` 是**空转的**——
`rx_filter.filter_rx_price` 认结构化标记（`has_rx = 任一标记 in tool_results_text`），
传空串时 has_rx 恒 False，一个字都不会被拦。审计前有四个文件只有这个空转调用、
**没有任何 rx_scrub 补位**，注释却写着「价格红线兜底」，是纸糊的防线。

本锁钉死两件事：
1. 空转事实本身（防有人以为传空串也能拦，据此撤掉 rx_scrub）；
2. 已接文本侧闸的链路不许再退化（新增纯文本链路请一并加进 _MUST_SCRUB）。
"""
from __future__ import annotations

import re
from pathlib import Path

from poc_pharma.shared.rx_filter import filter_rx_price

_REPO = Path(__file__).resolve().parents[3]

# 纯文本链路：这些文件里出现 filter_rx_price(x, "") 时，同文件必须有 rx_scrub 补位
_MUST_SCRUB = [
    "poc_pharma/shared/subagent_tool.py",       # 子块产出 → 拼进主 Agent 上下文
    "poc_pharma/shared/memory_context.py",      # 记忆块 → 整段注入 prompt
    "poc_pharma/shared/memory_digest.py",       # 记忆摘要 → 长期存库 + 注入
    "poc_pharma/shared/kb_wizard.py",           # 建库向导正文/FAQ → 入库长期资产
    "poc_pharma/shared/experience_engine.py",   # 经验沉淀报告/条目
    "poc_pharma/shared/context_squeeze.py",     # 会话压缩摘要
    "poc_pharma/shared/auto_memory.py",         # 自动记忆沉淀
    "poc_pharma/shared/icp.py",                 # ICP 画像页 → 入知识库
    "poc_pharma/agents/sales/capabilities/content_factory.py",  # 批量出稿
]

_EMPTY_MARKER_CALL = re.compile(r'filter_rx_price\([^)]*,\s*""\s*\)')


def test_空标记调用确实是空转():
    """钉死前提：tool_results_text="" → 无论正文多像泄价都不触发（所以必须有 rx_scrub）。"""
    leaky = "阿莫西林胶囊 出厂价:12.5元"
    assert filter_rx_price(leaky, "") == leaky, (
        "filter_rx_price 传空标记应恒不触发——若此断言挂了说明价格红线语义变了，"
        "本目录所有'空转'注释与 rx_scrub 补位策略都要重审")


def test_纯文本链路必须有rx_scrub补位():
    """有空标记调用的文件，必须同时接了文本侧 rx_scrub，否则那条链路是纸糊的。"""
    problems = []
    for rel in _MUST_SCRUB:
        src = (_REPO / rel).read_text(encoding="utf-8")
        if not _EMPTY_MARKER_CALL.search(src):
            continue                      # 没有空转调用就无需补位
        if "rx_scrub" not in src:
            problems.append(f"{rel}: 有 filter_rx_price(x,\"\") 空转调用但零 rx_scrub 补位")
    assert not problems, "价格红线文本侧缺口（纯文本链路只剩空转的假防护）：\n" + "\n".join(problems)


def test_四个曾缺口文件已补齐():
    """反编译对抗审计抓到的四个真缺口，逐个钉死（防回退）。"""
    for rel in ("poc_pharma/shared/subagent_tool.py",
                "poc_pharma/shared/memory_context.py",
                "poc_pharma/shared/memory_digest.py",
                "poc_pharma/shared/kb_wizard.py"):
        src = (_REPO / rel).read_text(encoding="utf-8")
        assert "rx_scrub" in src, f"{rel} 的价格红线文本侧补位被撤了（ 修的就是它）"
        assert "scrub_text" in src, f"{rel} 引了 rx_scrub 却没真调 scrub_text"
