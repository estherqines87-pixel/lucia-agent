"""群同事感测试：寒暄识别/人设回应/错峰/webhook 分流（freechat 开关两态）。"""

from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from poc_pharma.feishu import colleague
from poc_pharma.main import app

_TZ = ZoneInfo("Asia/Shanghai")
client = TestClient(app)


# ── 纯函数层 ──

def test_寒暄识别_打招呼算_业务不算() -> None:
    assert colleague.is_greeting("大家早上好啊") is True
    assert colleague.is_greeting("@_user_1 早上好") is True  # @占位符剥掉后识别
    assert colleague.is_greeting("在吗") is True
    assert colleague.is_greeting("hello") is True
    assert colleague.is_greeting("维生素C多少钱") is False
    assert colleague.is_greeting("早上好，帮我把维生素C的报价单出一下谢谢") is False  # 超长=业务
    assert colleague.is_greeting("") is False


def test_寒暄回应_按人设和时段出文案_零LLM() -> None:
    morning = datetime(2026, 6, 11, 8, 30, tzinfo=_TZ)
    evening = datetime(2026, 6, 11, 20, 0, tzinfo=_TZ)
    r_sales = colleague.greeting_reply("sales", "大家早上好", now=morning)
    r_cockpit = colleague.greeting_reply("cockpit", "大家早上好", now=morning)
    assert r_sales != r_cockpit  # 人设不同文案不同
    assert "早" in r_sales
    r_night = colleague.greeting_reply("sales", "晚上好", now=evening)
    assert "晚" in r_night
    # 「在吗」走专属应答
    assert "在的" in colleague.greeting_reply("client", "在吗")
    # fallback 路由名（orchestrator-fallback）也能取到人设
    assert colleague.greeting_reply("orchestrator-fallback", "早上好", now=morning)


def test_错峰延迟_六个人设各不相同() -> None:
    vals = list(colleague.STAGGER_SECONDS.values())
    assert len(set(vals)) == 6  # 不同时炸出来（起含 Ann·含小秘）


# ── webhook 分流层（只测路由判定；后台处理/寒暄发送 mock 掉，不打真 LLM/飞书）──

async def _noop(*a, **k) -> None:
    return None


def _group_event(msg_id: str, text: str, mentions: list | None = None) -> dict:
    message = {
        "chat_id": "oc_colleague_chat",
        "message_id": msg_id,
        "message_type": "text",
        "chat_type": "group",
        "content": json.dumps({"text": text}, ensure_ascii=False),
    }
    if mentions is not None:
        message["mentions"] = mentions
    return {
        "header": {"event_type": "im.message.receive_v1", "event_id": f"evt_{msg_id}"},
        "event": {"message": message, "sender": {"sender_type": "user"}},
    }


def test_freechat开_群寒暄不再静默(monkeypatch) -> None:
    monkeypatch.setenv("FF_GROUP_FREECHAT", "1")
    monkeypatch.setattr("poc_pharma.main._reply_group_greeting", _noop)
    monkeypatch.setattr(colleague, "remember_group", _noop)
    resp = client.post("/webhook", json=_group_event("om_c1", "大家早上好啊"))
    assert resp.json()["msg"] == "greeting"


async def _no_last(chat_id):
    return None


def test_freechat开_对口消息归对口_Nova不抢(monkeypatch) -> None:
    # 「库存」对口 Atlas；本进程兜底路由是 orchestrator → 应让位（对口路由）
    monkeypatch.setenv("FF_GROUP_FREECHAT", "1")
    monkeypatch.setattr("poc_pharma.main._process_message_bg", _noop)
    monkeypatch.setattr(colleague, "remember_group", _noop)
    monkeypatch.setattr(colleague, "get_last_agent", _no_last)
    resp = client.post("/webhook", json=_group_event("om_c2", "今天库存情况怎么样"))
    assert resp.json()["msg"] == "group message not for this bot"


