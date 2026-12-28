"""报价单「本单特批折扣」的审批闸与折扣计算（英文客户批）。

起因（中央英文实测·审批单 #55）：「Sample Trading wants another 5% off this order. Please approve it as a special case」
批准后自动续办，接手的同事知道已批（E1 的说明），但系统里根本没有「这一单再打 N 折」的执行路径——它只能心算一个折后价，
被「没查工具就报数」的兜底换成固定话术。现在：generate_quotation 多一个可选参数 special_discount_pct（只作用于这一张单、
不改任何价格表），由本模块决定能不能用：

放行（按顺序）：
① 本轮已获批准（approval_turn_note：同事入口核销 / 额度内自动通过记下的那一笔），**批的那句话写着的折扣恰好就是这个数**
   （shared.order_discount.covers）；记下的是续办轮入口只读认出的（还没核销）→ 这里先核销那张单（consume_approved·只此一次）；
② 本工具自己建的那张单（同一句结构化任务句）→ 核销放行一次（入口风控没拦到的那种）；
③ 同一会话里批过、还没出成单（例如折后低于出厂价又走了一次毛利审批，毛利单批完回来续办）→ 认那次批准（7 天·出单即作废）；
   **一张审批单只出一张折扣单**：哪条路放行的都一样——出成单那一刻记下这张单号用掉了（本轮进程内 + 缓存库 8 天），之后
   同一单号（本轮再调一次 / 核销后 10 分钟放行窗里同一句）一律不再放行；放行窗正指着这张单就关掉（老板后来批的新单才核
   销得到）。毛利闸 / 额度闸自己的放行窗不受影响（只关指着这张折扣单的窗）；
④ 老板本人（不经开放接口 / AI 工具接入）→ 直办（与改价「老板直办」、毛利闸老板照出单同一口径）；
⑤ 老板给了「让价幅度」额度（quota_items.discount_pct）且这次在额度内 → 直办（同改价工具）。
其余 → 不出单、建审批单（approval_gate.submit·agent=sales·超额度带 measure 走逐级审批），回「已提交审批单 #N」。

打完折的行价照样过毛利闸（margin_gate 一字不改·调用方喂折后单价）与单笔成交额度（折后合计）；受管制品在 lookup_price 已是
null、根本进不到这里（价格红线先于一切）。单子任务句不带任何价格（只有客户、品名 / 编号、数量与折扣）。
"""
from __future__ import annotations

import contextvars
import json
import os
from typing import Any

from poc_pharma.shared import doc_lang, money
from poc_pharma.shared.order_discount import covers

PCT_MIN_EXCL = 0.0
PCT_MAX_EXCL = 100.0
GRANT_TTL = 7 * 86400          # 「批过、还没出成单」记多久（与 consume_approved 只认 7 天内批的单同一个数）
_GRANT_KEY = "quote:disc_grant:"
USED_TTL = 8 * 86400           # 「这张审批单已经出过折扣单」记多久（长过 consume_approved 认的 7 天）
_USED_KEY = "quote:disc_used:"
_USED: contextvars.ContextVar[frozenset[int]] = contextvars.ContextVar("qk_disc_used", default=frozenset())
TASK_HEAD_ZH = "【报价单特批折扣】"

