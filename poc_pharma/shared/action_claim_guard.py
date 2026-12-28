"""「没调工具不许说已办」守卫（真机演示抓到的：Iris 回「✅ 零售活动已提前结束」，日志里根本没有 cancel_price 调用，库里那
行原封不动——嘴上办了=最严重的背信）。

纯函数、确定性、零 LLM：回复里出现「已生效/已改为/已下架/已提前结束/已撤回…」这类**动作完成
宣称**，而本轮**没有任何改价类工具被调用** → 在回复末尾追加一行醒目纠正，让老板一眼知道
没真办。绝不改动正文其余内容；工具真调了（无论成功失败·工具自己会如实回）→ 原样返回。

Nova / Aria / Atlas / Esther 的最终出口也接上（Nova 原来一处都没有）。
- Iris：照旧只认改价类动作工具（ACTION_TOOLS·最严）。
- 其余同事用 any_tool=True：**本轮一个工具都没真正执行**却说「已…」才追加——这些同事的「报价已完成」「分析已完成」
  背后是报价 / 分析类工具，按动作工具判会误报；一个都没执行 = 嘴上办了，确定是假的。
- Nova 自己只派工、真办事的是同事：派工期间各同事执行过的工具记进本轮集合（begin_turn / note_tools / turn_tools·
  contextvar 里放同一个 set 对象，并行派工各自的上下文副本也写进同一个集合），Nova 出口按「Nova 自己办的 + 同事办的」判。
- 幂等：已经带了纠正行的回复（同事出口加过）不再追加第二遍。
"""
from __future__ import annotations

import contextvars
import re

# 改价/上下架/协议/活动类「会改库」的工具——只要本轮调了其中之一，就认为动作宣称有出处
ACTION_TOOLS = frozenset({
    "set_product_price", "set_agreement_price", "cancel_price", "set_product_status",
    "set_promo_by_discount", "set_category_promo", "cancel_category_promo",
    "set_price_tiers", "set_agreement_min_qty", "set_product_unit", "renew_agreement",
    "set_customer_loyalty", "update_customer_profile", "record_lead",
    "record_follow_up_action", "schedule_customer_visit", "sync_agreement_ledger",
    "sync_price_ledger", "export_analytics_to_bitable",
    "create_short_video", "submit_for_publish",   # 内容中心：排队成片 / 落发布审批单
    "edit_video", "render_video_edit", "undo_video_edit",   # 对话剪辑：改剪辑描述 / 出片 / 撤回
})

_DONE_CLAIM = re.compile(
    r"(已(经)?(提前)?(结束|生效|改为|改成|改好|下架|停售|恢复在售|撤回|取消|录入|续签|设为|设置|标为|作废|处理|办好|办妥|完成)"
    r"|改好啦|办好啦|搞定啦|✅\s*[^\n]{0,12}(已|好))"
)
_EXEMPT = re.compile(r"(没能|没有|未能|不能|无法|办不了|拦下|没办|不会|并未|还没|尚未|待)")

NOTE = ("\n\n⚠️ 系统核对：本轮没有真正执行任何改价/取消/上下架操作，上面「已…」的说法不作数——"
        "请再说一次，我会真的去办并以工具回执为准。")

# E2（英文客户实测）：纠正行按本轮用户原话的语种给（shared/turn_lang·没登记 / 判不出 = 上面中文原句·逐字不变）
NOTE_I18N = {
    "zh": NOTE,
    "en": ("\n\n⚠️ System check: no price change, cancellation or listing change was actually carried out this turn, "
           "so the \"done\" statement above does not count — please say it again and I'll really do it, going by "
           "the system's confirmation."),
    "ms": ("\n\n⚠️ Semakan sistem: tiada perubahan harga, pembatalan atau perubahan senarai yang benar-benar "
           "dilaksanakan pada giliran ini, jadi kenyataan \"sudah siap\" di atas tidak dikira — sila sebut sekali "
           "lagi, saya akan benar-benar melaksanakannya berdasarkan pengesahan sistem."),
}

