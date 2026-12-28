#!/usr/bin/env bash
# 紫荆莲AI律所 — 发布前本地预检（V3.0 R1）
# 用法：bash ops/deploy/preflight.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

FAIL=0
ok() { echo "  [OK] $*"; }
bad() { echo "  [FAIL] $*" >&2; FAIL=1; }
warn() { echo "  [WARN] $*"; }

echo "== 发布前预检 =="

if [ -s frontend/dist/index.html ] && [ -d frontend/dist/assets ] && [ -n "$(ls -A frontend/dist/assets 2>/dev/null)" ]; then
  ok "前端产物存在（frontend/dist）"
else
  bad "前端产物缺失或为空：请先在 frontend 执行 npm run build（或设置 BUILD_FRONTEND=1）"
fi

# Windows PowerShell 下 `bash` 可能指向未安装发行版的 WSL，优先显式使用 Git Bash
BASH_FOR_CHECK="bash"
for candidate in "/c/Program Files/Git/bin/bash.exe" "/c/Program Files/Git/usr/bin/bash.exe"; do
  if [ -x "$candidate" ]; then BASH_FOR_CHECK="$candidate"; break; fi
done

for f in \
  ops/deploy/deploy_prod.sh \
  ops/deploy/rollback_prod.sh \
  ops/deploy/rollout_kb_prod.sh \
  ops/backup/backup_prod.sh \
  ops/backup/drill_restore.sh \
  ops/monitor/check_prod.sh; do
  if [ -f "$f" ] && "$BASH_FOR_CHECK" -n "$f" 2>/dev/null; then
    ok "脚本语法: $f"
  else
    bad "脚本缺失或语法错误: $f"
  fi
done

for m in 0005_kb_ops.py 0009_digital_staff_hardening.py; do
  if [ -f "alembic/versions/$m" ]; then
    ok "迁移 $m 存在"
  else
    bad "缺少迁移 $m"
  fi
done

PY=""
if [ -x .venv/Scripts/python.exe ]; then
  PY=".venv/Scripts/python.exe"
elif [ -x .venv/bin/python ]; then
  PY=".venv/bin/python"
fi
if [ -n "$PY" ]; then
  if "$PY" -c "from alembic.config import Config; from alembic.script import ScriptDirectory; h=ScriptDirectory.from_config(Config('alembic.ini')).get_heads(); assert len(h)==1, h" >/dev/null 2>&1; then
    ok "Alembic 迁移图单一 head（无分叉）"
  else
    bad "Alembic 迁移图存在多头分叉"
  fi
  if "$PY" -c "import backend.app.knowledge.seed; import backend.app.knowledge.verify_rollout" >/dev/null 2>&1; then
    ok "知识库种子与核验模块可导入"
  else
    bad "知识库模块导入失败"
  fi
else
  warn "未找到 .venv，跳过 Python 模块导入检查"
fi

if command -v git >/dev/null 2>&1; then
  DIRTY="$(git status --porcelain 2>/dev/null | wc -l | tr -d ' ')"
  SHA="$(git rev-parse --short HEAD 2>/dev/null || echo unknown)"
  if [ "$DIRTY" = "0" ]; then
    ok "git 工作区干净（$SHA）"
  else
    warn "git 工作区有 $DIRTY 个未提交变更（发布基线 $SHA），请确认发布物包含预期改动"
  fi
fi

if [ "$FAIL" -ne 0 ]; then
  echo "预检未通过，已中止。" >&2
  exit 1
fi
echo "预检通过 ✅"
