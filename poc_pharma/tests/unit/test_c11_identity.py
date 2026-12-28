"""C11-1 客户身份跨渠道合并（shared/omni_link）。

锁住：
- 手机号 / 邮箱只用 HMAC 指纹（带企业号·实例密钥取不到就不出指纹、绝不退化成裸哈希）；原始号码 / 邮箱 / 外部编号不出现在
  任何交给业务视图的线索、表里、待确认列表里；
- 高把握自动连（记一条渠道身份断言·带实体号）、中把握进待确认（不记断言）、低把握不连；有凭据（verified）中把握也连；
  员工亲手连的（human）= 已确认（来源 human·不带污染标记）；
- 待确认只能在候选里认；不是 → 拒绝后同一实体不再提议；
- 业务视图地基不在 / 关着 / 总闸关 → 什么都不做（原流程一字不变）；
- 各渠道接线：对外 IM（WhatsApp 号码平台核实过）、邮件来信（自动信 / 自己发的不进）、短信、企业微信侧边栏、Ann 留资 / 认老客 / 预约
  （访客自己打出来的联系方式才算）、电商买家；
- 绝不调任何平台的通讯录接口（源码扫描）；三保险 DDL。
"""
from __future__ import annotations

import re
import sys
import types
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]


class FakeBV:
    def __init__(self) -> None:
        self.records: list[tuple[int, dict[str, Any]]] = []
        self.resolves: list[tuple[int, str, dict[str, Any]]] = []
        self.forgets: list[tuple[int, dict[str, Any]]] = []
        self.on = True
        self.answer: dict[str, Any] = {"entity_id": None, "confidence": 0.0, "candidates": []}

    def enabled(self, eid: int) -> bool:
        return self.on

    async def record_assertion(self, eid: int, **kw: Any) -> int:
        self.records.append((eid, kw))
        return len(self.records)

    async def resolve_entity(self, eid: int, kind: str, hints: dict[str, Any]) -> dict[str, Any]:
        self.resolves.append((eid, kind, dict(hints)))
        return dict(self.answer)

    async def forget(self, eid: int, *, entity_id: int | None = None, source_ref_prefix: str | None = None,
                     by: str = "") -> int:
        self.forgets.append((eid, {"entity_id": entity_id, "source_ref_prefix": source_ref_prefix, "by": by}))
        return 1


_TEST_KEY = __import__("cryptography.fernet", fromlist=["Fernet"]).Fernet.generate_key().decode()   # 每次跑现生成（不在源码里写钥匙形状的字面量）


def _fp(eid: int, kind: str, raw: str) -> str:
    from poc_pharma.shared import pii_fp
    return pii_fp.fingerprint(kind, raw, eid=eid) or ""


@pytest.fixture
def bv(monkeypatch: pytest.MonkeyPatch) -> FakeBV:
    from poc_pharma import shared
    from poc_pharma.shared import omni_link
    fake = FakeBV()
    mod = types.ModuleType("poc_pharma.shared.bizview")
    for name in ("enabled", "record_assertion", "resolve_entity", "forget"):
        setattr(mod, name, getattr(fake, name))
    monkeypatch.setitem(sys.modules, "poc_pharma.shared.bizview", mod)
    monkeypatch.setattr(shared, "bizview", mod, raising=False)
    monkeypatch.setenv("OMNI_CHANNEL", "1")
    monkeypatch.setenv("OMNI_STORE", "memory")
    monkeypatch.setattr(omni_link, "_MEM", omni_link._Mem())

    async def _no_redis() -> Any:
        raise RuntimeError("no redis in unit tests")
    # 指纹统一走 shared/pii_fp（加密钥匙派生）——测试给一把固定钥匙
    monkeypatch.setenv("CONVO_ENC_KEY", _TEST_KEY)
    monkeypatch.setattr(omni_link, "_redis", _no_redis)
    omni_link._MEM_ONCE.clear()
    return fake


def _all_values(obj: Any) -> str:
    return repr(obj)