_T: dict[str, dict[str, str]] = {
    "bad_pct": {
        "zh": "本单特批折扣要写成 0 到 100 之间的百分比（比如再让 5% 就写 5），这次给的是「{v}」",
        "en": "The special discount for this quotation must be a percentage between 0 and 100 (for another 5% off, use 5); "
              "got “{v}”",
        "ms": "Diskaun khas untuk sebut harga ini mesti peratusan antara 0 dan 100 (untuk diskaun tambahan 5%, guna 5); "
              "yang diberi ialah “{v}”",
    },
    "ticket": {
        "zh": "这一单特批再让 {pct}%，须经老板审批后才能出；已提交审批单 #{t}，老板批准后我会自动继续办，不用再发一遍。",
        "en": "An extra {pct}% off this quotation needs the owner's approval before it can be issued. I've submitted "
              "approval #{t}; once the owner approves it I'll continue automatically — no need to send it again.",
        "ms": "Diskaun tambahan {pct}% untuk sebut harga ini perlu kelulusan pemilik sebelum boleh dikeluarkan. Saya telah "
              "menghantar permohonan kelulusan #{t}; sebaik sahaja pemilik meluluskannya saya akan teruskan secara "
              "automatik — tidak perlu hantar semula.",
    },
    "ticket_chain": {
        "zh": "这一单特批再让 {pct}%，须经审批后才能出；已提交审批单 #{t}，审批通过后我会自动继续办，不用再发一遍。",
        "en": "An extra {pct}% off this quotation needs approval before it can be issued. I've submitted approval #{t}; "
              "once it's approved I'll continue automatically — no need to send it again.",
        "ms": "Diskaun tambahan {pct}% untuk sebut harga ini perlu kelulusan sebelum boleh dikeluarkan. Saya telah "
              "menghantar permohonan kelulusan #{t}; sebaik sahaja ia diluluskan saya akan teruskan secara automatik — "
              "tidak perlu hantar semula.",
    },
    "gate_off": {
        "zh": "这一单特批再让 {pct}%，须经老板审批；当前审批门已关闭，请老板本人来出单。",
        "en": "An extra {pct}% off this quotation needs the owner's approval; the approval gate is currently switched off, "
              "so please ask the owner to issue it in person.",
        "ms": "Diskaun tambahan {pct}% untuk sebut harga ini perlu kelulusan pemilik; pintu kelulusan sedang dimatikan, "
              "jadi sila minta pemilik sendiri mengeluarkannya.",
    },
    "no_chat": {
        "zh": "这一单特批再让 {pct}%，须经老板审批；这次请求认不出来源会话，没法提交审批单——请在对话里重新发起，或请老板本人来出单。",
        "en": "An extra {pct}% off this quotation needs the owner's approval, but I can't tell which conversation this "
              "request came from, so I can't submit an approval request — please start it again in the chat, or ask "
              "the owner to issue it in person.",
        "ms": "Diskaun tambahan {pct}% untuk sebut harga ini perlu kelulusan pemilik, tetapi saya tidak dapat mengenal "
              "pasti perbualan asal permintaan ini, jadi saya tidak boleh menghantar permohonan kelulusan — sila mulakan "
              "semula dalam perbualan, atau minta pemilik sendiri mengeluarkannya.",
    },
    "error": {
        "zh": "这一单特批再让 {pct}%，须经老板审批，但审批单没建起来（{err}），请稍后再试。",
        "en": "An extra {pct}% off this quotation needs the owner's approval, but the approval request couldn't be "
              "created ({err}). Please try again later.",
        "ms": "Diskaun tambahan {pct}% untuk sebut harga ini perlu kelulusan pemilik, tetapi permohonan kelulusan tidak "
              "dapat dibuat ({err}). Sila cuba lagi kemudian.",
    },
    "applied": {
        "zh": "本单特批折扣 {pct}%{by}：原价合计 {orig}，特批折扣 -{amt}，折后合计 {total}。只作用于这一张报价单，价格表没有改动。",
        "en": "Special discount of {pct}% on this quotation{by}: original total {orig}, special discount -{amt}, "
              "total after discount {total}. It applies to this quotation only; no price list was changed.",
        "ms": "Diskaun khas {pct}% untuk sebut harga ini{by}: jumlah asal {orig}, diskaun khas -{amt}, jumlah selepas "
              "diskaun {total}. Ia untuk sebut harga ini sahaja; tiada senarai harga diubah.",
    },
    "by_ticket": {"zh": "（审批单 #{t} 已批准）", "en": " (approval #{t} granted)", "ms": " (kelulusan #{t} diberi)"},
    "by_boss": {"zh": "（老板本人直接办）", "en": " (issued directly by the owner)", "ms": " (dikeluarkan terus oleh pemilik)"},
    "by_quota": {"zh": "（在你的让价额度内）", "en": " (within your discount limit)", "ms": " (dalam had diskaun anda)"},
}
# 单子任务句（老板在审批台看到的那一行 + 批准后原句重发给 Aria 的那一句）：带「特批 / special approval / kelulusan khas」
# ——续办重发时同事入口风控照样拦下、先核销这张单（approval_turn_note 记下已批），Aria 再带同一个折扣重新出单
_TASK: dict[str, str] = {
    "zh": TASK_HEAD_ZH + "给客户 {who}出报价单：{lines}，这一单特批再让 {pct}%（只作用于这一张报价单，不改价格表）",
    "en": "[Quotation special discount] Special approval: quotation for customer {who}: {lines}; extra {pct}% off this "
          "quotation only (no price list change)",
    "ms": "[Diskaun khas sebut harga] Kelulusan khas: sebut harga untuk pelanggan {who}: {lines}; diskaun tambahan {pct}% "
          "untuk sebut harga ini sahaja (senarai harga tidak diubah)",
}
_REASON = "报价单特批折扣须经老板审批"   # 单子上存、老板看的那一行（中文·与毛利闸 / 额度闸同口径）


