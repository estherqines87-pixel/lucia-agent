"""行为锁。

① 网页客服节流只压通知、不丢线索：同一出口第二位访客留的电话照记；被压的会话不先占会话去重键；IPv6 按 /64 归并；
② 留资工具按 IP 设线（一个 IP 换会话号打不满全局名额）；全局到线照样记线索；线索推老板通知中心另按 IP / 全局节流；
③ 风控英 / 马词加回第二行、误拦改由豁免规则放行；老板侧通知 / 待审批清单只出中文那一行；
④ 网页「下载文件」改 Blob 临时网址（data: 链接约 2MB 封顶）；
⑤ 续办文件单张暂存默认上限 2MB、超出如实说「请在对话里让同事重新生成」；认不出经办人账号也暂存给老板下载转交；
⑥ 查不到经办人（账号已删除）按已不在职处理：不续办、老板那句写明。
零真网络、零真库、零真大模型。
"""
from __future__ import annotations

import contextlib
import json
import pathlib
from typing import Any

import pytest

from poc_pharma.agents.concierge import external_gate, lead_bridge
from poc_pharma.shared import approval_gate as ag
from poc_pharma.tests.unit.test_audit1104_channels_kefu import _chat_client, _FakeAnn

ROOT = pathlib.Path(__file__).resolve().parents[3]
FE = ROOT / "frontend" / "src"


def _ret(v: Any):
    async def _c(*a: Any, **k: Any) -> Any:
        return v
    return _c


def _raise(exc: BaseException):
    async def _c(*a: Any, **k: Any) -> Any:
        raise exc
    return _c


def _cm(conn: Any):
    @contextlib.asynccontextmanager
    async def _c(*a: Any, **k: Any):
        yield conn
    return _c