# ════════════════ 指纹 ════════════════
def test_同一个号的各种写法_指纹相同_不同企业不同() -> None:
    from poc_pharma.shared import omni_link as m
    same = ["+60 12-345 6789", "012-345 6789", "60123456789", "(+60) 123456789", "0060 12 345 6789"]
    assert {m.norm_phone(x) for x in same} == {"123456789"}
    assert m.norm_phone("13812345678") == m.norm_phone("+86 138 1234 5678") == "13812345678"
    assert m.norm_phone("+65 9123 4567") == m.norm_phone("91234567") == "91234567"
    assert m.norm_phone("123") == "" and m.norm_phone("abc") == ""
    assert m.norm_email("  A.B@Example.COM ") == "a.b@example.com" and m.norm_email("not-mail") == ""
    assert m.split_contact("电话 +60 12-345 6789，邮箱 Tom@x.com") == ("123456789", "tom@x.com")
    assert m.split_contact("微信 abc_123") == ("", "")
    import os

    from poc_pharma.shared import pii_fp
    os.environ["CONVO_ENC_KEY"] = _TEST_KEY
    try:
        a = pii_fp.fingerprint("phone", "123456789", eid=1)
        b = pii_fp.fingerprint("phone", "123456789", eid=2)
        assert a and b and a != b and len(a) == 64       # 与 C1 同一套（64 位·按企业隔开）
        assert pii_fp.fingerprint("phone", "+60 12-345 6789", eid=1) == a
    finally:
        os.environ.pop("CONVO_ENC_KEY", None)
    assert pii_fp.fingerprint("phone", "123456789", eid=1) is None      # 没有加密钥匙 → 不出指纹（绝不退化成裸哈希）


async def test_线索只有约定的键_原始号码邮箱编号都不出现(bv: FakeBV) -> None:
    from poc_pharma.shared import omni_link as m
    h = await m.hints_for(7, channel="whatsapp", uid="whatsapp:abcd", phone="+60 12-345 6789",
                          email="tom@x.com", name="Tom")
    assert set(h) == {"channel", "channel_uid", "phone_fp", "email_fp", "name"}
    # 偶发红（全量撞上一次）：指纹是随机钥匙算出的 64 位十六进制，里面偶然会带出「6789」——先盖掉易变部分再查
    from poc_pharma.tests.unit._stable import stable
    s = stable(_all_values(h))
    for raw in ("123456789", "6789", "tom@x.com", "whatsapp:abcd"):
        assert raw not in s


