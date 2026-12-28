"""Argus 紧急锁定 + 定点下线（§6 F / I）。

锁：锁定时 网页客服 / 海外公开通道 / 员工飞书·企微·海外员工通道 / 非老板网页会话与登录 / 数据导出 / 自动发布 全被挡，
老板不受影响，解锁后恢复；确认卡只认发起人、要再验身、只执行一次；Nova / Esther 的工具提议不了这几项；
飞书里不能解锁、群里不接、确认码 / 一次性链接只能用一次、只认发起的那位老板；定点下线只动那个人或那一台设备、
老板账号不能被整体踢、别家企业的人找不到；审计只记谁 / 渠道 / 数量，不记自由文字。全部假件，零网络零真库。
"""
from __future__ import annotations

import json
import re
import time
from typing import Any

import pytest
from fastapi import HTTPException

from poc_pharma.shared import lockdown
from poc_pharma.tests.unit.argus_fakes import FakeConn, FakeRedis, patch_db, patch_redis

BOSS = {"user_id": 7, "account": "boss@x.com", "name": "王总", "role": "boss", "enterprise_id": 1}
STAFF = {"user_id": 9, "account": "li@x.com", "name": "小李", "role": "sales", "enterprise_id": 1}
MEMBERS = [
    {"user_id": 7, "account": "boss@x.com", "name": "王总", "role": "boss", "status": "active", "enterprise_id": 1},
    {"user_id": 9, "account": "li@x.com", "name": "小李", "role": "sales", "status": "active", "enterprise_id": 1},
    {"user_id": 11, "account": "zh@x.com", "name": "小张", "role": "manager", "status": "active", "enterprise_id": 1},
]
DEV_STAFF = "a" * 40
DEV_STAFF2 = "c" * 40
DEV_BOSS = "b" * 40


def _handler(sql: str, args: tuple[Any, ...]) -> Any:
    if "FROM app_users WHERE user_id=$1" in sql or "FROM app_users WHERE user_id = $1" in sql:
        uid = int(args[0])
        return [m for m in MEMBERS if m["user_id"] == uid]
    if "FROM app_users" in sql and "ORDER BY user_id" in sql:
        return [dict(m) for m in MEMBERS]
    if "FROM user_devices WHERE left(device_hash, 16)" in sql:
        return [r for r in (
            {"user_id": 9, "device_hash": DEV_STAFF, "label": "小李的 iPhone", "platform": "iOS"},
            {"user_id": 7, "device_hash": DEV_BOSS, "label": "王总的手机", "platform": "Android"},
            {"user_id": 99, "device_hash": "d" * 40, "label": "别家企业的电脑", "platform": "Windows"},
        ) if r["device_hash"][:16] == args[0]]
    if sql.startswith("UPDATE user_devices"):
        return "UPDATE 1"
    return []


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.delenv("FF_MULTI_TENANT", raising=False)
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    r = patch_redis(monkeypatch, FakeRedis())
    from poc_pharma.shared import account_security, tenant, webauth

    async def _wr() -> FakeRedis:
        return r
    monkeypatch.setattr(webauth, "_get_redis", _wr)
    conn = FakeConn(_handler)
    patch_db(monkeypatch, conn)

    async def _one() -> int:
        return 1
    monkeypatch.setattr(tenant, "home_eid", _one)
    monkeypatch.setattr(tenant, "own_eid", _one)

    async def _ensure(_c: Any) -> None:
        return None
    monkeypatch.setattr(account_security, "ensure_tables", _ensure)
    sent: list[str] = []

    async def _deliver(eid: Any, text: str, **_: Any) -> bool:
        sent.append(text)
        return True
    from poc_pharma.shared import argus_notify
    monkeypatch.setattr(argus_notify, "deliver", _deliver)
    audits: list[tuple[str, dict[str, Any]]] = []
    from poc_pharma.shared import observability

    def _ld(event: str, **fields: Any) -> None:
        audits.append((event, fields))
    monkeypatch.setattr(observability, "log_decision", _ld)
    lockdown.reset_cache()
    return {"r": r, "sent": sent, "audits": audits, "conn": conn}


async def _seed_session(r: FakeRedis, uid: int, tok: str, dh: str = "") -> None:
    from poc_pharma.shared import account_security, webauth
    await r.set(f"{webauth._SESS_PREFIX}{tok}", json.dumps({"user_id": uid}))
    await r.hset(f"qk_usess:{uid}", account_security.sid_of(tok),
                 json.dumps({"tok": tok, "created": 1.0, "last": 2.0, "dh": dh}))


async def _set_locked(r: FakeRedis, on: bool = True) -> None:
    if on:
        await r.set("lockdown", json.dumps({"on": True, "since": 1.0, "by_name": "王总"}))
    else:
        await r.delete("lockdown")
    lockdown.reset_cache()


# ── 上锁 / 解锁 ──────────────────────────────────────────────────────────────
async def test_上锁_作废老板以外的会话_告诉老板_审计只记数量(env: dict[str, Any]) -> None:  # noqa: N802
    r = env["r"]
    from poc_pharma.shared import webauth
    await _seed_session(r, 9, "tok_staff")
    await _seed_session(r, 11, "tok_mgr")
    await _seed_session(r, 7, "tok_boss", DEV_BOSS)
    res = await lockdown.lock(dict(BOSS, dh=DEV_BOSS), reason="怀疑有人泄密的嫌疑", channel="dashboard")
    assert res["ok"] and res["revoked"] == 2
    assert await lockdown.is_locked(1)
    assert await r.get(f"{webauth._SESS_PREFIX}tok_staff") is None
    assert await r.get(f"{webauth._SESS_PREFIX}tok_mgr") is None
    assert await r.get(f"{webauth._SESS_PREFIX}tok_boss") is not None          # 确认锁定的老板这台设备保留
    assert any("系统已紧急锁定" in t for t in env["sent"])                       # 所有渠道告诉老板（经 argus_notify）
    ev = [f for e, f in env["audits"] if e == "argus_lock"]
    assert ev and set(ev[0]) <= {"uid", "channel", "revoked", "revoked_boss", "already", "durable"}
    assert "泄密" not in json.dumps(env["audits"], ensure_ascii=False)          # 审计不记自由文字
    from poc_pharma.shared import argus
    opened = await argus.open_findings(1)
    assert [o["key"] for o in opened] == ["lock.state"] and opened[0]["severity"] == "high"
    # 再锁一次：幂等·不重复通知
    n = len(env["sent"])
    assert (await lockdown.lock(BOSS))["ok"] and len(env["sent"]) == n


async def test_解锁_只在Dashboard_恢复并告诉老板(env: dict[str, Any]) -> None:  # noqa: N802
    await lockdown.lock(BOSS)
    bad = await lockdown.unlock(BOSS, channel="feishu")
    assert not bad["ok"] and "飞书里不能解锁" in bad["error"]
    assert await lockdown.is_locked(1)
    assert not (await lockdown.unlock(STAFF))["ok"]                              # 只有老板能解
    res = await lockdown.unlock(BOSS, channel="dashboard")
    assert res["ok"] and res["was_locked"] and not await lockdown.is_locked(1)
    assert any("解除紧急锁定" in t for t in env["sent"])
    from poc_pharma.shared import argus
    assert await argus.open_findings(1) == []
    assert [e for e, _ in env["audits"]].count("argus_unlock") == 1


