"""网页 / 桌面登录、没绑飞书的账号 → 转给同事时 operator 为空，只按 operator 认企业的能力（Atlas 销售分析等）在中央多租户
上认不出企业、读空。修：`tenant.current_eid` 没传会话号时取本请求入口设好的`kb_tool.current_chat_id`（dash: 会话号由后
端派生·与显式传入同一可信级别）。"""
import asyncio
import contextvars

import pytest

from poc_pharma.shared import kb_tool, tenant


def _run(coro_fn):
    """在独立 context 里跑，contextvar 不漏到别的测试。"""
    ctx = contextvars.copy_context()
    return ctx.run(lambda: asyncio.new_event_loop().run_until_complete(coro_fn()))


@pytest.fixture(autouse=True)
def _multi(monkeypatch):
    async def _no_own():
        return None
    monkeypatch.setattr(tenant, "own_eid", _no_own)
    tenant._OP_EID_CACHE.clear()
    yield
    tenant._OP_EID_CACHE.clear()


def test_empty_operator_uses_request_dash_chat_id():
    async def go():
        kb_tool.current_chat_id.set("dash:18:20:c1")
        return await tenant.current_eid(operator=None)
    assert _run(go) == 18


def test_no_request_chat_id_still_fail_closed():
    async def go():
        return await tenant.current_eid(operator=None)
    assert _run(go) is None


def test_non_dash_request_chat_id_not_trusted():
    async def go():
        kb_tool.current_chat_id.set("oc_abc123")
        return await tenant.current_eid(operator=None)
    assert _run(go) is None


def test_explicit_chat_id_wins_over_request_context():
    async def go():
        kb_tool.current_chat_id.set("dash:18:20:c1")
        return await tenant.current_eid(chat_id="dash:7:3:x")
    assert _run(go) == 7


def test_cockpit_sales_analysis_resolves_by_request_chat_id(monkeypatch):
    """Atlas 销售分析只传 operator——operator 为空时也要落到会话号那家企业（企业过滤片段里带上 18）。"""
    from poc_pharma.agents.cockpit.capabilities import sales_analysis as sa
    seen = []

    def fake_tenant_and(eid, params, alias=""):
        seen.append(eid)
        return " AND FALSE"
    monkeypatch.setattr(tenant, "tenant_and", fake_tenant_and)

    class _Conn:
        async def fetchrow(self, *a, **k):
            return {"order_count": 0, "total_amount": 0, "avg_amount": 0, "settled_amount": 0}

        async def fetch(self, *a, **k):
            return []

    class _CM:
        async def __aenter__(self):
            return _Conn()

        async def __aexit__(self, *a):
            return False
    monkeypatch.setattr(sa, "get_connection", lambda: _CM())

    async def go():
        kb_tool.current_chat_id.set("dash:18:20:c1")
        return await sa.analyze_sales()
    _run(go)
    assert seen and all(e == 18 for e in seen)
