#!/usr/bin/env bash
# 紫荆莲AI律所 — 本地/自托管 runner 门禁脚本（V3.0 OPS-04）
# 与 GitHub Actions CI 的 lint / unit / security-scan 保持一致；Actions 不可用时作为替代通道。
# 用法：bash ops/ci/gate.sh
# 可选：RUN_AUDIT=1（执行 pip-audit --strict；默认 1）、RUN_INTEGRATION=1（需本地 PG/Redis）
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

PY="${PYTHON_BIN:-}"
if [ -z "$PY" ]; then
  if [ -x .venv/Scripts/python.exe ]; then
    PY=".venv/Scripts/python.exe"
  elif [ -x .venv/bin/python ]; then
    PY=".venv/bin/python"
  else
    PY="python3"
  fi
fi

echo "== 紫荆莲AI律所门禁（$PY）=="
echo "[1/4] ruff lint + format"
"$PY" -m ruff check backend orchestrator worker
"$PY" -m ruff format --check backend orchestrator worker

echo "[2/4] 单元测试 + 覆盖率（≥70%）"
TEST_DATABASE_URL="${TEST_DATABASE_URL:-sqlite:///test.db}" \
TEST_USE_FAKE_REDIS="${TEST_USE_FAKE_REDIS:-1}" \
"$PY" -m pytest tests/unit -m unit \
  --cov=backend --cov=orchestrator \
  --cov-report=term-missing --cov-report=xml \
  --cov-fail-under=70

echo "[3/4] 依赖漏洞扫描（pip-audit --strict）"
if [ "${RUN_AUDIT:-1}" = "1" ]; then
  if "$PY" -m pip_audit --version >/dev/null 2>&1; then
    "$PY" -m pip_audit --strict
  else
    echo "ERROR: 未安装 pip-audit（pip install pip-audit），或设置 RUN_AUDIT=0 跳过" >&2
    exit 1
  fi
else
  echo "  - RUN_AUDIT=0，跳过依赖扫描"
fi

echo "[4/4] 集成测试"
if [ "${RUN_INTEGRATION:-0}" = "1" ]; then
  RUN_INTEGRATION=1 "$PY" -m pytest tests/integration -m integration
else
  echo "  - 未设置 RUN_INTEGRATION=1，跳过集成测试"
fi

echo "门禁通过 ✅"
