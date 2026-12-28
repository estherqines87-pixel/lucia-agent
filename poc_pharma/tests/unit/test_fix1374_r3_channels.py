# ruff: noqa: N802 - 测试名用中文写清楚锁的是什么（与同类测试文件同口径）
"""每一条都对着审计原文的触发场景写：修复前红、修复后绿。
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

import pytest

from poc_pharma.channels import sms_api
from poc_pharma.shared import approval_gate, outbound_approval, sms
from poc_pharma.tests.unit.test_b6_sms import BOSS, MGR
from poc_pharma.tests.unit.test_b6_sms import env as env  # noqa: PLC0414 - 夹具按名字注入
from poc_pharma.tests.unit.test_b6_sms import s as s  # noqa: PLC0414 - 夹具按名字注入
from poc_pharma.tests.unit.test_b6_wecom_sidebar import sb as sb  # noqa: PLC0414 - 夹具按名字注入
from poc_pharma.wecom import sidebar


# ───────────────── 对外发送单：风控 / 建单 / 核销都按全文 ─────────────────
class _ApprConn:
    """consume_approved 用到的两句：取 7 天内已批准的单 / 核销成 CONSUMED。"""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
        assert "status='APPROVED'" in sql
        return [r for r in self.rows if r["chat_id"] == a[0] and r["status"] == "APPROVED"]

    async def fetchrow(self, sql: str, *a: Any) -> dict[str, Any] | None:
        assert sql.startswith("UPDATE approval_requests SET status='CONSUMED'")
        for r in self.rows:
            if r["ticket_id"] == a[0] and r["status"] == "APPROVED":
                r["status"] = "CONSUMED"
                return dict(r)
        return None


@pytest.fixture()
def appr(monkeypatch: pytest.MonkeyPatch) -> Any:
    """真 consume_approved（审批门打开）+ 内存审批单；submit 记下建单内容。"""
    monkeypatch.setenv("APPROVAL_GATE", "1")
    rows: list[dict[str, Any]] = []
    conn = _ApprConn(rows)

    @asynccontextmanager
    async def gc() -> Any:
        yield conn

    async def no_grace(chat_id: str) -> int:
        return 0

    async def noop() -> None:
        return None
    monkeypatch.setattr(approval_gate, "get_connection", gc)
    monkeypatch.setattr(approval_gate, "_grace_ticket", no_grace)
    monkeypatch.setattr(approval_gate, "_ensure_schema", noop)
    submitted: list[tuple[str, str]] = []

    async def submit(chat_id: str, agent: str, task: str, reason: str, payload: Any = None,
                     requester_uid: Any = None, measure: Any = None) -> int:
        submitted.append((chat_id, task))
        rows.append({"ticket_id": 100 + len(rows), "chat_id": chat_id, "task_text": task[:2000], "status": "PENDING"})
        return 100 + len(rows) - 1
    monkeypatch.setattr(approval_gate, "submit", submit)

    class Ctx:
        pass
    c = Ctx()
    c.rows, c.submitted = rows, submitted  # type: ignore[attr-defined]

    def approve_all() -> None:
        for r in rows:
            if r["status"] == "PENDING":
                r["status"] = "APPROVED"
    c.approve_all = approve_all  # type: ignore[attr-defined]
    return c


async def test_a5r1_风控看全文_2000字之后的返点也要审批(appr: Any) -> None:
    text = "尊敬的客户，" + "这是关于合作细节的说明。" * 200 + "另外这单给您返点 5 个点。"
    assert len(text) > 2000 and "返点" not in text[:2000]
    g = await outbound_approval.gate("email", 1, text, uid=2)
    assert g["ok"] is False and g.get("ticket")                                    # 原来截 2000 字 → 直接放行
    assert appr.submitted and outbound_approval.fingerprint(text) in appr.submitted[0][1]


async def test_a5r1_批了A_改后半段发B_不放行(appr: Any) -> None:
    head = "这单给您返点 5 个点。" + "合作条款说明。" * 300
    a, b = head + "结尾 A 版。", head + "结尾 B 版：另外再返 20 个点。"
    assert a[:2000] == b[:2000]
    g = await outbound_approval.gate("email", 7, a, uid=2)
    assert g.get("ticket")
    appr.approve_all()
    g2 = await outbound_approval.gate("email", 7, b, uid=2)                         # 改了后半段：要重新审批
    assert g2["ok"] is False and g2.get("ticket")
    assert any(r["status"] == "APPROVED" for r in appr.rows)                        # 的那张没被 B 用掉
    g3 = await outbound_approval.gate("email", 7, a, uid=2)                         # 原样的 A：放行一次
    assert g3 == {"ok": True, "approved": 100}


async def test_a5r1_符号改动不落进相似句容差(appr: Any) -> None:
    """对外发出去的内容要逐字一致：「√」改成「×」意思全反，相似句容差（≥0.9·只看汉字增删）原来当同一句放行。"""
    a = "这单给您返点：第一项√按季度结算，第二项√包邮，第三项√账期六十天，以上请查收确认"
    b = "这单给您返点：第一项×按季度结算，第二项√包邮，第三项√账期六十天，以上请查收确认"
    assert approval_gate._same_sentence(a, b) is True                               # 容差本身照旧（红区一行没改）
    g = await outbound_approval.gate("email", 9, a, uid=2)
    assert g.get("ticket")
    appr.approve_all()
    assert (await outbound_approval.gate("email", 9, b, uid=2)).get("ticket")       # 原来：核销 A 的单放行 B
    assert approval_gate._same_sentence(outbound_approval.approval_text(a), outbound_approval.approval_text(b)) is False


def test_a5r1_审批单文字不超过上限_开头带核对码与说明() -> None:
    t = outbound_approval.approval_text("返点" + "字" * 5000, "短信·模板「新品上架」·共 3 个号码")
    assert len(t) <= outbound_approval.TASK_MAX
    assert t.startswith("〔对外发送·内容核对码「") and "共 3 个号码" in t.split("\n", 1)[0]
    assert "没有显示" in t
    assert outbound_approval.approval_text("短文本") == outbound_approval.approval_text("短文本")


def test_a5r1_确认卡风控也看全文() -> None:
    import inspect

    from poc_pharma.channels import email_api
    src = inspect.getsource(email_api.email_preview)
    assert "risk_check(f\"{subject}\\n{body}\")" in src and "[:2000]" not in src
    assert "[:2000]" not in inspect.getsource(outbound_approval.gate)


# ───────────────── 短信： 宽名单拒发 / 令牌·限额·审批文字 / 新旧指纹 ─────────────────


def _names_fn(v: set[str] | None) -> Any:
    async def f() -> set[str] | None:
        return v
    return f


async def _try_send(body: dict[str, Any], user: dict[str, Any] = MGR) -> tuple[dict[str, Any], Any]:
    from fastapi import HTTPException
    p = await sms_api.sms_preview(sms_api.SmsBody(**body), user)
    try:
        return p, await sms_api.sms_send(sms_api.SmsSendBody(**body, token=p["token"]), user)
    except HTTPException as exc:
        return p, exc.detail


@pytest.mark.parametrize("names,params,blocked", [
    (None, {"name": "王先生", "order": "A1"}, True),                       # 名单读不到：一律拒发（原来放行）
    ({"安眠宁片"}, {"name": "安眠宁片", "order": "128/盒"}, True),           # 没货币符号的价格：rx_scrub 认不出
    ({"处方药", "安眠宁片"}, {"name": "处方药", "order": "99元"}, True),      # 品类名 + 数字
    ({"安眠宁片"}, {"name": "安眠宁片", "order": "已发货"}, False),           # 有受管制名但没有任何数字：照发
    ({"安眠宁片"}, {"name": "王先生", "order": "A1234"}, False),             # 没有受管制名：数字照发
])
async def test_a1r4_短信宽名单拒发(s: Any, names: Any, params: dict[str, str], blocked: bool) -> None:
    from poc_pharma.shared import compute_guard
    s.mp.setattr(compute_guard, "restricted_names", _names_fn(names))
    p, r = await _try_send({"template_code": "SMS_100001", "phones": ["13800001234"], "params": params})
    sent = [c for c in s.net.calls if "dysmsapi" in c[1]]
    if blocked:
        assert p["rx_blocked"] and r == sms_api.MSG["rx_blocked"] and not sent
    else:
        assert not p["rx_blocked"] and r["status"] == "done" and len(sent) == 1


async def test_a5y3_令牌用完作废_限额进缓存库_审批文字带号码数(s: Any) -> None:
    body = {"template_code": "SMS_100001", "phones": ["13800001234", "13900002222"], "params": {"name": "王", "order": "B1"}}
    p, r = await _try_send(body)
    assert r["status"] == "done" and r["sent"] == 2
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as e:                                       # 原来 10 分钟内同令牌可重发整批
        await sms_api.sms_send(sms_api.SmsSendBody(**body, token=p["token"]), MGR)
    assert e.value.detail == sms_api.MSG["token_bad"]
    assert len([c for c in s.net.calls if "dysmsapi" in c[1]]) == 2
    s.use({"SMS_PER_PHONE_DAY": "1"})
    sms._daily.clear()                                                            # 进程内计数清零（相当于重启）
    _p, r2 = await _try_send(body)
    assert r2["sent"] == 0 and r2["skipped_cap"] == 2                             # 缓存库里记着：今天已发过
    held = {"template_code": "SMS_100001", "phones": ["13800001234", "13900002222", "13700003333"],
            "params": {"name": "王总", "order": "返点5个点"}}
    _p, r3 = await _try_send(held)
    assert r3["status"] == "approval"
    task = s.rec["submit"][-1][0][2]
    assert "共 3 个号码" in task.split("\n", 1)[0] and "发货通知" in task.split("\n", 1)[0]


async def test_a4y7_没钥匙时退订的号码_补配钥匙后照样跳过(s: Any) -> None:
    from poc_pharma.shared import field_crypto
    s.mp.setattr(field_crypto, "subkey", lambda purpose: None)
    await sms_api.sms_optout(sms_api.OptoutBody(phone="13900002222"), BOSS)        # 没钥匙：旧算法指纹入名单
    s.mp.setattr(field_crypto, "subkey", lambda purpose: b"k" * 32)                # 补配钥匙：当前算法变了
    import hashlib
    assert sms.phone_hash("13900002222") != hashlib.sha256(b"sms:13900002222").hexdigest()
    body = {"template_code": "SMS_200002", "phones": ["13800001234", "13900002222"], "params": {"item": "维C片"}}
    p, r = await _try_send(body, BOSS)
    assert p["optout_skipped"] == 1 and r["sent"] == 1 and r["skipped_optout"] == 1   # 原来按新指纹比 → 照发
    await sms_api.sms_optout(sms_api.OptoutBody(phone="13900002222", action="remove"), BOSS)
    assert not s.conn.rows                                                        # 移出名单：新旧指纹一起删


# ───────────────── 企业微信侧边栏： 锁定 / 停用闸 · 只出建议 · 换令牌限速 ─────────────────


def _set_locked(mp: pytest.MonkeyPatch, locked: bool) -> None:
    from poc_pharma.shared import lockdown

    async def is_locked(eid: Any) -> bool:
        return locked
    mp.setattr(lockdown, "is_locked", is_locked)


async def test_a2r2_紧急锁定_员工侧边栏423_老板照常(sb: Any) -> None:
    from fastapi import HTTPException

    from poc_pharma.shared import instance_gate
    sb.mp.setattr(instance_gate, "is_active", lambda: True)
    _set_locked(sb.mp, True)
    sb.replies["auth/getuserinfo"] = {"errcode": 0, "userid": "LiWei"}
    with pytest.raises(HTTPException) as e:                                       # 原来锁定期照样换令牌
        await sidebar.sidebar_session(sidebar.SessionBody(code="CODE1234"))
    assert e.value.status_code == 423 and e.value.detail == sidebar.MSG["locked"]
    with pytest.raises(HTTPException) as e:
        await sidebar.sidebar_user(sidebar.make_token(5, "LiWei"))               # 已发的令牌也当场作废
    assert e.value.status_code == 423
    boss = await sidebar.sidebar_user(sidebar.make_token(6, "WangZong"))
    assert boss["user_id"] == 6


async def test_a2r2_实例停用_侧边栏402(sb: Any) -> None:
    from fastapi import HTTPException

    from poc_pharma.shared import instance_gate
    _set_locked(sb.mp, False)
    sb.mp.setattr(instance_gate, "is_active", lambda: False)
    sb.replies["auth/getuserinfo"] = {"errcode": 0, "userid": "WangZong"}
    for call in (sidebar.sidebar_session(sidebar.SessionBody(code="CODE1234")),
                 sidebar.sidebar_user(sidebar.make_token(6, "WangZong"))):
        with pytest.raises(HTTPException) as e:
            await call
        assert e.value.status_code == 402 and e.value.headers == {"X-QK-402": "suspend"}


async def test_a2y9_换令牌按IP限速(sb: Any) -> None:
    from fastapi import HTTPException
    from starlette.requests import Request

    from poc_pharma.channels import base
    from poc_pharma.shared import instance_gate
    from poc_pharma.tests.unit._b6_fakes import FakeRedisH
    sb.mp.setitem(base._redis_box, "r", FakeRedisH())
    sb.mp.setattr(instance_gate, "is_active", lambda: True)
    _set_locked(sb.mp, False)
    sb.mp.setenv("WECOM_SIDEBAR_SESSION_PER_MIN", "3")
    sb.replies["auth/getuserinfo"] = {"errcode": 0, "userid": "LiWei"}

    def req(ip: str) -> Request:
        return Request({"type": "http", "headers": [(b"cf-connecting-ip", ip.encode())], "client": ("10.0.0.1", 1)})
    for _ in range(3):
        assert (await sidebar.sidebar_session(sidebar.SessionBody(code="CODE1234"), req("203.0.113.9")))["token"]
    with pytest.raises(HTTPException) as e:
        await sidebar.sidebar_session(sidebar.SessionBody(code="CODE1234"), req("203.0.113.9"))
    assert e.value.status_code == 429
    n_calls = len([c for c in sb.calls if c[0] == "auth/getuserinfo"])
    assert n_calls == 3                                                           # 超限的那次没去耗企业微信配额
    assert (await sidebar.sidebar_session(sidebar.SessionBody(code="CODE1234"), req("198.51.100.7")))["token"]


async def test_a5y1_推荐回复只出建议_客户原话切得出去_不进记忆(sb: Any) -> None:
    from poc_pharma.channels import router as chrouter
    from poc_pharma.shared import auto_memory, colleague_habits, points, rbac
    from poc_pharma.shared.route_guard import own_words
    sb.mp.setattr(rbac, "can_use", lambda tool: True)
    sb.mp.setattr(points, "is_projection_client", lambda: True)
    seen: list[tuple[str, str, dict[str, Any]]] = []

    async def nova(text: str, operator: str, web_uid: str, chat_id: str, **kw: Any) -> str:
        seen.append((text, chat_id, kw))
        return "1. 好的\n2. 收到\n3. 我确认一下"
    sb.mp.setattr(chrouter, "ask_nova", nova)
    q = "你们这款货多少钱一箱，下周能到吗"
    await sidebar.sidebar_suggest(sidebar.SuggestBody(question=q), sb.users[5])
    text, chat, kw = seen[0]
    assert kw == {"plan_only": True}
    assert q in text and q not in own_words(text)                                  # 客户原话不当销售本人说的话
    assert auto_memory.is_machine_authored(chat) and colleague_habits.machine_session(chat)
    await sidebar.sidebar_suggest(sidebar.SuggestBody(question=q), sb.users[5])
    assert seen[1][1] != chat                                                     # 每次一个新会话：不带上一位客户的话


async def test_a5y1_客户原话碰风控词_不问AI_不建审批单(sb: Any) -> None:
    from poc_pharma.channels import router as chrouter
    from poc_pharma.shared import approval_gate, points, rbac
    sb.mp.setattr(rbac, "can_use", lambda tool: True)
    sb.mp.setattr(points, "is_projection_client", lambda: True)
    called: list[str] = []

    async def nova(*a: Any, **kw: Any) -> str:
        called.append("nova")
        return "已提交审批单 #12"

    async def submit(*a: Any, **kw: Any) -> int:
        called.append("submit")
        return 12
    sb.mp.setattr(chrouter, "ask_nova", nova)
    sb.mp.setattr(approval_gate, "submit", submit)
    r = await sidebar.sidebar_suggest(sidebar.SuggestBody(question="能不能给我们返点 5 个点？"), sb.users[5])
    assert not called and r["held"] is True                                       # 原来：以销售名义建单 + 侧边栏 503
    assert r["suggestions"] == [{"text": sidebar.HOLD_REPLY["zh"], "needs_approval": False}]
    r2 = await sidebar.sidebar_suggest(sidebar.SuggestBody(question="Can you give us a rebate (返点)?"), sb.users[5])
    assert r2["held"] and not called


# ───────────────── 邮件起草只出文字 / 预约来源按会话前缀 ─────────────────
EMAIL_SID = "email:0123456789abcdef"


def _text_resp(text: str) -> Any:
    from unittest.mock import MagicMock
    b = MagicMock()
    b.type, b.text = "text", text
    r = MagicMock()
    r.stop_reason, r.content, r.usage = "end_turn", [b], None
    return r


async def test_a5y2_邮件起草_不给预约留资工具_调了也不办(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    from poc_pharma.agents.concierge import agent as ca
    from poc_pharma.agents.concierge import lead_bridge
    from poc_pharma.shared import booking

    async def all_tools() -> list[dict[str, Any]]:
        return ca.CONCIERGE_TOOLS + ca.CONCIERGE_BOOKING_TOOLS
    monkeypatch.setattr(ca, "external_tools", all_tools)
    client = AsyncMock()
    client.messages.create = AsyncMock(return_value=_text_resp("您好，收到来信。"))
    agent = ca.PharmaConciergeAgent(client)
    await agent._ask_once("【来信正文】想约下周二上门", EMAIL_SID)
    names = {t["name"] for t in client.messages.create.call_args.kwargs["tools"]}
    assert "book_appointment" not in names and "leave_contact" not in names       # 原来起草也拿到完整对外工具
    assert {"query_product", "search_knowledge_base", "list_booking_slots"} <= names
    await agent._ask_once("你好", "pub:x")
    assert {t["name"] for t in client.messages.create.call_args.kwargs["tools"]} >= {"book_appointment", "leave_contact"}
    called: list[str] = []

    async def book(*a: Any, **kw: Any) -> dict[str, Any]:
        called.append("book")
        return {"ok": True}

    async def lead(*a: Any, **kw: Any) -> bool:
        called.append("lead")
        return True

    async def enabled(eid: Any) -> bool:
        return True
    monkeypatch.setattr(booking, "book", book)
    monkeypatch.setattr(booking, "public_enabled", enabled)
    monkeypatch.setattr(lead_bridge, "record_external_lead", lead)
    for name in ("book_appointment", "leave_contact"):
        out = await agent._run_external_tool_inner(name, {"contact": "13812345678", "time": "2026-11-20 15:00",
                                                          "kind": "visit"}, EMAIL_SID, "x")
        assert out["ok"] is False
    assert not called


async def test_a5y2_邮件起草_来信里的电话不自动记线索(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    from poc_pharma.agents.concierge import agent as ca
    from poc_pharma.shared import go_live
    reported: list[str] = []

    async def report(category: str, message: str, session_id: Any, **kw: Any) -> None:
        reported.append(category)

    async def online(sid: Any) -> bool:
        return True
    monkeypatch.setattr(ca, "report_inside", report)
    monkeypatch.setattr(go_live, "online_for_session", online)
    client = AsyncMock()
    client.messages.create = AsyncMock(return_value=_text_resp("好的"))
    agent = ca.PharmaConciergeAgent(client)
    await agent.ask("【来信正文】请回电 13812345678", session_id=EMAIL_SID)
    assert "contact" not in reported
    await agent.ask("请回电 13812345678", session_id="pub:y")
    assert "contact" in reported                                                   # 网页客服照旧记


async def test_a9y7_预约来源按会话前缀(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import AsyncMock

    from poc_pharma.agents.concierge import agent as ca
    from poc_pharma.shared import booking
    seen: list[str] = []

    async def book(*a: Any, **kw: Any) -> dict[str, Any]:
        seen.append(kw.get("source"))
        return {"ok": True}

    async def enabled(eid: Any) -> bool:
        return True
    monkeypatch.setattr(booking, "book", book)
    monkeypatch.setattr(booking, "public_enabled", enabled)
    agent = ca.PharmaConciergeAgent(AsyncMock())
    args = {"kind": "visit", "time": "2026-11-20 15:00", "contact": "13812345678"}
    for sid in ("whatsapp:0123456789abcdef", "line:0123456789abcdef", "pub:abc"):
        await agent._run_external_tool_inner("book_appointment", args, sid, "x")
    assert seen == ["channel", "channel", "web"]                                  # 原来一律记 web
    assert ca._booking_source(EMAIL_SID) == "email"


# ───────────────── 渠道试运行：默认关 / 断开再连判老渠道 / 对外模式通道都管 / 多租户 409 / 状态带 trial / 开始也再验身 ─────────────────
@pytest.fixture()
def trial(monkeypatch: pytest.MonkeyPatch) -> Any:
    from poc_pharma.channels import base
    from poc_pharma.shared import channel_trial as ct
    from poc_pharma.tests.unit.test_b4_channel_trial import FakeRedis
    fr = FakeRedis()

    async def _r() -> Any:
        return fr
    monkeypatch.setattr(ct, "_r", _r)
    snap: dict[str, Any] = {"last_ok": None}

    async def _snap(ch: str) -> dict[str, Any]:
        return {"last_ok": snap["last_ok"], "counts": {}, "last_err": None}
    monkeypatch.setattr(base, "health_snapshot", _snap)
    for k in ("CHANNEL_TRIAL_ON_CONNECT", "DINGTALK_MODE", "LINE_MODE"):
        monkeypatch.delenv(k, raising=False)

    class Ctx:
        pass
    c = Ctx()
    c.r, c.snap, c.mp = fr, snap, monkeypatch  # type: ignore[attr-defined]
    return c


async def test_a8_试运行默认关_接通即接待(trial: Any) -> None:
    from poc_pharma.shared import channel_trial as ct
    assert ct.on_connect_default() is False
    await ct.on_connected("whatsapp", by="boss")                                  # 原来默认开 → 真客户没人回
    assert (await ct.state("whatsapp"))["on"] is False


async def test_a7y2_断开再连_当老渠道(trial: Any) -> None:
    from poc_pharma.channels import connect, creds, router
    from poc_pharma.shared import channel_trial as ct
    trial.mp.setenv("CHANNEL_TRIAL_ON_CONNECT", "1")

    async def _none(eid: int, ch: str) -> None:
        return None

    class _Ad:
        def configured(self) -> bool:
            return False
    trial.mp.setattr(creds, "load", _none)
    trial.mp.setattr(router, "adapter", lambda ch: _Ad())
    assert await connect._was_live(1, "telegram") is False                         # 真·第一次接
    await ct.mark_served("telegram")                                               # 断开时留下「接待过」
    assert await connect._was_live(1, "telegram") is True                          # 原来：删了凭证 = 新渠道
    import time
    trial.snap["last_ok"] = time.time() - 3 * 86400                                # 或近 30 天收发成功过
    assert await connect._was_live(1, "messenger") is True
    trial.snap["last_ok"] = time.time() - 60 * 86400
    assert await connect._was_live(1, "messenger") is False
    await ct.start("instagram")
    await ct.mark_served("instagram")                                              # 试运行中断开：不留标记（再连照旧在试运行）
    assert "chan:trial:served:instagram" not in getattr(trial.r, "kv", {})
    import inspect

    from poc_pharma.channels import connect_creds
    for fn in (connect.connect_disconnect, connect_creds.creds_disconnect):
        src = inspect.getsource(fn)
        assert src.index("channel_trial.mark_served(") < src.index("creds.delete(")


async def test_a5y5_对外模式通道都管_粘贴接入也走试运行(trial: Any) -> None:
    from poc_pharma.channels import connect, connect_creds, creds
    from poc_pharma.shared import channel_trial as ct
    chs = ct.channels()
    assert {"whatsapp", "messenger", "instagram", "telegram", "line", "zalo"} <= set(chs)
    assert "dingtalk" not in chs and "slack" not in chs                            # 团队工作区（对内）默认不管
    trial.mp.setenv("DINGTALK_MODE", "public")
    assert "dingtalk" in ct.channels()
    trial.mp.setenv("CHANNEL_TRIAL_ON_CONNECT", "1")

    class _Mod:
        @staticmethod
        async def check_credentials(values: dict[str, str]) -> tuple[bool, int, dict[str, Any]]:
            return True, 200, {}

    async def _eid(user: dict[str, Any]) -> int:
        return 4

    async def _false(eid: int, ch: str) -> bool:
        return False

    async def _noop(*a: Any, **kw: Any) -> None:
        return None

    async def _pub(eid: int) -> dict[str, Any]:
        return {}
    trial.mp.setattr(connect_creds, "_unavailable", lambda key: ("", False))
    trial.mp.setattr(connect_creds, "_eid", _eid)
    trial.mp.setattr(connect_creds, "_module", lambda key: _Mod())
    trial.mp.setattr(connect, "_was_live", _false)
    trial.mp.setattr(creds, "save", _noop)
    trial.mp.setattr(creds, "refresh_overlay", _noop)
    trial.mp.setattr(creds, "load_all_public", _pub)
    body = connect_creds.CredsBody(values={"LINE_CHANNEL_ACCESS_TOKEN": "t" * 30, "LINE_CHANNEL_SECRET": "a" * 32})
    r = await connect_creds.creds_connect("line", body, {"account": "boss", "user_id": 1})
    assert r["status"] == "done" and r["trial"] == {"on": True}                   # 原来 LINE 一保存即对真客户开放
    assert (await ct.state("line"))["on"] is True

    class _M:
        channel, conversation_id, sender_id, text = "line", "U1", "U1", "你好"

    class _A:
        async def send_text(self, m: Any, t: str) -> bool:
            return True
    assert await ct.intercept(_A(), _M()) is True


async def test_a2y4_试运行接口_多企业共享部署409_企业号对不上403(trial: Any) -> None:
    from fastapi import HTTPException

    from poc_pharma import channel_trial_api as api
    from poc_pharma.shared import tenant
    trial.mp.setattr(tenant, "is_multi_tenant_sync", lambda: True)
    calls = (api.channel_trial_view({"role": "boss", "enterprise_id": 3}),
             api.channel_trial_set(api.TrialSetBody(channel="telegram", on=True), {"role": "boss", "enterprise_id": 3}),
             api.channel_trial_code(api.TrialCodeBody(channel="telegram"), {"role": "boss", "enterprise_id": 3}),
             api.channel_trial_go_live(api.TrialCodeBody(channel="telegram"), {"role": "boss", "enterprise_id": 3}))
    for c in calls:
        with pytest.raises(HTTPException) as e:                                   # 原来中央托管老板能改中央渠道试运行
            await c
        assert e.value.status_code == 409
    trial.mp.setattr(tenant, "is_multi_tenant_sync", lambda: False)

    async def own() -> int:
        return 4
    trial.mp.setattr(tenant, "own_eid", own)
    with pytest.raises(HTTPException) as e:
        await api.channel_trial_set(api.TrialSetBody(channel="telegram", on=True), {"role": "boss", "enterprise_id": 9})
    assert e.value.status_code == 403
    r = await api.channel_trial_set(api.TrialSetBody(channel="telegram", on=True), {"role": "boss", "enterprise_id": 4})
    assert r["on"] is True


def test_a8y2_开始试运行也要再验身() -> None:
    from poc_pharma import channel_trial_api as api
    from poc_pharma.dashboard_api import _boss_only_stepup
    deps = {r.path + ":" + ",".join(sorted(r.methods)): r.dependant.dependencies[-1].call  # type: ignore[attr-defined]
            for r in api.router.routes if r.dependant.dependencies}  # type: ignore[attr-defined]
    assert deps["/api/dashboard/channel-trial:POST"] is _boss_only_stepup          # 原来 _boss_only
    assert deps["/api/dashboard/channel-trial/go-live:POST"] is _boss_only_stepup


async def test_a7y2_通道状态带试运行(trial: Any) -> None:
    from poc_pharma.channels import api as chapi
    from poc_pharma.shared import channel_trial as ct
    await ct.start("telegram")
    st = await chapi.channel_status("telegram", {})
    assert st["trial"] == {"on": True}
    assert (await chapi.channel_status("dingtalk", {}))["trial"] == {"on": False}


# ───────────────── Teams 租户号必填 / Slack 认发消息的人所属工作区 ─────────────────
def test_a2y9_teams_没配租户号或活动不带租户号_不接(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.channels import connect_creds, teams
    from poc_pharma.tests.unit.test_b6_im_more import _act
    monkeypatch.setenv("TEAMS_APP_ID", "11111111-2222-3333-4444-555555555555")
    monkeypatch.setenv("TEAMS_APP_PASSWORD", "teams-secret-value")
    monkeypatch.delenv("TEAMS_TENANT_ID", raising=False)
    assert teams.configured() is False and "TEAMS_TENANT_ID" in teams.missing()    # 原来选填：不填谁家租户都接
    assert teams.parse(_act(tenant="ANY-OTHER")) == []
    monkeypatch.setenv("TEAMS_TENANT_ID", "TEN1")
    assert len(teams.parse(_act(tenant="TEN1"))) == 1
    assert teams.parse(_act(tenant="")) == []                                      # 活动没带租户号：不接
    assert teams.parse(_act(tenant="TEN2")) == []
    _clean, bad = connect_creds.validate("teams", {"TEAMS_APP_ID": "11111111-2222-3333-4444-555555555555",
                                                   "TEAMS_APP_PASSWORD": "teams-secret-value"})
    assert bad == ["TEAMS_TENANT_ID"]                                              # 粘贴接入也必填


def test_a2y9_slack_外部组织的人发的不接(monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    from poc_pharma.channels import slack
    from poc_pharma.tests.unit.test_b6_im_more import _slack_ev
    monkeypatch.setenv("SLACK_BOT_TOKEN", "xoxb-" + "1" * 30)
    monkeypatch.setenv("SLACK_SIGNING_SECRET", "b" * 32)
    monkeypatch.delenv("SLACK_TEAM_ID", raising=False)
    monkeypatch.setitem(slack._me, "tried", time.time())
    monkeypatch.setitem(slack._me, "team_id", "")
    assert len(slack.parse(_slack_ev())) == 1                                      # 本工作区的人照常
    assert slack.parse(_slack_ev(user_team="TEXT")) == []                          # 原来只比外层 team_id
    assert slack.parse(_slack_ev(source_team="TEXT")) == []
    assert len(slack.parse(_slack_ev(user_team="T1"))) == 1
    monkeypatch.setenv("SLACK_TEAM_ID", "T1")
    assert slack.parse(_slack_ev("app_mention", "channel", "<@UBOT> hi", user_team="TEXT")) == []
    monkeypatch.delenv("SLACK_TEAM_ID")
    monkeypatch.setitem(slack._me, "team_id", "T9")                                # 没配环境变量：用 auth.test 取到的
    assert slack.parse(_slack_ev()) == []


# ───────────────── 电商订单 / 收款对账换宽名单 + 配上被藏订单的流水金额不显示 ─────────────────
async def test_a1y9_电商订单_名单读不到从严_品类名与编号也认(monkeypatch: pytest.MonkeyPatch) -> None:
    from decimal import Decimal

    from poc_pharma.shared import compute_guard, ecom_orders, kb_tool

    async def empty() -> set[str]:
        return set()                                                               # 旧名单读不到时就是空集
    monkeypatch.setattr(kb_tool, "_rx_product_names", empty)
    monkeypatch.setattr(compute_guard, "restricted_names", _names_fn(None))
    names = await ecom_orders.rx_names()
    row = {"id": 1, "platform": "taobao", "order_no": "A1", "status": "paid", "amount": Decimal("99.00"),
           "items": [{"name": "维C泡腾片", "qty": 1}]}
    assert names is None and ecom_orders.view(row, names)["amount"] is None        # 原来空集 → 金额照显示
    monkeypatch.setattr(compute_guard, "restricted_names", _names_fn({"处方药", "RX-001"}))
    names = await ecom_orders.rx_names()
    assert ecom_orders.view({**row, "items": [{"name": "处方药 某某片", "qty": 1}]}, names)["amount"] is None
    assert ecom_orders.view({**row, "items": [{"name": "RX-001 套装", "qty": 1}]}, names)["amount"] is None
    assert ecom_orders.view(row, names)["amount"] == "99.00"


async def test_a1y9_对账_配上被藏订单的流水金额不显示(monkeypatch: pytest.MonkeyPatch) -> None:
    from decimal import Decimal

    from poc_pharma.channels import recon_api
    from poc_pharma.shared import compute_guard, recon
    rows = [{"id": 1, "amount": Decimal("99.00"), "order_ref": "ecom:taobao:1", "status": "matched", "candidates": []},
            {"id": 2, "amount": Decimal("99.00"), "order_ref": "", "status": "ambiguous",
             "candidates": ["ecom:taobao:1", "orders:SO-9"]},
            {"id": 3, "amount": Decimal("50.00"), "order_ref": "ecom:taobao:1", "status": "partial", "candidates": []},
            {"id": 4, "amount": Decimal("12.00"), "order_ref": "orders:SO-1", "status": "matched", "candidates": []}]

    async def eid() -> int:
        return 5

    async def txns(e: int, status: str = "") -> list[dict[str, Any]]:
        return [dict(r) for r in rows]
    asked: list[list[str]] = []

    async def items(e: int, refs: list[str]) -> list[dict[str, Any]]:
        asked.append(refs)
        return [{"ref": "ecom:taobao:1", "items": [{"name": "安眠宁片"}]}]
    monkeypatch.setattr(recon_api, "_eid", eid)
    monkeypatch.setattr(recon, "list_txns", txns)
    monkeypatch.setattr(recon, "ecom_items_for", items)
    monkeypatch.setattr(compute_guard, "restricted_names", _names_fn({"安眠宁片"}))
    out = {x["id"]: x for x in (await recon_api.recon_list("", {"role": "boss"}))["items"]}
    assert "ecom:taobao:1" in asked[0]                                             # 候选里的订单也拿去判
    assert out[1]["amount"] is None and out[1]["amount_hidden"]                    # 原来流水金额 = 被藏订单金额照显示
    assert out[2]["amount"] is None and out[3]["amount"] is None
    assert out[4]["amount"] == "12.00"
    monkeypatch.setattr(compute_guard, "restricted_names", _names_fn(None))        # 名单读不到：电商订单一律从严
    out = {x["id"]: x for x in (await recon_api.recon_list("", {"role": "boss"}))["items"]}
    assert out[1]["amount"] is None and out[4]["amount"] == "12.00"


# ───────────────── （电商买家 / 对账户名）保存期 + 老板按条删 ─────────────────
class _ExecConn:
    def __init__(self) -> None:
        self.sql: list[tuple[str, tuple[Any, ...]]] = []

    async def execute(self, sql: str, *a: Any) -> str:
        self.sql.append((sql, a))
        return "UPDATE 3" if sql.startswith("UPDATE") else "DELETE 1"


@pytest.fixture()
def exec_db(monkeypatch: pytest.MonkeyPatch) -> _ExecConn:
    from poc_pharma.db import db_client
    from poc_pharma.shared import ecom_orders, recon
    conn = _ExecConn()

    @asynccontextmanager
    async def gc() -> Any:
        yield conn
    monkeypatch.setattr(db_client, "get_connection", gc)
    monkeypatch.setattr(ecom_orders, "_DDL_DONE", True)
    monkeypatch.setattr(recon, "_DDL_DONE", True)
    for k in ("ECOM_PII_KEEP_DAYS", "RECON_PII_KEEP_DAYS"):
        monkeypatch.delenv(k, raising=False)
    return conn


async def test_a4y9_买家与对方户名满保存期清空_订单与金额留着(exec_db: _ExecConn, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import ecom_orders, recon
    assert await ecom_orders.prune_pii() == 3 and await recon.prune_pii() == 3     # 原来永久保留·没有清理
    (s1, a1), (s2, a2) = exec_db.sql
    assert s1.startswith("UPDATE ecom_orders SET buyer_enc='', buyer_hash='', phone_enc=''") and a1 == (90,)
    assert "DELETE" not in s1 and "amount" not in s1.split("WHERE")[0]             # 只清个人信息，订单本身留着
    assert s2.startswith("UPDATE recon_txns SET counterparty_enc='', memo_enc=''") and a2 == (90,)
    assert "imported_at < now() - make_interval(days => $1)" in s1 and "imported_at < now()" in s2
    monkeypatch.setenv("ECOM_PII_KEEP_DAYS", "0")
    monkeypatch.setenv("RECON_PII_KEEP_DAYS", "30")
    exec_db.sql.clear()
    assert await ecom_orders.prune_pii() == 0 and not exec_db.sql                  # 0 = 不自动清
    await recon.prune_pii()
    assert exec_db.sql[0][1] == (30,)
    import inspect

    from poc_pharma.channels import webhooks_extra
    assert "ecom_orders.pii_prune_loop()" in inspect.getsource(webhooks_extra.background_loop)


async def test_a4y9_老板按条删(exec_db: _ExecConn, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.channels import ecom_api, recon_api
    from poc_pharma.dashboard_api import _boss_only

    async def eid() -> int:
        return 5
    monkeypatch.setattr(ecom_api, "_eid", eid)
    monkeypatch.setattr(recon_api, "_eid", eid)
    assert (await ecom_api.ecom_delete(9, {"role": "boss", "account": "b"})) == {"ok": True, "deleted": 1}
    assert (await recon_api.recon_delete(7, {"role": "boss", "account": "b"})) == {"ok": True, "deleted": 1}
    assert exec_db.sql == [("DELETE FROM ecom_orders WHERE enterprise_id=$1 AND id=$2", (5, 9)),
                           ("DELETE FROM recon_txns WHERE enterprise_id=$1 AND id=$2", (5, 7))]
    for mod, path in ((ecom_api, "/api/dashboard/ecom/orders/{oid}/delete"),
                      (recon_api, "/api/dashboard/recon/txns/{txn_id}/delete")):
        r = next(r for r in mod.router.routes if getattr(r, "path", "") == path)
        assert r.dependant.dependencies[-1].call is _boss_only                     # type: ignore[attr-defined]


# ───────────────── 数据去向补四个出口 + 渠道行不只海外 ─────────────────
async def test_a4y6_数据去向_补短信快递邮件开票_邮件按已发出计数(monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import date

    from poc_pharma.shared import argus_egress as eg
    from poc_pharma.shared import tenant
    from poc_pharma.tests.unit.argus_fakes import FakeConn, patch_db
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: False)

    async def own() -> int:
        return 7
    monkeypatch.setattr(tenant, "own_eid", own)

    def h(sql: str, args: tuple[Any, ...]) -> Any:
        if "FROM email_messages" in sql:
            assert "status = 'sent'" in sql
            return [{"day": date.today(), "n": 4}]
        if "FROM chat_messages" in sql:
            return [{"day": date.today(), "chat_id": "line:0123456789abcdef", "n": 2},
                    {"day": date.today(), "chat_id": "email:0123456789abcdef", "n": 9}]   # 起草稿不算外发
        return []
    patch_db(monkeypatch, FakeConn(h))
    out = await eg.summary(None, 30)
    by = {d["key"]: d for d in out["destinations"]}
    assert {"sms", "logistics", "email", "invoice"} <= set(by)                      # 原来这四个出口都没登记
    assert by["email"]["count"] == 4 and by["channels"]["count"] == 2              # LINE 对外会话也算渠道
    assert by["sms"]["count"] is None and by["logistics"]["count"] is None and by["invoice"]["count"] is None
    assert "海外" not in by["channels"]["name"]
