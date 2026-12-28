"""小秘（第6个Agent）测试：转达能力 + 工具分发 + ask 冒烟 + 价格红线正交。"""
from __future__ import annotations

import httpx
import pytest

from poc_pharma.agents.secretary import tool_runner
from poc_pharma.agents.secretary.agent import PharmaSecretaryAgent
from poc_pharma.agents.secretary.capabilities import team_relay


@pytest.fixture(autouse=True)
def _boss_is_ou_boss(monkeypatch):
    """转达/读老板消息只给老板本人——这里不连库，按 open_id 认：ou_boss=老板，其余=员工。权限管控出厂开：小秘工具也过
    rbac.guard → 老板要在角色表里。"""
    from poc_pharma.shared import caller_identity, rbac

    async def fake_resolve(operator=None, web_uid=None):
        if operator is None and web_uid is None:
            operator, web_uid = caller_identity._ids()
        if operator == "ou_boss":
            return {"user_id": 1, "role": "boss", "enterprise_id": 1, "name": "张总"}
        if operator or web_uid:
            return {"user_id": 9, "role": "sales", "enterprise_id": 1, "name": "小王"}
        return None

    monkeypatch.setattr(caller_identity, "resolve_actor", fake_resolve)
    monkeypatch.setitem(rbac._USER_ROLES, "ou_boss", "boss")
    # 每个用例从「系统调用（无身份）」起步：别的测试文件 set 了身份不 reset 会漏进来，把这里认成员工
    from poc_pharma.shared.kb_tool import current_chat_id
    from poc_pharma.shared.operator_context import current_operator, current_web_uid
    toks = (current_operator.set(""), current_web_uid.set(""), current_chat_id.set(""))
    yield
    current_operator.reset(toks[0])
    current_web_uid.reset(toks[1])
    current_chat_id.reset(toks[2])


# ── 转达：别名解析 + HTTP 转发(带老板身份) ──
def test_resolve_aliases():
    assert team_relay._resolve("Atlas") == "cockpit"
    assert team_relay._resolve("Aria") == "sales"
    assert team_relay._resolve("") == "orchestrator"
    assert team_relay._resolve("cockpit") == "cockpit"
    assert team_relay._resolve("不认识的") == "orchestrator"


async def test_relay_to_team_forwards_with_operator(monkeypatch):
    from poc_pharma.shared.operator_context import current_operator
    cap: dict = {}

    class _Resp:
        status_code = 200

        def json(self):
            return {"reply": "Atlas：本周 80 笔 ¥95.3 万"}

    class _Client:
        def __init__(self, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **k):
            cap["url"] = url
            cap["operator"] = k["json"]["operator"]
            cap["message"] = k["json"]["message"]
            return _Resp()

    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    tok = current_operator.set("ou_boss")
    try:
        out = await team_relay.relay_to_team("本周销售额", "Atlas")
    finally:
        current_operator.reset(tok)
    assert out["reply"].startswith("Atlas") and out["member"] == "cockpit"
    assert cap["operator"] == "ou_boss"        # 老板身份透传(经营数据/RBAC 按老板)
    assert cap["url"].endswith("/ask") and cap["message"] == "本周销售额"


async def test_relay_in_group_posts_answer_as_persona(monkeypatch):
    """群内协调：小秘开场 + 对口同事用自己身份把答案贴进群 + 返回答案供回禀。"""
    from poc_pharma.feishu import colleague, group_post
    from poc_pharma.shared.operator_context import current_operator
    posts: list = []

    async def fake_group(*a):
        return "oc_internal_group"

    async def fake_post(persona, chat_id, text):
        posts.append((persona, chat_id, text))
        return True

    class _Resp:
        status_code = 200

        def json(self):
            return {"reply": "本周成交 80 笔 ¥95.3 万"}

    class _Client:
        def __init__(self, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **k):
            return _Resp()

    monkeypatch.setattr(colleague, "agent_group_chat_id", fake_group)
    monkeypatch.setattr(group_post, "post_as_persona", fake_post)
    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    tok = current_operator.set("ou_boss")
    try:
        out = await team_relay.relay_in_group("本周销售额", "Atlas")
    finally:
        current_operator.reset(tok)
    assert out["member"] == "cockpit" and out["posted_to_group"] is True
    assert "95.3" in out["reply"]
    # 两条群发：小秘开场(secretary) + Atlas(cockpit)用自己身份贴真实答案
    personas = [p[0] for p in posts]
    assert personas == ["secretary", "cockpit"]
    assert posts[1][2] == "本周成交 80 笔 ¥95.3 万"   # 答案原样以 Atlas 身份贴群


