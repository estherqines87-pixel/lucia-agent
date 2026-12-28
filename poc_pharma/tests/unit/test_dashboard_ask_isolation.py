"""对话端点企业/用户隔离的「前线守卫」测试（补强）。

钉死 /api/dashboard/ask 的三条隔离不变量：
  1. chat_id 由服务端从登录会话派生 `dash:{eid}:{uid}:{conv}`，前端传的 chat_id 被忽略——伪造不了别家会话身份。
  2. 无企业 / 无用户归属（eid/uid None）→ 403，绝不落进 dash:None:None 共享桶串企业。
  3. conv 段消毒（去掉非字母数字），防注入伪造 chat_id 结构。
另测 conversation_store._eid_from_chat_id 只信任合法 dash: 前缀的数字企业段。

下游 conversation_store 的企业过滤已在 test_conversation_store.py 覆盖；这里专测此前未覆盖的入口派生 + 守卫。
"""
from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from poc_pharma import dashboard_api
from poc_pharma.dashboard_api import router
from poc_pharma.db.conversation_store import _eid_from_chat_id


@pytest.fixture
def api_app():
    app = FastAPI()
    app.include_router(router)
    return app


@pytest.fixture
def _pass_gates(monkeypatch):
    """让 current_user 的实例软停 + 企业有效复查恒放行——把焦点留给 dashboard_ask 自己的隔离守卫。"""
    async def _active(eid):
        return True
    monkeypatch.setattr(dashboard_api.webauth, "enterprise_active", _active)
    import poc_pharma.shared.instance_gate as ig
    monkeypatch.setattr(ig, "is_suspended", lambda: False)


def _mock_session(monkeypatch, sess):
    async def fake_get_session(tok):
        return sess
    monkeypatch.setattr(dashboard_api.webauth, "get_session", fake_get_session)


def _capture_forward(monkeypatch):
    """拦截 httpx 转发，捕获实际发给 agent /ask 的 chat_id / operator。"""
    captured: dict = {}

    class FakeResp:
        status_code = 200

        def json(self):
            return {"reply": "ok"}

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None):
            captured["chat_id"] = (json or {}).get("chat_id")
            captured["operator"] = (json or {}).get("operator")
            return FakeResp()

    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    return captured


async def _ask(app, body):
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as ac:
        return await ac.post("/api/dashboard/ask", json=body,
                             headers={"X-Session-Token": "TOK"})


async def test_无企业归属_403(api_app, monkeypatch, _pass_gates):
    # legacy / 未绑企业的会话不能进对话——否则派生成 dash:None:None 共享桶串企业
    _mock_session(monkeypatch, {"role": "boss", "enterprise_id": None, "user_id": 5})
    r = await _ask(api_app, {"message": "你好"})
    assert r.status_code == 403


async def test_无用户归属_403(api_app, monkeypatch, _pass_gates):
    _mock_session(monkeypatch, {"role": "boss", "enterprise_id": 1, "user_id": None})
    r = await _ask(api_app, {"message": "你好"})
    assert r.status_code == 403


async def test_chat_id_服务端派生_忽略前端伪造(api_app, monkeypatch, _pass_gates):
    _mock_session(monkeypatch, {"role": "boss", "enterprise_id": 7, "user_id": 3, "open_id": "o7"})
    cap = _capture_forward(monkeypatch)
    # 前端恶意传 chat_id 想伪造成别家企业(999)——必须被忽略，用服务端会话派生的
    r = await _ask(api_app, {"message": "hi", "conv": "deal", "chat_id": "dash:999:888:evil"})
    assert r.status_code == 200
    assert cap["chat_id"] == "dash:7:3:deal"
    assert cap["operator"] == "o7"


async def test_conv_消毒防注入(api_app, monkeypatch, _pass_gates):
    _mock_session(monkeypatch, {"role": "boss", "enterprise_id": 7, "user_id": 3, "open_id": "o7"})
    cap = _capture_forward(monkeypatch)
    # conv 里塞冒号/斜杠想撑出额外 chat_id 段 → 必须被去成纯字母数字，结构无法被篡改
    r = await _ask(api_app, {"message": "hi", "conv": "a:9:b/../x"})
    assert r.status_code == 200
    assert cap["chat_id"] == "dash:7:3:a9bx"


def test_eid_from_chat_id_只信合法dash前缀():
    assert _eid_from_chat_id("dash:7:3:main") == 7
    assert _eid_from_chat_id("dash:42:1:x") == 42
    # 非 dash / 非数字企业段 / 空 → None（绝不把别的 chat_id 误判成某企业）
    assert _eid_from_chat_id("workbuddy-secretary") is None
    assert _eid_from_chat_id("dash:abc:3:x") is None
    assert _eid_from_chat_id("") is None
    assert _eid_from_chat_id(None) is None