# 英文 / 马来语的「已办成」宣称（E2）：上面的中文正则认不出英文回复里的「has been updated」「sudah dikemas kini」——
# 英文用户这一道原来形同虚设。只在本轮语种是 en / ms 时用（中文轮与网关〔不登记语种〕一字不变），只收「改了状态」的动词
# （与中文那组同义：改 / 设 / 取消 / 撤回 / 下架 / 停售 / 恢复 / 续签 / 录入 / 作废 / 生效），不收 done / completed 这类泛词。
# 运维回退：ACTION_CLAIM_LATIN=0 → 回到只认中文。
_DONE_CLAIM_LATIN = {
    "en": re.compile(
        r"\b(?:has|have)\s+(?:now\s+|just\s+|already\s+|successfully\s+)?been\s+(?:successfully\s+)?"
        r"(?:updated|changed|set|cancell?ed|withdrawn|delisted|discontinued|relisted|reinstated|renewed|recorded|"
        r"voided|marked|removed|applied|activated|deactivated)\b"
        r"|\bI(?:'ve|\s+have)\s+(?:now\s+|just\s+|already\s+|successfully\s+)?"
        r"(?:updated|changed|set|cancell?ed|withdrawn|delisted|discontinued|relisted|reinstated|renewed|recorded|"
        r"voided|marked|removed|applied|activated|deactivated)\b"
        r"|\b(?:is|are)\s+now\s+(?:live|active|in\s+effect|effective)\b|\b(?:has|have)\s+taken\s+effect\b",
        re.I),
    "ms": re.compile(
        r"\b(?:telah|sudah|dah)\s+(?:pun\s+|berjaya\s+)?"
        r"(?:dikemas\s*kini|ditukar|diubah|dibatalkan|ditetapkan|direkodkan|dicatat|diperbaharui|ditarik\s+balik|"
        r"dihentikan|diaktifkan|dinyahaktifkan|dibuang|berkuat\s*kuasa)\b",
        re.I),
}
_EXEMPT_LATIN = {
    "en": re.compile(r"\b(?:not|never|unable|cannot|can't|couldn't|failed|haven't|hasn't|didn't|won't|wasn't|"
                     r"pending|yet|blocked|once|after|if|when|will|would|until|unless|before)\b|n't\b", re.I),
    "ms": re.compile(r"\b(?:belum|tidak|tak|bukan|gagal|akan|jika|kalau|apabila|selepas|setelah|sebelum|"
                     r"menunggu|tertunda)\b", re.I),
}


def _turn_lang() -> str:
    try:
        from poc_pharma.shared.turn_lang import current
        return current()
    except Exception:  # noqa: BLE001
        return "zh"


def _latin_on() -> bool:
    import os
    return (os.getenv("ACTION_CLAIM_LATIN", "1") or "1").strip() != "0"

# 本轮（Nova 一次作答）里各位同事真正执行过的工具名。None = 没有人开这一轮（直连同事时 note_tools 什么都不做）。
_TURN_TOOLS: contextvars.ContextVar[set[str] | None] = contextvars.ContextVar("qk_turn_tools", default=None)


def begin_turn() -> None:
    """Nova 每次作答开头调：本轮从空集合记起（重试那次重新记）。永不抛。"""
    try:
        _TURN_TOOLS.set(set())
    except Exception:  # noqa: BLE001
        pass


def note_tools(names: set[str] | frozenset[str] | list[str] | None) -> None:
    """同事 / Nova 把本轮真正执行过的工具名记进去（没人开这一轮 → 什么都不做）。永不抛。"""
    try:
        box = _TURN_TOOLS.get()
        if box is not None and names:
            box.update(str(n) for n in names if n)
    except Exception:  # noqa: BLE001
        pass


def turn_tools() -> set[str]:
    """本轮到现在为止真正执行过的工具名（副本）。"""
    box = _TURN_TOOLS.get()
    return set(box) if box else set()


def guard_action_claims(result: str, tools_called: set[str] | frozenset[str] | None,
                        *, any_tool: bool = False) -> str:
    """回复含「已办」宣称 且 本轮没调任何动作工具 → 追加纠正行；否则原样。永不抛。

    any_tool=True：本轮执行过**任何**工具都算有出处（只在一个工具都没执行时追加）——给非改价岗位的同事用。"""
    try:
        text = result or ""
        if not text or any(n.strip() in text for n in NOTE_I18N.values()):
            return result
        if tools_called and (any_tool or set(tools_called) & ACTION_TOOLS):
            return result
        lang = _turn_lang()
        m = _DONE_CLAIM.search(text)
        exempt, back = _EXEMPT, 24
        if not m and lang in _DONE_CLAIM_LATIN and _latin_on():
            m = _DONE_CLAIM_LATIN[lang].search(text)
            exempt, back = _EXEMPT_LATIN[lang], 40
        if not m:
            return result
        # 宣称句子里带否定/未完成词（「没能改成」「拦下来了」）→ 不是在说办成了
        start = max(0, m.start() - back)
        if exempt.search(text[start:m.end() + 8]):
            return result
        return text.rstrip() + NOTE_I18N.get(lang, NOTE)
    except Exception:  # noqa: BLE001
        return result
