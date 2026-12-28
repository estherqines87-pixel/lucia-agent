"""G2「核心业务贯通」修复 行为锁。

全程不连库/不连 Redis：审批门的 DB/Redis 与 LLM 全部桩掉，复用审计探针
（probe_nova_worker_approval.py / probe_grace_window.py）的接线思路。

老板批准后经 Nova 派工，专员入口不再把同一句再拦一次建第二张单；无来源会话不落孤儿单 放行窗只对「刚批的那句话」放，同
会话另一句敏感请求照常建单 核销只认同句（归一化同文或 ≥0.9）；报告里四组「相似不同句」一律不核销 语义缓存多租户分企业；
派生不出企业不读不写；单租户键一字不变 自动记忆归属走 dash:{eid} 会话咽喉；多租户派生不出不记不注入 Esther 转达会话按
发起会话/发起人派生，不再全员共用 secretary-relay
"""
from __future__ import annotations

import contextlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from poc_pharma.shared import approval_gate as ag


@pytest.fixture(autouse=True)
def _nova_legacy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """默认「首调前判必须交同事」+「单派答完直接交」（锁在 test_v1108_nova_fewer_calls）；本文件锁的是 Nova 汇总轮 / 事后兜底
    那条路（多步派工与开关关掉时仍走它）→ 这里固定走老路。"""
    monkeypatch.setenv("NOVA_PASSTHROUGH", "0")

ROOT = Path(__file__).resolve().parents[2]   # poc_pharma/
BOSS_CHAT = "oc_boss_chat"
TASK = "给华东代理商安排 3 个点的返点，本月执行"
OTHER = "给华南代理返点 20 个点，走私人账户"
_REASON = "涉及大额/特殊条款，须经老板审批后再执行。"


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _ret(v):
    async def _c(*a, **k):
        return v
    return _c()


class _FakeRedis:
    def __init__(self, kv: dict | None = None) -> None:
        self.kv = dict(kv or {})

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v, ex=None, nx=False):
        self.kv[k] = v
        return True


class _FakeConn:
    """fetch → APPROVED 单列表；fetchrow(SELECT task_text) → 放行窗那张单的原话；fetchrow(UPDATE) → 核销结果。"""

    def __init__(self, approved_rows=None, grace_text: str | None = None):
        self.approved_rows = list(approved_rows or [])
        self.grace_text = grace_text
        self.consumed: list[int] = []

    async def fetch(self, sql, *a):
        return list(self.approved_rows)

    async def fetchrow(self, sql, *a):
        if "SELECT task_text" in sql:
            return {"task_text": self.grace_text} if self.grace_text is not None else None
        if "UPDATE approval_requests SET status='CONSUMED'" in sql:
            self.consumed.append(int(a[0]))
            for r in self.approved_rows:
                if r["ticket_id"] == a[0]:
                    return {**r, "status": "CONSUMED"}
            return None
        return None

    async def execute(self, sql, *a):
        return None


def _conn_cm(conn):
    @contextlib.asynccontextmanager
    async def _cm():
        yield conn
    return _cm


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
    yield


def _resp(stop: str, blocks):
    r = MagicMock()
    r.stop_reason = stop
    r.content = blocks
    r.usage = None
    return r


def _nova(task: str):
    """Nova：第一轮派工给 Aria，第二轮收口说人话。"""
    from poc_pharma.agents.orchestrator.agent import PharmaOrchestratorAgent
    tool_block = SimpleNamespace(type="tool_use", id="tu1", name="route_to_aria", input={"task": task})
    text_block = SimpleNamespace(type="text", text="已安排 Aria 处理。")
    client = AsyncMock()
    client.messages.create = AsyncMock(side_effect=[_resp("tool_use", [tool_block]), _resp("end_turn", [text_block])])
    return PharmaOrchestratorAgent(client)


# ══════════════ Nova→专员 审批闭环 ══════════════

