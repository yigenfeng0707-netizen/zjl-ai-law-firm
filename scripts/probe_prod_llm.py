#!/usr/bin/env python3
"""EXT-03 / D1-03 生产模型与向量端点真实 HTTP 探测（绝不落盘明文密钥）。

用法：
    python scripts/probe_prod_llm.py --preset env --out quality/reports/prod_llm_key_probe_env.json
    python scripts/probe_prod_llm.py --preset production-baseline --out quality/reports/prod_llm_key_probe_baseline.json

安全约束：
- 报告只记录 key 的 sha256 前 12 位指纹，不记录明文 key；
- 响应正文/错误信息在写入前统一做密钥替换脱敏；
- 写盘前做全文字符串自检，若序列化结果中出现任一已知 key 明文则直接抛错拒绝写盘。
- 注意：本脚本产出仅证明“技术可达 + 返回真实 200”，不替代账号管理员/财务对生产额度与计费白名单的签字确认。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

import httpx

ROOT = Path(__file__).resolve().parents[1]

UNISOUND_BASE = "https://maas-api.unisound.com/v1"
PRODUCTION_CHAT_MODELS = {"LOW": "u2-flash", "MID": "u2-med", "HIGH": "u2"}


def _strip_val(v: str) -> str:
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
        v = v[1:-1]
    return v.strip()


def load_env_file(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.exists():
        return env
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k.replace("_", "").isalnum():
            env[k] = _strip_val(v)
    return env


def _clean_base(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}{p.path}".rstrip("/")


def _fingerprint(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12] if key else ""


def _first_nonempty(env: dict[str, str], *names: str) -> str:
    for n in names:
        v = env.get(n, "")
        if v:
            return v
    return ""


def build_targets(env: dict[str, str], preset: str) -> tuple[list[dict], list[str]]:
    """返回 (targets, all_secrets)。每个 target 为 slot/base/key/model/kind。"""
    secrets = [v for k, v in env.items() if ("KEY" in k or "TOKEN" in k or "SECRET" in k) and len(v) >= 8]
    targets: list[dict] = []
    if preset == "production-baseline":
        chat_key = _first_nonempty(env, "LLM_FALLBACK2_KEY", "LLM_FALLBACK_KEY", "LLM_API_KEY")
        for slot, model in PRODUCTION_CHAT_MODELS.items():
            targets.append(
                {
                    "slot": slot,
                    "kind": "chat",
                    "base": UNISOUND_BASE,
                    "model": model,
                    "key": chat_key,
                }
            )
    else:
        for slot in ("LOW", "MID", "HIGH"):
            base = env.get(f"LLM_{slot}_BASE") or env.get("LLM_API_BASE", "")
            key = env.get(f"LLM_{slot}_KEY") or env.get("LLM_API_KEY", "")
            model = env.get(f"LLM_{slot}_MODEL", "")
            targets.append({"slot": slot, "kind": "chat", "base": base, "model": model, "key": key})

    emb_base = env.get("LLM_EMBED_BASE") or env.get("LLM_API_BASE", "")
    emb_key = env.get("LLM_EMBED_KEY") or env.get("LLM_API_KEY", "")
    emb_model = env.get("LLM_EMBED_MODEL", "BAAI/bge-m3")
    targets.append({"slot": "EMBED", "kind": "embed", "base": emb_base, "model": emb_model, "key": emb_key})
    return targets, secrets


def _redact(text: str, secrets: list[str]) -> str:
    for s in secrets:
        if s and len(s) >= 8:
            text = text.replace(s, "***REDACTED***")
    return text


def _probe_chat(client: httpx.Client, base: str, key: str, model: str, timeout: float) -> dict:
    url = f"{base.rstrip('/')}/chat/completions"
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "只回复两个字：正常"}],
        "stream": False,
    }
    t0 = time.perf_counter()
    resp = client.post(url, headers={"Authorization": f"Bearer {key}"}, json=payload, timeout=timeout)
    ms = round((time.perf_counter() - t0) * 1000, 1)
    out = {"http_status": resp.status_code, "latency_ms": ms, "ok": resp.status_code == 200}
    if resp.status_code == 200:
        data = resp.json()
        content = ""
        try:
            content = data["choices"][0]["message"].get("content") or ""
        except Exception:  # noqa: BLE001
            content = ""
        out["content_preview"] = content[:60]
        usage = data.get("usage") or {}
        out["usage"] = {k: usage.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens") if k in usage}
        # 有真实文本返回才算业务可用（避免空回复假阳性）
        out["ok"] = bool(content.strip())
    else:
        out["error_snippet"] = resp.text[:200]
    return out


def _probe_embed(client: httpx.Client, base: str, key: str, model: str, timeout: float) -> dict:
    t0 = time.perf_counter()
    resp = client.post(
        f"{base.rstrip('/')}/embeddings",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": model, "input": "紫荆莲 AI 律所知识库向量探测"},
        timeout=timeout,
    )
    ms = round((time.perf_counter() - t0) * 1000, 1)
    out: dict = {"http_status": resp.status_code, "latency_ms": ms, "ok": False}
    if resp.status_code == 200:
        try:
            vec = resp.json()["data"][0]["embedding"]
            out["embedding_dim"] = len(vec)
            out["embedding_nonzero"] = any(abs(float(x)) > 0 for x in vec)
            out["ok"] = out["embedding_dim"] > 0 and bool(out["embedding_nonzero"])
        except Exception as e:  # noqa: BLE001
            out["error_snippet"] = f"解析向量响应失败：{type(e).__name__}"
    else:
        out["error_snippet"] = resp.text[:200]
    return out


def run_probe(env: dict[str, str], preset: str, label: str, timeout: float = 90.0, transport=None) -> dict:
    targets, secrets = build_targets(env, preset)
    commit_sha = "unknown"
    git_bin = shutil.which("git")
    if git_bin:
        proc = subprocess.run(  # noqa: S603
            [git_bin, "rev-parse", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0:
            commit_sha = proc.stdout.strip()

    results = []
    models_probed: dict[str, dict] = {}
    client = httpx.Client(timeout=timeout, transport=transport)
    try:
        for t in targets:
            base = _clean_base(t["base"])
            key = t["key"]
            if not base or not key or not t["model"]:
                results.append(
                    {
                        "slot": t["slot"],
                        "kind": t["kind"],
                        "base": base,
                        "model": t["model"],
                        "mock": False,
                        "ok": False,
                        "http_status": None,
                        "error_snippet": "缺少 base/key/model 配置",
                    }
                )
                continue

            ep_id = f"{base}|{_fingerprint(key)}"
            if ep_id not in models_probed:
                models_probed[ep_id] = _probe_models(client, base, key, timeout, secrets)

            item = {
                "slot": t["slot"],
                "kind": t["kind"],
                "base": base,
                "model": t["model"],
                "key_sha256_12": _fingerprint(key),
                "mock": False,
            }
            try:
                if t["kind"] == "chat":
                    item.update(_probe_chat_safe(client, base, key, t["model"], timeout, secrets))
                else:
                    r = _probe_embed(client, base, key, t["model"], timeout)
                    if "error_snippet" in r:
                        r["error_snippet"] = _redact(r["error_snippet"], secrets)
                    item.update(r)
            except Exception as e:  # 网络超时/连接失败
                item.update(
                    {
                        "ok": False,
                        "http_status": None,
                        "error_snippet": _redact(f"{type(e).__name__}: {e}", secrets)[:200],
                    }
                )
            results.append(item)
    finally:
        client.close()

    failed = [r["slot"] for r in results if not r.get("ok")]
    report = {
        "report_type": "prod_llm_key_probe",
        "label": label,
        "preset": preset,
        "executed_at": datetime.now(UTC).isoformat(),
        "commit_sha": commit_sha,
        "env_target": "production-candidate-api-probe (external HTTPS calls only, no DB write)",
        "mock": False,
        "verdict": "PASS" if not failed else "FAIL",
        "require_200_passed": not failed,
        "failed_slots": failed,
        "chat_endpoints_models_probe": list(models_probed.values()),
        "results": results,
        "notes": [
            "本报告仅证明技术可达与真实 HTTP 200（mock=false），不含任何明文 key（仅 sha256 前 12 位指纹）。",
            "EXT-03 解锁仍需账号管理员 + 财务确认生产拟用 key 的额度/白名单、并签字确认不启用任何 401/402/403 欠费端点。",
        ],
    }
    serialized = json.dumps(report, ensure_ascii=False)
    for s in secrets:
        assert s not in serialized, "探测报告包含明文密钥，已拒绝写盘"
    return report


def _probe_models(client: httpx.Client, base: str, key: str, timeout: float, secrets: list[str]) -> dict:
    try:
        r = client.get(
            f"{base.rstrip('/')}/models", headers={"Authorization": f"Bearer {key}"}, timeout=min(timeout, 30.0)
        )
        count = None
        if r.status_code == 200:
            try:
                count = len(r.json().get("data", []))
            except Exception:  # noqa: BLE001
                count = None
        return {
            "base": base,
            "key_sha256_12": _fingerprint(key),
            "http_status": r.status_code,
            "model_count": count,
            "error_snippet": None if r.status_code == 200 else _redact(r.text[:160], secrets),
        }
    except Exception as e:  # noqa: BLE001
        return {
            "base": base,
            "key_sha256_12": _fingerprint(key),
            "http_status": None,
            "model_count": None,
            "error_snippet": _redact(f"{type(e).__name__}", secrets),
        }


def _probe_chat_safe(client: httpx.Client, base: str, key: str, model: str, timeout: float, secrets: list[str]) -> dict:
    r = _probe_chat(client, base, key, model, timeout)
    if "content_preview" in r:
        r["content_preview"] = _redact(r["content_preview"], secrets)
    if "error_snippet" in r:
        r["error_snippet"] = _redact(r["error_snippet"], secrets)
    return r


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", default=".env", help="dotenv 文件路径（默认 .env）")
    parser.add_argument("--preset", choices=["env", "production-baseline"], default="env")
    parser.add_argument("--label", default=None)
    parser.add_argument("--timeout", type=float, default=90.0)
    parser.add_argument("--out", default=None)
    parser.add_argument("--require-200", action="store_true", help="非全部 200 可用时退出码为 1（门禁模式）")
    args = parser.parse_args(argv)

    env_file = Path(args.env_file)
    # 显式指定的 dotenv 文件优先，其次取进程环境变量中的 LLM_* 配置
    merged = {k: v for k, v in os.environ.items() if k.startswith("LLM_")}
    merged.update(load_env_file(env_file))

    label = args.label or f"{args.preset}:{env_file.name}"
    report = run_probe(merged, args.preset, label, timeout=args.timeout)

    out = (
        Path(args.out)
        if args.out
        else (ROOT / "quality" / "reports" / f"prod_llm_key_probe_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json")
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {"out": str(out), "verdict": report["verdict"], "failed_slots": report["failed_slots"]}, ensure_ascii=False
        )
    )
    if args.require_200 and report["verdict"] != "PASS":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