def t(key: str, lang: str, **kw: Any) -> str:
    s = doc_lang.pick(_T[key], lang)
    return s.format(**kw) if kw else s


def pct_text(pct: float) -> str:
    return f"{float(pct):g}"


def parse_pct(v: Any) -> float | None:
    """模型给的折扣数 → 0 < x < 100 的百分比（两位小数）；没给 / 0 → None（不打折）；坏值抛 ValueError。"""
    if v is None or v == "" or isinstance(v, bool):
        if isinstance(v, bool):
            raise ValueError(str(v))
        return None
    s = str(v).strip().rstrip("%％").strip()
    f = float(s)
    if f != f or f in (float("inf"), float("-inf")):
        raise ValueError(s)
    if f == 0:
        return None
    if not (PCT_MIN_EXCL < f < PCT_MAX_EXCL):
        raise ValueError(s)
    return round(f, 2)


def discounted(unit_price: float, pct: float) -> float:
    """折后单价（不取整·毛利闸按真实值比）。"""
    return float(unit_price) * (1 - float(pct) / 100.0)


def totals(original_total: float, pct: float) -> dict[str, float]:
    """原价合计 / 折扣额（两位小数）/ 折后合计＝原价合计 − 折扣额（三个数在单据上对得上）。"""
    orig = round(float(original_total), 2)
    amt = round(orig * float(pct) / 100.0, 2)
    return {"original_total": orig, "discount_amount": amt, "total": round(orig - amt, 2)}


def applied_note(pct: float, tt: dict[str, float], lang: str, *, ticket: int | None, how: str) -> str:
    if how == "approved" and ticket:
        by = t("by_ticket", lang, t=int(ticket))
    elif how == "boss":
        by = t("by_boss", lang)
    elif how == "quota":
        by = t("by_quota", lang)
    else:
        by = ""
    return t("applied", lang, pct=pct_text(pct), by=by, orig=money.fmt(tt["original_total"]),
             amt=money.fmt(tt["discount_amount"]), total=money.fmt(tt["total"]))


def task_text(*, customer_id: str, customer_name: str, lines: list[tuple[str, str, Any]], pct: float, lang: str) -> str:
    """审批单任务句（不带任何价格）：客户 + 每一行「品名（编号）× 数量」+ 折扣。"""
    sep = "、" if lang == "zh" else ", "
    who = (f"{customer_id}（{customer_name}）" if lang == "zh" else f"{customer_name} ({customer_id})") \
        if customer_id else customer_name
    parts = []
    for pid, name, qty in lines:
        nm = str(name or pid or "")
        tag = f"（{pid}）" if lang == "zh" else f" ({pid})"
        parts.append(f"{nm}{tag if pid and pid != nm else ''}×{qty}")
    return doc_lang.pick(_TASK, lang).format(who=who, lines=sep.join(parts), pct=pct_text(pct))


def _chat_id() -> str:
    try:
        from poc_pharma.shared.kb_tool import current_chat_id
        return current_chat_id.get() or ""
    except Exception:  # noqa: BLE001
        return ""


def _actor_role() -> str:
    try:
        from poc_pharma.shared import rbac
        subj = rbac.subject_key()
        return rbac.role_of(subj) if subj else ""
    except Exception:  # noqa: BLE001
        return ""


def _via_api(chat_id: str) -> bool:
    """经开放接口 / AI 工具接入进来的会话（同改价工具：不享受老板直办与额度内直办）。判不了 → 按字面认（宁可多审一次）。"""
    try:
        from poc_pharma.shared import open_api_keys
        return open_api_keys.key_of_chat(chat_id) is not None
    except Exception:  # noqa: BLE001
        return ":sys:api" in str(chat_id or "")


def _log(event: str, **kw: Any) -> None:
    try:
        from poc_pharma.shared.observability import log_decision
        log_decision(event, **kw)
    except Exception:  # noqa: BLE001
        pass


def cust_key(customer_id: str, customer_name: str) -> str:
    return (str(customer_id or "").strip() or str(customer_name or "").strip()).lower()[:120]


async def _redis() -> Any:
    from poc_pharma.shared.webauth import _get_redis
    return await _get_redis()


