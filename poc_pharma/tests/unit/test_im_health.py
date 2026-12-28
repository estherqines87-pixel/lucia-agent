# ruff: noqa: N802
"""IM 通道接口健康：通道无关计数口径 + 中央按通道判定 + 只计数不存原文。"""
from __future__ import annotations

import json

import pytest

from poc_pharma.shared import error_signatures as es
from poc_pharma.tests.unit.patrol_fake_redis import FakeRedis


@pytest.fixture
def r(monkeypatch):
    fr = FakeRedis()
    monkeypatch.setattr(es, "_redis_cli", fr)
    return fr


def test_计数字段_通道名正则_种类固定枚举():
    assert es.im_field("feishu", "token_fail") == "feishu|token_fail"
    assert es.im_field("telegram", "ok_call") == "telegram|ok_call"          # 新通道不写死名单也纳入
    assert es.im_field("whats_app2", "send_fail") == "whats_app2|send_fail"
    for ch, kind in (("Feishu", "ok_call"), ("feishu", "boom"), ("x", "ok_call"), ("a" * 30, "ok_call"),
                     ("fei shu", "ok_call"), ("feishu|x", "ok_call"), ("../etc", "ok_call"), ("", "ok_call")):
        assert es.im_field(ch, kind) is None
    assert es.valid_im_field("wecom|verify_fail")
    assert not es.valid_im_field("wecom|verify_fail|x")
    assert not es.valid_im_field("wecom_verify_fail")


def test_上报清洗_只认合规字段_有上限():
    raw = {"feishu|ok_call": 9, "feishu|token_fail": "3", "evil text|ok_call": 5, "feishu|hack": 1,
           "wecom|send_fail": -1, "wecom|api_error": 10**9}
    assert es.sanitize_im_counts(raw) == {"feishu|ok_call": 9, "feishu|token_fail": 3}
    many = {f"ch{i:02d}|ok_call": 1 for i in range(100)}
    assert len(es.sanitize_im_counts(many)) == es.IM_MAX_FIELDS
    assert es.sanitize_im_counts("not a dict") == {}


async def test_note_计数落小时桶_不合规静默忽略(r):
    from poc_pharma.shared import im_health
    await im_health.note_async("whatsapp", "send_fail")
    await im_health.note_async("whatsapp", "send_fail")
    await im_health.note_async("WhatsApp", "send_fail")       # 大写=不合规
    await im_health.note_async("whatsapp", "message text")    # 种类外
    cnt = await r.hgetall(f"im:cnt:{es._hour()}")
    assert cnt == {"whatsapp|send_fail": "2"}


async def test_上报带im计数_增量提交(r):
    await es.bump("im", "feishu|api_error", 4)
    await es.bump("im", "feishu|ok_call", 6)
    rep = await es.build_report(r)
    assert rep["im"] == {"feishu|api_error": 4, "feishu|ok_call": 6}
    await es.commit_report(r, rep["hours"], rep["_snap"])
    rep2 = await es.build_report(r)
    assert rep2["im"] == {}


async def test_飞书客户端_调用成功失败与令牌失败都计数(r, monkeypatch):
    import asyncio

    from poc_pharma.feishu import client as fc

    class _Resp:
        def __init__(self, d):
            self._d = d

        def json(self):
            return self._d

    class _C:
        def __init__(self):
            self.n = 0

        async def post(self, url, json=None, timeout=None):  # noqa: A002
            return _Resp({"code": 99991663, "msg": "app secret invalid"})

        async def request(self, method, url, headers=None, json=None, timeout=None):  # noqa: A002
            self.n += 1
            return _Resp({"code": 0 if self.n == 1 else 1254003, "msg": "x", "data": {}})
    c = _C()
    monkeypatch.setattr(fc, "get_client", lambda: c)
    cli = fc.FeishuClient(app_id="cli_real", app_secret="sec_real", mock_mode=False)
    with pytest.raises(RuntimeError):
        await cli.get_tenant_access_token()
    cli.tenant_access_token = "t-x"
    from datetime import datetime, timedelta
    cli._token_expires_at = datetime.now() + timedelta(hours=1)
    await cli.call_api("GET", "/im/v1/chats")
    await cli.call_api("GET", "/im/v1/chats")
    await asyncio.sleep(0.05)
    cnt = await r.hgetall(f"im:cnt:{es._hour()}")
    assert cnt == {"feishu|token_fail": "1", "feishu|ok_call": "1", "feishu|api_error": "1"}
    assert "secret" not in json.dumps(cnt)


async def test_企业微信_发送失败与成功计数(r, monkeypatch):
    import asyncio

    import httpx

    from poc_pharma.wecom import client as wc
    monkeypatch.setenv("WECOM_AGENT_ID", "1000002")

    async def _tok():
        return "tok"
    monkeypatch.setattr(wc, "_access_token", _tok)
    calls = {"n": 0}

    class _AC:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, params=None, json=None):  # noqa: A002
            calls["n"] += 1

            class _R:
                def json(self):
                    return {"errcode": 0 if calls["n"] == 1 else 60020}
            return _R()
    monkeypatch.setattr(httpx, "AsyncClient", _AC)
    assert await wc.send_text("u1", "你好") is True
    assert await wc.send_text("u1", "再见") is False
    await asyncio.sleep(0.05)
    cnt = await r.hgetall(f"im:cnt:{es._hour()}")
    assert cnt == {"wecom|ok_call": "1", "wecom|send_fail": "1"}


def test_回调验签失败处都接了计数():
    import inspect

    from poc_pharma import main
    src = inspect.getsource(main)
    # 企微回调时间戳超 ±5 分钟也算验签失败（第 3 处）
    assert src.count('_im_count("wecom", "verify_fail")') == 3
    # Argus 事件必须带 Argus 自己的 Verification Token（别的应用的 token 不能背书）→ 第 6 处
    assert src.count('_im_count("feishu", "verify_fail")') == 6