async def test_员工不能上锁_缓存库抖动沿用上次状态(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    assert not (await lockdown.lock(STAFF))["ok"]
    await _set_locked(env["r"])
    assert await lockdown.is_locked(1) and lockdown.is_locked_sync(1)

    async def _boom() -> Any:
        raise ConnectionError("down")
    from poc_pharma.shared import argus
    monkeypatch.setattr(argus, "redis", _boom)
    monkeypatch.setattr(lockdown, "_CACHE_SEC", -1.0)
    assert await lockdown.is_locked(1)                                          # 读不到：沿用最后一次（不悄悄解锁）


async def test_多租户按企业分开锁(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    lockdown.reset_cache()
    assert (await lockdown.lock(BOSS))["ok"]
    assert await lockdown.is_locked(1) and not await lockdown.is_locked(2)
    assert not await lockdown.is_locked(None)
    assert await env["r"].get("lockdown:1") is not None


# ── 各入口：网页会话 / 登录 / 导出 ─────────────────────────────────────────────
async def test_网页会话_锁定时非老板423_老板照常_解锁恢复(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import instance_gate, webauth
    monkeypatch.setattr(instance_gate, "is_active", lambda: True)

    async def _ea(_e: Any) -> bool:
        return True
    monkeypatch.setattr(webauth, "enterprise_active", _ea)
    sess = {"s": {**STAFF}, "b": {**BOSS}}

    async def _gs(tok: str) -> Any:
        return dict(sess[tok]) if tok in sess else None
    monkeypatch.setattr(webauth, "get_session", _gs)
    await _set_locked(env["r"])
    with pytest.raises(HTTPException) as e:
        await d.current_user(x_session_token="s", session=None, request=None)
    assert e.value.status_code == 423 and e.value.detail == lockdown.SESSION_LOCKED
    assert (await d.current_user(x_session_token="b", session=None, request=None))["role"] == "boss"
    await _set_locked(env["r"], False)
    assert (await d.current_user(x_session_token="s", session=None, request=None))["role"] == "sales"


async def test_登录_锁定时员工登不进_老板照常(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma import dashboard_api as d
    from poc_pharma.shared import abuse_guard, instance_gate, second_factor, webauth

    async def _false(*_a: Any, **_k: Any) -> bool:
        return False

    async def _none(*_a: Any, **_k: Any) -> None:
        return None
    monkeypatch.setattr(d, "_login_locked", _false)
    monkeypatch.setattr(d, "_login_ok", _none)
    monkeypatch.setattr(d, "_real_login_ip", lambda _r: "")
    monkeypatch.setattr(abuse_guard, "is_banned", _false)
    monkeypatch.setattr(instance_gate, "is_active", lambda: True)

    async def _st(_e: Any) -> str:
        return "active"
    monkeypatch.setattr(webauth, "enterprise_status", _st)
    who = {"u": dict(STAFF, status="active")}

    async def _auth(_a: str, _p: str) -> dict[str, Any]:
        return dict(who["u"])
    monkeypatch.setattr(webauth, "authenticate", _auth)

    async def _passed(*_a: Any, **_k: Any) -> bool:
        raise RuntimeError("passed-lock-gate")
    monkeypatch.setattr(second_factor, "login_step", _passed)
    await _set_locked(env["r"])
    body = d.AuthLoginBody(account="li@x.com", password="x" * 10)
    with pytest.raises(HTTPException) as e:
        await d.auth_login(None, None, body)   # type: ignore[arg-type]
    assert e.value.status_code == 423
    who["u"] = dict(BOSS, status="active")
    with pytest.raises(RuntimeError, match="passed-lock-gate"):
        await d.auth_login(None, None, body)   # type: ignore[arg-type]


async def test_导出_锁定时一律暂停_解锁后照常(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma import dashboard_api as d
    from poc_pharma import price_api, profile_api
    await _set_locked(env["r"])
    for call in (lambda: d.export_all_data(user=dict(BOSS)),
                 lambda: profile_api.me_export(user=dict(BOSS)),
                 lambda: price_api.changes_csv(from_=None, to=None, user=dict(BOSS))):
        with pytest.raises(HTTPException) as e:
            await call()
        assert e.value.status_code == 423 and e.value.detail == lockdown.EXPORT_PAUSED
    await _set_locked(env["r"], False)
    from poc_pharma.shared import abuse_guard

    async def _over(*_a: Any, **_k: Any) -> bool:
        return True
    monkeypatch.setattr(abuse_guard, "over_limit", _over)
    with pytest.raises(HTTPException) as e:
        await d.export_all_data(user=dict(BOSS))
    assert e.value.status_code == 429                                            # 过了锁定闸·走到原来的限流


# ── 对外客服（网页 /chat 与海外公开通道）──────────────────────────────────────────
def test_网页客服与公开通道_锁定时暂停_解锁恢复(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from fastapi.testclient import TestClient

    from poc_pharma.agents.concierge import service
    from poc_pharma.shared import instance_gate
    monkeypatch.setenv("CONCIERGE_ACTIVATED", "1")
    monkeypatch.setattr(instance_gate, "is_active", lambda: True)
    service._rl_by_ip.clear()
    service._rl_global.clear()
    monkeypatch.delitem(service._agent_box, "agent", raising=False)
    state = {"on": True}

    async def _hl() -> bool:
        return state["on"]
    monkeypatch.setattr(lockdown, "home_locked", _hl)
    c = TestClient(service.app)
    r = c.post("/chat", json={"message": "多少钱"})
    assert r.status_code == 200 and r.json()["reply"] == lockdown.PUBLIC_PAUSED["zh"] and r.json()["paused"]
    assert c.post("/chat", json={"message": "How much is it?"}).json()["reply"] == lockdown.PUBLIC_PAUSED["en"]
    r2 = c.post("/channel/ask", json={"message": "Berapa harga?", "session_id": "whatsapp:0123456789abcdef"})
    assert r2.json()["reply"] == lockdown.PUBLIC_PAUSED["ms"]
    state["on"] = False
    assert c.post("/chat", json={"message": "多少钱"}).status_code == 503        # 解锁：回到原来的流程（启动中）


async def test_海外通道_公开面暂停_员工面锁定话术_老板照常(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    import time

    from poc_pharma.channels import bindings, router
    from poc_pharma.channels.base import InboundMessage
    from poc_pharma.shared import go_live, instance_gate
    monkeypatch.setenv("CHANNEL_AI_DISCLOSURE", "0")
    monkeypatch.setattr(go_live, "is_online", lambda: True)
    state = {"on": True, "user": dict(STAFF, status="active")}

    async def _hl() -> bool:
        return state["on"]
    monkeypatch.setattr(lockdown, "home_locked", _hl)

    async def _lookup(_c: str, _s: str) -> Any:
        return state["user"]
    monkeypatch.setattr(bindings, "lookup", _lookup)
    monkeypatch.setattr(instance_gate, "is_active", lambda: True)

    def msg(group: bool = False, text: str = "查下本周销售额") -> InboundMessage:
        return InboundMessage(channel="whatsapp", account="111", sender_id="60123456789", conversation_id="60123456789",
                              text=text, ts=time.time(), msg_id="m1", is_group=group)
    assert await router.staff_reply(msg(), "查下本周销售额") == lockdown.LOCKED_STAFF_REPLY
    assert await router.staff_reply(msg(group=True), "查下本周销售额") is None     # 群里不出声
    state["user"] = None                                                          # 陌生人发认领码也不接
    assert await router.staff_reply(msg(text="绑定 123456"), "绑定 123456") == lockdown.LOCKED_STAFF_REPLY
    state["user"] = dict(BOSS, status="active")
    monkeypatch.setattr(instance_gate, "is_active", lambda: False)
    monkeypatch.setattr(instance_gate, "suspend_message", lambda: "SUSPENDED-AFTER-LOCK-GATE")
    assert await router.staff_reply(msg(), "查下本周销售额") == "SUSPENDED-AFTER-LOCK-GATE"   # 老板过了锁定闸
    monkeypatch.setattr(instance_gate, "is_active", lambda: True)
    assert await router.public_reply(msg(text="多少钱"), "多少钱") == lockdown.PUBLIC_PAUSED["zh"]
    assert await router.public_reply(msg(text="how much"), "how much") == lockdown.PUBLIC_PAUSED["en"]
    state["on"] = False

    async def _no_points() -> bool:
        return False

    async def _noop(*_a: Any, **_k: Any) -> None:
        return None
    monkeypatch.setattr(router, "_own_points_ok", _no_points)
    monkeypatch.setattr(router, "_notify_once", _noop)
    out = await router.public_reply(msg(text="多少钱"), "多少钱")
    assert out and out != lockdown.PUBLIC_PAUSED["zh"]                           # 解锁：回到原来的流程


async def test_企业微信_员工锁定话术_老板照常(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma.shared import instance_gate
    from poc_pharma.wecom import client as wc
    from poc_pharma.wecom import service as ws
    sent: list[tuple[str, str]] = []

    async def _send(uid: str, text: str) -> bool:
        sent.append((uid, text))
        return True
    monkeypatch.setattr(wc, "send_text", _send)
    state = {"on": True, "acct": dict(STAFF, status="active")}

    async def _hl() -> bool:
        return state["on"]
    monkeypatch.setattr(lockdown, "home_locked", _hl)

    async def _acct(_u: str) -> Any:
        return state["acct"]
    monkeypatch.setattr(ws, "_account_of", _acct)
    await ws._handle_text("wx_li", "绑定 123456")
    assert sent[-1] == ("wx_li", lockdown.LOCKED_STAFF_REPLY)
    state["acct"] = dict(BOSS, status="active")

    async def _nocode(_t: str) -> None:
        return None
    monkeypatch.setattr(ws, "_detect_bind_code", _nocode)
    monkeypatch.setattr(instance_gate, "is_active", lambda: False)
    monkeypatch.setattr(instance_gate, "suspend_message", lambda: "SUSPENDED-AFTER-LOCK-GATE")
    await ws._handle_text("wx_boss", "今天怎么样")
    assert sent[-1] == ("wx_boss", "SUSPENDED-AFTER-LOCK-GATE")


def test_飞书_员工私聊回锁定话术_群里不出声_老板照常(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from fastapi.testclient import TestClient

    from poc_pharma import main
    replies: list[str] = []

    async def _send(_fc: Any, _chat: str, text: str, **_k: Any) -> None:
        replies.append(text)
    monkeypatch.setattr(main, "_send_reply", _send)
    state = {"on": True, "boss": False}

    async def _hl() -> bool:
        return state["on"]
    monkeypatch.setattr(lockdown, "home_locked", _hl)
    monkeypatch.setattr(main, "_role_is_boss", lambda _o: state["boss"])
    c = TestClient(main.app)

    def ev(mid: str, chat_type: str) -> dict[str, Any]:
        return {"header": {"event_type": "im.message.receive_v1", "event_id": f"e_{mid}"},
                "event": {"sender": {"sender_type": "user", "sender_id": {"open_id": "ou_staff_lock_t"}},
                          "message": {"chat_id": "oc_lock_t", "message_id": mid, "message_type": "text",
                                      "chat_type": chat_type, "content": json.dumps({"text": "绑定 123456"})}}}
    assert c.post("/webhook", json=ev("om_lock_1", "p2p")).json()["msg"] == "locked"
    assert replies == [lockdown.LOCKED_STAFF_REPLY]
    assert c.post("/webhook", json=ev("om_lock_2", "group")).json()["msg"] == "locked"
    assert replies == [lockdown.LOCKED_STAFF_REPLY]                                # 群里不出声
    state["boss"] = True
    assert c.post("/webhook", json=ev("om_lock_3", "p2p")).json()["msg"] != "locked"
    state.update(on=False, boss=False)
    assert c.post("/webhook", json=ev("om_lock_4", "p2p")).json()["msg"] != "locked"


# ── 自动发布 ─────────────────────────────────────────────────────────────────
async def test_自动发布_锁定时暂停不丢单_解锁后接着发(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma.shared import publish_approval as pa
    applied: list[int] = []
    notes: list[str] = []
    marks: list[dict[str, Any]] = []

    async def _apply(p: Any, *, ticket: int, eid: Any, by: str) -> dict[str, Any]:
        applied.append(ticket)
        return {}

    async def _mark(ticket: int, **f: Any) -> bool:
        marks.append(f)
        return True

    async def _notify(text: str, eid: Any) -> None:
        notes.append(text)
    monkeypatch.setattr(pa, "apply", _apply)
    monkeypatch.setattr(pa, "_mark", _mark)
    monkeypatch.setattr(pa, "_notify", _notify)
    monkeypatch.setattr(pa, "_approved_text", lambda t, b, r: f"已发布 #{t}")
    pa._LOCK_NOTIFIED.clear()
    row = {"ticket_id": 501, "enterprise_id": 1, "payload": {"draft_id": 3}, "task_text": "发布短视频"}
    await _set_locked(env["r"])
    await pa._run(dict(row), approved=True, by="王总")
    await pa._run(dict(row), approved=True, by="王总")
    assert applied == [] and marks == []                                         # 没执行、没记「开始执行」=补偿巡检会再来
    assert len(notes) == 1 and lockdown.PUBLISH_PAUSED in notes[0]               # 一小时内只通知一次
    await _set_locked(env["r"], False)
    await pa._run(dict(row), approved=True, by="王总")
    assert applied == [501] and notes[-1] == "已发布 #501"


# ── 确认卡（Dashboard）──────────────────────────────────────────────────────────
async def test_确认卡_要再验身_只认发起人_只执行一次(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma import argus_actions_api as aa
    from poc_pharma import sys_actions_api as sa
    from poc_pharma.shared import stepup
    res = await aa.propose(dict(BOSS), "lock", {})
    card = res["card"]
    assert card["kind"] == "confirm" and "紧急锁定" in card["title"] and any("解锁" in x for x in card["lines"])
    assert not await lockdown.is_locked(1)                                       # 只出卡、不执行

    async def _need(_u: Any) -> None:
        raise HTTPException(status_code=428, detail="re-auth")
    monkeypatch.setattr(stepup, "require_recent", _need)
    with pytest.raises(HTTPException) as e:
        await sa.confirm_card(card["id"], user=dict(BOSS))
    assert e.value.status_code == 428 and not await lockdown.is_locked(1)
    with pytest.raises(HTTPException) as e:
        await sa.confirm_card(card["id"], user=dict(STAFF))
    assert e.value.status_code == 403

    async def _ok(_u: Any) -> None:
        return None
    monkeypatch.setattr(stepup, "require_recent", _ok)
    out = await sa.confirm_card(card["id"], user=dict(BOSS))
    assert out["ok"] and await lockdown.is_locked(1)
    with pytest.raises(HTTPException) as e:
        await sa.confirm_card(card["id"], user=dict(BOSS))
    assert e.value.status_code in (409, 410)
    assert (await aa.propose(dict(BOSS), "lock", {})).get("error")               # 已锁着：不再出卡
    un = (await aa.propose(dict(BOSS), "unlock", {}))["card"]
    assert "解除" in un["title"]
    await sa.confirm_card(un["id"], user=dict(BOSS))
    assert not await lockdown.is_locked(1)
    assert (await aa.propose(dict(BOSS), "unlock", {})).get("error")             # 没锁：不出解锁卡
    assert (await aa.propose(dict(STAFF), "lock", {})).get("error")              # 员工出不了卡


def test_Nova和Esther的工具提议不了Argus的动作() -> None:  # noqa: N802
    from poc_pharma import sys_actions_api as sa
    from poc_pharma.shared import sys_action_tool as t
    assert not set(sa.ARGUS_SPECS) & set(sa.SPECS)
    assert not set(sa.ARGUS_SPECS) & set(t.LUCIA_ACTION_SCHEMA["input_schema"]["properties"]["action"]["enum"])
    assert all(s.stepup and s.roles == sa.BOSS and s.kind == "confirm" for s in sa.ARGUS_SPECS.values())


async def test_确认卡_个人信息到期删除走retention(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    import sys
    import types

    from poc_pharma import argus_actions_api as aa
    from poc_pharma import sys_actions_api as sa
    from poc_pharma.shared import stepup
    calls: list[tuple[Any, str, str]] = []

    async def _purge(eid: Any, kind: str, *, by: str) -> dict[str, Any]:
        calls.append((eid, kind, by))
        return {"deleted": 3}

    async def _summary(eid: Any) -> dict[str, Any]:
        return {"resume": {"count": 3}, "staff": {"count": 0}, "chat": {"count": 5}}
    fake = types.ModuleType("poc_pharma.shared.argus_retention")
    fake.purge = _purge   # type: ignore[attr-defined]
    fake.summary = _summary   # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "poc_pharma.shared.argus_retention", fake)
    import poc_pharma.shared as shared_pkg
    monkeypatch.setattr(shared_pkg, "argus_retention", fake, raising=False)

    async def _ok(_u: Any) -> None:
        return None
    monkeypatch.setattr(stepup, "require_recent", _ok)
    assert (await aa.propose(dict(BOSS), "purge", {"kind": "staff"})).get("error")   # 0 条：不出卡
    assert (await aa.propose(dict(BOSS), "purge", {"kind": "../x"})).get("error")
    card = (await aa.propose(dict(BOSS), "purge", {"kind": "resume"}))["card"]
    assert any("3" in x for x in card["lines"])
    out = await sa.confirm_card(card["id"], user=dict(BOSS))
    assert out["ok"] and calls == [(1, "resume", "王总")]


# ── 飞书里的确认（只认老板本人私聊）────────────────────────────────────────────
async def test_飞书_不能解锁_确认码只认发起人_只能用一次(env: dict[str, Any]) -> None:  # noqa: N802
    assert await lockdown.feishu_propose(dict(BOSS), "unlock", {}) == lockdown.UNLOCK_ONLY_DASHBOARD
    assert await lockdown.feishu_propose(dict(BOSS), "purge", {}) == lockdown.FEISHU_ONLY_LOCK_KICK
    text = await lockdown.feishu_propose(dict(BOSS), "lock", {})
    code = re.search(r"确认 (\d{6})", text).group(1)   # type: ignore[union-attr]
    assert "http" not in text                                                    # 没配公网地址：只有确认码
    assert not await lockdown.is_locked(1)
    assert await lockdown.feishu_confirm(dict(BOSS), "今天系统怎么样") is None   # 不是确认口令 → 照常问答
    other_boss = dict(BOSS, user_id=8)
    assert "没有待确认" in (await lockdown.feishu_confirm(other_boss, f"确认 {code}") or "")
    wrong = "000000" if code != "000000" else "111111"
    assert "不对" in (await lockdown.feishu_confirm(dict(BOSS), f"确认 {wrong}") or "")
    assert not await lockdown.is_locked(1)
    done = await lockdown.feishu_confirm(dict(BOSS), f"确认 {code}")
    assert done and "已紧急锁定" in done and await lockdown.is_locked(1)
    assert "没有待确认" in (await lockdown.feishu_confirm(dict(BOSS), f"确认 {code}") or "")
    assert any(e == "argus_confirm_used" for e, _ in env["audits"])


async def test_飞书_确认码错太多次作废(env: dict[str, Any]) -> None:  # noqa: N802
    text = await lockdown.feishu_propose(dict(BOSS), "lock", {})
    code = re.search(r"确认 (\d{6})", text).group(1)   # type: ignore[union-attr]
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(4):
        await lockdown.feishu_confirm(dict(BOSS), f"确认 {wrong}")
    assert "作废" in (await lockdown.feishu_confirm(dict(BOSS), f"确认 {wrong}") or "")
    assert "没有待确认" in (await lockdown.feishu_confirm(dict(BOSS), f"确认 {code}") or "")
    assert not await lockdown.is_locked(1)


async def test_飞书_一次性链接_GET不执行_POST一次(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://lucia.example.com")
    text = await lockdown.feishu_propose(dict(BOSS), "kick", {"target_uid": 9})
    m = re.search(r"/api/argus/confirm/([A-Za-z0-9_-]+)\?k=([A-Za-z0-9_-]+)", text)
    assert m and "让小李在所有设备上退出登录" in text
    cid, key = m.group(1), m.group(2)
    from poc_pharma import argus_actions_api as aa
    page = await aa.argus_confirm_page(cid, k=key)
    assert page.status_code == 200 and "确认执行" in page.body.decode()
    assert await aa.argus_confirm_page(cid, k="wrong-key-é") is not None             # 非 ASCII 也不抛
    assert (await aa.argus_confirm_page(cid, k="wrong-key-é")).status_code == 410
    await _seed_session(env["r"], 9, "tok_li")
    done = await aa.argus_confirm_submit(cid, k=key, action="confirm")
    assert done.status_code == 200 and "小李" in done.body.decode()
    from poc_pharma.shared import webauth
    assert await env["r"].get(f"{webauth._SESS_PREFIX}tok_li") is None
    assert (await aa.argus_confirm_submit(cid, k=key, action="confirm")).status_code == 410


async def test_飞书_群里的确认口令不接(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma.shared import argus_bot
    called: list[str] = []

    async def _fc(_b: Any, t: str) -> str:
        called.append(t)
        return "done"
    monkeypatch.setattr(lockdown, "feishu_confirm", _fc)

    async def _boss(_u: str, _o: str) -> dict[str, Any]:
        return dict(BOSS)
    monkeypatch.setattr(argus_bot, "boss_user", _boss)

    async def _bot() -> str:
        return ""
    monkeypatch.setattr(argus_bot, "bot_open_id", _bot)
    msg = {"chat_id": "oc_g", "chat_type": "group", "message_type": "text",
           "content": json.dumps({"text": "确认 123456"})}
    await argus_bot.handle_message({}, msg, raw_open_id="ou_b", union_id="on_b")
    assert called == []


# ── 定点下线 ─────────────────────────────────────────────────────────────────
async def test_定点下线_只踢那个人_老板与别家企业不行(env: dict[str, Any]) -> None:  # noqa: N802
    from poc_pharma.shared import webauth
    r = env["r"]
    await _seed_session(r, 9, "tok_li1", DEV_STAFF)
    await _seed_session(r, 9, "tok_li2", DEV_STAFF2)
    await _seed_session(r, 11, "tok_zh")
    res = await lockdown.kick(dict(BOSS), target_uid=9)
    assert res["ok"] and res["revoked"] == 2
    assert await r.get(f"{webauth._SESS_PREFIX}tok_li1") is None
    assert await r.get(f"{webauth._SESS_PREFIX}tok_zh") is not None                # 别人不受影响
    assert any("小李" in t for t in env["sent"])
    assert not (await lockdown.kick(dict(BOSS), target_uid=7))["ok"]              # 老板账号不能被整体踢
    assert not (await lockdown.kick(dict(BOSS), target_uid=99))["ok"]             # 别家企业的人找不到
    assert not (await lockdown.kick(dict(STAFF), target_uid=11))["ok"]            # 员工踢不了人
    ev = [f for e, f in env["audits"] if e == "argus_kick"]
    assert ev and all(set(f) <= {"uid", "channel", "kind", "target", "revoked", "untrusted"} for f in ev)


async def test_定点下线_移除一台设备_只退那台(env: dict[str, Any]) -> None:  # noqa: N802
    from poc_pharma.shared import webauth
    r = env["r"]
    await _seed_session(r, 9, "tok_phone", DEV_STAFF)
    await _seed_session(r, 9, "tok_pc", DEV_STAFF2)
    res = await lockdown.kick(dict(BOSS), device_id=DEV_STAFF[:16])
    assert res["ok"] and res["kind"] == "device" and res["revoked"] == 1
    assert await r.get(f"{webauth._SESS_PREFIX}tok_phone") is None
    assert await r.get(f"{webauth._SESS_PREFIX}tok_pc") is not None
    assert any(s.startswith("UPDATE user_devices") for s in env["conn"].sqls)      # 移出受信任
    assert not (await lockdown.kick(dict(BOSS), device_id="d" * 16))["ok"]         # 别家企业的设备
    assert not (await lockdown.kick(dict(BOSS), device_id="xyz"))["ok"]
    # 老板丢了手机：可以移除自己的另一台设备，但不能移除正在用的这台
    assert (await lockdown.kick(dict(BOSS), device_id=DEV_BOSS[:16]))["ok"]
    assert not (await lockdown.kick(dict(BOSS, dh=DEV_BOSS), device_id=DEV_BOSS[:16]))["ok"]


async def test_设备清单_只读不出令牌(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma import argus_actions_api as aa
    await _seed_session(env["r"], 9, "tok_secret_li", DEV_STAFF)

    def _h(sql: str, args: tuple[Any, ...]) -> Any:
        if "FROM user_devices WHERE user_id = ANY" in sql:
            return [{"user_id": 9, "device_hash": DEV_STAFF, "client": "browser", "label": "小李的 iPhone",
                     "platform": "iOS", "trusted": True, "last_seen_at": None}]
        return _handler(sql, args)
    patch_db(monkeypatch, FakeConn(_h))
    out = await aa.argus_devices(user=dict(BOSS))
    blob = json.dumps(out, ensure_ascii=False)
    assert "tok_secret_li" not in blob and DEV_STAFF not in blob
    li = next(m for m in out["members"] if m["user_id"] == 9)
    assert li["kickable"] and li["sessions"] == 1 and li["devices"][0]["id"] == DEV_STAFF[:16]
    boss = next(m for m in out["members"] if m["user_id"] == 7)
    assert not boss["kickable"] and boss["me"]
    assert await env["r"].hgetall("qk_usess:9")                                   # 只读：没清台账


# ══════════ （Y3 / Y4 / Y5 / Y15 / ⚪）══════════
class _DurableDB:
    """argus_lockdown 表 + audit_log 最后一条（可控）+ 原来的账号 / 设备假数据。"""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}
        self.fail_write = False
        self.fail_read = False
        self.last_audit: str | None = None
        self.members = [dict(m) for m in MEMBERS] + [
            {"user_id": 8, "account": "boss2@x.com", "name": "李总", "role": "boss", "status": "active", "enterprise_id": 1}]

    def __call__(self, sql: str, args: tuple[Any, ...]) -> Any:
        if "argus_lockdown" in sql:
            if sql.startswith("CREATE"):
                return "OK"
            if sql.startswith("INSERT"):
                if self.fail_write:
                    raise ConnectionError("db down")
                if "DO NOTHING" in sql and args[0] in self.rows:
                    return "INSERT 0 0"
                self.rows[args[0]] = {"locked": args[1], "since": args[2], "by_uid": args[3], "channel": args[4],
                                      "updated": time.time()}
                return "INSERT 0 1"
            if sql.startswith("UPDATE argus_lockdown"):     # 巡查补记：只改「没锁且比这把锁旧」的那一行
                if self.fail_write:
                    raise ConnectionError("db down")
                row = self.rows.get(args[0])
                if not row or row["locked"] or not float(row.get("updated") or 0) < float(args[4]):
                    return "UPDATE 0"
                row.update(locked=True, since=args[1], by_uid=args[2], channel=args[3], updated=time.time())
                return "UPDATE 1"
            if self.fail_read:
                raise ConnectionError("db down")
            row = self.rows.get(args[0])
            return [row] if row else []
        if "FROM audit_log WHERE event IN ('argus_lock','argus_unlock')" in sql:
            return [{"event": self.last_audit}] if self.last_audit else []
        if "FROM app_users" in sql and "ORDER BY user_id" in sql:
            return [dict(m) for m in self.members]
        if "FROM app_users WHERE user_id=$1" in sql:
            return [m for m in self.members if m["user_id"] == int(args[0])]
        if "FROM user_devices WHERE left(device_hash, 16)" in sql:
            return [r for r in (
                {"user_id": 9, "device_hash": DEV_STAFF, "label": "小李的 iPhone", "platform": "iOS"},
                {"user_id": 7, "device_hash": DEV_BOSS, "label": "王总的手机", "platform": "Android"},
                {"user_id": 8, "device_hash": "e" * 40, "label": "李总的电脑", "platform": "Windows"},
            ) if r["device_hash"][:16] == args[0]]
        if sql.startswith("UPDATE user_devices"):
            return "UPDATE 1"
        return []


@pytest.fixture
def ddb(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> _DurableDB:
    db = _DurableDB()
    patch_db(monkeypatch, FakeConn(db))
    lockdown._DDL_DONE["v"] = False
    lockdown.reset_cache()
    return db


async def test_Y3_锁定也落数据库_缓存库键被删仍按锁着_巡查告警并自动重锁(env: dict[str, Any], ddb: _DurableDB) -> None:  # noqa: N802
    from poc_pharma.shared import argus, webauth
    r = env["r"]
    assert (await lockdown.lock(dict(BOSS, dh=DEV_BOSS)))["ok"]
    assert ddb.rows["local"]["locked"] is True                                   # 数据库那一份
    await r.delete("lockdown")                                                    # 有人把缓存库的键删了
    lockdown.reset_cache()
    assert await lockdown.is_locked(1)                                            # 仍按锁着（看数据库那份）
    await _seed_session(r, 9, "tok_sneak")
    ctx = await argus.make_ctx(1)
    got = await lockdown.integrity(ctx)
    assert got and got[0].severity == "high" and got[0].key == "lock.integrity"
    assert json.loads(await r.get("lockdown"))["on"] is True                    # 自动重新锁上
    assert await r.get(f"{webauth._SESS_PREFIX}tok_sneak") is None               # 又让所有人退出一遍
    assert await lockdown.integrity(ctx) == []                                    # 恢复：键回来了


async def test_Y3_记录坏了按锁着_缓存库连不上沿用数据库那份(env: dict[str, Any], ddb: _DurableDB, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    await env["r"].set("lockdown", "{坏了的 json")
    lockdown.reset_cache()
    assert await lockdown.is_locked(1)                                            # JSON 坏了按锁着
    ddb.rows["local"] = {"locked": True, "since": 1.0, "by_uid": 7, "channel": "dashboard"}
    lockdown.reset_cache()

    async def _boom() -> Any:
        raise ConnectionError("kv down")
    from poc_pharma.shared import argus
    monkeypatch.setattr(argus, "redis", _boom)
    assert await lockdown.is_locked(1)                                            # 缓存库连不上：看数据库那份（不放开）
    ddb.rows.clear()
    lockdown.reset_cache()
    assert not await lockdown.is_locked(1)                                        # 两份都说没锁 → 没锁


async def test_Y3_解锁先改数据库_改不成就不解(env: dict[str, Any], ddb: _DurableDB) -> None:  # noqa: N802
    assert (await lockdown.lock(dict(BOSS)))["ok"]
    ddb.fail_write = True
    res = await lockdown.unlock(dict(BOSS), channel="dashboard")
    assert not res["ok"] and "仍保持锁定" in res["error"]
    lockdown.reset_cache()
    assert await lockdown.is_locked(1)
    ddb.fail_write = False
    assert (await lockdown.unlock(dict(BOSS), channel="dashboard"))["ok"]
    lockdown.reset_cache()
    assert not await lockdown.is_locked(1) and ddb.rows["local"]["locked"] is False


async def test_Y3_数据库没记录时单租户按审计最后一条对账_多租户不推断(env: dict[str, Any], ddb: _DurableDB, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma.shared import argus
    ddb.last_audit = "argus_lock"
    ctx = await argus.make_ctx(1)
    got = await lockdown.integrity(ctx)
    assert got and json.loads(await env["r"].get("lockdown"))["on"] is True
    await env["r"].delete("lockdown")
    ddb.rows.clear()
    ddb.last_audit = "argus_unlock"
    # 审计兜底结果有缓存（上锁 / 解锁时当场改）——这里绕过 lock/unlock 直接改了审计，手动清缓存模拟
    await env["r"].delete("lockdown:audit_last")
    assert await lockdown.integrity(ctx) == []
    monkeypatch.setenv("FF_MULTI_TENANT", "1")
    monkeypatch.delenv("INSTANCE_ENTERPRISE_ID", raising=False)
    ddb.last_audit = "argus_lock"
    ctx2 = await argus.make_ctx(1)
    assert await lockdown.integrity(ctx2) == []                                   # 多租户：审计不分企业 → 不拿它推断


async def test_Y4_上锁时其他老板和自己其他设备一并退出_只留当前这台(env: dict[str, Any], ddb: _DurableDB) -> None:  # noqa: N802
    from poc_pharma.shared import webauth
    r = env["r"]
    await _seed_session(r, 7, "tok_me_now", DEV_BOSS)
    await _seed_session(r, 7, "tok_me_other", DEV_STAFF2)
    await _seed_session(r, 8, "tok_boss2", "e" * 40)
    res = await lockdown.lock(dict(BOSS, dh=DEV_BOSS))
    assert res["ok"] and res["revoked_boss"] >= 1
    assert await r.get(f"{webauth._SESS_PREFIX}tok_me_now") is not None
    assert await r.get(f"{webauth._SESS_PREFIX}tok_me_other") is None
    assert await r.get(f"{webauth._SESS_PREFIX}tok_boss2") is None or await r.get("qk_sess_min:8")
    from poc_pharma import argus_actions_api as aa
    await lockdown.unlock(dict(BOSS), channel="dashboard")
    card = (await aa.propose(dict(BOSS), "lock", {}))["card"]
    assert any("其他老板账号" in x for x in card["lines"])                       # 卡上写清楚


async def test_Y4_飞书里确认的锁定_所有老板网页登录都退出(env: dict[str, Any], ddb: _DurableDB) -> None:  # noqa: N802
    from poc_pharma.shared import webauth
    await _seed_session(env["r"], 7, "tok_me_web", DEV_BOSS)
    res = await lockdown.lock(dict(BOSS), channel="feishu")                       # 飞书里没有网页设备
    assert res["ok"]
    assert await env["r"].get(f"{webauth._SESS_PREFIX}tok_me_web") is None or await env["r"].get("qk_sess_min:7")
    assert "所有老板账号" in lockdown.describe("lock")


async def test_Y4_定点下线可以处理其他老板_不能处理自己(env: dict[str, Any], ddb: _DurableDB) -> None:  # noqa: N802
    assert (await lockdown.kick(dict(BOSS, dh=DEV_BOSS), target_uid=8))["ok"]   # 其他老板的账号被盗：可以踢
    assert not (await lockdown.kick(dict(BOSS, dh=DEV_BOSS), target_uid=7))["ok"]   # 不能踢自己
    assert (await lockdown.kick(dict(BOSS, dh=DEV_BOSS), device_id="e" * 16))["ok"]   # 其他老板的设备
    assert not (await lockdown.kick(dict(BOSS, dh=DEV_BOSS), device_id=DEV_BOSS[:16]))["ok"]   # 自己正在用的这台


async def test_Y5_秘书接入_锁定期间整条暂停_代办是老板也423_推送暂停不取队列(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    """默认代办身份就是老板（SECRETARY_BOSS_OPEN_ID），原来「代办是老板就放行」= 锁定挡不住→ 锁定期间整条 /api/secretary/ask
    暂停，不论代办是谁一律 423 + 三语锁定话术（与员工入口同一份）。"""
    from poc_pharma import dashboard_api as d
    state = {"on": True}

    async def _hl() -> bool:
        return state["on"]
    monkeypatch.setattr(lockdown, "home_locked", _hl)
    monkeypatch.setattr(d, "_require_secretary_token", lambda tok, src: None)
    monkeypatch.setattr(d, "_secretary_sender_ok", lambda src, snd: True)
    monkeypatch.delenv("SECRETARY_OPERATOR", raising=False)
    monkeypatch.setenv("SECRETARY_BOSS_OPEN_ID", "ou_boss")                      # 默认代办 = 老板本人
    assert not hasattr(d, "_secretary_operator_is_boss"), "锁定期间不再按代办是不是老板放行"

    async def _active(_op: str) -> bool:
        return True
    monkeypatch.setattr(d, "_secretary_operator_active", _active)
    claimed: list[str] = []

    async def _claim(k: str) -> Any:
        claimed.append(k)
        return {"state": "done", "reply": "TEAM-REPLY"}
    monkeypatch.setattr(d, "_secretary_dedup_claim", _claim)
    for msg, want in (("查下本周销售额", "zh"), ("check this week's sales please", "en"),
                      ("berapa jualan minggu ini", "ms"), ("", "zh")):
        with pytest.raises(HTTPException) as e:
            await d.secretary_ask(d.SecretaryAskBody(message=msg), x_secretary_token="t")
        assert e.value.status_code == 423 and e.value.detail == lockdown.LOCKED_STAFF_REPLIES[want], msg
    assert lockdown.LOCKED_STAFF_REPLIES["zh"] == lockdown.SESSION_LOCKED          # 中文与其它锁定接口一字不差
    assert claimed == [], "锁着时连刚办完的缓存回复也不给（整条暂停）"
    state["on"] = False
    out = await d.secretary_ask(d.SecretaryAskBody(message="查下本周销售额"), x_secretary_token="t")
    assert out["reply"] == "TEAM-REPLY"                                           # 解锁后照常
    state["on"] = True
    drained: list[int] = []
    from poc_pharma.shared import secretary_outbox

    async def _drain(limit: int = 50) -> list:
        drained.append(1)
        return [{"text": "x"}]
    monkeypatch.setattr(secretary_outbox, "drain_workbuddy", _drain)
    up = await d.secretary_updates(x_secretary_token="t", x_secretary_source="")
    assert up == {"updates": [], "paused": True} and drained == []                # 锁着：不取队列（解锁后一条不丢）
    state["on"] = False
    assert (await d.secretary_updates(x_secretary_token="t", x_secretary_source=""))["updates"] and drained


async def test_Y5_导出类接口_锁定时一律暂停_老板也一样_安全值守报告不在内(env: dict[str, Any]) -> None:  # noqa: N802
    from poc_pharma import dashboard_api as d
    from poc_pharma import price_api
    await _set_locked(env["r"])
    for call in (lambda: d.recent_orders(days=30, limit=1000, period="", user=dict(BOSS)),
                 lambda: price_api.pricelist(price_api.PricelistBody(tier="wholesale"), user=dict(BOSS)),
                 lambda: d.kb_research_export(d.KbResearchExportBody(query="q", answer="a"), user=dict(BOSS))):
        with pytest.raises(HTTPException) as e:
            await call()
        assert e.value.status_code == 423 and e.value.detail == lockdown.EXPORT_PAUSED
    assert "/api/argus/report.pdf" not in lockdown.EXPORT_GATED and "/api/argus/egress.csv" not in lockdown.EXPORT_GATED
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    srcs = (root / "dashboard_api.py").read_text() + (root / "price_api.py").read_text() + (root / "profile_api.py").read_text()
    for path in lockdown.EXPORT_GATED:                                            # 名单里的每个导出都真有闸
        i = srcs.index(f'"{path}"')
        assert "EXPORT_PAUSED" in srcs[i:i + 2600], path
    from poc_pharma import argus_actions_api as aa
    await _set_locked(env["r"], False)
    card = (await aa.propose(dict(BOSS), "lock", {}))["card"]
    assert any("老板也一样" in x and "体检报告" in x for x in card["lines"])       # 卡上的话与行为一致


async def test_企业微信媒体_锁定时先判锁不下载(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma.wecom import client as wc
    from poc_pharma.wecom import service as ws
    sent: list[str] = []
    downloads: list[str] = []

    async def _send(uid: str, text: str) -> bool:
        sent.append(text)
        return True

    async def _dl(mid: str) -> Any:
        downloads.append(mid)
        return b"", ""
    monkeypatch.setattr(wc, "send_text", _send)
    monkeypatch.setattr(wc, "download_media", _dl)

    async def _hl() -> bool:
        return True
    monkeypatch.setattr(lockdown, "home_locked", _hl)
    state = {"acct": dict(STAFF, status="active")}

    async def _acct(_u: str) -> Any:
        return state["acct"]
    monkeypatch.setattr(ws, "_account_of", _acct)
    await ws.handle_media("wx_li", "image", "MEDIA1")
    assert downloads == [] and sent[-1] == lockdown.LOCKED_STAFF_REPLY
    state["acct"] = dict(BOSS, status="active")
    await ws.handle_media("wx_boss", "image", "MEDIA2")
    assert downloads == ["MEDIA2"]                                                # 老板照常


async def test_锁定期间暂停定时群里冒泡与长期目标续跑(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma.agents.orchestrator import loose_ends, standup, team_pulse
    from poc_pharma.shared import goals, runtime_flags

    async def _hl() -> bool:
        return True
    monkeypatch.setattr(lockdown, "home_locked", _hl)
    monkeypatch.setattr(runtime_flags, "is_on", lambda name, default=None: True)
    monkeypatch.setattr(team_pulse, "_enabled", lambda: True)
    monkeypatch.setattr(loose_ends, "_enabled", lambda: True)
    from poc_pharma.shared import bg_quota

    async def _never(*_a: Any, **_k: Any) -> bool:
        raise AssertionError("锁着时不该走到后面")
    monkeypatch.setattr(bg_quota, "background_allowed", _never)
    assert await standup.run_morning_standup() is False
    assert await team_pulse.run_team_pulse("pm") is False
    assert await loose_ends.run_loose_ends("am") is False
    assert await goals.run_continuations() == 0


async def test_问答提议不了解锁和删除_页面按钮可以(env: dict[str, Any]) -> None:  # noqa: N802
    from poc_pharma import argus_actions_api as aa
    await _set_locked(env["r"])
    bad = await aa.propose(dict(BOSS), "unlock", {}, source="agent")
    assert bad.get("error") and "页上点按钮" in bad["error"]
    assert (await aa.propose(dict(BOSS), "purge", {"kind": "chat"}, source="agent")).get("error")
    assert (await aa.propose(dict(BOSS), "unlock", {}, source="page")).get("card")
    await _set_locked(env["r"], False)
    assert (await aa.propose(dict(BOSS), "lock", {}, source="agent")).get("card")


async def test_Y15_锁定话术按对方语言_确认页按浏览器语言(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    assert lockdown.locked_staff_reply_for("查下销售额") == lockdown.LOCKED_STAFF_REPLIES["zh"]
    assert lockdown.locked_staff_reply_for("check sales please") == lockdown.LOCKED_STAFF_REPLIES["en"]
    assert lockdown.locked_staff_reply_for("tolong semak jualan saya hari ini") == lockdown.LOCKED_STAFF_REPLIES["ms"]
    assert lockdown.locked_staff_reply("xx") == lockdown.LOCKED_STAFF_REPLIES["zh"]
    import time

    from poc_pharma.channels import bindings, router
    from poc_pharma.channels.base import InboundMessage

    async def _hl() -> bool:
        return True
    monkeypatch.setattr(lockdown, "home_locked", _hl)

    async def _lookup(_c: str, _s: str) -> Any:
        return dict(STAFF, status="active")
    monkeypatch.setattr(bindings, "lookup", _lookup)
    m = InboundMessage(channel="telegram", account="1", sender_id="5", conversation_id="5", text="check sales",
                       ts=time.time(), msg_id="m9", is_group=False)
    assert await router.staff_reply(m, "check sales") == lockdown.LOCKED_STAFF_REPLIES["en"]
    from poc_pharma.wecom import client as wc
    from poc_pharma.wecom import service as ws
    sent: list[str] = []

    async def _send(uid: str, text: str) -> bool:
        sent.append(text)
        return True
    monkeypatch.setattr(wc, "send_text", _send)

    async def _acct(_u: str) -> Any:
        return dict(STAFF, status="active")
    monkeypatch.setattr(ws, "_account_of", _acct)
    await ws._handle_text("wx_li", "check sales please")
    assert sent[-1] == lockdown.LOCKED_STAFF_REPLIES["en"]
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://lucia.example.com")
    text = await lockdown.feishu_propose(dict(BOSS), "lock", {})
    mm = re.search(r"/api/argus/confirm/([A-Za-z0-9_-]+)\?k=([A-Za-z0-9_-]+)", text)
    assert mm
    from poc_pharma import argus_actions_api as aa
    en = (await aa.argus_confirm_page(mm.group(1), k=mm.group(2), accept_language="en-US,en;q=0.9")).body.decode()
    assert "Please confirm" in en and "lock down the whole system" in en and 'lang="en"' in en
    ms = (await aa.argus_confirm_page(mm.group(1), k=mm.group(2), accept_language="ms-MY")).body.decode()
    assert "Sila sahkan" in ms
    gone = (await aa.argus_confirm_page("nope", k="x", accept_language="en")).body.decode()
    assert "Link expired" in gone


# ══════════ 确认页回执看成没成 / 三语飞书话术 / confirm·sahkan / 巡查与解锁竞态 ══════════
_CJK = re.compile(r"[一-鿿]")


def _link_of(text: str) -> tuple[str, str]:
    mm = re.search(r"/api/argus/confirm/([A-Za-z0-9_-]+)\?k=([A-Za-z0-9_-]+)", text)
    assert mm, text
    return mm.group(1), mm.group(2)


def _p_texts(body: str) -> list[str]:
    import html as _html
    return [_html.unescape(x) for x in re.findall(r"<(?:h1|p)>(.*?)</(?:h1|p)>", body, re.S)]


async def test_终审_确认页_失败不说已执行_英马给原因(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    """原来英 / 马确认页不看执行结果一律写「Done: …」——失败也说成已执行。"""
    from poc_pharma import argus_actions_api as aa
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://lucia.example.com")

    async def _kick_fail(user: dict[str, Any], **_: Any) -> dict[str, Any]:
        return {"ok": False, "error": "没找到这位员工（只能处理本企业的账号）。"}

    async def _kick_fail2(user: dict[str, Any], **_: Any) -> dict[str, Any]:
        return {"ok": False, "error": "某个以后才加的中文原因。"}
    # 执行那一刻对象已不在（如员工刚被删）：发起时找得到、执行时 kick 回失败
    monkeypatch.setattr(lockdown, "kick", _kick_fail)
    cid, key = _link_of(await lockdown.feishu_propose(dict(BOSS), "kick", {"target_uid": 9}))
    en = (await aa.argus_confirm_submit(cid, k=key, action="confirm", accept_language="en-US")).body.decode()
    ps = _p_texts(en)
    assert ps[0] == "Not done" and ps[1].startswith("Couldn't find this employee"), ps
    assert "Done:" not in en and not _CJK.search(" ".join(ps)), ps
    assert (await aa.argus_confirm_submit(cid, k=key, action="confirm")).status_code == 410       # 一次性照旧
    # 马来文 + 认不出的失败原因 → 「Tidak dilaksanakan」+ 一句没执行（不把中文原因硬塞给他）
    monkeypatch.setattr(lockdown, "kick", _kick_fail2)
    cid, key = _link_of(await lockdown.feishu_propose(dict(BOSS), "kick", {"target_uid": 9}))
    ms = _p_texts((await aa.argus_confirm_submit(cid, k=key, action="confirm", accept_language="ms-MY")).body.decode())
    assert ms[0] == "Tidak dilaksanakan" and ms[1] == lockdown.fs_text("not_done", "ms") and not _CJK.search(ms[1])
    # 中文：没有执行 + 中文原因
    monkeypatch.setattr(lockdown, "kick", _kick_fail)
    cid, key = _link_of(await lockdown.feishu_propose(dict(BOSS), "kick", {"target_uid": 9}))
    zh = _p_texts((await aa.argus_confirm_submit(cid, k=key, action="confirm")).body.decode())
    assert zh[0] == "没有执行" and zh[1] == "没找到这位员工（只能处理本企业的账号）。", zh


async def test_终审_确认页_成功回执按页面语言_时间按应用时区(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from pathlib import Path

    from poc_pharma import argus_actions_api as aa
    from poc_pharma.shared import clock
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://lucia.example.com")
    monkeypatch.setenv("APP_TIMEZONE", "Pacific/Kiritimati")                     # UTC+14：与容器本地时区一定不同
    await _seed_session(env["r"], 9, "tok_li", DEV_STAFF)
    cid, key = _link_of(await lockdown.feishu_propose(dict(BOSS), "kick", {"target_uid": 9}))
    before = clock.now_local().strftime("%H:%M")
    body = (await aa.argus_confirm_submit(cid, k=key, action="confirm", accept_language="en")).body.decode()
    after = clock.now_local().strftime("%H:%M")
    ps = _p_texts(body)
    assert ps[0] == "Done" and ps[1].startswith("小李 has been signed out on all devices (1 sessions)"), ps
    assert ps[2] in (f"Time: {before}", f"Time: {after}"), ps
    cid, key = _link_of(await lockdown.feishu_propose(dict(BOSS), "lock", {}))
    ms = _p_texts((await aa.argus_confirm_submit(cid, k=key, action="confirm", accept_language="ms")).body.decode())
    assert ms[0] == "Selesai" and ms[1].startswith("Sistem kini dikunci.") and not _CJK.search(ms[1]), ms
    assert await lockdown.is_locked(1)
    src = Path(aa.__file__).read_text(encoding="utf-8")
    seg = src[src.index("async def argus_confirm_submit("):]
    assert "time.strftime('%H:%M')" not in seg and "clock.now_local()" in seg


async def test_终审_飞书确认_认confirm与sahkan_回话按那个词的语言(env: dict[str, Any]) -> None:  # noqa: N802
    text = await lockdown.feishu_propose(dict(BOSS), "lock", {}, lang="en")
    assert text.startswith("[Please confirm] Do you want to lock down the whole system") and not _CJK.search(text)
    code = re.search(r'reply "confirm (\d{6})"', text).group(1)   # type: ignore[union-attr]
    wrong = "000000" if code != "000000" else "111111"
    assert await lockdown.feishu_confirm(dict(BOSS), f"Confirm {wrong}") == lockdown.fs_text("wrong_code", "en")
    assert not await lockdown.is_locked(1)
    done = await lockdown.feishu_confirm(dict(BOSS), f"CONFIRM: {code}")
    assert done and done.startswith("The system is now locked down.") and not _CJK.search(done)
    assert await lockdown.is_locked(1)
    assert await lockdown.feishu_confirm(dict(BOSS), f"confirm {code}") == lockdown.fs_text("no_pending", "en")
    await lockdown.unlock(dict(BOSS), channel="dashboard")
    # 马来文：没给 lang → 按老板最近跟 Argus 说话的语言
    await env["r"].set("argus:boss_lang:7", "ms")
    text = await lockdown.feishu_propose(dict(BOSS), "kick", {"target_uid": 9})
    assert text.startswith("[Sila sahkan] Adakah anda mahu log keluar 小李 pada semua peranti?"), text
    code = re.search(r'balas sahaja "sahkan (\d{6})"|balas "sahkan (\d{6})"', text)   # type: ignore[assignment]
    assert code
    num = code.group(1) or code.group(2)
    done = await lockdown.feishu_confirm(dict(BOSS), f"sahkan {num}")
    assert done and done.startswith("小李 telah dilog keluar pada semua peranti"), done
    # 中文照旧
    assert "确认 " in await lockdown.feishu_propose(dict(BOSS), "lock", {}, lang="zh")
    # 不是口令的照常问答
    for t in ("confirm it 123456", "confirm 12345", "sahkan", "please confirm 123456"):
        assert await lockdown.feishu_confirm(dict(BOSS), t) is None, t


def test_终审_确认口令正则_认三种词_大小写不敏感() -> None:  # noqa: N802
    ok = ("确认 123456", "确认锁定 123456", "确认：123456", "confirm 123456", "Confirm: 123456", "CONFIRM123456",
          "sahkan 123456", "Sahkan：123456", " sahkan 123456 。")
    for t in ok:
        assert lockdown._CONFIRM_RE.match(t), t
    for t in ("confirm 12345", "confirmed 123456", "确认一下 123456", "sahkan kod 123456", "123456"):
        assert not lockdown._CONFIRM_RE.match(t), t
    assert [lockdown.confirm_word_lang(w) for w in ("确认锁定", "CONFIRM", "Sahkan", "??")] == ["zh", "en", "ms", "zh"]


async def _pause_unlock_between_db_and_kv(r: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any, Any]:
    """让解锁停在「已写库（解锁）、还没删缓存库的键」那一刻——巡查最容易夹进来的地方。"""
    import asyncio
    wrote_off, resume = asyncio.Event(), asyncio.Event()
    real_delete = r.delete

    async def _slow_delete(*ks: str) -> int:
        if "lockdown" in ks and not resume.is_set():
            wrote_off.set()
            await resume.wait()
        return await real_delete(*ks)
    monkeypatch.setattr(r, "delete", _slow_delete)
    task = asyncio.create_task(lockdown.unlock(dict(BOSS), channel="dashboard"))
    await asyncio.wait_for(wrote_off.wait(), 2)
    return task, resume, asyncio


async def test_终审_巡查与解锁竞态_不把库改回锁着_不会重锁(env: dict[str, Any], ddb: _DurableDB, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    """解锁 = 先写库（解锁）→ 再删缓存库的键。巡查恰好夹在中间：读到「缓存库还锁着、库已解锁」。
    原来会把库改回锁着 → 5 分钟后下一趟按库重锁、全员重新登录、高危告警。"""
    from poc_pharma.shared import argus, webauth
    r = env["r"]
    assert (await lockdown.lock(dict(BOSS, dh=DEV_BOSS)))["ok"] and ddb.rows["local"]["locked"] is True
    task, resume, aio = await _pause_unlock_between_db_and_kv(r, monkeypatch)
    assert ddb.rows["local"]["locked"] is False and await r.get("lockdown")       # 正是那个夹缝
    ctx = await argus.make_ctx(1)
    assert await lockdown.integrity(ctx) == []
    assert ddb.rows["local"]["locked"] is False, "巡查不能把解锁刚写的那一行改回锁着"
    resume.set()
    assert (await aio.wait_for(task, 2))["ok"]
    # 解锁完成后下一趟巡查：不重锁、不告警、不让人重新登录
    await _seed_session(r, 9, "tok_after_unlock")
    lockdown.reset_cache()
    assert await lockdown.integrity(await argus.make_ctx(1)) == []
    assert await r.get("lockdown") is None and not await lockdown.is_locked(1)
    assert await r.get(f"{webauth._SESS_PREFIX}tok_after_unlock") is not None
    assert not any(e == "argus_lock_restored" for e, _ in env["audits"])


async def test_终审_上锁时库没写成_巡查只补记比这把锁旧的行(env: dict[str, Any], ddb: _DurableDB, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: N802
    from poc_pharma.shared import argus
    r = env["r"]
    assert (await lockdown.lock(dict(BOSS)))["ok"]
    assert (await lockdown.unlock(dict(BOSS), channel="dashboard"))["ok"]       # 库里留下一行「没锁」（旧）
    ddb.fail_write = True
    assert (await lockdown.lock(dict(BOSS)))["ok"]                               # 这次写库失败（缓存库这把锁照样管用）
    assert json.loads(await r.get("lockdown")).get("durable_pending") is True
    assert ddb.rows["local"]["locked"] is False
    ddb.fail_write = False
    ctx = await argus.make_ctx(1)
    assert await lockdown.integrity(ctx) == []
    assert ddb.rows["local"]["locked"] is True                                   # 旧行 → 补记成锁着
    # 同一把锁再解锁、巡查夹在中间：解锁写的行比这把锁新 → 不动
    task, resume, aio = await _pause_unlock_between_db_and_kv(r, monkeypatch)
    assert json.loads(await r.get("lockdown")).get("durable_pending") is True
    assert await lockdown.integrity(ctx) == []
    assert ddb.rows["local"]["locked"] is False
    resume.set()
    assert (await aio.wait_for(task, 2))["ok"]
    lockdown.reset_cache()
    assert await lockdown.integrity(ctx) == [] and not await lockdown.is_locked(1)


async def test_终审_升级前的锁_库里没这一行才插_有行不盖(env: dict[str, Any], ddb: _DurableDB) -> None:  # noqa: N802
    from poc_pharma.shared import argus
    r = env["r"]
    await r.set("lockdown", json.dumps({"on": True, "since": 5.0, "by_uid": 7, "channel": "dashboard"}))
    ctx = await argus.make_ctx(1)
    assert await lockdown.integrity(ctx) == [] and ddb.rows["local"]["locked"] is True   # 没这一行 → 补记
    ddb.rows["local"] = {"locked": False, "since": None, "by_uid": 7, "channel": "dashboard", "updated": time.time()}
    assert await lockdown.integrity(ctx) == [] and ddb.rows["local"]["locked"] is False  # 有行（解锁写的）→ 不盖
