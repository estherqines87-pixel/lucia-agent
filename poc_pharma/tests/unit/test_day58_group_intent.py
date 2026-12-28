"""群分诊改 AI 理解意图（替代关键词硬匹配）。

不@群消息该谁接：紧急词走确定性快判；其余 LLM 看懂意图判角色（同 msg_id 进程内缓存
一次供 5 个 app_id 复用）；LLM 不可用 fail-open 回退关键词 decide_group_responder。
"""

from __future__ import annotations

import pytest

import poc_pharma.main as main


@pytest.fixture(autouse=True)
def _clear_intent_cache():
    main._intent_cache.clear()
    main._intent_cache_order.clear()
    yield
    main._intent_cache.clear()
    main._intent_cache_order.clear()


# ---------------- _group_responder：AI 理解为主 ----------------

async def test_祈使指令_AI判业务域对口出来(monkeypatch) -> None:
    """「安排我明天去拜访示例连锁药店B」无疑问词，关键词会漏判；AI 看懂=client→Iris 出来。"""
    async def _fake(text):
        return "client"
    monkeypatch.setattr(main, "_classify_group_intent", _fake)
    r, ack = await main._group_responder("m1", "安排我明天下午3点去拜访示例连锁药店B", None)
    assert r == "client" and ack is True


async def test_闲聊_AI判none沉默(monkeypatch) -> None:
    async def _fake(text):
        return "none"
    monkeypatch.setattr(main, "_classify_group_intent", _fake)
    r, ack = await main._group_responder("m2", "哈哈中午一起吃饭啊", None)
    assert r is None


async def test_问大家_AI判all透传_全员冒泡(monkeypatch) -> None:
    """「大家都在干嘛」→ all 透传给 main，由 main 让 4 个内部 Agent 各自冒泡。"""
    async def _fake(text):
        return "all"
    monkeypatch.setattr(main, "_classify_group_intent", _fake)
    r, ack = await main._group_responder("m2b", "大家都在干嘛", None)
    assert r == "all"


async def test_紧急词_零LLM快判(monkeypatch) -> None:
    """断货/客诉等紧急词走确定性快判，不调 LLM（秒级提醒，不发 ACK）。"""
    called = {"n": 0}

    async def _fake(text):
        called["n"] += 1
        return "none"
    monkeypatch.setattr(main, "_classify_group_intent", _fake)
    r, ack = await main._group_responder("m3", "示例连锁药店B那批货断货了", None)
    assert called["n"] == 0           # 紧急词没调 LLM
    assert r is not None and ack is False  # 是插话提醒，不发 ACK


async def test_LLM不可用_回退关键词(monkeypatch) -> None:
    """LLM 挂了（返回 None）→ fail-open 回退关键词 decide_group_responder，绝不全群哑火。"""
    async def _down(text):
        return None
    monkeypatch.setattr(main, "_classify_group_intent", _down)
    # 「阿莫西林多少钱」含关键词→关键词兜底仍能判 sales
    r, ack = await main._group_responder("m4", "阿莫西林多少钱", None)
    assert r == "sales"


async def test_同msg_id缓存复用_不重复调LLM(monkeypatch) -> None:
    calls = {"n": 0}

    async def _fake(text):
        calls["n"] += 1
        return "cockpit"
    monkeypatch.setattr(main, "_classify_group_intent", _fake)
    await main._group_responder("mX", "本周库存怎么样", None)
    await main._group_responder("mX", "本周库存怎么样", None)   # 同 msg_id（另一个 app_id 复用）
    assert calls["n"] == 1                                      # 只分类一次


# ---------------- _classify_group_intent：解析与容错 ----------------

async def test_classify_解析标签(monkeypatch) -> None:
    class _Blk:
        type = "text"
        text = "client"

    class _Resp:
        content = [_Blk()]

    class _Msgs:
        async def create(self, **k):
            return _Resp()

    class _Client:
        messages = _Msgs()
    monkeypatch.setattr(main, "_intent_client", lambda: _Client())
    assert await main._classify_group_intent("安排拜访XX客户") == "client"


async def test_classify_异常返回None(monkeypatch) -> None:
    class _Msgs:
        async def create(self, **k):
            raise RuntimeError("api down")

    class _Client:
        messages = _Msgs()
    monkeypatch.setattr(main, "_intent_client", lambda: _Client())
    assert await main._classify_group_intent("随便") is None
