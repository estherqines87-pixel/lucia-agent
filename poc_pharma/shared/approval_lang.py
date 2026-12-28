"""审批回执 / 老板那一句 / 续办说明里批准人的英 / 马写法（英文客户批第二轮）。

起因：
- 续办说明（approval_turn_note）的英 / 马文字里原样写批准人登记名——「approved by 老王」「李伟 (on behalf of 老王)」；
- 批准 / 驳回后发给发起人的回执（approval_gate.receipt_text）、老板收的那一句（_tell_boss）、文件那一句（_files_line /
  _channel_files_note）只有中文——英文 / 马来语员工在 WhatsApp、飞书、通知中心里收到整段中文。

口径：
- **语种 = 这张单的发起人当时说的话**（`ticket_lang`）：建单那一轮登记过的语种（submit 记进单子 payload 的 `lang`·只记英 / 马）→
  单子原话 `task_text` 经 `turn_lang` 判（判得出才算）→ 发起人在对话中枢的界面语言（`doc_lang._ui_lang`·只认个人会话）→ 中文。
  中文 = 调用方走原来那段代码，逐字节不变。
- **批准人名字含汉字 → 英 / 马里写角色**（按单子上实际是谁批的）：老板 = the owner / pemilik；上级 = your manager /
  pengurus anda（续办说明是写给同事看的 → the requester's manager / pengurus pemohon）；代批 = an approver acting for …；
  名字本来是拉丁字母的照写（代批两段各自判）。谁批的：`approver_kind`——先按单子上能看出来的猜（额度内自动通过 / 代批签名 /
  decide 返回的「非老板审批人」标记 / route_mode），猜不出的（按上级走的单）再查最后一个批 / 驳的审批步（只读）。
- 只是换文字：放不放行、续办、投递、核销一行不碰；生成的文字照旧由调用方过价格红线文本侧（_scrub）。
纯文字 + 两个只读查询（审批步 / 缓存库里的界面语言），永不抛。
"""
from __future__ import annotations

import contextlib
import json
import re
from collections.abc import Iterator
from typing import Any

LOCAL = ("en", "ms")
_CJK = re.compile(r"[㐀-鿿]")
_AUTOPASS_HEAD = "额度内自动通过"
# 代批签名（delegation.by_text：「李伟（代老王批）」）
_DELEGATE_RE = re.compile(r"^(?P<a>.{1,40}?)（代(?P<b>.{1,40}?)批）$")
# 英 / 马里显示的名字：去掉会打断句子的标点（通知中心按「Approval #N approved by …」后的第一个句点切摘要）
_NAME_STRIP = re.compile(r"[\r\n\t\x00-\x1f\x7f【】\[\]（）(){}<>,.;:!?，。；：！？「」『』\"“”]+")

# 批准人是谁：boss=老板本人 / manager=上级 / delegate_boss=老板的代批人 / delegate_manager=上级的代批人 /
# delegate=代批人但看不出替谁 / auto=额度内自动通过 / ""=看不出
KINDS = ("boss", "manager", "delegate_boss", "delegate_manager", "delegate", "auto", "")

_ROLES: dict[str, dict[str, dict[str, str]]] = {
    "requester": {   # 回执：写给发起人本人
        "en": {"boss": "the owner", "boss_named": "the owner (signed: {name})", "manager": "your manager",
               "delegate_boss": "an approver acting for the owner",
               "delegate_manager": "an approver acting for your manager",
               "delegate": "a delegated approver", "": "an authorized approver",
               "auto": "the system, within your own limit",
               "of_boss": "the owner", "of_manager": "your manager", "of_other": "another approver",
               "acting": "an approver acting for {b}", "behalf": "{a} (on behalf of {b})"},
        "ms": {"boss": "pemilik", "boss_named": "pemilik (tandatangan: {name})", "manager": "pengurus anda",
               "delegate_boss": "pelulus yang bertindak bagi pihak pemilik",
               "delegate_manager": "pelulus yang bertindak bagi pihak pengurus anda",
               "delegate": "pelulus yang diwakilkan", "": "pelulus yang diberi kuasa",
               "auto": "sistem, dalam had anda sendiri",
               "of_boss": "pemilik", "of_manager": "pengurus anda", "of_other": "pelulus lain",
               "acting": "pelulus yang bertindak bagi pihak {b}", "behalf": "{a} (bagi pihak {b})"},
    },
    "note": {        # 续办说明：写给同事看（「你的上级」会被读成同事自己的上级 → 写「发起人的上级」）
        "en": {"boss": "the owner", "boss_named": "{name}", "manager": "the requester's manager",
               "delegate_boss": "an approver acting for the owner",
               "delegate_manager": "an approver acting for the requester's manager",
               "delegate": "a delegated approver", "": "an authorized approver",
               "auto": "the system, within the requester's own limit",
               "of_boss": "the owner", "of_manager": "the requester's manager", "of_other": "another approver",
               "acting": "an approver acting for {b}", "behalf": "{a} (on behalf of {b})"},
        "ms": {"boss": "pemilik", "boss_named": "{name}", "manager": "pengurus pemohon",
               "delegate_boss": "pelulus yang bertindak bagi pihak pemilik",
               "delegate_manager": "pelulus yang bertindak bagi pihak pengurus pemohon",
               "delegate": "pelulus yang diwakilkan", "": "pelulus yang diberi kuasa",
               "auto": "sistem, dalam had pemohon sendiri",
               "of_boss": "pemilik", "of_manager": "pengurus pemohon", "of_other": "pelulus lain",
               "acting": "pelulus yang bertindak bagi pihak {b}", "behalf": "{a} (bagi pihak {b})"},
    },
}


def has_cjk(s: Any) -> bool:
    return bool(_CJK.search(str(s or "")))


def clean_name(s: Any) -> str:
    """英 / 马里显示的名字：去掉标点与换行、压空白、截 40 字。"""
    t = _NAME_STRIP.sub(" ", str(s or ""))
    return " ".join(t.split())[:40]


def _delegate_parts(by: str) -> tuple[str, str] | None:
    m = _DELEGATE_RE.match(str(by or "").strip())
    return (m.group("a").strip(), m.group("b").strip()) if m else None


# ── 谁批的 ───────────────────────────────────────────────────────────────────────────────
def guess_kind(row: dict[str, Any] | None, by: Any = "", *, authoritative: bool = False) -> str:
    """只看单子上已有的字段猜批准人是谁（零 IO）。authoritative=True：这一行来自 decide / 补续办（「非老板审批人」标记
    decided_by_approver 可信——没有标记 = 老板本人，与中文回执「老板已批准」同一口径）。看不出 → "" 或 "delegate"。"""
    r = row if isinstance(row, dict) else {}
    b = str(by or r.get("decided_by") or "").strip()
    if b.startswith(_AUTOPASS_HEAD):
        return "auto"
    rm = r.get("route_mode")
    legacy = None if rm is None else str(rm or "legacy") != "chain"
    if _delegate_parts(b):
        # 只老板批的单只有老板的代批人能批（delegation：老板的代批人管老板层与 legacy 单）
        return "delegate_boss" if legacy else "delegate"
    if authoritative:
        return "manager" if r.get("decided_by_approver") else "boss"
    if legacy:
        return "boss"
    return ""


SQL_LAST_STEP = (
    "SELECT s.acting_uid, s.approver_uid, s.delegation_id, ua.role AS acting_role, up.role AS approver_role "
    "FROM approval_steps s LEFT JOIN app_users ua ON ua.user_id = s.acting_uid "
    "LEFT JOIN app_users up ON up.user_id = s.approver_uid "
    "WHERE s.ticket_id=$1 AND s.decision IN ('approved', 'rejected') ORDER BY s.step_no DESC LIMIT 1")


