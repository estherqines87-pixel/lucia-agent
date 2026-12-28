"""工具结果的模型可见裁剪。

查库大结果/KB 长检索原样喂回模型：白吃上下文+积分，且模型面对超长中段更容易漏看头尾关键信息。中间截断保头保尾、显式告
诉模型省略了多少（无声截断=模型以为看全了）；「日志留全量、只裁模型可见」。

价格红线正交铁律（行为锁 test_batch_c_toolclip.py 钉死）：本函数**只用于**发给模型的messages 里的 tool_result content；
价格红线判定材料 `tool_results_text`（filter_rx_price /rx_scrub 的输入）必须在裁剪**之前**累加全文——各 agent.py 的接线
顺序保证这一点（累加行在前、裁剪在后，messages 持有同一 dict 引用故发送时已是裁剪版）。裁剪绝不参与任何过滤判定：即使
Rx 标记恰在被裁掉的中段，输出层 filter_rx_price仍基于全文兜底拦价（承重门不变）。
"""
from __future__ import annotations

import os

_MAX = int(os.getenv("TOOL_RESULT_CLIP_CHARS", "12000"))   # ≈3k token；0=关闭裁剪
_HEAD_RATIO = 2 / 3   # 头 2/3 尾 1/3：工具结果的结构/字段名在头部，结论/汇总常在尾部


def clip_tool_result(text: str, max_chars: int | None = None) -> str:
    """超长工具结果中间截断：保头保尾+诚实标注省略量。不超限原样返回（零开销）。

    工具结果（网页 / 文件 / 外部数据）里仿冒的「系统附加」块首在这里改写掉（llm_cache.neutralize_marks·只动模型可见这
    一份；价格红线判定材料在裁剪之前已取全文，不受影响）。没有仿冒 → 原对象。"""
    s = text if isinstance(text, str) else str(text)
    try:
        from poc_pharma.shared.llm_cache import neutralize_marks
        s = neutralize_marks(s)
    except Exception:  # noqa: BLE001 - 改写不了就照原样裁（防御纵深·非承重）
        pass
    limit = _MAX if max_chars is None else max_chars
    if limit <= 0 or len(s) <= limit:
        return s
    head_n = int(limit * _HEAD_RATIO)
    tail_n = limit - head_n
    omitted = len(s) - head_n - tail_n
    out = (f"{s[:head_n]}\n…（工具结果过长：中间省略 {omitted} 字符，原始共 {len(s)} 字符；"
           f"如需省略部分请缩小查询范围再调一次）…\n{s[-tail_n:]}")
    return out if len(out) < len(s) else s   # 极小上限时标注比省下的还长 → 不裁（永不变长）
