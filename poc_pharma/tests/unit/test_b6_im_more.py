"""LINE / Zalo / Slack / Teams（官方接口·照 Telegram 那条路接进统一通道层）。

每家：验签正反例 / 按官方文档构造的载荷解析 / 群里只在被 @ 时接话 / 外部租户·工作区·OA 不接 / 发送（令牌只在请求头）/
回调路由没配 404·验签错 403·对了后台处理。另：Slack 防重放窗口与 url_verification 先验签；Zalo refresh token 一次性、新的立刻加密写回；
Teams 自验 RS256 JWT（签发方 / 受众 / 有效期 / serviceUrl 一致）、serviceUrl 只认官方域名；
接进统一通道层：LINE 对外面 → Ann（会话号 line:<哈希>）且出口 rx_scrub 抹受管制品价（价格红线回归）、Slack 对内没绑只回绑定指引。零真网络。
"""
from __future__ import annotations

import base64
import json
import time
from typing import Any

import pytest

from poc_pharma.channels import base, bindings, line, router, slack, teams, zalo
from poc_pharma.channels.base import InboundMessage
from poc_pharma.tests.unit._b6_fakes import FakeRedisH
from poc_pharma.tests.unit._b6_fakes import env as env  # noqa: PLC0414 - 夹具按名字注入

LINE_ENV = {"LINE_CHANNEL_ACCESS_TOKEN": "LINE-TOKEN-0123456789abcdef", "LINE_CHANNEL_SECRET": "a" * 32,
            "LINE_BOT_USER_ID": "Ubot"}
SLACK_ENV = {"SLACK_BOT_TOKEN": "xoxb-1-abcdefghijklmnopqrstu", "SLACK_SIGNING_SECRET": "b" * 32}
ZALO_ENV = {"ZALO_APP_ID": "123456789", "ZALO_APP_SECRET": "zalo-app-secret", "ZALO_OA_SECRET_KEY": "oa-secret-key",
            "ZALO_REFRESH_TOKEN": "refresh-token-0123456789-abcdef"}
TEAMS_ENV = {"TEAMS_APP_ID": "11111111-2222-3333-4444-555555555555", "TEAMS_APP_PASSWORD": "teams-secret-value",
             "TEAMS_TENANT_ID": "TEN1"}   # 租户号必填
_ALL = [*LINE_ENV, *SLACK_ENV, *ZALO_ENV, *TEAMS_ENV, "SLACK_TEAM_ID", "ZALO_OA_ID", "TEAMS_TENANT_ID", "FF_IM_MORE",
        "LINE_MODE", "SLACK_MODE", "SLACK_GROUP_REPLY_CHATS", "TEAMS_GROUP_REPLY_CHATS"]


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in _ALL:
        monkeypatch.delenv(k, raising=False)
    line._replies.clear()
    line._me.update(user_id="", tried=0.0)
    slack._me.update(user_id="", tried=time.time())
    zalo._tok.update(access="", exp=0.0, refresh="")
    teams._tok.update(value="", exp=0.0)
    teams._ctx.clear()
    teams._jwks.update(keys={}, at=0.0)


def _app() -> Any:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from poc_pharma.channels import webhooks_extra
    a = FastAPI()
    a.router.routes.extend(webhooks_extra.router.routes)
    return TestClient(a)


# ───────────────────────── LINE ─────────────────────────

def _line_ev(text: str = "你好", group: bool = False, mention_self: bool = False, mtype: str = "text") -> dict[str, Any]:
    src = {"type": "group", "groupId": "Cgroup1", "userId": "Uuser1"} if group else {"type": "user", "userId": "Uuser1"}
    msg: dict[str, Any] = {"id": "4001", "type": mtype, "text": text}
    if mention_self:
        msg["mention"] = {"mentionees": [{"index": 0, "length": 6, "userId": "Ubot", "isSelf": True}]}
    return {"destination": "Ubot", "events": [{"type": "message", "message": msg, "source": src, "replyToken": "rt1",
                                               "webhookEventId": "ev1", "timestamp": int(time.time() * 1000)}]}