def test_freechat开_无对口问句_Nova总入口接(monkeypatch) -> None:
    monkeypatch.setenv("FF_GROUP_FREECHAT", "1")
    monkeypatch.setattr("poc_pharma.main._process_message_bg", _noop)
    monkeypatch.setattr(colleague, "remember_group", _noop)
    monkeypatch.setattr(colleague, "set_last_agent", _noop)
    monkeypatch.setattr(colleague, "get_last_agent", _no_last)
    resp = client.post("/webhook", json=_group_event("om_c2b", "这个事怎么处理？"))
    assert resp.json()["msg"] == "handled"


def test_freechat开_人聊人不插话(monkeypatch) -> None:
    monkeypatch.setenv("FF_GROUP_FREECHAT", "1")
    monkeypatch.setattr(colleague, "remember_group", _noop)
    monkeypatch.setattr(colleague, "get_last_agent", _no_last)
    resp = client.post("/webhook", json=_group_event("om_c2c", "我下午先去趟仓库再回来。"))
    assert resp.json()["msg"] == "group chitchat, staying quiet"


def test_freechat关_回到只认at口径(monkeypatch) -> None:
    monkeypatch.setenv("FF_GROUP_FREECHAT", "0")
    monkeypatch.setattr(colleague, "remember_group", _noop)
    resp = client.post("/webhook", json=_group_event("om_c3", "大家早上好啊"))
    assert resp.json()["msg"] == "group message not for this bot"


# ── 对口路由纯函数 ──

def test_对口分类_各域关键词() -> None:
    assert colleague.classify_domain("维生素C多少钱") == "sales"
    assert colleague.classify_domain("查下客户C00143的跟进") == "client"
    assert colleague.classify_domain("这个月销售额怎么样") == "cockpit"
    assert colleague.classify_domain("明天见") is None


def test_决策_问句对口域_直接归对口() -> None:
    responder, ack = colleague.decide_group_responder("维生素C片多少钱？", None)
    assert responder == "sales" and ack is True


def test_决策_人聊人沉默_紧急词插话提醒() -> None:
    assert colleague.decide_group_responder("我下午去趟仓库。", None)[0] is None
    responder, ack = colleague.decide_group_responder("阿莫西林好像断货了", None)
    assert responder in ("sales", "cockpit") and ack is False  # 出来提醒，不发「正在处理」回执


def test_决策_短消息粘住上一位() -> None:
    responder, _ = colleague.decide_group_responder("2", "sales")
    assert responder == "sales"
    responder2, _ = colleague.decide_group_responder("那库存呢", "sales")  # 含「库存」对口 Atlas
    assert responder2 == "cockpit"


def test_freechat开_群内不at的图片_全员沉默(monkeypatch) -> None:
    """员工互相发截图是人聊人；要 bot 看图就@它。"""
    monkeypatch.setenv("FF_GROUP_FREECHAT", "1")
    monkeypatch.setattr(colleague, "remember_group", _noop)
    ev = _group_event("om_c4", "")
    ev["event"]["message"]["message_type"] = "image"
    ev["event"]["message"]["content"] = "{\"image_key\": \"img_x\"}"
    resp = client.post("/webhook", json=ev)
    assert resp.json()["msg"] == "group chitchat, staying quiet"


def test_寒暄点名识别() -> None:
    """演练：「在吗 Aria」只该 Aria 回，不是四个人全跳出来。"""
    assert colleague.greeting_targets("在吗 Aria") == ["sales"]
    assert colleague.greeting_targets("Atlas 早！") == ["cockpit"]
    assert colleague.greeting_targets("大家早上好啊") == []
    assert set(colleague.greeting_targets("AriaIris 都在吗")) == {"sales", "client"}


def test_寒暄点名_没被点的bot沉默(monkeypatch) -> None:
    monkeypatch.setenv("FF_GROUP_FREECHAT", "1")
    monkeypatch.setattr(colleague, "remember_group", _noop)
    # 本进程兜底路由是 orchestrator（Nova），「在吗 Aria」点的是 Aria → Nova 沉默
    resp = client.post("/webhook", json=_group_event("om_c5", "在吗 Aria"))
    assert resp.json()["msg"] == "greeting not for this bot"


