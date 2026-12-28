"""企业微信接入测试：crypto 回环/验签、分段、service 编排、绑定、通道默认关。"""
from __future__ import annotations

import base64
import secrets as _secrets

import pytest

from poc_pharma.wecom import client as wclient
from poc_pharma.wecom import crypto as wcrypto
from poc_pharma.wecom import service as wservice


def _gen_aeskey() -> str:
    return base64.b64encode(_secrets.token_bytes(32)).decode().rstrip("=")


# ── crypto ──

def test_crypto_roundtrip() -> None:
    """加密→解密回环，corpid 校验通过。"""
    key = _gen_aeskey()
    msg = "<xml><Content><![CDATA[你好 团队]]></Content></xml>"
    out = wcrypto.decrypt(wcrypto.encrypt(msg, key, "corp1"), key, "corp1")
    assert out == msg


def test_crypto_wrong_corpid_rejected() -> None:
    """receiveid 不符 → 拒收（防拿别家密文喂我们）。"""
    key = _gen_aeskey()
    ct = wcrypto.encrypt("hi", key, "corpA")
    with pytest.raises(wcrypto.WecomCryptoError):
        wcrypto.decrypt(ct, key, "corpB")


def test_crypto_bad_ciphertext_rejected() -> None:
    """密文乱码/长度非法 → 统一 WecomCryptoError，不崩不泄细节。"""
    key = _gen_aeskey()
    for bad in ("!!!", "", base64.b64encode(b"short").decode()):
        with pytest.raises(wcrypto.WecomCryptoError):
            wcrypto.decrypt(bad, key, "corp1")


def test_signature_verify_and_tamper() -> None:
    """签名正确通过；篡改任一字段拒绝；空签名拒绝。"""
    sig = wcrypto.signature("tok", "123", "n1", "cipher")
    assert wcrypto.verify_signature("tok", "123", "n1", "cipher", sig)
    assert not wcrypto.verify_signature("tok", "123", "n1", "cipher2", sig)
    assert not wcrypto.verify_signature("tok", "123", "n1", "cipher", "")


# ── client 分段 ──

def test_split_text_chinese_boundary() -> None:
    """中文按字节上限切段：不截断字符、拼回原文。"""
    text = "药" * 1000  # 3000 字节 utf-8
    segs = wclient.split_text(text, seg_bytes=1800)
    assert len(segs) == 2
    assert "".join(segs) == text
    assert all(len(s.encode()) <= 1800 for s in segs)
    assert wclient.split_text("") == []


# ── service ──

def test_configured_requires_all_env(monkeypatch) -> None:
    """五件 env 缺一 → 通道禁用（向后兼容默认关）。"""
    for k in wservice._REQUIRED_ENV:
        monkeypatch.delenv(k, raising=False)
    assert not wservice.configured()
    for k in wservice._REQUIRED_ENV:
        monkeypatch.setenv(k, "x")
    assert wservice.configured()
    monkeypatch.delenv("WECOM_CB_AESKEY", raising=False)
    assert not wservice.configured()


class _FakeConn:
    def __init__(self, row):
        self._row = row

    async def fetchrow(self, *a):
        return self._row


class _FakeCtx:
    def __init__(self, row):
        self._row = row

    async def __aenter__(self):
        return _FakeConn(self._row)

    async def __aexit__(self, *a):
        return False


async def test_operator_of_bound_uses_feishu_open_id(monkeypatch) -> None:
    """已绑账号且有飞书 open_id → 统一用它（RBAC/记忆/积分同源）。"""
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", lambda: _FakeCtx({"feishu_open_id": "ou_abc"}))
    assert await wservice.operator_of("zhangsan") == "ou_abc"


async def test_operator_of_unbound_degrades(monkeypatch) -> None:
    """没绑 → wecom:<userid> 诚实降级（RBAC 开了落 default，与未绑飞书同口径）。"""
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", lambda: _FakeCtx(None))
    assert await wservice.operator_of("lisi") == "wecom:lisi"


async def test_detect_bind_code_explicit_and_plain() -> None:
    """「绑定 <码>」显式识别；普通聊天 → None（绝不误判）。"""
    assert await wservice._detect_bind_code("绑定 AB12CD") == "AB12CD"
    assert await wservice._detect_bind_code("bind: XY99ZZ") == "XY99ZZ"
    assert await wservice._detect_bind_code("今天卖了多少钱") is None


def test_parse_incoming_xml() -> None:
    """明文 XML 解析出 msg_type/userid/content；坏 XML → 空 dict 不抛。"""
    xml = ("<xml><ToUserName><![CDATA[corp1]]></ToUserName>"
           "<FromUserName><![CDATA[zhangsan]]></FromUserName>"
           "<MsgType><![CDATA[text]]></MsgType>"
           "<Content><![CDATA[查下库存]]></Content></xml>")
    m = wservice.parse_incoming_xml(xml)
    assert m == {"msg_type": "text", "userid": "zhangsan", "content": "查下库存",
                 "media_id": "", "format": "", "file_name": ""}
    assert wservice.parse_incoming_xml("<<<不是XML") == {}


