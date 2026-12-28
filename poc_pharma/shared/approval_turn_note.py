"""审批批准后的续办：本轮给同事一行「系统附加」说明（英文客户批）。

起因（录产品视频·中央演示企业审批单 #49）：老板在经营概览点了批准，通知写「审批单 #49 已批准」，Iris 续办那一轮回的却
是「这单的让利申请已经提交过了，现在还在等老板批」。日志：续办那一轮风控拦下 → 核销放行成功（approval_consumed），之后
模型看到对话里自己刚说过「已提交审批单，等老板批」+ 同一句原话又来一遍，判成重复提交。根因：续办是原句重发（
approval_gate._resume_once·哈希锁不动），没有任何地方告诉同事「已经批了」。

做法：核销放行成功的那一刻（approval_gate.consume_approved / quota_gate 额度内自动通过）记一笔「本轮已获批准」；
续办那一轮（以及有已批未核销的单、人又把同一句发了一遍）在同事入口先认出来记一笔（`prime`·只读·不核销——
改价 / 报价这类工具层审批闸要等模型调工具时才核销，模型若先看历史就说「还在等批」，工具层根本轮不到）。
本轮生成回答时由唯一出口 `llm_cache.turn_request` 的「系统附加·本轮」块带给同事（`turn_block`）。

纪律：
- **只是一句说明，不放行任何东西**——放不放行仍只认 approval_gate 的核销 / 放行窗（代码判定一字没动）；`prime` 只在库里真有
  「同一会话、同一句话、已批准、7 天内」的单时才记（与核销同一套同句判定）；
- 只对这一轮：contextvar（每个请求一个上下文·同事入口 `begin` 每请求必清），别的会话、别的轮次不受影响；Nova 进程内转派
  时被派的同事在 Nova 的上下文副本里（看得到 Nova 这一轮核销记下的这一笔）；
- 说明里只有系统生成的文字（单号 + 批准人签名）——不放用户原话；签名去掉换行与方括号、截长，块首仿冒照样改写；
- 英 / 马说明里批准人名字含汉字 → 写角色（老板 the owner / pemilik、上级 the requester's manager /pengurus pemohon、代
  批 an approver acting for …·按单子上实际是谁批的·approval_lang.approver_kind）；拉丁字母名字照写；中文一字不变；
- 文字按本轮用户原话的语种（中 / 英 / 马·`reply_lang.lang_of`）；判不出 → 中文。没记过 → `turn_block()` 返回 []
  （请求体与改前逐字节一致）。
- 这一轮工具结果若明确要求新的审批（例如上级按额度批的改价单按此刻价格重算已不成立）→ 说明里写明照实告诉对方，不许瞒。

`lang()` 同时给 approval_gate / quota_gate 的固定回复选语种（E1-2）：本轮用户原话（同事入口 `begin` 登记）优先，
没有就看调用方给的句子；去掉附件读取内容再判；判不出 → zh（与改前逐字节一样）。
"""
from __future__ import annotations

import contextvars
import os
import re
from typing import Any

# 会处理审批的五位同事（入口有风控 → 核销 → 建单）；Ann / Argus / 设备代理没有审批门
APPROVAL_AGENTS = frozenset({"orchestrator", "sales", "client", "cockpit", "secretary"})

_NOTE: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar("qk_approval_turn_note", default=None)
_TURN_TEXT: contextvars.ContextVar[str] = contextvars.ContextVar("qk_approval_turn_text", default="")
_TURN_TEXT_CAP = 4000
_LETTER_RE = re.compile(r"[A-Za-z㐀-鿿]")

_AUTOPASS_HEAD = "额度内自动通过"
# 代批签名（delegation.by_text：「李伟（代老王批）」）——英 / 马说明里的写法在 approval_lang.who（E9-1）
_BY_STRIP = re.compile(r"[\r\n\t\x00-\x1f\x7f【】\[\]]+")

