"""第五章 校验/安全 test：日志脱敏 + AskRequest 严格化 + 置信度门 + 审批门。

审批门用假 DB 连接（不连真库）；价格红线纪律：所有用例都验证「拦截判定不变」，
审批门只是给拦截回复附工单号。
"""
from __future__ import annotations

import contextlib

import pytest

from poc_pharma.shared import approval_gate
from poc_pharma.shared.log_sanitize import mask_pii_processor, sanitize_text

# ---------- 日志脱敏（PIPL） ----------

def test_sanitize_phone_idcard_email() -> None:
    s = "客户 13812345678，证件 370883199001011234，邮箱 zhang.san@example.com"
    out = sanitize_text(s)
    assert "138****5678" in out and "13812345678" not in out
    assert "370883********1234" in out and "199001011234" not in out
    assert "z***@example.com" in out and "zhang.san@" not in out


def test_sanitize_leaves_business_numbers_alone() -> None:
    # 价格/产品编码/订单号不是 PII，不许误杀
    s = "P00001 维生素C 零售价 29.80 订单 ORD20260610001 数量 12000"
    assert sanitize_text(s) == s


def test_mask_pii_processor_masks_event_dict() -> None:
    ev = {"event": "联系 13812345678", "note": "ok", "count": 3}
    out = mask_pii_processor(None, "info", ev)
    assert "138****5678" in out["event"] and out["count"] == 3


# ---------- AskRequest 严格化 ----------

def test_ask_request_rejects_unknown_field() -> None:
    from pydantic import ValidationError

    from poc_pharma.shared.service_base import AskRequest
    with pytest.raises(ValidationError):
        AskRequest(message="hi", chat_idd="typo")  # 拼错字段 → 422 而非静默丢


def test_ask_request_strips_nul_and_caps_blocks() -> None:
    from pydantic import ValidationError

    from poc_pharma.shared.service_base import AskRequest
    r = AskRequest(message="查\x00维C")
    assert r.message == "查维C"  # NUL 进门即清（Postgres TEXT 不收）
    with pytest.raises(ValidationError):
        AskRequest(message="x", content=[{"type": "text", "text": "x"}] * 121)


# ---------- 置信度阈值门（不确定绝不执行） ----------

async def test_intent_low_confidence_routes_to_human() -> None:
    from poc_pharma.agents.orchestrator.capabilities.intent_recognition import recognize_intent
    out = await recognize_intent("呃呃呃随便说点啥")  # 关键词全不中 → 0.0
    assert out["target_agent"] == "fallback" and out["needs_human"] is True


async def test_intent_confident_keyword_executes() -> None:
    from poc_pharma.agents.orchestrator.capabilities.intent_recognition import recognize_intent
    out = await recognize_intent("帮我出个报价单")  # 0.7 ≥ 阈值 0.6
    assert out["target_agent"] == "sales" and out["needs_human"] is False


# ---------- 审批门（假 DB） ----------

class _FakeConn:
    def __init__(self, store: dict) -> None:
        self.store = store

    async def execute(self, sql: str, *a):  # type: ignore[no-untyped-def]
        return None  # CREATE TABLE 幂等

    async def fetchval(self, sql: str, *a):  # type: ignore[no-untyped-def]
        if sql.lstrip().startswith("SELECT ticket_id"):
            chat, task = a
            for r in self.store["rows"]:
                if r["chat_id"] == chat and r["task_text"] == task and r["status"] == "PENDING":
                    return r["ticket_id"]
            return None
        if "INSERT INTO approval_requests" in sql:
            self.store["seq"] += 1
            # INSERT 加 requester 列（第 5 参），解包兼容
            chat, agent, task, reason = a[0], a[1], a[2], a[3]
            requester = a[4] if len(a) > 4 else ""
            self.store["rows"].append({
                "ticket_id": self.store["seq"], "chat_id": chat, "agent": agent,
                "task_text": task, "reason": reason, "status": "PENDING",
                "requester": requester, "decided_by": "", "comment": "",
            })
            return self.store["seq"]
        return None

    async def fetchrow(self, sql: str, *a):  # type: ignore[no-untyped-def]
        tid, status, by, comment = a
        for r in self.store["rows"]:
            if r["ticket_id"] == tid and r["status"] == "PENDING":
                r.update(status=status, decided_by=by, comment=comment)
                return dict(r)
        return None

    async def fetch(self, sql: str, *a):  # type: ignore[no-untyped-def]
        rows = self.store["rows"]
        if a:
            rows = [r for r in rows if r["status"] == a[0]]
        return [dict(r) for r in rows]


@pytest.fixture()
def fake_approval_db(monkeypatch: pytest.MonkeyPatch):
    store = {"rows": [], "seq": 0}

    @contextlib.asynccontextmanager
    async def _conn(dsn=None):  # type: ignore[no-untyped-def]
        yield _FakeConn(store)

    monkeypatch.setattr(approval_gate, "get_connection", _conn)
    monkeypatch.setattr(approval_gate, "_schema_ready", False)
    monkeypatch.setenv("APPROVAL_GATE", "1")
    return store