def test_寒暄点名_被点的bot回应并记粘性(monkeypatch) -> None:
    monkeypatch.setenv("FF_GROUP_FREECHAT", "1")
    monkeypatch.setattr(colleague, "remember_group", _noop)
    monkeypatch.setattr(colleague, "set_last_agent", _noop)
    monkeypatch.setattr("poc_pharma.main._reply_group_greeting", _noop)
    resp = client.post("/webhook", json=_group_event("om_c6", "Nova 在吗"))
    assert resp.json()["msg"] == "greeting"


def test_Ann对内面_对口域与点名() -> None:
    assert colleague.classify_domain("客服那边今天怎么样") == "concierge"
    assert colleague.classify_domain("网页咨询今天多吗") == "concierge"
    assert "concierge" in colleague.greeting_targets("Ann 在吗")
    assert "在的" in colleague.greeting_reply("concierge", "在吗")


# ── 同事代班应答 ──

def test_代班者确定性_全bot算同一人() -> None:
    import poc_pharma.main as m
    assert m._cover_duty("concierge") == "orchestrator"  # Ann 掉线→Nova 代班
    assert m._cover_duty("orchestrator") == "cockpit"    # Nova 掉线→Atlas 代班
    assert m._cover_duty("sales") == "orchestrator"


async def test_代班核查_同事掉线则出来说明_接到则沉默(monkeypatch) -> None:
    import poc_pharma.main as m

    said = []

    async def fake_send(fc, chat_id, text, **k):
        said.append(text)

    class FakeRedis:
        def __init__(self, seen):
            self.seen = seen
        async def get(self, k):
            return "1" if (self.seen and k.startswith("msg_seen:")) else None
        async def set(self, k, v, nx=False, ex=None):
            return True

    monkeypatch.setattr(m, "_send_reply", fake_send)
    monkeypatch.setattr(m, "_COVER_DELAY", 0)
    route = {"name": "orchestrator", "client": object()}
    # 情况1：Ann 没接到（无留痕）→ Nova 出来代班说明
    async def fake_redis_down():
        return FakeRedis(seen=False)
    monkeypatch.setattr(m, "_get_dedup_redis", fake_redis_down)
    await m._cover_check(route, "oc_g", "om_m1", "concierge")
    assert len(said) == 1 and "Ann" in said[0] and "运维哨兵" in said[0]
    # 情况2：Ann 接到了（有留痕）→ 不打扰
    async def fake_redis_ok():
        return FakeRedis(seen=True)
    monkeypatch.setattr(m, "_get_dedup_redis", fake_redis_ok)
    await m._cover_check(route, "oc_g", "om_m2", "concierge")
    assert len(said) == 1  # 没有新增


def test_webhook_寒暄点名掉线同事_值班者挂代班哨(monkeypatch) -> None:
    monkeypatch.setenv("FF_GROUP_FREECHAT", "1")
    monkeypatch.setattr(colleague, "remember_group", _noop)
    scheduled = []

    async def fake_cover(route, chat_id, msg_id, target):
        scheduled.append(target)

    monkeypatch.setattr("poc_pharma.main._cover_check", fake_cover)
    # 本进程兜底路由=orchestrator=Ann 的值班代班者；「Ann 在吗」→ 应挂代班哨
    resp = client.post("/webhook", json=_group_event("om_c9", "Ann 在吗"))
    assert resp.json()["msg"] == "greeting not for this bot"
    assert scheduled == ["concierge"]


def test_项目进度对口归Nova() -> None:
    # 群里问项目进度 → Nova 出来办（项目工具），其他人沉默
    assert colleague.classify_domain("各项目进度怎么样了？") == "orchestrator"
    assert colleague.decide_group_responder("项目进度过一下？", None) == ("orchestrator", True)
    # 带其他域强词时不抢：客户跟进的项目问题仍归 Iris
    assert colleague.classify_domain("这个项目的客户跟进到哪了") == "client"