_HEAD = {
    "zh": "【审批已通过】",
    "en": "[Approval granted] ",
    "ms": "[Kelulusan diberi] ",
}
_WHO = {   # 谁批的那半句（{t}=单号·{by}=批准人）
    "zh": {"by": "审批单 #{t} 已由{by}批准", "auto": "审批单 #{t} 在发起人的额度内已自动通过", "none": "审批单 #{t} 已获批准"},
    "en": {"by": "Approval #{t} has been approved by {by}",
           "auto": "Approval #{t} was approved automatically within the requester's own limit",
           "none": "Approval #{t} has been approved"},
    "ms": {"by": "Kelulusan #{t} telah diluluskan oleh {by}",
           "auto": "Kelulusan #{t} telah diluluskan secara automatik dalam had pemohon sendiri",
           "none": "Kelulusan #{t} telah diluluskan"},
}
_BODY = {
    "zh": ("，这一轮是批准后的续办（已获批准的执行）：直接把原请求办完。不要因为对话里之前说过「已提交审批、等批准」"
           "就再说在等审批，也不要再提交一次审批；只有这一轮办理时工具结果明确要求新的审批，才照实告诉对方。"),
    "en": (". This turn is the follow-up after approval (an approved execution): carry out the original request now. "
           "Do not say it is still waiting for approval just because earlier messages said it had been submitted, "
           "and do not submit it for approval again; only if a tool result in this turn explicitly asks for a new "
           "approval, tell the user so truthfully."),
    "ms": (". Giliran ini ialah susulan selepas kelulusan (pelaksanaan yang telah diluluskan): laksanakan permintaan "
           "asal sekarang. Jangan kata masih menunggu kelulusan hanya kerana mesej terdahulu menyebut ia telah dihantar, "
           "dan jangan hantar untuk kelulusan sekali lagi; hanya jika keputusan alat dalam giliran ini jelas meminta "
           "kelulusan baharu, beritahu pengguna dengan jujur."),
}


# ── 本轮用户原话（固定回复选语种用）────────────────────────────────────────────────────────
def begin(message: str | None) -> None:
    """同事入口（service_base /ask、/ask_stream）每个请求开头调一次：本轮说明从空开始 + 登记本轮用户原话。永不抛。"""
    try:
        _NOTE.set(None)
        _TURN_TEXT.set(str(message or "")[:_TURN_TEXT_CAP])
    except Exception:  # noqa: BLE001
        pass


def lang(fallback: str = "") -> str:
    """固定回复用哪种语言：zh / en / ms。合并统一：与回复尾注 / 对外文件同一套判定（`turn_lang`）——本轮已在最外层同事入口登记
    过 → 用登记的；否则按同事入口登记的原话（没有就看 fallback）判；判不出 → zh（与改前逐字节一样）。"""
    try:
        from poc_pharma.shared import turn_lang
        if turn_lang.registered():
            return turn_lang.current()
        text = _TURN_TEXT.get() or str(fallback or "")
        return turn_lang.judge(turn_lang.words_of(text))
    except Exception:  # noqa: BLE001
        return "zh"


# ── 本轮「已获批准」说明 ──────────────────────────────────────────────────────────────────
def _clean_by(by: object) -> str:
    s = _BY_STRIP.sub(" ", str(by or "")).strip()
    s = " ".join(s.split())[:40]
    try:
        from poc_pharma.shared.llm_cache import neutralize_marks
        s = neutralize_marks(s)
    except Exception:  # noqa: BLE001
        pass
    return s


def mark(row: dict[str, Any] | None, *, fallback_text: str = "", kind: str | None = None) -> None:
    """记一笔「本轮已获批准」（单号 + 批准人签名）。row 没有单号 → 不记。同一轮再记（续办轮先 prime、核销时又记）以最后一次为准。
    fallback_text：本轮没登记原话时判语种用的句子（不传 → 用单子原话）。
    kind（E9-1）：批准人是谁（approval_lang.KINDS·英 / 马说明写角色用）；不传 → 按单子字段猜，猜不出时沿用同一张单本轮先前查明的。永不抛。"""
    try:
        if not isinstance(row, dict):
            return
        t = int(row.get("ticket_id") or 0)
        if t <= 0:
            return
        by = str(row.get("decided_by") or "")
        if kind is None:
            from poc_pharma.shared.approval_lang import guess_kind
            kind = guess_kind(row, by)
            prev = _NOTE.get()
            if kind in ("", "delegate") and isinstance(prev, dict) and int(prev.get("ticket") or 0) == t \
                    and str(prev.get("kind") or "") not in ("", "delegate"):
                kind = str(prev.get("kind"))   # 续办轮入口 prime 已查明是谁批的（核销时只有单子字段·猜不出就沿用）
        # 这一笔是不是核销那一刻记的（核销 / 额度内自动通过拿到的是整行·status=CONSUMED；续办轮入口 prime只读到「已批准、还没核
        # 销」）——报价单「本单特批折扣」只认已核销的（见 agents/sales/capabilities/special_discount）
        _NOTE.set({"ticket": t, "by": by, "kind": kind,
                   "text": str(fallback_text or row.get("task_text") or "")[:_TURN_TEXT_CAP],
                   "consumed": str(row.get("status") or "") == "CONSUMED"})
    except Exception:  # noqa: BLE001
        pass


