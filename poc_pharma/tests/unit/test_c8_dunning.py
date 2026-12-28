# ruff: noqa: N802
"""C8-3 应收催收：账龄分档与优先级（确定性）· AI 按客户语言起草（编数 / 许承诺 → 模板）· 别的系统说已付就不催 ·发出去走对
外发送单（确认令牌 → 价格红线 → 风控审批·内容核对码 → 邮箱）· 自动发送 出厂开（保险见 test_d3_dunning_auto）。"""
from __future__ import annotations

import inspect
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from poc_pharma.shared import biz_store
from poc_pharma.shared import insights_core as core
from poc_pharma.shared import insights_dunning as dn

TODAY = date(2026, 11, 16)
BOSS = {"user_id": 1, "enterprise_id": 7, "role": "boss", "name": "王总"}


def _ar(customer: str, amount: str | None, days_ago: int, due_days_ago: int | None = None, hidden: bool = False) -> dict[str, Any]:
    return {"customer": customer, "ref": f"F{days_ago}", "amount": None if amount is None else Decimal(amount),
            "issued": TODAY - timedelta(days=days_ago),
            "due": None if due_days_ago is None else TODAY - timedelta(days=due_days_ago), "source": "erp", "hidden": hidden}


# ══════════ 账龄 ══════════
def test_账龄分档_有到期日按逾期天数_优先级确定性() -> None:
    ars = [_ar("甲", "1000", 120), _ar("甲", "200", 10),                 # 甲：有 90+ → 高
           _ar("乙", "5000", 100, due_days_ago=70), _ar("丙", "100", 75),   # 乙：逾期 70 天、金额在前四分之一 → 高；丙：61-90 金额小 → 中
           _ar("丁", "300", 40), _ar("戊", "50", 5, due_days_ago=-10),      # 丁 31-60 → 中；戊没到期 → 低
           _ar("己", None, 100, hidden=True), _ar("庚", "-5", 10)]          # 己金额被藏：照算天数不进合计；负数不算
    res = core.aging(ars, TODAY)
    b = {x["bucket"]: x for x in res["buckets"]}
    assert b["90+"]["count"] == 2 and b["90+"]["amount"] == "1000.00"
    assert b["61-90"]["amount"] == "5100.00" and b["0-30"]["count"] == 2
    pr = {c["customer"]: c["priority"] for c in res["customers"]}
    assert pr == {"甲": "high", "乙": "high", "己": "high", "丙": "mid", "丁": "mid", "戊": "low"}
    ji = next(c for c in res["customers"] if c["customer"] == "己")
    assert ji["total"] is None and ji["hidden"] is True
    assert [c["customer"] for c in res["customers"]][:3] == ["甲", "己", "乙"]          # 高里按最久天数排


# ══════════ 起草 ══════════
ROW = {"key": "甲", "customer": "甲贸易", "total": "1200.00", "hidden": False, "max_days": 120, "bucket": "90+", "count": 2,
       "priority": "high", "refs": [{"ref": "F120", "days": 120, "amount": "1000.00"}, {"ref": "F10", "days": 10, "amount": "200.00"}]}


