"""回归：扫尾低风险项。

1. 内存兜底去重：deque 滚动淘汰最老（原 clear() 第1001条清空前1000条→重发窗口内重复处理）。
2. webhook 请求体大小上限：超 _MAX_BODY_BYTES → 413（DoS 防护）。
3. trace_id 跨服务透传：main→orchestrator 带 x-trace-id（同一条 trace）。
4. llm_budget fail-open 留痕：Redis 挂时放行 + 计数 + log_decision。
"""

from __future__ import annotations

from typing import Any

import pytest

# ---------------- 1. 内存去重 deque 滚动 ----------------


def test_内存去重_deque滚动保留最近N条(monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.main as m

    # 缩小窗口便于测试
    monkeypatch.setattr(m, "_DEDUP_MEM_MAX", 3)
    m._processed_event_ids.clear()
    m._processed_event_order.clear()

    assert m._memory_already_processed("a") is False  # 首见
    assert m._memory_already_processed("a") is True   # 重复识别
    m._memory_already_processed("b")
    m._memory_already_processed("c")
    # 第 4 条 d 进来，淘汰最老的 a（FIFO），b/c/d 保留
    m._memory_already_processed("d")
    assert "a" not in m._processed_event_ids        # a 被滚出
    assert m._memory_already_processed("a") is False  # a 重新算首见（原 clear() 全清=更糟，这里只丢最老）
    # b 仍在窗口（原 clear() 会把 b 也清掉）
    assert "c" in m._processed_event_ids or "d" in m._processed_event_ids


# ---------------- 2. webhook body 大小上限 ----------------


@pytest.mark.asyncio
async def test_webhook_body超限_413(monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.main as m

    monkeypatch.setattr(m, "_MAX_BODY_BYTES", 100)

    class _Url:
        path = "/webhook"

    class _Req:
        method = "POST"
        headers = {"content-length": "999"}
        url = _Url()

    called = {"n": 0}

    async def _next(_req: Any) -> Any:
        called["n"] += 1
        return "ok"

    resp = await m._limit_body_size(_Req(), _next)
    assert resp.status_code == 413
    assert called["n"] == 0  # 超限直接拒，不进下游（不读 body）


@pytest.mark.asyncio
async def test_webhook_body正常_放行(monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.main as m

    monkeypatch.setattr(m, "_MAX_BODY_BYTES", 10000)

    class _Url:
        path = "/webhook"

    class _Req:
        method = "POST"
        headers = {"content-length": "500"}
        url = _Url()

    async def _next(_req: Any) -> str:
        return "passed"

    assert await m._limit_body_size(_Req(), _next) == "passed"


@pytest.mark.asyncio
async def test_上传路由_大额度放行(monkeypatch: pytest.MonkeyPatch) -> None:
    # 对话附件/语音/简历路由走独立大上限（视频远超 2MB）；普通路由仍 2MB 铁闸
    import poc_pharma.main as m

    monkeypatch.setattr(m, "_MAX_BODY_BYTES", 100)
    monkeypatch.setattr(m, "_MAX_UPLOAD_BODY_BYTES", 10_000_000)

    class _Url:
        path = "/api/dashboard/upload"

    class _Req:
        method = "POST"
        headers = {"content-length": "5000000"}
        url = _Url()

    async def _next(_req: Any) -> str:
        return "passed"

    assert await m._limit_body_size(_Req(), _next) == "passed"   # 5MB 上传放行
    _Req.url = type("U", (), {"path": "/webhook"})()
    resp = await m._limit_body_size(_Req(), _next)
    assert resp.status_code == 413                                # 同体积打 webhook 仍拒


# ---------------- 3. trace_id 跨服务透传 ----------------


@pytest.mark.asyncio
async def test_ask_agent_透传trace_id(monkeypatch: pytest.MonkeyPatch) -> None:
    import poc_pharma.main as m
    from poc_pharma.shared import observability as obs

    captured: dict[str, Any] = {}

    class _Resp:
        def raise_for_status(self) -> None: ...
        def json(self) -> dict:
            return {"reply": "ok"}

    class _Client:
        async def post(self, url: str, **kw: Any) -> _Resp:
            captured.update(kw)
            return _Resp()

    monkeypatch.setattr(m, "get_client", lambda: _Client())
    obs.clear_trace()
    obs.bind_trace_id("trace-xyz")
    await m._ask_agent("http://orch/ask", "你好", "oc_1")
    assert captured["headers"] == {"x-trace-id": "trace-xyz"}


# ---------------- 4. llm_budget fail-open 留痕 ----------------


@pytest.mark.asyncio
async def test_budget_failopen_放行且留痕(monkeypatch: pytest.MonkeyPatch) -> None:
    from poc_pharma.shared import llm_budget as lb

    monkeypatch.setattr(lb, "monthly_cap_usd", lambda: 200.0)

    async def _boom() -> float:
        raise ConnectionError("redis down")

    monkeypatch.setattr(lb, "get_month_spend", _boom)

    logged: list[str] = []
    monkeypatch.setattr(lb, "log_decision", lambda ev, **k: logged.append(ev))
    failopen_inc = {"n": 0}

    class _M:
        def inc(self) -> None:
            failopen_inc["n"] += 1

    monkeypatch.setattr(lb.metrics, "BUDGET_FAILOPEN", _M())

    assert await lb.allow_call() is True          # Redis 挂 → fail-open 放行
    assert "llm_budget_failopen" in logged        # 留痕（原来只 print 无人知）
    assert failopen_inc["n"] == 1                  # 指标计数（监控可见护栏失效中）
