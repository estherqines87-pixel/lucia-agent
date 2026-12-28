"""钉钉（企业内部应用机器人·Stream 模式优先）。

覆盖：消息解析（文字 / 富文本带图 / 语音自带转写 / 文件 / 群 / 外部企业不接）/ HTTP 回调验签正反例与过期 /
Stream 帧（ping 原样回 / 机器人消息回 ACK 同一 messageId / 断开 / 没订阅的话题也确认）/ 发送（会话 Webhook 优先·只认
钉钉域名·过期走开放接口·单聊 batchSend·群 groupMessages）/ 令牌缓存 / 回调路由没配 404·验签错 403 /
接进统一通道层（对内 → Nova·没绑只回绑定指引·陌生人只读身份认 dingtalk:哈希）/ 绑定走 channel_bindings 表 /
粘贴凭证接入（格式核对 / 平台不认 → 固定话术诊断 / 成功加密存）/ 价格红线：员工面回复出口 rx_scrub 抹受管制品价。
出站一律 httpx.MockTransport，零真网络。
"""
from __future__ import annotations

import json
import time
from typing import Any

import pytest

from poc_pharma.channels import base, bindings, dingtalk, router
from poc_pharma.channels.base import InboundMessage
from poc_pharma.tests.unit._b6_fakes import FakeRedisH
from poc_pharma.tests.unit._b6_fakes import env as env  # noqa: PLC0414 - 夹具按名字注入

DT_ENV = {"DINGTALK_CLIENT_ID": "dingappkey01", "DINGTALK_CLIENT_SECRET": "dt-secret-abcdef"}


