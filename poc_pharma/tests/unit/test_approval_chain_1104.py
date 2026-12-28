"""全链路审查·审批链（A8 / B8 / C1–C4 + 审批面）行为锁。

覆盖：①飞书 / 企业微信审批口令严格解析 ②建单记网页身份、续办带回 ③回执按渠道只发经办人、老板只收一句
④换中文名字不算同一句 ⑤续办结果分开记 ⑥续办超时 ≥200 秒并复查 ⑦补偿巡检 ⑧前端显示 ⑨驳回批注
⑩详情全文与明细 ⑪提交人显示 ⑫内部代号不外露 ⑬多租户无企业不建单 ⑭企业微信审批口令 ⑮命令行续办 ⑯回执不悄悄截断。
"""
from __future__ import annotations

import contextlib
import json
import pathlib
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from poc_pharma.shared import approval_gate as ag

ROOT = pathlib.Path(__file__).resolve().parents[3]
FE = ROOT / "frontend" / "src"


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _ret(v: Any):
    async def _c(*a: Any, **k: Any) -> Any:
        return v
    return _c


def _msg(text: str) -> dict:
    return {"content": json.dumps({"text": text}), "message_type": "text"}


# ══════════ ① 审批口令严格解析（A8） ══════════

@pytest.mark.parametrize("text, want", [
    ("批准 32", (True, 32, "")),
    ("批准#32", (True, 32, "")),
    ("驳回 #12 价格再谈", (False, 12, "价格再谈")),
    ("驳回 12，价格太低", (False, 12, "价格太低")),
    ("驳回12,太贵", (False, 12, "太贵")),
    ("同意 #5", (True, 5, "")),
    ("通过 ＃9", (True, 9, "")),
    ("拒绝 #7，下次再说", (False, 7, "下次再说")),
])
def test_decision_parser_accepts_whole_commands(text: str, want: tuple) -> None:
    """只认整句「批准 N」「驳回 N」（可带 #）；批注用标点或空格隔开；同意/通过/拒绝必须带 #。"""
    assert ag.parse_decision_text(text) == want
    from poc_pharma.main import _parse_approval_cmd
    assert _parse_approval_cmd(_msg(text)) == want


@pytest.mark.parametrize("text", [
    "同意 5 个点的方案", "通过 2 号方案", "拒绝 3 次就算了", "同意5", "通过 2", "拒绝3",
    "批准 5 个点的方案", "批准5个点", "驳回 3 次", "通过 #2 号方案", "批准 1.5", "批准所有", "帮我查下32号订单",
])
def test_decision_parser_rejects_casual_speech(text: str) -> None:
    """「同意 5 个点的方案」「通过 2 号方案」「拒绝 3 次就算了」这类日常说法不再被当成批复。"""
    assert ag.parse_decision_text(text) is None
    from poc_pharma.main import _parse_approval_cmd
    assert _parse_approval_cmd(_msg(text)) is None


def test_main_uses_shared_strict_parser() -> None:
    """飞书与企业微信共用 approval_gate.parse_decision_text；旧的宽松正则不再存在。"""
    m = _src("poc_pharma/main.py")
    assert "_APPROVAL_RE = re.compile" not in m
    assert "return approval_gate.parse_decision_text(text)" in m
    assert "approval_gate.parse_decision_text(text)" in _src("poc_pharma/wecom/service.py")


# ══════════ ② 建单记网页身份、续办带回（B8） ══════════

class _SubmitConn:
    def __init__(self) -> None:
        self.inserts: list[tuple] = []

    async def fetchval(self, sql: str, *a: Any) -> Any:
        if "INSERT INTO approval_requests" in sql:
            self.inserts.append(a)
            return 41
        return None

    async def execute(self, sql: str, *a: Any) -> None:
        return None


def _cm(conn: Any):
    @contextlib.asynccontextmanager
    async def _c(*a: Any, **k: Any):
        yield conn
    return _c


@pytest.fixture
def quiet(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(ag, "_schema_ready", True)
    monkeypatch.setattr("poc_pharma.shared.ops_notify.notify_oncall", _ret(True))
    monkeypatch.setattr(ag, "_bump_rev", _ret(None))
    yield


async def test_submit_records_web_uid_from_request(quiet, monkeypatch: pytest.MonkeyPatch) -> None:
    """没绑飞书的网页员工（operator 为空）建单时，把网页账号 user_id 一并落库。"""
    from poc_pharma.shared.operator_context import current_web_uid
    conn = _SubmitConn()
    monkeypatch.setattr(ag, "get_connection", _cm(conn))
    tok = current_web_uid.set("42")
    try:
        assert await ag.submit("oc_x", "sales", "给华康连锁出 30 万的合同", "大额须经老板审批") == 41
    finally:
        current_web_uid.reset(tok)
    assert conn.inserts[0][4] == "" and conn.inserts[0][6] == 42


async def test_submit_derives_uid_from_dash_chat(quiet, monkeypatch: pytest.MonkeyPatch) -> None:
    """网页会话键 dash:{eid}:{uid}:{会话}（后端派生）里认出发起人；结构化单的会话键不当 uid。"""
    conn = _SubmitConn()
    monkeypatch.setattr(ag, "get_connection", _cm(conn))
    await ag.submit("dash:3:17:main", "client", "把 P001 批发价改成 50 元", "改价须经老板审批")
    assert conn.inserts[-1][6] == 17
    assert ag._uid_from_chat("relay:dash:3:17:main") == 17
    assert ag._uid_from_chat("dash:3:13800138000:price:ab12", "price_page") is None
    assert ag._uid_from_chat("dash:3:goal:sales") is None


async def test_resume_carries_web_uid(monkeypatch: pytest.MonkeyPatch) -> None:
    """续办带上建单时记下的网页身份：续办那一轮按本人走权限与底价裁剪，不再是「系统」身份。"""
    monkeypatch.setenv("FF_APPROVAL_AUTORESUME", "1")
    sent: dict = {}

    async def ask(url, message, chat_id, operator="", web_uid=""):
        sent.update(operator=operator, web_uid=web_uid)
        return "已办", []
    monkeypatch.setattr(ag, "_ask_agent", ask)
    monkeypatch.setattr(ag, "_status_of", _ret("CONSUMED"))
    row = {"ticket_id": 8, "agent": "client", "chat_id": "dash:2:55:main", "task_text": "把 P001 改成 50 元",
           "requester": "", "requester_uid": 55}
    r = await ag.resume_after_approval(row)
    assert r["state"] == "done" and sent == {"operator": "", "web_uid": "55"}


async def test_ask_agent_posts_web_uid(monkeypatch: pytest.MonkeyPatch) -> None:
    """内部 /ask 请求体带 web_uid（与网页对话同一契约·service_base 入口据此设网页身份线）。"""
    import httpx
    seen: dict = {}

    class _Resp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return {"reply": "ok"}

    class _Client:
        def __init__(self, *a: Any, **k: Any) -> None:
            seen["timeout"] = k.get("timeout")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a: Any) -> bool:
            return False

        async def post(self, url: str, json: dict) -> _Resp:   # noqa: A002
            seen["json"] = json
            return _Resp()
    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    monkeypatch.setattr("poc_pharma.shared.internal_auth.headers", _ret({}))
    await ag._ask_agent("http://x/ask", "m", "dash:1:5:main", operator="", web_uid="5")
    assert seen["json"] == {"message": "m", "chat_id": "dash:1:5:main", "web_uid": "5"}
    assert seen["timeout"] >= 200