def test_line_verify_and_parse(env: Any) -> None:
    env.use(LINE_ENV)
    raw = json.dumps(_line_ev()).encode()
    assert line.verify(raw, line.sign(raw, "a" * 32)) and not line.verify(raw, line.sign(raw, "x" * 32))
    assert not line.verify(raw + b" ", line.sign(raw, "a" * 32))
    [m] = line.parse(_line_ev())
    assert m.sender_id == "Uuser1" and m.conversation_id == "Uuser1" and not m.is_group and m.msg_id == "ev1"
    [g] = line.parse(_line_ev("大家好", group=True))
    assert g.is_group and not g.addressed                                         # 群里没 @ 不接话
    [g2] = line.parse(_line_ev("@Lucia 报个价", group=True, mention_self=True))
    assert g2.addressed and g2.text == "报个价" and g2.conversation_id == "Cgroup1"
    [im] = line.parse(_line_ev(mtype="image"))
    assert im.media[0].kind == "image" and im.media[0].ref == "4001"
    assert line.parse(_line_ev(mtype="sticker")) == []


async def test_line_reply_token_then_push(env: Any) -> None:
    env.use(LINE_ENV)
    [m] = line.parse(_line_ev())
    assert await line.send_text(m, "第一条")
    assert env.net.posts("/message/reply")[-1]["replyToken"] == "rt1"
    assert await line.send_text(m, "第二条")                                       # 回复令牌只能用一次 → push
    assert env.net.posts("/message/push")[-1] == {"to": "Uuser1", "messages": [{"type": "text", "text": "第二条"}]}
    hdr = [h for (_m, u, _p, h) in env.net.calls if "/message/push" in u][-1]
    assert hdr["authorization"] == "Bearer LINE-TOKEN-0123456789abcdef"


def test_line_routes(env: Any) -> None:
    c = _app()
    raw = json.dumps(_line_ev()).encode()
    assert c.post("/line/webhook", content=raw).status_code == 404
    env.use(LINE_ENV)
    assert c.post("/line/webhook", content=raw, headers={"x-line-signature": "bad"}).status_code == 403
    seen: list[InboundMessage] = []
    env.mp.setattr(router, "dispatch", lambda m: seen.append(m))
    r = c.post("/line/webhook", content=raw, headers={"x-line-signature": line.sign(raw, "a" * 32)})
    assert r.status_code == 200
    env.use({"FF_IM_MORE": "0"})
    assert c.post("/line/webhook", content=raw, headers={"x-line-signature": line.sign(raw, "a" * 32)}).status_code == 404


async def test_line_public_goes_to_ann_and_rx_scrubbed(env: Any) -> None:
    """LINE 默认对外：转 Ann 对外面（会话号 line:<哈希>·不含原始用户编号）；出口 rx_scrub 抹受管制品价（价格红线回归）。"""
    env.use(LINE_ENV, {"CHANNEL_AI_DISCLOSURE": "0"})
    from poc_pharma.shared import kb_tool

    async def names() -> set[str]:
        return {"管制甲片"}
    env.mp.setattr(kb_tool, "_rx_product_names", names)
    seen: list[str] = []

    async def ann(text: str, sid: str) -> tuple[str, int]:
        seen.append(sid)
        return "管制甲片 现价 ¥128", 200
    env.mp.setattr(router, "ask_ann", ann)
    [m] = line.parse(_line_ev("管制甲片多少钱"))
    await router.process(m)
    assert seen and seen[0].startswith("line:") and "Uuser1" not in seen[0]
    out = (env.net.posts("/message/reply") or env.net.posts("/message/push"))[-1]["messages"][0]["text"]
    assert "128" not in out and "依规不显示" in out


# ───────────────────────── Slack ─────────────────────────

def _slack_ev(etype: str = "message", ctype: str = "im", text: str = "hi", **ev: Any) -> dict[str, Any]:
    e = {"type": etype, "channel": "D123" if ctype == "im" else "C999", "channel_type": ctype, "user": "U555",
         "text": text, "ts": f"{int(time.time())}.000100", **ev}
    return {"type": "event_callback", "team_id": "T1", "event_id": "Ev1", "event": e}


