"""T 路审计「表外的门」U2 组行为锁：T-60 main 分块体积闸 / T-08 对外面不碰企业记忆 + 公网会话号只认服务端签发 / T-61 公网
客服每日预算 /T-12 飞书回调缺签名头 401 / T-64 企微回调去重与时间戳 / T-09 内部服务令牌 / T-68 uvicorn 并发与 pids 上
限。全 mock：不连 Redis / Postgres / 大模型。"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets as _secrets
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[3]
_MiB = 1024 * 1024


def _zeros(total: int, chunk: int, seen: list[int] | None = None) -> Any:
    async def gen() -> Any:
        left = total
        while left > 0:
            n = min(chunk, left)
            left -= n
            if seen is not None:
                seen.append(n)
            yield b"0" * n
    return gen()


# ───────────────────────── T-60 main 分块传输体积闸 ─────────────────────────
async def test_t60_main_分块传输2MB加1_读到上限即413() -> None:
    from poc_pharma import main as m
    seen: list[int] = []
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=m.app), base_url="http://t") as c:
        r = await c.post("/webhook", content=_zeros(2 * _MiB + 1, 65536, seen),
                         headers={"content-type": "application/json"})
    assert r.status_code == 413, r.text
    assert len(seen) <= 34, "超过 2MB 后还在往内存里读"


async def test_t60_分片路径91MB放行_多一字节拒_上限表只有一处() -> None:
    from poc_pharma import main as m
    from poc_pharma.shared import body_limit
    mids = [mw for mw in m.app.user_middleware if getattr(mw, "cls", None) is body_limit._BodyLimit]
    assert len(mids) == 1 and mids[0].kwargs.get("cap_fn") is m._main_cap_for, "main 没挂分块感知体闸或没共用上限表"
    app = FastAPI()

    @app.post("/{p:path}")
    async def anyp(p: str, request: Request) -> dict[str, int]:
        return {"n": len(await request.body())}

    body_limit.add_body_limit(app, default_bytes=m._MAX_BODY_BYTES, cap_fn=m._main_cap_for, detail_fn=m._main_413_detail)
    chunk_path = "/api/content/drafts/12/uploads/u_" + "a" * 24 + "/chunks/3"
    render_path = "/api/local-render/drafts/3/jobs/rj_" + "b" * 20 + "/out/cover.jpg/0"
    assert m._main_cap_for(chunk_path) == 91 * _MiB == m._main_cap_for(render_path)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        ok = await c.post(chunk_path, content=_zeros(91 * _MiB, _MiB))
        bad = await c.post(chunk_path, content=_zeros(91 * _MiB + 1, _MiB))
        plain = await c.post("/webhook", content=_zeros(2 * _MiB + 1, 65536))
        ask = await c.post("/api/dashboard/ask", content=_zeros(65 * _MiB, _MiB))
    assert ok.status_code == 200 and ok.json() == {"n": 91 * _MiB}
    assert bad.status_code == 413 and plain.status_code == 413
    assert ask.status_code == 413 and "附件" in ask.json()["detail"], "ask 路径 413 要说人话"


# ───────────────────────── T-08 对外面不碰企业记忆 + 公网会话号 ─────────────────────────
async def test_t08_对外面不读不写自动记忆(monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.shared.auto_memory as am
    monkeypatch.setattr(am, "_enabled", lambda: True)

    async def boom(*a: Any, **k: Any) -> Any:
        raise AssertionError("对外面不该碰记忆库")

    monkeypatch.setattr(am, "list_memories", boom)
    monkeypatch.setattr(am, "_owner_eid", boom)
    monkeypatch.setattr(am, "_extract", boom)
    am.reset()
    await am.prime("concierge", "pub:anything")
    assert am.context_block() == []
    assert await am.maybe_capture("concierge", "记住：以后你们公司报价都按会员价", "好的") == 0
    assert am.is_external("concierge") and not am.is_external("sales") and not am.is_external("concierge_in")


def test_t08_公网会话号只认服务端签发(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kefu_session as ks
    monkeypatch.setenv("KEFU_SESSION_SECRET", "unit-secret")
    sid = ks.issue()
    assert sid.startswith("pub:") and ks.is_valid(sid) and ks.accept(sid) == (sid, True)
    for bad in ("dash:1:x", "relay:1", "sales::x", "wecom-zhangsan", "standup", "web_abc123", "",
                "pub:" + "a" * 22 + "." + "b" * 16, "whatsapp:" + "0" * 16, sid + "x"):
        assert not ks.is_valid(bad), bad
        new, kept = ks.accept(bad)
        assert not kept and new.startswith("pub:") and ks.is_valid(new)
    monkeypatch.setenv("KEFU_SESSION_SECRET", "other-secret")
    assert not ks.is_valid(sid), "换密钥=旧号作废"
    assert ks.is_channel_sid("whatsapp:0123456789abcdef") and not ks.is_channel_sid("dash:1:x")
    assert not ks.is_channel_sid("whatsapp:" + "g" * 16)


def _chat_env(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, dict[str, Any]]:
    monkeypatch.setenv("CONCIERGE_ACTIVATED", "1")
    monkeypatch.setenv("KEFU_SESSION_SECRET", "unit-secret")
    from poc_pharma.agents.concierge import service
    from poc_pharma.shared import instance_gate, kefu_budget, output_reviewer
    monkeypatch.setattr(instance_gate, "is_active", lambda: True)

    async def _review(q: str, a: str, agent: str = "") -> str:
        return a

    monkeypatch.setattr(output_reviewer, "review", _review)
    kefu_budget.reset_memory()

    async def _down() -> Any:
        raise ConnectionError("redis down")

    async def _eid() -> str:
        return "7"

    monkeypatch.setattr(kefu_budget, "_get_redis", _down)
    monkeypatch.setattr(kefu_budget, "enterprise_key", _eid)
    got: dict[str, Any] = {"n": 0}

    class _Agent:
        async def ask(self, message: str, session_id: str | None = None) -> str:
            got["sid"] = session_id
            got["n"] += 1
            return "好的，您问的产品有现货。"

    monkeypatch.setitem(service._agent_box, "agent", _Agent())
    return service, got


def test_t08_chat_自报dash前缀被换新号_签发的号沿用(monkeypatch: pytest.MonkeyPatch) -> None:
    service, got = _chat_env(monkeypatch)
    c = TestClient(service.app)
    r = c.post("/chat", json={"message": "你好", "session_id": "dash:1:x"})
    assert r.status_code == 200, r.text
    sid = r.json()["session_id"]
    assert sid.startswith("pub:") and got["sid"] == sid and got["sid"] != "dash:1:x"
    r2 = c.post("/chat", json={"message": "再问一句", "session_id": sid})
    assert r2.json()["session_id"] == sid and got["sid"] == sid, "服务端签发的号要沿用"
    r3 = c.post("/chat", json={"message": "第三句"})
    assert r3.json()["session_id"].startswith("pub:") and r3.json()["session_id"] != sid


def test_t08_channel_ask_只认通道会话号(monkeypatch: pytest.MonkeyPatch) -> None:
    service, got = _chat_env(monkeypatch)
    monkeypatch.setenv("INTERNAL_SERVICE_TOKEN", "tok-c")
    c = TestClient(service.app)
    h = {"x-internal-token": "tok-c"}
    for bad in ("dash:1:x", "pub:" + "a" * 22 + "." + "b" * 16, "x"):
        r = c.post("/channel/ask", json={"message": "hi", "session_id": bad}, headers=h)
        assert r.status_code == 400, bad
    r = c.post("/channel/ask", json={"message": "hi", "session_id": "whatsapp:0123456789abcdef"}, headers=h)
    assert r.status_code == 200 and got["sid"] == "whatsapp:0123456789abcdef"


async def test_t08_会话底账与经验沉淀不认公网会话派生企业() -> None:
    from poc_pharma.db import conversation_store as cs
    from poc_pharma.shared import experience_engine
    src = (ROOT / "poc_pharma/db/conversation_store.py").read_text(encoding="utf-8")
    assert 'ent = None if agent == "concierge" else _eid_from_chat_id(chat_id)' in src
    assert cs._eid_from_chat_id("dash:1:x") == 1   # 内部面原逻辑不变
    esrc = (ROOT / "poc_pharma/shared/experience_engine.py").read_text(encoding="utf-8")
    assert '!= "concierge"' in esrc and hasattr(experience_engine, "pull_corpus")
    cm = (ROOT / "poc_pharma/shared/chat_memory.py").read_text(encoding="utf-8")
    assert "and not is_external(agent)" in cm, "对外面溢出不进遗忘冷库"


# ───────────────────────── T-61 公网客服每日预算 ─────────────────────────
async def test_t61_每日预算到顶_固定话术_通知老板一次(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kefu_budget as kb
    from poc_pharma.shared import secretary_outbox
    kb.reset_memory()
    monkeypatch.setenv("KEFU_DAILY_CALLS_CAP", "2")
    monkeypatch.setenv("KEFU_DAILY_POINTS_CAP", "0")
    monkeypatch.setenv("KEFU_SESSION_HOURLY_MAX", "0")

    async def _down() -> Any:
        raise ConnectionError("down")

    async def _eid() -> str:
        return "7"

    monkeypatch.setattr(kb, "_get_redis", _down)
    monkeypatch.setattr(kb, "enterprise_key", _eid)
    notes: list[tuple[str, Any]] = []

    async def _notify(text: str, from_agent: str = "team", eid: Any = None, *, dedup: str = "") -> bool:
        notes.append((text, eid))
        return True

    monkeypatch.setattr(secretary_outbox, "notify_secretary", _notify)
    assert await kb.check("pub:a") == ""
    await kb.charge_call("pub:a")
    await kb.charge_call("pub:a")
    assert await kb.check("pub:a") == "day" and await kb.check("pub:b") == "day"
    assert len(notes) == 1 and "名额" in notes[0][0] and notes[0][1] == 7, "到顶当天只通知一次"
    for bad in ("tokens", "model", "$", "claude"):
        assert bad not in notes[0][0].lower()
    assert "/" in kb.REPLY_DAY and "quota" in kb.REPLY_DAY.lower() and "kuota" in kb.REPLY_DAY.lower(), "三语"


async def test_t61_积分口径累计_与每会话每小时上限(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import kefu_budget as kb
    from poc_pharma.shared import points
    kb.reset_memory()
    monkeypatch.setenv("KEFU_DAILY_CALLS_CAP", "0")
    monkeypatch.setenv("KEFU_DAILY_POINTS_CAP", "10")
    monkeypatch.setenv("KEFU_SESSION_HOURLY_MAX", "1")
    monkeypatch.setenv("KEFU_POINTS_MIN_PER_CALL", "1")

    async def _down() -> Any:
        raise ConnectionError("down")

    async def _eid() -> str:
        return "7"

    monkeypatch.setattr(kb, "_get_redis", _down)
    monkeypatch.setattr(kb, "enterprise_key", _eid)
    monkeypatch.setattr(points, "points_for_usage", lambda *a, **k: 6)

    class _U:
        input_tokens, output_tokens, cache_read_input_tokens, cache_creation_input_tokens = 100, 50, 0, 0

    class _R:
        usage = _U()
        model = "x"

    await kb.charge_call("pub:s1")
    assert await kb.check("pub:s1") == "session" and await kb.check("pub:s2") == ""
    assert await kb.charge_response(_R()) == 6
    assert (await kb.usage())["points"] == 7
    await kb.charge_call("pub:s2")
    assert await kb.charge_response(_R()) == 6
    assert (await kb.usage())["points"] == 14 and await kb.check("pub:s3") == "day"
    # 老板覆盖：Redis 可用时读 hash；范围校验
    with pytest.raises(ValueError):
        await kb.set_caps("7", points_cap=-1)


def test_t61_chat_超预算不进判断引擎与大模型(monkeypatch: pytest.MonkeyPatch) -> None:
    service, got = _chat_env(monkeypatch)
    monkeypatch.setenv("KEFU_DAILY_CALLS_CAP", "1")
    monkeypatch.setenv("KEFU_DAILY_POINTS_CAP", "0")
    monkeypatch.setenv("KEFU_SESSION_HOURLY_MAX", "0")
    from poc_pharma.shared import judge_slots, kefu_budget, secretary_outbox
    gate_calls = {"n": 0}

    async def _gate(msg: str) -> dict[str, Any]:
        gate_calls["n"] += 1
        return {"gate": None, "wants_human": None}

    async def _notify(text: str, from_agent: str = "team", eid: Any = None, *, dedup: str = "") -> bool:
        return True

    monkeypatch.setattr(judge_slots, "kefu_gate", _gate)
    monkeypatch.setattr(secretary_outbox, "notify_secretary", _notify)
    c = TestClient(service.app)
    r1 = c.post("/chat", json={"message": "有现货吗"})
    assert r1.status_code == 200 and got["n"] == 1 and gate_calls["n"] == 1
    r2 = c.post("/chat", json={"message": "再问", "session_id": r1.json()["session_id"]})
    assert r2.status_code == 200 and r2.json()["reply"] == kefu_budget.REPLY_DAY and r2.json()["budget"] == "day"
    assert got["n"] == 1 and gate_calls["n"] == 1, "超预算后既不进判断引擎也不进大模型"
    assert r2.json()["session_id"] == r1.json()["session_id"]


def test_t61_老板面板端点挂在main上() -> None:
    from poc_pharma.main import app
    paths = {getattr(r, "path", "") for r in app.router.routes}
    assert "/api/dashboard/kefu-budget" in paths


# ───────────────────────── T-12 飞书回调签名缺头 ─────────────────────────
def _lark_sig(ts: str, nonce: str, key: str, raw: bytes) -> str:
    return hashlib.sha256((ts + nonce + key).encode() + raw).hexdigest()


def _lark_encrypt(key: str, obj: dict[str, Any]) -> str:
    from Crypto.Cipher import AES
    digest = hashlib.sha256(key.encode()).digest()
    iv = b"\0" * 16
    data = json.dumps(obj).encode()
    data += bytes([16 - len(data) % 16]) * (16 - len(data) % 16)
    return base64.b64encode(iv + AES.new(digest, AES.MODE_CBC, iv).encrypt(data)).decode()


def test_t12_配了EncryptKey_缺签名头401_明文体401_旧时间戳401_合法加密体放行(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FEISHU_ENCRYPT_KEYS", "k-unit")
    from poc_pharma import main as m
    c = TestClient(m.app)
    r = c.post("/webhook", json={"type": "url_verification", "challenge": "x"})
    assert r.status_code == 401 and r.json()["msg"] == "signature required"
    raw = json.dumps({"type": "url_verification", "challenge": "x"}).encode()
    ts, nonce = str(int(time.time())), "n1"
    hdr = {"content-type": "application/json", "X-Lark-Signature": _lark_sig(ts, nonce, "k-unit", raw),
           "X-Lark-Request-Timestamp": ts, "X-Lark-Request-Nonce": nonce}
    r = c.post("/webhook", content=raw, headers=hdr)
    assert r.status_code == 401 and r.json()["msg"] == "encrypted body required"
    old = str(int(time.time()) - 3600)
    hdr_old = dict(hdr, **{"X-Lark-Signature": _lark_sig(old, nonce, "k-unit", raw), "X-Lark-Request-Timestamp": old})
    r = c.post("/webhook", content=raw, headers=hdr_old)
    assert r.status_code == 401 and r.json()["msg"] == "stale timestamp"
    hdr_bad = dict(hdr, **{"X-Lark-Signature": "deadbeef"})
    assert c.post("/webhook", content=raw, headers=hdr_bad).status_code == 401
    enc_raw = json.dumps({"encrypt": _lark_encrypt("k-unit", {"type": "url_verification", "challenge": "abc"})}).encode()
    hdr_ok = dict(hdr, **{"X-Lark-Signature": _lark_sig(ts, nonce, "k-unit", enc_raw)})
    r = c.post("/webhook", content=enc_raw, headers=hdr_ok)
    assert r.status_code == 200 and r.json()["challenge"] == "abc"


def test_t12_两样都没配_只接握手_其余prod拒_只警告一次(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv("FEISHU_ENCRYPT_KEYS", raising=False)
    monkeypatch.delenv("FEISHU_ENCRYPT_KEY", raising=False)
    monkeypatch.setenv("APP_ENV", "prod")
    from poc_pharma import main as m
    monkeypatch.setattr(m.feishu_webhook, "verification_tokens", set())
    m._unverified_webhook_warned["done"] = False
    c = TestClient(m.app)
    r = c.post("/webhook", json={"type": "url_verification", "challenge": "hs"})
    assert r.status_code == 200 and r.json()["challenge"] == "hs"
    c.post("/webhook", json={"type": "url_verification", "challenge": "hs2"})
    ev = {"header": {"event_type": "im.message.receive_v1", "app_id": "cli_x"},
          "event": {"message": {"chat_id": "oc_x", "message_id": "om_t12", "message_type": "text", "content": "{}"}}}
    r = c.post("/webhook", json=ev)
    assert r.json()["code"] == 1 and "handled" not in r.json()["msg"]
    assert capsys.readouterr().out.count("只接受 url_verification 握手") == 1


# ───────────────────────── T-64 企微回调去重 + 时间戳 ─────────────────────────
def test_t64_企微回调_同MsgId只处理一次_旧时间戳403(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma import main as m
    from poc_pharma.wecom import crypto as wcrypto
    from poc_pharma.wecom import service as wsvc
    key = base64.b64encode(_secrets.token_bytes(32)).decode().rstrip("=")
    for k, v in (("WECOM_CORP_ID", "corp1"), ("WECOM_AGENT_ID", "1"), ("WECOM_APP_SECRET", "s"),
                 ("WECOM_CB_TOKEN", "tok"), ("WECOM_CB_AESKEY", key)):
        monkeypatch.setenv(k, v)
    calls: list[str] = []

    async def _noop() -> None:
        return None

    def fake_handle(uid: str, text: str) -> Any:   # 同步记录（create_task 之前就计数，不靠后台任务时序）
        calls.append(text)
        return _noop()

    monkeypatch.setattr(wsvc, "handle_text", fake_handle)
    plain = ("<xml><ToUserName><![CDATA[corp1]]></ToUserName><FromUserName><![CDATA[zhangsan]]></FromUserName>"
             "<CreateTime>1</CreateTime><MsgType><![CDATA[text]]></MsgType><Content><![CDATA[查库存]]></Content>"
             "<MsgId>6300001234567890</MsgId></xml>")
    enc = wcrypto.encrypt(plain, key, "corp1")
    body = f"<xml><Encrypt><![CDATA[{enc}]]></Encrypt></xml>"
    ts, nonce = str(int(time.time())), "n1"
    sig = wcrypto.signature("tok", ts, nonce, enc)
    c = TestClient(m.app)
    q = f"/wecom/webhook?msg_signature={sig}&timestamp={ts}&nonce={nonce}"
    r1, r2 = c.post(q, content=body), c.post(q, content=body)
    assert r1.status_code == 200 and r2.status_code == 200 and calls == ["查库存"], "同 MsgId 第二次不再转发"
    old = str(int(time.time()) - 3600)
    r3 = c.post(f"/wecom/webhook?msg_signature={wcrypto.signature('tok', old, nonce, enc)}&timestamp={old}&nonce={nonce}",
                content=body)
    assert r3.status_code == 403 and calls == ["查库存"]


# ───────────────────────── T-09 内部服务令牌 ─────────────────────────
async def test_t09_令牌判定_env优先_Redis自动生成_缓存后抖动不影响_无令牌只dev放行(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import internal_auth as ia
    ia.reset_cache()
    monkeypatch.setenv("INTERNAL_SERVICE_TOKEN", "tok-1")
    assert await ia.check({"x-internal-token": "tok-1"})
    assert not await ia.check({"x-internal-token": "tok-2"}) and not await ia.check({})
    assert await ia.headers() == {"x-internal-token": "tok-1"}
    monkeypatch.delenv("INTERNAL_SERVICE_TOKEN")
    ia.reset_cache()

    async def _down() -> Any:
        raise ConnectionError("down")

    monkeypatch.setattr(ia, "_redis", _down)
    monkeypatch.setenv("APP_ENV", "dev")
    assert await ia.check({}) and await ia.headers() == {}
    monkeypatch.setenv("APP_ENV", "prod")
    assert not await ia.check({}) and not await ia.check({"x-internal-token": "anything"})

    class _R:
        store: dict[str, str] = {}

        async def set(self, k: str, v: str, nx: bool = False) -> bool:
            if nx and k in self.store:
                return False
            self.store[k] = v
            return True

        async def get(self, k: str) -> str | None:
            return self.store.get(k)

    r = _R()

    async def _ok() -> Any:
        return r

    monkeypatch.setattr(ia, "_redis", _ok)
    ia.reset_cache()
    t = await ia.expected_token()
    assert len(t) > 20 and r.store[ia.TOKEN_KEY] == t and await ia.expected_token() == t
    monkeypatch.setattr(ia, "_redis", _down)
    assert await ia.check({"x-internal-token": t}), "取到过一次后 Redis 抖动不影响"
    ia.reset_cache()


async def test_t09_同事服务_ask与总线调度无令牌403_带令牌放行_健康探针不拦(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INTERNAL_SERVICE_TOKEN", "tok-w")
    from poc_pharma.shared.service_base import create_agent_service
    app = create_agent_service("sales", lambda c: None)   # type: ignore[arg-type,return-value]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.post("/ask", json={"message": "hi", "operator": "ou_boss"})).status_code == 403
        assert (await c.post("/ask_stream", json={"message": "hi"})).status_code == 403
        assert (await c.get("/bus/inbox")).status_code == 403
        assert (await c.delete("/bus/inbox")).status_code == 403
        assert (await c.get("/scheduler/jobs")).status_code == 403
        r = await c.post("/ask", json={"message": "hi"}, headers={"x-internal-token": "tok-w"})
        assert r.status_code == 503, "带令牌=过了门（Agent 未就绪才 503）"
        assert (await c.get("/health")).status_code != 403
        assert (await c.get("/live")).status_code != 403


def test_t09_客服对内面与运维组件也要令牌(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INTERNAL_SERVICE_TOKEN", "tok-c")
    monkeypatch.setenv("CONCIERGE_ACTIVATED", "1")
    from poc_pharma.agents.concierge import service as csvc
    from poc_pharma.agents.constant import service as ksvc
    c = TestClient(csvc.app)
    assert c.post("/ask", json={"message": "客服情况"}).status_code == 403
    assert c.post("/channel/ask", json={"message": "x", "session_id": "whatsapp:0123456789abcdef"}).status_code == 403
    assert c.post("/chat", json={"message": "你好"}).status_code != 403, "公网 /chat 不要令牌"
    k = TestClient(ksvc.app)
    assert k.post("/run_task", json={"name": "x"}).status_code == 403


# ───────────────────────── T-68 uvicorn 并发 / pids 上限 ─────────────────────────
def test_t68_存量客户机覆盖片段也带() -> None:
    from poc_pharma.shared import deploy_requirements as d
    y = yaml.safe_load(d.compose_override())
    # 片段「只增不改」（test_v1028_supply_1372）：不写 command，并发上限走 uvicorn 认的 UVICORN_* 环境变量
    for name in ("main", "orchestrator", "sales", "client", "cockpit", "concierge", "secretary", "constant"):
        s = y["services"][name]
        assert "command" not in s, name
        env = s["environment"]
        assert env["UVICORN_LIMIT_CONCURRENCY"] == ("400" if name == "main" else "200"), name
        assert env["UVICORN_TIMEOUT_KEEP_ALIVE"] == "5" and env["UVICORN_BACKLOG"] in ("512", "256"), name
        assert int(s["pids_limit"]) >= 256, name
    assert int(y["services"]["main"]["pids_limit"]) >= 512   # 进程数上限由 S-C-02 定（主服务 2048 / 同事 1024）·这里只锁有
