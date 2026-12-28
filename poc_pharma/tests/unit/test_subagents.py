"""子Agent（拆活小助手）：FF_SUBAGENTS 闸 + 并行拆活 + 上限 + 价格红线过滤 + 容错。

价格红线正交：每块结果过 filter_rx_price；小助手无工具→不碰价格；FF 默认关→零变化。
"""
from __future__ import annotations

# 默认知识包包已从医药翻转为通用——本文件测的是【医药皮】的内容，显式钉医药三件套，不再依赖默认（CI 无 .env 时默认=通用
# 会假红）。
import pytest as _pytest

from poc_pharma.shared import subagent_tool as sa


@_pytest.fixture(autouse=True)
def _pin_pharma_packs(monkeypatch):
    monkeypatch.setenv("JINNANG_UNIVERSAL", "pharma_base")
    monkeypatch.setenv("JINNANG_INDUSTRY", "pharma_wholesale")
    monkeypatch.setenv("JINNANG_STORE", "demo_company")
    monkeypatch.delenv("SOUL_REMOTE_URL", raising=False)


class FakeBlock:
    def __init__(self, text):
        self.type = "text"
        self.text = text


class FakeResp:
    def __init__(self, text):
        self.content = [FakeBlock(text)]


class FakeClient:
    """记录被调用了几次、每次的 instruction。"""

    def __init__(self, reply="结果", boom=False):
        self.reply = reply
        self.boom = boom
        self.calls: list[str] = []

        class _M:
            async def create(_s, *, model, max_tokens, system, messages):  # noqa: ANN001
                self.calls.append(messages[0]["content"])
                if self.boom:
                    raise RuntimeError("api down")
                return FakeResp(self.reply)

        self.messages = _M()


def _flag(monkeypatch, on: bool):
    from poc_pharma.shared import runtime_flags
    monkeypatch.setattr(runtime_flags, "is_on", lambda name: on if name == "FF_SUBAGENTS" else False)


# ---------------- FF 闸 ----------------

async def test_关时_提示自己做_不调client(monkeypatch) -> None:
    _flag(monkeypatch, False)
    c = FakeClient()
    r = await sa.delegate_subtasks([{"title": "a", "instruction": "x"}], anthropic_client=c)
    assert "note" in r and "未开启" in r["note"]
    assert c.calls == []  # 关时根本不派活


# ---------------- 并行拆活 ----------------

async def test_开时_并行跑各块_汇总(monkeypatch) -> None:
    _flag(monkeypatch, True)
    c = FakeClient(reply="这块做好了")
    subs = [{"title": "报价说明", "instruction": "写报价说明"},
            {"title": "配套话术", "instruction": "写话术"}]
    r = await sa.delegate_subtasks(subs, anthropic_client=c)
    assert len(r["results"]) == 2
    assert {x["title"] for x in r["results"]} == {"报价说明", "配套话术"}
    assert all("这块做好了" in x["result"] for x in r["results"])
    assert len(c.calls) == 2  # 两块各调一次


async def test_超过上限_截断(monkeypatch) -> None:
    _flag(monkeypatch, True)
    c = FakeClient()
    subs = [{"title": f"t{i}", "instruction": f"do {i}"} for i in range(10)]
    r = await sa.delegate_subtasks(subs, anthropic_client=c)
    assert len(r["results"]) == sa._MAX  # 最多 _MAX 块


async def test_空子任务_报错(monkeypatch) -> None:
    _flag(monkeypatch, True)
    c = FakeClient()
    r = await sa.delegate_subtasks([{"title": "a", "instruction": "  "}], anthropic_client=c)
    assert "error" in r


async def test_缺client_报错(monkeypatch) -> None:
    _flag(monkeypatch, True)
    r = await sa.delegate_subtasks([{"title": "a", "instruction": "x"}], anthropic_client=None)
    assert "error" in r


# ---------------- 容错：单块挂了不拖累 ----------------

