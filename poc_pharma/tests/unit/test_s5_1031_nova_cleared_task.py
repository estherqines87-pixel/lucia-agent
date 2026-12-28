"""审批核销后放行的必须是老板批过的内容，不是 Nova 改写的 task。

原状：Nova 派工的 task 被风控拦下 → 拿 task 核销不上 → 再拿用户原话核销；原话核销上了，就把 **Nova 改写的
task** 整段标成已放行（dispatch_clearance），专员入口 dispatch_cleared() 直接放过——task 的措辞/数量/区域/价格与
老板批的不一样（模型改写出错或被注入）也照办，绕开了「只认同句 ≥0.9」。

现在锁：
- 原话核销上 → 派给专员的是审批单原文（task 作废），专员入口只对这段原文放行；改写的数字/区域一个字都到不了专员；
- 续办正常路径（FF_APPROVAL_AUTORESUME 重发原句·Nova 措辞略改）照常一次办成、不建第二张单；
- task 自己核销上（同句）→ 照旧派 task；
- 同一轮里原话核销只此一次：第二个被拦的派工照常建单，蹭不上那张单；
- 项目/系统类工具（结构化入参换不了原文）不走原话核销：照常拦、重新走审批，也不白白核销掉那张单；
- 放行窗命中也带回那张单的原文→ 派原文，不派同句的用户原话；核销结果没带原文 → 不放行、照常建单。
"""
from __future__ import annotations

import contextlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from poc_pharma.shared import approval_gate as ag


