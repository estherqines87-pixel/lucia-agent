"""记忆引用闭环（借鉴：引用即使用信号）。

现状问题：团队资产的 use_count 语义是「检索即计数」——工具翻到了就 +1，回答里到底
用没用无人知道。本模块补上后半环：**回答正文里真出现了资产标题才记 cited_count**，
「哪条经验真被用到」从此是可观测数据（越聊越懂的效果证明），并直接驱动检索排序
（find_assets 已改为 cited_count 优先）。

实现口径（诚实标注）：
- 检索时 note_hits 把 (id, 标题) 记进进程内近况环（按 operator 归属·10 分钟窗）；
  回复出口 flush_citations 做「标题出现在回复正文」的确定性匹配——不要求 Agent 输出
  引用块（人设提示词零改动·遵守「设好的别碰」），代价是匹配偏保守：改写掉标题的引用
  记不到。宁可少计不虚计。
- 非承重遥测：全程 fail-open，任何失败绝不影响回复本身；标题 <4 字不参与匹配（防
  「模板」这类通用词虚计）。
"""
from __future__ import annotations

import time
from collections import deque

_RECENT: deque[tuple[float, str, int, str]] = deque(maxlen=64)   # (ts, operator, id, title)
_WINDOW_S = 600.0


def _operator() -> str:
    try:
        from poc_pharma.shared.operator_context import get_operator
        return get_operator() or ""
    except Exception:  # noqa: BLE001
        return ""


def note_hits(hits: list[tuple[int, str]]) -> None:
    """检索命中登记（team_asset_tool.find_team_assets 调）。"""
    try:
        op = _operator()
        now = time.time()
        for aid, title in hits:
            _RECENT.append((now, op, int(aid), str(title or "")))
    except Exception:  # noqa: BLE001
        pass


async def flush_citations(reply: str) -> int:
    """回复出口对账：近况环里谁的标题真出现在回复正文 → 回写 cited_count。返回记账条数。"""
    if not reply:
        return 0
    try:
        op = _operator()
        if not op:
            return 0   # operator 空（网页未绑飞书/内部轮）时环里是"所有人"的候选
            # 匹配一切=跨会话/跨企业错记+把别人的候选消费掉。宁可少计，直接放弃本轮对账。
        now = time.time()
        cited: set[int] = set()
        keep: list[tuple[float, str, int, str]] = []
        for ts, o, aid, title in list(_RECENT):
            if now - ts > _WINDOW_S:
                continue   # 过窗直接淘汰
            if o != op:
                keep.append((ts, o, aid, title))   # 别人的候选留着
                continue
            if title and len(title) >= 4 and title in reply:
                cited.add(aid)   # 记完出环，防同一会话重复计
            else:
                keep.append((ts, o, aid, title))
        if not cited:
            return 0
        _RECENT.clear()
        _RECENT.extend(keep)
        from poc_pharma.db import team_assets as ta
        return await ta.mark_cited_db(sorted(cited))
    except Exception:  # noqa: BLE001 - 遥测绝不反噬业务
        return 0
