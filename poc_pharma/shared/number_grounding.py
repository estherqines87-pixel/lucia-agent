"""数字落地核对（防幻觉 增强版·扩到业务数量=防线5务实形态）：回复里的金额/关键业务数量必须在工具结果里有出处。

口径：出错率降到最低，但**不作硬门槛**——发现「无出处数字」时不拦截不改写，只①留痕告警（log_decision）②回复尾部追加一句
软提示。价格红线（处方药 0 价）完全不依赖本模块，正交。**像真人不受影响**：正常报价（数字有出处）一字不改，只有真发现
对不上的数字才追加一行软提示。

为什么只查金额+业务数量（不查裸数字/小单位）：金额、库存/订单量是说错代价最高、且最容易
确定性核对的数字；其它数字（占比/「5个同事」/「两次」）常由模型合法计算或闲聊，核对会大量
误报，违背「不追求完美·不打扰像真人」。
"""

from __future__ import annotations

import re

# ¥1,234.56 / 1234元 两种写法
_MONEY_RE = re.compile(r"[¥￥]\s*([\d,]+(?:\.\d+)?)|([\d,]+(?:\.\d+)?)\s*元")

# 业务数量（防线5）：数字 + 高危业务量词（库存/订单/发货常用单位）。刻意不含「个/次/位/人/种/款」等——那些常是闲聊或合法
# 计数，纳入必误报、会打扰像真人。
_QTY_RE = re.compile(r"([\d,]+(?:\.\d+)?)\s*(盒|件|支|瓶|箱|袋|管|罐|板|粒|套|份|单|笔|吨|公斤|千克)")

_SOFT_NOTE = "💡 以上数字以系统台账实时数据为准"
# E2（英文客户实测）：这句软提示按本轮用户原话的语种给（shared/turn_lang·没登记 / 判不出 = 上面中文原句）
_SOFT_NOTE_I18N = {
    "zh": _SOFT_NOTE,
    "en": "💡 The figures above are subject to the live data in the system records",
    "ms": "💡 Angka di atas tertakluk kepada data langsung dalam rekod sistem",
}


def _soft_note() -> str:
    try:
        from poc_pharma.shared.turn_lang import pick
        return pick(_SOFT_NOTE_I18N)
    except Exception:  # noqa: BLE001
        return _SOFT_NOTE


def _norm(s: str) -> str:
    return (s or "").replace(",", "").replace("，", "")


def _ungrounded(reply: str, tool_results_text: str, pat: re.Pattern, num_group: int) -> list[str]:
    """通用：回复里匹配 pat 的数字，在工具结果里找不到出处的列表。

    无工具结果 → 不核对（没有判定材料，宁可不报不误报）。
    匹配按去千分位后的数字串子串匹配（工具结果常是 dict 转字符串，足够宽容）；
    整数写法 vs 小数写法互认（37 vs 37.00）。
    """
    if not (tool_results_text or "").strip():
        return []
    grounded_pool = _norm(tool_results_text)
    out: list[str] = []
    for m in pat.finditer(reply or ""):
        raw = m.group(num_group) if num_group else (m.group(1) or m.group(2))
        num = _norm(raw or "")
        if not num or float(num) == 0:
            continue
        candidates = {num}
        if "." in num:
            candidates.add(num.rstrip("0").rstrip("."))  # 37.50 → 37.5
            candidates.add(num.split(".")[0])            # 37.50 → 37（整数近似出处也认）
        if not any(c and c in grounded_pool for c in candidates):
            out.append((m.group(0) if num_group else raw).strip())
    return out


def find_ungrounded_amounts(reply: str, tool_results_text: str) -> list[str]:
    """回复中「工具结果里找不到出处」的金额列表（向后兼容·只金额）。"""
    return _ungrounded(reply, tool_results_text, _MONEY_RE, 0)


def find_ungrounded_quantities(reply: str, tool_results_text: str) -> list[str]:
    """回复中「工具结果里找不到出处」的业务数量列表（防线5·盒/件/箱…）。"""
    return _ungrounded(reply, tool_results_text, _QTY_RE, 1)


def find_ungrounded_numbers(reply: str, tool_results_text: str) -> list[str]:
    """金额 + 业务数量合并核对（soften/深度研究统一走它）。"""
    return find_ungrounded_amounts(reply, tool_results_text) + \
        find_ungrounded_quantities(reply, tool_results_text)


def soften_ungrounded(reply: str, tool_results_text: str, agent: str = "?") -> str:
    """有无出处金额/数量 → 留痕 + 尾部软提示；没有 → 原样返回。幂等（不重复加）。"""
    if any(n in (reply or "") for n in _SOFT_NOTE_I18N.values()):
        return reply
    bad = find_ungrounded_numbers(reply, tool_results_text)
    if not bad:
        return reply
    try:
        from poc_pharma.shared.observability import log_decision

        log_decision("ungrounded_amount", agent=agent, amounts=bad[:5], count=len(bad))
    except Exception:
        pass
    return reply.rstrip() + "\n\n" + _soft_note()