async def test_某块api挂_其余不受影响(monkeypatch) -> None:
    _flag(monkeypatch, True)
    c = FakeClient(boom=True)  # 全挂
    r = await sa.delegate_subtasks(
        [{"title": "a", "instruction": "x"}, {"title": "b", "instruction": "y"}],
        anthropic_client=c)
    # 不抛异常、每块都有占位结果
    assert len(r["results"]) == 2
    assert all(isinstance(x["result"], str) and x["result"] for x in r["results"])


# ---------------- 价格红线：每块过 filter_rx_price ----------------

async def test_价格红线_每块结果过滤(monkeypatch) -> None:
    _flag(monkeypatch, True)
    seen = {}

    def _fake_filter(text, tool_text):
        seen["called"] = True
        return text

    import poc_pharma.shared.rx_filter as rxf
    monkeypatch.setattr(rxf, "filter_rx_price", _fake_filter)
    c = FakeClient(reply="ok")
    await sa.delegate_subtasks([{"title": "a", "instruction": "x"}], anthropic_client=c)
    assert seen.get("called") is True  # 出口前过了价格红线过滤


# ---------------- 接线：3 worker 都挂了、且默认关零变化 ----------------

def test_3worker都挂了delegate工具() -> None:
    from poc_pharma.agents.client.tool_runner import CLIENT_TOOLS
    from poc_pharma.agents.cockpit.tool_runner import COCKPIT_TOOLS
    from poc_pharma.agents.sales.tool_runner import SALES_TOOLS
    for tools in (SALES_TOOLS, CLIENT_TOOLS, COCKPIT_TOOLS):
        assert "delegate_subtasks" in {t["name"] for t in tools}


def test_FF_SUBAGENTS可被老板后台开关() -> None:
    from poc_pharma.shared import runtime_flags
    assert "FF_SUBAGENTS" in runtime_flags.TOGGLEABLE


# ---------------- 防幻觉：小助手继承主 Agent 同套铁律 + 无工具不许编 ----------------

# ---------------- 进度提示：拆活时推「处理中+小助手清单」 ----------------

async def test_拆活推进度卡_并做完更新成完成(monkeypatch) -> None:
    _flag(monkeypatch, True)
    posted, updated = {}, {}

    async def _fake_post(persona, chat_id, text):
        posted.update(persona=persona, chat_id=chat_id, text=text)
        return "om_progress_123"  # 返回 message_id

    async def _fake_update(persona, message_id, text):
        updated.update(persona=persona, message_id=message_id, text=text)
        return True

    import poc_pharma.feishu.group_post as gp
    monkeypatch.setattr(gp, "post_progress_card", _fake_post)
    monkeypatch.setattr(gp, "update_card_as_persona", _fake_update)
    from poc_pharma.shared.kb_tool import current_chat_id
    from poc_pharma.shared.operator_context import current_agent
    t1 = current_chat_id.set("oc_group1")
    t2 = current_agent.set("sales")
    try:
        c = FakeClient(reply="ok")
        await sa.delegate_subtasks(
            [{"title": "报价说明", "instruction": "x"}, {"title": "跟进话术", "instruction": "y"}],
            anthropic_client=c)
    finally:
        current_chat_id.reset(t1)
        current_agent.reset(t2)
    # 处理中卡：含 persona/chat_id/清单
    assert posted.get("chat_id") == "oc_group1" and posted.get("persona") == "sales"
    assert "处理中" in posted["text"] and "报价说明" in posted["text"]
    # 做完就地更新成 ✅完成(动态)·指向上方
    assert updated.get("message_id") == "om_progress_123"
    assert "处理完" in updated["text"] and "见上方" in updated["text"]


