"""账户安全行为锁：全部退出后旧令牌失效、会话列表只看到自己的、受信任设备开关下新设备被拦与放行、确认链接一次有效、删除账
户老板被拒/员工走老板确认。

真库真 Redis 的端到端（65 项）在开发机 scratch 库跑过；这里用内存 Redis +函数级替身，锁住判定逻辑，CI 不依赖
Postgres/Redis。
"""
from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest

from poc_pharma.shared import account_lifecycle, account_security, webauth
from poc_pharma.tests.unit.patrol_fake_redis import FakeRedis


@pytest.fixture
def fr(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    r = FakeRedis()

    async def _gr() -> FakeRedis:
        return r
    monkeypatch.setattr(webauth, "_get_redis", _gr)
    return r


U2 = {"user_id": 2, "account": "13800000002", "role": "sales", "name": "陈晓", "enterprise_id": 1}
U3 = {"user_id": 3, "account": "13800000003", "role": "sales", "name": "李四", "enterprise_id": 1}
WIN = {"user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130.0 Safari/537.36",
       "cf-ipcountry": "SG", "cf-ipcity": "Singapore", "cf-ray": "8f0e-SIN", "cf-connecting-ip": "203.0.113.5"}


# ── 会话台账 ────────────────────────────────────────────────────────────────


async def _login(user: dict[str, Any], headers: dict[str, str] | None = None) -> str:
    did = account_security.new_device_id()
    tok = await webauth.create_session(user, extra={"dh": account_security.device_hash(did), "role": "boss"})
    c = account_security.describe_client((headers or WIN).get("user-agent"))
    await account_security.register_session(user, tok, account_security.device_hash(did), c,
                                            account_security.describe_location(headers or WIN))
    return tok


async def test_create_session_extra_只收白名单键(fr: FakeRedis) -> None:
    tok = await _login(U2)
    sess = await webauth.get_session(tok)
    assert sess and sess["role"] == "sales" and sess.get("dh") and sess.get("created_at")


async def test_全部退出_所有旧令牌失效_含功能上线前的老会话(fr: FakeRedis) -> None:
    t1 = await _login(U2)
    t2 = await _login(U2)
    legacy = "legacy-token-xyz"
    await fr.set(f"sess:{legacy}", json.dumps({"user_id": 2, "role": "sales"}))   # 老会话：无 created_at、不在台账
    other = await _login(U3)
    n = await account_security.revoke_all(2)
    assert n == 2
    for t in (t1, t2, legacy):
        assert await webauth.get_session(t) is None
    assert await webauth.get_session(other) is not None   # 别人的会话不受影响
    t_new = await _login(U2)
    assert await webauth.get_session(t_new) is not None   # 退出后重新登录照常


async def test_会话列表_只看到自己的_当前置顶(fr: FakeRedis) -> None:
    t1 = await _login(U2)
    await _login(U2, {"user-agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) CriOS/130 Mobile Safari/604.1"})
    await _login(U3)
    rows = await account_security.list_sessions(2, t1)
    assert len(rows) == 2 and rows[0]["current"] is True
    assert {r["label"] for r in rows} == {"Chrome（Windows）", "Chrome（iOS）"}
    assert "tok" not in json.dumps(rows) and all("token" not in r for r in rows)   # 令牌绝不下发
    assert rows[0]["location"] == "Singapore · 新加坡"
    assert len(await account_security.list_sessions(3)) == 1


async def test_单个退出_别人的sid无效_过期的自动清掉(fr: FakeRedis) -> None:
    t1 = await _login(U2)
    t3 = await _login(U3)
    sid3 = webauth.session_sid(t3)
    assert await account_security.revoke_one(2, sid3) is False     # 拿别人的 sid 退不掉
    assert await webauth.get_session(t3) is not None
    assert await account_security.revoke_one(2, webauth.session_sid(t1)) is True
    assert await webauth.get_session(t1) is None
    t4 = await _login(U2)
    await fr.delete(f"sess:{t4}")                                    # 会话自然过期
    assert await account_security.list_sessions(2) == []


async def test_登出_顺手摘台账(fr: FakeRedis) -> None:
    t1 = await _login(U2)
    await webauth.revoke_session(t1)
    assert await fr.hget("qk_usess:2", webauth.session_sid(t1)) is None


async def test_最近活动_每分钟最多写一次(fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    t1 = await _login(U2)
    sess = await webauth.get_session(t1)
    assert sess is not None
    monkeypatch.setattr(account_security, "_spawn", lambda coro: coro.close())
    sid = webauth.session_sid(t1)
    before = json.loads(await fr.hget("qk_usess:2", sid))["last"]
    await account_security.touch(t1, sess)
    after = json.loads(await fr.hget("qk_usess:2", sid))["last"]
    assert after >= before
    await fr.hset("qk_usess:2", sid, json.dumps({**json.loads(await fr.hget("qk_usess:2", sid)), "last": 1.0}))
    await account_security.touch(t1, sess)   # 一分钟内第二次 → 不写
    assert json.loads(await fr.hget("qk_usess:2", sid))["last"] == 1.0


# ── 设备/位置描述（只用 Cloudflare 头·不调第三方）───────────────────────────


def test_设备描述() -> None:
    d = account_security.describe_client
    assert d("Mozilla/5.0 (Windows NT 10.0) AppleWebKit Chrome/130 Electron/33.0 Safari")["label"] == "Lucia 桌面端（Windows）"
    assert d("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) frontend/1.3.69 Electron/33")["client"] == "desktop"
    assert d("Mozilla/5.0 (Windows NT 10.0) Chrome/130 Safari/537 Edg/130")["browser"] == "Edge"
    assert d("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Version/17 Mobile Safari/604")["label"] == "Safari（iOS）"
    assert d("Mozilla/5.0 (Linux; Android 14) Chrome/130 Mobile MicroMessenger/8")["label"] == "微信（Android）"
    assert d("")["label"] == "浏览器（未知系统）"


def test_位置只读CF头_取不到写未知() -> None:
    loc = account_security.describe_location
    cf = {"cf-ray": "8f0e-SIN", "cf-connecting-ip": "203.0.113.5"}   # 只在确实经过 Cloudflare 时采信
    assert loc({**cf, "cf-ipcountry": "MY"})["text"] == "马来西亚"
    assert loc({**cf, "cf-ipcountry": "CN", "cf-ipcity": "Shanghai"})["text"] == "Shanghai · 中国"
    assert loc({**cf, "cf-ipcountry": "XX"})["text"] == "未知"
    assert loc({})["text"] == "未知"
    assert "<" not in loc({**cf, "cf-ipcity": "<b>"})["text"]
    assert loc({"cf-ipcountry": "CN", "cf-ipcity": "Shanghai"})["text"] == "未知"   # 直连伪造的头不认
    assert "http" not in loc({**cf, "cf-ipcity": "Evil https://x.y 点这里"})["city"]
    from pathlib import Path
    src = Path(account_security.__file__).read_text(encoding="utf-8")
    assert "ipinfo" not in src and "ip-api" not in src and "geoip" not in src.lower()


# ── 受信任设备：新设备被拦与放行 ─────────────────────────────────────────────


@pytest.fixture
def devices(monkeypatch: pytest.MonkeyPatch, fr: FakeRedis) -> dict[str, Any]:
    st: dict[str, Any] = {"required": False, "forced": False, "trusted": set(), "known": set(), "others": 1, "bind": {"feishu": False, "wecom": False,
                          "_open_id": "", "_wecom": ""}, "dm": []}

    async def personal_required(uid: int) -> bool:
        return bool(st["required"])

    async def is_trusted(uid: int, dh: str) -> bool:
        return (uid, dh) in st["trusted"]

    async def device_state(uid: int, dh: str) -> str:
        if (uid, dh) in st["trusted"]:
            return "trusted"
        return "known" if (uid, dh) in st["known"] else "unknown"

    async def device_count(uid: int) -> int:
        return len({d for u, d in st["trusted"] | st["known"] if u == uid}) + int(st["others"])

    async def has_trusted(uid: int) -> bool:
        return any(u == uid for u, _ in st["trusted"])

    async def mark_trusted(uid: int, eid: Any, dh: str, client: Any = None) -> None:
        st["trusted"].add((uid, dh))

    async def bindings(uid: int) -> dict[str, Any]:
        return dict(st["bind"])

    async def dm(bind: dict[str, Any], text: str) -> bool:
        st["dm"].append(text)
        return bool(bind.get("_open_id") or bind.get("_wecom"))
    monkeypatch.setattr(account_security, "personal_required", personal_required)
    monkeypatch.setattr(account_security, "enterprise_forced", lambda eid: bool(st["forced"]))
    monkeypatch.setattr(account_security, "is_trusted", is_trusted)
    monkeypatch.setattr(account_security, "device_state", device_state)
    monkeypatch.setattr(account_security, "device_count", device_count)
    monkeypatch.setattr(account_security, "has_trusted", has_trusted)
    monkeypatch.setattr(account_security, "mark_trusted", mark_trusted)
    monkeypatch.setattr(account_security, "bindings", bindings)
    monkeypatch.setattr(account_security, "_dm", dm)
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://app.example.com")
    return st


async def test_没开要求_新设备照常放行(devices: dict[str, Any]) -> None:
    did = await account_security.login_gate(U2, None, WIN)
    assert account_security.valid_device_id(did)


async def test_开了要求_新设备被拦_受信任设备允许后放行并记为受信任(devices: dict[str, Any]) -> None:
    devices["required"] = True
    trusted_did = account_security.new_device_id()
    devices["trusted"].add((2, account_security.device_hash(trusted_did)))
    new_did = account_security.new_device_id()
    with pytest.raises(account_security.DeviceVerifyRequired) as ei:
        await account_security.login_gate(U2, new_did, WIN)
    assert ei.value.message == account_security.MSG_VERIFY
    assert ei.value.set_cookie.startswith(f"qk_did={new_did};") and "HttpOnly" in ei.value.set_cookie
    pend = await account_security.pending_challenges(2)
    assert len(pend) == 1 and pend[0]["label"] == "Chrome（Windows）"
    assert await account_security.pending_challenges(3) == []     # 别人看不到
    # 再点登录：仍拦，且不重复建单
    with pytest.raises(account_security.DeviceVerifyRequired):
        await account_security.login_gate(U2, new_did, WIN)
    assert len(await account_security.pending_challenges(2)) == 1
    # 未受信的设备（含新设备自己）批不了
    assert await account_security.decide_challenge(2, pend[0]["id"], True, account_security.device_hash(new_did)) == "untrusted"
    assert await account_security.decide_challenge(2, pend[0]["id"], True, "") == "untrusted"
    # 别人批不了
    assert await account_security.decide_challenge(3, pend[0]["id"], True, account_security.device_hash(trusted_did)) == "not_found"
    assert await account_security.decide_challenge(2, pend[0]["id"], True, account_security.device_hash(trusted_did)) == "ok"
    assert await account_security.login_gate(U2, new_did, WIN) == new_did
    assert (2, account_security.device_hash(new_did)) in devices["trusted"]
    assert await account_security.pending_challenges(2) == []


async def test_拒绝后_该设备登录提示已拒绝(devices: dict[str, Any]) -> None:
    devices["required"] = True
    t_did = account_security.new_device_id()
    devices["trusted"].add((2, account_security.device_hash(t_did)))
    n_did = account_security.new_device_id()
    with pytest.raises(account_security.DeviceVerifyRequired):
        await account_security.login_gate(U2, n_did, WIN)
    cid = (await account_security.pending_challenges(2))[0]["id"]
    assert await account_security.decide_challenge(2, cid, False, account_security.device_hash(t_did)) == "ok"
    with pytest.raises(account_security.DeviceVerifyRequired) as ei:
        await account_security.login_gate(U2, n_did, WIN)
    assert ei.value.message == account_security.MSG_DENIED


async def test_没有任何确认渠道_诚实告知(devices: dict[str, Any]) -> None:
    devices["required"] = True
    with pytest.raises(account_security.DeviceVerifyRequired) as ei:
        await account_security.login_gate(U2, account_security.new_device_id(), WIN)
    assert ei.value.message == account_security.MSG_NO_CHANNEL


async def test_企业强制开启_员工新设备也被拦(devices: dict[str, Any]) -> None:
    devices["forced"] = True
    with pytest.raises(account_security.DeviceVerifyRequired):
        await account_security.login_gate(U2, account_security.new_device_id(), WIN)


async def test_第一台设备直接放行_移出受信任的旧设备要确认(devices: dict[str, Any]) -> None:
    devices["forced"] = True
    devices["others"] = 0                      # 新员工：从没登记过任何设备
    did = account_security.new_device_id()
    assert await account_security.login_gate(U2, did, WIN) == did
    devices["others"] = 1
    old = account_security.new_device_id()
    devices["known"].add((2, account_security.device_hash(old)))   # 登记过、被本人移出受信任
    with pytest.raises(account_security.DeviceVerifyRequired):
        await account_security.login_gate(U2, old, WIN)


async def test_飞书确认链接_一次有效_错密钥无效_GET不改状态(devices: dict[str, Any],
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    devices["required"] = True
    devices["bind"] = {"feishu": True, "wecom": False, "_open_id": "ou_me", "_wecom": ""}
    got: dict[str, str] = {}
    real = account_security._approve_link

    def cap(cid: str, key: str) -> str:
        got["c"], got["k"] = cid, key
        return real(cid, key)
    monkeypatch.setattr(account_security, "_approve_link", cap)
    did = account_security.new_device_id()
    with pytest.raises(account_security.DeviceVerifyRequired) as ei:
        await account_security.login_gate(U2, did, WIN)
    assert ei.value.message == account_security.MSG_VERIFY      # 有飞书=可确认
    assert devices["dm"] and "https://app.example.com/api/auth/device/approve?c=" in devices["dm"][0]
    raw = await account_security._redis()
    stored = json.loads(await raw.get(f"qk_lchal:{got['c']}"))
    assert got["k"] not in json.dumps(stored)                     # 链接密钥只存哈希
    assert await account_security.peek_link(got["c"], got["k"]) is not None
    assert await account_security.peek_link(got["c"], got["k"]) is not None   # GET 看几次都不改状态
    assert await account_security.decide_by_link(got["c"], "wrong", True) == "invalid"
    assert await account_security.decide_by_link(got["c"], got["k"], True) == "ok"
    assert await account_security.decide_by_link(got["c"], got["k"], True) == "invalid"   # 一次有效
    assert await account_security.login_gate(U2, did, WIN) == did


async def test_确认请求每人最多5个_防刷(devices: dict[str, Any]) -> None:
    devices["required"] = True
    for _ in range(7):
        with pytest.raises(account_security.DeviceVerifyRequired):
            await account_security.login_gate(U2, account_security.new_device_id(), WIN)
    assert len(await account_security.pending_challenges(2)) == 5


async def test_新设备登录提醒_首次登录不提醒(fr: FakeRedis, monkeypatch: pytest.MonkeyPatch) -> None:
    seq = iter([(True, False), (True, True), (False, True)])

    async def upsert(uid: int, eid: Any, dh: str, client: Any) -> tuple[bool, bool]:
        return next(seq)
    monkeypatch.setattr(account_security, "upsert_device", upsert)
    monkeypatch.setattr(account_security, "_spawn", lambda coro: coro.close())
    for _ in range(3):
        tok = await webauth.create_session(U2)
        await account_security.on_login_success(U2, tok, account_security.new_device_id(), WIN)
    notes = await account_security.list_notices(2)
    assert [n["kind"] for n in notes] == ["new_device"]
    assert "Chrome（Windows）" in notes[0]["text"] and "Singapore" in notes[0]["text"]
    assert len(await account_security.list_notices(2, unread_only=True)) == 1
    await account_security.mark_notices_read(2)
    assert await account_security.list_notices(2, unread_only=True) == []


def test_登录端点_428在发会话之前_设备号进会话() -> None:
    from pathlib import Path
    src = (Path(webauth.__file__).resolve().parents[1] / "dashboard_api.py").read_text(encoding="utf-8")
    seg = src[src.index("async def auth_login"):src.index('@router.post("/api/auth/logout")')]
    i_gate = seg.index("_acs.login_gate(")
    i_sess = seg.index("webauth.create_session(user, extra={\"dh\": _acs.device_hash(_did)})")
    assert i_gate < i_sess
    assert "status_code=428" in seg and "status_code=503" in seg
    assert seg.index('if user.get("status") == "pending"') < i_gate   # 状态闸在前：待审批员工不触发确认


def test_鉴权依赖_每请求顺手记最近活动() -> None:
    from pathlib import Path
    src = (Path(webauth.__file__).resolve().parents[1] / "dashboard_api.py").read_text(encoding="utf-8")
    seg = src[src.index("async def current_user"):src.index("def _require_role")]
    assert "await _acs.touch(tok, sess)" in seg


# ── 删除账户 ────────────────────────────────────────────────────────────────


async def test_删除账户_老板被拒_账户名不符被拒(monkeypatch: pytest.MonkeyPatch) -> None:
    boss = {**U2, "role": "boss"}
    assert account_lifecycle.delete_block_reason(boss) == account_lifecycle.BOSS_BLOCK
    with pytest.raises(PermissionError, match="服务商"):
        await account_lifecycle.request_deletion(boss, boss["account"])
    with pytest.raises(PermissionError):
        await account_lifecycle.request_deletion({"role": "boss", "legacy": True}, "")
    with pytest.raises(ValueError, match="不一致"):
        await account_lifecycle.request_deletion(U2, "13800000009")


async def test_删除账户_员工走老板审批单(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import approval_gate
    sub = AsyncMock(return_value=42)
    monkeypatch.setattr(approval_gate, "submit", sub)
    assert await account_lifecycle.request_deletion(U2, "13800000002") == 42
    chat_id, agent, task, reason = sub.call_args.args
    assert chat_id == "dash:1:acctdel-2" and agent == "account" and "删除账户" in reason
    assert "13800000002" not in task and "138****0002" in task   # 审批单里账户名脱敏
    assert account_lifecycle._uid_from_chat(chat_id) == 2
    assert account_lifecycle._uid_from_chat("acctdel:7") == 7


async def test_删除账户_批准才执行_驳回不删(monkeypatch: pytest.MonkeyPatch) -> None:
    ex = AsyncMock(return_value=True)
    monkeypatch.setattr(account_lifecycle, "execute_deletion", ex)
    from poc_pharma.shared import secretary_outbox
    monkeypatch.setattr(secretary_outbox, "notify_secretary", AsyncMock(return_value=True))
    row = {"agent": "account", "chat_id": "dash:1:acctdel-2", "ticket_id": 42, "enterprise_id": 1}
    await account_lifecycle.on_decided(row, approved=False, by="老板")
    ex.assert_not_called()
    await account_lifecycle.on_decided({**row, "agent": "sales"}, approved=True, by="老板")
    ex.assert_not_called()
    await account_lifecycle.on_decided(row, approved=True, by="老板")
    ex.assert_awaited_once_with(2)


class _DelConn:
    def __init__(self, role: str) -> None:
        self.role = role
        self.sql: list[str] = []

    async def execute(self, q: str, *a: Any) -> str:
        self.sql.append(q)
        return "OK"

    async def fetch(self, q: str, *a: Any) -> list[dict[str, str]]:
        return [{"column_name": c} for c in ("account", "feishu_open_id", "wecom_userid", "id_card_hash", "verified")]

    async def fetchrow(self, q: str, *a: Any) -> dict[str, Any]:
        return {"user_id": a[0], "role": self.role}

    def transaction(self) -> Any:
        class _T:
            async def __aenter__(self) -> None:
                return None

            async def __aexit__(self, *e: Any) -> bool:
                return False
        return _T()


async def test_执行删除_老板账号二次拦截_员工去标识(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import asynccontextmanager

    from poc_pharma.db import db_client
    from poc_pharma.shared import user_profile
    holder: dict[str, Any] = {}

    @asynccontextmanager
    async def fake_conn(dsn: Any = None):
        yield holder["c"]
    monkeypatch.setattr(db_client, "get_connection", fake_conn)
    monkeypatch.setattr(user_profile, "_DDL_DONE", True)
    monkeypatch.setattr(account_security, "_DDL_DONE", True)
    forget = AsyncMock()
    monkeypatch.setattr(account_security, "forget_user", forget)
    holder["c"] = _DelConn("boss")
    assert await account_lifecycle.execute_deletion(1) is False
    forget.assert_not_called()
    holder["c"] = _DelConn("sales")
    assert await account_lifecycle.execute_deletion(2) is True
    joined = "\n".join(holder["c"].sql)
    assert "DELETE FROM user_avatars" in joined and "personal_instructions=''" in joined
    assert "DELETE FROM user_devices" in joined and "DELETE FROM user_conversations" in joined
    upd = [q for q in holder["c"].sql if q.startswith("UPDATE app_users SET account=$2")][0]
    for frag in ("name='已删除成员'", "status='disabled'", "feishu_open_id=''", "wecom_userid=''", "id_card_hash=''"):
        assert frag in upd
    assert "whatsapp_id" not in upd   # 老库没这列就不碰（按 information_schema 现查）
    forget.assert_awaited_once_with(2)


def test_审批门_账户单走删除钩子_不走续办回执() -> None:
    from pathlib import Path

    from poc_pharma.shared import approval_gate
    src = Path(approval_gate.__file__).read_text(encoding="utf-8")
    dec = src[src.index("async def decide("):]
    assert "account_lifecycle.on_decided(dict(row), approved=approved, by=by)" in dec
    nr = src[src.index("async def notify_requester("):src.index("async def decide(")]
    assert nr.index('== "account"') < nr.index("resume_after_approval")


async def test_审批门_账户单回执直接返回(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import approval_gate
    res = AsyncMock()
    monkeypatch.setattr(approval_gate, "resume_after_approval", res)
    assert await approval_gate.notify_requester({"agent": "account", "chat_id": "dash:1:acctdel-2"},
                                                approved=True, by="老板") is True
    res.assert_not_called()


# ── 企业开关 ────────────────────────────────────────────────────────────────


def test_受信任设备总开关_进面板白名单_默认关() -> None:
    from poc_pharma.shared import runtime_flags
    assert "FF_TRUSTED_DEVICES" in runtime_flags.TOGGLEABLE
    assert "FF_TRUSTED_DEVICES" not in runtime_flags._DEFAULT_ON


def test_is_on_for_不污染请求上下文(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import runtime_flags
    monkeypatch.setitem(runtime_flags._ECACHE, (9, "FF_TRUSTED_DEVICES"), True)
    runtime_flags.set_request_eid(None)
    assert runtime_flags.is_on_for(9, "FF_TRUSTED_DEVICES", default=False) is True
    assert runtime_flags.is_on_for(8, "FF_TRUSTED_DEVICES", default=False) is False
    assert runtime_flags._current_eid.get() is None