async def test_relay_without_identity_never_runs_as_system(monkeypatch: pytest.MonkeyPatch) -> None:
    """转达链丢了发起人身份 → 不续办（绝不拿系统身份去办：权限全放、底价不裁）。"""
    monkeypatch.setenv("FF_APPROVAL_AUTORESUME", "1")
    called = []
    monkeypatch.setattr(ag, "_ask_agent", lambda *a, **k: (called.append(1), _ret(("x", []))())[1])
    r = await ag.resume_after_approval({"ticket_id": 3, "agent": "nova", "chat_id": "relay:secretary-x",
                                        "task_text": "给华康返点 3 个点", "requester": ""})
    assert r["why"] == "no-identity" and r["state"] == "not_run" and not called


async def test_margin_gate_and_price_admin_skip_without_chat(monkeypatch: pytest.MonkeyPatch) -> None:
    """毛利闸 / Iris 改价直接调 submit 的地方：没有来源会话不建单（同 attach 口径），且如实说明。"""
    from poc_pharma.shared import margin_gate as mg
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setattr(mg, "_role", lambda: ("web:9", "sales"))
    monkeypatch.setattr(mg, "_chat_id", lambda: "")
    monkeypatch.setattr(mg, "check_margin", lambda lines: [{"name": "甲", "label": "毛利率低于下限", "detail": "x"}])
    monkeypatch.setattr(ag, "consume_approved", _ret(None))
    boom: list = []
    monkeypatch.setattr(ag, "submit", lambda *a, **k: (boom.append(1), _ret(1)())[1])
    res, _w = await mg.margin_gate([{}], doc_label="报价单", customer_id="C1", customer_name="华康")
    assert res and "没法提交审批单" in res["reply"] and not boom
    src = _src("poc_pharma/agents/client/capabilities/price_admin.py")
    gate = src[src.index("async def _gate("):src.index("async def _rx_blocked(")]
    assert "if not chat_id:" in gate and gate.index("if not chat_id:") < gate.index("_ag.submit(")
    assert "except _ag.NoEnterpriseError:" in gate


# ══════════ ③ 回执按渠道发给经办人、老板只收一句（C1/C2） ══════════

