# ruff: noqa: N802 - 测试名用中文写清楚锁的是什么
"""（审批与界面的语种细节）行为锁。

E9-1 续办说明里的批准人名字：英 / 马里名字含汉字 → 写角色（老板 / 发起人的上级 / 代批人·按单子上实际是谁批的），
     拉丁字母名字照写；中文一字不变。
E9-2 审批回执 / 老板那一句 / 文件那一句按发起人的语种（建单那一轮 → 单子原话 → 界面语言 → 中文）；通知中心认英 / 马句式。
E9-3 多任务拆分保语种：英 / 马原话拆出中文子任务 → 整条不拆。
E9-4 公开演示版认 ?lang=。
E9-5 英文单复数。
数据库 / 缓存库 / 模型一律替身。
"""
from __future__ import annotations

import contextlib
import re
from typing import Any

import pytest

from poc_pharma.shared import approval_gate as ag
from poc_pharma.shared import approval_lang as al
from poc_pharma.shared import approval_turn_note as atn

_CJK = re.compile(r"[㐀-鿿]")
CHAT = "dash:18:7:c49"
MSG_ZH = "给康泰连锁特批让利 5%，本月执行"
MSG_EN = "Need special approval to give ABC Pharmacy 15% off this month"
MSG_MS = "Mohon kelulusan khas untuk diskaun 15% kepada Farmasi ABC bulan ini"


@pytest.fixture(autouse=True)
def _clean_note():
    t1, t2 = atn._NOTE.set(None), atn._TURN_TEXT.set("")
    yield
    atn._NOTE.reset(t1)
    atn._TURN_TEXT.reset(t2)


class _StepConn:
    """审批步替身：只认 approval_lang.SQL_LAST_STEP（最后一个批 / 驳的审批步）与审批门的只读查已批单。"""

    def __init__(self, step: dict[str, Any] | None = None, rows: list[dict[str, Any]] | None = None) -> None:
        self.step, self.rows, self.sql = step, rows or [], []

    async def fetchrow(self, sql: str, *a: Any) -> Any:
        self.sql.append(sql)
        if sql == al.SQL_LAST_STEP:
            return self.step
        return None

    async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
        self.sql.append(sql)
        if "FROM approval_requests WHERE chat_id=$1 AND status='APPROVED'" in sql:
            return [dict(r) for r in self.rows if r["chat_id"] == a[0]]
        return []

    async def execute(self, sql: str, *a: Any) -> str:
        self.sql.append(sql)
        return "OK"

    async def fetchval(self, sql: str, *a: Any) -> Any:
        self.sql.append(sql)
        return None


def _use(monkeypatch: pytest.MonkeyPatch, conn: _StepConn) -> _StepConn:
    @contextlib.asynccontextmanager
    async def _cm(*a: Any, **k: Any) -> Any:
        yield conn
    monkeypatch.setattr(ag, "get_connection", _cm)
    monkeypatch.setattr(ag, "_schema_ready", True)
    return conn


def _step(acting: int | None, approver: int | None, *, deleg: int | None = None, acting_role: str = "",
          approver_role: str = "") -> dict[str, Any]:
    return {"acting_uid": acting, "approver_uid": approver, "delegation_id": deleg,
            "acting_role": acting_role, "approver_role": approver_role}


# ══════════════ E9-1 批准人写法 ══════════════
@pytest.mark.parametrize("by, kind, aud, lang, want", [
    ("老王", "boss", "note", "en", "the owner"),
    ("Wang Li", "boss", "note", "en", "Wang Li"),                                  # 拉丁字母照写（与原来同）
    ("Wang Li", "boss", "requester", "en", "the owner (signed: Wang Li)"),
    ("陈立", "manager", "note", "en", "the requester's manager"),
    ("陈立", "manager", "requester", "en", "your manager"),
    ("Chen Li", "manager", "requester", "en", "Chen Li"),
    ("李伟（代老王批）", "delegate_boss", "note", "en", "an approver acting for the owner"),
    ("李伟（代陈立批）", "delegate_manager", "requester", "en", "an approver acting for your manager"),
    ("李伟（代老王批）", "delegate", "requester", "en", "a delegated approver"),
    ("Lee Wei（代老王批）", "delegate_boss", "requester", "en", "Lee Wei (on behalf of the owner)"),
    ("李伟（代Wang Li批）", "delegate_boss", "requester", "en", "an approver acting for Wang Li"),
    ("Lee Wei（代Wang Li批）", "delegate_boss", "note", "en", "Lee Wei (on behalf of Wang Li)"),
    ("老王", "", "requester", "en", "an authorized approver"),
    ("老王", "boss", "note", "ms", "pemilik"),
    ("陈立", "manager", "note", "ms", "pengurus pemohon"),
    ("陈立", "manager", "requester", "ms", "pengurus anda"),
    ("李伟（代老王批）", "delegate_boss", "requester", "ms", "pelulus yang bertindak bagi pihak pemilik"),
    ("Lee Wei（代陈立批）", "delegate_manager", "requester", "ms", "Lee Wei (bagi pihak pengurus anda)"),
    ("Mr. Wang, Jr", "boss", "requester", "en", "the owner (signed: Mr Wang Jr)"),   # 打断句子的标点去掉
])
def test_E9_1_批准人写法_汉字名写角色_拉丁名照写(by, kind, aud, lang, want):
    assert al.who(by, kind, lang, audience=aud) == want


@pytest.mark.parametrize("row, by, auth, want", [
    ({}, "额度内自动通过（老板设定：单笔 ≤ ¥100,000）", False, "auto"),
    ({"route_mode": "legacy"}, "李伟（代老王批）", False, "delegate_boss"),
    ({"route_mode": "chain"}, "李伟（代陈立批）", False, "delegate"),
    ({}, "李伟（代陈立批）", False, "delegate"),
    ({"route_mode": "legacy"}, "老王", False, "boss"),
    ({"route_mode": "chain"}, "陈立", False, ""),
    ({}, "陈立", False, ""),
    ({"route_mode": "chain", "decided_by_approver": True}, "陈立", True, "manager"),
    ({"route_mode": "chain"}, "老王", True, "boss"),                      # decide 返回的单没有标记 = 老板本人（中文回执同口径）
])
def test_E9_1_只看单子字段猜是谁批的(row, by, auth, want):
    assert al.guess_kind(row, by, authoritative=auth) == want


@pytest.mark.parametrize("step, row, want", [
    (_step(1, 5, acting_role="boss", approver_role="manager"), {"route_mode": "chain"}, "boss"),   # 老板越级
    (_step(5, 5, acting_role="manager", approver_role="manager"), {"route_mode": "chain"}, "manager"),
    (_step(9, None, deleg=3, acting_role="staff"), {}, "delegate_boss"),     # 老板的代批人（legacy 补记的步·单子字段没带 route_mode）
    (_step(9, 5, deleg=3, acting_role="staff", approver_role="manager"), {"route_mode": "chain"}, "delegate_manager"),
    (_step(9, 1, deleg=3, acting_role="staff", approver_role="boss"), {"route_mode": "chain"}, "delegate_boss"),
    (None, {"route_mode": "chain"}, ""),                                                         # 按上级走却没有步：看不出
])
async def test_E9_1_看不出时查审批步(monkeypatch, step, row, want):
    conn = _use(monkeypatch, _StepConn(step))
    got = await al.approver_kind({"ticket_id": 7, **row}, "陈立")
    assert got == want
    assert al.SQL_LAST_STEP in conn.sql


async def test_E9_1_单子字段看得出时一句库都不查(monkeypatch):
    conn = _use(monkeypatch, _StepConn(_step(5, 5, acting_role="manager")))
    assert await al.approver_kind({"ticket_id": 7, "route_mode": "legacy"}, "老王") == "boss"
    assert await al.approver_kind({"ticket_id": 7}, "额度内自动通过（老板设定）") == "auto"
    assert conn.sql == []

    async def _boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("db down")

    @contextlib.asynccontextmanager
    async def _bad(*a: Any, **k: Any) -> Any:
        raise RuntimeError("db down")
        yield  # pragma: no cover
    monkeypatch.setattr(ag, "get_connection", _bad)
    assert await al.approver_kind({"ticket_id": 7, "route_mode": "chain"}, "陈立") == ""       # 查不了 → 看不出（不抛）


def test_E9_1_说明正文_中文一字不变_英马写角色():
    atn.begin(MSG_ZH)
    atn.mark({"ticket_id": 7, "decided_by": "李伟（代老王批）", "route_mode": "legacy"})
    assert atn.note_text().startswith("【审批已通过】审批单 #7 已由李伟（代老王批）批准，这一轮是批准后的续办")
    atn.mark({"ticket_id": 8, "decided_by": "老王", "route_mode": "legacy"})
    assert atn.note_text().startswith("【审批已通过】审批单 #8 已由老王批准，")
    for msg, head in ((MSG_EN, "[Approval granted] Approval #8 has been approved by the owner. "),
                      (MSG_MS, "[Kelulusan diberi] Kelulusan #8 telah diluluskan oleh pemilik. ")):
        atn.begin(msg)
        atn.mark({"ticket_id": 8, "decided_by": "老王", "route_mode": "legacy"})
        assert atn.note_text().startswith(head), atn.note_text()
        assert not _CJK.search(atn.note_text())
    atn.begin(MSG_EN)
    atn.mark({"ticket_id": 9, "decided_by": "陈立", "route_mode": "chain"}, kind="manager")
    assert "approved by the requester's manager. " in atn.note_text()
    atn.mark({"ticket_id": 9, "decided_by": "Chen Li", "route_mode": "chain"}, kind="manager")
    assert "approved by Chen Li. " in atn.note_text()                              # 拉丁字母照写
    # 核销时（只有单子字段·按上级走的单猜不出）沿用续办轮入口 prime 查明的
    atn.mark({"ticket_id": 9, "decided_by": "陈立", "route_mode": "chain"}, kind="manager")
    atn.mark({"ticket_id": 9, "decided_by": "陈立", "route_mode": "chain"})
    assert atn.current()["kind"] == "manager" and "the requester's manager" in atn.note_text()
    # 换了一张单 → 不沿用
    atn.mark({"ticket_id": 10, "decided_by": "陈立", "route_mode": "chain"})
    assert atn.current()["kind"] == "" and "an authorized approver" in atn.note_text()