async def grant_set(chat_id: str, cust: str, pct: float, ticket: int) -> None:
    """记下「这一会话、这位客户、这个折扣批过了」（出单即作废·7 天）。写不进只是少一层便利，绝不抛。"""
    if not chat_id or not ticket:
        return
    try:
        r = await _redis()
        await r.set(_GRANT_KEY + chat_id, json.dumps({"cust": cust, "pct": float(pct), "ticket": int(ticket)}),
                    ex=GRANT_TTL)
    except Exception:  # noqa: BLE001
        pass


async def grant_get(chat_id: str, cust: str, pct: float) -> int:
    """同一会话里批过、还没出成单、客户与折扣都一样 → 那张单号；否则 0。读不了 → 0（照常走审批）。"""
    if not chat_id:
        return 0
    try:
        r = await _redis()
        raw = await r.get(_GRANT_KEY + chat_id)
        if not raw:
            return 0
        g = json.loads(raw.decode() if isinstance(raw, (bytes, bytearray)) else str(raw))
        if str(g.get("cust") or "") != cust or abs(float(g.get("pct") or 0) - float(pct)) > 1e-6:
            return 0
        return int(g.get("ticket") or 0)
    except Exception:  # noqa: BLE001
        return 0


async def grant_clear(chat_id: str) -> None:
    """出成单了 → 这次批准用掉（一张审批单只办一次）。"""
    if not chat_id:
        return
    try:
        r = await _redis()
        await r.delete(_GRANT_KEY + chat_id)
    except Exception:  # noqa: BLE001
        pass


async def used(ticket: int) -> bool:
    """这张审批单是不是已经放行出过一张折扣单（一张单只出一张）。本轮进程内记过 / 缓存库记过 → True；
    缓存库读不了 → 只看本轮的（跨轮要靠缓存库里的放行窗才放得了，缓存库不通时那条路本来就不通）。"""
    if not ticket:
        return False
    if int(ticket) in _USED.get():
        return True
    try:
        r = await _redis()
        return bool(await r.get(_USED_KEY + str(int(ticket))))
    except Exception:  # noqa: BLE001
        return False


async def mark_used(chat_id: str, ticket: int) -> None:
    """出成单了 → 这张审批单用掉：本轮记一笔、缓存库记 8 天、「批过还没出成单」作废、放行窗正指着它就关掉。绝不抛。"""
    if not ticket:
        return
    try:
        _USED.set(_USED.get() | {int(ticket)})
    except Exception:  # noqa: BLE001
        pass
    try:
        r = await _redis()
        await r.set(_USED_KEY + str(int(ticket)), "1", ex=USED_TTL)
    except Exception:  # noqa: BLE001
        pass
    await grant_clear(chat_id)
    try:
        from poc_pharma.shared import approval_gate
        await approval_gate.close_grace(chat_id, int(ticket))
    except Exception:  # noqa: BLE001
        pass


async def _consume_fresh(chat_id: str, text: str) -> int:
    """核销「这句话」批过的单，返回单号（0 = 没有）。放行窗命中、但窗指着的那张已经出过折扣单 → 关窗再查库：
    老板后来又批的同一句新单（还没核销）才核销得到；没有就 0。"""
    from poc_pharma.shared import approval_gate
    ok = await approval_gate.consume_approved(chat_id, text)
    if not ok:
        return 0
    tid = int(ok.get("ticket_id") or 0)
    if not ok.get("grace"):
        return tid
    if not await approval_gate.grace_matches(chat_id, text):
        return 0
    if not await used(tid):
        return tid
    await approval_gate.close_grace(chat_id, tid)
    ok2 = await approval_gate.consume_approved(chat_id, text)
    if not ok2 or ok2.get("grace"):
        return 0
    return int(ok2.get("ticket_id") or 0)


async def _note_ticket(chat_id: str, pct: float) -> int:
    """① 本轮已获批准、批的那句话明说的折扣就是这个数 → 单号；记下的还没核销 → 先核销（只此一次）。这张单已经出过折扣单 → 0。"""
    try:
        from poc_pharma.shared import approval_turn_note
        note = approval_turn_note.current()
        if not note or not covers(note.get("text"), pct):
            return 0
        tid = int(note.get("ticket") or 0)
        if not tid:
            return 0
        if note.get("consumed"):
            return 0 if await used(tid) else tid
        got = await _consume_fresh(chat_id, str(note.get("text") or ""))
        return 0 if (not got or await used(got)) else got
    except Exception:  # noqa: BLE001
        return 0