async def test_r1_老板批准后经nova派工_专员不再二次拦_不建第二张单(gate_on, monkeypatch):
    """复刻探针 probe_nova_worker_approval：Nova 核销放行 → Aria 入口同一句不再拦、不建孤儿单、真办事。"""
    monkeypatch.setattr("poc_pharma.agents.orchestrator.agent.query_product",
                        AsyncMock(return_value={"needs_clarification": False}))
    calls: list[tuple] = []

    async def fake_consume(chat_id, task):
        calls.append(("consume", chat_id, task))
        return {"ticket_id": 7, "status": "CONSUMED"} if chat_id == BOSS_CHAT else None

    async def fake_attach(reason, *, agent, task, chat_id=""):
        calls.append(("attach", chat_id, agent))
        return reason + "\n已自动提交审批单 #NEW"
    monkeypatch.setattr(ag, "consume_approved", fake_consume)
    monkeypatch.setattr(ag, "attach_approval_ticket", fake_attach)

    nova = _nova(TASK)
    aria = nova.workers["aria"]
    aria._ask_once = AsyncMock(return_value="【Aria 放行并办理】")
    reply = await nova._ask_once(TASK, session_id=BOSS_CHAT)

    assert ("consume", BOSS_CHAT, TASK) in calls, "Nova 入口按老板会话核销"
    assert not [c for c in calls if c[0] == "attach"], f"专员不该再建单：{calls}"
    aria._ask_once.assert_awaited_once()
    assert "已安排 Aria 处理" in reply
    assert ag.dispatch_cleared(TASK) is False, "派工结束标记必须清掉（with 块成对）"


async def test_r1_nova没核销时专员照常自己判_建单落在老板会话而非空会话(gate_on, monkeypatch):
    """反向：Nova 这头风控没拦（任务干净）、专员那头拦了 → 专员建单，会话=进程内 current_chat_id（老板会话），不是 ''。"""
    monkeypatch.setattr("poc_pharma.agents.orchestrator.agent.query_product",
                        AsyncMock(return_value={"needs_clarification": False}))
    calls: list[tuple] = []

    async def fake_consume(chat_id, task):
        calls.append(("consume", chat_id, task))
        return None

    async def fake_attach(reason, *, agent, task, chat_id=""):
        calls.append(("attach", chat_id, agent))
        return reason + "\n已自动提交审批单 #NEW"
    monkeypatch.setattr(ag, "consume_approved", fake_consume)
    monkeypatch.setattr(ag, "attach_approval_ticket", fake_attach)
    # 只让 Aria 入口那道风控拦（Nova 入口用真 risk_check·干净任务不拦）
    monkeypatch.setattr("poc_pharma.agents.sales.agent.risk_check", lambda m: (True, _REASON))
    from poc_pharma.shared.kb_tool import current_chat_id
    tok = current_chat_id.set(BOSS_CHAT)   # service_base /ask 会这样设
    try:
        nova = _nova("帮我查一下维C片的零售价")
        aria = nova.workers["aria"]
        aria._ask_once = AsyncMock(return_value="不该到这")
        await nova._ask_once("帮我查一下维C片的零售价", session_id=BOSS_CHAT)
    finally:
        current_chat_id.reset(tok)
    assert ("attach", BOSS_CHAT, "sales") in calls, calls
    assert not [c for c in calls if c[0] == "attach" and c[1] == ""], "绝不再出空会话孤儿单"
    aria._ask_once.assert_not_awaited()


def test_r1_派工放行标记_只认整段包含_出块即清():
    core = "给华东代理返点3个点"
    assert ag.dispatch_cleared(core) is False
    with ag.dispatch_clearance(core):
        assert ag.dispatch_cleared("【交接背景】…\n" + core + "\n\n【回执要求】…") is True
        assert ag.dispatch_cleared("给华北代理返点8个点") is False, "另一句不蹭"
        assert ag.dispatch_cleared("") is False
    assert ag.dispatch_cleared(core) is False, "with 块结束即清"
    with ag.dispatch_clearance(""):
        assert ag.dispatch_cleared("随便什么") is False, "空任务=不标记"


async def test_r1_无来源会话不落孤儿单(gate_on, monkeypatch):
    sub: list = []

    async def _submit(chat_id, agent, task, reason, **kw):
        sub.append(chat_id)
        return 42
    monkeypatch.setattr(ag, "submit", _submit)
    assert await ag.attach_approval_ticket(_REASON, agent="sales", task=TASK, chat_id="") == _REASON
    assert sub == [], "没会话=不建单（批了也续办不了、也没人可回执）"
    out = await ag.attach_approval_ticket(_REASON, agent="sales", task=TASK, chat_id=BOSS_CHAT)
    assert "#42" in out and sub == [BOSS_CHAT]


def test_r1_源码锁_四位专员会话回落进程内current_chat_id_且认派工放行标记():
    for f in ("agents/sales/agent.py", "agents/client/agent.py", "agents/cockpit/agent.py", "agents/secretary/agent.py"):
        s = _src(f)
        assert 'session_id or feishu_chat_id or current_chat_id.get() or ""' in s, f
        assert "dispatch_cleared(message) or await consume_approved(_chat, message)" in s, f
        assert "chat_id=_chat)" in s, f
    tr = _src("agents/orchestrator/tool_runner.py")
    assert 'with dispatch_clearance(core_task if approval_cleared else ""):' in tr
    assert "approval_cleared=_cleared" in _src("agents/orchestrator/agent.py")