def test_slack_verify_replay_window() -> None:
    import os
    os.environ.update(SLACK_ENV)
    try:
        raw = b'{"type":"event_callback"}'
        ts = str(int(time.time()))
        assert slack.verify(raw, ts, slack.sign(ts, raw, "b" * 32))
        assert not slack.verify(raw, ts, slack.sign(ts, raw, "c" * 32))
        old = str(int(time.time()) - 400)
        assert not slack.verify(raw, old, slack.sign(old, raw, "b" * 32))           # 超过 5 分钟拒（防重放）
    finally:
        for k in SLACK_ENV:
            os.environ.pop(k, None)


def test_slack_parse_rules(env: Any) -> None:
    env.use(SLACK_ENV)
    [m] = slack.parse(_slack_ev())
    assert m.sender_id == "U555" and m.conversation_id == "D123" and not m.is_group
    assert slack.parse(_slack_ev(ctype="channel")) == []                          # 频道里普通消息不接
    [mm] = slack.parse(_slack_ev("app_mention", "channel", "<@UBOT> 本周销售额"))
    assert mm.is_group and mm.text == "本周销售额" and mm.reply_to_msg
    assert slack.parse(_slack_ev(bot_id="B1")) == [] and slack.parse(_slack_ev(subtype="message_changed")) == []
    env.use({"SLACK_TEAM_ID": "T2"})
    assert slack.parse(_slack_ev()) == []                                         # 别的工作区不接


def test_slack_route_challenge_needs_signature(env: Any) -> None:
    c = _app()
    env.use(SLACK_ENV)
    raw = json.dumps({"type": "url_verification", "challenge": "abc123"}).encode()
    assert c.post("/slack/events", content=raw).status_code == 403
    ts = str(int(time.time()))
    r = c.post("/slack/events", content=raw, headers={"x-slack-request-timestamp": ts,
                                                      "x-slack-signature": slack.sign(ts, raw, "b" * 32)})
    assert r.status_code == 200 and r.json() == {"challenge": "abc123"}


async def test_slack_send_thread_and_check(env: Any) -> None:
    env.use(SLACK_ENV)
    env.net.on("chat.postMessage", 200, {"ok": True})
    [mm] = slack.parse(_slack_ev("app_mention", "channel", "<@UBOT> 你好"))
    assert await slack.send_text(mm, "收到")
    p = env.net.posts("chat.postMessage")[-1]
    assert p["channel"] == "C999" and p["thread_ts"] == mm.reply_to_msg
    env.net.on("auth.test", 200, {"ok": False, "error": "invalid_auth"})
    ok, st, _ = await slack.check_credentials(SLACK_ENV)
    assert not ok and st == 401
    env.net.on("auth.test", 200, {"ok": True, "user_id": "UBOT", "team_id": "T1"})
    ok, st, d = await slack.check_credentials(SLACK_ENV)
    assert ok and slack.assets_from_check(d) == {"bot_user_id": "UBOT", "team_id": "T1"}


async def test_slack_staff_unbound_gets_bind_prompt(env: Any) -> None:
    env.use(SLACK_ENV)
    env.net.on("chat.postMessage", 200, {"ok": True})

    async def no_user(ch: str, ext: str) -> None:
        return None
    env.mp.setattr(bindings, "lookup", no_user)
    calls: list[Any] = []

    async def nova(*a: Any) -> str:
        calls.append(a)
        return "x"
    env.mp.setattr(router, "ask_nova", nova)
    [m] = slack.parse(_slack_ev(text="看看经营数据"))
    await router.process(m)
    assert not calls and "认领码" in env.net.posts("chat.postMessage")[-1]["text"]


# ───────────────────────── Zalo ─────────────────────────

def _zalo_ev(text: str = "Xin chào", oa: str = "OA1") -> dict[str, Any]:
    return {"app_id": "123456789", "event_name": "user_send_text", "timestamp": str(int(time.time() * 1000)),
            "sender": {"id": "ZU1"}, "recipient": {"id": oa}, "message": {"text": text, "msg_id": "zm1"}}