async def test_E9_1_续办轮入口_英文且名字含汉字才查审批步(monkeypatch):
    monkeypatch.setenv("APPROVAL_GATE", "1")
    row = {"ticket_id": 49, "chat_id": CHAT, "task_text": MSG_EN, "decided_by": "陈立", "status": "APPROVED"}
    conn = _use(monkeypatch, _StepConn(_step(5, 5, acting_role="manager", approver_role="manager"), rows=[row]))
    atn.begin(MSG_EN)
    await atn.prime("client", CHAT, MSG_EN)
    assert atn.current()["kind"] == "manager" and al.SQL_LAST_STEP in conn.sql
    assert "approved by the requester's manager" in atn.note_text()
    # 中文提问：不多查（说明里照旧写登记名）
    conn.sql.clear()
    row_zh = {**row, "task_text": MSG_ZH}
    conn.rows = [row_zh]
    atn.begin(MSG_ZH)
    await atn.prime("client", CHAT, MSG_ZH)
    assert al.SQL_LAST_STEP not in conn.sql and "已由陈立批准" in atn.note_text()
    # 拉丁字母名字：不多查
    conn.sql.clear()
    conn.rows = [{**row, "decided_by": "Chen Li"}]
    atn.begin(MSG_EN)
    await atn.prime("client", CHAT, MSG_EN)
    assert al.SQL_LAST_STEP not in conn.sql and "approved by Chen Li" in atn.note_text()


# ══════════════ E9-2 回执 / 老板那一句 / 文件那一句按发起人的语种 ══════════════
from poc_pharma.shared import notify_format as nf  # noqa: E402

_STATES = [
    ("done", {"state": "done", "resumed": True, "reply": "Quote is ready: 200 cartons, RM 20,510."}),
    ("again", {"state": "again", "reply": "Submitted another approval.",
               "again": [{"ticket_id": 56, "reason": "涉及大额/特殊条款，须经老板审批后再执行。"}]}),
    ("started", {"state": "started"}),
    ("unknown", {"state": "unknown", "reply": "Working on it"}),
    ("failed", {"state": "failed"}),
    ("reply", {"state": "not_run", "reply": "Which customer do you mean?"}),
    ("plain", None),
]


def _row2(**kw: Any) -> dict[str, Any]:
    return {"ticket_id": 12, "agent": "sales", "chat_id": "dash:1:21:main", "task_text": MSG_EN,
            "enterprise_id": 1, **kw}


def test_E9_2_回执_不传语种与传中文_与改前逐字节相同():
    row = _row2(task_text=MSG_ZH)
    for _k, res in _STATES:
        for approved in (True, False):
            base = ag.receipt_text(row, approved=approved, by="老王", res=res, limit=600)
            assert ag.receipt_text(row, approved=approved, by="老王", res=res, limit=600, loc=None) == base
            assert ag.receipt_text(row, approved=approved, by="老王", res=res, limit=600,
                                   loc={"lang": "zh", "kind": "boss"}) == base
            assert base.startswith(("✅ 审批单 #12 老板已批准（签名：老王）", "⛔ 审批单 #12 老板已驳回（签名：老王）"))


@pytest.mark.parametrize("lang", ["en", "ms"])
@pytest.mark.parametrize("key, res", _STATES)
def test_E9_2_回执_英马各分支_不夹中文_通知中心认得出(lang, key, res):
    row = _row2(comment="OK, go ahead")
    for approved in (True, False):
        for by, kind, sup in (("老王", "boss", False), ("陈立", "manager", True), ("Chen Li", "manager", True)):
            r = {**row, "decided_by_approver": True} if sup else row
            txt = ag.receipt_text(r, approved=approved, by=by, res=res, limit=600, loc={"lang": lang, "kind": kind})
            assert not _CJK.search(txt), (key, approved, by, txt)
            p = nf.present(txt, "sales")
            word = ("approved" if approved else "rejected") if lang == "en" else ("diluluskan" if approved else "ditolak")
            head = "Approval" if lang == "en" else "Kelulusan"
            assert p["title"] == f"{head} #12 {word}" and p["kind"] == "approval" and p["ticket"] == 12, (txt, p)
            assert p["agent"] == "Aria"
            if by == "Chen Li":
                assert " Chen Li." in txt
            elif kind == "manager":
                assert ("your manager" if lang == "en" else "pengurus anda") in txt
            else:
                assert ("by the owner." if lang == "en" else "oleh pemilik.") in txt
    done = ag.receipt_text(row, approved=True, by="老王", res=_STATES[0][1], limit=600, loc={"lang": lang, "kind": "boss"})
    if key == "done":
        assert nf.present(done, "sales")["summary"].startswith("Quote is ready")


def test_E9_2_回执_还要再批_原因按语种_长回复截断说明按语种():
    res = {"state": "again", "again": [{"ticket_id": 56, "reason": "涉及大额/特殊条款，须经老板审批后再执行。"}]}
    txt = ag.receipt_text(_row2(), approved=True, by="老王", res=res, limit=600, loc={"lang": "en", "kind": "boss"})
    assert "submitted approval #56 (reason: " in txt and not _CJK.search(txt)
    long = {"state": "done", "reply": "This is a sentence. " * 80}
    txt = ag.receipt_text(_row2(), approved=True, by="老王", res=long, limit=200, loc={"lang": "en", "kind": "boss"})
    assert txt.endswith("…(this is long — the full text is in the Lucia chat)") and "全文" not in txt
    own = ag.receipt_text(_row2(chat_id="relay:workbuddy-secretary:1"), approved=True, by="老王", res=None, limit=600,
                          own=ag.own_source("relay:workbuddy-secretary:1"), loc={"lang": "en", "kind": "boss"})
    assert own.endswith("(You started this through the WorkBuddy secretary, so the result comes straight to you.)")


@pytest.mark.parametrize("lang, saved, big, word", [
    ("en", ["Quote.pdf"], [], "click \"Download files\" on this notification to get it (kept for 7 days)."),
    ("en", ["Quote.pdf", "Contract.pdf"], [], "to get them (kept for 7 days)."),
    ("en", [], ["Deck.pptx"], ", but \"Deck.pptx\" is too large to keep here"),
    ("en", [], [], ", but couldn't be saved to Notifications"),
    ("ms", ["Quote.pdf"], [], "klik \"Muat turun fail\" pada pemberitahuan ini"),
    ("ms", [], [], ", tetapi tidak dapat disimpan ke Pusat Pemberitahuan"),
])
def test_E9_2_文件那一句_英马(lang, saved, big, word):
    names = saved + big or ["Quote.pdf"]
    if not saved and not big:
        names = ["Quote.pdf"]
    s = ag._files_line(saved, names, big, lang=lang)
    assert word in s and not _CJK.search(s), s
    assert ag._files_line(["a.pdf"], ["a.pdf"], []) == ag._files_line(["a.pdf"], ["a.pdf"], [], lang="zh")


def test_E9_2_前端下载按钮认英马回执():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[3] / "frontend" / "src" / "NotifyPanel.tsx").read_text(encoding="utf-8")
    seg = src[src.index("const hasFiles"):src.index("const hasFiles") + 600]
    assert 'Generated \\d+ files?\\b' in seg and '"Download files"' in seg
    assert "\\d+ fail dijana" in seg and '"Muat turun fail"' in seg
    assert '/生成了\\s*\\d+\\s*份文件/' in seg and '"下载文件"' in seg              # 中文那条照旧
    en = ag._files_line(["Quote.pdf"], ["Quote.pdf"], [], lang="en")
    ms = ag._files_line(["Quote.pdf"], ["Quote.pdf"], [], lang="ms")
    assert re.search(r"Generated \d+ files?\b", en) and "Download files" in en
    assert re.search(r"\d+ fail dijana", ms) and "Muat turun fail" in ms


@pytest.mark.parametrize("why, delivered, state", [
    ("", True, "done"), ("", True, "again"), ("", True, "started"), ("", True, "unknown"), ("", True, "not_run"),
    ("", False, "done"), ("external", False, "done"), ("disabled", False, "not_run"), ("gone", False, "not_run"),
])
@pytest.mark.parametrize("lang", ["en", "ms"])
@pytest.mark.parametrize("approved", [True, False])
def test_E9_2_老板那一句_英马_通知中心认得出(why, delivered, state, lang, approved):
    line = al.boss_line(12, approved=approved, state=state, more="#56、#57", delivered=delivered, why=why, lang=lang)
    assert not _CJK.search(line) and line.endswith(".")
    p = nf.present(line, "sales")
    assert p["ticket"] == 12 and p["kind"] == "approval", (line, p)
    assert p["summary"] or (not approved and delivered and not why), (line, p)   # 驳回且送达：老板不收这句（只有标题）
    if state == "again" and approved and not why:
        assert "#56, #57" in line