async def test_relay_in_group_degrades_without_group(monkeypatch):
    """没配互聊群 → 不贴群、仍把真实结果拿回来（开发环境/没建群也能用）。"""
    from poc_pharma.feishu import colleague, group_post
    calls: list = []

    async def no_group(*a):
        return ""

    async def fake_post(persona, chat_id, text):
        calls.append(persona)
        return True

    class _Resp:
        status_code = 200

        def json(self):
            return {"reply": "客户档案：示例连锁药店B"}

    class _Client:
        def __init__(self, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **k):
            return _Resp()

    monkeypatch.setattr(colleague, "agent_group_chat_id", no_group)
    monkeypatch.setattr(group_post, "post_as_persona", fake_post)
    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    out = await team_relay.relay_in_group("查客户示例连锁药店B", "Iris")
    assert out["member"] == "client" and out["posted_to_group"] is False
    assert "示例连锁药店B" in out["reply"]
    assert calls == []          # 没群地址 → 一次群发都没有


async def test_report_to_boss_ff_gated(monkeypatch):
    """主动汇报老板：FF 关/没配 open_id → 不投递；都齐 → 以小秘身份私信老板。"""
    from poc_pharma.feishu import group_post
    from poc_pharma.shared import secretary_outbox
    sent: list = []

    async def fake_dm(persona, open_id, text):
        sent.append((persona, open_id, text))
        return True

    async def fake_drain(limit=50, key=None):
        return [{"from": "Aria", "text": "产品图出好了"}]

    monkeypatch.setattr(group_post, "dm_as_persona", fake_dm)
    monkeypatch.setattr(secretary_outbox, "drain_updates", fake_drain)

    # FF 关 → 直接跳过（向后兼容，不动 WorkBuddy 拉取口径）
    monkeypatch.delenv("FF_SECRETARY_REPORT", raising=False)
    assert await secretary_outbox.report_to_boss() is False
    # FF 开但没配老板 open_id → 跳过
    monkeypatch.setenv("FF_SECRETARY_REPORT", "1")
    monkeypatch.delenv("SECRETARY_BOSS_OPEN_ID", raising=False)
    assert await secretary_outbox.report_to_boss() is False
    assert sent == []
    # 都齐 → 私信老板
    monkeypatch.setenv("SECRETARY_BOSS_OPEN_ID", "ou_boss")
    assert await secretary_outbox.report_to_boss() is True
    assert sent and sent[0][0] == "secretary" and sent[0][1] == "ou_boss"
    assert "产品图出好了" in sent[0][2]