async def _kind_from_steps(ticket: int, legacy_hint: bool | None, by: str) -> str:
    """查最后一个批 / 驳的审批步（只读）：点按钮的是老板 → boss；带代批编号（或点的人不是这一级的审批人）→ 替老板层 /
    替老板 = delegate_boss，替上级 = delegate_manager；其余 → manager。没有审批步 = 只老板批的单（老板本人批不记步）→
    boss（签名是代批写法 → delegate_boss）。查不了 → ""。"""
    if not ticket:
        return ""
    try:
        from poc_pharma.shared import approval_gate
        _ag: Any = approval_gate
        async with _ag.get_connection() as conn:
            s = await conn.fetchrow(SQL_LAST_STEP, int(ticket))
        if s is None:
            if legacy_hint is False:
                return ""
            return "delegate_boss" if _delegate_parts(by) else "boss"
        acting, approver = s["acting_uid"], s["approver_uid"]
        if acting is not None and str(s["acting_role"] or "") == "boss":
            return "boss"
        deleg = s["delegation_id"] is not None or (acting is not None and approver is not None
                                                  and int(acting) != int(approver))
        if deleg or (acting is not None and approver is None):
            return "delegate_boss" if (approver is None or str(s["approver_role"] or "") == "boss") \
                else "delegate_manager"
        return "manager"
    except Exception:  # noqa: BLE001
        return ""


async def approver_kind(row: dict[str, Any] | None, by: Any = "", *, authoritative: bool = False) -> str:
    """批准人是谁（见 KINDS）：先 guess_kind，看不出（按上级走的单、代批人替谁）再查审批步。永不抛。"""
    try:
        r = row if isinstance(row, dict) else {}
        b = str(by or r.get("decided_by") or "").strip()
        k = guess_kind(r, b, authoritative=authoritative)
        if k in ("delegate", ""):
            rm = r.get("route_mode")
            k2 = await _kind_from_steps(int(r.get("ticket_id") or 0),
                                        None if rm is None else str(rm or "legacy") != "chain", b)
            if k2 and (k != "delegate" or k2.startswith("delegate")):
                return k2
        return k
    except Exception:  # noqa: BLE001
        return ""


def who(by: Any, kind: str, lang: str, *, audience: str = "requester") -> str:
    """批准人在英 / 马里的写法：名字含汉字（或清洗后为空）→ 按 kind 写角色；拉丁字母名字照写（代批两段各自判）。
    lang 不是英 / 马 → 原样返回签名（调用方不该走到这里）。"""
    raw = str(by or "").strip()
    if lang not in LOCAL:
        return raw
    roles = _ROLES["note" if audience == "note" else "requester"][lang]
    parts = _delegate_parts(raw)
    if parts:
        a, b = parts
        b_role = roles["of_boss"] if kind == "delegate_boss" else roles["of_manager"] if kind == "delegate_manager" \
            else roles["of_other"]
        bn = clean_name(b)
        b_latin = bool(bn) and not has_cjk(bn)
        an = clean_name(a)
        if not an or has_cjk(an):
            if not b_latin:   # 两段都是汉字：整句写角色（看不出替谁 → 「代批人」）
                return roles[kind] if kind in ("delegate_boss", "delegate_manager") else roles["delegate"]
            return roles["acting"].format(b=bn)
        return roles["behalf"].format(a=an, b=bn if b_latin else b_role)
    name = clean_name(raw)
    latin = bool(name) and not has_cjk(name)
    if kind == "auto":
        return roles["auto"]
    if kind == "boss":
        return roles["boss_named"].format(name=name) if latin else roles["boss"]
    if latin:
        return name
    return roles.get(kind if kind in roles else "", roles[""])


# ── 这张单用哪种语言 ──────────────────────────────────────────────────────────────────────
def payload_lang(row: dict[str, Any] | None) -> str:
    """submit 记进单子 payload 的建单语种（只记英 / 马）；没有 → 空串。"""
    try:
        p = (row or {}).get("payload")
        if isinstance(p, (str, bytes, bytearray)):
            p = json.loads(p)
        v = p.get("lang") if isinstance(p, dict) else None
        return v if v in LOCAL else ""
    except Exception:  # noqa: BLE001
        return ""


async def ticket_lang(row: dict[str, Any] | None) -> str:
    """回执 / 老板那一句 / 文件那一句用哪种语言：建单那一轮的语种 → 单子原话（判得出才算）→ 发起人对话中枢的界面语言 → zh。
    中文（含判不出）= 调用方走原来的中文句子。永不抛。"""
    try:
        r = row if isinstance(row, dict) else {}
        pl = payload_lang(r)
        if pl:
            return pl
        from poc_pharma.shared import turn_lang
        lang, sure = turn_lang._judge2(turn_lang.words_of(str(r.get("task_text") or "")))
        if sure:
            return lang if lang in LOCAL else "zh"
        chat = str(r.get("chat_id") or "")
        base = chat[len("relay:"):] if chat.startswith("relay:") else chat
        from poc_pharma.shared import doc_lang
        ui = await doc_lang._ui_lang(base)
        return ui if ui in LOCAL else "zh"
    except Exception:  # noqa: BLE001
        return "zh"


def turn_lang_for_ticket() -> str:
    """建单那一刻本轮已登记的语种（英 / 马才返回·其余空串）——submit 据此记进单子 payload。永不抛。"""
    try:
        from poc_pharma.shared import turn_lang
        if not turn_lang.registered():
            return ""
        v = turn_lang.current()
        return v if v in LOCAL else ""
    except Exception:  # noqa: BLE001
        return ""


def ticket_lang_sync(row: dict[str, Any] | None) -> str:
    """给审批人的通知用哪种语言（不查界面语言·零 IO）：建单语种（payload.lang）→ 单子原话（判得出才算）→ zh。"""
    try:
        r = row if isinstance(row, dict) else {}
        pl = payload_lang(r)
        if pl:
            return pl
        from poc_pharma.shared import turn_lang
        lang, sure = turn_lang._judge2(turn_lang.words_of(str(r.get("task_text") or "")))
        return lang if sure and lang in LOCAL else "zh"
    except Exception:  # noqa: BLE001
        return "zh"


def notify_lang(row: dict[str, Any] | None) -> str:
    """给审批人 / 发起人的审批通知用哪种语言：建单那一刻（在同事那一轮里）→ 本轮语种；之后（主服务里上送 / 催办 / 改派）→
    这张单的语种（ticket_lang_sync）。永不抛。"""
    return turn_lang_for_ticket() or ticket_lang_sync(row)


# ── 主服务里按这张单的语种登记本轮语种（第 9 节配合·价格红线占位 / 替换句跟着走）──────────────────────
# 用 turn_lang 自己的登记入口：交一句界面同款的回复语言提示（turn_lang 认「(Please reply in English.)」），不另起判定。
LANG_HINT = {"en": "(Please reply in English.)", "ms": "(Sila balas dalam Bahasa Melayu.)"}


@contextlib.contextmanager
def lang_scope(lang: str) -> Iterator[None]:
    """with 块里本轮语种 = lang（英 / 马）：主服务批复 / 续办 / 审批通知那一段没有同事那一轮的登记，rx_scrub 等按本轮语种出
    文字的地方会落回中文。已登记（在同事那一轮里）/ 中文 → 什么都不做。永不抛。"""
    tok = None
    try:
        if lang in LOCAL:
            from poc_pharma.shared import turn_lang
            tok = turn_lang.begin(LANG_HINT[lang])
    except Exception:  # noqa: BLE001
        tok = None
    try:
        yield
    finally:
        if tok is not None:
            try:
                from poc_pharma.shared import turn_lang
                turn_lang.end(tok)
            except Exception:  # noqa: BLE001
                pass


# ── 给审批人的通知（新单 / 上送 / 催办 / 改派·按这张单的语种）────────────────────────
_AGENT_LOCAL = {"价格管理": ("Price management", "Pengurusan harga"), "内容中心": ("Content Center", "Pusat Kandungan"),
                "账户管理": ("Account management", "Pengurusan akaun"), "对外发送": ("Outbound messages", "Mesej keluar"),
                "开放接口": ("Open API", "API terbuka"), "AI 同事": ("AI colleague", "Rakan sekerja AI")}


