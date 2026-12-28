# 监控栈（第五章 可观测性）

4 Agent + main 都暴露 `/metrics`（Prometheus 格式）+ 每请求 `X-Trace-Id` + 结构化 JSON 日志。

## 起停
```bash
docker compose -f docker-compose.monitoring.yml up -d     # 起 Prometheus + Alertmanager + Grafana
docker compose -f docker-compose.monitoring.yml down      # 停
```
- Prometheus：http://localhost:9090 （Targets 页看 5 个服务是否 UP；Alerts 页看告警）
- Grafana：http://localhost:3000 （admin / `GRAFANA_PASSWORD`，默认 admin）→ 仪表盘「Lucia 概览」已自动 provision
- Alertmanager：http://localhost:9093

## 指标
- `pharma_requests_total{service,path,method,status}` / `pharma_request_seconds`（请求数/延迟）
- `pharma_llm_calls_total{model,outcome}`（outcome=ok/fallback/fail，看降级/熔断是否在动）
- `pharma_risk_blocks_total{reason}`（价格红线可观测：处方药/大额拦了多少）

## 告警（`monitoring/prometheus/alerts.yml`）
ServiceDown / HighErrorRate / HighLatencyP95 / LLMAllModelsFailing。

## on-call 接飞书
`monitoring/alertmanager/alertmanager.yml` 的 receiver 现是占位 webhook。换成飞书 on-call 群的
自定义机器人 webhook（飞书卡片格式与 Alertmanager 默认不同，需一个小 bridge 转 JSON，或用现成的
prometheus-feishu/dingtalk webhook 适配器）。

## Sentry（异常追踪）
设 `SENTRY_DSN` env 即自动启用（`shared/observability.init_sentry`，懒导入 sentry-sdk，未配则 no-op）。
