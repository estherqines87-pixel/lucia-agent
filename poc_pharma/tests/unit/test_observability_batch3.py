"""第五章 可观测性 test：trace_id + 决策留痕 + 指标 + /metrics 端点 + 中间件。"""
from __future__ import annotations

from fastapi.testclient import TestClient

from poc_pharma.shared import metrics, observability

# ---------- trace_id ----------

def test_trace_id_bind_and_read() -> None:
    observability.clear_trace()
    assert observability.current_trace_id() == ""
    tid = observability.new_trace_id()
    assert len(tid) == 16
    observability.bind_trace_id(tid)
    assert observability.current_trace_id() == tid
    observability.clear_trace()
    assert observability.current_trace_id() == ""


def test_setup_logging_and_decision_never_raise() -> None:
    observability.setup_logging()           # 不抛
    observability.log_decision("unit_test_event", a=1, b="x")  # 不抛
    assert observability.init_sentry() is False  # 没 SENTRY_DSN → 不启用、不报错


# ---------- 指标 ----------

def test_metric_increments_safe() -> None:
    metrics.inc_llm("claude-sonnet-4-6", "ok")
    metrics.inc_llm("claude-haiku-4-5", "fallback")
    metrics.inc_risk_block("涉及处方药")
    body, ctype = metrics.render()
    assert b"pharma_llm_calls_total" in body and "text/plain" in ctype


def test_risk_block_increments_metric() -> None:
    """风控拦截会留痕到指标（价格红线可观测），且不改判定。"""
    from poc_pharma.shared.risk_control import risk_check
    blocked, reason = risk_check("这个大额返点怎么走")
    assert blocked is True and reason  # 判定不变
    body, _ = metrics.render()
    assert b"pharma_risk_blocks_total" in body


# ---------- 中间件 + /metrics 端点（经 main app） ----------

def test_metrics_endpoint_and_trace_header() -> None:
    from poc_pharma.main import app
    client = TestClient(app)
    r = client.get("/health")
    assert r.status_code == 200
    assert r.headers.get("X-Trace-Id")  # 中间件回写了 trace_id
    m = client.get("/metrics")
    assert m.status_code == 200 and b"pharma_requests_total" in m.content


def test_incoming_trace_id_honored() -> None:
    from poc_pharma.main import app
    client = TestClient(app)
    r = client.get("/live", headers={"X-Trace-Id": "abc123"})
    assert r.headers.get("X-Trace-Id") == "abc123"  # 带进来的 trace_id 被沿用