async def test_无chat_id_不推进度_不报错(monkeypatch) -> None:
    _flag(monkeypatch, True)
    called = {"n": 0}

    async def _fake_post(*a, **k):
        called["n"] += 1
        return "om_x"

    import poc_pharma.feishu.group_post as gp
    monkeypatch.setattr(gp, "post_progress_card", _fake_post)
    # 不设 current_chat_id/current_agent → 应静默跳过推送
    c = FakeClient(reply="ok")
    r = await sa.delegate_subtasks([{"title": "a", "instruction": "x"}], anthropic_client=c)
    assert called["n"] == 0 and len(r["results"]) == 1  # 没推进度，但活照干


# ---------------- #15 子助手继承父 soul + 共享背景交接 ----------------

class _SysClient:
    """记录每次调用收到的 system 与 user 消息（验证 soul 继承 + 背景交接）。"""

    def __init__(self):
        self.systems: list[str] = []
        self.users: list[str] = []

        class _M:
            async def create(_s, *, model, max_tokens, system, messages):  # noqa: ANN001
                self.systems.append(system)
                self.users.append(messages[0]["content"])
                return FakeResp("ok")

        self.messages = _M()


async def test_子助手继承父身份和共享背景(monkeypatch) -> None:
    _flag(monkeypatch, True)
    from poc_pharma.shared import operator_context, subagent_tool
    monkeypatch.setattr(operator_context, "get_agent", lambda: "sales")
    subagent_tool._compliance_cache = None
    c = _SysClient()
    await sa.delegate_subtasks(
        [{"title": "话术", "instruction": "写一段推广话术"}],
        shared_context="客户是甲医院采购科，已确认走维C常规装报价",
        anthropic_client=c)
    assert any("Aria" in s for s in c.systems)          # 继承父花名/团队口径(soul)
    assert any("甲医院" in u for u in c.users)            # 共享背景下发到子块(相互告知)
    assert any("写一段推广话术" in u for u in c.users)     # 该块自己的指令也在


async def test_子助手无共享背景则不加前缀(monkeypatch) -> None:
    _flag(monkeypatch, True)
    c = _SysClient()
    await sa.delegate_subtasks([{"title": "a", "instruction": "只有指令"}], anthropic_client=c)
    assert c.users[0] == "只有指令"                        # 无 shared_context → 原样，不平白加背景块


async def test_子助手合规soul走央管投射链(monkeypatch) -> None:
    """#177：子助手的合规 soul 必须来自 load_jinnang（剥离态从中央投射·不落盘·不泄露），
    绝不硬编码。钉死这条路径，防未来退化成明文常量。"""
    from poc_pharma.jinnang import jinnang_loader
    from poc_pharma.shared import subagent_tool
    monkeypatch.setattr(jinnang_loader, "load_jinnang",
                        lambda *a, **k: {"compliance_rules": ["处方药绝不泄价·央管TESTMARK"]})
    subagent_tool._compliance_cache = None
    try:
        s = subagent_tool._sub_system("sales")
        assert "TESTMARK" in s          # soul 经 load_jinnang 注入（央管可投射），非硬编码常量
    finally:
        subagent_tool._compliance_cache = None   # 清缓存防污染其它用例


async def test_子助手也继承U型思考(monkeypatch) -> None:
    """U型思考是全员配置，子助手也是团队一员，必须继承（原 #15 只注入了合规、漏了 U型思考）。"""
    from poc_pharma.jinnang import jinnang_loader
    from poc_pharma.shared import subagent_tool
    monkeypatch.setattr(jinnang_loader, "load_jinnang",
                        lambda *a, **k: {"compliance_rules": ["处方药绝不泄价"],
                                         "thinking_principles": ["【想清楚就做到底】UMARK 别只宣布不交付"]})
    subagent_tool._compliance_cache = None
    subagent_tool._thinking_cache = None
    try:
        s = subagent_tool._sub_system("sales")
        assert "UMARK" in s and "U型思考" in s          # 子助手 system 真含 U型思考
        assert "处方药绝不泄价" in s                     # 合规也在（两块都注入）
    finally:
        subagent_tool._compliance_cache = None
        subagent_tool._thinking_cache = None
