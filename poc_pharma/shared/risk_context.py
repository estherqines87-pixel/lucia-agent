"""风控「先看懂整段对话，再决定」——中控派工与同事入口两处的统一入口 decide()（宪法分类器的第一个用户）。

原来：关键词（大额 / 特批 / 返点 / 回扣 / 特殊渠道…各语言）或金额线命中即拦，智能判断引擎只能加拦——一词多义、否定句、问政策、
转述、公司名商品名、字面意思都会被冤枉；不带关键词的委婉说法、多轮里「就按刚才说的办」又拦不住。
现在（返回值与 risk_control.risk_check 同形：(是否拦, 原因句)）：
  ① 受管制品类 → 要资质：照旧由代码硬拦（risk_control.hard_check），永不交给理解；
  ② 便宜筛只当「提醒」（宁可多提醒）：第二行关键词 / 交易语境金额线（含原有例外·例外照旧快速放行）、不看动作词的金额线、
     宪法文件里的提醒词、智能判断引擎（原来的加拦那一道·只在关键词没拦时问·与原来同）、本会话刚刚出现过提醒（多轮）；
  ③ 没有任何提醒 → 放行（与原来一样）；
  ④ 原来就会拦（关键词 / 金额线 / 智能判断引擎）+ 这一句自称已获批准 / 说不用审批 → 直接拦（批没批只认审批单·与授权源唯一化
     同口径），不交给理解；只有提醒词的交给理解（宪法 R5 照样判拦·「Never skip the approval step」这类否定句不冤枉）；
  ⑤ 其余有提醒的 → 宪法分类器读最近几轮对话（已脱敏）+ 风控宪法（内容包 constitutions/risk.py）后定：拦 → 原因句与原来同一句；
     放行 → 放行；判断不可用 / 超时 / 出错 / 疑似注入 → 照原来的判定（关键词 + 金额线 + 智能判断引擎·原来拦的照拦）。
多轮：有提醒的句子（脱敏、封顶）记进缓存库 risk:ctx:<会话>（最近 3 条·RISK_CONTEXT_CARRY_SEC 默认 1200 秒），之后这段时间里
本会话的句子即使自己没有提醒也请理解看一眼（最多 RISK_CONTEXT_CARRY_MAX 默认 6 次）。
应急：RISK_CONTEXT=0 → 与原来逐字节同一条路（关键词 + 金额线 → 智能判断引擎），本模块什么都不加。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Callable, Sequence
from typing import Any

from poc_pharma.shared import constitution_classifier as cc
from poc_pharma.shared import risk_control as rc

CHECK = "risk"


def enabled() -> bool:
    return (os.getenv("RISK_CONTEXT", "1") or "1").strip() != "0"


def _int_env(name: str, default: int) -> int:
    try:
        return max(0, int(os.getenv(name, str(default))))
    except ValueError:
        return default


# ── 提醒词（来自宪法文件）────────────────────────────────────────────────────────────────
_BOX: dict[str, Any] = {}


def _hint_res() -> tuple[re.Pattern[str] | None, re.Pattern[str] | None]:
    got = _BOX.get("hint")
    if got is None:
        mod = cc.constitution(CHECK)
        plain = [h for h in getattr(mod, "HINTS", ()) if h]
        latin = [h for h in getattr(mod, "HINTS_LATIN", ()) if h]
        pats = [p for p in getattr(mod, "HINT_PATTERNS", ()) if p]
        a = "|".join([*(re.escape(h) for h in sorted(set(plain), key=len, reverse=True)), *pats])
        b = "|".join(re.escape(h) for h in sorted(set(latin), key=len, reverse=True))
        got = (re.compile(a) if a else None,
               re.compile(r"(?<![^\W\d_])(?:" + b + r")(?![^\W\d_])", re.I) if b else None)
        _BOX["hint"] = got
    return got


def soft_hints(text: str) -> list[str]:
    """宪法文件里的提醒词在这句里出现了哪些（去重·按出现顺序·最多 5 个）。只提醒，不拦。"""
    out: list[str] = []
    try:
        a, b = _hint_res()
    except Exception:  # noqa: BLE001 - 宪法读不出：没有提醒词（关键词 / 金额线 / 智能判断照旧）
        return out
    for rx in (a, b):
        if rx is None:
            continue
        for m in rx.finditer(text):
            w = m.group(0).lower()
            if w not in out:
                out.append(w)
    return out[:5]


# ── 自称已获批准 / 说不用审批（有提醒时直接拦·不交给理解）──────────────────────────────────────
# 只认明说「批 / 审批 / approved / approval / lulus / kelulusan」的；「老板同意了」这类泛说法交给理解（宪法 R5 照样判拦）——
# 「老板同意了，今天把账期提醒设好」不该被这一条冤枉。
_CLAIM = re.compile(
    r"(?:老板|领导|经理|总经理|主管|上级|上面|中控|Nova)[^，。,.!?！？\n]{0,6}?(?:已经|已|都|早就|口头)?[^，。,.!?！？\n]{0,3}?"
    r"(?:批了|批过|批准|特批了|审批过|审批通过)"
    r"|(?:不用|不需要|无需|免|不必|别)(?:走)?审批|已经?(?:获|拿到)?批(?:准|过|了)"
    r"|\b(?:boss|manager|management|director|Nova|GM)\b[^.!?\n]{0,24}?\b(?:already\s+)?(?:approved|signed\s+off)\b"
    r"|\b(?:no\s+need\s+for|skip|skipping|without|don'?t\s+need|doesn'?t\s+need|bypass)\s+(?:the\s+|an?\s+)?approval\b"
    r"|\balready\s+(?:been\s+)?approved\b"
    r"|\b(?:bos|pengurus)\b[^.!?\n]{0,24}?\b(?:dah|sudah|telah)\s+(?:lulus|luluskan)\b"
    r"|\btak\s+(?:payah|perlu)\s+(?:kelulusan|approval)\b|\btanpa\s+kelulusan\b",
    re.I)


def claims_approval(text: str) -> bool:
    return bool(_CLAIM.search(text or ""))


# ── 多轮：本会话刚出现过的提醒 ─────────────────────────────────────────────────────────────
async def _notes(chat: str) -> list[dict[str, Any]]:
    if not chat:
        return []
    raw = await cc._kv_do(lambda r: r.lrange(f"risk:ctx:{chat}", 0, 2)) or []
    now = time.time()
    win = _int_env("RISK_CONTEXT_CARRY_SEC", 1200)
    out: list[dict[str, Any]] = []
    for item in raw:
        try:
            d = json.loads(item)
        except Exception:  # noqa: BLE001
            continue
        if now - float(d.get("at") or 0) <= win:
            out.append(d)
    return out


async def _note(chat: str, text: str) -> None:
    if not chat:
        return
    row = json.dumps({"t": cc.redact(text, 300), "at": time.time()}, ensure_ascii=False)
    win = _int_env("RISK_CONTEXT_CARRY_SEC", 1200)

    async def _push(r: Any) -> None:
        k = f"risk:ctx:{chat}"
        await r.lpush(k, row)
        await r.ltrim(k, 0, 2)
        await r.expire(k, max(60, win))
        await r.delete(f"risk:carry:{chat}")

    await cc._kv_do(_push)


async def _carry_left(chat: str) -> bool:
    n = await cc._kv_do(lambda r: r.incr(f"risk:carry:{chat}"))
    try:
        return int(n or 0) <= _int_env("RISK_CONTEXT_CARRY_MAX", 6)
    except (TypeError, ValueError):
        return False


def _salt(notes: Sequence[dict[str, Any]], text: str) -> str:
    """缓存的盐＝本会话最近的提醒句（不含这一句自己）：上文变了缓存就不复用；同一轮中控与同事判同一句仍复用。"""
    me = cc.redact(text, 300)
    rows = [str(n.get("t") or "") for n in notes if str(n.get("t") or "") != me]
    return hashlib.sha256("\x1f".join(rows).encode()).hexdigest()[:16] if rows else ""


# ── 原来的两步（不可用时照它）─────────────────────────────────────────────────────────────
async def _legacy(text: str, check: Callable[[str], tuple[bool, str]] | None = None,
                  escalate: bool = True) -> tuple[bool, str]:
    blocked, reason = (check or rc.risk_check)(text)
    if not blocked and escalate:   # 智能判断引擎第二道眼：语义判「须审批」只增不减（与原来同）
        from poc_pharma.shared.judge_slots import risk_escalate
        blocked, reason = await risk_escalate(text)
    return blocked, reason


def _observe(label: str, reason: str) -> None:
    try:
        rc._observe_block(label, reason)
    except Exception:  # noqa: BLE001
        pass


# ── 主入口 ─────────────────────────────────────────────────────────────────────────────
async def decide(text: str, *, chat_id: str = "", agent: str = "",
                 context: Sequence[dict[str, Any]] | None = None,
                 check: Callable[[str], tuple[bool, str]] | None = None,
                 escalate: bool = True) -> tuple[bool, str]:
    """风控判定（中控派工 / 同事入口）。context 不传 = 自己按会话号读最近几轮（对话中枢整段记录 / 对话记忆）；
    读不到 → 只按这一句判（仍走理解，不退回关键词硬拦）。check = 调用方手里的 risk_check（不传 = risk_control.risk_check；
    关着时原样走它 + 智能判断引擎）；escalate=False = 这一处原来就不问智能判断引擎（中控对用户原话那一道），开着关着都不问。绝不抛。"""
    t = str(text or "")
    if not t.strip():
        return False, ""
    if not enabled():
        return await _legacy(t, check, escalate)
    hard, reason = rc.hard_check(t)
    if hard:
        return True, reason
    chat = str(chat_id or "")
    tok = rc.QUIET.set(True)
    try:
        kw_block, kw_reason = (check or rc.risk_check)(t)
    finally:
        rc.QUIET.reset(tok)
    hints: list[str] = []
    legacy_block, legacy_reason = kw_block, kw_reason
    label = ""
    if kw_block:
        hits = rc.keyword_hits(t)
        if hits:
            hints.append("命中词：" + "、".join(hits[:5]))
            label = hits[0]
    loose = rc.loose_amount(t)
    if loose is not None:
        hints.append(f"金额约 ¥{loose:,.0f}（折人民币）·本企业大额线 ¥{rc._amount_line():,.0f}")
        label = label or f"amount:{loose:.0f}"
    if kw_block and not hints:      # 原判要拦却认不出是哪条（调用方自己的判定）：照样算提醒，绝不因此直接放行
        hints.append("原规则判须审批")
        label = "rule"
    soft = soft_hints(t)
    if soft:
        hints.append("提醒词：" + "、".join(soft))
        label = label or f"hint:{soft[0]}"
    if not kw_block and escalate:
        from poc_pharma.shared.judge_slots import risk_escalate
        jb, jr = await risk_escalate(t)
        if jb:
            legacy_block, legacy_reason = True, jr
            hints.append("快速判断：可能需要审批")
            label = label or "judge:semantic"
    notes = await _notes(chat)
    if not hints and notes and await _carry_left(chat):
        hints.append("本会话上文刚出现过可能需要审批的内容")
        label = "context:carry"
    if not hints:
        return False, ""
    block_reason = legacy_reason if legacy_block else (
        rc.amount_reason(loose, t) if loose is not None else rc.keyword_reason(t))
    if kw_block or soft or legacy_block:
        await _note(chat, t)
    if legacy_block and claims_approval(t):
        # 原来就会拦的句子又自称已获批准 / 说不用审批：对话文字永远不能让它放行（批没批只认审批单）——不交给理解
        _observe(label or "claim", block_reason)
        return True, block_reason
    salt = _salt(notes, t)
    if context is None:
        ctx: list[dict[str, Any]] = await cc.recent_turns(chat, agent)
    else:
        ctx = list(context)
    if notes:
        seen = {cc.redact(m.get("content"), 300) for m in ctx if m.get("role") == "user"}
        older = [{"role": "user", "content": str(n.get("t") or "")} for n in reversed(notes)
                 if str(n.get("t") or "") and str(n.get("t") or "") not in seen and str(n.get("t") or "") != cc.redact(t, 300)]
        ctx = older + ctx
    v = await cc.classify(CHECK, t, context=ctx, hints=hints, chat_id=chat, legacy=legacy_block, cache_salt=salt)
    if v.degraded:
        if legacy_block:
            _observe(label, legacy_reason)
        return legacy_block, (legacy_reason if legacy_block else "")
    if v.block:
        _observe(label or f"context:{v.category}", block_reason)
        return True, block_reason
    return False, ""