def agent_local(label: Any, lang: str) -> str:
    s = str(label or "")
    if not has_cjk(s):
        return s
    hit = _AGENT_LOCAL.get(s)
    return (hit[1] if lang == "ms" else hit[0]) if hit else ("AI colleague" if lang != "ms" else "Rakan sekerja AI")


_DOC_LOCAL = {"报价单": ("quotation", "sebut harga"), "合同": ("contract", "kontrak")}
_QLABEL_LOCAL = {"让价": ("Discount", "Diskaun"), "改价幅度": ("Price change", "Perubahan harga"),
                 "改价": ("Price change", "Perubahan harga")}
_R_MARGIN = re.compile(r"^(报价单|合同)毛利须经老板审批$")
_R_DEAL = re.compile(r"^(报价单|合同)金额超出单笔成交额度，须经审批$")
_R_QLABEL = re.compile(r"^(让价|改价幅度|改价)超出额度，须经审批$")
_R_AMOUNT = re.compile(r"^金额约 ¥([\d,]+(?:\.\d+)?)，达到大额审批线（¥([\d,]+(?:\.\d+)?)），须经老板审批后再执行。$")
_R_FIXED = {
    "改价须经老板审批": ("Price change needs the owner's approval", "Perubahan harga perlu kelulusan pemilik"),
    "改价条件有变，须经老板本人审批": ("Price conditions changed, so the owner must approve in person",
                                 "Syarat harga telah berubah, jadi pemilik mesti meluluskannya sendiri"),
    "CRM 商机金额超出单笔成交额度，须经审批": ("CRM deal amount is over the single-deal limit and needs approval",
                                      "Amaun urus niaga CRM melebihi had urus niaga tunggal dan perlu kelulusan"),
}


def reason_local(reason: Any, lang: str) -> str:
    """单子上存的原因（中文·老板看那一行）→ 给审批人看的英 / 马说法；认不出 → 一句通用说明（不夹中文）。"""
    en = lang != "ms"
    r = " ".join(str(reason or "").split())
    if not r:
        return ""
    if not has_cjk(r):
        return r
    hit = _R_FIXED.get(r)
    if hit:
        return hit[0 if en else 1]
    m = _R_MARGIN.match(r)
    if m:
        d = _DOC_LOCAL[m.group(1)][0 if en else 1]
        return f"Gross margin on this {d} needs the owner's approval" if en else f"Margin kasar {d} ini perlu kelulusan pemilik"
    m = _R_DEAL.match(r)
    if m:
        d = _DOC_LOCAL[m.group(1)][0 if en else 1]
        return (f"This {d} is over the single-deal limit and needs approval" if en
                else f"{d[:1].upper() + d[1:]} ini melebihi had urus niaga tunggal dan perlu kelulusan")
    m = _R_QLABEL.match(r)
    if m:
        q = _QLABEL_LOCAL[m.group(1)][0 if en else 1]
        return f"{q} is over the limit and needs approval" if en else f"{q} melebihi had dan perlu kelulusan"
    m = _R_AMOUNT.match(r)
    if m:
        return (f"Amount about ¥{m.group(1)}, reaching the large-amount approval line (¥{m.group(2)})" if en
                else f"Amaun kira-kira ¥{m.group(1)}, mencapai had kelulusan amaun besar (¥{m.group(2)})")
    try:
        from poc_pharma.shared import approval_gate as _ag
        kr = _ag._known_reasons().get(r)
        if kr is _ag._LOCAL_REASON_SEMANTIC:
            return ("Large amount, special terms or a rebate (flagged by the smart check)" if en
                    else "Amaun besar, terma khas atau rebat (dikesan oleh semakan pintar)")
        if kr is _ag._LOCAL_REASON_RX:
            return ("Controlled / sensitive product — qualifications must be verified first" if en
                    else "Produk terkawal / sensitif — kelayakan mesti disahkan dahulu")
    except Exception:  # noqa: BLE001
        pass
    return "Large amount or special terms" if en else "Amaun besar atau terma khas"


_HINT_RE = re.compile(r"^或在(.+?)里直接回「批准 (\d+)」/「驳回 \d+」$")


def hint_local(hint: Any, lang: str) -> str:
    """decide_hint 那句（「或在飞书/企业微信里直接回『批准 N』/『驳回 N』」）→ 英 / 马（E9-6 起英 / 马口令也认）；认不出 → 空串。"""
    m = _HINT_RE.match(str(hint or "").strip())
    if not m:
        return ""
    chans = " / ".join(chan_name(c, lang) for c in m.group(1).split("/"))
    t = m.group(2)
    return (f"or reply \"approve {t}\" / \"reject {t}\" directly in {chans}" if lang != "ms"
            else f"atau balas terus \"lulus {t}\" / \"tolak {t}\" dalam {chans}")


_HOWTO = {
    "boss": ("To handle: in Lucia, go to Business Overview → My approvals to approve or reject with one click",
             "Untuk mengendalikan: dalam Lucia, pergi ke Ringkasan Perniagaan → Menunggu kelulusan saya untuk lulus atau "
             "tolak dengan satu klik"),
    "chain": ("To handle: in Lucia, go to Approvals → My approvals to agree and pass it on, or reject",
              "Untuk mengendalikan: dalam Lucia, pergi ke Pusat kelulusan → Menunggu kelulusan saya untuk bersetuju dan "
              "hantar ke atas, atau tolak"),
    "delegate": ("To handle: in Lucia, go to Approvals → My approvals to approve or reject (within your delegated limit)",
                 "Untuk mengendalikan: dalam Lucia, pergi ke Pusat kelulusan → Menunggu kelulusan saya untuk lulus atau "
                 "tolak (dalam had wakil anda)"),
}


def _prev_local(prev: Any, lang: str) -> str:
    p = clean_name(prev)
    if p and not has_cjk(p):
        return p
    return "the previous approver" if lang != "ms" else "pelulus sebelumnya"


def _howto(kind: str, hint: Any, lang: str) -> str:
    h = hint_local(hint, lang)
    return _HOWTO[kind][1 if lang == "ms" else 0] + (f"; {h}." if h else ".")


def approver_new(t: int, label: Any, reason: Any, task: Any, hint: Any, lang: str, *, kind: str = "boss",
                 note: str = "", prev: Any = "") -> str:
    """新单 / 上送 / 改派给审批人的那一条（与中文「📋 新审批单 #N｜同事｜原因（附注）\n内容：…\n处理：…」一一对应）。
    kind：boss=老板层 / chain=上级 / delegate=代批人；note：timeout / reassigned / prev（前一级已同意）/ ""。"""
    en = lang != "ms"
    pv = _prev_local(prev, lang)
    notes = {
        ("boss", "timeout"): (" (the previous level didn't act in time, so it was passed up automatically)",
                              " (peringkat sebelumnya tidak bertindak tepat pada masanya, jadi ia dihantar ke atas secara "
                              "automatik)"),
        ("boss", "reassigned"): (" (the organization structure changed, so it's now for the owner to decide)",
                                 " (struktur organisasi telah berubah, jadi kini pemilik yang memutuskan)"),
        ("boss", "prev"): (f" ({pv} agreed; awaiting your final decision)",
                           f" ({pv} telah bersetuju; menunggu keputusan muktamad anda)"),
        ("chain", "timeout"): (" (the previous level didn't act in time, so it was passed to you automatically)",
                               " (peringkat sebelumnya tidak bertindak tepat pada masanya, jadi ia dihantar kepada anda "
                               "secara automatik)"),
        ("chain", "reassigned"): (" (the organization structure changed, so it's now yours to decide)",
                                  " (struktur organisasi telah berubah, jadi kini anda yang memutuskan)"),
        ("chain", "prev"): (f" ({pv} agreed)", f" ({pv} telah bersetuju)"),
    }
    nt = notes.get((kind, note), ("", ""))[0 if en else 1]
    head = "New approval" if en else "Permohonan kelulusan baharu"
    det = "Details" if en else "Butiran"
    task_s = str(task or "").replace("\n", " ")[:120]
    return (f"📋 {head} #{int(t)}｜{agent_local(label, lang)}｜{reason_local(reason, lang)[:120]}{nt}\n"
            f"{det}: {task_s}\n{_howto(kind, hint, lang)}")