def test_模板_三语_金额被藏就不写金额() -> None:
    f = dn.facts_of(ROW, "某某公司")
    s, b = dn.template_text("zh", f)
    assert s == "关于未结款项的提醒（甲贸易）" and "合计 1200.00" in b and "120 天" in b and b.endswith("某某公司")
    s, b = dn.template_text("en", f)
    assert s.startswith("Payment reminder") and "totalling 1200.00" in b
    s, b = dn.template_text("ms", dn.facts_of({**ROW, "hidden": True, "total": None}, "X"))
    assert "berjumlah" not in b and "1200" not in b
    assert dn.guess_lang("甲贸易") == "zh" and dn.guess_lang("ABC Trading") == "en"


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Any:
    biz_store.use_memory()
    st: dict[str, Any] = {"ai": None, "paid": "", "rx_ok": True, "ready": True, "sent": [], "tickets": [], "approved": None,
                          "send_ok": True}
    from poc_pharma.shared import insights, insights_data

    async def _snap(eid: Any, *, today: Any = None) -> dict[str, Any]:
        return {"aging": {"customers": [ROW]}}
    monkeypatch.setattr(insights, "snapshot", _snap)

    async def _name(eid: Any) -> str:
        return "某某公司"
    monkeypatch.setattr(insights_data, "enterprise_name", _name)

    async def _paid(eid: Any, customer: str, refs: list[str]) -> str:
        return st["paid"]
    monkeypatch.setattr(insights_data, "bizview_paid", _paid)
    from poc_pharma.shared import biz_llm, compute_guard

    async def _structure(eid: Any, system: str, material: str, *, purpose: str, **kw: Any) -> Any:
        st["purpose"] = purpose
        return st["ai"]
    monkeypatch.setattr(biz_llm, "structure", _structure)

    async def _ok(text: str, *, context: Any = ()) -> bool:
        return bool(st["rx_ok"])
    monkeypatch.setattr(compute_guard, "outbound_ok", _ok)
    monkeypatch.setattr(dn, "channel_ready", lambda: bool(st["ready"]))
    from poc_pharma.channels import email_box

    async def _send(msg: Any) -> tuple[bool, str]:
        st["sent"].append(msg)
        return (True, "") if st["send_ok"] else (False, "network")
    monkeypatch.setattr(email_box, "send", _send)
    monkeypatch.setattr(email_box, "mailbox", lambda: "ar@ourco.com")
    from poc_pharma.shared import approval_gate

    async def _consume(cid: str, task: str) -> Any:
        return st["approved"] if st["approved"] and st["approved"]["task"] == task else None

    async def _submit(cid: str, agent: str, task: str, reason: str, payload: Any = None, requester_uid: Any = None) -> int:
        st["tickets"].append((cid, agent, task, payload))
        return 88
    monkeypatch.setattr(approval_gate, "consume_approved", _consume)
    monkeypatch.setattr(approval_gate, "submit", _submit)
    monkeypatch.delenv("FF_DUNNING_AUTO_SEND", raising=False)
    yield st
    biz_store.use_postgres()


async def test_AI按客户语言起草_好稿就用(env: Any) -> None:
    env["ai"] = {"subject": "关于未结款项的提醒", "body": "甲贸易您好，贵司有 2 笔款项合计 1200.00 尚未结清，最早一笔已 120 天。\n某某公司"}
    d = await dn.draft(7, BOSS, "甲")
    assert d["written_by"] == "ai" and d["lang"] == "zh" and d["status"] == "draft" and env["purpose"] == "dunning"


@pytest.mark.parametrize("body", ["贵司欠款 1200.00，如本周付款可给 5% 折扣。", "欠款共 99999 元，请付款。",
                                  "Please pay 1200.00; we can waive the late fee."])
async def test_AI编数或许承诺_换模板(env: Any, body: str) -> None:
    env["ai"] = {"subject": "提醒", "body": body}
    d = await dn.draft(7, BOSS, "甲")
    assert d["written_by"] == "template" and "折扣" not in d["text"] and "99999" not in d["text"]


async def test_别的系统说已付_不起草(env: Any) -> None:
    env["paid"] = "paid"
    with pytest.raises(dn.DunningError) as ei:
        await dn.draft(7, BOSS, "甲")
    assert ei.value.status == 409 and "先核对" in ei.value.message
    assert await biz_store.store().list(dn.KIND, 7) == []


async def test_没有这位客户的应收_404(env: Any) -> None:
    with pytest.raises(dn.DunningError) as ei:
        await dn.draft(7, BOSS, "不存在")
    assert ei.value.status == 404


# ══════════ 发送 ══════════
async def _drafted(env: Any) -> dict[str, Any]:
    return await dn.draft(7, BOSS, "甲", use_ai=False)


async def test_确认卡令牌_只对这一版有效_过期作废(env: Any) -> None:
    d = await _drafted(env)
    p = await dn.preview(7, BOSS, d["id"], "boss@client.com")
    assert p["channel_ready"] and not p["rx_blocked"] and p["risk"]["hit"] is False
    tok = p["token"]
    assert dn.check_token(tok, d["id"], 1, "boss@client.com", p["subject"], p["body"])
    assert not dn.check_token(tok, d["id"], 2, "boss@client.com", p["subject"], p["body"])        # 换人
    assert not dn.check_token(tok, d["id"], 1, "x@client.com", p["subject"], p["body"])           # 换收件人
    assert not dn.check_token(tok, d["id"], 1, "boss@client.com", p["subject"], p["body"] + "!")  # 改一个字
    ts = int(tok.split(".")[0])
    assert not dn.check_token(tok, d["id"], 1, "boss@client.com", p["subject"], p["body"], now=ts + 601)
    with pytest.raises(dn.DunningError):
        await dn.preview(7, BOSS, d["id"], "a@b.com\r\nBcc: x@y.com")