# ══════════════ 放行窗只对同一句话 ══════════════

async def test_r2_放行窗开着_另一句敏感请求不放行_同句才放(gate_on, monkeypatch):
    conn = _FakeConn(approved_rows=[], grace_text=TASK)
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis",
                        lambda: _ret(_FakeRedis({"approval:grace:oc_group_chat": b"7"})))
    monkeypatch.setattr(ag, "get_connection", _conn_cm(conn))
    assert await ag.consume_approved("oc_group_chat", OTHER) is None, "窗开着但不是那句 → 不放"
    got = await ag.consume_approved("oc_group_chat", "给华东代理商安排3个点的返点，本月执行")   # 重敲少了空格（0.95）
    assert got == {"ticket_id": 7, "grace": True, "task_text": TASK}, "放行窗命中带回的是单子原文，不是重敲的这句"


async def test_r2_探针复刻_aria入口_窗内另一句照常建单_同句放行(gate_on, monkeypatch):
    """复刻探针 probe_grace_window：预置放行窗后发另一句敏感请求 → 仍建单；发同一句 → 放行。"""
    from poc_pharma.agents.sales.agent import PharmaSalesAgent
    conn = _FakeConn(approved_rows=[], grace_text=TASK)
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis",
                        lambda: _ret(_FakeRedis({"approval:grace:oc_group_chat": b"7"})))
    monkeypatch.setattr(ag, "get_connection", _conn_cm(conn))
    attached: list = []

    async def fake_attach(reason, *, agent, task, chat_id=""):
        attached.append((agent, chat_id, task))
        return reason + "\n已自动提交审批单 #NEW"
    monkeypatch.setattr(ag, "attach_approval_ticket", fake_attach)
    aria = PharmaSalesAgent(AsyncMock())
    aria._ask_once = AsyncMock(return_value="【Aria 放行并办理】")
    out = await aria.ask(OTHER, session_id="oc_group_chat")
    assert "审批" in out and attached == [("sales", "oc_group_chat", OTHER)]
    aria._ask_once.assert_not_awaited()
    out2 = await aria.ask(TASK, session_id="oc_group_chat")
    assert out2 == "【Aria 放行并办理】" and len(attached) == 1


# ══════════════ 核销只认同句 ══════════════

@pytest.mark.parametrize("approved, other", [
    ("给华东代理返点3个点", "给华北代理返点8个点"),                      # 0.80
    ("给张三特批5万额度", "给李四特批50万额度"),                        # 0.74
    ("给客户A出30万的合同", "给客户B出80万的合同"),                     # 0.82
    ("请给华东代理商安排3%的返点，下周执行", "请给华南代理商安排15%的返点，明天执行"),   # 0.77
])
async def test_r3_相似不同句不核销_同句才核销(gate_on, monkeypatch, approved, other):
    row = {"ticket_id": 3, "task_text": approved, "status": "APPROVED", "chat_id": "oc_1", "agent": "sales"}
    conn = _FakeConn(approved_rows=[row])
    monkeypatch.setattr("poc_pharma.shared.webauth._get_redis", lambda: _ret(_FakeRedis()))   # 没窗
    monkeypatch.setattr(ag, "get_connection", _conn_cm(conn))
    assert await ag.consume_approved("oc_1", other) is None, f"{approved!r} 的批准不能核销给 {other!r}"
    assert conn.consumed == []
    got = await ag.consume_approved("oc_1", approved + "。")   # 同句（≥0.9）
    assert got and got["ticket_id"] == 3 and conn.consumed == [3]


def test_r3_源码锁_核销阈值只剩同句判定():
    body = _src("shared/approval_gate.py").split("async def consume_approved(")[1].split("\nasync def ")[0]
    assert ">= 0.55" not in body and "difflib" not in body
    # 放行窗那条也只认同句（取回原文自己判同句，以便把原文带回给调用方）
    assert "_same_sentence(r0[" in body and "_ticket_text(tid)" in body and "_same_sentence(text, task)" in body
    # 改价工具与毛利闸原有的同句判定不动
    assert "grace_matches" in _src("agents/client/capabilities/price_admin.py")
    assert 'not _ok.get("grace") or await approval_gate.grace_matches(chat_id, task)' in _src("shared/margin_gate.py")


# ══════════════ 语义缓存分企业 ══════════════

