"""防环+群聊@过滤测试（实战风暴修复：4 bot 同群互回 22 秒 32 条）。"""
from __future__ import annotations

import json

from fastapi.testclient import TestClient

from poc_pharma.main import app

client = TestClient(app)


def _event(msg_id: str, sender_type: str | None = None, chat_type: str | None = None,
           mentions: list | None = None):
    message = {
        "chat_id": "oc_storm_chat",
        "message_id": msg_id,
        "message_type": "text",
        "content": json.dumps({"text": "你好"}),
    }
    if chat_type:
        message["chat_type"] = chat_type
    if mentions is not None:
        message["mentions"] = mentions
    ev: dict = {
        "header": {"event_type": "im.message.receive_v1", "event_id": f"evt_{msg_id}"},
        "event": {"message": message},
    }
    if sender_type:
        ev["event"]["sender"] = {"sender_type": sender_type}
    return ev


def test_防环_bot发的消息绝不处理() -> None:
    resp = client.post("/webhook", json=_event("om_s1", sender_type="app"))
    assert resp.json()["msg"] == "non-user sender ignored"


def test_群聊_没at任何人_静默() -> None:
    resp = client.post("/webhook", json=_event("om_s2", sender_type="user", chat_type="group"))
    assert resp.json()["msg"] == "group message not for this bot"


def test_群聊_at的是别的bot_静默() -> None:
    resp = client.post("/webhook", json=_event(
        "om_s3", sender_type="user", chat_type="group",
        mentions=[{"name": "销售助理 Aria", "key": "@_user_1"}]))
    # 未配 app_id → 兜底 orchestrator（Nova/Nova），@Aria 不归它管
    assert resp.json()["msg"] == "group message not for this bot"


def test_群聊_at本bot_正常处理() -> None:
    resp = client.post("/webhook", json=_event(
        "om_s4", sender_type="user", chat_type="group",
        mentions=[{"name": "中控调度 Nova", "key": "@_user_1"}]))
    assert resp.json()["msg"] == "handled"


def test_私聊_无mentions_照常处理() -> None:
    resp = client.post("/webhook", json=_event("om_s5", sender_type="user", chat_type="p2p"))
    assert resp.json()["msg"] == "handled"