async def test_发出_走邮箱_不是回复_只发一次_记账(env: Any) -> None:
    d = await _drafted(env)
    p = await dn.preview(7, BOSS, d["id"], "boss@client.com")
    with pytest.raises(dn.DunningError):
        await dn.send(7, BOSS, d["id"], "boss@client.com", "1.bad")
    r = await dn.send(7, BOSS, d["id"], "boss@client.com", p["token"])
    assert r["status"] == "sent" and len(env["sent"]) == 1
    msg = env["sent"][0]
    assert msg["To"] == "boss@client.com" and not str(msg["Subject"]).startswith("Re:") and msg["Auto-Submitted"] == "no"
    doc = await dn.get(7, d["id"])
    assert doc["status"] == "sent" and doc["data"]["sent_to"] == "bo•••@client.com"
    with pytest.raises(dn.DunningError):
        await dn.send(7, BOSS, d["id"], "boss@client.com", p["token"])          # 再点一次：不再发
    assert len(env["sent"]) == 1


async def test_邮箱没接入_价格红线不过_都不发(env: Any) -> None:
    d = await _drafted(env)
    p = await dn.preview(7, BOSS, d["id"], "boss@client.com")
    env["ready"] = False
    with pytest.raises(dn.DunningError) as ei:
        await dn.send(7, BOSS, d["id"], "boss@client.com", p["token"])
    assert "自己发" in ei.value.message
    env["ready"], env["rx_ok"] = True, False
    with pytest.raises(dn.DunningError) as ei:
        await dn.send(7, BOSS, d["id"], "boss@client.com", p["token"])
    assert "受管制" in ei.value.message and env["sent"] == []


async def test_风控命中_落对外发送审批单_带内容核对码_批了再发(env: Any) -> None:
    d = await _drafted(env)
    await dn.edit(7, BOSS, d["id"], "提醒", "甲贸易您好，上次说的特批返点我们下月一起结算，请先付清欠款。")
    p = await dn.preview(7, BOSS, d["id"], "boss@client.com")
    assert p["risk"]["hit"] is True
    r = await dn.send(7, BOSS, d["id"], "boss@client.com", p["token"])
    assert r["status"] == "approval" and r["ticket"] == 88 and env["sent"] == []
    cid, agent, task, payload = env["tickets"][0]
    assert cid == f"outbound:dunning:{d['id']}" and agent == "outbound" and "内容核对码「" in task
    assert payload == {"kind": "dunning", "item": str(d["id"])} and "bo•••@client.com" in task
    env["approved"] = {"ticket_id": 88, "task": task}
    p = await dn.preview(7, BOSS, d["id"], "boss@client.com")
    assert (await dn.send(7, BOSS, d["id"], "boss@client.com", p["token"]))["status"] == "sent"


async def test_发送失败_稿子还在可重发_自己发后标记(env: Any) -> None:
    d = await _drafted(env)
    env["send_ok"] = False
    p = await dn.preview(7, BOSS, d["id"], "boss@client.com")
    assert (await dn.send(7, BOSS, d["id"], "boss@client.com", p["token"]))["status"] == "failed"
    assert (await dn.get(7, d["id"]))["status"] == "failed"
    m = await dn.mark_sent(7, BOSS, d["id"])
    assert m["status"] == "manual_sent" and m["sent_by"] == "王总"
    with pytest.raises(dn.DunningError):
        await dn.discard(7, d["id"])