class _CacheRedis:
    def __init__(self):
        self.kv: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}

    async def get(self, k):
        return self.kv.get(k)

    async def set(self, k, v):
        self.kv[k] = str(v)

    async def incr(self, k):
        self.kv[k] = str(int(self.kv.get(k, "0")) + 1)
        return int(self.kv[k])

    async def hget(self, k, f):
        return self.hashes.get(k, {}).get(f)

    async def hgetall(self, k):
        return dict(self.hashes.get(k, {}))

    async def hset(self, k, f, v):
        self.hashes.setdefault(k, {})[f] = v

    async def hlen(self, k):
        return len(self.hashes.get(k, {}))

    async def delete(self, k):
        self.hashes.pop(k, None)

    async def expire(self, k, ttl):
        pass


_GOOD = "库里查到 3 款维C片，价格如下：零售 ¥67.25。—— 销售助理 Aria"


def _wire_cache(monkeypatch):
    import sys

    from poc_pharma.shared import semantic_cache as sc
    fake = _CacheRedis()
    monkeypatch.setattr(sc, "_get_redis", lambda: _ret(fake))
    monkeypatch.setenv("FF_SEMCACHE", "1")
    mod = type(sys)("fake_embeddings")
    mod.embed_query = lambda q: [1.0, 0.0, 0.0]
    monkeypatch.setitem(sys.modules, "poc_pharma.shared.embeddings", mod)
    # 起缓存按发起人「看不看得到出厂价」分档：本组用例按系统调用（无发起人）跑，防别的测试文件遗留的 operator 把这里切到员
    # 工档（键多一个 :s）
    from poc_pharma.shared.operator_context import current_operator, current_web_uid
    current_operator.set("")
    current_web_uid.set("")
    return sc, fake


async def test_r4_多租户_两家同名产品不串_派生不出企业不读不写(monkeypatch):
    sc, fake = _wire_cache(monkeypatch)
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    from poc_pharma.shared.kb_tool import current_chat_id
    tok = current_chat_id.set("dash:1:u1:main")
    try:
        assert await sc.put("sales", "维C片多少钱", _GOOD, {"query_product"}) is True
        assert await sc.get("sales", "维C片多少钱") == _GOOD, "本企业命中"
        assert "semcache:sales:0:e1" in fake.hashes, "多租户键带企业维度"
    finally:
        current_chat_id.reset(tok)
    tok = current_chat_id.set("dash:2:u9:main")
    try:
        assert await sc.get("sales", "维C片多少钱") is None, "B 企业绝不命中 A 企业的价格回复"
        _b = "库里查到 1 款维C片，价格如下：零售 ¥88.00（B 企业）。—— 销售助理 Aria"
        assert await sc.put("sales", "维C片多少钱", _b, {"query_product"}) is True
        assert await sc.get("sales", "维C片多少钱") == _b
    finally:
        current_chat_id.reset(tok)
    tok = current_chat_id.set("")   # 派生不出企业（无 dash 会话·无 operator·多租户无 own_eid）
    try:
        assert await sc.get("sales", "维C片多少钱") is None
        assert await sc.put("sales", "维C片多少钱", _GOOD, {"query_product"}) is False
    finally:
        current_chat_id.reset(tok)


async def test_r4_单租户键一字不变_存量缓存不失效(monkeypatch):
    sc, fake = _wire_cache(monkeypatch)
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    assert await sc.put("sales", "维C片多少钱", _GOOD, {"query_product"}) is True
    assert list(fake.hashes) == ["semcache:sales:0"], "单租户客户机：键与过去逐字节相同"
    assert await sc.get("sales", "维C片多少钱") == _GOOD
    assert sc._key("sales", "3") == "semcache:sales:3" and sc._key("sales", "3", 12) == "semcache:sales:3:e12"


# ══════════════ 自动记忆归属走会话咽喉 ══════════════

async def test_y5_归属先看dash会话_再回落进程内会话_多租户派生不出不记(monkeypatch):
    import poc_pharma.shared.auto_memory as am
    from poc_pharma.shared import tenant
    seen: list[dict] = []

    async def _eid(chat_id=None, operator=None):
        seen.append({"chat_id": chat_id, "operator": operator})
        from poc_pharma.shared.tenant import eid_from_chat_id
        return eid_from_chat_id(chat_id)
    monkeypatch.setattr(tenant, "current_eid", _eid)
    monkeypatch.setattr("poc_pharma.shared.operator_context.get_operator", lambda: "")
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    assert await am._owner_eid("dash:9:u:c") == (True, 9)
    assert seen[-1]["chat_id"] == "dash:9:u:c"
    from poc_pharma.shared.kb_tool import current_chat_id
    tok = current_chat_id.set("dash:4:u:c")
    try:
        assert await am._owner_eid(None) == (True, 4), "没传 chat_id 回落进程内会话（与 db 层同判法）"
    finally:
        current_chat_id.reset(tok)
    assert await am._owner_eid("oc_feishu") == (False, None), "多租户派生不出 → 不记不注入"
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    assert await am._owner_eid("oc_feishu") == (True, None), "单租户：own_eid 兜底口径不变"


