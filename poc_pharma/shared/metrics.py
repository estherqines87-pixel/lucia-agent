"""Prometheus 指标（第五章）：HTTP 请求/延迟 + LLM 调用 + 风控拦截。

各服务暴露 /metrics，Prometheus 抓取、Grafana 看图、Alertmanager 告警。
指标增量都做成「失败不影响主流程」（监控不该把业务搞挂）。
"""

from __future__ import annotations

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

REQUESTS = Counter(
    "pharma_requests_total", "HTTP 请求数", ["service", "path", "method", "status"]
)
# 桶：默认桶最大有限值只有 10 秒，一次对话（转派+审查员=多次串行大模型调用）常态 6~40 秒全落进 +Inf，回复耗时 SLO 只能
# 拿 10 秒当线 → 夜里只有巡检流量时每小时误报慢烧。补 15~300 秒，前段与默认桶逐个相同。
LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.075, 0.1, 0.25, 0.5, 0.75, 1.0, 2.5, 5.0, 7.5, 10.0,
                   15.0, 20.0, 30.0, 45.0, 60.0, 90.0, 120.0, 180.0, 300.0)
LATENCY = Histogram("pharma_request_seconds", "HTTP 请求耗时(秒)", ["service", "path"], buckets=LATENCY_BUCKETS)
# LLM 调用结果：ok=主模型成功 / fallback=降级到备用成功 / fail=全挂
LLM_CALLS = Counter("pharma_llm_calls_total", "LLM 调用数", ["model", "outcome"])
# 风控拦截：reason=资质/审批…（价格红线可观测：处方药/大额拦了多少）
RISK_BLOCKS = Counter("pharma_risk_blocks_total", "风控拦截数", ["reason"])
# 成本护栏（全局清单#4）：本月估算花费 / 预算上限 / 熔断拒绝数
LLM_COST_MONTH = Gauge("pharma_llm_cost_usd_month", "本月 LLM 估算花费(USD)")
LLM_BUDGET_CAP = Gauge("pharma_llm_budget_cap_usd", "LLM 月预算上限(USD,0=未启用)")
BUDGET_BLOCKS = Counter("pharma_llm_budget_blocks_total", "LLM 预算熔断拒绝数")
# 预算闸 fail-open 计数——Redis 挂时护栏失效次数，监控里可见「护栏正在裸奔」
BUDGET_FAILOPEN = Counter("pharma_llm_budget_failopen_total", "LLM 预算闸 fail-open(Redis 不可用)次数")
# 价格红线最后一道(rx_filter)被触发次数——非 0 说明上游漏了价、靠它拦住,该查根因
RX_FILTER_HITS = Counter("pharma_rx_price_filter_hits_total", "受管制品类价格被输出层拦截替换次数")
# RBAC 权限拦截次数——按角色/工具看谁在越权，供安全审计
RBAC_DENIED = Counter("pharma_rbac_denied_total", "Agent 能力权限(RBAC)拦截次数", ["role", "tool"])
# 二审复核(reranker)延迟监控——耗时分布 + 运行结果(ok/fallback/skip)，看二审加多少延迟
RERANK_SECONDS = Histogram("pharma_rerank_seconds", "检索二审复核耗时(秒)")
RERANK_RUNS = Counter("pharma_rerank_runs_total", "检索二审复核次数", ["outcome"])
# 注入防护(防线4)命中次数——按风险级(suspicious/malicious)看谁在往入站面塞注入话术
INJECTION_HITS = Counter("pharma_injection_hits_total", "输入层注入防护命中次数", ["risk"])


def observe_rerank(seconds: float, outcome: str) -> None:
    try:
        if outcome == "ok":
            RERANK_SECONDS.observe(seconds)
        RERANK_RUNS.labels(outcome).inc()
    except Exception:  # noqa: BLE001
        pass


def inc_llm(model: str, outcome: str) -> None:
    try:
        LLM_CALLS.labels(model or "?", outcome).inc()
    except Exception:
        pass


def inc_risk_block(reason: str) -> None:
    try:
        RISK_BLOCKS.labels((reason or "other")[:40]).inc()
    except Exception:
        pass


def render() -> tuple[bytes, str]:
    """/metrics 端点用：返回(暴露文本, content-type)。"""
    return generate_latest(), CONTENT_TYPE_LATEST