@pytest.fixture
def notes(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    got: list[dict] = []

    async def ns(text, from_agent="team", eid=None, *, dedup="", to_uid=None, audience=""):
        got.append({"text": text, "to_uid": to_uid, "audience": audience})
        return True
    monkeypatch.setattr("poc_pharma.shared.secretary_outbox.notify_secretary", ns)
    return got


def _done(reply: str = "Quote is ready.", atts: list | None = None) -> Any:
    async def _c(row: Any) -> dict:
        return {"resumed": True, "reply": reply, "why": "", "attachments": atts or [], "state": "done"}
    return _c


async def test_E9_2_网页单_英文发起人_回执与老板那一句都是英文(notes, monkeypatch):
    monkeypatch.setattr(ag, "resume_after_approval", _done())
    assert await ag.notify_requester(_row2(), approved=True, by="老王", by_uid=1) is True
    mine = [n for n in notes if n["to_uid"] == 21]
    boss = [n for n in notes if n["to_uid"] == 1]
    assert mine[0]["text"].startswith("✅ Approval #12 approved by the owner. Aria has carried on:\nQuote is ready.")
    assert boss[0]["text"] == "Approval #12 approved. It has been carried out."
    assert not _CJK.search(mine[0]["text"] + boss[0]["text"])


async def test_E9_2_单子原话是中文派工句_但建单那一轮是英文_按建单语种(notes, monkeypatch):
    monkeypatch.setattr(ag, "resume_after_approval", _done())
    row = _row2(task_text="【报价单审批】给客户 C01（示例贸易）出报价单：纸巾，合计 ¥30,000（超出单笔成交额度）",
                payload='{"lang": "ms"}')
    await ag.notify_requester(row, approved=False, by="陈立", by_uid=1)
    mine = [n for n in notes if n["to_uid"] == 21]
    assert mine[0]["text"].startswith("⛔ Kelulusan #12 ditolak oleh pemilik. ")
    # 没记建单语种、原话是中文 → 照旧中文（与改前一字不差）
    notes.clear()
    await ag.notify_requester({**row, "payload": None}, approved=False, by="陈立", by_uid=1)
    assert [n for n in notes if n["to_uid"] == 21][0]["text"] == "⛔ 审批单 #12 老板已驳回（签名：陈立）。这单先不办了。"


async def test_E9_2_判不出原话_按发起人对话中枢界面语言(notes, monkeypatch):
    kv = {"compute:lang:dash:1:21:main": "en"}

    class _R:
        async def get(self, k: str) -> Any:
            return kv.get(k)

    async def _r() -> _R:
        return _R()
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _r)
    monkeypatch.setattr(ag, "resume_after_approval", _done("Done."))
    await ag.notify_requester(_row2(task_text="D19-C01 x100"), approved=True, by="老王", by_uid=1)
    assert [n for n in notes if n["to_uid"] == 21][0]["text"].startswith("✅ Approval #12 approved by the owner.")
    kv.clear()
    notes.clear()
    await ag.notify_requester(_row2(task_text="D19-C01 x100"), approved=True, by="老王", by_uid=1)
    assert [n for n in notes if n["to_uid"] == 21][0]["text"].startswith("✅ 审批单 #12 老板已批准（签名：老王）")


async def test_E9_2_网页单带文件_文件那一句英文_下载按钮认得出(notes, monkeypatch):
    atts = [{"name": "Quotation_Sample.pdf", "mime": "application/pdf", "b64": "QUJD"}]
    monkeypatch.setattr(ag, "resume_after_approval", _done(atts=atts))

    async def _stash(row: Any, a: Any, uid: Any = None) -> list[str]:
        return ["Quotation_Sample.pdf"]
    monkeypatch.setattr(ag, "stash_files", _stash)
    await ag.notify_requester(_row2(), approved=True, by="老王", by_uid=1)
    t = [n for n in notes if n["to_uid"] == 21][0]["text"]
    assert "📎 Generated 1 file (Quotation_Sample.pdf) — click \"Download files\"" in t and not _CJK.search(t)


async def test_E9_2_上级批的_英文回执写你的上级_查审批步认人(notes, monkeypatch):
    conn = _use(monkeypatch, _StepConn(_step(5, 5, acting_role="manager", approver_role="manager")))
    monkeypatch.setattr(ag, "resume_after_approval", _done())
    row = {**_row2(route_mode="chain"), "decided_by_approver": True}
    await ag.notify_requester(row, approved=True, by="陈立", by_uid=5)
    t = [n for n in notes if n["to_uid"] == 21][0]["text"]
    assert t.startswith("✅ Approval #12 approved by your manager. ")
    # 上级批的不是代批：单子字段已看得出（非老板审批人 + 没有代批签名），一句库都不查
    assert al.SQL_LAST_STEP not in conn.sql
    notes.clear()
    await ag.notify_requester(row, approved=True, by="李伟（代陈立批）", by_uid=9)
    conn.step = _step(9, 5, deleg=3, acting_role="staff", approver_role="manager")
    notes.clear()
    await ag.notify_requester(row, approved=True, by="李伟（代陈立批）", by_uid=9)
    t = [n for n in notes if n["to_uid"] == 21][0]["text"]
    assert t.startswith("✅ Approval #12 approved by an approver acting for your manager. ")


async def test_E9_2_渠道里没发出去的文件_六句都按发起人语种(monkeypatch):
    sent: list[tuple[str, Any]] = []

    async def _nw(text: str, row: Any, *, to_uid: Any = None, audience: str = "") -> bool:
        sent.append(("web", text))
        return True

    async def _tb(text: str, row: Any, **k: Any) -> bool:
        sent.append(("boss", text))
        return True

    async def _stash(row: Any, a: Any, uid: Any = None) -> list[str]:
        return ["Quote.pdf"]
    monkeypatch.setattr(ag, "_notify_web", _nw)
    monkeypatch.setattr(ag, "_to_bosses", _tb)
    monkeypatch.setattr(ag, "stash_files", _stash)
    failed = [{"name": "Quote.pdf", "b64": "QUJD"}]
    row = {"ticket_id": 12, "agent": "sales", "chat_id": "wecom-lee", "task_text": MSG_EN, "requester_uid": 21}
    out = await ag._channel_files_note(row, failed, "企业微信", "老王")
    assert out.startswith("The file \"Quote.pdf\" has been generated but couldn't be sent in WeCom. Open Lucia")
    assert sent[0][1].startswith("✅ Approval #12 approved by the owner. The files Aria generated couldn't be sent in "
                                 "WeCom:\n📎 Generated 1 file")
    sent.clear()
    out = await ag._channel_files_note({**row, "requester_uid": None}, failed, "飞书", "老王")
    assert out.startswith("The file \"Quote.pdf\" has been generated but couldn't be sent in Feishu / Lark. It's been saved")
    assert "The requester hasn't bound a Lucia account" in sent[0][1] and sent[0][0] == "boss"

    async def _none(row: Any, a: Any, uid: Any = None) -> list[str]:
        return []
    monkeypatch.setattr(ag, "stash_files", _none)
    out = await ag._channel_files_note(row, failed, "WhatsApp", "老王")
    assert out.startswith("The file \"Quote.pdf\" has been generated but couldn't be sent in WhatsApp, and couldn't")
    # 马来语
    out = await ag._channel_files_note({**row, "task_text": MSG_MS}, failed, "钉钉", "老王")
    assert out.startswith("Fail \"Quote.pdf\" telah dijana tetapi tidak dapat dihantar di DingTalk")
    # 中文发起人：一字不变
    out = await ag._channel_files_note({**row, "task_text": MSG_ZH}, failed, "企业微信", "老王")
    assert out == "文件「Quote.pdf」已经生成，但没能在企业微信里发出，也没能转存到 Lucia 通知中心。需要的话请找老板商量是否重新办一次。"


class _SubmitConn:
    def __init__(self) -> None:
        self.sql: list[tuple[str, tuple]] = []

    async def fetchval(self, sql: str, *a: Any) -> Any:
        self.sql.append((sql, a))
        return 41 if "INSERT INTO approval_requests" in sql else None

    async def execute(self, sql: str, *a: Any) -> str:
        self.sql.append((sql, a))
        return "OK"


@pytest.mark.parametrize("msg, agent, want", [
    (MSG_EN, "sales", "en"), (MSG_MS, "client", "ms"), (MSG_ZH, "sales", None), ("ok", "sales", None),
    (MSG_EN, "price_page", None),          # 结构化单各自通知：不记
])
async def test_E9_2_建单记下英马语种_中文一句库都不多跑(monkeypatch, msg, agent, want):
    from poc_pharma.shared import turn_lang
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setattr(ag, "_schema_ready", True)
    monkeypatch.setattr(ag, "_bump_rev", lambda *a, **k: _noop())
    monkeypatch.setattr("poc_pharma.shared.ops_notify.notify_oncall", lambda *a, **k: _noop())

    async def _plan(*a: Any, **k: Any) -> Any:
        return None
    monkeypatch.setattr("poc_pharma.shared.approval_chain.plan_for", _plan)
    conn = _SubmitConn()

    @contextlib.asynccontextmanager
    async def _cm(*a: Any, **k: Any) -> Any:
        yield conn
    monkeypatch.setattr(ag, "get_connection", _cm)
    tok = turn_lang.begin(msg)
    try:
        assert await ag.submit("dash:1:21:main", agent, "给示例贸易再让 5 个点", "大额须经老板审批") == 41
    finally:
        turn_lang.end(tok)
    marks = [a for s, a in conn.sql if s.startswith("UPDATE approval_requests SET payload = COALESCE(payload")]
    if want:
        assert marks and f'"lang": "{want}"' in marks[0][1]
    else:
        assert not marks


async def _noop() -> None:
    return None


