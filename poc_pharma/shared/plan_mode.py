"""「先出方案」模式：这一轮只出方案、不动手——**代码强制，不靠提示词**。

原来的「需确认再办」只是在用户的话前面加一句「先列方案再动手」，模型一般照做但不保证。现在：
- 入口（service_base /ask、/ask_stream）按请求 `plan_only` 设本 contextvar，并在消息前加固定说明；
- 各同事工具分发前过 `guard`（接在 `tool_risk.guard` 最前面 + 小秘 run_tool）：
  只放行只读（tool_risk 分档 read）与转派/拆活（route_to_*·delegate_subtasks——只是把规划交给同事，
  同事那边照样被拦）；改数据、出文件、对外发送、涉钱 → 拦下并告诉模型「写进方案、等老板点执行」。
- contextvar 随 await / create_task 自动带进 Nova 进程内的同事调用与子任务。

老板点「按方案执行」= 前端带着方案原文再发一轮（不带 plan_only），照常走风控/审批/价格红线全链路。
"""
from __future__ import annotations

import contextvars
from typing import Any

PLAN_ONLY: contextvars.ContextVar[bool] = contextvars.ContextVar("qk_plan_only", default=False)

# 规划阶段允许的协调类工具（本身不改数据；被派到的同事在同一 context 里照样受本闸约束）
_PASS = frozenset({"route_to_aria", "route_to_iris", "route_to_atlas", "route_to_concierge",
                   "delegate_subtasks"})

# 固定说明（不含风控关键词与记忆信号词——避免误触风控/自动记忆）
PLAN_PREFIX = (
    "【先出方案】老板开启了「先出方案」：本轮只给出执行方案，不实际执行。"
    "可以先查询需要的信息；会改动数据、生成文件、对外发送或涉及金额的操作本轮会被系统拦下，"
    "请把它们写进方案里。方案写清：分几步、每步谁来做、会改动或发送什么、需要老板确认的地方；"
    "最后请老板确认是否按方案执行。\n\n老板的要求："
)

# E2（英文客户实测）：英文 / 马来语提问时固定说明用对方的语言——说明是中文、用户的话是英文，模型常照中文答。同样不含风控
# 关键词（英文 large amount / special approval / contract / quote / payment…·马来语 jumlah besar / kontrak /bayar…）与
# 记忆信号词（锁 test_e2_reply_lang）。中文提问 / 判不出 = PLAN_PREFIX 原句（逐字不变）。
PLAN_PREFIX_I18N = {
    "en": ("[Plan first] The boss turned on \"Plan first\": this turn only produces an execution plan and does not "
           "carry anything out. You may look up the information you need first; actions that would change data, "
           "create files, send anything to outside parties or involve money will be stopped by the system this turn, "
           "so put them in the plan instead. The plan should say clearly: how many steps, who does each step, what "
           "will be changed or sent, and where the boss needs to confirm; finally ask the boss whether to carry out "
           "the plan.\n\nThe boss's request: "),
    "ms": ("[Pelan dahulu] Bos telah menghidupkan \"Pelan dahulu\": giliran ini hanya menghasilkan pelan pelaksanaan "
           "tanpa melaksanakan apa-apa. Anda boleh menyemak maklumat yang diperlukan dahulu; tindakan yang akan "
           "mengubah data, menjana fail, menghantar sesuatu kepada pihak luar atau melibatkan wang akan dihalang oleh "
           "sistem pada giliran ini, jadi masukkan tindakan itu ke dalam pelan. Pelan perlu menyatakan dengan jelas: "
           "berapa langkah, siapa melakukan setiap langkah, apa yang akan diubah atau dihantar, serta bahagian yang perlu "
           "disahkan oleh bos; akhir sekali tanya bos sama ada mahu melaksanakan pelan ini.\n\nPermintaan bos: "),
}
# 所有语种的「先出方案」固定说明（route_guard.own_words 据此剥掉——说明不是用户说的话）
PLAN_PREFIXES = (PLAN_PREFIX, *PLAN_PREFIX_I18N.values())

BLOCKED = {
    "plan_only": True,
    "error": "现在是「先出方案」模式：这一步本轮不会执行。请把它写进方案（做什么、改动或发送什么、由谁做），"
             "等老板点「按方案执行」后再办。",
}


def active() -> bool:
    return bool(PLAN_ONLY.get())


# 「AI 同事调教试验场」：试问也走「先出方案」同一道工具闸（只放行查询·改数据 / 出文件 / 对外发送一律拦下），只是开头换
# 成「请直接回答」——main 发 plan_only=True + 消息以 TRIAL_MARK 开头。旧版同事不认这个标记 → 照旧按先出方案办（同样只读）。
TRIAL_MARK = "【试验场试问】"
TRIAL_PREFIX = (
    "【试验场】老板在「试验场」里试问效果：请像平时一样直接回答下面的问题。"
    "本轮系统只放行查询；会改动数据、生成文件、对外发送或涉及金额的操作会被拦下——遇到这类要求，说清你会怎么办即可。\n\n"
)


def begin(plan_only: bool, message: str) -> str:
    """入口调用：登记本轮模式；开着则返回加了固定说明的消息，否则原样返回。"""
    PLAN_ONLY.set(bool(plan_only))
    if not plan_only:
        return message
    if (message or "").startswith(TRIAL_MARK):
        return TRIAL_PREFIX + message[len(TRIAL_MARK):]
    return _plan_prefix(message) + (message or "")


def _plan_prefix(message: str) -> str:
    """按用户这句话的语种选固定说明（E2）：中文 / 判不出 → PLAN_PREFIX 原句。永不抛。"""
    try:
        from poc_pharma.shared.turn_lang import judge, words_of
        return PLAN_PREFIX_I18N.get(judge(words_of(message)), PLAN_PREFIX)
    except Exception:  # noqa: BLE001
        return PLAN_PREFIX


def guard(tool_name: str) -> dict[str, Any] | None:
    """工具分发前：先出方案模式下非只读工具 → 拦截话术 dict（与 rbac.guard 同形）；否则 None。"""
    if not PLAN_ONLY.get():
        return None
    if tool_name in _PASS:
        return None
    from poc_pharma.shared.tool_risk import tier_of
    if tier_of(tool_name) == "read":
        return None
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision("plan_only_blocked", tool=tool_name)
    except Exception:  # noqa: BLE001 留痕失败不影响拦截
        pass
    return dict(BLOCKED)
