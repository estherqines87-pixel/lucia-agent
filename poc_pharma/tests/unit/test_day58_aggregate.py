"""消息聚合（人会把一个意思分几条发/打错改口/撤回）。

debounce 窗口：收到文本不立即处理，等窗口合并连续消息成一个意图；撤回的从缓冲移除。
FF_MSG_AGGREGATE 默认关（密闭），专测显式开 + 用短窗口加速。
"""

from __future__ import annotations

import asyncio
import json

import pytest

import poc_pharma.main as main


@pytest.fixture(autouse=True)
def _agg_env(monkeypatch):
    monkeypatch.setenv("FF_MSG_AGGREGATE", "1")
    # 测试用短窗口(别真等 4s)，但**不能太短**：窗口 0.2s + sleep 0.06/0.4 给足余量(≥0.14s)，
    # 否则高负载下事件循环晚触发 asyncio.sleep→误判提前 flush→偶发 flaky(实测 pre-push 抖过一次)。
    monkeypatch.setattr(main, "_AGG_WINDOW", 0.2)
    main._agg_pending.clear()
    yield
    main._agg_pending.clear()


def _msg(mid: str, text: str) -> dict:
    return {"message_id": mid, "message_type": "text",
            "content": json.dumps({"text": text}, ensure_ascii=False)}


def test_FF开关() -> None:
    assert main._agg_enabled() is True


def test_合并多条文本_保留末条元数据() -> None:
    merged = main._agg_merge_message([_msg("m1", "安排拜访示例连锁药店B"), _msg("m2", "明天下午3点")])
    assert json.loads(merged["content"])["text"] == "安排拜访示例连锁药店B\n明天下午3点"
    assert merged["message_id"] == "m2"        # 保留最后一条的 message_id


async def test_分几条发_窗口到期合并成一个意图(monkeypatch) -> None:
    captured = {}

    async def _fake_bg(chat_id, route, message, **k):
        captured["chat"], captured["msg"], captured["kw"] = chat_id, message, k
    monkeypatch.setattr(main, "_process_message_bg", _fake_bg)

    # 三条碎片，间隔很短（模拟人连打）
    main._agg_schedule("c1", "client", {"name": "client"}, _msg("m1", "安排拜访"), "ou_x", True)
    main._agg_schedule("c1", "client", {"name": "client"}, _msg("m2", "示例连锁药店B"), "ou_x", False)
    main._agg_schedule("c1", "client", {"name": "client"}, _msg("m3", "明天3点"), "ou_x", False)
    # 缓冲键 = (会话, 负责的同事, 发送人)
    assert len(main._agg_pending[main._agg_key("c1", "client", "ou_x")]["msgs"]) == 3   # 窗口内攒着，没处理

    await asyncio.sleep(0.4)                            # 等过窗口(0.2·留足余量)
    assert captured["chat"] == "c1"
    assert json.loads(captured["msg"]["content"])["text"] == "安排拜访\n示例连锁药店B\n明天3点"
    assert captured["kw"]["send_ack"] is True           # 用首条的 send_ack
    assert main._agg_key("c1", "client", "ou_x") not in main._agg_pending   # flush 后清空


async def test_后续打断重置窗口_不提前处理(monkeypatch) -> None:
    calls = {"n": 0}

    async def _fake_bg(*a, **k):
        calls["n"] += 1
    monkeypatch.setattr(main, "_process_message_bg", _fake_bg)

    main._agg_schedule("c2", "sales", {"name": "sales"}, _msg("m1", "第一句"), "", True)
    await asyncio.sleep(0.06)                            # 远没到窗口(0.2)就来新消息
    main._agg_schedule("c2", "sales", {"name": "sales"}, _msg("m2", "第二句"), "", False)
    await asyncio.sleep(0.06)                            # 距第二条(重置后)仍远没到窗口
    assert calls["n"] == 0                               # 被重置，还没处理
    await asyncio.sleep(0.4)                             # 安静过窗口(0.2)后才处理
    assert calls["n"] == 1                               # 安静后才处理一次


def test_撤回_窗口内移除() -> None:
    main._agg_pending[("c3", "sales", "")] = {
        "responder": "sales", "route": {}, "operator": "", "send_ack": True, "timer": None,
        "msgs": [_msg("m1", "a"), _msg("m2", "b")],
    }
    assert main._agg_remove("c3", "m1") is True
    assert [m["message_id"] for m in main._agg_pending[("c3", "sales", "")]["msgs"]] == ["m2"]
    assert main._agg_remove("c3", "不存在") is False
    assert main._agg_remove("没这个chat", "m1") is False


async def test_flush空缓冲_不调处理(monkeypatch) -> None:
    calls = {"n": 0}

    async def _fake_bg(*a, **k):
        calls["n"] += 1
    monkeypatch.setattr(main, "_process_message_bg", _fake_bg)
    # 撤回把消息都移除后，缓冲空 → flush 不应调处理
    main._agg_pending[("c4", "sales", "")] = {"responder": "sales", "route": {}, "operator": "",
                               "send_ack": True, "timer": None, "msgs": []}
    await main._agg_flush_later(("c4", "sales", ""))
    assert calls["n"] == 0