def _node_ok() -> bool:
    import shutil
    import subprocess
    if not shutil.which("node"):
        return False
    try:
        out = subprocess.run(["node", "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
        major, minor = (int(x) for x in out.lstrip("v").split(".")[:2])
        return (major, minor) >= (22, 6)
    except Exception:  # noqa: BLE001
        return False


def _en_ms_cases() -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for lang in ("en", "ms"):
        for _k, res in _STATES:
            for approved in (True, False):
                out.append((ag.receipt_text(_row2(comment="ok"), approved=approved, by="老王", res=res, limit=600,
                                            loc={"lang": lang, "kind": "boss"}), "sales"))
        out.append((al.boss_line(12, approved=True, state="done", more="", delivered=False, why="external",
                                 lang=lang), "orchestrator"))
        out.append((al.boss_line(12, approved=False, state="", more="", delivered=False, why="", lang=lang), "client"))
        out.append(("✅ " + al.files_line(["a.pdf"], ["a.pdf", "b.pdf"], [], lang), "sales"))
    out.append(("Approval workflow tips: ask your manager first.", "secretary"))      # 不带单号：不当审批回执
    return out


@pytest.mark.skipif(not _node_ok(), reason="需要 node ≥22.6（原生跑 .ts）")
def test_E9_2_英马回执_前端与后端呈现逐字段一致(tmp_path):
    import json
    import subprocess
    from pathlib import Path
    fe = Path(__file__).resolve().parents[3] / "frontend" / "src" / "notifyFormat.ts"
    want = [{"in": [t, f], "out": nf.present(t, f)} for t, f in _en_ms_cases()]
    data = tmp_path / "cases.json"
    data.write_text(json.dumps(want, ensure_ascii=False), encoding="utf-8")
    script = tmp_path / "cmp.mjs"
    script.write_text(
        f'import {{ presentNotify }} from {json.dumps(str(fe))};\n'
        'import fs from "fs";\n'
        'const d = JSON.parse(fs.readFileSync(process.argv[2], "utf8")); const bad = [];\n'
        'for (const c of d) { const o = presentNotify(c.in[0], c.in[1]);\n'
        '  for (const k of Object.keys(c.out)) if (JSON.stringify(o[k]) !== JSON.stringify(c.out[k])) bad.push([k, o[k], c.out[k]]); }\n'
        'console.log(JSON.stringify(bad));\n', encoding="utf-8")
    r = subprocess.run(["node", str(script), str(data)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-800:]
    assert json.loads(r.stdout.strip().splitlines()[-1]) == []
    assert nf.present("Approval workflow tips: ask your manager first.", "secretary")["kind"] == "system"


# ══════════════ E9-3 多任务拆分保语种 ══════════════
class _SplitLLM:
    """假拆分模型：记下请求的 system，返回给定的 JSON。"""

    def __init__(self, raw: str) -> None:
        self.raw, self.systems = raw, []
        self.messages = self

    async def create(self, **kw: Any) -> Any:
        from types import SimpleNamespace
        self.systems.append(kw.get("system") or "")
        return SimpleNamespace(content=[SimpleNamespace(text=self.raw)], usage=None, model="m")


EN_MULTI = "Make a quote for Sample Trading, then show me this month's revenue"
MS_MULTI = "Buat sebut harga untuk Sample Trading, kemudian tunjukkan hasil bulan ini"


async def test_E9_3_锁定同事时整条交他(monkeypatch):
    from poc_pharma import dashboard_api
    llm = _SplitLLM('[{"agent":"sales","task":"出报价"},{"agent":"sales","task":"写话术"}]')
    monkeypatch.setattr(dashboard_api, "_multi_client", lambda: llm)
    assert await dashboard_api._split_tasks(EN_MULTI, "sales") == [{"agent": "sales", "task": EN_MULTI}]


async def test_E9_3_中文消息_提示词与结果一字不变(monkeypatch):
    from poc_pharma import dashboard_api
    raw = '[{"agent":"sales","task":"给宝丰出报价"},{"agent":"cockpit","task":"看本月经营"}]'
    llm = _SplitLLM(raw)
    monkeypatch.setattr(dashboard_api, "_multi_client", lambda: llm)
    got = await dashboard_api._split_tasks("给宝丰出报价，然后看本月经营", None)
    assert got == [{"agent": "sales", "task": "给宝丰出报价"}, {"agent": "cockpit", "task": "看本月经营"}]
    assert "这条消息是" not in llm.systems[0] and "原消息的语言" not in llm.systems[0]
    # 判不出语种（只有一个拉丁词 / 编号）也按中文：不加那一句
    llm2 = _SplitLLM('[{"agent":"sales","task":"D19-C01 x100 出报价"}]')
    monkeypatch.setattr(dashboard_api, "_multi_client", lambda: llm2)
    got = await dashboard_api._split_tasks("D19-C01 x100，再来一份", None)
    assert got == [{"agent": "sales", "task": "D19-C01 x100 出报价"}] and "这条消息是" not in llm2.systems[0]


# ══════════════ E9-4 公开演示版认 ?lang= ══════════════
def _fe(name: str) -> str:
    from pathlib import Path
    return (Path(__file__).resolve().parents[3] / "frontend" / "src" / name).read_text(encoding="utf-8")


def test_E9_4_只在公开演示版里生效_写成能折叠的形状():
    src = _fe("i18n.ts")
    init = src[src.index("let _lang: Lang = (() => {"):src.index("const _subs = new Set")]
    assert init.count("if (__PUBLIC_DEMO__) {") == 1 and "__PUBLIC_DEMO__ &&" not in init
    block = init[init.index("if (__PUBLIC_DEMO__) {"):init.index('    const v = localStorage.getItem("qk_lang");')]
    # 读地址栏 / 改地址栏 / 写本机设置全在演示版那一块里（正常构建整块删掉）
    for k in ("urlLang(window.location.search)", 'u.searchParams.delete("lang")', "window.history.replaceState",
              'localStorage.setItem("qk_lang", q)'):
        assert k in block, k
    assert init.index("if (__PUBLIC_DEMO__) {") < init.index('localStorage.getItem("qk_lang")')   # 链接里的语言优先于上次
    assert 'import { isLang, LAZY, langInfo } from "./i18n_langs";' in src           # 原 import 一行不动（test_b7 锁）
    rest = src.replace(block, "")
    assert rest.count("urlLang") == 1 and 'import { urlLang } from "./i18n_langs";' in rest


@pytest.mark.skipif(not _node_ok(), reason="需要 node ≥22.6（原生跑 .ts）")
def test_E9_4_认得出的写法_15种任一_认不出忽略(tmp_path):
    import json
    import subprocess
    from pathlib import Path
    fe = Path(__file__).resolve().parents[3] / "frontend" / "src" / "i18n_langs.ts"
    cases = {"?lang=en": "en", "?lang=MS": "ms", "?lang=ja": "ja", "?foo=1&lang=de": "de", "?lang=pt-BR": "pt",
             "?lang=zh_CN": "zh", "?lang=id": "id", "?lang=vi": "vi", "?lang=xx": None, "?lang=": None, "": None,
             "?language=en": None, "?lang=e n": None}
    script = tmp_path / "t.mjs"
    script.write_text(f'import {{ urlLang, LANGS }} from {json.dumps(str(fe))};\n'
                      f'const cases = {json.dumps(cases)};\n'
                      'const out = {}; for (const k of Object.keys(cases)) out[k] = urlLang(k);\n'
                      'out.__all = LANGS.map((l) => [l.code, urlLang("?lang=" + l.code)]);\n'
                      'console.log(JSON.stringify(out));\n', encoding="utf-8")
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-800:]
    got = json.loads(r.stdout.strip().splitlines()[-1])
    allv = got.pop("__all")
    assert got == cases
    assert len(allv) == 15 and all(code == v for code, v in allv)


# ══════════════ E9-5 英文单复数 ══════════════
_UNITS = ("项", "条", "份", "次", "天", "人", "家", "张", "位")


@pytest.mark.skipif(not _node_ok(), reason="需要 node ≥22.6（原生跑 .ts）")
def test_E9_5_数量加单位_英文按数量取单复数_中马原样(tmp_path):
    import json
    import subprocess
    from pathlib import Path
    fe = Path(__file__).resolve().parents[3] / "frontend" / "src" / "plural.ts"
    cases = [[1, "items", "en"], [2, "items", "en"], [0, "items", "en"], ["1", "msgs", "en"], ["1,000", "runs", "en"],
             [1, " days", "en"], [3, " days", "en"], [1, "companies", "en"], [1, "people", "en"], [1, "members", "en"],
             [1, "boxes", "en"], [1, "status", "en"], [1, "approval requests", "en"], [1, "项", "en"],
             [1, "项", "zh"], [1, "item", "ms"], [1, " days", "zh"], [None, "items", "en"], ["—", "members", "en"]]
    want = ["1 item", "2 items", "0 items", "1 msg", "1,000 runs", "1 day", "3 days", "1 company", "1 person", "1 member",
            "1 box", "1 status", "1 approval requests", "1 项", "1 项", "1 item", "1  days", "null items", "— members"]
    script = tmp_path / "t.mjs"
    script.write_text(f'import {{ countWith }} from {json.dumps(str(fe))};\n'
                      f'const cases = {json.dumps(cases)};\n'
                      'console.log(JSON.stringify(cases.map(([n, u, l]) => countWith(n, u, l))));\n', encoding="utf-8")
    r = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-800:]
    assert json.loads(r.stdout.strip().splitlines()[-1]) == want


def test_E9_5_词典里这几个单位的英文都是一个词_能变单数():
    en = _fe("i18n_en.ts")
    for u in _UNITS:
        m = re.search(rf'^\s*"{u}": "([^"]*)",', en, re.M)
        assert m and re.fullmatch(r"\s*[A-Za-z]+\s*", m.group(1)), (u, m and m.group(1))


def test_E9_5_拼接处都改用tn_两壳一比一_中文与原来一字不差():
    from pathlib import Path
    src_dir = Path(__file__).resolve().parents[3] / "frontend" / "src"
    alt = "|".join(_UNITS)
    bad_tpl = re.compile(r'\$\{[^{}]+\} \$\{t\("(' + alt + r')"\)\}')
    bad_jsx = re.compile(r'\{[^{}]+\} \{t\("(' + alt + r')"\)\}')
    left: list[str] = []
    for p in list(src_dir.glob("*.tsx")) + list(src_dir.glob("*.ts")):
        if p.name.startswith("i18n"):
            continue
        s = p.read_text(encoding="utf-8")
        left += [f"{p.name}: {m.group(0)}" for m in bad_tpl.finditer(s)]
        left += [f"{p.name}: {m.group(0)}" for m in bad_jsx.finditer(s)]
        if re.search(r"(?<![A-Za-z0-9_.$])tn\(", s) and p.name != "plural.ts":
            assert re.search(r'import \{[^}]*\btn\b[^}]*\} from "\./i18n";', s), p.name
    assert not left, "还有「数量 + 单位」直接拼接：\n" + "\n".join(left)
    md, lm = _fe("ModuleDetail.tsx"), _fe("LiquidModules.tsx")
    calls = re.compile(r'tn\([^"]*"[^"]*"\)')
    assert sorted(calls.findall(md)) == sorted(calls.findall(lm)) and len(calls.findall(md)) >= 20
    i18n = _fe("i18n.ts")
    assert "export function tn(n: unknown, zh: string, ctx?: string): string {" in i18n
    assert "return countWith(n, ctx ? tc(zh, ctx) : t(zh), _lang);" in i18n
    pl = _fe("plural.ts")
    assert 'if (lang !== "en") return `${n} ${unit}`;' in pl                 # 中文 / 马来语 = 原来的 `${n} ${t(zh)}`
    assert "{tn(n, \"项\")}" in _fe("listKit.tsx")                           # 列表分组头
    assert "{tn(g.rows.length, \"项\")}" in _fe("MediaLibrary.tsx")


# ══════════════ E9-2 续：审批链进度通知（交给谁审批 / 上送 / 超时 / 改派）按发起人语种 ══════════════
@pytest.mark.parametrize("local, lang, want", [
    ({"key": "routed", "t": 5, "first": "陈立", "stepwise": True}, "en",
     "Approval #5 has been passed to your manager for approval — it goes level by level, with the owner giving final "
     "sign-off."),
    ({"key": "routed", "t": 5, "first": "Chen Li", "stepwise": False}, "en", "Approval #5 has been passed to Chen Li for approval."),
    ({"key": "forward", "t": 5, "prev": "陈立", "prev_step": 1, "acting": "", "next": "王总", "next_step": 2,
      "next_boss": False}, "en", "Approval #5: your manager agreed and passed it to a higher-level manager for approval."),
    ({"key": "forward", "t": 5, "prev": "王总", "prev_step": 2, "acting": "李伟", "next": "老板", "next_step": 3,
      "next_boss": True}, "en",
     "Approval #5: an approver acting for a higher-level manager agreed and passed it to the owner for approval."),
    ({"key": "timeout", "t": 5, "prev": "陈立", "prev_step": 1, "acting": "", "next": "Wang Zong", "next_step": 2,
      "next_boss": False}, "en",
     "Approval #5: your manager didn't act on it within the time limit, so it was passed automatically to Wang Zong for "
     "approval."),
    ({"key": "reassigned", "t": 5, "name": "赵敏", "boss": False}, "en",
     "Approval #5: the organization structure changed, so it has been passed to the new approver for approval instead."),
    ({"key": "forward", "t": 5, "prev": "陈立", "prev_step": 1, "acting": "", "next": "老板", "next_step": 2,
      "next_boss": True}, "ms", "Kelulusan #5: pengurus anda telah bersetuju dan menghantarnya kepada pemilik untuk kelulusan."),
])
def test_E9_2_审批链进度_英马写法(local, lang, want):
    assert al.progress(local, lang) == want
    assert nf.present(want, "orchestrator")["kind"] == "approval"


async def test_E9_2_审批链进度_发给发起人的那一句按语种_中文原样(monkeypatch):
    from poc_pharma.shared import approval_chain as ac
    from poc_pharma.shared import turn_lang
    got: list[str] = []

    async def _nu(row: Any, uid: int, text: str) -> bool:
        got.append(text)
        return True
    monkeypatch.setattr(ac, "_notify_uid", _nu)
    monkeypatch.setattr(ac, "_im_allowed", lambda eid: False)
    local = {"key": "forward", "t": 5, "prev": "陈立", "prev_step": 1, "acting": "", "next": "老板", "next_step": 2,
             "next_boss": True}
    zh = "审批单 #5：陈立已同意，交给老板审批。"
    row = {"ticket_id": 5, "chat_id": "dash:1:21:main", "requester_uid": 21, "task_text": MSG_ZH, "enterprise_id": 1}
    await ac.tell_requester(row, zh, local=local)                         # 中文发起人：原句
    await ac.tell_requester({**row, "payload": {"lang": "en"}}, zh, local=local)    # 建单那一轮是英文（上送在主服务里）
    tok = turn_lang.begin(MSG_MS)                                          # 建单那一刻：本轮语种
    try:
        await ac.tell_requester(row, zh, local=local)
    finally:
        turn_lang.end(tok)
    await ac.tell_requester({**row, "payload": {"lang": "en"}}, zh)       # 没给结构：原句
    assert got == [zh, "Approval #5: your manager agreed and passed it to the owner for approval.",
                   "Kelulusan #5: pengurus anda telah bersetuju dan menghantarnya kepada pemilik untuk kelulusan.", zh]


async def test_E9_1_英文提问按上级走_第一级审批人汉字名写你的上级_拉丁名照写(monkeypatch):
    from poc_pharma.shared.risk_control import risk_check
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setattr(ag, "_stranger_readonly", lambda: False)
    name = {"v": "陈立"}

    async def _chain(chat_id: str, agent: str, task: str, reason: str, **kw: Any) -> int:
        ag._ROUTE_NOTE.set(name["v"])
        return 50
    monkeypatch.setattr(ag, "submit", _chain)
    _b, reason = risk_check(MSG_EN)
    out = await ag.attach_approval_ticket(reason, agent="client", task=MSG_EN, chat_id=CHAT)
    assert "It goes to your manager first" in out and not _CJK.search(out)
    name["v"] = "Chen Li"
    out = await ag.attach_approval_ticket(reason, agent="client", task=MSG_EN, chat_id=CHAT)
    assert "It goes to Chen Li first" in out
    name["v"] = "陈立"
    _b, reason_ms = risk_check(MSG_MS)
    out = await ag.attach_approval_ticket(reason_ms, agent="client", task=MSG_MS, chat_id=CHAT)
    assert "dihantar kepada pengurus anda dahulu" in out and not _CJK.search(out)


# ══════════════ E9-6 飞书 / 企业微信审批口令认英 / 马说法 ══════════════
@pytest.mark.parametrize("text, want", [
    ("approve 12", (True, 12, "")), ("Approve #12", (True, 12, "")), ("APPROVE 12", (True, 12, "")),
    ("approve12", (True, 12, "")), ("approve 12.", (True, 12, "")), ("approve ＃12", (True, 12, "")),
    ("reject 12, price too low", (False, 12, "price too low")), ("reject 12 - wrong customer", (False, 12, "wrong customer")),
    ("reject #12 too expensive", (False, 12, "too expensive")),       # 带了 # 才许只隔空格写批注
    ("reject 12: call me first", (False, 12, "call me first")),
    ("lulus 12", (True, 12, "")), ("luluskan #7", (True, 7, "")), ("Lulus 3!", (True, 3, "")),
    ("tolak 9, harga terlalu rendah", (False, 9, "harga terlalu rendah")),
])
def test_E9_6_英马口令_只认整句加单号(text, want):
    assert ag.parse_decision_text(text) == want
    import json

    from poc_pharma.main import _parse_approval_cmd
    assert _parse_approval_cmd({"content": json.dumps({"text": text}), "message_type": "text"}) == want


@pytest.mark.parametrize("text", [
    "approve 12 more boxes", "approve 5% discount for ABC", "approve 12 boxes", "approve #12 boxes",
    "approve 12, 13", "approve 12 and 13", "approve #12 & #13", "lulus 12 dan 13", "approve 1.5",
    "approved 12", "please approve 12", "I approve 12", "approve all", "approve", "approve the quote for ABC",
    "tolak 5 peratus", "reject 12 too expensive", "approve 123456789",
])
def test_E9_6_像口令但不是_一张都不批(text):
    assert ag.parse_decision_text(text) is None


@pytest.mark.parametrize("text, kind, lang", [
    ("approve 12 now", "format", "en"), ("reject 12 too expensive", "format", "en"), ("approve #12 boxes", "format", "en"),
    ("approve 12, 13", "multi", "en"), ("approve 12 and 13", "multi", "en"), ("approve all", "multi", "en"),
    ("Reject them all", "multi", "en"), ("approve", "format", "en"), ("approve this one", "format", "en"),
    ("lulus semua", "multi", "ms"), ("tolak 12 nanti", "format", "ms"), ("lulus 12 dan 13", "multi", "ms"),
    ("luluskan ini", "format", "ms"),
    ("approve 5% discount for ABC", "", "en"), ("approve 12 more boxes", "", "en"), ("approve the quote for ABC", "", "en"),
    ("approve 1.5", "", "en"), ("please approve 12", "", "en"),
])
def test_E9_6_像口令却没认出_按口令语种回格式提示(text, kind, lang):
    h = ag.decision_hint(text)
    if not kind:
        assert h == ""
        return
    want = (ag.DECIDE_FORMAT_HINT_L if kind == "format" else ag.DECIDE_MULTI_HINT_L)[lang]
    assert h == want and not _CJK.search(h)
    assert ag.decision_lang(text) == lang


def test_E9_6_中文口令与提示一字不变():
    assert ag.parse_decision_text("批准 12") == (True, 12, "")
    assert ag.parse_decision_text("驳回 #12，价格太低") == (False, 12, "价格太低")
    assert ag.parse_decision_text("同意 5 个点的方案") is None
    assert ag.decision_hint("批准 12 号") == ag.DECIDE_FORMAT_HINT
    assert ag.decision_hint("批准 12, 13") == ag.DECIDE_MULTI_HINT
    assert ag.decision_hint("你好") == "" and ag.decision_lang("批准 12") == "zh" and ag.decision_lang("hello") == "zh"
    for s in ("✅ 已批准审批单 #12（签名：老王）。我这就让经办同事继续办，办完在原会话里回。", "随便一句"):
        assert ag.cmd_reply(s, "zh") == s


_ZH_REPLIES = [
    ("✅ 已批准审批单 #12（签名：老王）。我这就让经办同事继续办，办完在原会话里回。",
     "✅ Approval #12 approved. I'll have the colleague handling it carry on now and reply in the original conversation "
     "once it's done.",
     "✅ Kelulusan #12 diluluskan. Saya akan minta rakan sekerja yang mengendalikannya meneruskan sekarang dan membalas "
     "dalam perbualan asal setelah selesai."),
    ("⛔ 已驳回审批单 #12（签名：Wang Li）。这单就不办了，我会如实回复经办同事。",
     "⛔ Approval #12 rejected (signed: Wang Li). This request won't go ahead; I'll let the colleague handling it know.",
     "⛔ Kelulusan #12 ditolak (tandatangan: Wang Li). Permintaan ini tidak akan diteruskan; saya akan maklumkan rakan "
     "sekerja yang mengendalikannya."),
    ("✅ 已批准审批单 #12（签名：陈立）。我这就让经办同事继续办，办完把结果回给他。",
     "✅ Approval #12 approved. I'll have the colleague handling it carry on now and send them the result once it's done.",
     None),
    ("✅ 已同意审批单 #12，已交给王总审批（签名：陈立）。", "✅ Approval #12 agreed and passed to a higher-level manager for approval.",
     "✅ Kelulusan #12 dipersetujui dan dihantar kepada pengurus peringkat lebih tinggi untuk kelulusan."),
    ("✅ 已同意审批单 #12，已交给老板审批（签名：Chen Li）。",
     "✅ Approval #12 agreed and passed to the owner for approval (signed: Chen Li).", None),
    ("没找到待批的审批单 #12（可能已被处理过，后台「待我审批」可查全部）。",
     "Couldn't find pending approval #12 — it may have been handled already (My approvals in Lucia shows them all).", None),
    ("没找到待批的审批单 #12（可能已被处理过，Lucia「审批中心」可查）。",
     "Couldn't find pending approval #12 — it may have been handled already (My approvals in Lucia shows them all).", None),
    ("审批单 #12：暂时查不到这张审批单的类型，为安全起见先不批准，请稍后再试。",
     "Approval #12: its type can't be looked up right now, so to be safe it hasn't been approved — please try again later.",
     None),
    ("审批单 #12：这是对外发布单，请到「内容中心」打开预览，看过成片和正文后再点「确认发布」。",
     "Approval #12: this is a publishing approval — open the preview in Content Center, check the video and text, then "
     "click \"Confirm & publish\".", None),
    ("审批单 #12：这张审批单现在不归你审批（上级只能批轮到自己的那一张）。",
     "Approval #12: this approval isn't yours to decide right now (a manager can only decide the one at their own level).",
     None),
    ("审批单 #12：自己发起的单不能自己批。", "Approval #12: you can't approve a request you submitted yourself.",
     "Kelulusan #12: anda tidak boleh meluluskan permintaan yang anda hantar sendiri."),
    ("审批单 #12：这一步已经有人处理了，请刷新后再看。", "Approval #12: this step has already been handled — please refresh and check again.",
     None),
    ("审批需要老板本人来哦——如果你就是老板，先在后台「绑飞书」把账号绑上再回我。",
     "Approvals need the owner in person — if you are the owner, link your Feishu / Lark account in Lucia first, then "
     "reply again.", None),
    ("审批需要老板本人来哦——如果你就是老板，先在 Lucia 里取认领码，在这里发「绑定 认领码」把企业微信绑上再回我。",
     "Approvals need the owner in person — if you are the owner, get a claim code in Lucia and send it here to link your "
     "WeCom account, then reply again.", None),
    ("审批处理出了点小问题，请稍后再试或用后台「待我审批」。",
     "Something went wrong while processing the approval. Please try again later, or use My approvals in Lucia.", None),
    ("审批处理出了点小问题，请稍后再试或到 Lucia「经营概览 → 待我审批」处理。",
     "Something went wrong while processing the approval. Please try again later, or use My approvals in Lucia.", None),
]


@pytest.mark.parametrize("zh, en, ms", _ZH_REPLIES)
def test_E9_6_回给批复人的那一句_按口令语种(zh, en, ms):
    assert ag.cmd_reply(zh, "en") == en
    m = ag.cmd_reply(zh, "ms")
    assert not _CJK.search(m), m
    if ms:
        assert m == ms
    assert ag.cmd_reply(zh, "zh") == zh
    assert ag.cmd_reply("审批单 #12：某个新原因。", "en") == "审批单 #12：某个新原因。"      # 认不出的句式：原句（不丢信息）


def test_E9_6_回执锁_各处回话句式都在翻译表里():
    """main.py / wecom/service.py / approval_chain.decide_by_text 里回给批复人的固定句都认得出（加新句忘了翻 → 这里红）。"""
    from poc_pharma.shared import approval_chain as ac
    for v in ac.MSG.values():
        assert ag.cmd_reply(f"审批单 #3：{v}。", "en") != f"审批单 #3：{v}。", v
    for v in list(ag.PREVIEW_ONLY_AGENTS.values()) + [ag.LOOKUP_FAILED + "。"]:
        assert ag.cmd_reply(f"审批单 #3：{v}", "en").startswith("Approval #3: "), v
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    main_src = (root / "main.py").read_text(encoding="utf-8")
    seg = main_src[main_src.index("async def _do_feishu_approval("):main_src.index("async def _feishu_chain_decide(")]
    sends = re.findall(r"_send_reply\(route\[\"client\"\], chat_id,\s*(.{0,6})", seg)
    # 「没送达经办人」那句（_boss_back 的 line）按发起人的语种出（_tell_boss·E9-2），不再按口令转
    assert len(sends) == 7 and all(x.startswith("_loc(") for x in sends if not x.startswith("line)")), sends
    assert 'approval_gate.cmd_reply(reply, str(route.get("cmd_lang") or "zh"))' in main_src
    assert '_appr_route["cmd_lang"] = _approval_cmd_lang(message)' in main_src
    w = (root / "wecom" / "service.py").read_text(encoding="utf-8")
    assert "approval_gate.cmd_reply(await do_approval(userid, *appr)," in w and "approval_gate.decision_lang(text)" in w


async def test_E9_6_飞书老板回英文口令_批了_回英文(monkeypatch):
    from unittest.mock import AsyncMock, patch

    from poc_pharma import main as m
    sent: list[str] = []

    async def _fake_send(_client, _chat, text):
        sent.append(text)
    with patch.object(m, "_send_reply", new=_fake_send), \
         patch("poc_pharma.shared.rbac.role_of", return_value="boss"), \
         patch("poc_pharma.shared.rbac.name_of", return_value="老王"), \
         patch("poc_pharma.shared.approval_gate.decide", new=AsyncMock(return_value={"status": "APPROVED"})), \
         patch("poc_pharma.shared.approval_gate.agent_of", new=AsyncMock(return_value="sales")):
        await m._do_feishu_approval({"client": None, "cmd_lang": "en"}, "chat1", "ou_b", True, 32, "")
        await m._do_feishu_approval({"client": None}, "chat1", "ou_b", True, 33, "")          # 中文口令：原句
    assert sent[0] == ("✅ Approval #32 approved. I'll have the colleague handling it carry on now and reply in the "
                       "original conversation once it's done.")
    assert sent[1] == "✅ 已批准审批单 #33（签名：老王）。我这就让经办同事继续办，办完在原会话里回。"


async def test_E9_6_企业微信老板回马来语口令_批了_回马来语(monkeypatch):
    from poc_pharma.wecom import service as ws
    got: list[tuple] = []
    sent: list[str] = []

    async def _do(userid: str, approved: bool, ticket: int, comment: str) -> str:
        got.append((approved, ticket, comment))
        return f"⛔ 已驳回审批单 #{ticket}（签名：老王）。这单就不办了，我会如实回复经办同事。"

    async def _send(uid: str, text: str) -> bool:
        sent.append(text)
        return True

    async def _no(*a: Any, **k: Any) -> Any:
        return None

    async def _false(*a: Any, **k: Any) -> bool:
        return False
    monkeypatch.setattr(ws, "do_approval", _do)
    monkeypatch.setattr(ws, "_locked_for", _false)
    monkeypatch.setattr(ws, "_detect_bind_code", _no)
    monkeypatch.setattr("poc_pharma.wecom.client.send_text", _send)
    await ws._handle_text("boss1", "tolak 12, harga terlalu rendah")
    assert got == [(False, 12, "harga terlalu rendah")]
    assert sent == ["⛔ Kelulusan #12 ditolak. Permintaan ini tidak akan diteruskan; saya akan maklumkan rakan sekerja "
                    "yang mengendalikannya."]
    sent.clear()
    await ws._handle_text("boss1", "approve all")
    assert sent == [ag.DECIDE_MULTI_HINT_L["en"]]


# ══════════════ 给审批人的通知（新单 / 上送 / 催办 / 改派）按这张单的语种 ══════════════
def _chain_sink(monkeypatch: pytest.MonkeyPatch) -> dict[str, list]:
    from poc_pharma.shared import approval_chain as ac
    sink: dict[str, list] = {"uid": [], "dm": [], "oncall": [], "deleg": []}

    async def _nu(row: Any, uid: int, text: str) -> bool:
        sink["uid"].append((uid, text))
        return True

    async def _dm(uid: int, eid: Any, text: str) -> bool:
        sink["dm"].append((uid, text))
        return True

    async def _hint(row: Any) -> str:
        return f"或在飞书/企业微信里直接回「批准 {int(row['ticket_id'])}」/「驳回 {int(row['ticket_id'])}」"

    async def _deleg(row: Any, delegator: Any, text: str) -> None:
        sink["deleg"].append((row.get("_lang"), text))

    async def _oncall(text: str, eid: Any = None, **k: Any) -> bool:
        sink["oncall"].append(text)
        return True
    monkeypatch.setattr(ac, "_notify_uid", _nu)
    monkeypatch.setattr(ac, "_dm", _dm)
    monkeypatch.setattr(ac, "_hint", _hint)
    monkeypatch.setattr(ac, "_notify_delegate_of", _deleg)
    monkeypatch.setattr("poc_pharma.shared.ops_notify.notify_oncall", _oncall)
    return sink


_ROW_EN = {"ticket_id": 41, "agent": "client", "chat_id": "dash:1:21:main", "task_text": MSG_EN,
           "reason": "涉及大额/特殊条款，须经老板审批后再执行。", "enterprise_id": 1, "route_mode": "chain"}


async def test_拍板1_上级收的新单_上送_改派_催办_按单子语种_中文原样(monkeypatch):
    from poc_pharma.shared import approval_chain as ac
    sink = _chain_sink(monkeypatch)
    await ac.notify_assignee(_ROW_EN, 5, prev="陈立")
    await ac.notify_assignee(_ROW_EN, 5, timeout=True)
    await ac.notify_assignee({**_ROW_EN, "payload": {"lang": "ms"}, "task_text": "给示例贸易再让 5 个点"}, 5, reassigned=True)
    await ac.notify_assignee(_ROW_EN, 5, remind=True)
    texts = [t for _u, t in sink["uid"]]
    assert texts[0] == ("📋 New approval #41｜Iris｜Large amount or special terms (the previous approver agreed)\n"
                        f"Details: {MSG_EN}\nTo handle: in Lucia, go to Approvals → My approvals to agree and pass it on, "
                        "or reject; or reply \"approve 41\" / \"reject 41\" directly in Feishu / Lark / WeCom.")
    assert "(the previous level didn't act in time, so it was passed to you automatically)" in texts[1]
    assert texts[2].startswith("📋 Permohonan kelulusan baharu #41｜Iris｜Amaun besar atau terma khas (struktur organisasi")
    assert texts[3].startswith("⏰ Approval #41 has been waiting for your decision for over a day: Need special approval")
    assert all(not _CJK.search(t) for t in texts[:2] + texts[3:]), texts
    assert [t for _u, t in sink["dm"]] == texts                             # 飞书 / 企业微信私信同一句
    # 中文单：一字不变
    sink["uid"].clear()
    zh = {**_ROW_EN, "task_text": MSG_ZH}
    await ac.notify_assignee(zh, 5, prev="陈立")
    assert sink["uid"][0][1] == (f"📋 新审批单 #41｜Iris｜涉及大额/特殊条款，须经老板审批后再执行。（陈立已同意）\n内容：{MSG_ZH}\n"
                                 "处理：Lucia「审批中心 → 待我审批」同意并上送 / 驳回；或在飞书/企业微信里直接回「批准 41」/「驳回 41」。")


async def test_拍板1_老板层与直达知会_按单子语种(monkeypatch):
    from poc_pharma.shared import approval_chain as ac
    sink = _chain_sink(monkeypatch)
    await ac.notify_boss_layer({**_ROW_EN, "payload": '{"lang": "en"}', "task_text": "【报价单审批】给客户 C01 出报价单"},
                               "Chen Li")
    assert sink["oncall"][0].startswith("📋 New approval #41｜Iris｜Large amount or special terms (Chen Li agreed; "
                                        "awaiting your final decision)\nDetails: ")
    assert sink["oncall"][0].endswith("To handle: in Lucia, go to Business Overview → My approvals to approve or reject "
                                      "with one click; or reply \"approve 41\" / \"reject 41\" directly in Feishu / Lark / "
                                      "WeCom.")
    assert sink["deleg"][0][0] == "en"                                      # 代批人那条同一语种
    sink["oncall"].clear()
    await ac.notify_boss_layer({**_ROW_EN, "task_text": MSG_ZH}, "陈立", timeout=True)
    assert sink["oncall"][0].startswith("📋 新审批单 #41｜Iris｜涉及大额/特殊条款，须经老板审批后再执行。（上一级超时没处理，已自动上送）")
    assert al.fyi(41, "Iris", "王总", MSG_EN, "en").startswith(
        "Approval #41 (Iris) went straight to a higher-level manager for approval — this is just to let you know")
    assert al.delegate_note("老王", 3, "en", boss_layer=True) == "(You're the delegate approver for the owner · D-3)"
    assert al.delegate_note("Chen Li", 4, "ms", boss_layer=False) == "(Anda pelulus wakil bagi Chen Li · D-4)"


@pytest.mark.parametrize("reason, en", [
    ("涉及大额/特殊条款，须经老板审批后再执行。", "Large amount or special terms"),
    ("涉及大额/特殊条款/返点等敏感操作（语义判定），须经老板审批后再执行。",
     "Large amount, special terms or a rebate (flagged by the smart check)"),
    ("金额约 ¥120,000，达到大额审批线（¥100,000），须经老板审批后再执行。",
     "Amount about ¥120,000, reaching the large-amount approval line (¥100,000)"),
    ("报价单毛利须经老板审批", "Gross margin on this quotation needs the owner's approval"),
    ("合同金额超出单笔成交额度，须经审批", "This contract is over the single-deal limit and needs approval"),
    ("让价超出额度，须经审批", "Discount is over the limit and needs approval"),
    ("改价须经老板审批", "Price change needs the owner's approval"),
    ("改价条件有变，须经老板本人审批", "Price conditions changed, so the owner must approve in person"),
    ("CRM 商机金额超出单笔成交额度，须经审批", "CRM deal amount is over the single-deal limit and needs approval"),
    ("某个没见过的原因，须经审批", "Large amount or special terms"),
])
def test_拍板1_单子原因_审批人看的英马说法(reason, en):
    assert al.reason_local(reason, "en") == en
    assert not _CJK.search(al.reason_local(reason, "ms"))


async def test_拍板1_建单那一刻_老板收的新单与代批人那条_按本轮语种(monkeypatch):
    from poc_pharma.shared import turn_lang
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setattr(ag, "_schema_ready", True)
    monkeypatch.setattr(ag, "_bump_rev", lambda *a, **k: _noop())
    got: list[str] = []

    async def _oncall(text: str, eid: Any = None, **k: Any) -> bool:
        got.append(text)
        return True
    monkeypatch.setattr("poc_pharma.shared.ops_notify.notify_oncall", _oncall)

    async def _plan(*a: Any, **k: Any) -> Any:
        return None
    monkeypatch.setattr("poc_pharma.shared.approval_chain.plan_for", _plan)

    async def _hint(t: int, eid: Any = None) -> str:
        return f"或在飞书里直接回「批准 {t}」/「驳回 {t}」"
    monkeypatch.setattr(ag, "decide_hint", _hint)
    conn = _SubmitConn()

    @contextlib.asynccontextmanager
    async def _cm(*a: Any, **k: Any) -> Any:
        yield conn
    monkeypatch.setattr(ag, "get_connection", _cm)
    for msg in (MSG_EN, MSG_ZH):
        tok = turn_lang.begin(msg)
        try:
            await ag.submit("dash:1:21:main", "sales", "给示例贸易再让 5 个点", "涉及大额/特殊条款，须经老板审批后再执行。")
        finally:
            turn_lang.end(tok)
    assert got[0] == ("📋 New approval #41｜Aria｜Large amount or special terms\nDetails: 给示例贸易再让 5 个点\n"
                      "To handle: in Lucia, go to Business Overview → My approvals to approve or reject with one click; "
                      "or reply \"approve 41\" / \"reject 41\" directly in Feishu / Lark.")
    assert got[1] == ("📋 新审批单 #41｜Aria｜涉及大额/特殊条款，须经老板审批后再执行。\n内容：给示例贸易再让 5 个点\n"
                      "处理：Lucia「经营概览 → 待我审批」一键批准/驳回；或在飞书里直接回「批准 41」/「驳回 41」。")


async def test_拍板1_老板层汇总催办_同一家按语种各一条_中文那条一字不变(monkeypatch):
    from poc_pharma.shared import stall_watch as sw
    rows = [{"ticket_id": 12, "agent": "sales", "task_text": "大额订单：给华东总代出 30 万合同", "enterprise_id": 1,
             "age_s": 97200, "payload": None},
            {"ticket_id": 13, "agent": "client", "task_text": "Give ABC 15% off this month", "enterprise_id": 1,
             "age_s": 172800, "payload": None},
            {"ticket_id": 14, "agent": "sales", "task_text": "给示例贸易再让 5 个点", "enterprise_id": 1,
             "age_s": 90000, "payload": {"lang": "ms"}}]
    sent: list[str] = []
    marked: list[list[int]] = []

    class _C:
        async def fetch(self, sql: str, *a: Any) -> list[dict]:
            return rows

        async def execute(self, sql: str, *a: Any) -> None:
            marked.append(sorted(a[0]))

    @contextlib.asynccontextmanager
    async def _cm(*a: Any, **k: Any) -> Any:
        yield _C()

    async def _n(text: str, eid: Any) -> bool:
        sent.append(text)
        return True

    async def _hint(t: int, eid: Any = None) -> str:
        return ""
    monkeypatch.setattr(sw, "get_connection", _cm)
    monkeypatch.setattr(sw, "_notify", _n)
    monkeypatch.setattr(sw, "_multi", lambda: False)
    monkeypatch.setattr(ag, "_schema_ready", True)
    monkeypatch.setattr(ag, "decide_hint", _hint)
    stat = await sw.remind_pending_approvals()
    assert stat == {"found": 3, "notified": 3, "marked": 3} and marked == [[12, 13, 14]]
    assert sent[0].startswith("⏰ 有 1 张审批单挂了超过一天没处理：\n#12 Aria·大额订单：给华东总代出 30 万合同（挂了 1 天 3 小时）")
    assert sent[1] == ("⏰ 1 approval has been waiting for over a day:\n#13 Iris·Give ABC 15% off this month (waiting 2 days)\n"
                       "To handle: in Lucia, go to Business Overview → My approvals to approve or reject with one click.")
    assert sent[2].startswith("⏰ 1 permohonan kelulusan telah menunggu lebih sehari:\n#14 Aria·")
    p = nf.present(sent[1], "orchestrator")
    assert p["title"] == "1 approval pending for over a day" and p["ticket"] == 13 and p["kind"] == "approval"


@pytest.mark.parametrize("lang", ["en", "ms"])
def test_拍板1_通知中心认英马新单_可直接批驳(lang):
    t = al.approver_new(41, "Iris", "涉及大额/特殊条款，须经老板审批后再执行。", MSG_EN,
                        "或在飞书/企业微信里直接回「批准 41」/「驳回 41」", lang, kind="chain", note="prev", prev="Chen Li")
    p = nf.present(t, "orchestrator")
    assert p["actionable"] is True and p["ticket"] == 41 and p["agent"] == "Iris" and p["kind"] == "approval"
    assert p["title"] == ("Approval #41 awaits your decision" if lang == "en" else "Kelulusan #41 menunggu keputusan anda")
    assert "To handle" not in p["body"] and "Untuk mengendalikan" not in p["body"]
    r = nf.present(al.approver_remind(41, MSG_EN, "", lang), "orchestrator")
    assert r["ticket"] == 41 and r["kind"] == "approval" and r["summary"].startswith("Need special approval")
    assert "To handle" not in r["body"] and "Untuk mengendalikan" not in r["body"]


def _approver_cases() -> list[tuple[str, str]]:
    out = []
    for lang in ("en", "ms"):
        for kind, note in (("boss", ""), ("boss", "prev"), ("chain", "timeout"), ("delegate", "")):
            out.append((al.approver_new(41, "Iris", "报价单毛利须经老板审批", MSG_EN, "或在飞书里直接回「批准 41」/「驳回 41」",
                                        lang, kind=kind, note=note, prev="陈立"), "orchestrator"))
        out.append((al.approver_remind(41, MSG_EN, "", lang), "orchestrator"))
        out.append((al.stall_digest([{"ticket_id": 13, "agent": "client", "task_text": "x", "age_s": 90000}],
                                    {"client": "Iris"}, "", lang), "orchestrator"))
        out.append((al.fyi(41, "Iris", "Chen Li", MSG_EN, lang), "orchestrator"))
    return out


@pytest.mark.skipif(not _node_ok(), reason="需要 node ≥22.6（原生跑 .ts）")
def test_拍板1_英马审批人通知_前端与后端呈现逐字段一致(tmp_path):
    import json
    import subprocess
    from pathlib import Path
    fe = Path(__file__).resolve().parents[3] / "frontend" / "src" / "notifyFormat.ts"
    want = [{"in": [t, f], "out": nf.present(t, f)} for t, f in _approver_cases()]
    data = tmp_path / "cases.json"
    data.write_text(json.dumps(want, ensure_ascii=False), encoding="utf-8")
    script = tmp_path / "cmp.mjs"
    script.write_text(
        f'import {{ presentNotify }} from {json.dumps(str(fe))};\n'
        'import fs from "fs";\n'
        'const d = JSON.parse(fs.readFileSync(process.argv[2], "utf8")); const bad = [];\n'
        'for (const c of d) { const o = presentNotify(c.in[0], c.in[1]);\n'
        '  for (const k of Object.keys(c.out)) if (JSON.stringify(o[k]) !== JSON.stringify(c.out[k])) bad.push([k, o[k], c.out[k]]); }\n'
        'console.log(JSON.stringify(bad));\n', encoding="utf-8")
    r = subprocess.run(["node", str(script), str(data)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-800:]
    assert json.loads(r.stdout.strip().splitlines()[-1]) == []


# ══════════════ 会签汇总 / 临时破例那一句按这张单的语种 ══════════════
def test_拍板2_会签与临时破例_英马写法():
    cs = {"key": "countersign", "t": 41, "parts": [("陈立", "approved"), ("Chen Li", "rejected"), ("王总", "pending")]}
    assert al.progress(cs, "en") == "Approval #41 countersign: approver 1 agreed; Chen Li rejected; approver 3 hasn't acted yet."
    assert al.progress(cs, "ms") == ("Kelulusan #41 tandatangan bersama: pelulus 1 bersetuju; Chen Li menolak; "
                                     "pelulus 3 belum bertindak.")
    ex = {"key": "exception", "t": 41, "kind": "quota", "item": "discount_pct", "value": 8, "until": "今天 23:59",
          "code": "E-5", "once": True}
    assert al.progress(ex, "en") == ("Approval #41 was approved, with a temporary relaxation in this conversation: "
                                     "Discount depth ≤ 8%, valid until today 23:59 (exception E-5, one use only).")
    ex2 = {**ex, "kind": "cap", "item": "quote", "until": "11月07日 23:59", "once": False}
    assert "may use \"Quotes & product info\"" in al.progress(ex2, "en") and "one use" not in al.progress(ex2, "en")
    assert not _CJK.search(al.progress({**ex, "item": "gift_spend", "value": 300}, "ms"))
    # 能力组 / 额度项叫法表与代码里的登记表对得上（新加一项忘了翻 → 红）
    from poc_pharma.shared import capability_policy, quota_items
    assert set(capability_policy.GROUPS) <= set(al._CAP_LOCAL), set(capability_policy.GROUPS) - set(al._CAP_LOCAL)
    assert set(quota_items.WIRED) <= set(al._QITEM_LOCAL)        # 预留项（批量触达人数）不接（锁 test_quota_1112）


async def test_拍板2_会签回执与临时破例_经发起人进度那条按语种_中文原样(monkeypatch):
    from poc_pharma.shared import approval_chain as ac
    from poc_pharma.shared import temp_exceptions as te
    got: list[str] = []

    async def _nu(row: Any, uid: int, text: str) -> bool:
        got.append(text)
        return True
    monkeypatch.setattr(ac, "_notify_uid", _nu)
    monkeypatch.setattr(ac, "_im_allowed", lambda eid: False)
    # 会签回执
    monkeypatch.setattr("poc_pharma.shared.approval_rules.ever_had_rules", lambda eid: True)
    steps = [{"step_no": 1, "approver_uid": 5, "decision": "approved", "power": {"kind": "countersign"}},
             {"step_no": 2, "approver_uid": 6, "decision": "pending", "power": {"kind": "countersign"}}]

    async def _steps(t: int) -> list[dict]:
        return steps
    monkeypatch.setattr(ac, "load_steps", _steps)
    monkeypatch.setattr(ac.org_route, "snap_for", lambda eid: None)
    monkeypatch.setattr(ac.org_route, "name_of", lambda snap, uid: {5: "陈立", 6: "Chen Li"}.get(uid, "同事"))
    row = {"ticket_id": 41, "agent": "client", "chat_id": "dash:1:21:main", "requester_uid": 21, "enterprise_id": 1}
    await ac._countersign_receipt({**row, "task_text": MSG_EN})
    await ac._countersign_receipt({**row, "task_text": MSG_ZH})
    assert got[0] == "Approval #41 countersign: approver 1 agreed; Chen Li hasn't acted yet."
    assert got[1].startswith("审批单 #41 会签：陈立 ") and got[1].endswith("。")
    # 临时破例
    got.clear()
    from datetime import UTC, datetime, timedelta

    async def _req(t: int, eid: Any = None) -> dict:
        return {**row, "task_text": MSG_MS}
    monkeypatch.setattr("poc_pharma.shared.approval_gate.get_request", _req)
    exc = {"exception_id": 5, "from_ticket": 41, "enterprise_id": 1, "kind": "quota", "key": "discount_pct",
           "value": 8, "max_uses": 1, "expires_at": datetime.now(UTC) + timedelta(hours=2)}
    await te._tell_grantee(exc)
    assert got[0].startswith("Kelulusan #41 telah diluluskan, dengan kelonggaran sementara dalam perbualan ini: "
                             "Kadar diskaun ≤ 8%, sah sehingga ") and got[0].endswith("(pengecualian E-5, sekali guna sahaja).")
    assert not _CJK.search(got[0])


# ══════════════ 第 9 节配合：主服务批复 / 续办按这张单的语种登记本轮语种（价格红线占位跟着走） ══════════════
async def test_第9节_英文单批复后_回执过价格红线时本轮语种是英文_占位是英文(notes, monkeypatch):
    from poc_pharma.shared import kb_tool, rx_scrub, turn_lang
    seen: list[tuple[str, bool]] = []
    real = rx_scrub.scrub_text

    async def _spy(text: str) -> str:
        seen.append((turn_lang.current(), turn_lang.registered()))
        return await real(text)
    monkeypatch.setattr(rx_scrub, "scrub_text", _spy)

    async def _names() -> list[str]:
        return ["Zentrolix"]
    monkeypatch.setattr(kb_tool, "_rx_product_names", _names)
    monkeypatch.setattr(ag, "resume_after_approval", _done("Zentrolix is RM 120.00 per box, quote attached."))
    assert await ag.notify_requester(_row2(), approved=True, by="老王", by_uid=1) is True
    mine = [n for n in notes if n["to_uid"] == 21][0]["text"]
    assert seen and seen[0] == ("en", True), "回执过价格红线文本侧时本轮语种 = 这张单的语种（英文）"
    assert "120.00" not in mine, "价格红线：受管制品名 + 价格同现照样抹掉"
    if hasattr(rx_scrub, "_PLACEHOLDER_I18N"):   # E6（价格红线替换句按语种）合进来之后：占位是英文
        assert "[not shown per policy]" in mine and "依规不显示" not in mine, mine
    # 返回之后不留登记（补续办巡检一张张办·不串到下一张）
    assert not turn_lang.registered()
    # 中文单：什么都不登记（与改前一样）
    seen.clear()
    notes.clear()
    await ag.notify_requester(_row2(task_text=MSG_ZH), approved=True, by="老王", by_uid=1)
    assert seen and seen[0] == ("zh", False)
    zh = [n for n in notes if n["to_uid"] == 21][0]["text"]
    assert "【依规不显示】" in zh and "120.00" not in zh


async def test_第9节_审批链发起人进度与审批人通知_过价格红线时同样登记(monkeypatch):
    from poc_pharma.shared import approval_chain as ac
    from poc_pharma.shared import turn_lang
    seen: list[str] = []

    async def _scrub(text: str) -> str:
        seen.append(turn_lang.current() if turn_lang.registered() else "-")
        return text
    monkeypatch.setattr(ac, "_scrub", _scrub)
    sink = _chain_sink(monkeypatch)
    monkeypatch.setattr(ac, "_im_allowed", lambda eid: False)
    await ac.tell_requester({**_ROW_EN, "requester_uid": 21}, "审批单 #41：陈立已同意，交给老板审批。",
                            local={"key": "forward", "t": 41, "prev": "陈立", "prev_step": 1, "acting": "",
                                   "next": "老板", "next_step": 2, "next_boss": True})
    await ac.notify_assignee({**_ROW_EN, "payload": {"lang": "ms"}}, 5)
    await ac.notify_assignee({**_ROW_EN, "task_text": MSG_ZH}, 5)
    assert seen == ["en", "ms", "-"] and not turn_lang.registered()
    assert sink["uid"][0][1] == "Approval #41: your manager agreed and passed it to the owner for approval."


def test_第9节_登记入口就是turn_lang自己的_界面同款提示():
    import contextvars

    from poc_pharma.shared import turn_lang

    def _run() -> list[Any]:
        out = []
        for lg in ("en", "ms", "zh", "xx"):
            with al.lang_scope(lg):
                out.append((turn_lang.current(), turn_lang.registered()))
        out.append(turn_lang.registered())
        tok = turn_lang.begin(MSG_ZH)             # 已在同事那一轮里登记过：不覆盖
        with al.lang_scope("en"):
            out.append(turn_lang.current())
        turn_lang.end(tok)
        return out
    assert contextvars.copy_context().run(_run) == [("en", True), ("ms", True), ("zh", False), ("zh", False), False, "zh"]
    assert al.LANG_HINT == {"en": "(Please reply in English.)", "ms": "(Sila balas dalam Bahasa Melayu.)"}
