"""EXT-03 / D1-03 scripts/probe_prod_llm.py 密钥脱敏、200 判定与门禁退出码单测"""

from __future__ import annotations

import json

import httpx
import pytest

from scripts import probe_prod_llm as probe

pytestmark = pytest.mark.unit

FAKE_CHAT_KEY = "sk-fake-chat-key-0123456789abcdef"
FAKE_EMBED_KEY = "sk-fake-embed-key-9876543210fedcba"


def _env() -> dict[str, str]:
    return {
        "LLM_API_BASE": "https://chat.example.test/v1",
        "LLM_API_KEY": FAKE_CHAT_KEY,
        "LLM_LOW_MODEL": "model-low",
        "LLM_MID_MODEL": "model-mid",
        "LLM_HIGH_MODEL": "model-high",
        "LLM_EMBED_BASE": "https://embed.example.test/v1",
        "LLM_EMBED_KEY": FAKE_EMBED_KEY,
        "LLM_EMBED_MODEL": "BAAI/bge-m3",
    }


def test_probe_pass_redacts_key_and_reports_mock_false():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "m1"}, {"id": "m2"}]})
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": f"正常（回显key={FAKE_CHAT_KEY}）"}}],
                    "usage": {"total_tokens": 12},
                },
            )
        if request.url.path.endswith("/embeddings"):
            return httpx.Response(200, json={"data": [{"embedding": [0.1, 0.0, 0.2]}]})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    report = probe.run_probe(_env(), "env", "unit-test", transport=transport)
    serialized = json.dumps(report, ensure_ascii=False)

    assert report["verdict"] == "PASS"
    assert report["mock"] is False
    assert all(r["mock"] is False and r["ok"] and r["http_status"] == 200 for r in report["results"])
    assert next(r for r in report["results"] if r["slot"] == "EMBED")["embedding_dim"] == 3
    # 服务端错误回显 key 时也必须被脱敏，明文 key 绝不出现在序列化结果中
    assert FAKE_CHAT_KEY not in serialized
    assert FAKE_EMBED_KEY not in serialized
    assert "***REDACTED***" in serialized


def test_probe_failure_and_require_200_exit_code(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(401, text=f"invalid api key {FAKE_CHAT_KEY}")
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(403, text=f'{{"error":"insufficient balance {FAKE_CHAT_KEY}"}}')
        return httpx.Response(200, json={"data": [{"embedding": [0.5, 0.1]}]})

    transport = httpx.MockTransport(handler)
    report = probe.run_probe(_env(), "env", "unit-fail", transport=transport)
    assert report["verdict"] == "FAIL"
    assert set(report["failed_slots"]) == {"LOW", "MID", "HIGH"}
    assert FAKE_CHAT_KEY not in json.dumps(report, ensure_ascii=False)


def test_main_require_200_exit_codes(tmp_path, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": []})
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(401, text="bad key")
        return httpx.Response(200, json={"data": [{"embedding": [0.1, 0.2]}]})

    real_client = httpx.Client

    monkeypatch.setattr(
        probe.httpx,
        "Client",
        lambda *a, **kw: real_client(*a, **{**kw, "transport": httpx.MockTransport(handler)}),
    )
    env_file = tmp_path / "probe.env"
    env_file.write_text(
        "\n".join(f"{k}={v}" for k, v in _env().items()),
        encoding="utf-8",
    )
    out = tmp_path / "probe_report.json"
    rc_fail = probe.main(["--env-file", str(env_file), "--out", str(out), "--require-200"])
    assert rc_fail == 1
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["verdict"] == "FAIL"
    assert FAKE_CHAT_KEY not in out.read_text(encoding="utf-8")


def test_production_baseline_targets():
    env = _env()
    env["LLM_FALLBACK2_KEY"] = "unisound-baseline-key-1234567890"
    targets, _ = probe.build_targets(env, "production-baseline")
    chat = [t for t in targets if t["kind"] == "chat"]
    assert [(t["slot"], t["model"], t["base"]) for t in chat] == [
        ("LOW", "u2-flash", probe.UNISOUND_BASE),
        ("MID", "u2-med", probe.UNISOUND_BASE),
        ("HIGH", "u2", probe.UNISOUND_BASE),
    ]
    assert all(t["key"] == "unisound-baseline-key-1234567890" for t in chat)