async def test_取不到实例密钥_不出指纹_也不连(bv: FakeBV, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import omni_link as m

    monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
    h = await m.hints_for(7, channel="sms", uid="13812345678", phone="13812345678")
    assert h == {"channel": "sms"}
    assert await m.observe(7, channel="sms", uid="13812345678", phone="13812345678") is None
    assert bv.resolves == [] and bv.records == []


# ════════════════ 三档把握 ════════════════
async def test_高把握自动连_记渠道身份断言_带实体号_不带原始号码(bv: FakeBV) -> None:
    from poc_pharma.shared import omni_link as m
    bv.answer = {"entity_id": 42, "confidence": 0.95, "candidates": []}
    lk = await m.observe(7, channel="whatsapp", uid="whatsapp:1234567890abcdef", phone="60123456789", name="Ahmad")
    assert lk and lk["status"] == "auto" and lk["entity_id"] == 42
    (eid, kw), = bv.records
    assert eid == 7 and kw["field"] == "channel_identity" and kw["entity_kind"] == "customer"
    assert kw["entity_key"]["entity_id"] == 42 and kw["tainted"] is True and kw["source"] == "chat:whatsapp"
    assert "60123456789" not in _all_values(kw) and "123456789" not in _all_values(kw)
    # 第二次：已连上 → 不再问地基、不重复记
    lk2 = await m.observe(7, channel="whatsapp", uid="whatsapp:1234567890abcdef", phone="60123456789", name="Ahmad")
    assert lk2 and lk2["entity_id"] == 42 and len(bv.resolves) == 1 and len(bv.records) == 1
    row = (await m.store().list_rows(7, ("auto",), 10))[0]
    assert row["label_enc"] == "" and "123456789" not in _all_values(row)


async def test_中把握进待确认_不记断言_列表打码不出号码(bv: FakeBV) -> None:
    from poc_pharma.shared import omni_link as m
    bv.answer = {"entity_id": 5, "confidence": 0.7,
                 "candidates": [{"entity_id": 5, "confidence": 0.7, "label": "华康连锁"},
                                {"entity_id": 6, "confidence": 0.65, "name": "华康大药房"}]}
    lk = await m.observe(7, channel="telegram", uid="telegram:aaaabbbbccccdddd", name="王大明")
    assert lk and lk["status"] == "pending" and lk["entity_id"] is None
    assert bv.records == []
    items = await m.pending_view(7)
    assert len(items) == 1
    it = items[0]
    assert it["channel"] == "telegram" and it["label"] == "王•明" and [c["entity_id"] for c in it["candidates"]] == [5, 6]
    assert "aaaabbbb" not in _all_values(items) and "王大明" not in _all_values(items)
    # 同样的线索一天内再来 → 不再问地基
    await m.observe(7, channel="telegram", uid="telegram:aaaabbbbccccdddd", name="王大明")
    assert len(bv.resolves) == 1


async def test_低把握不连_有凭据中把握也连_员工亲手连的算已确认(bv: FakeBV) -> None:
    from poc_pharma.shared import omni_link as m
    bv.answer = {"entity_id": 9, "confidence": 0.3, "candidates": []}
    lk = await m.observe(7, channel="line", uid="line:x1", name="Lin")
    assert lk and lk["status"] == "unlinked" and bv.records == []
    bv.answer = {"entity_id": 9, "confidence": 0.7, "candidates": []}
    lk = await m.observe(7, channel="kefu_web", uid="pub:abc", phone="13812345678", strong="verified")
    assert lk and lk["status"] == "auto" and lk["entity_id"] == 9 and len(bv.records) == 1
    bv.answer = {"entity_id": 11, "confidence": 0.8, "candidates": []}
    lk = await m.observe(7, channel="wecom_external", uid="wmEXT", name="陈", strong="human",
                         extra_hints={"customer_id": "C001"}, by_uid=3)
    assert lk and lk["status"] == "confirmed" and lk["entity_id"] == 11
    kw = bv.records[-1][1]
    assert kw["source"] == "human" and kw["tainted"] is False and kw["by_uid"] == 3
    assert bv.resolves[-1][2]["customer_id"] == "C001"          # 额外线索只交给认实体那一步
    assert "customer_id" not in kw["entity_key"] and "wmEXT" not in _all_values(kw)


async def test_待确认只能在候选里认_不是之后同一实体不再提议(bv: FakeBV) -> None:
    from poc_pharma.shared import omni_link as m
    bv.answer = {"entity_id": 5, "confidence": 0.7, "candidates": [{"entity_id": 5, "confidence": 0.7}]}
    await m.observe(7, channel="zalo", uid="zalo:u1", name="Nguyen")
    lid = (await m.pending_view(7))[0]["id"]
    assert (await m.decide_link(7, lid, approve=True, entity_id=99, by_uid=1)) == {"ok": False, "error": "bad_entity"}
    assert (await m.decide_link(8, lid, approve=True, entity_id=5, by_uid=1))["ok"] is False   # 别家企业碰不到
    res = await m.decide_link(7, lid, approve=True, entity_id=5, by_uid=1)
    assert res == {"ok": True, "status": "confirmed"}
    kw = bv.records[-1][1]
    assert kw["source"] == "human" and kw["entity_key"]["entity_id"] == 5 and kw["entity_key"]["name"] == "Nguyen"
    assert (await m.decide_link(7, lid, approve=True, entity_id=5, by_uid=1))["ok"] is False   # 处理过了
    # 另一条：不是 → 拒绝；过了重认间隔再认出同一实体也不再提议
    bv.answer = {"entity_id": 6, "confidence": 0.7, "candidates": [{"entity_id": 6, "confidence": 0.7}]}
    await m.observe(7, channel="zalo", uid="zalo:u2", name="Tran")
    lid2 = (await m.pending_view(7))[0]["id"]
    assert (await m.decide_link(7, lid2, approve=False, entity_id=None, by_uid=1))["status"] == "rejected"
    lk = await m.observe(7, channel="zalo", uid="zalo:u2", name="Tran", strong="verified")
    assert lk and lk["status"] == "rejected" and await m.pending_view(7) == []


async def test_地基不在_关着_总闸关_什么都不做(bv: FakeBV, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import omni_link as m
    bv.answer = {"entity_id": 1, "confidence": 1.0}
    bv.on = False
    assert await m.observe(7, channel="sms", uid="13812345678", phone="13812345678") is None
    bv.on = True
    monkeypatch.setenv("OMNI_CHANNEL", "0")
    assert await m.observe(7, channel="sms", uid="13812345678", phone="13812345678") is None
    monkeypatch.setenv("OMNI_CHANNEL", "1")
    monkeypatch.setitem(sys.modules, "poc_pharma.shared.bizview", None)   # None＝导入直接报找不到（delitem 会把已合进来的真 bizview 重新导入）
    from poc_pharma import shared
    monkeypatch.delattr(shared, "bizview", raising=False)
    assert m.active(7) is False
    assert await m.observe(7, channel="sms", uid="13812345678", phone="13812345678") is None
    assert bv.resolves == [] and bv.records == [] and await m.store().list_rows(7, m.STATUSES, 10) == []


async def test_地基抛错_一律吞掉(bv: FakeBV) -> None:
    from poc_pharma.shared import omni_link as m

    async def _boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("bizview down")
    sys.modules["poc_pharma.shared.bizview"].resolve_entity = _boom  # type: ignore[attr-defined]
    sys.modules["poc_pharma.shared.bizview"].record_assertion = _boom  # type: ignore[attr-defined]
    lk = await m.observe(7, channel="sms", uid="13812345678", phone="13812345678")
    assert lk and lk["status"] == "unlinked"
    assert await m.record(7, field="x") is None


async def test_地基还不认新可选参数_去掉再记一次(bv: FakeBV) -> None:
    from poc_pharma.shared import omni_link as m
    seen: list[dict[str, Any]] = []

    async def _old(eid: int, *, source: str, source_ref: str, entity_kind: str, entity_key: dict[str, Any],
                   field: str, value: Any, as_of: float | None = None, evidence: dict[str, Any] | None = None,
                   confidence: float | None = None, tainted: bool = False, by_uid: int | None = None) -> int:
        seen.append({"field": field})
        return 3
    sys.modules["poc_pharma.shared.bizview"].record_assertion = _old  # type: ignore[attr-defined]
    rid = await m.record(7, source="lucia", source_ref="x", entity_kind="order", entity_key={"order_no": "1"},
                         field="status", value={}, currency="CNY")
    assert rid == 3 and seen == [{"field": "status"}]


# ════════════════ 各渠道接线 ════════════════
async def test_对外IM_WhatsApp号码按指纹认人_员工面不进(bv: FakeBV, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.channels import router
    from poc_pharma.channels.base import InboundMessage
    from poc_pharma.shared import omni_link as m

    async def _home() -> int:
        return 7
    monkeypatch.setattr(m, "home_eid", _home)
    bv.answer = {"entity_id": 42, "confidence": 0.75}
    sent: list[str] = []

    class _Ad:
        async def send_text(self, msg: Any, text: str) -> bool:
            sent.append(text)
            return True

        async def typing(self, msg: Any) -> None:
            return None

    async def _none(*a: Any, **k: Any) -> None:
        return None

    async def _mat(ad: Any, msg: Any, mode: str, cap_files: bool = False) -> tuple[str, list[str]]:
        return msg.text, []

    async def _pub(msg: Any, text: str) -> str:
        return "您好"

    async def _staff(msg: Any, text: str) -> str:
        return "好的"
    monkeypatch.setattr(router, "precheck", _none)
    monkeypatch.setattr(router, "materialize", _mat)
    monkeypatch.setattr(router, "public_reply", _pub)
    monkeypatch.setattr(router, "staff_reply", _staff)
    monkeypatch.setattr(router, "_ack_later", _none)
    msg = InboundMessage(channel="whatsapp", account="pn1", sender_id="60123456789", conversation_id="60123456789",
                         text="货什么时候到？", sender_name="Ahmad")
    await router._handle(_Ad(), msg, "public")
    await m.drain()
    assert sent == ["您好"]
    (eid, kind, hints), = bv.resolves
    assert eid == 7 and kind == "customer" and hints["channel"] == "whatsapp" and hints["phone_fp"]
    assert hints["phone_fp"] == _fp(7, "phone", "123456789")
    assert (await m.store().list_rows(7, ("auto",), 10))[0]["entity_id"] == 42     # 平台核实过的号码：中把握也连
    bv.resolves.clear()
    tg = InboundMessage(channel="telegram", account="b", sender_id="111", conversation_id="111", text="帮我查库存")
    await router._handle(_Ad(), tg, "staff")
    await m.drain()
    assert bv.resolves == []


async def test_邮件来信_认发件人_自动信和自己发的不进(bv: FakeBV, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.channels import email_api, email_box
    from poc_pharma.shared import omni_link as m
    monkeypatch.setenv("EMAIL_STORE", "memory")
    from poc_pharma.channels import email_store
    monkeypatch.setattr(email_store, "_MEM", email_store._Mem())

    async def _draft(*a: Any, **k: Any) -> bool:
        return True

    async def _rules(eid: int) -> dict[str, Any]:
        return {}
    monkeypatch.setattr(email_api, "draft_one", _draft)
    monkeypatch.setattr(email_api, "load_rules", _rules)
    bv.answer = {"entity_id": 3, "confidence": 0.95}
    mk = email_box.Mail
    auto = mk(uid=1, from_addr="noreply@shop.com", from_name="", subject="s", body="b", auto="bulk")
    await email_api.ingest(7, "me@co.com", 1, auto)
    me = mk(uid=2, from_addr="me@co.com", from_name="", subject="s", body="b")
    await email_api.ingest(7, "me@co.com", 1, me)
    await m.drain()
    assert bv.resolves == []
    real = mk(uid=3, from_addr="Buyer@Client.com", from_name="李经理", subject="验收", body="还没验收")
    assert await email_api.ingest(7, "me@co.com", 1, real) == "drafted"
    await m.drain()
    (_e, _k, hints), = bv.resolves
    assert hints["channel"] == "email" and hints["email_fp"] == _fp(7, "email", "buyer@client.com")
    assert "client.com" not in _all_values(bv.resolves) and "还没验收" not in _all_values(bv.records)


async def test_短信_发出与上行回复都按号码指纹认人(bv: FakeBV) -> None:
    from poc_pharma.channels import sms_api
    from poc_pharma.shared import omni_link as m
    bv.answer = {"entity_id": 8, "confidence": 0.95}
    sms_api._omni_sms(7, ["13812345678", "+86 139 0000 1111"], direction="out", template="发货通知", uid=1)
    await m.drain()
    fps = {h["phone_fp"] for _e, _k, h in bv.resolves}
    assert fps == {_fp(7, "phone", "13812345678"),
                   _fp(7, "phone", "13900001111")}
    assert "13812345678" not in _all_values(bv.resolves)


async def test_企业微信侧边栏亲手关联_已确认_记负责人_不调通讯录(bv: FakeBV) -> None:
    from poc_pharma.shared import omni_link as m
    from poc_pharma.wecom import sidebar
    bv.answer = {"entity_id": 21, "confidence": 0.99}
    sidebar._omni_link({"enterprise_id": 7, "user_id": 5}, "wmEXT001", "C001", "华康连锁")
    await m.drain()
    rows = await m.store().list_rows(7, ("confirmed",), 10)
    assert rows and rows[0]["entity_id"] == 21 and rows[0]["decided_by"] == 5
    assert await m.store().owners_of(7, 21) == {5}
    assert bv.records[-1][1]["source"] == "human"


async def test_Ann留资_访客自己打出来的号才算(bv: FakeBV, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import omni_link as m
    bv.answer = {"entity_id": 4, "confidence": 0.95}
    # 模型编的号（访客没说过）→ 不交号码指纹
    await m.observe_session(7, "pub:abcdefghijklmnopqrstuv.0123456789abcdef", contact="13812345678",
                            visitor_texts=["我想了解一下产品"])
    assert "phone_fp" not in bv.resolves[-1][2] and bv.resolves[-1][2]["channel"] == "kefu_web"
    await m.observe_session(7, "pub:zzzdefghijklmnopqrstuv.0123456789abcdef", contact="13812345678",
                            visitor_texts=["我的电话 138-1234-5678"])
    assert bv.resolves[-1][2]["phone_fp"] == _fp(7, "phone", "13812345678")
    assert m.channel_of_session("whatsapp:0123456789abcdef") == "whatsapp"
    assert m.channel_of_session("email:0123456789abcdef") == "email" and m.channel_of_session("dash:1:2:x") == ""


async def test_Ann三个工具接线_认老客核对上了算有凭据(bv: FakeBV, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.agents.concierge import agent as ann
    from poc_pharma.shared import omni_link as m
    calls: list[dict[str, Any]] = []

    async def _obs(eid: int, sid: str, **kw: Any) -> None:
        calls.append({"eid": eid, "sid": sid, **kw})

    async def _eid() -> int:
        return 7

    async def _hist(*a: Any, **k: Any) -> list[dict[str, Any]]:
        return [{"role": "user", "content": "我是华康的，电话 13812345678"}]
    monkeypatch.setattr(m, "observe_session", _obs)
    monkeypatch.setattr(ann, "_booking_eid", _eid)
    monkeypatch.setattr(ann.chat_memory, "get_history", _hist)
    ann._omni_contact("whatsapp:0123456789abcdef", "好的", "13812345678", name="华康", strong="verified")
    await m.drain()
    (c,) = calls
    assert c["eid"] == 7 and c["strong"] == "verified" and "13812345678" in c["visitor_texts"][1]
    src = Path(ann.__file__).read_text(encoding="utf-8")
    assert src.count("_omni_contact(session_id, message") == 3   # 留资 / 认老客核对上 / 预约成功 三处


async def test_电商买家_按平台加昵称或号码认人(bv: FakeBV) -> None:
    from poc_pharma.shared import ecom_orders
    from poc_pharma.shared import omni_link as m
    bv.answer = {"entity_id": 2, "confidence": 0.2}
    ecom_orders._omni_orders(7, "taobao", [{"order_no": "1", "buyer": "小王", "phone": "13812345678"},
                                           {"order_no": "2", "buyer": "", "phone": ""}, {"buyer": "x"}])
    await m.drain()
    assert len(bv.resolves) == 1 and bv.resolves[0][2]["channel"] == "ecom" and bv.resolves[0][2]["name"] == "小王"


# ════════════════ 接口 ════════════════
async def test_接口_地基没开照实说_认与不认(bv: FakeBV) -> None:
    from poc_pharma import omni_api
    from poc_pharma.shared import omni_link as m
    user = {"enterprise_id": 7, "user_id": 1, "role": "manager", "account": "m@x"}
    bv.on = False
    assert await omni_api.omni_pending(user) == {"enabled": False, "items": []}
    bv.on = True
    bv.answer = {"entity_id": 5, "confidence": 0.7, "candidates": [{"entity_id": 5, "confidence": 0.7}]}
    await m.observe(7, channel="messenger", uid="messenger:p1", name="Amy")
    r = await omni_api.omni_pending(user)
    assert r["enabled"] is True and len(r["items"]) == 1
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as ei:
        await omni_api.omni_decide(r["items"][0]["id"], omni_api.OmniLinkDecideBody(approve=True, entity_id=77), user)
    assert ei.value.status_code == 409
    ok = await omni_api.omni_decide(r["items"][0]["id"], omni_api.OmniLinkDecideBody(approve=True, entity_id=5), user)
    assert ok == {"ok": True, "status": "confirmed"}
    paths = {getattr(x, "path", "") for x in omni_api.router.routes}
    assert {"/api/dashboard/omni/identity/pending", "/api/dashboard/omni/identity/{lid}/decide"} <= paths


def test_接口报错文案三语齐全() -> None:
    from poc_pharma import omni_api
    en = (ROOT / "frontend/src/i18n_en.ts").read_text(encoding="utf-8")
    ms = (ROOT / "frontend/src/i18n_ms.ts").read_text(encoding="utf-8")
    for v in omni_api.MSG.values():
        assert f'"{v}":' in en and f'"{v}":' in ms, v


def test_接口只给老板和经理() -> None:
    import inspect

    from poc_pharma import omni_api
    src = inspect.getsource(omni_api)
    assert "_biz_viewer" in src and "current_user" not in src


# ════════════════ 结构锁 ════════════════
def test_绝不调任何平台的通讯录接口() -> None:
    rx = re.compile(r"contact/v3|externalcontact|/user/get|contact\.v3|getCurExternalContact\(|batchget|"
                    r"topapi/v2/user|/contacts?/list", re.I)
    for f in ("poc_pharma/shared/omni_link.py", "poc_pharma/omni_api.py"):
        assert not rx.search((ROOT / f).read_text(encoding="utf-8")), f


def test_三保险_同一份DDL_迁移0061() -> None:
    from poc_pharma.db import migrate
    from poc_pharma.shared import omni_link as m
    mig = (ROOT / "poc_pharma/db/migrations/0063_omni_identity.sql").read_text(encoding="utf-8")
    schema = (ROOT / "poc_pharma/db/schema.sql").read_text(encoding="utf-8")
    body = m.DDL.strip()
    assert body in mig and body in schema
    assert "0063_omni_identity.sql" not in migrate.CENTRAL_ONLY_FILES and not mig.startswith("-- @central-only")
    src = Path(m.__file__).read_text(encoding="utf-8")
    assert "ddl_guard.run(conn, DDL" in src


def test_明文不出现型号厂商名() -> None:
    for f in ("poc_pharma/shared/omni_link.py", "poc_pharma/omni_api.py"):
        s = (ROOT / f).read_text(encoding="utf-8")
        assert not re.search(r"(?i)claude|anthropic|openai|haiku|sonnet|opus|token(?!_hex)", s), f


async def test_同一渠道身份的线索越攒越全_后来不带电话也不丢(bv: FakeBV) -> None:
    from poc_pharma.shared import omni_link as m
    bv.answer = {"entity_id": 5, "confidence": 0.7, "candidates": [{"entity_id": 5, "confidence": 0.7}]}
    sid = "pub:abcdefghijklmnopqrstuv.0123456789abcdef"
    await m.observe(7, channel="kefu_web", uid=sid, phone="13812345678", name="王总")
    lk = await m.observe(7, channel="kefu_web", uid=sid)            # 之后几轮只有会话号
    assert lk and lk["hints"]["phone_fp"] == _fp(7, "phone", "13812345678")
    assert bv.resolves[-1][2]["phone_fp"]                              # 交给地基的线索带着以前的电话指纹
    row = (await m.store().list_rows(7, ("pending",), 10))[0]
    assert row["hints"]["phone_fp"] and m._unseal(row["label_enc"]) == "王总"   # 称呼也没被清掉
