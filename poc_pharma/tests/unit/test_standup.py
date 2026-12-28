"""晨会互聊测试：编排顺序/人设身份/风控误伤回归/缺群地址优雅跳过。全 mock。"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from poc_pharma.agents.orchestrator import standup
from poc_pharma.shared import agent_registry


class _FakeWorker:
    """假 worker：记录收到的提示词，回固定发言。"""

    def __init__(self, say: str):
        self.say = say
        self.got: list[str] = []

    async def ask(self, message, *a, **k):
        self.got.append(message)
        return self.say

    async def _ask_once(self, message, *a, **k):
        self.got.append(message)
        return self.say


def _fake_nova():
    nova = MagicMock()
    nova.model = "claude-test"
    nova.workers = {
        # 快报刻意带「处方药」关键词——风控误伤回归（首跑：ask 入口把内部转述拦成资质话术）
        "atlas": _FakeWorker("处方药缺货告急，今天优先补货。—— 经营顾问 Atlas"),
        "aria": _FakeWorker("收到，我先把**补货品类**的报价单备好。—— 销售助理 Aria"),
        "iris": _FakeWorker("我今天把跟进台账补齐。—— 客户管家 Iris"),
    }
    tb = MagicMock()
    tb.type = "text"
    tb.text = "今天最重要：补货。—— 中控调度 Nova"
    resp = MagicMock()
    resp.content = [tb]
    nova.client.messages.create = AsyncMock(return_value=resp)
    return nova


@pytest.fixture
def wired(monkeypatch):
    nova = _fake_nova()
    agent_registry.set_agent("orchestrator", nova)
    posts: list[tuple[str, str]] = []

    async def fake_post(persona, chat_id, text):
        posts.append((persona, text))

    async def fake_group():
        return "oc_standup_test"

    monkeypatch.setattr(standup, "_post_as", fake_post)
    monkeypatch.setattr(standup, "agent_group_chat_id", fake_group)
    monkeypatch.setattr(standup, "_PACING_SECONDS", 0)
    yield nova, posts
    agent_registry.set_agent("orchestrator", None)


async def test_晨会七发言_含干活交付_顺序与身份正确(wired):
    """人性化+ 干活：开场→快报→表态×2→当场干活交付×2→Nova 收口。"""
    nova, posts = wired
    assert await standup.run_morning_standup() is True
    personas = [p[0] for p in posts]
    assert len(personas) == 7
    assert personas[0] == "orchestrator" and personas[1] == "cockpit"  # 主持开场+数据先行
    assert set(personas[2:4]) == {"sales", "client"}  # 表态两位按日轮换
    assert {personas[4], personas[5]} == {"sales", "client"}  # 干活交付两位
    assert personas[6] == "orchestrator"  # Nova 收口
    assert "Atlas" in posts[1][1] and "Nova" in posts[6][1]


async def test_快报含处方药词_工人发言不被入口风控误拦(wired):
    """回归：晨会输入是系统生成的内部快报，不该被「防用户敏感请求」的风控拦成资质话术。"""
    nova, posts = wired
    await standup.run_morning_standup()
    aria_text = [t for p, t in posts if p == "sales"][0]
    assert "资质" not in aria_text and "审批" not in aria_text  # 不是风控拦截话术
    assert "Aria" in aria_text
    # Aria/Iris 确实读到了快报内容（带处方药词的内部转述照常进 LLM）
    assert any("处方药" in g for g in nova.workers["aria"].got)


async def test_缺群地址_优雅跳过(wired, monkeypatch):
    async def no_group():
        return ""

    monkeypatch.setattr(standup, "agent_group_chat_id", no_group)
    assert await standup.run_morning_standup() is False


async def test_快报为空_不发任何消息(wired):
    nova, posts = wired
    nova.workers["atlas"].say = "   "
    assert await standup.run_morning_standup() is False
    assert posts == []


async def test_Ann快报已含链接_照常发不崩(wired, monkeypatch):
    """回归(第五轮审计)：Ann 回复已带 feishu.cn 链接时，补蓝链分支的_lb_url 作用域 bug 会 UnboundLocalError 把发言静默吞掉。
    修后应原样照发。"""
    nova, posts = wired
    monkeypatch.setenv("FEISHU_CONCIERGE_APP_ID", "cli_test")

    reply_with_link = "今天客服 20 单，详见 https://x.feishu.cn/base/abc —— 客服 Ann"

    class _Resp:
        def json(self):
            return {"reply": reply_with_link}

    class _Client:
        async def post(self, *a, **k):
            return _Resp()

    monkeypatch.setattr("poc_pharma.shared.http_client.get_client", lambda: _Client())
    monkeypatch.setattr(standup, "_PACING_SECONDS", 0)

    await standup.run_morning_standup()
    concierge_posts = [t for p, t in posts if p == "concierge"]
    assert concierge_posts, "Ann 发言被静默吞掉了（回归未修）"
    # 已含链接 → 不重复补蓝链，原文照发
    assert concierge_posts[0] == reply_with_link


async def test_Ann快报无链接_补蓝链(wired, monkeypatch):
    """Ann 回复没链接且拿得到 URL → 补一条外部线索台账蓝链。"""
    nova, posts = wired
    monkeypatch.setenv("FEISHU_CONCIERGE_APP_ID", "cli_test")

    class _Resp:
        def json(self):
            return {"reply": "今天客服 20 单，有 3 条线索要跟进 —— 客服 Ann"}

    class _Client:
        async def post(self, *a, **k):
            return _Resp()

    monkeypatch.setattr("poc_pharma.shared.http_client.get_client", lambda: _Client())
    monkeypatch.setattr(standup, "_PACING_SECONDS", 0)
    monkeypatch.setattr("poc_pharma.agents.concierge.lead_bridge.lead_board_url",
                        lambda: "https://x.feishu.cn/base/leads")

    await standup.run_morning_standup()
    concierge_posts = [t for p, t in posts if p == "concierge"]
    assert concierge_posts and "外部客服线索台账" in concierge_posts[0]
    assert "()" not in concierge_posts[0]   # 绝不空链


async def test_Ann快报无链接且URL空_不拼空链(wired, monkeypatch):
    """URL 拿不到（未接飞书）→ 诚实不补，绝不输出 [台账]() 空链。"""
    nova, posts = wired
    monkeypatch.setenv("FEISHU_CONCIERGE_APP_ID", "cli_test")

    class _Resp:
        def json(self):
            return {"reply": "今天客服 20 单 —— 客服 Ann"}

    class _Client:
        async def post(self, *a, **k):
            return _Resp()

    monkeypatch.setattr("poc_pharma.shared.http_client.get_client", lambda: _Client())
    monkeypatch.setattr(standup, "_PACING_SECONDS", 0)
    monkeypatch.setattr("poc_pharma.agents.concierge.lead_bridge.lead_board_url", lambda: "")

    await standup.run_morning_standup()
    concierge_posts = [t for p, t in posts if p == "concierge"]
    assert concierge_posts and "()" not in concierge_posts[0]


async def test_post_as_发富卡片(monkeypatch):
    """晨会统一走富卡片（和晨报/webhook 一致观感），_post_as 调 send_rich_card 用本人身份发。"""
    sent = {}

    async def fake_send_rich_card(fc, chat_id, text):
        sent["chat_id"], sent["text"] = chat_id, text

    monkeypatch.setattr("poc_pharma.feishu.messages.send_rich_card", fake_send_rich_card)
    monkeypatch.setattr(standup, "FeishuClient", lambda **k: object())
    await standup._post_as("sales", "oc_x", "我先把**补货品类**的报价单备好 💪")
    assert sent["chat_id"] == "oc_x" and "补货品类" in sent["text"]


async def test_Ann环节_未配飞书app_静默跳过(wired, monkeypatch):
    """Ann 飞书 app 未建时晨会照常 7 发言，不报错不卡住。"""
    monkeypatch.delenv("FEISHU_CONCIERGE_APP_ID", raising=False)
    nova, posts = wired
    assert await standup.run_morning_standup() is True
    assert all(p != "concierge" for p, _ in posts)
    assert len(posts) == 7
