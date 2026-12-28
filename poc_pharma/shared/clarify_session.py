"""反问会话状态：记住「触发反问的原始意图」，让用户下一轮只答品名时不丢意图。

为什么：系统 /ask 本身无状态。命中多品类反问后（如「维C银翘片 还是 维生素C片？」），
第二轮用户常常只发品名「维C银翘片」——原始意图（话术/合同/组合方案）就此丢失，
LLM 无上下文 → 默认报价（真 bug）。本模块用 chat_id 记住反问上下文，下一轮把
「原话 + 反问 + 品名」三轮历史一起喂给 LLM，靠模型原生多轮理解推断真实意图，
自动覆盖话术/合同/组合方案，无需逐意图写代码。

价格红线正交：本模块只存「原话 / 反问文案 / 候选品名」纯文本，**永不碰价格逻辑**；
末轮回复仍由 filter_rx_price 兜底。故本模块不可能影响处方药 0 价红线。

进程内 TTL 存储即可：每个 Agent 单副本，且同一飞书会话恒走同一容器（按 app_id 路由）。
多副本生产环境应换 Redis（键 clarify:pending:{chat_id} + EXPIRE）。
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass

# 反问上下文存活时长（秒）：用户答品名一般在分钟级；超时视作新对话，绝不误用旧意图。
_TTL = 600.0
# 容量封顶：防内存无界增长（仿 main.py _processed_event_ids 的清理策略）。
_MAX = 2000

# 序号选择中文数字映射（「第一个」→1）。
_ORD = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6}


@dataclass
class Pending:
    """一次待澄清的反问上下文。"""

    original_message: str
    clar_text: str
    groups: list[str]
    ts: float


_store: dict[str, Pending] = {}


def _now() -> float:
    return time.monotonic()


def _evict(now: float) -> None:
    """清过期项；仍超上限则清最旧的一半。"""
    for k in [k for k, v in _store.items() if now - v.ts > _TTL]:
        _store.pop(k, None)
    if len(_store) > _MAX:
        for k in sorted(_store, key=lambda key: _store[key].ts)[: len(_store) // 2]:
            _store.pop(k, None)


def remember(
    session_id: str | None,
    original_message: str,
    clar_text: str,
    groups: list[str],
) -> None:
    """记住一次反问的上下文（供下一轮回放）。session_id 为空则不记（无法定位会话→优雅降级）。"""
    if not session_id:
        return
    now = _now()
    _evict(now)
    _store[session_id] = Pending(
        original_message=original_message,
        clar_text=clar_text,
        groups=list(groups or []),
        ts=now,
    )


def pop_pending(session_id: str | None) -> Pending | None:
    """取出并清除该会话的待澄清上下文；无 / 过期 → None（过期项一并清掉）。"""
    if not session_id:
        return None
    p = _store.pop(session_id, None)
    if p is None or _now() - p.ts > _TTL:
        return None
    return p


def is_answer_to(message: str, groups: list[str]) -> bool:
    """判断 message 是否在回答之前的多品类反问。

    命中任一即视作回答：
      - 用户回复里含完整候选名（强信号），或回复是候选名的实质子串（≥2 字，挡单字误判）；
      - 纯序号选择：「1」「2」/「第一个」「第二个」等，落在 1..len(groups)。
    都不命中 → 视作新问题（调用方按全新意图处理，pending 已被 pop 清掉）。
    """
    q = (message or "").strip()
    if not q or not groups:
        return False
    for g in groups:
        g = (g or "").strip()
        if not g:
            continue
        if g in q:  # 回复含完整候选名
            return True
        if len(q) >= 2 and q in g:  # 回复是候选名的实质子串
            return True
    # 序号选择（阿拉伯或中文数字，可带「第」「个」）
    m = re.fullmatch(r"第?\s*([1-9]|[一二三四五六])\s*个?", q)
    if m:
        tok = m.group(1)
        idx = int(tok) if tok.isdigit() else _ORD.get(tok, 0)
        return 1 <= idx <= len(groups)
    return False


def resolve_selection(message: str, groups: list[str]) -> str | None:
    """序号选择 → 对应候选品名（确定性映射，不靠 LLM 猜）。

    「2」「第二个」「2个」→ groups[1]；不是序号 / 越界 → None（调用方按原话处理）。起源：用户对反问回「2」，LLM 受「原
    话查询纪律」约束拿「2」当品名查库 →「库里没有找到品名为2的产品」。序号必须在代码层翻译成品名后再进 LLM。
    """
    q = (message or "").strip()
    if not q or not groups:
        return None
    m = re.fullmatch(r"第?\s*([1-9]|[一二三四五六])\s*个?", q)
    if not m:
        return None
    tok = m.group(1)
    idx = int(tok) if tok.isdigit() else _ORD.get(tok, 0)
    if 1 <= idx <= len(groups):
        return (groups[idx - 1] or "").strip() or None
    return None