@pytest.fixture(autouse=True)
def _reset_dt(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("DINGTALK_CLIENT_ID", "DINGTALK_CLIENT_SECRET", "DINGTALK_ROBOT_CODE", "DINGTALK_TRANSPORT",
              "DINGTALK_WEBHOOK_URL", "DINGTALK_MODE", "DINGTALK_STAFF_UNBOUND", "FF_DINGTALK"):
        monkeypatch.delenv(k, raising=False)
    dingtalk._token.update({"value": "", "exp": 0.0, "for": ""})
    dingtalk._hooks.clear()


def _bot_msg(**kw: Any) -> dict[str, Any]:
    now_ms = int(time.time() * 1000)
    d = {"conversationId": "cidP2P", "chatbotCorpId": "dingCORP", "chatbotUserId": "$:bot", "msgId": "msgA",
         "senderNick": "张三", "senderStaffId": "staff01", "senderCorpId": "dingCORP", "conversationType": "1",
         "senderId": "$:LWCP:abc", "createAt": now_ms, "robotCode": "dingappkey01", "msgtype": "text",
         "text": {"content": " 本周销售额多少 "},
         "sessionWebhook": "https://oapi.dingtalk.com/robot/sendBySession?session=s1",
         "sessionWebhookExpiredTime": now_ms + 3600 * 1000}
    d.update(kw)
    return d


# ───────────────────────── 解析 ─────────────────────────

def test_parse_text_and_identity(env: Any) -> None:
    env.use(DT_ENV)
    [m] = dingtalk.parse(_bot_msg())
    assert m.channel == "dingtalk" and m.sender_id == "staff01" and m.conversation_id == "cidP2P"
    assert m.text == "本周销售额多少" and not m.is_group and m.msg_id == "msgA" and m.addressed
    assert dingtalk._hooks["cidP2P"][0].startswith("https://oapi.dingtalk.com/")


def test_parse_kinds(env: Any) -> None:
    env.use(DT_ENV)
    [rt] = dingtalk.parse(_bot_msg(msgtype="richText", text=None, content={"richText": [
        {"text": "看下这张"}, {"type": "picture", "downloadCode": "DC1", "pictureDownloadCode": "PDC1"}]}))
    assert rt.text == "看下这张" and rt.media[0].kind == "image" and rt.media[0].ref == "DC1"
    [au] = dingtalk.parse(_bot_msg(msgtype="audio", content={"recognition": "明天开会", "downloadCode": "A1"}))
    assert au.text == "（语音转写）明天开会" and not au.media           # 钉钉自带转写：不再下载识别
    [fi] = dingtalk.parse(_bot_msg(msgtype="file", content=json.dumps({"downloadCode": "F1", "fileName": "报价.xlsx"})))
    assert fi.media[0].kind == "file" and fi.media[0].name == "报价.xlsx"
    [gr] = dingtalk.parse(_bot_msg(conversationType="2", conversationId="cidGROUP"))
    assert gr.is_group and gr.addressed                               # 群里只有被 @ 的消息才会推过来


def test_parse_rejects_foreign_corp_self_and_empty(env: Any) -> None:
    env.use(DT_ENV)
    assert dingtalk.parse(_bot_msg(senderCorpId="dingOTHER")) == []      # 别的企业的人不接
    assert dingtalk.parse(_bot_msg(senderStaffId="", senderId="$:bot")) == []
    assert dingtalk.parse(_bot_msg(text={"content": "  "})) == []
    assert dingtalk.parse({"msgtype": "text"}) == []


def test_session_webhook_only_dingtalk_host(env: Any) -> None:
    env.use(DT_ENV)
    dingtalk.parse(_bot_msg(conversationId="cidEvil", sessionWebhook="https://evil.example.com/x"))
    assert "cidEvil" not in dingtalk._hooks
    dingtalk.parse(_bot_msg(conversationId="cidOld", sessionWebhookExpiredTime=1000))
    assert "cidOld" not in dingtalk._hooks                             # 已过期的不留


# ───────────────────────── HTTP 回调验签 ─────────────────────────

def test_http_sign_valid_tampered_expired(env: Any) -> None:
    env.use(DT_ENV)
    ts = str(int(time.time() * 1000))
    good = dingtalk.sign_for(ts, "dt-secret-abcdef")
    assert dingtalk.verify_sign(ts, good)
    assert not dingtalk.verify_sign(ts, good[:-2] + "xx")
    assert not dingtalk.verify_sign(ts, dingtalk.sign_for(ts, "wrong"))
    old = str(int(time.time() * 1000) - 2 * 3600 * 1000)
    assert not dingtalk.verify_sign(old, dingtalk.sign_for(old, "dt-secret-abcdef"))
    assert not dingtalk.verify_sign("abc", good)


# ───────────────────────── Stream 帧 ─────────────────────────

def test_stream_frames() -> None:
    ping = json.dumps({"specVersion": "1.0", "type": "SYSTEM", "headers": {"topic": "ping", "messageId": "p1"},
                       "data": json.dumps({"opaque": "x1"})})
    reply, data, bye = dingtalk.handle_frame(ping)
    r = json.loads(reply or "{}")
    assert r["code"] == 200 and r["headers"]["messageId"] == "p1" and json.loads(r["data"])["opaque"] == "x1"
    assert data is None and not bye
    cb = json.dumps({"type": "CALLBACK", "headers": {"topic": dingtalk.BOT_TOPIC, "messageId": "m9"},
                     "data": json.dumps(_bot_msg())})
    reply, data, bye = dingtalk.handle_frame(cb)
    assert json.loads(reply or "{}")["headers"]["messageId"] == "m9" and data and data["msgId"] == "msgA"
    _, _, bye = dingtalk.handle_frame(json.dumps({"type": "SYSTEM", "headers": {"topic": "disconnect"}}))
    assert bye
    reply, data, _ = dingtalk.handle_frame(json.dumps({"type": "EVENT", "headers": {"topic": "/x", "messageId": "e1"}}))
    assert json.loads(reply or "{}")["headers"]["messageId"] == "e1" and data is None
    assert dingtalk.handle_frame("not json") == (None, None, False)


# ───────────────────────── 发送 / 令牌 ─────────────────────────

async def test_send_prefers_session_webhook_then_api(env: Any) -> None:
    env.use(DT_ENV)
    env.net.on("sendBySession", 200, {"errcode": 0})
    env.net.on("oauth2/accessToken", 200, {"accessToken": "TOK1", "expireIn": 7200})
    env.net.on("oToMessages/batchSend", 200, {"processQueryKey": "q"})
    env.net.on("groupMessages/send", 200, {"processQueryKey": "q"})
    [m] = dingtalk.parse(_bot_msg())
    assert await dingtalk.send_text(m, "**你好**")
    assert env.net.posts("sendBySession")[-1] == {"msgtype": "text", "text": {"content": "你好"}}
    assert not env.net.posts("batchSend")
    dingtalk._hooks.clear()                                           # 会话 Webhook 过期 → 开放接口
    assert await dingtalk.send_text(m, "第二条")
    p = env.net.posts("batchSend")[-1]
    assert p["userIds"] == ["staff01"] and json.loads(p["msgParam"])["content"] == "第二条"
    assert p["robotCode"] == "dingappkey01"
    g = InboundMessage(channel="dingtalk", account="r", sender_id="staff01", conversation_id="cidG", is_group=True)
    assert await dingtalk.send_text(g, "群里")
    assert env.net.posts("groupMessages/send")[-1]["openConversationId"] == "cidG"
    hdrs = [h for (_m, u, _p, h) in env.net.calls if "batchSend" in u][-1]
    assert hdrs.get("x-acs-dingtalk-access-token") == "TOK1"
    assert len(env.net.posts("oauth2/accessToken")) == 1               # 令牌缓存


async def test_send_token_fail_counts(env: Any) -> None:
    env.use(DT_ENV)
    env.net.on("oauth2/accessToken", 400, {"code": "invalidClientSecret"})
    m = InboundMessage(channel="dingtalk", account="r", sender_id="s", conversation_id="c")
    assert not await dingtalk.send_text(m, "x")
    assert base._local_cnt.get("dingtalk:token_fail") == 1 and base._local_cnt.get("dingtalk:send_fail") == 1


# ───────────────────────── 回调路由 ─────────────────────────

def test_http_route_404_403_and_dispatch(env: Any) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from poc_pharma.channels import webhooks_extra
    app = FastAPI()
    app.router.routes.extend(webhooks_extra.router.routes)
    c = TestClient(app)
    body = json.dumps(_bot_msg()).encode()
    assert c.post("/dingtalk/webhook", content=body).status_code == 404           # 没配
    env.use(DT_ENV)
    assert c.post("/dingtalk/webhook", content=body).status_code == 404           # 配了但默认 Stream 模式
    env.use({"DINGTALK_TRANSPORT": "http"})
    assert c.post("/dingtalk/webhook", content=body, headers={"timestamp": "1", "sign": "x"}).status_code == 403
    seen: list[InboundMessage] = []
    env.mp.setattr(router, "dispatch", lambda m: seen.append(m))
    ts = str(int(time.time() * 1000))
    r = c.post("/dingtalk/webhook", content=body,
               headers={"timestamp": ts, "sign": dingtalk.sign_for(ts, "dt-secret-abcdef")})
    assert r.status_code == 200 and seen and seen[0].sender_id == "staff01"
    env.use({"FF_DINGTALK": "0"})                                                  # 企业总开关关 → 当没接
    assert c.post("/dingtalk/webhook", content=body,
                  headers={"timestamp": ts, "sign": dingtalk.sign_for(ts, "dt-secret-abcdef")}).status_code == 404


# ───────────────────────── 接进统一通道层 ─────────────────────────

def _dt(text: str = "本周销售额", mid: str = "dm1", **kw: Any) -> InboundMessage:
    return InboundMessage(channel="dingtalk", account="dingappkey01", sender_id=kw.pop("sender", "staff01"),
                          conversation_id=kw.pop("conv", "cidP2P"), text=text, ts=time.time(), msg_id=mid, **kw)


async def test_router_staff_bound_to_nova_and_rx_scrub(env: Any) -> None:
    """对内（默认）：已绑定员工 → 转 Nova；回复出口 rx_scrub——受管制品名 + 价格同现 → 抹价（价格红线回归）。"""
    env.use(DT_ENV)
    env.net.on("oauth2/accessToken", 200, {"accessToken": "T", "expireIn": 7200})
    env.net.on("oToMessages/batchSend", 200, {})
    from poc_pharma.shared import kb_tool

    async def names() -> set[str]:
        return {"管制甲片"}

    env.mp.setattr(kb_tool, "_rx_product_names", names)
    calls: list[tuple[str, str, str, str]] = []

    async def fake_nova(text: str, operator: str, web_uid: str, chat_id: str) -> str:
        calls.append((text, operator, web_uid, chat_id))
        return "管制甲片 单价 ¥128"

    async def bound(ch: str, ext: str) -> dict[str, Any]:
        assert ch == "dingtalk" and ext == "staff01"
        return {"user_id": 9, "account": "li@x.com", "role": "sales", "status": "active", "enterprise_id": None,
                "feishu_open_id": ""}

    env.mp.setattr(router, "ask_nova", fake_nova)
    env.mp.setattr(bindings, "lookup", bound)
    await router.process(_dt())
    assert calls and calls[0][2] == "9" and calls[0][3].startswith("dingtalk-") and "staff01" not in calls[0][3]
    out = json.loads(env.net.posts("batchSend")[-1]["msgParam"])["content"]
    assert "128" not in out and "依规不显示" in out


async def test_router_unbound_gets_bind_prompt_and_stranger_is_readonly(env: Any) -> None:
    env.use(DT_ENV)
    env.net.on("oauth2/accessToken", 200, {"accessToken": "T", "expireIn": 7200})
    env.net.on("oToMessages/batchSend", 200, {})
    calls: list[Any] = []

    async def fake_nova(*a: Any) -> str:
        calls.append(a)
        return "x"

    async def no_user(ch: str, ext: str) -> None:
        return None

    env.mp.setattr(router, "ask_nova", fake_nova)
    env.mp.setattr(bindings, "lookup", no_user)
    await router.process(_dt(mid="dm2"))
    assert not calls
    prompt = json.loads(env.net.posts("batchSend")[-1]["msgParam"])["content"]
    assert "钉钉" in prompt and "认领码" in prompt
    env.use({"DINGTALK_STAFF_UNBOUND": "readonly"})                  # 老板可单独把钉钉放成只读
    await router.process(_dt(mid="dm3", sender="staff02"))
    from poc_pharma.shared import rbac
    assert calls and rbac.is_stranger_readonly(calls[0][1]) and calls[0][2] == ""


async def test_table_binding_sql(env: Any) -> None:
    executed: list[tuple[str, tuple[Any, ...]]] = []

    class Conn:
        async def execute(self, sql: str, *a: Any) -> str:
            executed.append((sql, a))
            return "DELETE 1"

        async def fetchrow(self, sql: str, *a: Any) -> dict[str, Any] | None:
            executed.append((sql, a))
            if "FROM app_users WHERE account" in sql:
                return {"user_id": 3, "account": "a@b.c", "role": "manager", "name": "", "status": "active",
                        "enterprise_id": 1}
            return {"user_id": 3, "account": "a@b.c", "role": "manager", "name": "", "status": "active",
                    "enterprise_id": 1, "feishu_open_id": "", "bound_at": None}

        async def fetch(self, sql: str, *a: Any) -> list[dict[str, Any]]:
            return [{"channel": "dingtalk", "ext_id": "staff01"}]

        def transaction(self) -> Any:
            class Tx:
                async def __aenter__(self) -> None:
                    return None

                async def __aexit__(self, *a: Any) -> bool:
                    return False
            return Tx()

    class Ctx:
        async def __aenter__(self) -> Conn:
            return Conn()

        async def __aexit__(self, *a: Any) -> bool:
            return False

    from poc_pharma.db import db_client
    env.mp.setattr(db_client, "get_connection", lambda: Ctx())
    env.mp.setattr(bindings, "_TABLE_DONE", False)
    r = await bindings.bind("dingtalk", "a@b.c", "staff01")
    assert r["ok"] and r["user"]["role"] == "manager"
    sqls = [s for s, _ in executed]
    assert any("CREATE TABLE IF NOT EXISTS channel_bindings" in s for s in sqls)
    assert any(s.startswith("DELETE FROM channel_bindings WHERE channel=$1 AND (ext_id=$2 OR user_id=$3)")
               for s in sqls)
    assert not any("ALTER TABLE app_users" in s for s in sqls)          # 新通道不再往 app_users 加列
    u = await bindings.lookup("dingtalk", "staff01")
    assert u and u["user_id"] == 3
    assert await bindings.unbind("dingtalk", "staff01") == 1
    assert await bindings.forget_user(3) == 1
    assert await bindings.bound_ids(3) == {"dingtalk": "staff01"}


def test_ddl_three_way_same() -> None:
    """三保险：迁移 0037 / schema.sql / 代码自愈同一份 DDL。"""
    from pathlib import Path

    from poc_pharma.shared import ddl_guard
    root = Path(__file__).resolve().parents[2]
    mig = (root / "db/migrations/0037_channel_bindings.sql").read_text(encoding="utf-8")
    sch = (root / "db/schema.sql").read_text(encoding="utf-8")

    def norm(sql: str) -> set[str]:
        return {" ".join(s.split()) for s in ddl_guard.split_statements(sql) if "channel_bindings" in s}
    want = norm(bindings.TABLE_DDL)
    assert want and want <= norm(mig) and want <= norm(sch)


# ───────────────────────── 粘贴凭证接入 ─────────────────────────

def test_creds_validate_and_classify() -> None:
    from poc_pharma.channels import connect_creds as cc
    clean, bad = cc.validate("dingtalk", {"DINGTALK_CLIENT_ID": " dingappkey01 ", "DINGTALK_CLIENT_SECRET": "x y",
                                          "EVIL": "1"})
    assert clean == {"DINGTALK_CLIENT_ID": "dingappkey01"} and bad == ["DINGTALK_CLIENT_SECRET"]
    assert cc.classify(0, {}) == "network" and cc.classify(429, {}) == "rate_limited"
    assert cc.classify(403, {}) == "permission_missing" and cc.classify(400, {"code": "invalidClientSecret"}) == "auth_failed"
    d = cc.diagnosis("auth_failed", 400)
    assert d["reason"] == cc.KINDS["auth_failed"][0] and d["code"] == 400


async def test_creds_connect_flow(env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from cryptography.fernet import Fernet

    from poc_pharma.channels import connect_creds as cc
    from poc_pharma.channels import creds
    from poc_pharma.shared import field_crypto, tenant
    monkeypatch.setenv("CONVO_ENC_KEY", Fernet.generate_key().decode())
    field_crypto._reset_for_test()
    monkeypatch.setattr(tenant, "is_multi_tenant_sync", lambda: False)

    async def own() -> int:
        return 7
    monkeypatch.setattr(tenant, "own_eid", own)
    monkeypatch.setitem(base._redis_box, "r", FakeRedisH())
    env.net.on("oauth2/accessToken", 400, {"code": "invalidClientSecret"})
    user = {"role": "boss", "account": "boss@x.com", "user_id": 1}
    r = await cc.creds_connect("dingtalk", cc.CredsBody(values={"DINGTALK_CLIENT_ID": "dingappkey01",
                                                                 "DINGTALK_CLIENT_SECRET": "dt-secret-abcdef"}), user)
    assert r["status"] == "failed" and r["diagnosis"]["kind"] == "auth_failed"
    assert await creds.load(7, "dingtalk") is None                      # 平台不认 → 不存
    env.net.on("oauth2/accessToken", 200, {"accessToken": "T", "expireIn": 7200})
    env.net.on("connections/open", 200, {"endpoint": "wss://wss-open-connection.dingtalk.com/connect", "ticket": "t"})
    r = await cc.creds_connect("dingtalk", cc.CredsBody(values={"DINGTALK_CLIENT_ID": "dingappkey01",
                                                                 "DINGTALK_CLIENT_SECRET": "dt-secret-abcdef"}), user)
    assert r["status"] == "done" and r["registered"] is True and "secret" not in json.dumps(r)
    blob = json.loads((await base.redis()).h["chanconn:7"]["dingtalk"])
    assert blob["secret"].startswith("enc:") and "dt-secret-abcdef" not in json.dumps(blob)
    assert base.env("DINGTALK_CLIENT_SECRET") == "dt-secret-abcdef"    # 解密进覆盖层 → 适配器点亮
    assert router.adapter("dingtalk").configured()
    out = await cc.creds_disconnect("dingtalk", user)
    assert out["ok"] and await creds.load(7, "dingtalk") is None and not base.env("DINGTALK_CLIENT_SECRET")
    base.set_overlay({})
    field_crypto._reset_for_test()


async def test_channels_status_lists_dingtalk_without_secrets(env: Any) -> None:
    from poc_pharma.channels import api as chapi
    env.use(DT_ENV)
    st = await chapi.channel_status("dingtalk", {})
    assert st["configured"] and st["state"] == "ok" and st["name"] == "钉钉"
    assert st["stream"]["transport"] == "stream" and not st["callback_url"]
    assert not any("公网地址" in w for w in st["warnings"])           # Stream 模式不要公网地址
    assert "dt-secret-abcdef" not in json.dumps(st)


def test_backend_ui_texts_have_en_ms() -> None:
    """粘贴凭证接入回给界面的固定文字（诊断表 / 提示 / 钉钉登记说明）都有英文和马来语（前端 td() 直出）。"""
    import ast
    from pathlib import Path

    from poc_pharma.channels import connect_creds as cc
    from poc_pharma.tests.unit.test_i18n_coverage_1013 import _cjk, _keys
    en, ms = _keys("i18n_en.ts"), _keys("i18n_ms.ts")
    msgs = list(cc.MSG.values()) + [s for pair in cc.KINDS.values() for s in pair]
    tree = ast.parse(Path(dingtalk.__file__).read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "register")
    doc = ast.get_docstring(fn)
    msgs += [n.value for n in ast.walk(fn) if isinstance(n, ast.Constant) and isinstance(n.value, str)
             and _cjk(n.value) and n.value != doc]
    miss = [m for m in dict.fromkeys(msgs) if _cjk(m) and (m not in en or m not in ms)]
    assert not miss, miss