async def test_审批回执_催收指回经营提醒_邮件短信逐字不变(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import outbound_approval, secretary_outbox
    got: list[str] = []

    async def _n(text: str, *a: Any, **k: Any) -> bool:
        got.append(text)
        return True
    monkeypatch.setattr(secretary_outbox, "notify_secretary", _n)
    await outbound_approval.on_decided({"payload": {"kind": "dunning"}, "requester_uid": 1, "ticket_id": 5}, approved=True, by="x")
    await outbound_approval.on_decided({"payload": {"kind": "email"}, "requester_uid": 1, "ticket_id": 6}, approved=True, by="x")
    await outbound_approval.on_decided({"payload": {"kind": "sms"}, "requester_uid": 1, "ticket_id": 7}, approved=True, by="x")
    assert "催收邮件（审批单 #5）已获批准，请回到「经营提醒」找到这一封" in got[0]
    assert got[1] == "你提交的对外邮件（审批单 #6）已获批准，请回到「渠道与数据」找到这一封，再点一次「发送」；内容如有改动需要重新审批。"
    assert got[2] == "你提交的对外短信（审批单 #7）已获批准，请回到「渠道与数据」找到这一条，再点一次「发送」；内容如有改动需要重新审批。"


# ══════════ 自动发送（出厂开·保险全套的测试在 test_d3_dunning_auto.py）══════════
async def test_自动发送_关着不发不记邮箱_开了只发记过邮箱的_照样过闸(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import field_crypto, insights
    monkeypatch.setattr(field_crypto, "encryption_on", lambda: True)
    monkeypatch.setattr(field_crypto, "encrypt", lambda s: "enc:" + s[::-1])
    monkeypatch.setattr(field_crypto, "decrypt", lambda s: s[4:][::-1])
    monkeypatch.setenv("FF_DUNNING_AUTO_SEND", "0")                        # 老板关掉了
    assert (await dn.auto_round(7, {"aging": {"customers": [ROW]}})) == {"skipped": "off"}
    d = await _drafted(env)
    p = await dn.preview(7, BOSS, d["id"], "boss@client.com")
    await dn.send(7, BOSS, d["id"], "boss@client.com", p["token"])
    assert await biz_store.store().list(dn.CONTACT_KIND, 7) == []          # 关着自动发送：不记收件邮箱（有钥匙也不记）
    monkeypatch.setenv("FF_DUNNING_AUTO_SEND", "1")
    assert await dn.remember_contact(7, "甲", "boss@client.com") is True
    raw = (await biz_store.store().list(dn.CONTACT_KIND, 7))[0]["data"]["to"]
    assert "boss@client.com" not in raw

    async def _boss(eid: Any) -> dict[str, Any]:
        return {"user_id": 1, "name": "王总", "account": "w"}
    monkeypatch.setattr(dn, "_boss", _boss)

    async def _notify(eid: Any, text: str) -> int:
        env.setdefault("notes", []).append(text)
        return 1
    monkeypatch.setattr(insights, "notify", _notify)

    async def _pts(eid: Any) -> bool:
        return False
    monkeypatch.setattr(insights, "_points_ok", _pts)

    async def _gate(eid: Any, cands: Any, cap: int) -> None:               # 首封提醒窗口已过（窗口本身在 D3 的测试里锁）
        return None
    monkeypatch.setattr(dn, "_first_notice_gate", _gate)

    async def _brk(eid: Any) -> tuple[bool, str]:
        return True, ""
    monkeypatch.setattr(dn, "_breaker_ok", _brk)

    async def _wl(*a: Any, **k: Any) -> None:
        return None
    monkeypatch.setattr(dn, "_worklog", _wl)
    insights._LOCAL.clear()
    fresh = {"source": "imported", "as_of": dn._now().isoformat()}        # 应收数据是新鲜的（旧数据不发在 F3 的测试里锁）
    r = await dn.auto_round(7, {"aging": {"customers": [ROW]}, "ar": fresh})
    assert r == {"sent": 0, "held": 0}                                     # 14 天内催过：不再自动发
    for doc in await biz_store.store().list(dn.KIND, 7):
        await biz_store.store().update(dn.KIND, 7, doc["id"], {"data": {**doc["data"], "sent_at": "2026-01-01", "at": "2026-01-01"}})
    env["sent"].clear()
    r = await dn.auto_round(7, {"aging": {"customers": [ROW]}, "ar": fresh})
    assert r == {"sent": 1, "held": 0} and env["sent"][0]["Auto-Submitted"] == "auto-generated"
    assert "自动发送" in env["notes"][0]


def test_起草接口_先过积分闸再钉计费_权限老板经理() -> None:
    from poc_pharma import insights_api
    src = inspect.getsource(insights_api.insights_dunning_draft)
    assert src.index("await _points_gate(user)") < src.index("_set_billing_ctx(user)") < src.index("dn.draft(")
    assert "_biz_viewer" in src
    send = inspect.getsource(dn.send)
    assert send.index("check_token") < send.index("outbound_ok") < send.index("outbound_approval.gate") < send.index("email_box.send")