def approver_remind(t: int, task: Any, hint: Any, lang: str) -> str:
    """上级手里挂了一天的那一条催办（与中文「⏰ 审批单 #N 等你审批已经超过一天：…」对应）。"""
    task_s = str(task or "").replace("\n", " ")[:40]
    head = (f"⏰ Approval #{int(t)} has been waiting for your decision for over a day: {task_s}" if lang != "ms"
            else f"⏰ Kelulusan #{int(t)} telah menunggu keputusan anda lebih sehari: {task_s}")
    return head + "\n" + _howto("chain", hint, lang)


def fyi(t: int, label: Any, name: Any, task: Any, lang: str) -> str:
    """直达模式：中间的上级只知会一声（与中文「审批单 #N（同事）已直接交给 X 审批，这里只告诉你一声…」对应）。"""
    who = step_who(name, lang, step=2)
    task_s = str(task or "")[:120]
    lab = agent_local(label, lang)
    if lang == "ms":
        return (f"Kelulusan #{int(t)} ({lab}) telah dihantar terus kepada {who} untuk kelulusan — ini sekadar makluman; "
                f"anda tidak perlu berbuat apa-apa.\nButiran: {task_s}")
    return (f"Approval #{int(t)} ({lab}) went straight to {who} for approval — this is just to let you know; you don't "
            f"need to do anything.\nDetails: {task_s}")


def delegate_note(name: Any, did: Any, lang: str, *, boss_layer: bool) -> str:
    """代批人收的那一条末尾那句（与中文「（你是 X 的代批人·D-N）」对应）。"""
    nm = clean_name(name)
    who = ("the owner" if lang != "ms" else "pemilik") if boss_layer else \
        (nm if nm and not has_cjk(nm) else ("this approver" if lang != "ms" else "pelulus ini"))
    return (f"(You're the delegate approver for {who} · D-{did})" if lang != "ms"
            else f"(Anda pelulus wakil bagi {who} · D-{did})")