async def test_handle_text_forwards_to_nova_and_replies(monkeypatch) -> None:
    """正常消息：转 Nova(/ask 带 operator+按人 chat_id) → 回复经企微私信发回。"""
    sent: list[tuple[str, str]] = []

    async def fake_send(userid: str, text: str) -> bool:
        sent.append((userid, text))
        return True

    monkeypatch.setattr(wclient, "send_text", fake_send)
    from poc_pharma.db import db_client
    monkeypatch.setattr(db_client, "get_connection", lambda: _FakeCtx({"feishu_open_id": "ou_boss"}))
    from poc_pharma.shared import go_live, instance_gate, points
    monkeypatch.setattr(instance_gate, "is_active", lambda: True)
    monkeypatch.setattr(go_live, "is_online", lambda: True)

    async def fake_state(op):
        return {"ok": True}

    monkeypatch.setattr(points, "operator_state", fake_state)

    calls: list[dict] = []

    class _FakeResp:
        status_code = 200

        def json(self):
            return {"reply": "库存充足，明细已发台账。"}

    class _FakeHttp:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None):
            calls.append({"url": url, "json": json})
            return _FakeResp()

    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", _FakeHttp)
    await wservice.handle_text("zhangsan", "查下库存")
    assert calls and calls[0]["json"]["operator"] == "ou_boss"
    assert calls[0]["json"]["chat_id"] == "wecom-zhangsan"
    assert sent == [("zhangsan", "库存充足，明细已发台账。")]


async def test_handle_text_bind_path(monkeypatch) -> None:
    """绑定消息：走绑定不转 Nova，回执带账号身份。"""
    sent: list[str] = []

    async def fake_send(userid: str, text: str) -> bool:
        sent.append(text)
        return True

    monkeypatch.setattr(wclient, "send_text", fake_send)
    from poc_pharma.shared import webauth

    async def fake_bind(code: str, userid: str):
        assert (code, userid) == ("AB12CD", "zhangsan")
        return {"ok": True, "user": {"account": "a@b.c", "role": "boss", "status": "active"}}

    monkeypatch.setattr(webauth, "bind_wecom_by_code", fake_bind)
    await wservice.handle_text("zhangsan", "绑定 AB12CD")
    assert sent and "已把你的企业微信和账号 a@b.c 绑定" in sent[0] and "老板" in sent[0]


async def test_handle_text_suspended_gate(monkeypatch) -> None:
    """实例被远程停用 → 只回停机话术，绝不转 Nova（与飞书同口径）。"""
    sent: list[str] = []

    async def fake_send(userid: str, text: str) -> bool:
        sent.append(text)
        return True

    monkeypatch.setattr(wclient, "send_text", fake_send)
    from poc_pharma.shared import instance_gate
    monkeypatch.setattr(instance_gate, "is_active", lambda: False)
    await wservice.handle_text("zhangsan", "查库存")
    assert sent == [instance_gate.suspend_message()]


async def test_bind_wecom_by_code_invalid_code(monkeypatch) -> None:
    """认领码无效 → error，不碰数据库。"""
    from poc_pharma.shared import webauth

    async def fake_consume(code: str):
        return None

    monkeypatch.setattr(webauth, "consume_claim_code", fake_consume)
    r = await webauth.bind_wecom_by_code("BADCOD", "zhangsan")
    assert "error" in r


# ── 应用端多 IM 面板真探活（绝不摆设）──

async def test_wechat_probe_unset_is_off(monkeypatch) -> None:
    """WECHAT_GATEWAY_URL 未配 → 灰灯 False（不探测不假装）。"""
    from poc_pharma import dashboard_api
    monkeypatch.delenv("WECHAT_GATEWAY_URL", raising=False)
    assert await dashboard_api._wechat_gateway_alive() is False


async def test_wechat_probe_alive_and_cached(monkeypatch) -> None:
    """gateway 有响应（含 4xx）=在线；60s 内走缓存不重复探。"""
    from poc_pharma import dashboard_api
    monkeypatch.setenv("WECHAT_GATEWAY_URL", "http://gw.test:1")
    dashboard_api._WECHAT_PROBE_CACHE.update(ts=0.0, on=False)
    hits = {"n": 0}

    class _Resp:
        status_code = 401  # gateway 未授权也算活着

    class _Http:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, url):
            hits["n"] += 1
            return _Resp()

    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", _Http)
    assert await dashboard_api._wechat_gateway_alive() is True
    assert await dashboard_api._wechat_gateway_alive() is True  # 第二次走缓存
    assert hits["n"] == 1
    dashboard_api._WECHAT_PROBE_CACHE.update(ts=0.0, on=False)  # 清缓存不污染别的测试