def test_zalo_verify_and_parse(env: Any) -> None:
    env.use(ZALO_ENV)
    raw = json.dumps(_zalo_ev()).encode()
    ts = json.loads(raw)["timestamp"]
    good = "mac=" + zalo.mac_for("123456789", raw, ts, "oa-secret-key")
    assert zalo.verify(raw, good) and not zalo.verify(raw, "mac=" + "0" * 64) and not zalo.verify(b"{", good)
    [m] = zalo.parse(_zalo_ev())
    assert m.sender_id == "ZU1" and m.conversation_id == "ZU1" and m.text == "Xin chào"
    env.use({"ZALO_OA_ID": "OA2"})
    assert zalo.parse(_zalo_ev(oa="OA1")) == []                                    # 发给别的 OA 的不接
    assert zalo.parse({**_zalo_ev(), "event_name": "follow"}) == []


async def test_zalo_refresh_rotates_and_persists(env: Any) -> None:
    from cryptography.fernet import Fernet

    from poc_pharma.channels import creds
    from poc_pharma.shared import field_crypto, tenant
    env.mp.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    env.mp.setitem(base._redis_box, "r", FakeRedisH())
    env.mp.setattr(tenant, "is_multi_tenant_sync", lambda: False)

    async def own() -> int:
        return 3
    env.mp.setattr(tenant, "own_eid", own)
    await creds.save(3, "zalo", {"method": "creds", "assets": {}}, {"app_id": "123456789", "app_secret": "zalo-app-secret",
                                                                   "oa_secret": "oa-secret-key",
                                                                   "refresh_token": "refresh-token-0123456789-abcdef"})
    await creds.refresh_overlay()
    env.net.on("oauth.zaloapp.com", 200, {"access_token": "ACC1", "refresh_token": "refresh-NEW-9876543210-zyxwv",
                                          "expires_in": "3600"})
    env.net.on("message/cs", 200, {"error": 0, "message": "Success"})
    [m] = zalo.parse(_zalo_ev())
    assert await zalo.send_text(m, "Cảm ơn")
    hdr = [h for (_m, u, _p, h) in env.net.calls if "message/cs" in u][-1]
    assert hdr["access_token"] == "ACC1"
    rec = await creds.load(3, "zalo")
    assert rec and rec["secrets"]["refresh_token"] == "refresh-NEW-9876543210-zyxwv"    # 新的立刻加密写回
    base.set_overlay({})
    field_crypto._reset_for_test()


def test_zalo_secrets_from_check() -> None:
    assert zalo.secrets_from_check({"refresh_token": "NEW"}) == {"refresh_token": "NEW"}
    assert zalo.secrets_from_check({}) == {}


# ───────────────────────── Teams ─────────────────────────