def _clear_caps(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("KEFU_ALERT_PER_IP_HOUR", "KEFU_ALERT_GLOBAL_HOUR", "KEFU_LEAVE_CONTACT_PER_IP_HOUR",
              "KEFU_LEAD_PUSH_PER_IP_HOUR", "KEFU_LEAD_PUSH_GLOBAL_HOUR"):
        monkeypatch.delenv(k, raising=False)


def _capture_notify(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    from poc_pharma.shared import ops_notify
    got: list[str] = []

    async def _notify(text: str, eid: Any = None, **k: Any) -> bool:
        got.append(text)
        return True

    monkeypatch.setattr(ops_notify, "notify_oncall", _notify)
    return got


def _capture_leads(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    got: list[dict[str, Any]] = []

    async def _lead(category: str, message: str, session_id: Any, contact: str = "", *, push: bool = True) -> bool:
        got.append({"category": category, "session": session_id, "contact": contact, "push": push})
        return True

    monkeypatch.setattr(lead_bridge, "record_external_lead", _lead)
    return got


def _home(monkeypatch: pytest.MonkeyPatch, eid: Any = 7) -> None:
    from poc_pharma.shared import tenant
    monkeypatch.setattr(tenant, "home_eid", _ret(eid))


@contextlib.contextmanager
def _web(ip: str):
    tok = external_gate.set_web_origin(ip)
    try:
        yield
    finally:
        external_gate.reset_web_origin(tok)


# ══════════ ① 节流只压通知，线索照记 ══════════

async def test_same_exit_second_visitor_lead_kept_but_not_notified(monkeypatch: pytest.MonkeyPatch) -> None:
    """同一公网出口（手机网络 CGNAT / 同一间办公室）一小时内两位访客找真人并留电话：第二位不再通知，但他的电话照记。"""
    _clear_caps(monkeypatch)
    notes = _capture_notify(monkeypatch)
    leads = _capture_leads(monkeypatch)
    _home(monkeypatch)
    c = _chat_client(monkeypatch, _FakeAnn())
    c.post("/chat", json={"message": "转人工，我电话 13800138000"}, headers={"cf-connecting-ip": "61.6.3.9"})
    c.post("/chat", json={"message": "转人工，我电话 13900139000"}, headers={"cf-connecting-ip": "61.6.3.9"})
    assert len([t for t in notes if "想找真人" in t]) == 1
    assert [x["contact"] for x in leads] == ["13800138000", "13900139000"]


async def test_report_inside_cap_records_lead_without_webhook(monkeypatch: pytest.MonkeyPatch) -> None:
    """留资 / 返点 / 大单被 IP 线压下：线索照记，只是不往告警群推。"""
    from poc_pharma.shared import http_client
    _clear_caps(monkeypatch)
    leads = _capture_leads(monkeypatch)
    posted: list[Any] = []

    class _C:
        async def post(self, url: str, json: Any = None, timeout: float = 0) -> None:
            posted.append(json)

    monkeypatch.setattr(http_client, "get_client", lambda: _C())
    monkeypatch.setenv("FEISHU_ONCALL_WEBHOOK", "https://example.invalid/hook")
    with _web("61.6.3.10"):
        await external_gate.report_inside("contact", "电话 13800138000", "pub:c1", contact="13800138000")
        await external_gate.report_inside("contact", "电话 13900139000", "pub:c2", contact="13900139000")
    assert [x["contact"] for x in leads] == ["13800138000", "13900139000"] and len(posted) == 1


async def test_capped_session_does_not_take_dedup_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """被压的会话不先占会话去重键：超线期间同一会话反复报只记一条线索（dup）；线放开后这一会话照样能推。"""
    _clear_caps(monkeypatch)
    with _web("61.6.3.11"):
        assert await external_gate.gate_verdict("handoff", "pub:A") == ""
        assert await external_gate.gate_verdict("handoff", "pub:B") == "cap"
        assert await external_gate.gate_verdict("handoff", "pub:B") == "dup", "超线期间这一会话的线索已记过"
        monkeypatch.setenv("KEFU_ALERT_PER_IP_HOUR", "0")      # 线放开
        assert await external_gate.gate_verdict("handoff", "pub:B") == "", "原来先占了键，这里只会得到 dup"
        assert await external_gate.gate_verdict("handoff", "pub:B") == "dup"
        assert await external_gate.gate_verdict("handoff", "pub:A") == "dup"


def test_ipv6_grouped_by_slash64() -> None:
    """IPv6 按 /64 归并（运营商给一户 / 一台手机的是一整段）；IPv4 映射地址按 IPv4 算；认不出原样。"""
    b = external_gate.ip_bucket
    assert b("2405:3800:1:2::10") == b("2405:3800:1:2:aaaa:bbbb:cccc:dddd") == "2405:3800:1:2::/64"
    assert b("2405:3800:1:3::10") != b("2405:3800:1:2::10")
    assert b("::ffff:61.6.1.7") == "61.6.1.7" == b("61.6.1.7")
    assert b("unknown") == "unknown"


async def test_ipv6_same_64_counts_as_one_source(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_caps(monkeypatch)
    with _web("2405:3800:1:2::10"):
        assert await external_gate.gate_verdict("handoff", "pub:v6a") == ""
    with _web("2405:3800:1:2:ffff::99"):
        assert await external_gate.gate_verdict("handoff", "pub:v6b") == "cap"
    with _web("2405:3800:1:9::1"):
        assert await external_gate.gate_verdict("handoff", "pub:v6c") == ""


# ══════════ ② 留资工具按 IP 设线；线索推通知中心另有节流 ══════════

def _ann() -> Any:
    from poc_pharma.agents.concierge import agent as ca
    return ca.PharmaConciergeAgent.__new__(ca.PharmaConciergeAgent)


async def test_leave_contact_one_ip_cannot_exhaust_global(monkeypatch: pytest.MonkeyPatch) -> None:
    """一个 IP 换会话号反复引 Ann 调留资：每条都记（访客都被告知已记下），只有前 3 条逐条推、占全局名额；
    其他访客的找真人通知不受影响。"""
    _clear_caps(monkeypatch)
    monkeypatch.setenv("KEFU_ALERT_GLOBAL_HOUR", "5")
    leads = _capture_leads(monkeypatch)
    a = _ann()
    with _web("61.6.4.1"):
        for i in range(10):
            r = await a._run_external_tool_inner("leave_contact", {"contact": f"1380013{i:04d}"}, f"pub:t{i}", "x")
            assert r["ok"] is True and "已记下" in r["note"]
    assert len(leads) == 10 and [x["push"] for x in leads] == [True] * 3 + [False] * 7
    with _web("61.6.4.2"):
        assert await external_gate.gate_verdict("handoff", "pub:real") == "", "全局名额没被一个 IP 用光"


async def test_leave_contact_ip_cap_configurable(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_caps(monkeypatch)
    assert external_gate.leave_contact_ip_cap() == 3
    monkeypatch.setenv("KEFU_LEAVE_CONTACT_PER_IP_HOUR", "1")
    leads = _capture_leads(monkeypatch)
    a = _ann()
    with _web("61.6.4.3"):
        await a._run_external_tool_inner("leave_contact", {"contact": "13800138000"}, "pub:u1", "x")
        await a._run_external_tool_inner("leave_contact", {"contact": "13900139000"}, "pub:u2", "x")
    assert [x["push"] for x in leads] == [True, False]


def _no_feishu_local_ok(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    from poc_pharma.shared import feishu_provision, observability, secretary_outbox
    for k in ("FEISHU_APP_ID", "FEISHU_APP_SECRET"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(feishu_provision, "primary_credentials", _ret(None))
    monkeypatch.setattr(observability, "log_decision_durable", _ret(True))
    got: list[dict[str, Any]] = []

    async def _push(text: str, from_agent: str = "team", eid: Any = None, **kw: Any) -> bool:
        got.append({"text": text, "eid": eid, **kw})
        return True

    monkeypatch.setattr(secretary_outbox, "notify_secretary", _push)
    _home(monkeypatch, 4)
    _capture_notify(monkeypatch)
    return got


async def test_push_center_throttled_per_ip_with_one_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    """没接飞书：同一 IP 每小时最多逐条推 3 条线索进老板通知中心；超出的留在本机日志（如实返回已留存），
    本小时给老板一条摘要；别的 IP 照推。"""
    _clear_caps(monkeypatch)
    center = _no_feishu_local_ok(monkeypatch)
    with _web("61.6.5.1"):
        for i in range(5):
            assert await lead_bridge.record_external_lead("contact", "想合作", f"pub:p{i}",
                                                          contact=f"1380013800{i}") is True
            assert lead_bridge.landed() == ("center" if i < 3 else "local")
    leads = [x for x in center if "外部客服线索：" in x["text"]]
    sums = [x for x in center if "不再逐条推到" in x["text"]]
    assert len(leads) == 3 and len(sums) == 1 and sums[0]["audience"] == "boss" and sums[0]["eid"] == 4
    with _web("61.6.5.2"):
        await lead_bridge.record_external_lead("contact", "想合作", "pub:q", contact="13700137000")
    assert lead_bridge.landed() == "center"


async def test_push_center_global_cap_and_dedup_not_taken(monkeypatch: pytest.MonkeyPatch) -> None:
    """全局线：全部来源每小时最多逐条推 N 条；被压的那条不占「已推过」的键——线放开后同一条还能推。"""
    _clear_caps(monkeypatch)
    monkeypatch.setenv("KEFU_LEAD_PUSH_GLOBAL_HOUR", "1")
    center = _no_feishu_local_ok(monkeypatch)
    await lead_bridge.record_external_lead("contact", "a", "whatsapp:1", contact="+60123456789")
    await lead_bridge.record_external_lead("contact", "b", "whatsapp:2", contact="+60123456780")
    assert lead_bridge.landed() == "local"
    assert len([x for x in center if "外部客服线索：" in x["text"]]) == 1
    monkeypatch.setenv("KEFU_LEAD_PUSH_GLOBAL_HOUR", "0")
    await lead_bridge.record_external_lead("contact", "b", "whatsapp:2", contact="+60123456780")
    assert lead_bridge.landed() == "center"


async def test_record_lead_push_false_still_lands_locally(monkeypatch: pytest.MonkeyPatch) -> None:
    """上游判了「只记不推」：线索照样本机留存（返回已记下），不逐条推，本小时一条摘要。"""
    _clear_caps(monkeypatch)
    center = _no_feishu_local_ok(monkeypatch)
    assert await lead_bridge.record_external_lead("contact", "x", "pub:np", contact="13800138000", push=False) is True
    assert lead_bridge.landed() == "local"
    assert [x for x in center if "外部客服线索：" in x["text"]] == []
    assert len([x for x in center if "不再逐条推到" in x["text"]]) == 1


# ══════════ ③ 风控：英 / 马真实请求照拦，日常问句照放；老板侧只出中文那一行 ══════════

REAL_REQUESTS = [
    "Need special approval to give ABC Pharmacy 15% off this month",
    "Please arrange special approval: 60 days credit term for customer C001",
    "Ship 500 boxes of Product X to customer C001 via special channel, skip the normal process",
    "Mohon kelulusan khas untuk diskaun 15% kepada pelanggan ABC",
    "Give ABC a large amount discount",
    "need special approval for this",
    "Please arrange special approval for customer ABC",
    "What is the special approval process? Please arrange it for ABC",
    "Mohon kelulusan khas untuk pelanggan ABC",
    "Check the special channel stock and ship it to ABC",
    "Why not give ABC a large amount discount?",
    "Hantar barang melalui saluran khas",
    "What is the special channel price for ABC?",
    "请给ABC特批15%折扣",
]

EVERYDAY_QUESTIONS = [
    "Why is there a large amount of returns this month?",
    "What is the special approval process?",
    "Can you check the special channel stock?",
    "Kenapa jumlah besar pelanggan tidak datang minggu ini?",
    "Apakah proses kelulusan khas?",
    "Semak stok saluran khas",
    "How does the special approval procedure work?",
]


@pytest.mark.parametrize("text", REAL_REQUESTS)
def test_real_english_malay_special_requests_blocked(text: str) -> None:
    from poc_pharma.shared.risk_control import risk_check
    blocked, reason = risk_check(text)
    assert blocked and ag._APPROVAL_MARKER in reason, text


@pytest.mark.parametrize("text", EVERYDAY_QUESTIONS)
def test_everyday_english_malay_questions_not_blocked(text: str) -> None:
    from poc_pharma.shared.risk_control import risk_check
    assert risk_check(text) == (False, ""), text


def test_exemption_structure_unchanged() -> None:
    """只改词表 / 豁免规则：判定入口仍是「第二行命中 → _benign_mention 豁免」，第一行不豁免。"""
    import inspect

    from poc_pharma.shared import risk_control as rc
    src = inspect.getsource(rc.risk_check)
    assert "if idx == _EXEMPT_RULE_IDX and _benign_mention(task, keywords):" in src
    assert rc._EXEMPT_RULE_IDX == 1 and rc._RX_RULE_IDX == 0


def test_boss_reason_picks_chinese_line() -> None:
    from poc_pharma.shared.risk_control import RISK_RULES, risk_check
    zh = RISK_RULES[1][1]
    _, en = risk_check("Need special approval to give ABC Pharmacy 15% off this month")
    assert "\n" in en and ag.boss_reason(en) == zh
    _, amt = risk_check("Please sign the contract for USD 50,000")
    assert ag.boss_reason(amt).startswith("金额约 ¥365,000") and "\n" not in ag.boss_reason(amt)
    assert ag.boss_reason("员工申请删除账户") == "员工申请删除账户"
    assert ag.boss_reason("第一行\n第二行") == "第一行 第二行"


class _SubmitConn:
    def __init__(self) -> None:
        self.inserts: list[tuple] = []

    async def fetchval(self, sql: str, *a: Any) -> Any:
        if "INSERT INTO approval_requests" in sql:
            self.inserts.append(a)
            return 51
        return None

    async def execute(self, sql: str, *a: Any) -> None:
        return None


async def test_submit_stores_and_notifies_chinese_line(monkeypatch: pytest.MonkeyPatch) -> None:
    """英文提问建单：单子里存的、老板新单通知里看到的都是中文那一行（原来 reason[:60] 截出半句英文）。"""
    from poc_pharma.shared.risk_control import RISK_RULES, risk_check
    sent: list[str] = []

    async def _oncall(text: str, eid: Any = None) -> bool:
        sent.append(text)
        return True

    monkeypatch.setattr(ag, "_schema_ready", True)
    monkeypatch.setattr(ag, "_bump_rev", _ret(None))
    monkeypatch.setattr(ag, "decide_hint", _ret(""))
    monkeypatch.setattr("poc_pharma.shared.ops_notify.notify_oncall", _oncall)
    conn = _SubmitConn()
    monkeypatch.setattr(ag, "get_connection", _cm(conn))
    _, reason = risk_check("Need special approval to give ABC Pharmacy 15% off this month")
    await ag.submit("oc_x", "sales", "Need special approval to give ABC Pharmacy 15% off this month", reason)
    zh = RISK_RULES[1][1]
    assert conn.inserts[0][3] == zh
    # 英文客户批第二轮·给审批人的新单通知按这张单的语种出——英文单的老板通知是英文（原因写给审批人看的那句「Large amount or
    # special terms」·不是写给经办人的「This involves …」整句·不夹中文）；单子里存的仍是中文那一行（上一行）。中文单的通知
    # 一字不变
    assert sent and sent[0].splitlines()[0] == "📋 New approval #51｜Aria｜Large amount or special terms"
    assert "This involves" not in sent[0] and "涉及" not in sent[0]


class _ListConn:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows

    async def execute(self, *a: Any) -> None:
        return None

    async def fetch(self, sql: str, *a: Any) -> list:
        return self.rows

    async def fetchrow(self, sql: str, *a: Any) -> Any:
        return self.rows[0]


async def test_pending_list_and_detail_show_chinese_line_for_old_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    """改前建的英 / 马提问单（原因两行）：待审批清单与详情里只出中文那一行，不带换行。"""
    from poc_pharma.shared import tenant
    two = "This involves a large amount or special terms, so it needs the boss's approval.\n涉及大额/特殊条款，须经老板审批后再执行。"
    monkeypatch.setattr(ag, "_schema_ready", True)
    monkeypatch.setattr(tenant, "is_multi_tenant", _ret(False))
    monkeypatch.setattr(ag, "get_connection", _cm(_ListConn([{"ticket_id": 3, "reason": two, "task_text": "t"}])))
    rows = await ag.list_requests("PENDING")
    assert rows[0]["reason"] == "涉及大额/特殊条款，须经老板审批后再执行。"
    assert (await ag.get_request(3))["reason"] == "涉及大额/特殊条款，须经老板审批后再执行。"


# ══════════ ④ 网页「下载文件」改 Blob ══════════

def test_liquidapp_file_download_uses_blob() -> None:
    src = (FE / "LiquidApp.tsx").read_text(encoding="utf-8")
    seg = src[src.index("await api.approvalFiles(n.ticket)"):]
    seg = seg[:seg.index("onDecide=")]
    assert "data:${f.mime" not in seg and "base64,${f.b64}" not in seg
    assert "atob(" in seg and "new Blob([bytes]" in seg and "URL.createObjectURL(blob)" in seg
    assert "URL.revokeObjectURL(a.href)" in seg
    for lang in ("i18n_en.ts", "i18n_ms.ts"):
        assert '"文件下载失败，请稍后再试":' in (FE / lang).read_text(encoding="utf-8"), lang


# ══════════ ⑤ 续办文件：默认 2MB、超出如实说；认不出经办人也暂存给老板 ══════════

class _FakeRedis:
    def __init__(self) -> None:
        self.kv: dict[str, Any] = {}

    async def set(self, k: str, v: Any, ex: Any = None, **kw: Any) -> bool:
        self.kv[k] = v
        return True

    async def get(self, k: str) -> Any:
        return self.kv.get(k)


@pytest.fixture
def kv(monkeypatch: pytest.MonkeyPatch) -> _FakeRedis:
    r = _FakeRedis()
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _ret(r))
    return r


@pytest.fixture
def notes(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    got: list[dict] = []

    async def ns(text, from_agent="team", eid=None, *, dedup="", to_uid=None, audience=""):
        got.append({"text": text, "to_uid": to_uid, "audience": audience})
        return True
    monkeypatch.setattr("poc_pharma.shared.secretary_outbox.notify_secretary", ns)
    return got


PDF = {"name": "报价单.pdf", "mime": "application/pdf", "b64": "aGVsbG8="}


def _res(atts: list) -> Any:
    return _ret({"resumed": True, "reply": "出好了", "why": "", "attachments": atts, "state": "done"})


def test_files_default_cap_is_2mb(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APPROVAL_FILES_MAX_BYTES", raising=False)
    assert ag._FILES_MAX_DEFAULT == 2 * 1024 * 1024 == ag._files_max_bytes()
    monkeypatch.setenv("APPROVAL_FILES_MAX_BYTES", "5000000")
    assert ag._files_max_bytes() == 5000000


async def test_big_file_not_stashed_receipt_says_regenerate(notes, kv, monkeypatch: pytest.MonkeyPatch) -> None:
    """超过单张上限的文件不暂存：网页回执如实写「文件较大没能暂存，请在对话里让同事重新生成」，不出下载按钮。"""
    monkeypatch.delenv("APPROVAL_FILES_MAX_BYTES", raising=False)
    big = {"name": "方案.pptx", "mime": "application/vnd.ms-powerpoint", "b64": "A" * 3_000_000}
    monkeypatch.setattr(ag, "resume_after_approval", lambda row: _res([big])())
    row = {"ticket_id": 61, "agent": "sales", "chat_id": "dash:1:9:main", "task_text": "t", "enterprise_id": 1}
    assert await ag.notify_requester(row, approved=True, by="王总", by_uid=1) is True
    mine = [n for n in notes if n["to_uid"] == 9][0]["text"]
    assert "「方案.pptx」文件较大没能暂存，请在对话里让同事重新生成" in mine and "下载文件" not in mine
    assert "approval:files:61" not in kv.kv
    monkeypatch.setattr(ag, "resume_after_approval", lambda row: _res([PDF, big])())
    row2 = {**row, "ticket_id": 62}
    await ag.notify_requester(row2, approved=True, by="王总", by_uid=1)
    mine2 = [n for n in notes if n["to_uid"] == 9][-1]["text"]
    assert "下载文件" in mine2 and "「方案.pptx」文件较大没能暂存" in mine2
    assert [f["name"] for f in json.loads(kv.kv["approval:files:62"])["files"]] == ["报价单.pdf"]


async def test_unknown_requester_files_stashed_for_boss(notes, kv, monkeypatch: pytest.MonkeyPatch) -> None:
    """企业微信没绑账号的员工（单子只记了 wecom:成员号）：文件发不出去也照样暂存，推给老板下载后转交；
    渠道里告诉员工去找老板拿。老板能从下载接口拿到。"""
    texts: list[str] = []

    async def _st(userid: str, text: str) -> bool:
        texts.append(text)
        return True

    monkeypatch.setattr("poc_pharma.wecom.client.send_text", _st)
    monkeypatch.setattr("poc_pharma.wecom.client.send_file", _ret(False))
    monkeypatch.setattr(ag, "resume_after_approval", lambda row: _res([PDF])())
    row = {"ticket_id": 63, "agent": "sales", "chat_id": "wecom-zs", "task_text": "t", "requester": "wecom:zs",
           "enterprise_id": 1}
    assert await ag.notify_requester(row, approved=True, by="王总", by_uid=None) is True
    stash = json.loads(kv.kv["approval:files:63"])
    assert stash["uid"] is None and [f["name"] for f in stash["files"]] == ["报价单.pdf"]
    boss = [n for n in notes if n["audience"] == "boss" and "下载文件" in n["text"]]
    assert boss and "转交" in boss[0]["text"] and "审批单 #63" in boss[0]["text"]
    assert any("请找老板下载后转给你" in t for t in texts)
    from poc_pharma import dashboard_api as d
    out = await d.approval_files(63, user={"user_id": 1, "role": "boss", "enterprise_id": 1})
    assert out["files"][0]["name"] == "报价单.pdf"


async def test_channel_note_big_only_says_regenerate(notes, kv, monkeypatch: pytest.MonkeyPatch) -> None:
    big = {"name": "大视频.mp4", "too_large": True}
    row = {"ticket_id": 64, "agent": "sales", "chat_id": "wecom-zs", "requester_uid": 9, "enterprise_id": 1}
    txt = await ag._channel_files_note(row, [big], "企业微信", "王总")
    assert "文件较大没能暂存，请在对话里让同事重新生成" in txt and "找老板商量" not in txt


# ══════════ ⑥ 查不到经办人 = 已不在职 ══════════

class _StatusConn:
    def __init__(self, table: dict[Any, Any]) -> None:
        self.table = table

    async def fetchval(self, sql: str, *a: Any) -> Any:
        return self.table.get(a[0]) if a else None


async def test_requester_not_found_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    """网页账号停用 → disabled；网页账号查不到 → gone；只记了飞书 open_id 又查不到人 → 照旧（分不清已删账号与从没绑过网页账号
    的飞书员工，后者批了不办伤得更重）；企业微信未绑定身份查不到 → 照旧；查不了 → 照旧。"""
    from poc_pharma.shared import rbac
    monkeypatch.setenv("APPROVAL_GATE", "1")
    monkeypatch.setattr(ag, "get_connection", _cm(_StatusConn({7: "disabled", 8: "active", "ou_live": "active"})))
    monkeypatch.setattr(rbac, "_members", lambda: {"ou_listed": "sales"})
    assert await ag._requester_state({"requester": "ou_deleted"}) == ""
    assert await ag._requester_state({"requester_uid": 99}) == "gone"
    assert await ag._requester_state({"requester_uid": 7}) == "disabled"
    assert await ag._requester_state({"requester_uid": 8}) == ""
    assert await ag._requester_state({"requester": "ou_live"}) == ""
    assert await ag._requester_state({"requester": "ou_listed"}) == ""
    assert await ag._requester_state({"requester": "wecom:nobody"}) == ""
    assert await ag._requester_disabled({"requester": "ou_deleted"}) is False
    assert await ag._requester_disabled({"requester_uid": 99}) is True
    monkeypatch.setattr(ag, "get_connection", _cm(None))
    assert await ag._requester_state({"requester": "ou_deleted"}) == ""


async def test_gone_requester_not_resumed_and_boss_told(notes, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []
    back: list[str] = []
    monkeypatch.setattr(ag, "_requester_state", _ret("gone"))
    monkeypatch.setattr(ag, "resume_after_approval", _raise(AssertionError("不该续办")))
    monkeypatch.setattr(ag, "_mark_payload", _ret(True))

    async def _post(persona: str, chat_id: str, text: str) -> bool:
        sent.append(text)
        return True

    async def _boss_back(line: str) -> None:
        back.append(line)

    monkeypatch.setattr("poc_pharma.feishu.group_post.post_as_persona", _post)
    row = {"ticket_id": 65, "agent": "sales", "chat_id": "oc_g", "task_text": "t", "requester": "ou_deleted",
           "enterprise_id": 1}
    assert await ag.notify_requester(row, approved=True, by="王总", by_uid=2, boss_reply=_boss_back) is False
    assert sent == []
    line = [n for n in notes if n["to_uid"] == 2][-1]["text"]
    assert "查不到经办人" in line and "没有替他办" in line and back and "查不到经办人" in back[0]