async def test_attach_skips_non_approval_reason(fake_approval_db) -> None:
    r = "涉及处方药/管制药品，须先核验客户医疗机构资质，确认后再操作。"
    out = await approval_gate.attach_approval_ticket(r, agent="sales", task="阿莫西林价格")
    assert out == r and fake_approval_db["rows"] == []  # 资质类不建单，原话术不动


async def test_attach_gate_off_bypasses(fake_approval_db, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPROVAL_GATE", "0")
    r = "涉及大额/特殊条款，须经老板审批后再执行。"
    out = await approval_gate.attach_approval_ticket(r, agent="sales", task="大额订单")
    assert out == r and fake_approval_db["rows"] == []


async def test_attach_creates_ticket_and_dedups(fake_approval_db) -> None:
    r = "涉及大额/特殊条款，须经老板审批后再执行。"
    out1 = await approval_gate.attach_approval_ticket(r, agent="sales", task="给A客户返点 8 个点", chat_id="c1")
    assert r in out1 and "#1" in out1  # 判定不变 + 附了工单号
    out2 = await approval_gate.attach_approval_ticket(r, agent="sales", task="给A客户返点 8 个点", chat_id="c1")
    assert "#1" in out2 and len(fake_approval_db["rows"]) == 1  # 重复消息复用同单，不刷单


async def test_说不清的不建单_仍拦截并请对方说清楚(fake_approval_db, monkeypatch: pytest.MonkeyPatch) -> None:
    """「这单走特批吧」建了 #40，老板批了个空，续办时同事只能反问「哪一单」。"""
    known = {"华康连锁", "维C泡腾片"}

    async def _known(task: str) -> bool:
        return any(k in task for k in known)
    monkeypatch.setattr(approval_gate, "_names_known_entity", _known)
    r = "涉及大额/特殊条款，须经老板审批后再执行。"
    for vague in ("这单走特批吧", "给A客户大额返点", "这个能不能特批一下"):
        out = await approval_gate.attach_approval_ticket(r, agent="sales", task=vague, chat_id="c1")
        assert out.startswith(r) and approval_gate.VAGUE_HINT in out and "#" not in out
    assert fake_approval_db["rows"] == []
    for concrete in ("给老王那单多给两个点返点", "给大客户返点 10%", "出一份 30 万的合同", "P00227 打 8 折", "这单特批 ¥4200",
                     "华康连锁特批账期九十天", "这单先发货后补合同，走特批"):
        assert approval_gate.is_concrete(concrete), concrete
    # 没有数字但客户/产品清楚的正当请求照常建单
    out = await approval_gate.attach_approval_ticket(r, agent="sales", task="给华康连锁的维C泡腾片特批一下", chat_id="c2")
    assert "#1" in out and len(fake_approval_db["rows"]) == 1


async def test_decide_approve_then_idempotent(fake_approval_db) -> None:
    await approval_gate.submit("c1", "sales", "大额订单", "须经老板审批")
    row = await approval_gate.decide(1, approved=True, by="老板", comment="同意")
    assert row and row["status"] == "APPROVED"
    assert await approval_gate.decide(1, approved=False, by="老板") is None  # 已决不可再改


async def test_attach_db_down_returns_reason_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    @contextlib.asynccontextmanager
    async def _boom(dsn=None):  # type: ignore[no-untyped-def]
        raise ConnectionError("db down")
        yield

    monkeypatch.setattr(approval_gate, "get_connection", _boom)
    monkeypatch.setattr(approval_gate, "_schema_ready", False)
    monkeypatch.setenv("APPROVAL_GATE", "1")
    r = "涉及大额/特殊条款，须经老板审批后再执行。"
    out = await approval_gate.attach_approval_ticket(r, agent="sales", task="大额")
    assert out == r  # 审批门挂了也不影响风控拦截本身


# ---------- 集成：worker 拦截路径带出工单号（判定不变） ----------

async def test_sales_block_path_attaches_ticket(fake_approval_db) -> None:
    from poc_pharma.agents.sales.agent import PharmaSalesAgent
    agent = PharmaSalesAgent(anthropic_client=object())  # risk_check 在 LLM 前，不会碰 client
    reply = await agent.ask("这单给经销商返点 5 个点怎么操作", session_id="oc_sales_1")
    assert "审批" in reply and "#1" in reply  # 仍拦截 + 带工单号
    assert fake_approval_db["rows"][0]["agent"] == "sales"
    assert fake_approval_db["rows"][0]["chat_id"] == "oc_sales_1"
    # 没有来源会话 → 仍拦截，但不落「没人能批/批了也续办不了」的孤儿单
    reply2 = await agent.ask("这单给经销商返点 5 个点怎么操作")
    assert "审批" in reply2 and "#" not in reply2 and len(fake_approval_db["rows"]) == 1
