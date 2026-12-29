"""D0-08 load_test_r4.py pipeline 模式指标口径与 start_case task_id 返回单元测试"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from backend.app.api.v1 import workbench
from scripts.load_test_r4 import (
    PIPELINE_SCOPE_DISCLAIMER,
    Metrics,
    _redact_text,
    parse_worker_model_http_stats,
    read_dotenv,
    render_pipeline_markdown,
    summarize_pipeline_tier,
)

pytestmark = pytest.mark.unit


def test_parse_worker_model_http_stats_counts_chat_and_embed_429() -> None:
    logs = "\n".join(
        [
            'INFO httpx HTTP Request: POST https://maas-api.unisound.com/v1/chat/completions "HTTP/1.1 200 OK"',
            'INFO httpx HTTP Request: POST https://maas-api.unisound.com/v1/chat/completions "HTTP/1.1 429 Too Many Requests"',
            'INFO httpx HTTP Request: POST https://maas-api.unisound.com/v1/chat/completions "HTTP/1.1 429 Too Many Requests"',
            'INFO httpx HTTP Request: POST https://api.siliconflow.cn/v1/embeddings "HTTP/1.1 200 OK"',
            "WARNING llm_primary_failed_fallback tier=high model=u2 error=Client error '429 Too Many Requests' fallback_model=u2-flash",
            "WARNING llm_fallback_failed model=u2-flash error=boom",
        ]
    )
    st = parse_worker_model_http_stats(logs)
    assert st["chat_http_responses_total"] == 3
    assert st["chat_http_429_count"] == 2
    assert st["chat_http_429_rate_pct"] == pytest.approx(66.67)
    assert st["embed_http_responses_total"] == 1
    assert st["embed_http_429_count"] == 0
    assert st["primary_fallback_trigger_count"] == 1
    assert st["primary_429_exhausted_events"] == 1
    assert st["fallback_failed_count"] == 1


def test_summarize_pipeline_tier_metrics_and_429_rates() -> None:
    cases = [
        {
            "index": 0,
            "http_status": 200,
            "accepted": True,
            "reached_desk": True,
            "enqueue_to_pause_s": 10.0,
            "settled": True,
            "outcome": "awaiting_lawyer_review",
        },
        {
            "index": 1,
            "http_status": 200,
            "accepted": True,
            "reached_desk": True,
            "enqueue_to_pause_s": 20.0,
            "settled": True,
            "outcome": "awaiting_lawyer_review",
        },
        {
            "index": 2,
            "http_status": 200,
            "accepted": True,
            "reached_desk": True,
            "enqueue_to_pause_s": 30.0,
            "settled": True,
            "outcome": "awaiting_lawyer_review",
        },
        {
            "index": 3,
            "http_status": 200,
            "accepted": True,
            "reached_desk": True,
            "enqueue_to_pause_s": 40.0,
            "settled": True,
            "outcome": "awaiting_lawyer_review",
        },
        {
            "index": 4,
            "http_status": 200,
            "accepted": True,
            "reached_desk": True,
            "enqueue_to_pause_s": 100.0,
            "settled": True,
            "outcome": "awaiting_lawyer_review",
        },
        {
            "index": 5,
            "http_status": 200,
            "accepted": True,
            "reached_desk": False,
            "settled": True,
            "outcome": "degraded_to_human",
        },
        {
            "index": 6,
            "http_status": 429,
            "accepted": False,
            "reached_desk": False,
            "settled": True,
            "outcome": "http_429",
        },
        {
            "index": 7,
            "http_status": 429,
            "accepted": False,
            "reached_desk": False,
            "settled": True,
            "outcome": "http_429",
        },
    ]
    m = Metrics()
    for code, times in [(200, 6), (429, 2)]:
        for _ in range(times):
            m.record("start_case", 12.0, code)
    s = summarize_pipeline_tier(
        concurrency=8,
        prefetch_multiplier=1,
        cases=cases,
        metrics_summary=m.summary(),
        queue_llen_peak=6,
        unacked_peak=8,
        broker_queue_clear_s=45.25,
        settle_wall_s=120.0,
        model_http_stats={"chat_http_429_count": 10, "chat_http_responses_total": 80},
        pg_crosscheck={"lawyer_desk_agent_success_cases": 5, "llm_mock_count": 0},
        tier_timeout_s=900,
    )
    assert s["submitted_count"] == 8
    assert s["http_accepted_count"] == 6
    assert s["reached_lawyer_desk_count"] == 5
    assert s["reached_lawyer_desk_rate_pct"] == 62.5
    assert s["enqueue_to_pause_p50_s"] == 30.0
    assert s["enqueue_to_pause_p95_s"] == 100.0
    assert s["http_429_count"] == 2 and s["http_429_rate_pct"] == 25.0
    assert s["start_api_http_429_count"] == 2
    assert s["model_gateway_429_count"] == 10 and s["model_gateway_429_rate_pct"] == 12.5
    assert s["queue_peak_length"] == 6 and s["broker_queue_llen_peak"] == 6
    assert s["broker_queue_clear_seconds"] == 45.25
    assert s["tier_timeout_hit"] is False
    assert s["outcome_counts"]["http_429"] == 2


def test_render_pipeline_markdown_has_mandatory_scope_label(tmp_path) -> None:
    t = summarize_pipeline_tier(
        concurrency=2,
        prefetch_multiplier=1,
        cases=[
            {
                "index": 0,
                "http_status": 200,
                "accepted": True,
                "reached_desk": True,
                "enqueue_to_pause_s": 95.0,
                "settled": True,
                "outcome": "awaiting_lawyer_review",
            }
        ],
        metrics_summary={
            "total_requests": 1,
            "429_total": 0,
            "by_endpoint": {"start_case": {"count": 1, "p50_ms": 20, "p95_ms": 30}},
        },
        queue_llen_peak=1,
        unacked_peak=1,
        broker_queue_clear_s=0.5,
        settle_wall_s=95.1,
        model_http_stats={"chat_http_429_count": 0, "chat_http_responses_total": 7},
        pg_crosscheck={"llm_fallback_count": 0, "llm_mock_count": 0},
        tier_timeout_s=600,
    )
    res = {
        "date": "2026-12-29",
        "commit_sha": "deadbeef",
        "worktree_clean": True,
        "pipeline_cases_per_tier": 1,
        "pipeline_accounts": 1,
        "tier_timeout_s": 600,
        "environment": {
            "docker_server_version": "29.10.2",
            "host_ncpu": 16,
            "docker_mem_gib": 16.0,
            "llm_low_model": "u2-flash",
            "llm_mid_model": "u2-med",
            "llm_high_model": "u2",
            "llm_base_host": "maas-api.unisound.com",
            "llm_fallback_model": "u2-flash",
            "llm_embed_model": "BAAI/bge-m3",
            "celery_prefetch_multiplier": 1,
            "llm_timeout_seconds": 120,
            "rate_limit_per_minute": 120,
            "pipeline_poll_seconds": 2.0,
            "resource_limits_actual": {"total_cpus": 4.0, "total_mem_mib": 8192.0, "containers": []},
        },
        "seed_stats": {"chunks": 1200, "embed_http_batch_calls": 35},
        "cleanup": {"down_done": True, "temp_dir_removed": True, "remaining_containers": 0},
        "tiers": [t],
    }
    md = render_pipeline_markdown(res)
    assert PIPELINE_SCOPE_DISCLAIMER in md
    assert "非正式生产验收" in md
    assert "| 2 | 1 | 1 | 1 | 100.0% | 95.0 | 95.0 | 1 |" in md


def test_read_dotenv_and_secret_redaction(tmp_path) -> None:
    p = tmp_path / ".env.test"
    p.write_text('A_KEY="abc123456789" # comment\nB_PLAIN=hello\n# SKIP=1\nBAD_LINE\n', encoding="utf-8")
    env = read_dotenv(p)
    assert env == {"A_KEY": "abc123456789", "B_PLAIN": "hello"}
    fake_sk = "sk-" + "ABCDEFGH" * 3  # 运行时拼接，避免测试源文件字面量触发仓库密钥卫生扫描
    masked = _redact_text(f"token={fake_sk} and sec=abc123456789 auth=Bearer abcdefghijklmno", ["abc123456789"])
    assert fake_sk not in masked
    assert "abc123456789" not in masked
    assert "abcdefghijklmno" not in masked


def test_workbench_start_case_returns_task_id_without_breaking_fields(monkeypatch) -> None:
    import worker.tasks

    fake_task = SimpleNamespace(id="celery-task-12345")
    fake_apply = MagicMock(return_value=fake_task)
    monkeypatch.setattr(worker.tasks.run_case_pipeline, "apply_async", fake_apply)

    monkeypatch.setattr("backend.app.crypto.service.encrypt_field", lambda x: x)
    monkeypatch.setattr("backend.app.crypto.service.ensure_case_llm_allowed", lambda lvl: None)
    monkeypatch.setattr("backend.app.crypto.service.classify_text", lambda txt: "internal")
    monkeypatch.setattr("backend.app.api.v1.deps.ensure_lawyer_approved", lambda u: None)

    db = MagicMock()
    existing_client = SimpleNamespace(id="cli_fixed")
    db.execute.return_value.scalar_one_or_none.return_value = existing_client
    body = workbench.StartRequest(
        description="公司拖欠货款三个月希望协助起诉追偿", level="internal", doc_type="indictment"
    )
    res = workbench.start_case(
        body=body, user=SimpleNamespace(id="usr_lt", tenant_id="default", review_status="approved"), db=db
    )
    assert res["case_id"].startswith("case_")
    assert res["case_no"].startswith("ZJL-WB-")
    assert res["queued"] is True
    assert res["task_id"] == "celery-task-12345"
    fake_apply.assert_called_once()