async def gate(pct: float, *, customer_id: str, customer_name: str, lines: list[tuple[str, str, Any]],
               lang: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """(拦截回执 | None, 放行信息 {"ticket": 单号或 None, "how": approved / boss / quota})。
    拦截回执非 None → 调用方不出单、原样返回（形状同毛利闸：{"status": "needs_approval", "ticket", "reply", …}）。"""
    chat_id = _chat_id()
    cust = cust_key(customer_id, customer_name)
    task = task_text(customer_id=customer_id, customer_name=customer_name, lines=lines, pct=pct, lang=lang)
    from poc_pharma.shared import approval_gate
    # ① 本轮已获批准（核销 / 额度内自动通过记下的那一笔），批的那句话写着同一个折扣
    tid = await _note_ticket(chat_id, pct)
    if not tid:
        # ② 本工具自己建的那张单（同一句）→ 核销放行一次（窗指着已出过折扣单的那张 → 不认）
        try:
            got = await _consume_fresh(chat_id, task)
            tid = 0 if (not got or await used(got)) else got
        except Exception:  # noqa: BLE001
            tid = 0
    if tid:
        await grant_set(chat_id, cust, pct, tid)
        _log("quote_special_discount_approved", ticket=tid, pct=pct)
        return None, {"ticket": tid, "how": "approved"}
    # ③ 批过、还没出成单（中途又走了一次毛利审批等）
    g = await grant_get(chat_id, cust, pct)
    if g and not await used(g):
        _log("quote_special_discount_granted", ticket=g, pct=pct)
        return None, {"ticket": g, "how": "approved"}
    via_api = _via_api(chat_id)
    # ④ 老板本人直办
    if _actor_role() == "boss" and not via_api:
        _log("quote_special_discount_boss", pct=pct)
        return None, {"ticket": None, "how": "boss"}
    # ⑤ 老板给了让价额度、在额度内 → 直办（同改价工具 price_admin）
    q: dict[str, Any] | None = None
    try:
        from poc_pharma.shared import quota_gate
        q = await quota_gate.price_quota({"item": "discount_pct", "value": float(pct)})
    except Exception:  # noqa: BLE001 - 额度判不了 = 照常审批（不放松）
        q = None
    if q is not None and q.get("status") == "pass" and not via_api:
        _log("quote_special_discount_quota", pct=pct, limit=q.get("limit"), source=q.get("source"))
        return None, {"ticket": None, "how": "quota"}
    over = bool(q is not None and q.get("status") == "needs_approval")
    p = pct_text(pct)
    base: dict[str, Any] = {"status": "needs_approval", "doc": "报价单", "special_discount_pct": float(pct)}
    if os.getenv("APPROVAL_GATE", "1") == "0":
        return {**base, "reply": t("gate_off", lang, pct=p)}, {}
    if not chat_id:
        return {**base, "reply": t("no_chat", lang, pct=p)}, {}
    from poc_pharma.shared import quota_gate as _qg
    try:
        _qg.reset_route_note()
        kw: dict[str, Any] = {"measure": q["measure"]} if q is not None and q.get("measure") else {}
        ticket = await approval_gate.submit(chat_id, "sales", task, _REASON, **kw)
    except approval_gate.NoEnterpriseError:
        hint = approval_gate.local_text("no_enterprise", lang) if lang != "zh" else approval_gate.NO_ENTERPRISE_HINT
        return {**base, "reply": hint}, {}
    except PermissionError:
        hint = approval_gate.local_text("readonly", lang) if lang != "zh" else approval_gate.READONLY_HINT
        return {**base, "reply": hint}, {}
    except Exception as exc:  # noqa: BLE001
        return {**base, "status": "error", "reply": t("error", lang, pct=p, err=type(exc).__name__)}, {}
    _log("quote_special_discount_ticket", ticket=int(ticket), pct=pct, over=over)
    if over and q is not None:
        return {**base, "ticket": ticket, "quota": {"item": q.get("item"), "value": q.get("value"), "limit": q.get("limit")},
                "reply": _qg.over_reply(q, ticket, what="让价")}, {}
    key = "ticket_chain" if _qg.chained() else "ticket"
    return {**base, "ticket": ticket, "reply": t(key, lang, pct=p, t=ticket)}, {}


__all__ = ["GRANT_TTL", "TASK_HEAD_ZH", "USED_TTL", "applied_note", "cust_key", "discounted", "gate", "grant_clear", "grant_get",
           "grant_set", "mark_used", "parse_pct", "pct_text", "task_text", "totals", "used"]