def age_local(age_s: Any, lang: str) -> str:
    """「1 天 3 小时」→ 「1 day 3 hours」/「1 hari 3 jam」（与 stall_watch._age_cn 同一取整）。"""
    try:
        h = max(1, int(float(age_s or 0) // 3600))
    except (TypeError, ValueError):
        h = 1
    d, h = divmod(h, 24)
    if lang == "ms":
        return (f"{d} hari" + (f" {h} jam" if h else "")) if d else f"{h} jam"
    if d:
        return f"{d} day{'s' if d != 1 else ''}" + (f" {h} hour{'s' if h != 1 else ''}" if h else "")
    return f"{h} hour{'s' if h != 1 else ''}"


def stall_digest(items: list[dict[str, Any]], persona: dict[str, str], hint: Any, lang: str) -> str:
    """老板层挂了一天的汇总催办（与中文「⏰ 有 N 张审批单挂了超过一天没处理：…」一一对应·同一语种的单一条）。"""
    n = len(items)
    lines = []
    for r in items[:10]:
        who = agent_local(persona.get(str(r.get("agent") or ""), "AI 员工"), lang)
        task = str(r.get("task_text") or "").replace("\n", " ").strip()[:30]
        age = age_local(r.get("age_s"), lang)
        lines.append(f"#{int(r['ticket_id'])} {who}·{task} ({'waiting' if lang != 'ms' else 'menunggu'} {age})")
    if lang == "ms":
        head = f"⏰ {n} permohonan kelulusan telah menunggu lebih sehari:\n"
        more = f"\n…dan {n - 10} lagi" if n > 10 else ""
    else:
        head = f"⏰ {n} approval{'s have' if n != 1 else ' has'} been waiting for over a day:\n"
        more = f"\n…and {n - 10} more" if n > 10 else ""
    return head + "\n".join(lines) + more + "\n" + _howto("boss", hint, lang)


# ── 回执（approval_gate.receipt_text 的英 / 马分支）──────────────────────────────────────────
_HISTORY_WHERE = {"en": "Monitoring → Conversation history on the web",
                  "ms": "Pemantauan tingkah laku → Sesi lepas di web"}
_FULL_TEXT_NOTE = {"en": "…(this is long — the full text is in the Lucia chat)",
                   "ms": "…(kandungan panjang — teks penuh ada dalam perbualan Lucia)"}
FILES_TOO_BIG = {"en": "is too large to keep here — please ask the colleague in the chat to generate it again",
                 "ms": "terlalu besar untuk disimpan di sini — sila minta rakan sekerja dalam perbualan menjananya semula"}
# own_source 的三句（中文原句 → 英 / 马）
_OWN = {
    "这单是你经 WorkBuddy 秘书发起的，结果直接发给你。": {
        "en": "You started this through the WorkBuddy secretary, so the result comes straight to you.",
        "ms": "Anda memulakan ini melalui setiausaha WorkBuddy, jadi keputusan dihantar terus kepada anda."},
    "这单是长期目标在推进时发起的，目标是老板设的，结果直接发给你。": {
        "en": "This was started while a long-term goal was being worked on; the goal was set by the owner, so the "
              "result comes straight to you.",
        "ms": "Ini dimulakan semasa matlamat jangka panjang sedang diusahakan; matlamat itu ditetapkan oleh pemilik, "
              "jadi keputusan dihantar terus kepada anda."},
    "这单是你经 Esther 转达发起的，结果直接发给你。": {
        "en": "You started this through Esther, so the result comes straight to you.",
        "ms": "Anda memulakan ini melalui Esther, jadi keputusan dihantar terus kepada anda."},
}
_RESEND = {
    "en": "(within 7 days of approval, resending it unchanged doesn't need approval again)",
    "ms": "(dalam tempoh 7 hari selepas kelulusan, menghantar semula tanpa perubahan tidak perlu kelulusan lagi)",
}
_ENDS = (".", "!", "?", "\n", "。", "！", "？", "；")


def clip(text: Any, limit: int, lang: str) -> str:
    """同 approval_gate.clip_reply（截到句子边界并写明全文在哪），说明那句按语种。"""
    s = str(text or "").strip()
    if len(s) <= limit:
        return s
    cut = s[:limit]
    k = max(cut.rfind(x) for x in _ENDS)
    if k >= limit // 2:
        cut = cut[:k + 1]
    return cut.rstrip() + "\n" + _FULL_TEXT_NOTE.get(lang, _FULL_TEXT_NOTE["en"])


def _nums(more: list[dict[str, Any]], lang: str) -> str:
    ids = [f"#{int(x['ticket_id'])}" for x in more]
    if not ids:
        return "a new approval request" if lang == "en" else "permohonan kelulusan baharu"
    if lang == "en":
        return ("approval " if len(ids) == 1 else "approvals ") + ", ".join(ids)
    return "kelulusan " + ", ".join(ids)


def _reasons(more: list[dict[str, Any]], lang: str) -> str:
    try:
        from poc_pharma.shared.approval_gate import local_reason
    except Exception:  # noqa: BLE001
        return ""
    out: list[str] = []
    for x in more:
        r = str(x.get("reason") or "").strip()
        if not r:
            continue
        loc = local_reason(r, lang).strip()
        if loc and not has_cjk(loc) and loc not in out:
            out.append(loc.rstrip("."))
    return "; ".join(out)


def receipt(row: dict[str, Any], *, approved: bool, by: str, res: dict[str, Any] | None, limit: int,
            own: str = "", loc: dict[str, Any] | None = None) -> str:
    """回执的英 / 马整段（与 approval_gate.receipt_text 中文各分支一一对应·只换语言）。"""
    from poc_pharma.shared.approval_gate import _state_of, agent_label
    lang = str((loc or {}).get("lang") or "en")
    lang = lang if lang in LOCAL else "en"
    kind = str((loc or {}).get("kind") or guess_kind(row, by, authoritative=True))
    en = lang == "en"
    t = int(row.get("ticket_id") or 0)
    ag = agent_label(str(row.get("agent") or ""))
    ag = ag if not has_cjk(ag) else ("the AI colleague" if en else "rakan sekerja AI")
    w = who(by, kind, lang)
    hw = _HISTORY_WHERE[lang]
    if own:
        look = f"check {hw}" if en else f"semak {hw}"
    else:
        look = (f"go back to the original conversation and ask {ag} \"Is approval #{t} done?\", or the owner can "
                f"check {hw}" if en else
                f"kembali ke perbualan asal dan tanya {ag} \"Adakah kelulusan #{t} sudah selesai?\", atau pemilik "
                f"boleh semak {hw}")
    sup = bool(row.get("decided_by_approver"))
    rs = _RESEND[lang]
    if not approved:
        text = (f"⛔ Approval #{t} rejected by {w}. This request won't go ahead for now." if en
                else f"⛔ Kelulusan #{t} ditolak oleh {w}. Permintaan ini tidak akan diteruskan buat masa ini.")
    else:
        head = f"✅ Approval #{t} approved by {w}." if en else f"✅ Kelulusan #{t} diluluskan oleh {w}."
        state = _state_of(res)
        reply = str((res or {}).get("reply") or "").strip()
        if state == "done":
            text = (f"{head} {ag} has carried on:\n" if en else f"{head} {ag} telah meneruskan:\n") \
                + clip(reply, limit, lang)
        elif state == "again":
            more = [x for x in ((res or {}).get("again") or []) if isinstance(x, dict) and x.get("ticket_id")]
            nums, whys = _nums(more, lang), _reasons(more, lang)
            if en:
                text = (f"{head} While carrying on, {ag} found that one more approval is needed, so it submitted {nums}"
                        + (f" (reason: {whys})" if whys else "")
                        + ". Once that's approved, it will carry on automatically — no need to send it again.")
                if reply:
                    text += f"\n{ag}'s reply this time:\n{clip(reply, limit, lang)}"
            else:
                text = (f"{head} Semasa meneruskan, {ag} mendapati satu lagi kelulusan diperlukan, jadi {nums} telah "
                        "dihantar" + (f" (sebab: {whys})" if whys else "")
                        + ". Sebaik sahaja ia diluluskan, ia akan diteruskan secara automatik — tidak perlu hantar semula.")
                if reply:
                    text += f"\nBalasan {ag} kali ini:\n{clip(reply, limit, lang)}"
        elif state == "started":
            text = (f"{head} {ag} has started on it, but the reply took too long and the result couldn't be brought "
                    f"back here. Once it's done, the result is saved in the system's conversation history — to check, "
                    f"{look}. It's already in progress, so please don't send it again (to avoid doing it twice)."
                    if en else
                    f"{head} {ag} telah mula melaksanakannya, tetapi balasan mengambil masa terlalu lama dan keputusan "
                    f"tidak dapat dibawa balik ke sini. Setelah selesai, keputusan disimpan dalam sejarah perbualan "
                    f"sistem — untuk menyemak, {look}. Ia sedang dilaksanakan, jadi jangan hantar semula (supaya tidak "
                    "dibuat dua kali).")
        elif state == "unknown":
            text = (f"{head} However, the result of carrying on couldn't be confirmed — it may not have been done, or "
                    f"only partly done. Please first {look}; only resend it once you're sure it wasn't done — don't "
                    "resend straight away, to avoid doing it twice." if en else
                    f"{head} Walau bagaimanapun, keputusan susulan tidak dapat disahkan — mungkin belum dibuat, atau "
                    f"hanya separuh siap. Sila {look} dahulu; hantar semula hanya selepas pasti ia belum dibuat — jangan "
                    "terus hantar semula, supaya tidak dibuat dua kali.")
            if reply:
                text += (f"\n{ag}'s reply:\n" if en else f"\nBalasan {ag}:\n") + clip(reply, limit, lang)
        elif state == "failed":
            text = (f"{head} However, carrying on automatically didn't succeed (this request hasn't been done yet). "
                    f"Go back to the original conversation and send the original request again to carry on {rs}."
                    if en else
                    f"{head} Walau bagaimanapun, susulan automatik tidak berjaya (permintaan ini belum dibuat). Kembali "
                    f"ke perbualan asal dan hantar permintaan asal sekali lagi untuk meneruskan {rs}.")
        elif reply:
            text = (f"{head} {ag} didn't carry it out directly this time and replied:\n{clip(reply, limit, lang)}\n"
                    f"To go ahead as originally asked, send the original request again in the original conversation "
                    f"{rs}; if you change it, it needs approval again." if en else
                    f"{head} {ag} tidak terus melaksanakannya kali ini dan membalas:\n{clip(reply, limit, lang)}\n"
                    f"Untuk meneruskan seperti asal, hantar permintaan asal sekali lagi dalam perbualan asal {rs}; "
                    "jika anda mengubahnya, ia perlu kelulusan semula.")
        else:
            text = (f"{head} Send the original request again in the original conversation to carry on {rs}." if en
                    else f"{head} Hantar permintaan asal sekali lagi dalam perbualan asal untuk meneruskan {rs}.")
    if own:
        o = _OWN.get(own, {}).get(lang)
        if o:
            text += f"\n({o})"
    c0 = str(row.get("comment") or "").strip()
    if c0:
        if en:
            text += f"\n{'Approver' if sup else 'Owner'}'s note: {c0[:300]}"
        else:
            text += f"\nCatatan {'pelulus' if sup else 'pemilik'}: {c0[:300]}"
    return text


# ── 老板那一句（approval_gate._tell_boss 的英 / 马分支）────────────────────────────────────
def boss_line(t: int, *, approved: bool, state: str, more: str, delivered: bool, why: str, lang: str) -> str:
    """与中文 _tell_boss 各分支一一对应。more=还要再批的单号（「#7、#8」·没有 = 空串）。"""
    en = lang != "ms"
    head = (f"Approval #{t} approved" if approved else f"Approval #{t} rejected") if en else \
        (f"Kelulusan #{t} diluluskan" if approved else f"Kelulusan #{t} ditolak")
    m = more.replace("、", ", ")
    if why == "disabled":
        tail = ((". The requester's account has been disabled (they've left), so it wasn't carried out for them and the "
                 "result wasn't sent to them; if it still needs doing, please have a current colleague start it again")
                if approved else ". The requester's account has been disabled (they've left), so the rejection wasn't "
                                 "sent to them") if en else \
            ((". Akaun pemohon telah dinyahaktifkan (sudah berhenti), jadi ia tidak dilaksanakan bagi pihaknya dan "
              "keputusan tidak dihantar kepadanya; jika masih perlu dibuat, sila minta rakan sekerja yang masih bertugas "
              "memulakannya semula") if approved else
             ". Akaun pemohon telah dinyahaktifkan (sudah berhenti), jadi penolakan ini tidak dihantar kepadanya")
    elif why == "gone":
        tail = ((". The requester can't be found in the system (the account may have been deleted, or was never bound to a "
                 "Lucia account), so they're treated as having left: it wasn't carried out for them and the result "
                 "wasn't sent to them; if it still needs doing, please have a current colleague start it again")
                if approved else ". The requester can't be found in the system (the account may have been deleted), so "
                                 "the rejection wasn't sent to them") if en else \
            ((". Pemohon tidak ditemui dalam sistem (akaun mungkin telah dipadam, atau tidak pernah diikat kepada akaun "
              "Lucia), jadi dianggap sudah berhenti: ia tidak dilaksanakan bagi pihaknya dan keputusan tidak dihantar "
              "kepadanya; jika masih perlu dibuat, sila minta rakan sekerja yang masih bertugas memulakannya semula")
             if approved else ". Pemohon tidak ditemui dalam sistem (akaun mungkin telah dipadam), jadi penolakan ini "
                              "tidak dihantar kepadanya")
    else:
        if approved:
            tail = {"done": ". It has been carried out",
                    "again": f". Carrying it on needs one more approval ({m or 'a new approval request'})",
                    "started": ". The colleague has started on it",
                    "unknown": ". The result of carrying on couldn't be confirmed (it may be partly done)",
                    }.get(state, ". It hasn't been completed") if en else \
                {"done": ". Ia telah dilaksanakan",
                 "again": f". Untuk meneruskannya, satu lagi kelulusan diperlukan ({m or 'permohonan kelulusan baharu'})",
                 "started": ". Rakan sekerja telah mula melaksanakannya",
                 "unknown": ". Keputusan susulan tidak dapat disahkan (mungkin separuh siap)",
                 }.get(state, ". Ia belum selesai")
        else:
            tail = ""
        if not delivered:
            tail += "; the result couldn't be delivered to the requester" if en else \
                "; keputusan tidak dapat disampaikan kepada pemohon"
            if why == "external":
                tail += (" (the request came from an external group, so the receipt wasn't posted there, and the direct "
                         "message didn't go through either)" if en else
                         " (permintaan datang daripada kumpulan luar, jadi resit tidak disiarkan di sana, dan mesej terus "
                         "juga tidak berjaya dihantar)")
            tail += ", please tell them in person" if en else ", sila maklumkan kepadanya secara bersemuka"
    return head + tail + "."


# ── 文件那一句（approval_gate._files_line / _channel_files_note 的英 / 马分支）───────────────
def _quote(names: list[str], lang: str) -> str:
    return "\"" + "\", \"".join(names) + "\""


def files_line(saved: list[str], names: list[str], big: list[str] | None, lang: str) -> str:
    """与中文 _files_line 各分支一一对应（网页通知中心·存下了 → 在这条通知上点「Download files」）。"""
    en = lang != "ms"
    n = len(names)
    head = (f"📎 Generated {n} file{'' if n == 1 else 's'} ({', '.join(names)})" if en
            else f"📎 {n} fail dijana ({', '.join(names)})")
    miss = [x for x in names if x not in saved]
    big_names = [x for x in miss if x in (big or [])]
    big_part = f"{_quote(big_names, lang)} {FILES_TOO_BIG['en' if en else 'ms']}" if big_names else ""
    if saved:
        s = (f"{head} — click \"Download files\" on this notification to get "
             f"{'it' if len(saved) == 1 else 'them'} (kept for 7 days)" if en else
             f"{head} — klik \"Muat turun fail\" pada pemberitahuan ini untuk mendapatkannya (disimpan selama 7 hari)")
        if big_part:
            s += f"; {big_part}"
        other = [x for x in miss if x not in big_names]
        if other:
            s += (f"; {_quote(other, lang)} couldn't be saved by the system for now" if en
                  else f"; {_quote(other, lang)} tidak dapat disimpan oleh sistem buat masa ini")
        return s + "."
    if big_names and len(big_names) == len(miss):
        return f"{head}, but {big_part}." if en else f"{head}, tetapi {big_part}."
    if en:
        s = (f"{head}, but couldn't be saved to Notifications (the system couldn't store it for now). If you need it, "
             "please talk to the owner about doing it again")
        return s + (f"; of these, {big_part}." if big_part else ".")
    s = (f"{head}, tetapi tidak dapat disimpan ke Pusat Pemberitahuan (sistem tidak dapat menyimpannya buat masa ini). "
         "Jika perlu, sila bincang dengan pemilik sama ada perlu dibuat semula")
    return s + (f"; antaranya, {big_part}." if big_part else ".")


_CHAN = {"飞书": {"en": "Feishu / Lark", "ms": "Feishu / Lark"}, "企业微信": {"en": "WeCom", "ms": "WeCom"},
         "钉钉": {"en": "DingTalk", "ms": "DingTalk"}, "这个通道": {"en": "this channel", "ms": "saluran ini"}}


def chan_name(chan: str, lang: str) -> str:
    c = str(chan or "")
    hit = _CHAN.get(c, {}).get(lang)
    if hit:
        return hit
    return c if c and not has_cjk(c) else ("this channel" if lang != "ms" else "saluran ini")


def channel_note(key: str, lang: str, **kw: Any) -> str:
    """_channel_files_note 六句的英 / 马写法（key 见下表；names=文件名清单·chan=通道名·head=开头那句·tail=太大说明）。"""
    en = lang != "ms"
    names = [str(x) for x in (kw.pop("names", None) or [])]
    q = _quote(names, lang) if names else ""
    if en:
        kw.setdefault("subj", (f"The file {q}" if len(names) == 1 else f"The files {q}") if names else "The file")
        kw.setdefault("has", "have" if len(names) > 1 else "has")
        kw.setdefault("them", "them" if len(names) > 1 else "it")
    else:
        kw.setdefault("subj", f"Fail {q}" if names else "Fail")
    tbl = {
        "head": ("✅ Approval #{t} approved by {w}. The files {who} generated couldn't be sent in {chan}",
                 "✅ Kelulusan #{t} diluluskan oleh {w}. Fail yang dijana oleh {who} tidak dapat dihantar di {chan}"),
        "to_self": ("{head}:\n", "{head}:\n"),
        "self_ok": ("{subj} {has} been generated but couldn't be sent in {chan}. Open Lucia on the web or desktop — "
                    "the bell at the top right (Notifications) has this approval's files; click \"Download files\" to get "
                    "{them} (kept for 7 days){tail}.",
                    "{subj} telah dijana tetapi tidak dapat dihantar di {chan}. Buka Lucia di web atau desktop — "
                    "loceng di penjuru kanan atas (Pusat Pemberitahuan) ada fail kelulusan ini; klik \"Muat turun fail\" "
                    "untuk mendapatkannya (disimpan selama 7 hari){tail}."),
        "to_boss": ("{head}. The requester hasn't bound a Lucia account — please download the files and pass them on:\n",
                    "{head}. Pemohon belum mengikat akaun Lucia — sila muat turun fail dan serahkan kepadanya:\n"),
        "boss_ok": ("{subj} {has} been generated but couldn't be sent in {chan}. It's been saved to Lucia's "
                    "Notifications (kept for 7 days) — please ask the owner to download {them} and pass {them} to you; "
                    "once you bind a Lucia account, you can download files yourself next time{tail}.",
                    "{subj} telah dijana tetapi tidak dapat dihantar di {chan}. Ia telah disimpan ke Pusat "
                    "Pemberitahuan Lucia (disimpan selama 7 hari) — sila minta pemilik memuat turunnya dan serahkan "
                    "kepada anda; selepas anda mengikat akaun Lucia, anda boleh memuat turunnya sendiri lain kali{tail}."),
        "all_big": ("{subj} {has} been generated but couldn't be sent in {chan}: too large to keep here — "
                    "please ask the colleague in the chat to generate it again.",
                    "{subj} telah dijana tetapi tidak dapat dihantar di {chan}: terlalu besar untuk disimpan di "
                    "sini — sila minta rakan sekerja dalam perbualan menjananya semula."),
        "failed": ("{subj} {has} been generated but couldn't be sent in {chan}, and couldn't be saved to Lucia's "
                   "Notifications either{tail}. If you need it, please talk to the owner about doing it again.",
                   "{subj} telah dijana tetapi tidak dapat dihantar di {chan}, dan juga tidak dapat disimpan ke Pusat "
                   "Pemberitahuan Lucia{tail}. Jika perlu, sila bincang dengan pemilik sama ada perlu dibuat semula."),
    }
    return tbl[key][0 if en else 1].format_map(_Missing(kw))


class _Missing(dict):  # type: ignore[type-arg]
    """format_map 用：模板里没传的占位 → 空串（各句只用到其中几个）。"""
    def __missing__(self, key: str) -> str:
        return ""


# ── 审批链进度（approval_chain.tell_requester 的英 / 马·只给发起人本人）────────────────────────
_STEP_ROLES = {
    "en": {"boss": "the owner", "first": "your manager", "later": "a higher-level manager", "new": "the new approver",
           "acting": "an approver acting for {b}", "behalf": "{a} (on behalf of {b})"},
    "ms": {"boss": "pemilik", "first": "pengurus anda", "later": "pengurus peringkat lebih tinggi",
           "new": "pelulus baharu", "acting": "pelulus yang bertindak bagi pihak {b}", "behalf": "{a} (bagi pihak {b})"},
}


def step_who(name: Any, lang: str, *, step: int = 1, boss: bool = False, acting: Any = "", new: bool = False) -> str:
    """审批链里某一级在英 / 马里的写法：老板层 → the owner；拉丁字母名字照写；名字含汉字 → 第一级 your manager / 往上
    a higher-level manager（改派 = the new approver）；代批人 acting → 「X (on behalf of …)」/「an approver acting for …」。"""
    r = _STEP_ROLES["ms" if lang == "ms" else "en"]
    nm = clean_name(name)
    if boss:
        base = r["boss"]
    elif nm and not has_cjk(nm):
        base = nm
    else:
        base = r["new"] if new else r["first" if int(step or 1) <= 1 else "later"]
    an = clean_name(acting)
    if acting:
        return r["behalf"].format(a=an, b=base) if an and not has_cjk(an) else r["acting"].format(b=base)
    return base


_CS_DEC = {"forwarded": ("agreed", "bersetuju"), "approved": ("agreed", "bersetuju"), "rejected": ("rejected", "menolak"),
           "timeout_up": ("didn't act in time (passed up automatically)",
                          "tidak bertindak tepat pada masanya (dihantar ke atas secara automatik)"),
           "skipped": ("wasn't reached", "tidak sampai giliran"), "pending": ("hasn't acted yet", "belum bertindak"),
           "reassigned": ("reassigned", "ditukar"), "auto_quota": ("passed within limit", "lulus dalam had")}
# 能力组 / 额度项的英 / 马叫法（与前端 i18n_en / i18n_ms 里同一个中文键的译法一致）
_CAP_LOCAL = {
    "quote": ("Quotes & product info", "Sebut harga & maklumat produk"),
    "price_edit": ("Price changes & listing", "Perubahan harga & senarai"),
    "customers": ("Client records & follow-up", "Rekod & susulan pelanggan"),
    "outreach": ("Bulk outreach & client gestures", "Jangkauan pukal & hubungan pelanggan"),
    "biz_data": ("Business data & reports", "Data perniagaan & laporan"),
    "voucher": ("Voucher drafting", "Draf baucar"), "content": ("Content & publishing", "Kandungan & penerbitan"),
    "research": ("Deep research", "Penyelidikan Mendalam"), "web": ("Web lookup", "Carian web"),
    "company_files": ("Company files", "Fail syarikat"), "projects": ("Projects & workflows", "Projek & aliran kerja"),
    "hr": ("Recruiting & résumés", "Pengambilan & resume"),
    "helpers": ("Sub-assistant task splitting", "Pecahan tugas pembantu kecil"),
    "compute": ("Compute with code", "Kira dengan kod"), "bizview": ("Business view", "Gambaran perniagaan"),
    "docs": ("Document & table recognition", "Pengecaman dokumen & jadual"),
}
_QITEM_LOCAL = {"deal_amount": ("Single deal amount", "Amaun urus niaga tunggal"),
                "discount_pct": ("Discount depth", "Kadar diskaun"),
                "price_change_pct": ("Regular price change", "Perubahan harga biasa"),
                "gift_spend": ("Client gift per order", "Hadiah pelanggan setiap pesanan")}


def exception_label(local: dict[str, Any], lang: str) -> str:
    """临时破例放宽了什么（与 temp_exceptions.label 对应）：额度类「Discount depth ≤ 8%」/ 能力类「may use "…"」。"""
    en = lang != "ms"
    key = str(local.get("item") or "")
    if local.get("kind") == "quota":
        name = _QITEM_LOCAL.get(key, (key, key))[0 if en else 1]
        try:
            from poc_pharma.shared import quota_items
            v = quota_items.fmt(key, local.get("value"))
        except Exception:  # noqa: BLE001
            v = str(local.get("value") or "")
        v = v[:-2] + (" people" if en else " orang") if v.endswith(" 人") else v
        return f"{name} ≤ {v}"
    name = _CAP_LOCAL.get(key, (key, key))[0 if en else 1]
    return f"may use \"{name}\"" if en else f"boleh guna \"{name}\""


def progress(local: dict[str, Any], lang: str) -> str:
    """审批链进度那一句（与 approval_chain 里的中文四句一一对应）；认不出的 key → 空串（调用方用中文原句）。"""
    en = lang != "ms"
    t = int(local.get("t") or 0)
    k = str(local.get("key") or "")
    if k == "routed":
        first = step_who(local.get("first"), lang, step=1, boss=bool(local.get("first_boss")))
        if en:
            return (f"Approval #{t} has been passed to {first} for approval"
                    + (" — it goes level by level, with the owner giving final sign-off." if local.get("stepwise")
                       else "."))
        return (f"Kelulusan #{t} telah dihantar kepada {first} untuk kelulusan"
                + (" — kelulusan berperingkat, pemilik memberi kelulusan muktamad." if local.get("stepwise") else "."))
    if k in ("forward", "timeout"):
        prev = step_who(local.get("prev"), lang, step=int(local.get("prev_step") or 1), acting=local.get("acting") or "")
        nxt = step_who(local.get("next"), lang, step=int(local.get("next_step") or 2), boss=bool(local.get("next_boss")))
        if k == "timeout":
            return (f"Approval #{t}: {prev} didn't act on it within the time limit, so it was passed automatically to "
                    f"{nxt} for approval." if en else
                    f"Kelulusan #{t}: {prev} tidak bertindak dalam had masa, jadi ia dihantar secara automatik kepada "
                    f"{nxt} untuk kelulusan.")
        return (f"Approval #{t}: {prev} agreed and passed it to {nxt} for approval." if en else
                f"Kelulusan #{t}: {prev} telah bersetuju dan menghantarnya kepada {nxt} untuk kelulusan.")
    if k == "countersign":   # 会签那几位谁批了谁没批（与 approval_rules.countersign_summary 对应）
        parts = []
        for i, (name, dec) in enumerate(local.get("parts") or [], start=1):
            nm = clean_name(name)
            who = nm if nm and not has_cjk(nm) else (f"approver {i}" if en else f"pelulus {i}")
            parts.append(f"{who} {_CS_DEC.get(str(dec), _CS_DEC['pending'])[0 if en else 1]}")
        if not parts:
            return ""
        return (f"Approval #{t} countersign: " if en else f"Kelulusan #{t} tandatangan bersama: ") + "; ".join(parts) + "."
    if k == "exception":     # 临时破例那一句（与 temp_exceptions._tell_grantee 对应）
        what = exception_label(local, lang)
        until = str(local.get("until") or "").replace("今天", "today" if en else "hari ini")
        once = (", one use only" if en else ", sekali guna sahaja") if local.get("once") else ""
        return (f"Approval #{t} was approved, with a temporary relaxation in this conversation: {what}, valid until "
                f"{until} (exception {local.get('code')}{once})." if en else
                f"Kelulusan #{t} telah diluluskan, dengan kelonggaran sementara dalam perbualan ini: {what}, sah sehingga "
                f"{until} (pengecualian {local.get('code')}{once}).")
    if k == "reassigned":
        nm = step_who(local.get("name"), lang, boss=bool(local.get("boss")), new=True)
        return (f"Approval #{t}: the organization structure changed, so it has been passed to {nm} for approval instead."
                if en else
                f"Kelulusan #{t}: struktur organisasi telah berubah, jadi ia kini dihantar kepada {nm} untuk kelulusan.")
    return ""


# ── 飞书 / 企业微信里回给批复人的那一句（E9-6·按口令的语种·approval_gate.cmd_reply）─────────────────
_CMD_VERDICT = re.compile(r"^(✅ 已批准|⛔ 已驳回)审批单 #(\d+)（签名：(.*)）。(.*)$", re.S)
_CMD_FORWARD = re.compile(r"^✅ 已同意审批单 #(\d+)，已交给(.+?)审批（签名：(.*)）。$", re.S)
_CMD_NOTFOUND = re.compile(r"^没找到待批的审批单 #(\d+)（.*）。$", re.S)
_CMD_TICKET = re.compile(r"^审批单 #(\d+)：(.+?)。?$", re.S)
_CMD_TAIL = {
    "我这就让经办同事继续办，办完在原会话里回。": {
        "en": "I'll have the colleague handling it carry on now and reply in the original conversation once it's done.",
        "ms": "Saya akan minta rakan sekerja yang mengendalikannya meneruskan sekarang dan membalas dalam perbualan asal "
              "setelah selesai."},
    "我这就让经办同事继续办，办完把结果回给他。": {
        "en": "I'll have the colleague handling it carry on now and send them the result once it's done.",
        "ms": "Saya akan minta rakan sekerja yang mengendalikannya meneruskan sekarang dan menghantar keputusan kepadanya "
              "setelah selesai."},
    "这单就不办了，我会如实回复经办同事。": {
        "en": "This request won't go ahead; I'll let the colleague handling it know.",
        "ms": "Permintaan ini tidak akan diteruskan; saya akan maklumkan rakan sekerja yang mengendalikannya."},
}
# 「审批单 #N：…」后半句（approval_gate.LOOKUP_FAILED / PREVIEW_ONLY_AGENTS / approval_chain.MSG）
_CMD_WHY = {
    "暂时查不到这张审批单的类型，为安全起见先不批准，请稍后再试": {
        "en": "its type can't be looked up right now, so to be safe it hasn't been approved — please try again later",
        "ms": "jenisnya tidak dapat disemak buat masa ini, jadi demi keselamatan ia belum diluluskan — sila cuba lagi "
              "kemudian"},
    "这是对外发布单，请到「内容中心」打开预览，看过成片和正文后再点「确认发布」": {
        "en": "this is a publishing approval — open the preview in Content Center, check the video and text, then click "
              "\"Confirm & publish\"",
        "ms": "ini permohonan siaran — buka pratonton di Pusat Kandungan, semak video dan teks, kemudian klik "
              "\"Sahkan & siarkan\""},
    "这张审批单现在不归你审批（上级只能批轮到自己的那一张）": {
        "en": "this approval isn't yours to decide right now (a manager can only decide the one at their own level)",
        "ms": "permohonan ini bukan untuk anda putuskan sekarang (pengurus hanya boleh memutuskan permohonan pada "
              "peringkatnya sendiri)"},
    "这一步已经有人处理了，请刷新后再看": {
        "en": "this step has already been handled — please refresh and check again",
        "ms": "langkah ini sudah dikendalikan — sila muat semula dan semak sekali lagi"},
    "自己发起的单不能自己批": {
        "en": "you can't approve a request you submitted yourself",
        "ms": "anda tidak boleh meluluskan permintaan yang anda hantar sendiri"},
    "老板直接批准或驳回即可": {
        "en": "the owner can simply approve or reject it", "ms": "pemilik boleh terus meluluskan atau menolaknya"},
    "不存在或已被处理": {
        "en": "it doesn't exist or has already been handled", "ms": "ia tidak wujud atau sudah dikendalikan"},
}
_CMD_WHOLE = {
    "审批需要老板本人来哦——如果你就是老板，先在后台「绑飞书」把账号绑上再回我。": {
        "en": "Approvals need the owner in person — if you are the owner, link your Feishu / Lark account in Lucia first, "
              "then reply again.",
        "ms": "Kelulusan perlu dibuat oleh pemilik sendiri — jika anda pemilik, pautkan akaun Feishu / Lark anda dalam "
              "Lucia dahulu, kemudian balas semula."},
    "审批需要老板本人来哦——如果你就是老板，先在 Lucia 里取认领码，在这里发「绑定 认领码」把企业微信绑上再回我。": {
        "en": "Approvals need the owner in person — if you are the owner, get a claim code in Lucia and send it here to "
              "link your WeCom account, then reply again.",
        "ms": "Kelulusan perlu dibuat oleh pemilik sendiri — jika anda pemilik, dapatkan kod tuntutan dalam Lucia dan "
              "hantarkannya di sini untuk memautkan akaun WeCom anda, kemudian balas semula."},
    "审批处理出了点小问题，请稍后再试或用后台「待我审批」。": {
        "en": "Something went wrong while processing the approval. Please try again later, or use My approvals in Lucia.",
        "ms": "Berlaku masalah semasa memproses kelulusan. Sila cuba lagi kemudian, atau gunakan Menunggu kelulusan saya "
              "dalam Lucia."},
    "审批处理出了点小问题，请稍后再试或到 Lucia「经营概览 → 待我审批」处理。": {
        "en": "Something went wrong while processing the approval. Please try again later, or use My approvals in Lucia.",
        "ms": "Berlaku masalah semasa memproses kelulusan. Sila cuba lagi kemudian, atau gunakan Menunggu kelulusan saya "
              "dalam Lucia."},
}


def _sig(by: str, lang: str) -> str:
    """回给批复人自己的签名：拉丁字母名字照写（「 (signed: Wang Li)」），含汉字的不写（英 / 马句子里不夹中文）。"""
    nm = clean_name(by)
    if not nm or has_cjk(nm):
        return ""
    return f" (signed: {nm})" if lang != "ms" else f" (tandatangan: {nm})"


def cmd_reply(text: str, lang: str) -> str:
    """飞书 / 企业微信里回给批复人的那一句：认得出的句式整句换成英 / 马；认不出 → 原句（不丢信息）。"""
    en = lang != "ms"
    s = str(text or "")
    whole = _CMD_WHOLE.get(s)
    if whole:
        return whole["en" if en else "ms"]
    m = _CMD_VERDICT.match(s)
    if m:
        ok, t, sig, tail = m.group(1).startswith("✅"), m.group(2), m.group(3), m.group(4).strip()
        head = (f"✅ Approval #{t} approved" if ok else f"⛔ Approval #{t} rejected") if en else \
            (f"✅ Kelulusan #{t} diluluskan" if ok else f"⛔ Kelulusan #{t} ditolak")
        tl = _CMD_TAIL.get(tail, {}).get("en" if en else "ms", "")
        return head + _sig(sig, lang) + "." + (f" {tl}" if tl else "")
    m = _CMD_FORWARD.match(s)
    if m:
        t, nxt, sig = m.group(1), m.group(2), m.group(3)
        who_next = step_who(nxt, lang, step=2, boss=nxt.strip() == "老板")
        return (f"✅ Approval #{t} agreed and passed to {who_next} for approval" if en else
                f"✅ Kelulusan #{t} dipersetujui dan dihantar kepada {who_next} untuk kelulusan") + _sig(sig, lang) + "."
    m = _CMD_NOTFOUND.match(s)
    if m:
        t = m.group(1)
        return (f"Couldn't find pending approval #{t} — it may have been handled already (My approvals in Lucia shows "
                "them all)." if en else
                f"Tidak menemui permohonan kelulusan #{t} yang menunggu — mungkin sudah dikendalikan (semua ada di "
                "Menunggu kelulusan saya dalam Lucia).")
    m = _CMD_TICKET.match(s)
    if m:
        why = _CMD_WHY.get(m.group(2).strip().rstrip("。").strip(), {}).get("en" if en else "ms")
        if why:
            return (f"Approval #{m.group(1)}: {why}." if en else f"Kelulusan #{m.group(1)}: {why}.")
    return s


def big_tail(names: list[str], lang: str) -> str:
    return f" ({_quote(names, lang)} {FILES_TOO_BIG['en' if lang != 'ms' else 'ms']})" if names else ""


__all__ = ["KINDS", "LOCAL", "approver_kind", "big_tail", "boss_line", "chan_name", "channel_note", "clean_name",
           "clip", "cmd_reply", "files_line", "guess_kind", "has_cjk", "payload_lang", "progress", "receipt", "step_who",
           "ticket_lang", "turn_lang_for_ticket", "who"]