def _rsa() -> tuple[Any, dict[str, Any]]:
    from cryptography.hazmat.primitives.asymmetric import rsa
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    nums = key.public_key().public_numbers()

    def b64(n: int) -> str:
        return base64.urlsafe_b64encode(n.to_bytes((n.bit_length() + 7) // 8, "big")).rstrip(b"=").decode()
    return key, {"kid": "k1", "kty": "RSA", "n": b64(nums.n), "e": b64(nums.e)}


def _jwt(key: Any, claims: dict[str, Any], kid: str = "k1") -> str:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    def b64(b: bytes) -> str:
        return base64.urlsafe_b64encode(b).rstrip(b"=").decode()
    head = b64(json.dumps({"alg": "RS256", "kid": kid, "typ": "JWT"}).encode())
    body = b64(json.dumps(claims).encode())
    sig = key.sign(f"{head}.{body}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{body}.{b64(sig)}"


SU = "https://smba.trafficmanager.net/apac/"


def _act(conv_type: str = "personal", mention: bool = False, tenant: str = "TEN1", su: str = SU) -> dict[str, Any]:
    a: dict[str, Any] = {"type": "message", "id": "a1", "serviceUrl": su, "channelId": "msteams", "text": "你好",
                         "from": {"id": "29:mem", "name": "Li", "aadObjectId": "aad-1"},
                         "recipient": {"id": "28:bot", "name": "Lucia"},
                         "conversation": {"id": "conv-1", "conversationType": conv_type, "tenantId": tenant}}
    if mention:
        a["text"] = "<at>Lucia</at> 本周销售额"
        a["entities"] = [{"type": "mention", "mentioned": {"id": "28:bot"}, "text": "<at>Lucia</at>"}]
    return a


async def test_teams_jwt_verification(env: Any) -> None:
    env.use(TEAMS_ENV)
    key, jwk = _rsa()
    env.net.on("login.botframework.com/v1/.well-known/keys", 200, {"keys": [jwk]})
    now = int(time.time())
    good = {"iss": teams.ISSUER, "aud": TEAMS_ENV["TEAMS_APP_ID"], "exp": now + 600, "nbf": now - 10, "serviceurl": SU}
    act = _act()
    assert await teams.verify_request("Bearer " + _jwt(key, good), act)
    for bad in ({**good, "aud": "someone-else"}, {**good, "iss": "https://evil"}, {**good, "exp": now - 1000},
                {**good, "serviceurl": "https://evil.example.com/"}):
        assert not await teams.verify_request("Bearer " + _jwt(key, bad), act)
    other, _ = _rsa()
    assert not await teams.verify_request("Bearer " + _jwt(other, good), act)     # 别的私钥签的
    assert not await teams.verify_request("", act)


def test_teams_parse_rules(env: Any) -> None:
    env.use(TEAMS_ENV)
    [m] = teams.parse(_act())
    assert m.sender_id == "aad-1" and m.conversation_id == "conv-1" and not m.is_group
    [g] = teams.parse(_act("groupChat"))
    assert g.is_group and not g.addressed
    [g2] = teams.parse(_act("channel", mention=True))
    assert g2.addressed and g2.text == "本周销售额"
    assert teams.parse(_act(su="https://evil.example.com/")) == []                   # serviceUrl 只认官方域名
    env.use({"TEAMS_TENANT_ID": "TEN2"})
    assert teams.parse(_act()) == []                                               # 别的租户不接


async def test_teams_send_and_private(env: Any) -> None:
    env.use(TEAMS_ENV)
    env.net.on("login.microsoftonline.com", 200, {"access_token": "BFTOK", "expires_in": 3600})
    env.net.on("/v3/conversations/conv-1/activities", 200, {"id": "r1"})
    env.net.on("/v3/conversations/priv-9/activities", 200, {"id": "r2"})
    [m] = teams.parse(_act("groupChat", mention=True))
    assert await teams.send_text(m, "收到")
    url, hdr = [(u, h) for (_m, u, _p, h) in env.net.calls if "conv-1/activities" in u][-1]
    assert url.startswith("https://smba.trafficmanager.net/apac/v3/") and hdr["authorization"] == "Bearer BFTOK"
    env.net.on("/v3/conversations", 201, {"id": "priv-9"})
    env.net.on("/v3/conversations/priv-9/activities", 200, {"id": "r2"})
    priv = InboundMessage(channel="teams", account="28:bot", sender_id="aad-1", conversation_id="aad-1")
    assert await teams.send_text(priv, "私聊结果")                                   # 群没放行 → 先建 1 对 1 会话再发
    assert env.net.posts("priv-9/activities")[-1]["text"] == "私聊结果"


# ───────────────────────── 文案 ─────────────────────────

def test_register_texts_have_en_ms() -> None:
    import ast
    from pathlib import Path

    from poc_pharma.tests.unit.test_i18n_coverage_1013 import _cjk, _keys
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    miss: list[str] = []
    for mod in (line, slack, zalo, teams):
        tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
        fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "register")
        doc = ast.get_docstring(fn)
        miss += [n.value for n in ast.walk(fn) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                 and _cjk(n.value) and n.value != doc and (n.value not in en or n.value not in ms)]
    assert not miss, miss
