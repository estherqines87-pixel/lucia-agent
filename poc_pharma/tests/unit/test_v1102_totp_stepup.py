"""二次验证 + 高危操作再验身（之一）行为锁。

TOTP 向量按 RFC 6238 附录 B；窗口 ±1 步；防重放；5 次锁 15 分钟；恢复码一次性；密钥没钥匙拒开、落库必加密；
step-up 10 分钟窗 + 每个高危端点挂再验身依赖 + 验过放行；登录第二步 428 形状；老板强制策略（多租户覆盖层）；
会话「须先去开启」只放行账户分区；迁移/基线/代码 DDL 三保险；前端 withReauth 统一接法。内存 Redis + 函数级替身，
CI 不依赖 Postgres/Redis。
"""
from __future__ import annotations

import base64
import inspect
import json
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException

from poc_pharma.shared import field_crypto, runtime_flags, second_factor, stepup, totp, webauth
from poc_pharma.tests.unit.patrol_fake_redis import FakeRedis

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "poc_pharma"
FE = ROOT / "frontend" / "src"


# ── 替身 ─────────────────────────────────────────────────────────────────────
@pytest.fixture
def fr(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    r = FakeRedis()

    async def _gr() -> FakeRedis:
        return r
    monkeypatch.setattr(webauth, "_get_redis", _gr)
    return r


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> dict[int, dict[str, Any]]:
    """user_second_factor 的内存版（_save 的列白名单照样校验）。"""
    rows: dict[int, dict[str, Any]] = {}

    async def _load(uid: int) -> dict[str, Any] | None:
        return dict(rows[uid]) if uid in rows else None

    async def _save(uid: int, eid: Any, fields: dict[str, Any]) -> None:
        bad = [k for k in fields if k not in second_factor._COLUMNS]
        assert not bad, bad
        row = rows.setdefault(uid, {"user_id": uid, "enterprise_id": eid, "secret_enc": "", "enabled": False,
                                    "pending_secret_enc": "", "pending_at": None, "confirmed_at": None,
                                    "recovery_hashes": "[]", "last_step": 0})
        row.update(fields)
        row["enterprise_id"] = eid

    async def _delete(uid: int) -> None:
        rows.pop(uid, None)
    monkeypatch.setattr(second_factor, "_load", _load)
    monkeypatch.setattr(second_factor, "_save", _save)
    monkeypatch.setattr(second_factor, "_delete", _delete)
    return rows


@pytest.fixture
def enc_key(monkeypatch: pytest.MonkeyPatch) -> str:
    from cryptography.fernet import Fernet
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("CONVO_ENC_KEY", key)
    field_crypto._reset_for_test()
    yield key
    field_crypto._reset_for_test()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """可拨的钟：只接管 TOTP 的「现在是第几步」，不碰全局 time。"""
    now = [1_700_000_010.0]

    def _counter_at(ts: float | None = None, step: int = totp.STEP) -> int:
        return int((now[0] if ts is None else ts) // step)
    monkeypatch.setattr(totp, "counter_at", _counter_at)
    return now


@pytest.fixture
def quiet_notify(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import account_security
    monkeypatch.setattr(account_security, "_spawn", lambda coro: coro.close())


BOSS = {"user_id": 5, "account": "boss@x.com", "role": "boss", "name": "老板", "enterprise_id": 7}
MGR = {"user_id": 6, "account": "mgr@x.com", "role": "manager", "name": "经理", "enterprise_id": 7}
SALES = {"user_id": 8, "account": "13800000008", "role": "sales", "name": "陈晓", "enterprise_id": 7}


async def _enable(uid: int, user: dict[str, Any], clock: list[float]) -> tuple[str, list[str]]:
    info = await second_factor.begin_setup(uid, user["enterprise_id"], user["account"], role=user["role"])
    secret = info["secret"].replace(" ", "")
    codes = await second_factor.confirm_setup(uid, user["enterprise_id"], totp.totp(secret, clock[0]))
    return secret, codes


# ── 1. 算法：RFC 6238 附录 B 向量 ───────────────────────────────────────────
def test_rfc6238_附录B向量_sha1_8位() -> None:
    secret = base64.b32encode(b"12345678901234567890").decode()
    for t_sec, expect in ((59, "94287082"), (1111111109, "07081804"), (1111111111, "14050471"),
                          (1234567890, "89005924"), (2000000000, "69279037"), (20000000000, "65353130")):
        assert totp.totp(secret, t_sec, digits=8) == expect
    # 6 位 = 8 位的后 6 位（同一截断·取模 10^6）
    assert totp.totp(secret, 59) == "287082"


def test_验码_30秒窗前后各一步_再远不认_输入可带空格横线() -> None:
    secret = totp.generate_secret()
    base = 1_699_999_980.0                      # 30 的整数倍
    code = totp.totp(secret, base)
    assert totp.verify(secret, code, ts=base) == int(base // 30)
    assert totp.verify(secret, code, ts=base + 30) == int(base // 30)    # 下一步仍认（+1）
    assert totp.verify(secret, code, ts=base - 30) == int(base // 30)    # 上一步仍认（-1）
    assert totp.verify(secret, code, ts=base + 60) is None               # ±2 不认
    assert totp.verify(secret, code[:3] + " " + code[3:], ts=base) is not None
    assert totp.verify(secret, code[:3] + "-" + code[3:], ts=base) is not None
    assert totp.verify(secret, "12345", ts=base) is None                 # 位数不对
    assert len(secret) == 32 and re.fullmatch(r"[A-Z2-7]+", secret)


def test_otpauth链接与手动输入密钥() -> None:
    uri = totp.otpauth_uri("JBSWY3DPEHPK3PXP", "boss@x.com")
    assert uri.startswith("otpauth://totp/Lucia%3Aboss%40x.com?secret=JBSWY3DPEHPK3PXP&issuer=Lucia")
    assert "algorithm=SHA1&digits=6&period=30" in uri
    assert totp.group_secret("JBSWY3DPEHPK3PXP") == "JBSW Y3DP EHPK 3PXP"
    assert totp.normalize_secret("jbsw y3dp-ehpk 3pxp") == "JBSWY3DPEHPK3PXP"


def test_恢复码_8个不重复_只存哈希_形状可辨() -> None:
    codes = totp.generate_recovery_codes()
    assert len(codes) == 8 == len(set(codes))
    for c in codes:
        assert re.fullmatch(r"[ABCDEFGHJKMNPQRSTUVWXYZ23456789]{4}-[ABCDEFGHJKMNPQRSTUVWXYZ23456789]{4}", c)
        assert totp.looks_like_recovery(c) and totp.looks_like_recovery(c.lower().replace("-", " "))
        assert totp.hash_recovery(c) == totp.hash_recovery(c.lower().replace("-", ""))
        assert c not in totp.hash_recovery(c)
    assert not totp.looks_like_recovery("123456")


# ── 2. 开启 / 确认 / 关闭 ───────────────────────────────────────────────────
async def test_没配加密钥匙_拒开(fr: FakeRedis, store: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CONVO_ENC_KEY", raising=False)
    field_crypto._reset_for_test()
    try:
        with pytest.raises(second_factor.SetupError, match="加密密钥"):
            await second_factor.begin_setup(5, 7, "boss@x.com", role="boss")
        assert 5 not in store
    finally:
        field_crypto._reset_for_test()


async def test_开启流程_密钥加密落库_输码确认才生效_恢复码只回一次只存哈希(
        fr: FakeRedis, store: dict, enc_key: str, clock: list[float], quiet_notify: None) -> None:
    from poc_pharma.shared import account_security
    info = await second_factor.begin_setup(5, 7, "boss@x.com", role="boss")
    assert info["otpauth"].startswith("otpauth://totp/") and "issuer=Lucia" in info["otpauth"]
    secret = info["secret"].replace(" ", "")
    assert store[5]["pending_secret_enc"].startswith("enc:v1:") and secret not in store[5]["pending_secret_enc"]
    assert store[5]["enabled"] is False
    assert (await second_factor.status(5))["pending"] is True
    with pytest.raises(second_factor.CodeError):
        await second_factor.confirm_setup(5, 7, "000000")
    assert store[5]["enabled"] is False                          # 错码不生效
    codes = await second_factor.confirm_setup(5, 7, totp.totp(secret, clock[0]))
    assert len(codes) == 8 and store[5]["enabled"] is True and store[5]["pending_secret_enc"] == ""
    hashes = json.loads(store[5]["recovery_hashes"])
    assert len(hashes) == 8 and not (set(codes) & set(hashes))     # 库里只有哈希
    assert store[5]["secret_enc"].startswith("enc:v1:")
    st = await second_factor.status(5)
    assert st["enabled"] and st["recovery_left"] == 8 and st["confirmed_at"]
    notes = await account_security.list_notices(5)
    assert [n["kind"] for n in notes] == ["twofa_on"] and "二次验证" in notes[0]["text"]
    with pytest.raises(second_factor.SetupError, match="已经开启"):
        await second_factor.begin_setup(5, 7, "boss@x.com", role="boss")


async def test_角色不符_拒开(fr: FakeRedis, store: dict, enc_key: str) -> None:
    with pytest.raises(second_factor.SetupError, match="管理员和经理"):
        await second_factor.begin_setup(8, 7, "13800000008", role="sales")


async def test_防重放_同一个码不许用两次_下一步的码可以(
        fr: FakeRedis, store: dict, enc_key: str, clock: list[float], quiet_notify: None) -> None:
    secret, _ = await _enable(5, BOSS, clock)
    code0 = totp.totp(secret, clock[0])
    with pytest.raises(second_factor.CodeError, match="刚用过"):   # 确认那一步已消费
        await second_factor.verify(5, code0)
    clock[0] += 30
    code1 = totp.totp(secret, clock[0])
    assert await second_factor.verify(5, code1) == "totp"
    with pytest.raises(second_factor.CodeError, match="刚用过"):
        await second_factor.verify(5, code1)
    with pytest.raises(second_factor.CodeError):                 # 回头用旧码也不行
        await second_factor.verify(5, code0)


async def test_五次错码锁十五分钟_锁着连对的码也不收(
        fr: FakeRedis, store: dict, enc_key: str, clock: list[float], quiet_notify: None) -> None:
    secret, _ = await _enable(5, BOSS, clock)
    for _ in range(4):
        with pytest.raises(second_factor.CodeError):
            await second_factor.verify(5, "000000")
    assert await fr.get("qk_2fa_fail:5") == "4" and not await fr.exists("qk_2fa_lock:5")
    with pytest.raises(second_factor.CodeError):
        await second_factor.verify(5, "000000")                  # 第 5 次 → 上锁
    assert await fr.exists("qk_2fa_lock:5") and 890 <= await fr.ttl("qk_2fa_lock:5") <= 900
    clock[0] += 30
    with pytest.raises(second_factor.LockedError):
        await second_factor.verify(5, totp.totp(secret, clock[0]))
    await fr.delete("qk_2fa_lock:5")                             # 到点解锁
    assert await second_factor.verify(5, totp.totp(secret, clock[0])) == "totp"
    assert await fr.get("qk_2fa_fail:5") is None                 # 对了清零
    assert second_factor.MAX_FAILS == 5 and second_factor.FAIL_WINDOW == 300 and second_factor.LOCK_SECONDS == 900


async def test_恢复码_一次性_用一个少一个_别人的不认(
        fr: FakeRedis, store: dict, enc_key: str, clock: list[float], quiet_notify: None) -> None:
    _, codes = await _enable(5, BOSS, clock)
    assert await second_factor.verify(5, codes[0].lower()) == "recovery"
    assert (await second_factor.status(5))["recovery_left"] == 7
    with pytest.raises(second_factor.CodeError):
        await second_factor.verify(5, codes[0])
    with pytest.raises(second_factor.CodeError):
        await second_factor.verify(5, "ZZZZ-ZZZZ")
    assert await second_factor.verify(5, codes[1].replace("-", " ")) == "recovery"


async def test_关闭要再验一次码_关后密钥恢复码清空(
        fr: FakeRedis, store: dict, enc_key: str, clock: list[float], quiet_notify: None) -> None:
    from poc_pharma.shared import account_security
    secret, codes = await _enable(5, BOSS, clock)
    with pytest.raises(second_factor.CodeError):
        await second_factor.disable(5, 7, "000000")
    assert store[5]["enabled"] is True
    clock[0] += 30
    await second_factor.disable(5, 7, totp.totp(secret, clock[0]))
    assert store[5]["enabled"] is False and store[5]["secret_enc"] == "" and store[5]["recovery_hashes"] == "[]"
    assert await second_factor.is_enabled(5) is False
    assert [n["kind"] for n in await account_security.list_notices(5)] == ["twofa_off", "twofa_on"]
    with pytest.raises(second_factor.SetupError, match="尚未开启"):
        await second_factor.disable(5, 7, codes[0])


async def test_待确认密钥十五分钟过期(fr: FakeRedis, store: dict, enc_key: str, clock: list[float]) -> None:
    info = await second_factor.begin_setup(5, 7, "boss@x.com", role="boss")
    store[5]["pending_at"] = datetime.now(UTC) - timedelta(seconds=second_factor.PENDING_TTL + 5)
    with pytest.raises(second_factor.SetupError, match="超时"):
        await second_factor.confirm_setup(5, 7, totp.totp(info["secret"].replace(" ", ""), clock[0]))
    assert (await second_factor.status(5))["pending"] is False


async def test_钥匙换了_验证器码一律不过_恢复码仍可用(
        fr: FakeRedis, store: dict, enc_key: str, clock: list[float], quiet_notify: None,
        monkeypatch: pytest.MonkeyPatch) -> None:
    secret, codes = await _enable(5, BOSS, clock)
    from cryptography.fernet import Fernet
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    clock[0] += 30
    with pytest.raises(second_factor.CodeError):
        await second_factor.verify(5, totp.totp(secret, clock[0]))
    assert await second_factor.verify(5, codes[0]) == "recovery"


# ── 3. 登录第二步 ───────────────────────────────────────────────────────────
async def test_登录第二步_没开照常_开了没码要码_码错拒_码对过(
        fr: FakeRedis, store: dict, enc_key: str, clock: list[float], quiet_notify: None) -> None:
    assert await second_factor.login_step(BOSS, "") is False
    secret, _ = await _enable(5, BOSS, clock)
    with pytest.raises(second_factor.SecondFactorRequired):
        await second_factor.login_step(BOSS, "")
    with pytest.raises(second_factor.CodeError):
        await second_factor.login_step(BOSS, "000000")
    clock[0] += 30
    assert await second_factor.login_step(BOSS, totp.totp(secret, clock[0])) is True


def test_登录端点_第二步在状态闸之后设备闸之前_428带X_QK_2FA_锁着429() -> None:
    src = (SRC / "dashboard_api.py").read_text(encoding="utf-8")
    seg = src[src.index("async def auth_login"):src.index('@router.post("/api/auth/reauth")')]
    i_pending = seg.index('if user.get("status") == "pending"')
    i_step = seg.index("_sf.login_step(user, str(body.code or \"\"))")
    i_gate = seg.index("_acs.login_gate(")
    i_sess = seg.index("webauth.create_session(user, extra={\"dh\": _acs.device_hash(_did)})")
    assert i_pending < i_step < i_gate < i_sess
    assert 'headers={"X-QK-2FA": "1"}' in seg and "status_code=429" in seg
    assert "webauth.update_session(token, reauth_at=_time.time())" in seg       # 用码登进来=已验身
    assert "webauth.update_session(token, tfa_setup=1)" in seg                  # 强制策略打标
    assert '"twofa_setup_required": bool(_tfa_setup_required)' in seg
    assert 'code: str = ""' in src[src.index("class AuthLoginBody"):src.index("class ReauthBody")]


# ── 4. 高危操作再验身（step-up）─────────────────────────────────────────────
def test_十分钟窗_边界与不适用() -> None:
    now = 1_700_000_000.0
    assert stepup.REAUTH_TTL == 600
    assert stepup.fresh({"user_id": 5, "reauth_at": now - 599}, now) is True
    assert stepup.fresh({"user_id": 5, "reauth_at": now - 600}, now) is True
    assert stepup.fresh({"user_id": 5, "reauth_at": now - 601}, now) is False
    assert stepup.fresh({"user_id": 5}, now) is False
    assert stepup.fresh({"user_id": 5, "reauth_at": "bad"}, now) is False
    assert stepup.applicable({"role": "boss", "legacy": True, "account": "legacy-token"}) is False
    assert stepup.applicable({"role": "vendor", "account": "vendor-token"}) is False
    assert stepup.applicable(BOSS) is True


async def test_没验过身回428带模式头_验过放行_legacy放行(fr: FakeRedis, store: dict) -> None:
    with pytest.raises(HTTPException) as e:
        await stepup.require_recent({**BOSS})
    assert e.value.status_code == 428 and e.value.headers["X-QK-Reauth"] == "1"
    assert e.value.headers["X-QK-Reauth-Mode"] == "password"      # 没开二次验证 → 问密码
    store[5] = {"user_id": 5, "enterprise_id": 7, "enabled": True, "secret_enc": "enc:v1:x", "recovery_hashes": "[]",
                "last_step": 0, "pending_secret_enc": "", "pending_at": None, "confirmed_at": None}
    with pytest.raises(HTTPException) as e2:
        await stepup.require_recent({**BOSS})
    assert e2.value.headers["X-QK-Reauth-Mode"] == "code"         # 开了 → 问验证器码
    await stepup.require_recent({**BOSS, "reauth_at": time.time() - 100})   # 验过 → 不抛
    await stepup.require_recent({"role": "boss", "legacy": True})          # legacy 共享令牌 → 不适用


async def test_guarded依赖_包住鉴权_only_if只拦直办(fr: FakeRedis, store: dict) -> None:
    async def inner(user: dict[str, Any] | None = None) -> dict[str, Any]:
        return user or {}
    dep = stepup.guarded(inner)
    with pytest.raises(HTTPException) as e:
        await dep(user={**BOSS})
    assert e.value.status_code == 428
    assert (await dep(user={**BOSS, "reauth_at": time.time()}))["user_id"] == 5
    dep2 = stepup.guarded(inner, only_if=lambda u: u.get("role") == "boss")
    assert (await dep2(user={**MGR}))["user_id"] == 6              # 经理不在条件内 → 不拦
    with pytest.raises(HTTPException):
        await dep2(user={**BOSS})


async def test_价格页_HTTP层_老板直办没验身428_验过放行到业务校验_经理不拦(fr: FakeRedis, store: dict) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from poc_pharma import dashboard_api, price_api

    def mk(user: dict[str, Any]) -> TestClient:
        async def fu() -> dict[str, Any]:
            return user
        app = FastAPI()
        app.include_router(price_api.router)
        app.dependency_overrides[dashboard_api.current_user] = fu
        return TestClient(app)
    body = {"product_id": "", "status": "on_sale"}
    r = mk({**BOSS}).post("/api/dashboard/prices/status", json=body)
    assert r.status_code == 428 and r.headers.get("X-QK-Reauth") == "1" and r.headers.get("X-QK-Reauth-Mode") == "password"
    assert r.json()["detail"] == stepup.MSG_REAUTH
    assert mk({**BOSS, "reauth_at": time.time()}).post("/api/dashboard/prices/status", json=body).status_code == 400
    assert mk({**MGR}).post("/api/dashboard/prices/status", json=body).status_code == 400   # 经理落审批单那条不拦
    assert mk({**BOSS, "reauth_at": time.time() - 601}).post("/api/dashboard/prices/status", json=body).status_code == 428


class _Req:
    def __init__(self, path: str = "/api/dashboard/x") -> None:
        self.headers: dict[str, str] = {}
        self.cookies: dict[str, str] = {}
        self.url = type("U", (), {"path": path})()


async def test_reauth端点_密码错403不是401_对了会话记reauth_at(fr: FakeRedis, store: dict,
                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api

    async def _auth(account: str, password: str) -> dict[str, Any] | None:
        return dict(BOSS) if (account, password) == ("boss@x.com", "Good#Pass1") else None
    monkeypatch.setattr(webauth, "authenticate", _auth)
    tok = await webauth.create_session(BOSS)
    sess = await webauth.get_session(tok)
    assert sess and "reauth_at" not in sess
    with pytest.raises(HTTPException) as e:
        await dashboard_api.auth_reauth(_Req(), dashboard_api.ReauthBody(password="wrong"), sess, tok, None)
    assert e.value.status_code == 403                               # 401 会被前端当会话过期清掉
    with pytest.raises(HTTPException) as e2:
        await dashboard_api.auth_reauth(_Req(), dashboard_api.ReauthBody(), sess, tok, None)
    assert e2.value.status_code == 400
    r = await dashboard_api.auth_reauth(_Req(), dashboard_api.ReauthBody(password="Good#Pass1"), sess, tok, None)
    assert r["ok"] and r["valid_for"] == 600
    sess2 = await webauth.get_session(tok)
    assert sess2 and time.time() - float(sess2["reauth_at"]) < 5
    assert stepup.fresh(sess2)
    with pytest.raises(HTTPException) as e3:                        # legacy 令牌没有密码可验
        await dashboard_api.auth_reauth(_Req(), dashboard_api.ReauthBody(password="x"),
                                        {"role": "boss", "legacy": True, "account": "legacy-token"}, "t", None)
    assert e3.value.status_code == 400


async def test_reauth端点_开了二次验证只认码_不认密码(fr: FakeRedis, store: dict, enc_key: str, clock: list[float],
                                                  quiet_notify: None, monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import dashboard_api
    secret, _ = await _enable(5, BOSS, clock)
    tok = await webauth.create_session(BOSS)
    sess = await webauth.get_session(tok)
    assert sess
    with pytest.raises(HTTPException) as e:
        await dashboard_api.auth_reauth(_Req(), dashboard_api.ReauthBody(password="Good#Pass1"), sess, tok, None)
    assert e.value.status_code == 400 and "验证码" in str(e.value.detail)
    with pytest.raises(HTTPException) as e2:
        await dashboard_api.auth_reauth(_Req(), dashboard_api.ReauthBody(code="000000"), sess, tok, None)
    assert e2.value.status_code == 403
    clock[0] += 30
    r = await dashboard_api.auth_reauth(_Req(), dashboard_api.ReauthBody(code=totp.totp(secret, clock[0])), sess, tok, None)
    assert r["ok"]
    assert stepup.fresh(await webauth.get_session(tok) or {})
    await fr.set("qk_2fa_lock:5", "1", ex=900)
    with pytest.raises(HTTPException) as e3:
        await dashboard_api.auth_reauth(_Req(), dashboard_api.ReauthBody(code="123456"), sess, tok, None)
    assert e3.value.status_code == 429


async def test_会话字段改写_只认白名单_保留TTL(fr: FakeRedis) -> None:
    tok = await webauth.create_session(BOSS, extra={"dh": "d1", "reauth_at": 1.0, "role": "vendor"})
    sess = await webauth.get_session(tok)
    assert sess and sess["role"] == "boss" and sess["reauth_at"] == 1.0 and sess["dh"] == "d1"
    await fr.expire(f"sess:{tok}", 1234)
    assert await webauth.update_session(tok, reauth_at=99.0, tfa_setup=1, role="vendor", user_id=1) is True
    sess2 = await webauth.get_session(tok)
    assert sess2 and sess2["reauth_at"] == 99.0 and sess2["tfa_setup"] == 1
    assert sess2["role"] == "boss" and sess2["user_id"] == 5                  # 身份字段改不了
    assert 1200 <= await fr.ttl(f"sess:{tok}") <= 1234                        # TTL 不被重置成 7 天
    await webauth.update_session(tok, tfa_setup=None)
    assert "tfa_setup" not in (await webauth.get_session(tok) or {})
    assert await webauth.update_session("nope", reauth_at=1.0) is False


# ── 5. 老板强制策略（多租户覆盖层）+ 会话「须先去开启」────────────────────────
@pytest.fixture
def flags_clean(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(second_factor.FLAG, raising=False)
    runtime_flags._CACHE.pop(second_factor.FLAG, None)
    yield
    runtime_flags._CACHE.pop(second_factor.FLAG, None)
    for k in [k for k in runtime_flags._ECACHE if k[1] == second_factor.FLAG]:
        runtime_flags._ECACHE.pop(k, None)


def test_强制开关_进面板白名单_出厂默认关() -> None:
    assert "FF_REQUIRE_2FA_BOSS" in runtime_flags.TOGGLEABLE
    assert "FF_REQUIRE_2FA_BOSS" not in runtime_flags._DEFAULT_ON
    assert second_factor.FLAG == "FF_REQUIRE_2FA_BOSS"


async def test_强制策略_按企业覆盖_只管老板经理_开了二次验证就不再要求(
        fr: FakeRedis, store: dict, flags_clean: None) -> None:
    assert await second_factor.setup_required(BOSS) is False
    await runtime_flags.set_flag(second_factor.FLAG, True, eid=7)
    assert second_factor.enforced(7) and not second_factor.enforced(8)
    assert await second_factor.setup_required(BOSS) is True
    assert await second_factor.setup_required(MGR) is True
    assert await second_factor.setup_required(SALES) is False                      # 员工不在范围
    assert await second_factor.setup_required({**BOSS, "enterprise_id": 8}) is False  # 别家企业不受影响
    store[5] = {"user_id": 5, "enterprise_id": 7, "enabled": True, "secret_enc": "enc:v1:x", "recovery_hashes": "[]",
                "last_step": 0, "pending_secret_enc": "", "pending_at": None, "confirmed_at": None}
    assert await second_factor.setup_required(BOSS) is False
    panel = await second_factor.panel(MGR)
    assert panel["allowed"] and panel["enforced"] and panel["setup_required"] and not panel["can_force"]
    assert (await second_factor.panel(SALES))["allowed"] is False


async def test_须先去开启的会话_只放行账户分区_其余428_开好即解除(fr: FakeRedis, store: dict) -> None:
    from poc_pharma import dashboard_api
    tok = await webauth.create_session({**BOSS, "enterprise_id": None})
    await webauth.update_session(tok, tfa_setup=1)
    with pytest.raises(HTTPException) as e:
        await dashboard_api.current_user(x_session_token=tok, request=_Req("/api/dashboard/approvals"))
    assert e.value.status_code == 428 and e.value.headers["X-QK-2FA-Setup"] == "1"
    for p in ("/api/dashboard/me/security", "/api/dashboard/me/2fa/setup", "/api/auth/logout", "/api/auth/me",
              "/api/version", "/api/i18n/translate"):
        sess = await dashboard_api.current_user(x_session_token=tok, request=_Req(p))
        assert sess["user_id"] == 5, p
    store[5] = {"user_id": 5, "enterprise_id": 7, "enabled": True, "secret_enc": "enc:v1:x", "recovery_hashes": "[]",
                "last_step": 0, "pending_secret_enc": "", "pending_at": None, "confirmed_at": None}
    sess = await dashboard_api.current_user(x_session_token=tok, request=_Req("/api/dashboard/approvals"))
    assert sess["user_id"] == 5
    assert "tfa_setup" not in (await webauth.get_session(tok) or {})          # 开好了标记自动摘掉
    assert second_factor.path_allowed_during_setup("/api/dashboard/me/profile")
    assert not second_factor.path_allowed_during_setup("/api/dashboard/prices/status")


def test_老板要求全员前得先给自己开_端点源码锁() -> None:
    from poc_pharma import profile_api
    src = inspect.getsource(profile_api.me_require_twofa)
    assert "MSG_FORCE_SELF_FIRST" in src and 'user.get("role") != "boss"' in src
    assert "runtime_flags.set_flag(second_factor.FLAG, bool(body.on), eid=eid" in src
    # enable 顺手摘「须先去开启」标记并记为已验身；security 面板带 twofa 块；登录 /me 带标记
    assert "tfa_setup=None, reauth_at=_time.time()" in inspect.getsource(profile_api.me_twofa_enable)
    assert '"twofa": await second_factor.panel(user)' in inspect.getsource(profile_api.me_security)
    from poc_pharma import dashboard_api
    assert '"twofa_setup_required": bool(user.get("tfa_setup"))' in inspect.getsource(dashboard_api.auth_me)


# ── 6. 存储三保险 / 删除账户 / 跨站头 ───────────────────────────────────────
class _DDLConn:
    def __init__(self) -> None:
        self.sql: list[str] = []

    async def execute(self, q: str, *a: Any) -> str:
        self.sql.append(q)
        return "OK"


async def test_旧库运行时幂等建表_每进程一次(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(second_factor, "_DDL_DONE", False)
    conn = _DDLConn()
    await second_factor.ensure_tables(conn)
    assert "CREATE TABLE IF NOT EXISTS user_second_factor" in conn.sql[0]
    await second_factor.ensure_tables(conn)
    assert len(conn.sql) == 1


def test_迁移_基线_代码DDL三保险同一张表() -> None:
    mig = (SRC / "db/migrations/0023_second_factor.sql").read_text(encoding="utf-8")
    base = (SRC / "db/schema.sql").read_text(encoding="utf-8")
    for s in (mig, base, second_factor._DDL):
        assert "CREATE TABLE IF NOT EXISTS user_second_factor" in s
        for col in ("user_id", "enterprise_id", "secret_enc", "enabled", "pending_secret_enc", "pending_at",
                    "confirmed_at", "recovery_hashes", "last_step", "updated_at"):
            assert col in s, col
    assert mig.startswith("-- 0023 二次验证")
    assert "second_factor.forget_user(uid)" in (SRC / "shared/account_lifecycle.py").read_text(encoding="utf-8")
    msrc = (SRC / "main.py").read_text(encoding="utf-8")
    for h in ("X-QK-2FA", "X-QK-2FA-Setup", "X-QK-Reauth", "X-QK-Reauth-Mode"):
        assert h in msrc[msrc.index("expose_headers="):msrc.index("expose_headers=") + 200]


async def test_save列白名单_列名不来自请求(fr: FakeRedis) -> None:
    with pytest.raises(ValueError):
        await second_factor._save(5, 7, {"role": "boss"})


# ── 7. 前端：统一 withReauth / 登录第二步 / 账户分区 / 词典 ──────────────────
def test_前端_登录卡第二步_两壳都有_不落到密码错() -> None:
    for name in ("LiquidApp.tsx", "AuthPanel.tsx"):
        s = (FE / name).read_text(encoding="utf-8")
        assert "e?.twofa" in s or "e.twofa" in s, name
        assert 'name="otp"' in s and 'autoComplete="one-time-code"' in s, name
        assert 'tfa ? String(f.otp || "").trim() : ""' in s, name
    app = (FE / "LiquidApp.tsx").read_text(encoding="utf-8")
    assert "r?.user?.twofa_setup_required" in app and 'section: "account"' in app
    assert "setTwofaSetupHandler(" in app


def test_前端_账户分区二次验证行_只改ProfilePage不碰两壳拷贝() -> None:
    pp = (FE / "ProfilePage.tsx").read_text(encoding="utf-8")
    assert 't("二次验证")' in pp and "function TwoFaDialog(" in pp and "profileApi.twofaEnable(v)" in pp
    assert 't("要求管理人员开启二次验证")' in pp and "profileApi.setRequire2fa(on)" in pp
    assert "data-qk-2fa-secret" in pp and "data-qk-2fa-codes" in pp
    assert "选「手动输入」" in pp                                             # 不做二维码图·说明手动输入
    for name in ("ModuleDetail.tsx", "LiquidModules.tsx"):
        assert "twofa" not in (FE / name).read_text(encoding="utf-8").lower(), name
    gp = (FE / "GoalsPanel.tsx").read_text(encoding="utf-8")
    assert 'FF_REQUIRE_2FA_BOSS: "要求管理人员开启二次验证"' in gp


def test_后端固定文案_三语词典都有() -> None:
    def keys(name: str) -> set[str]:
        out: set[str] = set()
        for m in re.finditer(r'("(?:[^"\\]|\\.)*")\s*:\s*"', (FE / name).read_text(encoding="utf-8")):
            try:
                out.add(json.loads(m.group(1)))
            except ValueError:
                pass
        return out
    en, ms = keys("i18n_en.ts"), keys("i18n_ms.ts")
    msgs = [v for k, v in vars(second_factor).items() if k.startswith(("MSG_", "NOTICE_")) and isinstance(v, str)]
    msgs += [v for k, v in vars(stepup).items() if k.startswith("MSG_") and isinstance(v, str)]
    assert len(msgs) >= 18
    miss = [m for m in msgs if m not in en or m not in ms]
    assert not miss, miss