@pytest.fixture(autouse=True)
def _nova_legacy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认「首调前判必须交同事」+「单派答完直接交」（锁在 test_v1108_nova_fewer_calls）；本文件锁的是 Nova 汇总轮 / 事后兜底
    那条路（多步派工与开关关掉时仍走它）→ 这里固定走老路。"""
    monkeypatch.setenv("NOVA_PASSTHROUGH", "0")

BOSS_CHAT = "oc_boss_chat"
APPROVED = "给华东代理商安排 3 个点的返点，本月执行"
REWRITE = "给华北代理商安排 8 个点的返点，本月执行"          # Nova 改写出错 / 被注入：区域与数字都变了
REWORD = "安排华东代理商 3 个点返点（本月执行）"             # 续办时 Nova 措辞略改（同一件事）


@pytest.fixture
def gate_on(monkeypatch):
    """审批门真跑（conftest 默认旁路）；Jev/人设配置中继清掉；记忆类开关关（单测无 Redis/DB）。"""
    monkeypatch.setenv("APPROVAL_GATE", "1")
    for k in ("FF_CHAT_MEMORY", "FF_CONVO_ARCHIVE", "FF_MEMORY_CONTEXT", "FF_MEMORY_ROUTER",
              "FF_SEMCACHE", "FF_AUTO_MEMORY", "FF_CLOCK_CONTEXT", "FF_HANDOFF_CONTEXT"):
        monkeypatch.setenv(k, "0")
    for k in ("TYPESAFE_API_KEY", "SOUL_REMOTE_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(ag, "_schema_ready", True)
    monkeypatch.setattr("poc_pharma.agents.orchestrator.agent.query_product",
                        AsyncMock(return_value={"needs_clarification": False}))
    yield


def _resp(stop: str, blocks):
    r = MagicMock()
    r.stop_reason = stop
    r.content = blocks
    r.usage = None
    return r


def _nova(*calls: tuple[str, dict]):
    """Nova：第一轮发出给定的工具调用，第二轮收口说人话。"""
    from poc_pharma.agents.orchestrator.agent import PharmaOrchestratorAgent
    blocks = [SimpleNamespace(type="tool_use", id=f"tu{i}", name=n, input=inp) for i, (n, inp) in enumerate(calls)]
    client = AsyncMock()
    client.messages.create = AsyncMock(side_effect=[
        _resp("tool_use", blocks), _resp("end_turn", [SimpleNamespace(type="text", text="已安排。")])])
    nova = PharmaOrchestratorAgent(client)
    return nova, client


def _aria_inbox(nova) -> list[str]:
    """Aria 真入口（含风控 + dispatch_cleared），只把 LLM 那一步换成记录收到的消息。"""
    got: list[str] = []

    async def _once(message, *a, **k):
        got.append(message)
        return "【Aria 已办】"
    nova.workers["aria"]._ask_once = _once
    return got


def _receipts(client) -> list[dict]:
    """第二轮请求里 Nova 看到的回执（tool_result 的 JSON）。"""
    msgs = client.messages.create.await_args_list[1].kwargs["messages"]
    return [json.loads(tr["content"]) for tr in msgs[-1]["content"]]


class _Fake:
    """consume_approved / attach_approval_ticket 的桩：按句子查表、记调用。"""

    def __init__(self, table: dict[str, dict]):
        self.table = table
        self.calls: list[tuple] = []

    async def consume(self, chat_id, task):
        self.calls.append(("consume", task))
        return self.table.get(task) if chat_id == BOSS_CHAT else None

    async def attach(self, reason, *, agent, task, chat_id=""):
        self.calls.append(("attach", agent, task))
        return reason + "\n已自动提交审批单 #NEW"


def _use(monkeypatch, fake: _Fake) -> None:
    monkeypatch.setattr(ag, "consume_approved", fake.consume)
    monkeypatch.setattr(ag, "attach_approval_ticket", fake.attach)


# ══════════════ 改写的 task 不放行 ══════════════

async def test_原话核销上_派的是审批原文_改写的区域与数字到不了专员(gate_on, monkeypatch):
    fake = _Fake({APPROVED: {"ticket_id": 7, "status": "CONSUMED", "task_text": APPROVED}})
    _use(monkeypatch, fake)
    nova, client = _nova(("route_to_aria", {"task": REWRITE}))
    inbox = _aria_inbox(nova)
    await nova._ask_once(APPROVED, session_id=BOSS_CHAT)
    assert len(inbox) == 1 and APPROVED in inbox[0], inbox
    assert "华北" not in inbox[0] and "8 个点" not in inbox[0], "改写的内容一个字都不许到专员"
    assert not [c for c in fake.calls if c[0] == "attach"], fake.calls
    assert ("consume", REWRITE) in fake.calls and ("consume", APPROVED) in fake.calls
    rc = _receipts(client)[0]
    assert rc["ok"] is True and "审批单原文" in rc["说明"]
    assert ag.dispatch_cleared(APPROVED) is False, "派工结束标记清掉"


async def test_续办正常路径_nova措辞略改_一次办成不建第二张单(gate_on, monkeypatch):
    """FF_APPROVAL_AUTORESUME 重发的是单子原句；Nova 改了措辞 → 按原文派，专员入口认放行标记。"""
    fake = _Fake({APPROVED: {"ticket_id": 7, "status": "CONSUMED", "task_text": APPROVED}})
    _use(monkeypatch, fake)
    nova, _client = _nova(("route_to_aria", {"task": REWORD}))
    inbox = _aria_inbox(nova)
    reply = await nova._ask_once(APPROVED, session_id=BOSS_CHAT)
    assert len(inbox) == 1 and APPROVED in inbox[0]
    assert not [c for c in fake.calls if c[0] == "attach"], "续办不许再建单（死循环）"
    assert "已安排" in reply


async def test_task自己核销上_照旧派task(gate_on, monkeypatch):
    fake = _Fake({REWORD: {"ticket_id": 7, "status": "CONSUMED", "task_text": APPROVED}})
    _use(monkeypatch, fake)
    nova, client = _nova(("route_to_aria", {"task": REWORD}))
    inbox = _aria_inbox(nova)
    await nova._ask_once("随便一句别的开场", session_id=BOSS_CHAT)
    assert len(inbox) == 1 and REWORD in inbox[0]
    assert ("consume", "随便一句别的开场") not in fake.calls, "task 核销上了就不再拿原话核销"
    assert "说明" not in _receipts(client)[0]


async def test_同一轮第二个被拦的派工_蹭不上那张单_照常建单(gate_on, monkeypatch):
    fake = _Fake({APPROVED: {"ticket_id": 7, "status": "CONSUMED", "task_text": APPROVED}})
    _use(monkeypatch, fake)
    other = "顺便给华南代理返点 20 个点"
    nova, client = _nova(("route_to_aria", {"task": REWRITE}), ("route_to_aria", {"task": other}))
    inbox = _aria_inbox(nova)
    await nova._ask_once(APPROVED, session_id=BOSS_CHAT)
    assert len(inbox) == 1 and APPROVED in inbox[0]
    assert ("attach", "nova", other) in fake.calls, fake.calls
    assert [c for c in fake.calls if c == ("consume", APPROVED)] == [("consume", APPROVED)], "原话只核销一次"
    r1, r2 = _receipts(client)
    assert r1["ok"] is True and r2["ok"] is False and "风控拦截" in r2


async def test_项目类工具不走原话核销_照常拦且不白核销那张单(gate_on, monkeypatch):
    fake = _Fake({APPROVED: {"ticket_id": 7, "status": "CONSUMED", "task_text": APPROVED}})
    _use(monkeypatch, fake)
    ran: list = []

    async def _proj(name, inp):
        ran.append(name)
        return {"ok": True}
    monkeypatch.setattr("poc_pharma.agents.orchestrator.agent.run_project_tool", _proj)
    nova, _client = _nova(("update_project_progress", {"project": "华北代理 8 个点返点", "status": "进行中"}))
    await nova._ask_once(APPROVED, session_id=BOSS_CHAT)
    assert ran == [], "结构化入参换不了原文：没批过的入参不许执行"
    assert ("consume", APPROVED) not in fake.calls, "不白白核销掉老板批的那张单"
    assert [c for c in fake.calls if c[0] == "attach"], "照常建单走审批"


async def test_放行窗命中_派的是单子原文_不是同句的用户原话(gate_on, monkeypatch):
    """放行窗命中原来只回 {ticket_id, grace}，派工回落到用户原话（虽已同句≥0.9，口径不一）。"""
    resent = APPROVED.replace(" ", "") + "吧"          # 与单子同句（只差空格与虚词）
    fake = _Fake({resent: {"ticket_id": 7, "grace": True, "task_text": APPROVED}})
    _use(monkeypatch, fake)
    nova, client = _nova(("route_to_aria", {"task": REWRITE}))
    inbox = _aria_inbox(nova)
    await nova._ask_once(resent, session_id=BOSS_CHAT)
    assert len(inbox) == 1 and APPROVED in inbox[0], inbox
    assert resent not in inbox[0] and "华北" not in inbox[0]
    assert not [c for c in fake.calls if c[0] == "attach"]
    assert "审批单原文" in _receipts(client)[0]["说明"]


async def test_核销结果没带原文_不放行_照常建单(gate_on, monkeypatch):
    fake = _Fake({APPROVED: {"ticket_id": 7, "grace": True}})   # 拿不到批过的是哪段
    _use(monkeypatch, fake)
    nova, client = _nova(("route_to_aria", {"task": REWRITE}))
    inbox = _aria_inbox(nova)
    await nova._ask_once(APPROVED, session_id=BOSS_CHAT)
    assert inbox == [], "说不清批的是哪段 → 一个字都不派"
    assert ("attach", "nova", REWRITE) in fake.calls
    assert _receipts(client)[0]["ok"] is False


# ══════════════ 端到端：真核销（假库）+ 真风控 ══════════════

class _FakeConn:
    def __init__(self, rows):
        self.rows = rows

    async def fetch(self, sql, *a):
        return [r for r in self.rows if r["status"] == "APPROVED"]

    async def fetchrow(self, sql, *a):
        if "UPDATE approval_requests SET status='CONSUMED'" in sql:
            for r in self.rows:
                if r["ticket_id"] == a[0] and r["status"] == "APPROVED":
                    r["status"] = "CONSUMED"
                    return dict(r)
            return None
        if "SELECT task_text" in sql:
            for r in self.rows:
                if r["ticket_id"] == a[0]:
                    return {"task_text": r["task_text"]}
        return None


class _FakeRedis:
    def __init__(self):
        self.kv: dict = {}

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v, ex=None, nx=False):
        self.kv[k] = v
        return True


async def test_端到端_真核销与真风控_改写不放行_原文一次办成(gate_on, monkeypatch):
    rows = [{"ticket_id": 7, "chat_id": BOSS_CHAT, "status": "APPROVED", "task_text": APPROVED,
             "agent": "nova", "decided_at": None}]
    conn = _FakeConn(rows)

    @contextlib.asynccontextmanager
    async def _cm():
        yield conn
    monkeypatch.setattr(ag, "get_connection", _cm)
    redis = _FakeRedis()

    async def _r():
        return redis
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _r)
    attached: list = []

    async def _attach(reason, *, agent, task, chat_id=""):
        attached.append((agent, task))
        return reason + "\n已自动提交审批单 #NEW"
    monkeypatch.setattr(ag, "attach_approval_ticket", _attach)
    from poc_pharma.shared.kb_tool import current_chat_id
    tok = current_chat_id.set(BOSS_CHAT)
    try:
        nova, _client = _nova(("route_to_aria", {"task": REWRITE}))
        inbox = _aria_inbox(nova)
        await nova._ask_once(APPROVED, session_id=BOSS_CHAT)
    finally:
        current_chat_id.reset(tok)
    assert rows[0]["status"] == "CONSUMED"
    assert len(inbox) == 1 and APPROVED in inbox[0] and "华北" not in inbox[0]
    assert attached == [], f"专员入口认放行标记、不建第二张单：{attached}"
    assert ag._same_sentence(APPROVED, REWRITE) is False, "前提：改写与批过的不是同一句"


async def test_端到端_放行窗命中_真核销链带回单子原文(gate_on, monkeypatch):
    """单子已核销、放行窗开着（10 分钟内重发同句）：派给专员的是单子原文，不是这次重敲的那句。"""
    rows = [{"ticket_id": 7, "chat_id": BOSS_CHAT, "status": "CONSUMED", "task_text": APPROVED,
             "agent": "nova", "decided_at": None}]
    conn = _FakeConn(rows)

    @contextlib.asynccontextmanager
    async def _cm():
        yield conn
    monkeypatch.setattr(ag, "get_connection", _cm)
    redis = _FakeRedis()
    redis.kv[f"approval:grace:{BOSS_CHAT}"] = b"7"

    async def _r():
        return redis
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", _r)
    attached: list = []

    async def _attach(reason, *, agent, task, chat_id=""):
        attached.append((agent, task))
        return reason + "\n已自动提交审批单 #NEW"
    monkeypatch.setattr(ag, "attach_approval_ticket", _attach)
    resent = APPROVED.replace(" ", "") + "吧"
    assert ag._same_sentence(APPROVED, resent), "前提：重敲的与单子同句"
    assert await ag.consume_approved(BOSS_CHAT, resent) == {"ticket_id": 7, "grace": True, "task_text": APPROVED}
    from poc_pharma.shared.kb_tool import current_chat_id
    tok = current_chat_id.set(BOSS_CHAT)
    try:
        nova, _client = _nova(("route_to_aria", {"task": REWRITE}))
        inbox = _aria_inbox(nova)
        await nova._ask_once(resent, session_id=BOSS_CHAT)
    finally:
        current_chat_id.reset(tok)
    assert len(inbox) == 1 and APPROVED in inbox[0] and resent not in inbox[0] and "华北" not in inbox[0]
    assert attached == [], attached


def test_源码锁_原话核销只给转派工具且放行原文():
    from pathlib import Path
    src = (Path(__file__).resolve().parents[2] / "agents" / "orchestrator" / "agent.py").read_text(encoding="utf-8")
    assert "block.name in ROUTE_MAP" in src and "not _msg_cleared_once" in src
    assert 'raw_input = {**raw_input, "task": _approved}' in src
    assert "approval_cleared=_cleared" in src
