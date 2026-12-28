"""C11-2 渠道往来进时间线（shared/omni_link.interaction）。

锁住：
- 每条往来 = record_assertion(field="interaction", tainted=True)·来源 chat:<渠道>·出处 omni:chat:<年月日>:…（保留期按天删）；
- 摘要是确定性拼的（谁 / 哪个渠道 / 什么类型 / 约多少字 / 话题标签 / 结果），**原文一个字不进**；
- 同一人同一渠道 30 分钟只记一条；新话题 / 要找真人 / 强制（发出去的信、留了联系方式）另记；
- 接线：对外 IM（结果按回复认：AI 已答 / 找真人 / 判广告 / 暂时答不了）、邮件来信与回信、短信发出与上行退订、
  网页客服（只有留过联系方式的访客才记·匿名访客不进时间线）、Ann 留资与预约、企业微信侧边栏贴进来的客户原话（记负责人）。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from poc_pharma.tests.unit._stable import stable
from poc_pharma.tests.unit.test_c11_identity import FakeBV, bv  # noqa: F401 - 同一套地基替身

ROOT = Path(__file__).resolve().parents[3]
SAID = "我们上周收到的那批货还没验收，质量有问题，别家便宜多了"


def _interactions(fake: FakeBV) -> list[dict[str, Any]]:
    return [kw for _e, kw in fake.records if kw.get("field") == "interaction"]


def test_摘要确定性拼_不含原文_话题三语都认() -> None:
    from poc_pharma.shared import omni_link as m
    assert set(m.topics_of(SAID)) == {"acceptance", "complaint", "competitor", "price_objection"}
    assert m.topics_of("When will it be delivered? too expensive") == ["delivery", "price_objection"]
    assert "payment" in m.topics_of("Saya sudah bayar invois semalam")
    line = m.summary_line(channel="whatsapp", direction="in", kinds=["text", "image"], chars=23, outcome="ai_replied",
                          topics=["delivery"])
    assert line == "客户在WhatsApp发来文字、图片（约 23 字·话题：交期）·AI 客服已答复"
    out = m.summary_line(channel="sms", direction="out", kinds=["sms"], outcome="sent", who="公司", note="模板：发货通知")
    assert out == "公司通过短信发出短信（模板：发货通知）·已发出"


async def test_记一条往来_带出处日期_原文不进_连上的带实体号(bv: FakeBV) -> None:  # noqa: F811
    from poc_pharma.shared import omni_link as m
    bv.answer = {"entity_id": 42, "confidence": 0.95}
    rid = await m.interaction(7, channel="telegram", uid="telegram:aaaa", text=SAID, chars=len(SAID),
                              outcome="ai_replied", as_of=1763251200.0)
    assert rid is not None
    (kw,) = _interactions(bv)
    assert kw["tainted"] is True and kw["source"] == "chat:telegram" and kw["entity_kind"] == "customer"
    assert kw["source_ref"].startswith("omni:chat:" + m._day(1763251200.0) + ":telegram:")
    assert kw["entity_key"]["entity_id"] == 42 and kw["as_of"] == 1763251200.0
    v = kw["value"]
    assert v["direction"] == "in" and v["outcome"] == "ai_replied" and "acceptance" in v["topics"]
    assert SAID not in repr(kw) and "质量有问题" not in repr(kw) and "别家" not in repr(kw)


async def test_同一人30分钟只记一条_新话题与找真人另记(bv: FakeBV) -> None:  # noqa: F811
    from poc_pharma.shared import omni_link as m
    bv.answer = {"entity_id": None, "confidence": 0.1}
    await m.interaction(7, channel="line", uid="line:u", text="你好", outcome="ai_replied")
    await m.interaction(7, channel="line", uid="line:u", text="在吗", outcome="ai_replied")
    assert len(_interactions(bv)) == 1
    await m.interaction(7, channel="line", uid="line:u", text="什么时候发货", outcome="ai_replied")
    assert len(_interactions(bv)) == 2                       # 新话题（交期）
    await m.interaction(7, channel="line", uid="line:u", text="什么时候发货啊", outcome="ai_replied")
    assert len(_interactions(bv)) == 2
    await m.interaction(7, channel="line", uid="line:u", text="转人工", outcome="handoff")
    assert len(_interactions(bv)) == 3
    kw = _interactions(bv)[-1]
    assert "entity_id" not in kw["entity_key"] and kw["entity_key"]["channel_uid"]   # 没连上：只挂渠道身份
    await m.interaction(7, channel="line", uid="line:other", text="你好", outcome="ai_replied")
    assert len(_interactions(bv)) == 4


async def test_对外IM_结果按回复认_找真人_判广告(bv: FakeBV, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from poc_pharma.channels import router
    from poc_pharma.channels.base import InboundMessage, MediaItem
    from poc_pharma.shared import omni_link as m

    async def _home() -> int:
        return 7
    monkeypatch.setattr(m, "home_eid", _home)
    bv.answer = {"entity_id": None, "confidence": 0.0}
    msg = InboundMessage(channel="instagram", account="ig", sender_id="9001", conversation_id="9001", text=SAID,
                         media=[MediaItem(kind="image")])
    router._omni_public(msg, SAID, "好的")
    await m.drain()
    kw = _interactions(bv)[-1]
    assert kw["value"]["outcome"] == "ai_replied" and kw["value"]["kinds"] == ["text", "image"]
    body = stable(repr([(k["entity_key"], k["value"], k["evidence"]) for _e, k in bv.records]))
    assert SAID not in repr(bv.records) and "9001" not in body
    msg2 = InboundMessage(channel="instagram", account="ig", sender_id="9002", conversation_id="9002", text="人工")
    router._omni_public(msg2, "人工", router._handoff_text("zh"))
    msg3 = InboundMessage(channel="instagram", account="ig", sender_id="9003", conversation_id="9003", text="buy followers")
    router._omni_public(msg3, "buy followers", router.T["gate"]["en"])
    await m.drain()
    outs = [kw["value"]["outcome"] for kw in _interactions(bv)]
    assert outs[-2:] == ["handoff", "gated"]


async def test_邮件_来信与回信各记一条_回信署经办人(bv: FakeBV, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from poc_pharma.channels import email_api, email_box, email_store
    from poc_pharma.shared import omni_link as m
    monkeypatch.setenv("EMAIL_STORE", "memory")
    monkeypatch.setattr(email_store, "_MEM", email_store._Mem())

    async def _draft(*a: Any, **k: Any) -> bool:
        return True

    async def _rules(eid: int) -> dict[str, Any]:
        return {}
    monkeypatch.setattr(email_api, "draft_one", _draft)
    monkeypatch.setattr(email_api, "load_rules", _rules)
    bv.answer = {"entity_id": 3, "confidence": 0.95}
    mail = email_box.Mail(uid=9, from_addr="buyer@client.com", from_name="李经理", subject="付款", body=SAID)
    await email_api.ingest(7, "me@co.com", 1, mail)
    email_api._omni_sent(7, "me@co.com", "buyer@client.com", "您好，已安排同事核实。", 5)
    await m.drain()
    ins = _interactions(bv)
    assert [k["value"]["direction"] for k in ins] == ["in", "out"]
    assert ins[0]["value"]["outcome"] == "drafted" and ins[1]["value"]["outcome"] == "sent" and ins[1]["by_uid"] == 5
    assert ins[0]["entity_key"]["channel_uid"] == ins[1]["entity_key"]["channel_uid"]   # 同一封往来挂同一个身份
    assert SAID not in repr(bv.records) and "已安排同事核实" not in repr(bv.records)
    src = Path(email_api.__file__).read_text(encoding="utf-8")
    i = src.index('_log("email_sent"')
    assert "_omni_sent(" in src[i:i + 200]                     # 只在真发出去之后记


async def test_短信_发出带模板名_上行认退订(bv: FakeBV) -> None:  # noqa: F811
    from poc_pharma.channels import sms_api
    from poc_pharma.shared import omni_link as m
    bv.answer = {"entity_id": None, "confidence": 0.0}
    sms_api._omni_sms(7, ["13812345678"], direction="out", template="发货通知", uid=2)
    sms_api._omni_sms(7, ["13812345678", "13900001111"], direction="in", texts=["TD", "什么时候到货"])
    await m.drain()
    ins = _interactions(bv)
    assert ins[0]["value"]["direction"] == "out" and "模板：发货通知" in ins[0]["value"]["summary"]
    assert {k["value"]["outcome"] for k in ins[1:]} == {"unsubscribe", ""}
    assert "什么时候到货" not in repr(bv.records) and "13812345678" not in repr(bv.records)


async def test_网页客服_匿名访客不进_留过联系方式之后才记(bv: FakeBV, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from poc_pharma.agents.concierge import service
    from poc_pharma.shared import omni_link as m

    async def _eid() -> int:
        return 7
    monkeypatch.setattr(m, "request_eid", _eid)
    m._KNOWN.clear()
    sid = "pub:abcdefghijklmnopqrstuv.0123456789abcdef"
    bv.answer = {"entity_id": None, "confidence": 0.0}
    service._omni_web(sid, SAID, "ai_replied")
    await m.drain()
    assert _interactions(bv) == []
    await m.observe_session(7, sid, contact="13812345678", visitor_texts=["电话13812345678"])
    service._omni_web(sid, SAID, "ai_replied")
    await m.drain()
    (kw,) = _interactions(bv)
    assert kw["value"]["channel"] == "kefu_web" and SAID not in repr(kw)
    src = Path(service.__file__).read_text(encoding="utf-8")
    assert src.count("_omni_web(sid, req.message") == 2        # 找真人 / 正常答复两个出口


async def test_Ann留资_往来记一条留了联系方式(bv: FakeBV, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from poc_pharma.agents.concierge import agent as ann
    from poc_pharma.shared import omni_link as m

    async def _eid() -> int:
        return 7

    async def _hist(*a: Any, **k: Any) -> list[dict[str, Any]]:
        return []
    monkeypatch.setattr(ann, "_booking_eid", _eid)
    monkeypatch.setattr(ann.chat_memory, "get_history", _hist)
    bv.answer = {"entity_id": None, "confidence": 0.0}
    ann._omni_contact("whatsapp:0123456789abcdef", "我的电话 13812345678", "13812345678", outcome="left_contact")
    await m.drain()
    (kw,) = _interactions(bv)
    assert kw["value"]["outcome"] == "left_contact" and kw["entity_key"]["phone_fp"]
    assert "13812345678" not in repr(kw)


async def test_侧边栏贴进来的客户原话_按客户编号记_记负责人(bv: FakeBV) -> None:  # noqa: F811
    from poc_pharma.shared import omni_link as m
    from poc_pharma.wecom import sidebar
    bv.answer = {"entity_id": 31, "confidence": 0.99}
    sidebar._omni_said({"enterprise_id": 7, "user_id": 4}, "C009", SAID, "assisted")
    sidebar._omni_said({"enterprise_id": 7, "user_id": 4}, "", SAID, "assisted")     # 没关联客户档案 → 不记
    await m.drain()
    (kw,) = _interactions(bv)
    assert kw["entity_key"] == {"customer_id": "C009"} and kw["value"]["channel"] == "wecom_external"
    assert SAID not in repr(kw) and await m.store().owners_of(7, 31) == {4}


async def test_关着什么都不记(bv: FakeBV, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    from poc_pharma.shared import omni_link as m
    bv.on = False
    assert await m.interaction(7, channel="sms", uid="13812345678", phone="13812345678", text="hi") is None
    assert await m.customer_interaction(7, customer_id="C1", channel="wecom_external", text="hi") is None
    monkeypatch.setenv("OMNI_CHANNEL", "0")
    m.interaction_nowait(7, channel="sms", uid="1")
    assert not m._BG and bv.records == []