@pytest.fixture
def notes(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    got: list[dict] = []

    async def ns(text, from_agent="team", eid=None, *, dedup="", to_uid=None, audience=""):
        got.append({"text": text, "from": from_agent, "eid": eid, "to_uid": to_uid, "audience": audience})
        return True
    monkeypatch.setattr("poc_pharma.shared.secretary_outbox.notify_secretary", ns)
    return got


def _done(reply: str = "合同已生成") -> Any:
    return _ret({"resumed": True, "reply": reply, "why": "", "attachments": [], "state": "done"})


async def test_dash_receipt_goes_only_to_requester(notes, monkeypatch: pytest.MonkeyPatch) -> None:
    """网页单：长回执只推给发起人本人（to_uid），老板只收「#N 已批准并已办好」一句。"""
    monkeypatch.setattr(ag, "resume_after_approval", lambda row: _done()())
    row = {"ticket_id": 12, "agent": "sales", "chat_id": "dash:1:21:main", "task_text": "t", "enterprise_id": 1}
    assert await ag.notify_requester(row, approved=True, by="王老板", by_uid=1) is True
    mine = [n for n in notes if n["to_uid"] == 21]
    boss = [n for n in notes if n["to_uid"] == 1]
    assert len(mine) == 1 and "Aria 已继续办" in mine[0]["text"] and "合同已生成" in mine[0]["text"]
    assert len(boss) == 1 and boss[0]["text"] == "审批单 #12 已批准并已办好。"
    assert not [n for n in notes if n["to_uid"] is None], "绝不再把写给经办人的话推进全企业通知中心"


async def test_dash_receipt_without_uid_tells_boss_not_delivered(notes, monkeypatch: pytest.MonkeyPatch) -> None:
    """认不出发起人：不广播回执；老板那一句写明「结果没能送达经办人」。"""
    row = {"ticket_id": 13, "agent": "sales", "chat_id": "dash:1:x", "task_text": "t", "enterprise_id": 1}
    assert await ag.notify_requester(row, approved=False, by="王老板", by_uid=1) is False
    assert len(notes) == 1 and notes[0]["to_uid"] == 1
    assert notes[0]["text"].startswith("审批单 #13 已驳回") and "结果没能送达经办人" in notes[0]["text"]


async def test_self_decided_ticket_no_duplicate_boss_line(notes, monkeypatch: pytest.MonkeyPatch) -> None:
    """老板批自己发起的单：回执已经给他了，不再多推一句。"""
    monkeypatch.setattr(ag, "resume_after_approval", lambda row: _done()())
    row = {"ticket_id": 14, "agent": "nova", "chat_id": "dash:1:1:main", "task_text": "t", "enterprise_id": 1}
    await ag.notify_requester(row, approved=True, by="王老板", by_uid=1)
    assert len(notes) == 1 and notes[0]["to_uid"] == 1 and "已继续办" in notes[0]["text"]


@pytest.mark.parametrize("chat_id, kind", [
    ("wecom-zhangsan", "wecom"), ("relay:wecom-zhangsan", "wecom"),
    ("whatsapp-abcd1234", "im"), ("telegram-ffff0000", "im"), ("relay:messenger-1234abcd", "im"),
    ("relay:ou_abcdef0123456789", "dm"),
])
async def test_receipt_routes_by_channel_prefix(notes, monkeypatch: pytest.MonkeyPatch, chat_id: str, kind: str) -> None:
    """企业微信 / 海外通道 / 转达（先剥 relay:）/ 飞书私信各走各的发送接口；外发文字不带内部代号。"""
    sent: list[tuple] = []

    async def _wc(userid, text):
        sent.append(("wecom", userid, text))
        return True

    async def _im(cid, text, **k):   # uid=单子发起人（群里发起的单按本人地址回）
        sent.append(("im", cid, text))
        return True

    async def _dm(persona, open_id, text):
        sent.append(("dm", persona, open_id, text))
        return True
    monkeypatch.setattr("poc_pharma.wecom.client.send_text", _wc)
    monkeypatch.setattr("poc_pharma.channels.router.send_to_chat", _im)
    monkeypatch.setattr("poc_pharma.feishu.group_post.dm_as_persona", _dm)
    monkeypatch.setattr(ag, "resume_after_approval", lambda row: _done("cockpit 已出报表")())
    row = {"ticket_id": 15, "agent": "cockpit", "chat_id": chat_id, "task_text": "t", "requester": "wecom:zhangsan"}
    assert await ag.notify_requester(row, approved=True, by="老板") is True
    assert len(sent) == 1 and sent[0][0] == kind
    if kind == "wecom":
        assert sent[0][1] == "zhangsan"
    if kind == "im":
        assert sent[0][1] == chat_id.removeprefix("relay:")
    if kind == "dm":
        assert sent[0][1] == "orchestrator" and sent[0][2] == "ou_abcdef0123456789"
    assert "cockpit" not in sent[0][-1] and "Atlas" in sent[0][-1]
    assert notes and notes[-1]["text"] == "审批单 #15 已批准并已办好。"
    # 不知道批复人、也查不到老板名单时，这句只给老板（不再按审批类推给老板与经理）
    assert notes[-1]["to_uid"] is None and notes[-1]["audience"] == "boss"


async def test_feishu_receipt_uses_chat_bot_then_nova(notes, monkeypatch: pytest.MonkeyPatch) -> None:
    """飞书：用会话所属机器人发（main 收消息时记的）；它发不出去 → Nova；没记过 → 先单子所属同事的机器人、再 Nova（原来没记过
    就直接 Nova——同事的群里 Nova 未必在）。"""
    posted: list[tuple] = []
    ok_for = {"secretary": False, "orchestrator": True}

    async def _post(persona, chat_id, text):
        posted.append((persona, chat_id))
        return ok_for.get(persona, True)
    monkeypatch.setattr("poc_pharma.feishu.group_post.post_as_persona", _post)
    monkeypatch.setattr("poc_pharma.feishu.colleague.chat_bot", _ret("secretary"))
    row = {"ticket_id": 16, "agent": "sales", "chat_id": "oc_group1", "task_text": "t"}
    assert await ag.notify_requester(row, approved=False, by="老板") is True
    assert posted == [("secretary", "oc_group1"), ("orchestrator", "oc_group1")]
    posted.clear()
    monkeypatch.setattr("poc_pharma.feishu.colleague.chat_bot", _ret(""))
    await ag.notify_requester(row, approved=False, by="老板")
    assert posted == [("sales", "oc_group1")]
    posted.clear()
    ok_for["sales"] = False
    await ag.notify_requester(row, approved=False, by="老板")
    assert posted == [("sales", "oc_group1"), ("orchestrator", "oc_group1")]


async def test_all_channels_fail_boss_is_told(notes, monkeypatch: pytest.MonkeyPatch) -> None:
    """所有渠道都发不出：推一条到老板通知中心，写明「结果没能送达经办人」。"""
    monkeypatch.setattr("poc_pharma.wecom.client.send_text", _ret(False))
    monkeypatch.setattr(ag, "resume_after_approval",
                        lambda row: _ret({"resumed": False, "reply": "", "why": "off", "state": "not_run"})())
    row = {"ticket_id": 17, "agent": "sales", "chat_id": "wecom-lisi", "task_text": "t", "enterprise_id": 4}
    assert await ag.notify_requester(row, approved=True, by="老板", by_uid=2) is False
    assert notes[-1]["to_uid"] == 2 and notes[-1]["eid"] == 4
    assert notes[-1]["text"].startswith("审批单 #17 已批准，执行未完成") and "结果没能送达经办人" in notes[-1]["text"]


async def test_channel_route_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    """海外通道：处理对内消息时记下回信地址（加密存），审批回执经 send_to_chat 发回同一个人。"""
    from poc_pharma.channels import base, router
    from poc_pharma.channels.base import InboundMessage
    store: dict = {}

    class _R:
        async def set(self, k, v, ex=None):
            store[k] = v

        async def get(self, k):
            return store.get(k)
    monkeypatch.setattr(base, "redis", _ret(_R()))
    sent: list = []

    class _Ad:
        def configured(self) -> bool:
            return True

        async def send_text(self, msg, text):
            sent.append((msg.channel, msg.account, msg.sender_id, text))
            return True
    monkeypatch.setitem(router.ADAPTERS, "whatsapp", _Ad())
    msg = InboundMessage(channel="whatsapp", account="PN1", sender_id="60123456789", conversation_id="60123456789")
    await router.remember_route("whatsapp-abc", msg)
    assert "60123456789" not in json.dumps(list(store.values())) or store["chan:route:whatsapp-abc"].startswith("plain:")
    assert await router.send_to_chat("whatsapp-abc", "审批单 #1 老板已批准") is True
    assert sent == [("whatsapp", "PN1", "60123456789", "审批单 #1 老板已批准")]
    assert await router.send_to_chat("whatsapp-unknown", "x") is False
    # 群会话号按群算：回信地址按「会话 × 本人账号」存——B 后叫机器人不会盖掉 A 的地址；群没放行的只私聊本人
    monkeypatch.setitem(router.ADAPTERS, "telegram", _Ad())
    a = InboundMessage(channel="telegram", account="B1", sender_id="111", conversation_id="-100200", is_group=True)
    b = InboundMessage(channel="telegram", account="B1", sender_id="222", conversation_id="-100200", is_group=True)
    await router.remember_route("telegram-grp", router._private_of(a), uid="11", group=True)
    await router.remember_route("telegram-grp", router._private_of(b), uid="22", group=True)
    await router.remember_route("telegram-grp", router._private_of(b), uid="", group=True)   # 没账号的不记
    assert "chan:route:telegram-grp" not in store, "群会话从不按会话号记"
    assert await router.send_to_chat("telegram-grp", "A 的回执", uid=11) is True
    assert sent[-1] == ("telegram", "B1", "111", "A 的回执"), "A 的单回执给 A 本人（原来会私聊给后叫的 B）"
    assert await router.send_to_chat("telegram-grp", "认不出本人", uid=None) is False, "认不出本人绝不发给群里别人"
    assert "uid=web_uid if msg.is_group else \"\", group=msg.is_group" in _src("poc_pharma/channels/router.py")


def test_feishu_webhook_remembers_chat_bot() -> None:
    """main 收到飞书消息就记一笔「这个会话是哪个机器人在接」（审批回执用）。"""
    m = _src("poc_pharma/main.py")
    assert 'background_tasks.add_task(_colb.mark_chat_bot, chat_id, route["name"])' in m
    assert "by_uid=_by_uid" in m and "approval_gate.uid_of_open_id(open_id)" in m


# ══════════ ④ 换中文名字不算同一句（C3） ══════════

@pytest.mark.parametrize("a, b", [
    ("给华康连锁出30万的合同", "给康泰连锁出30万的合同"),
    ("给张三特批5万额度", "给李四特批5万额度"),
    ("给华康连锁出30万的合同", "给华泰连锁出30万的合同"),        # 换了一个字也是换了人
    ("帮华康连锁申请返点3个点", "帮康泰药房申请返点3个点"),
])
def test_same_sentence_rejects_name_swap(a: str, b: str) -> None:
    """其余文本里连续 2 个及以上汉字不同（或替换了汉字）= 不同句。"""
    assert ag._same_sentence(a, b) is False
    assert ag._same_sentence(b, a) is False


def test_same_sentence_still_tolerates_retyping() -> None:
    """只增删单个虚词（的 / 了）或只差标点空格，仍认作同一句（续办与经办人重敲不受影响）。"""
    assert ag._same_sentence("给华康连锁出30万的合同", "给华康连锁出30万合同") is True
    assert ag._same_sentence("给华康连锁出30万的合同", "给华康连锁出 30万 的合同。") is True
    assert ag._same_sentence("给华康连锁出30万的合同", "给华康连锁出30万的合同") is True


class _ConsumeConn:
    def __init__(self, rows: list[dict]) -> None:
        self.rows, self.consumed = rows, []

    async def fetch(self, sql: str, *a: Any) -> list[dict]:
        return list(self.rows)

    async def fetchrow(self, sql: str, *a: Any) -> Any:
        if "SET status='CONSUMED'" in sql:
            self.consumed.append(a[0])
            return {**self.rows[0], "status": "CONSUMED"}
        return None

    async def execute(self, *a: Any) -> None:
        return None


async def test_consume_refuses_other_customer(monkeypatch: pytest.MonkeyPatch) -> None:
    """批「华康连锁」的单不能被「康泰连锁」核销；原句照常核销。"""
    from poc_pharma.shared import webauth

    class _NoRedis:
        async def get(self, k):
            return None

        async def set(self, *a, **k):
            return True
    monkeypatch.setattr(webauth, "_get_redis", _ret(_NoRedis()))
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setattr(ag, "_schema_ready", True)
    conn = _ConsumeConn([{"ticket_id": 5, "task_text": "给华康连锁出30万的合同", "status": "APPROVED", "chat_id": "oc_1"}])
    monkeypatch.setattr(ag, "get_connection", _cm(conn))
    assert await ag.consume_approved("oc_1", "给康泰连锁出30万的合同") is None and conn.consumed == []
    got = await ag.consume_approved("oc_1", "给华康连锁出30万的合同。")
    assert got and got["ticket_id"] == 5 and conn.consumed == [5]


# ══════════ ⑤ 续办结果分开记（C4） ══════════

async def test_resume_records_state_in_payload(monkeypatch: pytest.MonkeyPatch) -> None:
    """续办开始记 resume_started_at，结束记 resume_state（done / not_run / failed …）。"""
    monkeypatch.setenv("FF_APPROVAL_AUTORESUME", "1")
    marks: list[dict] = []

    async def _mark(t, fields):
        marks.append(fields)
        return True
    monkeypatch.setattr(ag, "_mark_payload", _mark)
    monkeypatch.setattr(ag, "_ask_agent", _ret(("回复了但没核销", [])))
    monkeypatch.setattr(ag, "_status_of", _ret("APPROVED"))
    row = {"ticket_id": 9, "agent": "sales", "chat_id": "oc_1", "task_text": "x", "requester": "ou_1"}
    r = await ag.resume_after_approval(row)
    assert r["state"] == "not_run" and "resume_started_at" in marks[0] and marks[-1]["resume_state"] == "not_run"
    monkeypatch.setenv("FF_APPROVAL_AUTORESUME", "0")
    r = await ag.resume_after_approval(row)
    assert r["state"] == "not_run" and r["why"] == "off" and marks[-1]["resume_state"] == "not_run"


def test_outcome_of_distinguishes_states() -> None:
    """已办好 / 已开始办 / 未执行 / 执行失败 / 已过期 分开；结构化单按各自执行留痕。"""
    now = datetime.now(UTC)
    old = now - timedelta(days=8)
    oc = ag.outcome_of
    assert oc({"status": "PENDING"}) == "" and oc({"status": "REJECTED"}) == ""
    assert oc({"status": "CONSUMED", "agent": "sales"}, {"resume_state": "not_run"}) == "done"
    assert oc({"status": "CONSUMED", "agent": "sales"}, {"resume_state": "started"}) == "started"
    assert oc({"status": "APPROVED", "agent": "sales", "decided_at": now}, {"resume_state": "failed"}) == "failed"
    assert oc({"status": "APPROVED", "agent": "sales", "decided_at": now}, {"resume_state": "not_run"}) == "not_run"
    assert oc({"status": "APPROVED", "agent": "sales", "decided_at": old}, {"resume_state": "not_run"}) == "expired"
    assert oc({"status": "APPROVED", "agent": "price_page", "decided_at": old}, {"executed": True}) == "done"
    assert oc({"status": "APPROVED", "agent": "content_pub"}, {"exec_error": True}) == "failed"
    assert oc({"status": "APPROVED", "agent": "price_page"}, {"exec_started": True}) == "started"


async def test_approvals_list_returns_outcome_and_decided_at(monkeypatch: pytest.MonkeyPatch) -> None:
    """列表接口带回 outcome 与 decided_at；列表与计数用同一批行。"""
    from poc_pharma import dashboard_api as d
    now = datetime.now(UTC)
    rows = [{"ticket_id": i, "status": "PENDING" if i % 2 else "CONSUMED", "agent": "sales", "task_text": "t",
             "reason": "r", "requester": "", "created_at": now, "decided_at": now} for i in range(1, 81)]

    async def _list(status, eid=None):
        return rows
    monkeypatch.setattr(ag, "list_requests", _list)
    monkeypatch.setattr(ag, "outcomes", _ret({2: {"resume_state": "done", "requester_uid": None}}))
    out = await d.approvals_list(all=1, user={"enterprise_id": None, "role": "boss"})   # 角色空不再当老板
    assert len(out["items"]) == 80 and out["pending"] == sum(1 for it in out["items"] if it["status"] == "PENDING")
    it2 = next(it for it in out["items"] if it["ticket"] == 2)
    assert it2["outcome"] == "done" and it2["decided_at"].startswith(str(now.year))


# ══════════ ⑥ 续办超时 ≥200 秒，超时后复查再定回执 ══════════

def test_resume_timeout_not_shorter_than_200s() -> None:
    assert ag._RESUME_TIMEOUT >= 200 and ag._RESUME_TIMEOUT_MIN == 200.0
    assert "max(_RESUME_TIMEOUT_MIN," in _src("poc_pharma/shared/approval_gate.py")


async def test_timeout_then_recheck(monkeypatch: pytest.MonkeyPatch) -> None:
    """超时后隔一会儿再查：已被核销=已开始办（回执不叫人重发）；还是 APPROVED=执行失败（才请重发）；连不上不复查。"""
    import httpx
    monkeypatch.setenv("FF_APPROVAL_AUTORESUME", "1")
    monkeypatch.setenv("APPROVAL_RESUME_RECHECK_S", "0")
    slept: list = []

    async def _sleep(s):
        slept.append(s)
    monkeypatch.setattr(ag.asyncio, "sleep", _sleep)

    async def _timeout(*a, **k):
        raise httpx.ReadTimeout("slow")
    monkeypatch.setattr(ag, "_ask_agent", _timeout)
    row = {"ticket_id": 10, "agent": "sales", "chat_id": "oc_1", "task_text": "x", "requester": "ou_1"}
    monkeypatch.setattr(ag, "_status_of", _ret("CONSUMED"))
    r = await ag.resume_after_approval(row)
    assert r["state"] == "started" and slept == [0.0]
    txt = ag.receipt_text(row, approved=True, by="老板", res=r, limit=600)
    assert "不用再发一遍" in txt and "把原请求再发一遍" not in txt
    monkeypatch.setattr(ag, "_status_of", _ret("APPROVED"))
    r = await ag.resume_after_approval(row)
    assert r["state"] == "failed" and "再发一遍" in ag.receipt_text(row, approved=True, by="老板", res=r, limit=600)
    slept.clear()

    async def _refused(*a, **k):
        raise httpx.ConnectError("down")
    monkeypatch.setattr(ag, "_ask_agent", _refused)
    r = await ag.resume_after_approval(row)
    assert r["state"] == "failed" and slept == []


# ══════════ ⑦ 补偿巡检 ══════════

class _SweepConn:
    def __init__(self, ids: list[int], claim_ok: set[int]) -> None:
        self.ids, self.claim_ok, self.sqls = ids, claim_ok, []

    async def execute(self, *a: Any) -> None:
        return None

    async def fetch(self, sql: str, *a: Any) -> list[dict]:
        self.sqls.append((sql, a))
        return [{"ticket_id": i} for i in self.ids]

    async def fetchrow(self, sql: str, *a: Any) -> Any:
        self.sqls.append((sql, a))
        if a[0] in self.claim_ok:
            return {"ticket_id": a[0], "chat_id": "oc_1", "agent": "sales", "task_text": "x", "status": "APPROVED",
                    "requester": "ou_1", "requester_uid": None, "decided_by": "王老板", "comment": "",
                    "enterprise_id": 1, "reason": "r"}
        return None


async def test_sweep_resumes_lost_tickets_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """已批准超过 N 分钟没续办记录的普通单补续办一次；认领失败（别处已补/已有结果）就跳过。"""
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setenv("FF_APPROVAL_AUTORESUME", "1")
    monkeypatch.setattr(ag, "_schema_ready", True)
    conn = _SweepConn([3, 4], claim_ok={3})
    monkeypatch.setattr(ag, "get_connection", _cm(conn))
    done: list = []

    async def _nr(row, *, approved, by, by_uid=None):
        done.append((row["ticket_id"], approved, by))
        return True
    monkeypatch.setattr(ag, "notify_requester", _nr)
    assert await ag.sweep_unresumed() == 1 and done == [(3, True, "王老板")]
    sel = conn.sqls[0][0]
    assert "status='APPROVED'" in sel and "resume_state" in sel and "resume_swept_at" in sel
    assert "interval '30 minutes'" in sel and conn.sqls[0][1][1:] == (600, 7200)
    # 对外发送单同属结构化单；开放接口建的单同属结构化单（单子内容来自外部系统·绝不拿去对话续办）
    assert set(conn.sqls[0][1][0]) == {"account", "price_page", "content_pub", "outbound", "open_api"}
    claim = conn.sqls[1][0]
    assert "resume_swept_at" in claim and "status='APPROVED'" in claim
    # 普通单的补续办单独起任务（不再和价格页补偿串在一个循环里把它饿死）
    assert "asyncio.create_task(approval_gate.sweep_unresumed())" in _src("poc_pharma/shared/price_page_approval.py")


async def test_sweep_off_in_unit_mode_or_when_autoresume_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPROVAL_GATE", "0")
    assert await ag.sweep_unresumed() == 0
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setenv("FF_APPROVAL_AUTORESUME", "0")
    assert await ag.sweep_unresumed() == 0


# ══════════ ⑧ 前端显示 / ⑨ 驳回批注 ══════════

def test_frontend_detail_local_time_and_outcome_labels() -> None:
    """详情时间按本地时区（toDate）；「已批准」按续办结果分开写；提交人查不到名字显示「某员工」。"""
    s = (FE / "ApprovalSheets.tsx").read_text(encoding="utf-8")
    assert 'String(iso).replace("T", " ")' not in s and "const d = toDate(iso);" in s
    for k in ("已批准 · 已办好", "已批准 · 已开始办", "已批准 · 未执行（需重发）", "已批准 · 执行失败", "已批准 · 已过期"):
        assert k in s
    assert '["批复时间", when(it.decided_at)]' in s and 'requester_masked ? "某员工"' in s
    assert "api.approvalDetail(Number(it0.ticket))" in s


def test_frontend_reject_note_dialog() -> None:
    """驳回时弹可选批注框（2.0 卡片与通知面板都走 decideAppr），写进 comment。"""
    cf = (FE / "confirm.tsx").read_text(encoding="utf-8")
    assert "export function uiConfirmNote(" in cf and "<textarea" in cf
    app = (FE / "LiquidApp.tsx").read_text(encoding="utf-8")
    body = app[app.index("const decideAppr = async"):app.index("const decideAppr = async") + 1400]
    assert 'action === "reject" && comment === undefined' in body and "uiConfirmNote(" in body
    assert "api.approvalsDecide(ticket, action, note)" in body
    assert 'decideAppr(tk, "reject")' in app
    nd = app[app.index("onDecide={async (n, action) => {"):app.index("onDecide={async (n, action) => {") + 500]
    assert 'action === "approve" && !(await uiConfirm(' in nd and "if (!(await decideAppr(n.ticket, action))) return;" in nd


def test_frontend_version_probe_backs_off() -> None:
    """版本探测失败不永久停：退避重试（最长 5 分钟）。"""
    g = (FE / "GoalsPanel.tsx").read_text(encoding="utf-8")
    assert "_apDead" not in g and "_apDelay = Math.min(AP_MAX, _apDelay * 2);" in g
    for f in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        s = (FE / f).read_text(encoding="utf-8")
        seg = s.split("approvalsVersion", 1)[1][:700]
        assert "catch { delay = Math.min(300000, delay * 2); }" in seg, f


# ══════════ ⑩ 详情全文与明细 ══════════

async def test_detail_returns_full_text_and_masked_price_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """详情接口回全文；价格导入单列明细，受管制品类的价格一律不出。"""
    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import rx_categories
    long_task = "价格页·导入「三季度.xlsx」" + "说明" * 300
    payload = {"kind": "import_commit", "filename": "三季度.xlsx", "rows": [
        {"row": 2, "product_id": "P1", "product_name": "保温杯", "category": "日用", "action": "update",
         "factory": 10, "wholesale": 20, "retail": 30, "vip": 25, "sensitive": False, "warnings": []},
        {"row": 3, "product_id": "P2", "product_name": "某管制品", "category": "受管制类", "action": "update",
         "factory": 11, "wholesale": 22, "retail": 33, "vip": 28, "sensitive": False, "warnings": []},
        {"row": 4, "product_id": "P3", "product_name": "某处方品", "category": "日用", "action": "update",
         "factory": 12, "wholesale": 24, "retail": 36, "vip": 30, "sensitive": True, "warnings": []}]}
    row = {"ticket_id": 21, "status": "APPROVED", "agent": "price_page", "task_text": long_task, "reason": "r",
           "requester": "13800138000", "requester_uid": None, "created_at": datetime.now(UTC), "decided_at": None,
           "decided_by": "", "comment": "", "payload": json.dumps(payload)}
    monkeypatch.setattr(ag, "get_request", _ret(row))
    monkeypatch.setattr(rx_categories, "refresh_extra", _ret(None))
    monkeypatch.setattr(rx_categories, "sensitive_categories", lambda: frozenset({"受管制类"}))
    monkeypatch.setattr(d, "_requester_names", _ret({}))
    out = await d.approval_detail(21, user={"enterprise_id": None, "role": "boss"})
    assert out["task"] == long_task and len(out["task"]) > 200
    assert out["requester"] == "" and out["requester_masked"] is True, "手机号查不到名字也不露"
    rows = out["detail"]["rows"]
    assert rows[0]["wholesale"] == 20 and rows[0]["sensitive"] is False
    for r in rows[1:]:
        assert r["sensitive"] is True and all(r[k] is None for k in ("factory", "wholesale", "retail", "vip"))
    assert out["detail"]["total"] == 3


async def test_detail_404_and_enterprise_scope(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from poc_pharma import dashboard_api as d
    monkeypatch.setattr(ag, "get_request", _ret(None))
    with pytest.raises(HTTPException) as e:
        await d.approval_detail(99, user={"enterprise_id": 7})
    assert e.value.status_code == 404
    src = _src("poc_pharma/dashboard_api.py")
    seg = src[src.index('"/api/dashboard/approvals/detail/{ticket}"'):][:300]
    # 组织架构：门换成 _approver_view——没有组织架构的非老板仍 403（与 _boss_only 逐字相同·锁在 test_approval_chain_1112），
    # 有组织架构时只有发起人 / 链上的人 / 团队上级看得到，其余 404
    assert "_approver_view" in seg


# ══════════ ⑪ 提交人显示 ══════════

async def test_requester_names_resolve_web_wecom_and_hide_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    """web:uid / requester_uid / wecom: 反查成员工姓名；手机号、内部编号查不到一律「某员工」，不露原值。"""
    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import rbac

    class _C:
        async def fetch(self, sql, *a):
            if "user_id = ANY" in sql:
                return [{"user_id": 5, "name": "王磊"}, {"user_id": 6, "name": "李娜"}]
            if "wecom_userid = ANY" in sql:
                return [{"wecom_userid": "zhangsan", "name": "张三"}]
            return []
    monkeypatch.setattr(d.db_client, "get_connection", _cm(_C()))
    monkeypatch.setattr(rbac, "name_of", lambda _o: "")
    names = await d._requester_names({"web:5", "wecom:zhangsan", "13800138000", "ou_ffffffffffffffffffffffffffffffff"},
                                     None, {6})
    view = d._requester_view
    assert view("web:5", None, names) == ("王磊", False)
    assert view("", 6, names) == ("李娜", False)
    assert view("wecom:zhangsan", None, names) == ("张三", False)
    assert view("13800138000", None, names) == ("", True)
    assert view("ou_ffffffffffffffffffffffffffffffff", None, names) == ("", True)
    assert view("whatsapp:abcd1234abcd1234", None, names) == ("", True)
    assert view("mgr@x.com", None, names) == ("", True)
    assert view("李娜", None, names) == ("李娜", False), "老单里本来就写的是人名：原样"
    assert view("", None, names) == ("", False), "系统发起：不写提交人"


# ══════════ ⑫ 内部代号不外露 ══════════

def test_internal_codes_not_shown() -> None:
    from poc_pharma.shared import notify_format, stall_watch
    for k in ("nova", "price_page", "content_pub", "account", "orchestrator"):
        assert k in stall_watch._PERSONA
    assert '_PERSONA.get(str(r.get("agent") or ""), "AI 员工")' in _src("poc_pharma/shared/stall_watch.py")
    assert ag.agent_label("price_page") == "价格管理" and ag.agent_label("weird_code") == "AI 同事"
    assert ag.display_codes("cockpit 和 price_page 已处理") == "Atlas 和 价格管理 已处理"
    src = _src("poc_pharma/shared/approval_gate.py")
    seg = src[src.index("await notify_oncall("):][:400]
    assert "｜{agent_label(agent)}｜" in seg and "｜{agent}｜" not in seg
    p = notify_format.present("📋 新审批单 #7｜价格管理｜经理在价格页改价\n内容：价格页·结束活动价", "运维")
    assert p["agent"] == "价格管理" and p["ticket"] == 7 and p["actionable"] is True
    assert notify_format.agent_display("内容中心") == "内容中心"


async def test_new_ticket_notification_uses_display_name(quiet, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []

    async def _oncall(text, eid=None):
        sent.append(text)
        return True
    monkeypatch.setattr("poc_pharma.shared.ops_notify.notify_oncall", _oncall)
    monkeypatch.setattr(ag, "decide_hint", _ret("或在企业微信里直接回「批准 41」/「驳回 41」"))
    monkeypatch.setattr(ag, "get_connection", _cm(_SubmitConn()))
    await ag.submit("oc_1", "cockpit", "给华康出 30 万合同", "大额须经老板审批")
    assert "｜Atlas｜" in sent[0] and "cockpit" not in sent[0]
    assert "或在企业微信里直接回「批准 41」" in sent[0] and "飞书" not in sent[0]
    from poc_pharma.shared import notify_format
    assert "企业微信" not in notify_format.clean_text(sent[0]), "前端换成按钮：操作说明被清掉"


async def test_decide_hint_follows_connected_channels(monkeypatch: pytest.MonkeyPatch) -> None:
    """「在 X 里直接回『批准 N』」只写客户真接通了的渠道。"""
    from poc_pharma.shared import feishu_provision
    from poc_pharma.wecom import service as ws
    monkeypatch.setattr(feishu_provision, "all_configured", _ret({}))
    monkeypatch.setattr(ws, "configured", lambda: False)
    assert await ag.decide_hint(3) == ""
    monkeypatch.setattr(ws, "configured", lambda: True)
    assert await ag.decide_hint(3) == "或在企业微信里直接回「批准 3」/「驳回 3」"
    monkeypatch.setattr(feishu_provision, "all_configured", _ret({"orchestrator": {}}))
    assert await ag.decide_hint(3) == "或在飞书/企业微信里直接回「批准 3」/「驳回 3」"


# ══════════ ⑬ 多租户认不出企业不建单 ══════════

async def test_multi_tenant_without_enterprise_refuses(quiet, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import tenant
    monkeypatch.setattr(tenant, "is_multi_tenant", _ret(True))
    monkeypatch.setattr(tenant, "current_eid", _ret(None))
    monkeypatch.setattr(ag, "_eid_of_uid", _ret(None))
    conn = _SubmitConn()
    monkeypatch.setattr(ag, "get_connection", _cm(conn))
    with pytest.raises(ag.NoEnterpriseError):
        await ag.submit("oc_1", "sales", "给华康出 30 万合同", "大额须经老板审批")
    assert conn.inserts == []
    monkeypatch.setenv("APPROVAL_GATE", "1")
    out = await ag.attach_approval_ticket("涉及大额，须经老板审批后再执行。", agent="sales",
                                          task="给华康出 30 万合同", chat_id="oc_1")
    assert ag.NO_ENTERPRISE_HINT in out and "#" not in out and conn.inserts == []
    monkeypatch.setattr(ag, "_eid_of_uid", _ret(5))   # 网页账号能认出企业 → 照常建单
    assert await ag.submit("oc_1", "sales", "给华康出 30 万合同", "大额须经老板审批") == 41
    assert conn.inserts[-1][5] == 5


# ══════════ ⑭ 企业微信审批口令 ══════════

async def test_wecom_approval_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """老板在企业微信回「批准 N」：同一套严格解析、只认绑了账号的老板；日常说法照常走对话。"""
    from poc_pharma.wecom import client as wc
    from poc_pharma.wecom import service as ws
    out: list[str] = []
    monkeypatch.setattr(wc, "send_text", lambda u, t: (out.append(t), _ret(True)())[1])
    decided: list = []

    async def _decide(ticket, *, approved, by, comment="", eid=None):
        decided.append((ticket, approved, by, comment, eid))
        return {"ticket_id": ticket, "agent": "sales", "chat_id": "wecom-zs", "status": "REJECTED"}
    monkeypatch.setattr(ag, "decide", _decide)
    notified: list = []

    async def _nr(row, *, approved, by, by_uid=None, boss_reply=None):
        notified.append((row["ticket_id"], by_uid, boss_reply is not None))   # 没送到的那句能回到老板私信
        return True
    monkeypatch.setattr(ag, "notify_requester", _nr)
    monkeypatch.setattr(ag, "agent_of", _ret("sales"))
    monkeypatch.setattr(ws, "_account_of", _ret({"user_id": 3, "name": "王总", "role": "boss", "status": "active",
                                                 "enterprise_id": 1}))
    await ws.handle_text("boss1", "驳回 12，价格太低")
    assert decided == [(12, False, "王总", "价格太低", 1)] and "已驳回审批单 #12" in out[-1]
    import asyncio
    await asyncio.sleep(0)
    assert notified == [(12, 3, True)]
    monkeypatch.setattr(ws, "_account_of", _ret({"user_id": 4, "name": "小李", "role": "sales", "status": "active"}))
    assert "老板本人" in await ws.do_approval("u2", True, 12, "")
    monkeypatch.setattr(ws, "_account_of", _ret({"user_id": 3, "name": "王总", "role": "boss", "status": "active"}))
    monkeypatch.setattr(ag, "agent_of", _ret("content_pub"))
    assert "内容中心" in await ws.do_approval("boss1", True, 34, "")
    monkeypatch.setattr(ag, "agent_of", _ret(None))
    assert ag.LOOKUP_FAILED in await ws.do_approval("boss1", True, 34, "")
    assert len(decided) == 1, "非老板 / 发布单 / 查不到类型：一律不批"


# ══════════ ⑮ 命令行批复也续办、回执 ══════════

def test_cli_triggers_resume_and_receipt() -> None:
    s = _src("poc_pharma/scripts/approval_admin.py")
    assert "await approval_gate.notify_requester(row, approved=approved, by=args.by)" in s
    assert 'if str(row.get("agent") or "") not in approval_gate.STRUCTURED_AGENTS:' in s


async def test_cli_main_calls_notify(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    from poc_pharma.scripts import approval_admin as cli
    monkeypatch.setattr(sys, "argv", ["approval_admin", "approve", "12", "--by", "王老板"])
    monkeypatch.setattr(cli, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(ag, "agent_of", _ret("sales"))
    row = {"ticket_id": 12, "status": "APPROVED", "agent": "sales", "created_at": datetime.now(UTC),
           "task_text": "x", "decided_by": "王老板", "comment": "", "chat_id": "oc_1"}
    monkeypatch.setattr(ag, "decide", _ret(row))
    called: list = []

    async def _nr(r, *, approved, by, by_uid=None):
        called.append((r["ticket_id"], approved, by))
        return True
    monkeypatch.setattr(ag, "notify_requester", _nr)
    assert await cli.main() == 0 and called == [(12, True, "王老板")]


# ══════════ ⑯ 回执不悄悄截断 ══════════

def test_long_reply_points_to_full_text() -> None:
    reply = "。".join(f"第{i}段说明内容" for i in range(400))
    web = ag.receipt_text({"ticket_id": 1, "agent": "sales"}, approved=True, by="老板",
                          res={"state": "done", "reply": reply}, limit=ag._LIMIT_WEB)
    im = ag.receipt_text({"ticket_id": 1, "agent": "sales"}, approved=True, by="老板",
                         res={"state": "done", "reply": reply}, limit=ag._LIMIT_IM)
    assert "全文见 Lucia 对话" in web and "全文见 Lucia 对话" in im
    assert len(web) < len(im) and ag._LIMIT_WEB == 600 and ag._LIMIT_IM == 1500
    body = web.split("已继续办：\n", 1)[1].split("\n……")[0]
    assert body.endswith("。") and len(body) <= 600, "截在句子边界，不截半句"
    short = ag.receipt_text({"ticket_id": 1, "agent": "sales"}, approved=True, by="老板",
                            res={"state": "done", "reply": "报价单已出"}, limit=600)
    assert "全文见" not in short and short.endswith("报价单已出")
    src = _src("poc_pharma/shared/approval_gate.py")
    assert "res['reply'][:600]" not in src and "res['reply'][:1500]" not in src
