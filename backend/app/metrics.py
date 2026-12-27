"""Prometheus 业务指标（SPEC 1.7：QPS/延迟/错误率/队列堆积/模型成本/门禁通过率）

统一注册表；HTTP 中间件、BaseAgent、QAGateAgent、FinanceAgent 埋点。
/metrics 端点（health.py）由此提供数据。
"""

from __future__ import annotations

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

REGISTRY = CollectorRegistry(auto_describe=True)

# ---- HTTP ----
HTTP_REQUESTS = Counter(
    "zjl_http_requests_total",
    "HTTP 请求总数",
    ["method", "path", "status"],
    registry=REGISTRY,
)
HTTP_LATENCY = Histogram(
    "zjl_http_request_seconds",
    "HTTP 请求延迟",
    ["method", "path"],
    registry=REGISTRY,
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)

# ---- Agent 执行 ----
AGENT_RUNS = Counter(
    "zjl_agent_runs_total",
    "Agent 执行次数",
    ["agent", "status"],
    registry=REGISTRY,
)
AGENT_LATENCY = Histogram(
    "zjl_agent_seconds",
    "Agent 执行耗时",
    ["agent"],
    registry=REGISTRY,
    buckets=(0.5, 1, 5, 10, 30, 60, 120, 300, 600),
)
CIRCUIT_OPEN = Gauge(
    "zjl_circuit_open",
    "熔断器状态（1=打开）",
    ["agent"],
    registry=REGISTRY,
)

# ---- 质量门禁 ----
GATE_RESULTS = Counter(
    "zjl_gate_results_total",
    "质量门禁结果",
    ["gate", "passed"],
    registry=REGISTRY,
)
GATE_PASS_RATE = Gauge(
    "zjl_gate_pass_rate",
    "门禁通过率（最近窗口）",
    registry=REGISTRY,
)

# ---- 编排管道 ----
PIPELINE_DURATION = Histogram(
    "zjl_pipeline_seconds",
    "案件管道端到端耗时",
    registry=REGISTRY,
    buckets=(30, 60, 120, 300, 600, 900, 1800),
)
PIPELINE_OUTCOME = Counter(
    "zjl_pipeline_outcomes_total",
    "管道结局",
    ["outcome"],
    registry=REGISTRY,
)  # awaiting_lawyer / delivered / degraded

# ---- 队列 ----
QUEUE_DEPTH = Gauge(
    "zjl_queue_depth",
    "待律师终审案件数",
    registry=REGISTRY,
)

# ---- 模型调用与成本 ----
MODEL_CALLS = Counter(
    "zjl_model_calls_total",
    "模型调用次数",
    ["tier", "model"],
    registry=REGISTRY,
)
MODEL_LATENCY = Histogram(
    "zjl_model_seconds",
    "模型调用耗时",
    ["tier"],
    registry=REGISTRY,
    buckets=(0.5, 1, 5, 10, 30, 60, 120, 300),
)
MODEL_COST = Counter(
    "zjl_model_cost_cny_total",
    "模型成本（元，按档位计价估算）",
    ["tier"],
    registry=REGISTRY,
)
CASE_COST = Gauge(
    "zjl_case_cost_cny_last",
    "最近单案成本（元）",
    registry=REGISTRY,
)

# ---- 业务实体 ----
CASES_TOTAL = Counter(
    "zjl_cases_total",
    "案件创建总数",
    ["source"],
    registry=REGISTRY,
)


def render_metrics() -> tuple[bytes, str]:
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST
