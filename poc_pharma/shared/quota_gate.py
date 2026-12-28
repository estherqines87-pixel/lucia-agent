"""额度闸的工具侧接线（组织架构·③b / ⑤a、第 7.1 节落点）。判定本身在 shared/quota_policy。

三件事：
1. `tool_check` / `price_quota`：工具出单前问一句额度（没设 = 不适用，调用方原路；额度内 = 照办；超了 = 调用方建单）；
2. `doc_gate`：报价单 / 合同（毛利闸之后、出文件之前）超了单笔成交额度 → 不出单、建审批单往上送，返回形状与毛利闸一致；
   **任务句不带出厂价**（只有客户、品名与合计金额）；续办那轮先 consume_approved 核销放行一次（与毛利闸同一套）；
3. `autopass_amount_line`（③b·**按企业开关默认关**）：风控只因**金额线**拦下（任何关键词句永不免）、企业打开了「额度内
   免审批」、发起人有老板设的单笔成交额度且 ≥ 这句话里的金额 → 放行，并照样落一张单（直接 CONSUMED、decided_by 写额度
   来源），留痕与老板批过的一样可查。金额用 risk_control._detect_large_amount 同一个函数（不复制正则）；**风控判定本身
   一字不改**——这里只在「已经拦下」之后多问一句。

永不下放（第 5.4 节）：毛利闸 / 受管制品类 / 出厂价可见性根本不调本模块（锁 test_quota_1112）。
任何意外：tool_check 回「不适用」（= 原来的行为）；autopass 回 None（= 维持拦截·宁严勿松）。

- 本对话的临时破例（额度类）：tool_check 带上当前会话号判；靠破例才放行的那一次先在库里**原子占用**（「只用 1 次」严格），
  占用不成（刚用完 / 到期 / 收回）→ 按没有破例重判；用到的破例记进本轮（内部说明与留痕用·单据与回复里不再注明）；
- ③b 额度内免审批**不认临时破例**（只认老板 / 下发的额度·2 的口径不放宽）；
- 毛利闸被**老板本人**批过的那一单续办时，金额超过发起人的单笔成交额度也不再另起一张额度审批单（老板的批准覆盖额度）：
  只认库里「同一会话刚核销的那张毛利红线单」——放行窗里记的单号 → 库里状态 CONSUMED、红线类、只老板批（legacy）、
  同一份单子（单据类型 + 客户一致）；不从对话文本推断（`_boss_margin_cleared`）。
"""
from __future__ import annotations

import json
import os
from collections.abc import Awaitable, Callable
from typing import Any

from poc_pharma.shared import quota_items as qi
from poc_pharma.shared import quota_policy as qp

AUTOPASS_ITEM = "deal_amount"
AUTOPASS_MARK = "达到大额审批线"          # 风控金额线那句话里才有的字（关键词句、智能判断复核的原因里都没有）
SQL_PENDING_SAME = ("SELECT ticket_id FROM approval_requests "
                    "WHERE chat_id=$1 AND task_text=$2 AND status='PENDING' LIMIT 1")
SQL_MARGIN_TICKET = ("SELECT ticket_id, chat_id, status, route_mode, measure, task_text FROM approval_requests "
                     "WHERE ticket_id=$1")
SQL_AUTOPASS_INSERT = (
    "INSERT INTO approval_requests(chat_id, agent, task_text, reason, status, requester, decided_by, comment, "
    "decided_at, enterprise_id, requester_uid, measure) "
    "VALUES($1,$2,$3,$4,'CONSUMED',$5,$6,'',NOW(),$7,$8,$9::jsonb) RETURNING *")


def _na(item: str, value: Any) -> dict[str, Any]:
    return {"status": qp.NA, "item": item, "value": value, "limit": None, "source": None,
            "measure": {"item": item, "value": value}}


async def active() -> bool:
    """本次请求所在企业设过额度没有（总闸关 / 认不出企业 = 没有）。没有 → 调用方一个数都不用多算。本对话开着临时破例（额度类）
    也算「有」（没有破例数据 → 与原来一样）。"""
    try:
        await qp.maybe_refresh()
        if qp.active():
            return True
        return _exc_here()
    except Exception:  # noqa: BLE001
        return False


def _exc_here() -> bool:
    try:
        from poc_pharma.shared import org_grants
        c = _chat_id()
        return bool(c and org_grants._S["exc"].get(c)) and org_grants.policy_on()
    except Exception:  # noqa: BLE001
        return False


async def tool_check(item: str, value: Any) -> dict[str, Any]:
    """本次请求的发起人在这一项上的额度判定（见 quota_policy.check）。绝不抛：出意外 = 不适用（原来的行为）。带上当前会话号（
    本对话的临时破例）；靠破例才放行的那一次先在库里占用（占不到 → 按没有破例重判）。"""
    try:
        await qp.maybe_refresh()
        chat = _chat_id() or None
        r = qp.check(item, value, chat_id=chat)
        exc = r.pop("exception", None)
        if exc is not None and r.get("status") == qp.PASS:
            from poc_pharma.shared import temp_exceptions
            if await temp_exceptions.claim(exc):
                r["exception_code"] = temp_exceptions.code(exc)
            else:
                r = qp.check(item, value)
                r.pop("exception", None)
        return r
    except Exception as exc_:  # noqa: BLE001
        print(f"[quota-gate] 额度判定失败(按不适用): {type(exc_).__name__}")
        return _na(item, value)


async def price_quota(measure: dict[str, Any] | Callable[[], Awaitable[dict[str, Any] | None]] | None,
                      ) -> dict[str, Any] | None:
    """改价类工具用：本企业没设额度 → None（一句库都不多读）；measure 可以是 dict，也可以是无参 async 函数（只在需要时
    才去读当前价算幅度）；算不出可比的数（没有正常价 / 改完低于出厂价 / 改出厂价……）→ None。否则返回 check 结果。"""
    if measure is None or not await active():
        return None
    m = await measure() if callable(measure) else measure
    if not isinstance(m, dict) or m.get("value") is None or m.get("item") not in qi.WIRED:
        return None
    return await tool_check(str(m["item"]), m["value"])


def reset_route_note() -> None:
    try:
        from poc_pharma.shared import approval_gate
        approval_gate._ROUTE_NOTE.set("")
    except Exception:  # noqa: BLE001
        pass


def chained() -> bool:
    """刚建的单是不是按上级逐级走（submit 把第一级审批人的名字放在 _ROUTE_NOTE·同一个任务里读）。"""
    try:
        from poc_pharma.shared import approval_gate
        return bool(approval_gate._ROUTE_NOTE.get())
    except Exception:  # noqa: BLE001
        return False


def route_tail() -> str:
    """回给发起人的那半句：只老板批的单照旧「老板批准后」；按上级逐级走的单「审批通过后」（审批人不一定是老板）。"""
    return "审批通过后" if chained() else "老板批准后"


# ── 回给发起人的固定句按语种（英文客户批）──────────────────────────────────────────────
# 语种 = 本轮用户原话（approval_gate.reply_lang·判不出 = 中文）；中文一字不变。单子上存的任务句 / 原因仍是中文（老板看）。
# route_tail() 本身不改（crm_writeback 拿它拼中文句子）。
_WHAT_LOCAL = {"让价": {"en": "discount", "ms": "diskaun"},
               "改价幅度": {"en": "price change", "ms": "perubahan harga"},
               "改价": {"en": "price change", "ms": "perubahan harga"}}
_DOC_LOCAL = {"报价单": {"en": "quotation", "ms": "sebut harga"}, "合同": {"en": "contract", "ms": "kontrak"}}
_TAIL_LOCAL = {
    "en": {"boss": "once the owner approves it", "chain": "once it's approved"},
    "ms": {"boss": "sebaik sahaja pemilik meluluskannya", "chain": "sebaik sahaja ia diluluskan"},
}
_QUOTA_LOCAL = {
    "over": {
        "en": "This {what} ({value}) is over your limit ({limit}), so it needs approval. I've submitted approval #{t}; "
              "{tail} I'll continue automatically — no need to send it again.",
        "ms": "{what_cap} ini ({value}) melebihi had anda ({limit}), jadi ia perlu kelulusan. Saya telah menghantar "
              "permohonan kelulusan #{t}; {tail} saya akan teruskan secara automatik — tidak perlu hantar semula.",
    },
    "doc_head": {
        "en": "This order totals {total}, which is over your single-deal limit ({limit}), so the {doc} needs approval "
              "before it can be issued",
        "ms": "Jumlah pesanan ini {total}, melebihi had satu urus niaga anda ({limit}), jadi {doc} ini perlu kelulusan "
              "sebelum boleh dikeluarkan",
    },
    "doc_ok": {
        "en": "{head}. I've submitted approval #{t}; {tail} I'll continue automatically — no need to send it again.",
        "ms": "{head}. Saya telah menghantar permohonan kelulusan #{t}; {tail} saya akan teruskan secara automatik — "
              "tidak perlu hantar semula.",
    },
    "doc_gate_off": {
        "en": "{head}; the approval gate is currently switched off, so please ask the owner to issue it in person.",
        "ms": "{head}; pintu kelulusan sedang dimatikan, jadi sila minta pemilik sendiri mengeluarkannya.",
    },
    "doc_no_chat": {
        "en": "{head}; I can't tell which conversation this request came from, so I can't submit an approval request — "
              "please start it again in the chat, or ask the owner to issue it in person.",
        "ms": "{head}; saya tidak dapat mengenal pasti perbualan asal permintaan ini, jadi saya tidak boleh menghantar "
              "permohonan kelulusan — sila mulakan semula dalam perbualan, atau minta pemilik sendiri mengeluarkannya.",
    },
    "doc_error": {
        "en": "{head}, but the approval request couldn't be created ({err}). Please try again later.",
        "ms": "{head}, tetapi permohonan kelulusan tidak dapat dibuat ({err}). Sila cuba lagi kemudian.",
    },
    "doc_no_enterprise": {"en": "{head}. {hint}", "ms": "{head}. {hint}"},
}


def _lang() -> str:
    """本轮固定回复用的语种（本轮用户原话·判不出 = zh）。"""
    try:
        from poc_pharma.shared import approval_gate
        return approval_gate.reply_lang("")
    except Exception:  # noqa: BLE001
        return "zh"


def _tail_local(lang: str) -> str:
    return _TAIL_LOCAL[lang]["chain" if chained() else "boss"]


def _fmt_local(item: str, v: Any, lang: str) -> str:
    """英 / 马的数：人数不带「人」字（金额 ¥ 与百分比照 quota_items.fmt）。"""
    s = qi.fmt(item, v)
    if s.endswith(" 人"):
        return s[:-2] + (" people" if lang == "en" else " orang")
    return s


def over_reply(q: dict[str, Any], ticket: int, *, what: str) -> str:
    """超了额度、已建单时回给发起人的话（只说他自己的额度，不出现出厂价）。
    E1-2：英文 / 马来语提问 → 对方语言（中文一字不变）。"""
    item = str(q.get("item") or "")
    lang = _lang()
    if lang in ("en", "ms"):
        w = _WHAT_LOCAL.get(what, {}).get(lang) or ("request" if lang == "en" else "permintaan")
        return _QUOTA_LOCAL["over"][lang].format(
            what=w, what_cap=w[:1].upper() + w[1:], value=_fmt_local(item, q.get("value"), lang),
            limit=_fmt_local(item, q.get("limit"), lang), t=ticket, tail=_tail_local(lang))
    return (f"这次{what}{qi.fmt(item, q.get('value'))}，超出你的额度（{qi.fmt(item, q.get('limit'))}），须经审批；"
            f"已提交审批单 #{ticket}，{route_tail()}我会自动继续办，不用再发一遍。")


def _doc_reply(kind: str, lang: str, head: str, **kw: Any) -> str:
    return _QUOTA_LOCAL[kind][lang].format(head=head, **kw)


def _chat_id() -> str:
    try:
        from poc_pharma.shared.kb_tool import current_chat_id
        return current_chat_id.get() or ""
    except Exception:  # noqa: BLE001
        return ""


async def doc_gate(item: str, total: float, *, doc_label: str, customer_id: str, customer_name: str,
                   names: list[str], agent: str = "sales", margin_hit: bool = False,
                   cover: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """报价单 / 合同出文件前的单笔成交额度闸。None = 照出单（没设额度 / 额度内 / 老板 / 刚批过这一单）；否则返回要直接回给 AI
    的 dict（不出单），形状同毛利闸 {"status": "needs_approval", "ticket", "reply", …}。margin_hit：这一单有毛利问题（
    毛利闸这次放行了＝老板刚批过）→ 先看是不是老板本人批的那张毛利红线单的续办。cover：本轮老板本人批过的原话单里写着
    这一单（客户、「报价 / 合同」、每个品与紧跟它的数量）→ 老板的批准覆盖额度，不另起额度单（
    approval_gate.original_covers）；不传 / 对不上 = 与原来一字不差。"""
    try:
        q = await tool_check(item, total)
        if q["status"] != qp.OVER:
            return None
        who = f"{customer_id}（{customer_name}）" if customer_id else customer_name
        task = (f"【{doc_label}审批】给客户 {who}出{doc_label}：{'、'.join(names)}，合计 {qi.fmt(item, total)}"
                "（超出单笔成交额度）")
        chat_id = _chat_id()
        from poc_pharma.shared import approval_gate
        _ok = await approval_gate.consume_approved(chat_id, task)
        if _ok and (not _ok.get("grace") or await approval_gate.grace_matches(chat_id, task)):
            return None                                   # 审批刚通过·续办这一次
        if margin_hit and await _boss_margin_cleared(chat_id, doc_label, who):
            from poc_pharma.shared.observability import log_decision
            log_decision("quota_covered_by_boss", item=item, total=round(float(total), 2), doc=doc_label)
            return None                                   # 老板本人批的毛利红线单续办：老板的批准覆盖额度
        if cover:
            otid = approval_gate.original_covers(**cover)
            if otid:   # 老板本人刚批过的原话单里写着这一单 → 老板的批准覆盖额度（不另起第二张）
                from poc_pharma.shared.observability import log_decision as _ld
                _ld("quota_covered_by_original", ticket=int(otid), item=item, total=round(float(total), 2),
                    doc=doc_label)
                return None
        base: dict[str, Any] = {"status": "needs_approval", "doc": doc_label,
                                "quota": {"item": item, "value": q["value"], "limit": q["limit"]}}
        head = (f"本单合计 {qi.fmt(item, total)}，超出你的单笔成交额度（{qi.fmt(item, q['limit'])}），"
                f"{doc_label}须经审批后才能出")
        lang = _lang()        # E1-2：英文 / 马来语提问 → 回给 AI 转述的这句也用对方语言（中文一字不变）
        loc = lang in ("en", "ms")
        lhead = ""
        if loc:
            doc = _DOC_LOCAL.get(doc_label, {}).get(lang) or ("document" if lang == "en" else "dokumen")
            lhead = _QUOTA_LOCAL["doc_head"][lang].format(total=_fmt_local(item, total, lang),
                                                          limit=_fmt_local(item, q["limit"], lang), doc=doc)
        if os.getenv("APPROVAL_GATE", "1") == "0":
            if loc:
                return {**base, "reply": _doc_reply("doc_gate_off", lang, lhead)}
            return {**base, "reply": f"{head}；当前审批门已关闭，请老板本人来出单。"}
        if not chat_id:
            if loc:
                return {**base, "reply": _doc_reply("doc_no_chat", lang, lhead)}
            return {**base, "reply": f"{head}；这次请求认不出来源会话，没法提交审批单——请在对话里重新发起，或请老板本人来出单。"}
        try:
            reset_route_note()
            ticket = await approval_gate.submit(chat_id, agent, task, f"{doc_label}金额超出单笔成交额度，须经审批",
                                                measure=q["measure"])
        except approval_gate.NoEnterpriseError:
            if loc:
                return {**base, "reply": _doc_reply("doc_no_enterprise", lang, lhead,
                                                    hint=approval_gate.local_text("no_enterprise", lang))}
            return {**base, "reply": f"{head}。{approval_gate.NO_ENTERPRISE_HINT}"}
        except Exception as exc:  # noqa: BLE001
            if loc:
                return {**base, "status": "error", "reply": _doc_reply("doc_error", lang, lhead, err=type(exc).__name__)}
            return {**base, "status": "error",
                    "reply": f"{head}，但审批单没建起来（{type(exc).__name__}），请稍后再试。"}
        if loc:
            return {**base, "ticket": ticket,
                    "reply": _doc_reply("doc_ok", lang, lhead, t=ticket, tail=_tail_local(lang))}
        return {**base, "ticket": ticket,
                "reply": f"{head}；已提交审批单 #{ticket}，{route_tail()}我会自动继续办，不用再发一遍。"}
    except Exception as exc:  # noqa: BLE001 - 额度闸是附加门：出意外 = 原来的行为（照出单）
        print(f"[quota-gate] 报价 / 合同额度闸异常(按原来的行为): {type(exc).__name__}")
        return None


def doc_cover(doc_word: str, customer_alts: list[Any], lines: list[tuple[Any, Any, Any]]) -> dict[str, Any] | None:
    """报价单 / 合同交给 doc_gate 的「老板本人批过的原话单」覆盖条件：客户（编号 / 名字 / 原说法）+「报价」或「合同」
    + 每个品（编号 / 品名）后面同一小句里紧跟它的数量。没有可比的行 → None（不覆盖·照常走额度闸）。纯函数。"""
    pairs = [((str(pid or ""), str(name or "")), float(q)) for pid, name, q in lines
             if q is not None and not isinstance(q, bool)]
    if not pairs:
        return None
    return {"need": [[str(x or "") for x in customer_alts], [doc_word]], "pairs": pairs,
            "labels": [str(x or "") for x in customer_alts]}


async def _boss_margin_cleared(chat_id: str, doc_label: str, who: str) -> bool:
    """这次是不是「老板本人批过的毛利红线单」的续办：同一会话放行窗里记的单号 → 库里那张单 CONSUMED、红线类（毛利闸建的）、
    只老板批（legacy·红线单永不下放）、是同一份单子（单据类型 + 客户一致）。只看库里硬状态；查不了 → False（照常起额度单）。"""
    if not chat_id:
        return False
    try:
        from poc_pharma.shared import approval_gate
        tid = await approval_gate._grace_ticket(chat_id)
        if not tid:
            return False
        _ag: Any = approval_gate
        async with _ag.get_connection() as conn:
            r = await conn.fetchrow(SQL_MARGIN_TICKET, int(tid))
        if r is None or str(r["chat_id"] or "") != chat_id or str(r["status"] or "") != "CONSUMED":
            return False
        if str(r["route_mode"] or "legacy") == "chain":
            return False
        m = r["measure"]
        if isinstance(m, (str, bytes)):
            m = json.loads(m)
        if not isinstance(m, dict) or str(m.get("item") or "") != "margin_redline":
            return False
        return str(r["task_text"] or "").startswith(f"【{doc_label}审批】给客户 {who}出{doc_label}：")
    except Exception:  # noqa: BLE001
        return False


# ── ③b 额度内免审批────────────────────────────────────────────────────────────────
def amount_line_only(task: str, reason: str) -> float | None:
    """这次拦截是不是**只因金额线**：是 → 这句话里的金额（元）；不是（命中任何关键词 / 智能判断复核 / 调存档件例外……）→ None。
    纯函数·零 IO。金额与「调存档件」例外都用 risk_control 里同一个函数，不复制正则。"""
    from poc_pharma.shared import risk_control as rc
    from poc_pharma.shared.approval_gate import boss_reason
    t = str(task or "")
    if not t or AUTOPASS_MARK not in boss_reason(reason):
        return None
    if _keyword_veto(t):
        return None
    if rc._archive_lookup(t):
        return None
    return rc._detect_large_amount(t)


def _keyword_veto(text: str) -> bool:
    """任何一行风控的任何关键词出现在句子里 → 永不免（含「非处方」这种字面带词的，宁严）。纯函数·零 IO。"""
    from poc_pharma.shared import risk_control as rc
    return any(any(kw in text for kw in kws) for kws, _ in rc.RISK_RULES)


def larger_amount(task: str, reason: str, also: str) -> float | None:
    """Nova 派工时用户原话与派工句都要看——两句任一句带风控关键词 → None（永不免）；否则按两句里较大的金额（另一句没有交易语境
    / 没达线就只看这一句）。also 为空 = 与 amount_line_only 完全相同。"""
    amount = amount_line_only(task, reason)
    if amount is None or not also:
        return amount
    if _keyword_veto(str(also)):
        return None
    from poc_pharma.shared import risk_control as rc
    other = rc._detect_large_amount(str(also))
    return max(float(amount), float(other)) if other is not None else amount


async def autopass_amount_line(chat_id: str, task: str, reason: str, *, agent: str,
                               amount_also: str = "") -> dict[str, Any] | None:
    """③b：放行 → 返回刚落的那张 CONSUMED 单（调用方据此不再拦）；否则 None（维持拦截，照常建单）。绝不抛。

    amount_also（只有 Nova 派工传）：另一句也要看——用户原话 / 派工句里较大的金额才是这件事的金额（larger_amount）；不
    传 = 与原来完全相同。"""
    try:
        if os.getenv("APPROVAL_GATE", "1") == "0" or not chat_id:
            return None
        amount = larger_amount(task, reason, amount_also)
        if amount is None:
            return None
        from poc_pharma.shared import approval_chain, approval_gate, org_route, tenant
        from poc_pharma.shared.observability import log_decision
        from poc_pharma.shared.operator_context import get_operator
        if approval_gate._stranger_readonly():
            return None
        await org_route.refresh()         # 组织设置（这个开关）与额度同一个版本号，3 秒最多看一次
        op = get_operator() or ""
        uid = await approval_gate._current_web_uid(chat_id, agent)
        if not uid and op:
            uid = await approval_chain.resolve_requester(None, op)
        if not uid:
            return None
        eid = await tenant.current_eid(chat_id=chat_id or None, operator=op or None)
        if not eid and await tenant.is_multi_tenant():
            eid = await approval_gate._eid_of_uid(uid)
        if not eid:
            return None
        snap = org_route.snap_for(int(eid))   # 总闸 FF_ORG_POLICY 关 → None
        if not snap or not bool((snap.get("settings") or {}).get("self_quota_autopass")):
            return None                       # 出厂关：没打开就一律照旧拦
        d = qp.detail(int(uid), AUTOPASS_ITEM, None, eid=int(eid))   # ③b 不认临时破例（只认老板 / 下发的额度）
        if not d or d.get("source") == "boss" or float(amount) > float(d["limit"]):
            return None                       # 只认老板给这个人设的额度（老板本人不走这条·超额照旧拦）
        task_n = task.replace("\x00", "")[:2000]
        why = qp.describe_source(AUTOPASS_ITEM, d)
        decided = f"额度内自动通过（{why}）"[:80]
        measure = {"item": AUTOPASS_ITEM, "value": round(float(amount), 4)}
        await approval_gate._ensure_schema()
        _ag: Any = approval_gate          # 与审批门同一个库连接（测试的内存替身也接在那里）
        async with _ag.get_connection() as conn:
            if await conn.fetchval(SQL_PENDING_SAME, chat_id, task_n):
                return None                   # 同一句已有待批单：照常走那张（免得批完又办一次）
            row = await conn.fetchrow(SQL_AUTOPASS_INSERT, chat_id, agent, task_n, approval_gate.boss_reason(reason)[:200],
                                      op[:120], decided, int(eid), int(uid), json.dumps(measure, ensure_ascii=False))
        if row is None:
            return None
        t = int(row["ticket_id"])
        log_decision("approval_submitted", ticket=t, agent=agent, reason=approval_gate.boss_reason(reason)[:60])
        log_decision("approval_auto_quota", ticket=t, item=AUTOPASS_ITEM, amount=round(float(amount), 2),
                     limit=float(d["limit"]), source=str(d.get("source")), by=decided[:40], enterprise_id=int(eid))
        log_decision("approval_consumed", ticket=t)
        approval_gate._turn_note(dict(row))   # 本轮给同事一行「额度内已自动通过」（只这一轮）
        await approval_gate._bump_rev(int(eid))
        try:   # AI 工作日志 + 价值报告计数（只有单号与额度来源·不记原话）
            from poc_pharma.shared import ai_worklog
            await ai_worklog.record(int(eid), "approval_autopass", actor=str(agent or "system"), actor_uid=int(uid),
                                    owner_uid=int(uid), summary=f"审批单 #{t} 额度内自动通过",
                                    why="金额在发起人的单笔成交额度以内", basis=f"企业规矩：{why}")
        except Exception:  # noqa: BLE001
            pass
        return dict(row)
    except Exception as exc:  # noqa: BLE001 - 判不了 = 维持拦截（宁严勿松）
        print(f"[quota-gate] 额度内免审批判定失败(维持拦截): {type(exc).__name__}")
        return None