def clear() -> None:
    try:
        _NOTE.set(None)
    except Exception:  # noqa: BLE001
        pass


def current() -> dict[str, Any] | None:
    """本轮记下的那一笔（测试 / 排查用）；没有 → None。"""
    v = _NOTE.get()
    return dict(v) if isinstance(v, dict) else None


def _who(note: dict[str, Any], lg: str) -> str:
    t = int(note.get("ticket") or 0)
    by = str(note.get("by") or "").strip()
    tbl = _WHO[lg]
    if by.startswith(_AUTOPASS_HEAD):
        return tbl["auto"].format(t=t)
    by_c = _clean_by(by)
    if not by_c:
        return tbl["none"].format(t=t)
    if lg != "zh":
        # E9-1：名字含汉字 → 写角色（按实际是谁批的）；拉丁字母名字照写（代批两段各自判）
        from poc_pharma.shared.approval_lang import who
        by_c = who(by_c, str(note.get("kind") or ""), lg, audience="note")
    return tbl["by"].format(t=t, by=by_c)


def note_text(note: dict[str, Any] | None = None) -> str:
    """说明正文（按本轮用户原话的语种）；没记过 → 空串。"""
    n = note if note is not None else _NOTE.get()
    if not isinstance(n, dict) or not int(n.get("ticket") or 0):
        return ""
    lg = lang(str(n.get("text") or ""))
    if lg not in _HEAD:
        lg = "zh"
    return _HEAD[lg] + _who(n, lg) + _BODY[lg]


def enabled() -> bool:
    """应急总闸：`APPROVAL_TURN_NOTE=0` → 不加这一行、入口也不查已批单（请求体回到改前）。默认开。每次现读。"""
    return os.getenv("APPROVAL_TURN_NOTE", "1").strip().lower() not in ("0", "off", "false", "no")


def turn_block() -> list[dict[str, Any]]:
    """llm_cache.turn_blocks 用：本轮有「已获批准」那一笔 → 一个文字块；没有 / 总闸关 → []（请求体与改前逐字节一致）。永不抛。"""
    try:
        if not enabled():
            return []
        text = note_text()
        return [{"type": "text", "text": text}] if text else []
    except Exception:  # noqa: BLE001
        return []


# ── 续办那一轮：入口先认出「这句话老板已经批了」（只读·不核销）───────────────────────────────────
async def prime(agent_name: str, chat_id: str, message: str) -> None:
    """同事入口在调 agent.ask 之前调：同一会话里有「同一句话、已批准、7 天内、还没核销」的单 → 记一笔。
    只看五位会处理审批的同事；只读轮（先出方案 / 试验场·不核销不建单）不记；审批门关着（单测旁路）/ 没会话 / 查不了 → 不记。
    只读查询（approval_gate.approved_row·与核销同一套同句判定），绝不改单子状态。永不抛。"""
    try:
        if agent_name not in APPROVAL_AGENTS or not chat_id or not str(message or "").strip():
            return
        if os.getenv("APPROVAL_GATE", "1") == "0" or not enabled():
            return
        from poc_pharma.shared.route_guard import plan_hold
        if plan_hold():
            return
        from poc_pharma.shared import approval_gate
        row = await approval_gate.approved_row(chat_id, message)
        if row:
            kind = None
            # E9-1：英 / 马说明里名字含汉字要写角色——只在这时才查一次审批步（只读）认出是谁批的；中文与拉丁字母名字不多查
            from poc_pharma.shared import approval_lang
            if lang(message) != "zh" and approval_lang.has_cjk(row.get("decided_by")):
                kind = await approval_lang.approver_kind(row)
            mark(row, fallback_text=message, kind=kind)
    except Exception:  # noqa: BLE001
        pass
