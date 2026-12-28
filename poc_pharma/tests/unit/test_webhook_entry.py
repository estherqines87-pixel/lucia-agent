"""main.py 飞书 Webhook 入口测试（秒回 200 + 后台处理 + 去重）"""
from __future__ import annotations

import json

from fastapi.testclient import TestClient

from poc_pharma.main import app

client = TestClient(app)


def test_url_verification_echoes_challenge() -> None:
    """飞书首次配置回调：应原样回 challenge"""
    resp = client.post(
        "/webhook",
        json={"type": "url_verification", "challenge": "abc123"},
    )
    assert resp.status_code == 200
    assert resp.json()["challenge"] == "abc123"


def test_message_event_accepted() -> None:
    """收到消息事件：秒回 200 + handled（实际处理在后台任务，这里不验证回复内容）"""
    event = {
        "header": {"event_type": "im.message.receive_v1", "event_id": "evt_test_1"},
        "event": {
            "message": {
                "chat_id": "oc_test_chat",
                "message_id": "om_test_1",
                "message_type": "text",
                "content": json.dumps({"text": "查阿莫西林价格"}),
            }
        },
    }
    resp = client.post("/webhook", json=event)
    assert resp.status_code == 200
    body = resp.json()
    assert body["code"] == 0
    assert body["msg"] == "handled"


def test_duplicate_message_skipped() -> None:
    """同一 message_id 第二次推送：应被去重跳过"""
    event = {
        "header": {"event_type": "im.message.receive_v1", "event_id": "evt_dup"},
        "event": {
            "message": {
                "chat_id": "oc_test_chat",
                "message_id": "om_dup_unique_123",
                "message_type": "text",
                "content": json.dumps({"text": "查维生素C价格"}),
            }
        },
    }
    # 第一次：正常受理
    resp1 = client.post("/webhook", json=event)
    assert resp1.json()["code"] == 0
    # 第二次（同 message_id）：去重跳过
    resp2 = client.post("/webhook", json=event)
    assert resp2.json()["code"] == 0
    assert resp2.json()["msg"] == "duplicate skipped"


def test_unknown_event_is_handled_gracefully() -> None:
    """没有处理器的事件：不报错，返回 200 + code=0"""
    resp = client.post(
        "/webhook",
        json={"header": {"event_type": "some.other.event"}, "event": {}},
    )
    assert resp.status_code == 200
    assert resp.json()["code"] == 0


def test_image_message_routed_not_dropped(monkeypatch) -> None:
    """非文本消息（图片）现在会被路由进后台处理，不再像旧逻辑那样静默丢弃。"""
    seen: list[tuple[str, str]] = []

    async def _spy(chat_id, route, message, *, send_ack=True, operator=""):  # 签名同 _process_message_bg
        seen.append((chat_id, message.get("message_type", "")))

    monkeypatch.setattr("poc_pharma.main._process_message_bg", _spy)
    event = {
        "header": {"event_type": "im.message.receive_v1", "event_id": "evt_img"},
        "event": {
            "message": {
                "chat_id": "oc_img_chat",
                "message_id": "om_img_unique_1",
                "message_type": "image",
                "content": json.dumps({"image_key": "img_v1_xxx"}),
            }
        },
    }
    resp = client.post("/webhook", json=event)
    assert resp.json()["msg"] == "handled"
    assert seen and seen[0][1] == "image"  # 图片被派进处理，不再被丢


async def test_slow_media_concurrency_bounded(monkeypatch) -> None:
    """多人同时发语音/视频：重处理被 _MEDIA_SEM 限并发（默认 3→6），不打爆 GPU/CPU。"""
    import asyncio

    from poc_pharma import main as m

    state = {"running": 0, "peak": 0}

    async def _fake_proc(chat_id, route, message, *, send_ack=True, operator=""):  # noqa: ANN001
        state["running"] += 1
        state["peak"] = max(state["peak"], state["running"])
        await asyncio.sleep(0.03)  # 模拟 whisper/ffmpeg 重活
        state["running"] -= 1

    async def _fake_send(*a, **k):  # ACK 不占闸
        pass

    monkeypatch.setattr(m, "_process_message_bg", _fake_proc)
    monkeypatch.setattr(m, "_send_reply", _fake_send)
    route = {"name": "x", "client": None, "url": "u"}
    await asyncio.gather(*[
        m._process_slow_media("c", route, {"message_type": "audio"}) for _ in range(12)
    ])
    assert state["peak"] <= 6  # 12 个并发请求，同时在跑的 ≤ 闸上限（默认 6）


async def test_幂等键_redis可用时跨进程判重(monkeypatch):
    """C5：Redis SETNX 幂等——首见 False，重见 True；进程重启不丢（键在 Redis）。"""
    import poc_pharma.main as m

    store = {}

    class FakeRedis:
        async def set(self, key, val, nx=False, ex=None):
            if nx and key in store:
                return None  # 已存在 → SETNX 失败
            store[key] = val
            return True

    monkeypatch.setitem(m._dedup_redis_box, "r", FakeRedis())
    assert await m._already_processed("app1:om_x1") is False  # 首见
    assert await m._already_processed("app1:om_x1") is True   # 重见（幂等拦截）
    assert await m._already_processed("app2:om_x1") is False  # 不同 app 各算各的
    assert "feishu:evt:app1:om_x1" in store  # 键真的进了 Redis(可跨进程)


async def test_幂等键_redis挂了走内存兜底(monkeypatch):
    import poc_pharma.main as m

    class BoomRedis:
        async def set(self, *a, **k):
            raise ConnectionError("redis down")

    monkeypatch.setitem(m._dedup_redis_box, "r", BoomRedis())
    m._processed_event_ids.clear()
    assert await m._already_processed("app1:om_y1") is False
    assert await m._already_processed("app1:om_y1") is True  # 内存兜底仍判重