async def test_outbox_two_queues_non_exclusive(monkeypatch):
    """WorkBuddy 拉取(_KEY) 和 小秘主动汇报(_KEY_REPORT) 互不抢：FF 开时同一条入两队列，各 drain 各的。"""
    from poc_pharma.shared import secretary_outbox

    class _FakeRedis:
        def __init__(self):
            self.lists: dict = {}
            self.kv: dict = {}

        async def set(self, k, v, nx=False, ex=None):
            if nx and k in self.kv:
                return None
            self.kv[k] = v
            return True

        async def lpush(self, k, v):
            self.lists.setdefault(k, []).insert(0, v)

        async def ltrim(self, k, a, b):
            pass

        async def rpop(self, k):
            lst = self.lists.get(k) or []
            return lst.pop() if lst else None

    fake = _FakeRedis()

    async def get_fake():
        return fake

    monkeypatch.setattr(secretary_outbox, "_get_redis", get_fake)
    monkeypatch.setattr(secretary_outbox, "_push_wecom", lambda *a, **k: _async_none())

    # FF 开 → 入两条队列
    monkeypatch.setenv("FF_SECRETARY_REPORT", "1")
    await secretary_outbox.notify_secretary("产品图出好了", "Aria")
    assert len(fake.lists.get(secretary_outbox._KEY, [])) == 1
    assert len(fake.lists.get(secretary_outbox._KEY_REPORT, [])) == 1

    # WorkBuddy 拉走 _KEY → 不影响 _KEY_REPORT（小秘仍能汇报同一条）
    wb = await secretary_outbox.drain_updates()
    assert wb[0]["text"] == "产品图出好了"
    assert len(fake.lists.get(secretary_outbox._KEY_REPORT, [])) == 1   # 报告队列还在
    rep = await secretary_outbox.drain_updates(key=secretary_outbox._KEY_REPORT)
    assert rep[0]["text"] == "产品图出好了"


async def _async_none():
    return None


async def test_relay_empty_and_error(monkeypatch):
    assert "error" in await team_relay.relay_to_team("", "Aria")   # 空内容

    class _Boom:
        def __init__(self, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **k):
            raise httpx.ConnectError("down")

    monkeypatch.setattr(httpx, "AsyncClient", _Boom)
    out = await team_relay.relay_to_team("出方案", "Aria")
    assert "error" in out and "连不上" in out["error"]            # 连不上→友好兜底不抛


# ── 工具分发 ──
async def test_tool_runner_dispatch(monkeypatch):
    async def fake_relay(message, who="orchestrator"):
        return {"reply": f"已转给{who}: {message}"}

    monkeypatch.setitem(tool_runner._TOOL_FUNCS, "relay_to_team", fake_relay)
    r = await tool_runner.run_tool("relay_to_team", {"message": "出方案", "who": "sales"})
    assert "已转给sales" in r["reply"]
    # list_team(同步)
    t = await tool_runner.run_tool("list_team", {})
    assert any(m["name"] == "Atlas" for m in t["team"])
    # 未知工具
    assert "error" in await tool_runner.run_tool("nope", {})


async def test_check_my_updates(monkeypatch):
    from poc_pharma.shared import secretary_outbox

    async def fake_drain(limit=50):
        return [{"from": "Aria", "text": "产品图出好了"}]

    monkeypatch.setattr(secretary_outbox, "drain_updates", fake_drain)
    from poc_pharma.shared.operator_context import current_operator
    tok = current_operator.set("ou_boss")   # 只有老板本人能取走
    try:
        r = await tool_runner.run_tool("check_my_updates", {})
    finally:
        current_operator.reset(tok)
    assert r["updates"][0]["from"] == "Aria"


# ── ask 冒烟 + 价格红线正交 ──
def _fake_client(reply_text):
    class _Blk:
        type = "text"

        def __init__(self, t):
            self.text = t

    class _Resp:
        stop_reason = "end_turn"
        usage = None

        def __init__(self, t):
            self.content = [_Blk(t)]

    class _Msgs:
        async def create(self, **k):
            return _Resp(reply_text)

    class _C:
        def __init__(self):
            self.messages = _Msgs()

    return _C()


async def test_secretary_ask_smoke():
    agent = PharmaSecretaryAgent(anthropic_client=_fake_client("你好老板，我是 Esther，有事我转给团队办。"))
    out = await agent.ask("你好")
    assert "Esther" in out


async def test_secretary_ask_blank_and_risk():
    agent = PharmaSecretaryAgent(anthropic_client=_fake_client("x"))
    assert (await agent.ask("   ")).strip()        # 空入口→非空兜底
    # 风控敏感词(管制/麻醉等)→拦截(不进 LLM)。用一个确定触发风控的词。
    blocked = await agent.ask("帮我搞点麻醉药")
    assert blocked and ("资质" in blocked or "合规" in blocked or "审批" in blocked or "抱歉" in blocked)
