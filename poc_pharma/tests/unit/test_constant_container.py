"""常态Agent 容器化：dispatch HTTP 优先 + 失败回退本地（零回归契约）+ 服务端点。"""
from __future__ import annotations

from poc_pharma.shared import constant_agent as ca


async def test_dispatch_无URL时走本地(monkeypatch) -> None:
    monkeypatch.delenv("CONSTANT_AGENT_URL", raising=False)
    called = {}

    async def _fake_local(name, params=None):
        called["local"] = name
        return {"ok": True, "capability": name, "result": {"note": "local"}}
    monkeypatch.setattr(ca, "run_task", _fake_local)
    r = await ca.dispatch("kb_onboarding")
    assert called.get("local") == "kb_onboarding" and r["ok"]


async def test_dispatch_有URL时走容器(monkeypatch) -> None:
    monkeypatch.setenv("CONSTANT_AGENT_URL", "http://constant:8000")

    class _Resp:
        status_code = 200

        def json(self):
            return {"ok": True, "capability": "kb_onboarding", "result": {"note": "remote"}}

    class _Client:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, json=None):
            assert url.endswith("/run_task") and json["name"] == "kb_onboarding"
            return _Resp()

    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", _Client)

    async def _local_should_not_run(name, params=None):
        raise AssertionError("有URL且容器成功→不该回退本地")
    monkeypatch.setattr(ca, "run_task", _local_should_not_run)
    r = await ca.dispatch("kb_onboarding")
    assert r["result"]["note"] == "remote"


async def test_dispatch_容器挂了回退本地_零回归(monkeypatch) -> None:
    monkeypatch.setenv("CONSTANT_AGENT_URL", "http://constant:8000")

    class _Client:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def post(self, url, json=None):
            raise ConnectionError("容器不可达")

    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", _Client)

    async def _fake_local(name, params=None):
        return {"ok": True, "capability": name, "result": {"note": "fallback-local"}}
    monkeypatch.setattr(ca, "run_task", _fake_local)
    r = await ca.dispatch("kb_onboarding")   # 容器挂了→回退本地→功能不丢
    assert r["result"]["note"] == "fallback-local"


async def test_服务端点_run_task(monkeypatch) -> None:
    from poc_pharma.agents.constant import service

    # 软停放行
    from poc_pharma.shared import instance_gate
    monkeypatch.setattr(instance_gate, "is_active", lambda: True)

    async def _fake_run(name, params=None):
        return {"ok": True, "capability": name, "result": {"note": "ran"}}
    monkeypatch.setattr(ca, "run_task", _fake_run)

    class _Req:
        name = "kb_onboarding"
        params: dict = {}
    resp = await service.run_task(_Req())
    import json
    body = json.loads(bytes(resp.body))
    assert body["ok"] and body["capability"] == "kb_onboarding"


async def test_服务_软停时拒活(monkeypatch) -> None:
    from poc_pharma.agents.constant import service
    from poc_pharma.shared import instance_gate
    monkeypatch.setattr(instance_gate, "is_active", lambda: False)

    class _Req:
        name = "kb_onboarding"
        params: dict = {}
    resp = await service.run_task(_Req())
    import json
    body = json.loads(bytes(resp.body))
    assert body["ok"] is False and "停用" in body["error"]


def test_服务_价格红线权限正交() -> None:
    """常态Agent 服务不碰价格/工具权限逻辑。"""
    import inspect

    from poc_pharma.agents.constant import service
    src = inspect.getsource(service)
    assert "rx_filter" not in src and "lookup_price" not in src


async def test_dispatch_capabilities_容器优先(monkeypatch) -> None:
    monkeypatch.setenv("CONSTANT_AGENT_URL", "http://constant:8000")

    class _Resp:
        status_code = 200
        def json(self):
            return {"capabilities": [{"name": "kb_onboarding", "ready": True}]}

    class _Client:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def get(self, url):
            assert url.endswith("/capabilities")
            return _Resp()

    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    caps = await ca.dispatch_capabilities()
    assert caps and caps[0]["name"] == "kb_onboarding"