def test_y5_源码锁_两处归属都走_owner_eid():
    import inspect

    from poc_pharma.shared import auto_memory as am
    s = _src("shared/auto_memory.py")
    assert "tenant.current_eid(operator=" not in s, "不再只认 operator"
    # 语义缓存的「这轮会不会带个人记忆」预判（personal_possible）也走同一咽喉
    for fn in (am.maybe_capture, am.prime, am.personal_possible):
        assert "await _owner_eid(chat_id)" in inspect.getsource(fn), f"{fn.__name__} 必须走同一咽喉"


# ══════════════ Esther 转达会话派生 ══════════════

def test_y7_转达会话按发起会话或发起人派生():
    from poc_pharma.agents.secretary.capabilities import team_relay as tr
    from poc_pharma.shared.kb_tool import current_chat_id
    tok = current_chat_id.set("dash:1:u1:main")
    try:
        assert tr.relay_chat_id("ou_boss") == "relay:dash:1:u1:main"
    finally:
        current_chat_id.reset(tok)
    tok = current_chat_id.set("")
    try:
        assert tr.relay_chat_id("ou_boss") == "relay:ou_boss"
        assert tr.relay_chat_id("") == "secretary-relay", "都派生不出才回落旧键"
        long_cid = tr.relay_chat_id("x" * 100)
        assert long_cid.startswith("relay:h") and len(long_cid) <= 80, "超审批单列宽用哈希尾收口"
    finally:
        current_chat_id.reset(tok)
    assert '"chat_id": "secretary-relay"' not in _src("agents/secretary/capabilities/team_relay.py")


async def test_y7_转达请求真带派生会话(monkeypatch):
    import httpx

    from poc_pharma.agents.secretary.capabilities import team_relay as tr
    from poc_pharma.shared.kb_tool import current_chat_id
    from poc_pharma.shared.operator_context import current_operator
    cap: dict = {}

    class _Resp:
        status_code = 200

        def json(self):
            return {"reply": "ok"}

    class _Client:
        def __init__(self, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **k):
            cap.update(k["json"])
            return _Resp()
    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    # 转达只替老板本人办（按账号表认人）——这里不连库，直接认 ou_boss 是老板
    from poc_pharma.shared import caller_identity

    async def _boss(operator=None, web_uid=None):
        return {"user_id": 1, "role": "boss", "enterprise_id": 3, "name": "张总"}
    monkeypatch.setattr(caller_identity, "resolve_actor", _boss)
    t1 = current_operator.set("ou_boss")
    t2 = current_chat_id.set("dash:3:u7:main")
    try:
        out = await tr.relay_to_team("本周销售额", "Atlas")
    finally:
        current_chat_id.reset(t2)
        current_operator.reset(t1)
    assert out["reply"] == "ok" and cap["chat_id"] == "relay:dash:3:u7:main" and cap["operator"] == "ou_boss"


async def test_y7_转达单批复回执进通知中心(monkeypatch):
    """relay:dash:… 的单批准后回执走通知中心（原来 secretary-relay 不是飞书会话·回执悄悄失败）。"""
    monkeypatch.setenv("FF_APPROVAL_AUTORESUME", "1")
    got: dict = {}

    async def ns(text, from_agent="", eid=None, to_uid=None):
        got.setdefault("by_uid", {})[to_uid] = text
        return True
    monkeypatch.setattr("poc_pharma.shared.secretary_outbox.notify_secretary", ns)
    monkeypatch.setattr(ag, "resume_after_approval", lambda row: _ret({"resumed": True, "reply": "已办", "why": ""}))
    # relay: 先剥前缀；网页会话键里的 uid（后端派生）= 发起人，回执只给他本人
    row = {"ticket_id": 5, "agent": "nova", "chat_id": "relay:dash:3:7:main", "task_text": TASK, "enterprise_id": 3}
    assert await ag.notify_requester(row, approved=True, by="老板") is True
    assert "#5" in got["by_uid"][7] and "已办" in got["by_uid"][7]
