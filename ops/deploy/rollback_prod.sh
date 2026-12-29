#!/usr/bin/env bash
# 紫荆莲AI律所 — 生产/staging 一键回滚（恢复到上一个镜像 tag + 快照文件）
# 原则：先切回旧镜像并确认 api/worker/beat 健康，再恢复宿主机快照，避免“半回滚混合树”
# 注意：数据库 schema 保持当前版本，绝不自动执行多租户表结构 downgrade；0006–0012 兼容性矩阵见 docs/upgrade/R1_RUNBOOK.md
# 用法：
#   CONFIRM_TARGET_ENV=staging ZJL_PROD_HOST=<staging_ssh> bash ops/deploy/rollback_prod.sh [快照时间戳目录名] [--prune-snapshot]
# 安全约定：
#   - 必须显式 CONFIRM_TARGET_ENV 与环境匹配（默认生产 host 47.98.35.86 仅允许 prod），未设置立即 exit 1 且 0 次 ssh
#   - 默认保留 releases/<ts> 快照目录（供二次回滚与审计）；仅显式传 --prune-snapshot 才删除
set -euo pipefail

PRUNE_SNAPSHOT=0
TARGET=""
for arg in "$@"; do
  case "$arg" in
    --prune-snapshot) PRUNE_SNAPSHOT=1 ;;
    -h|--help)
      echo "用法: CONFIRM_TARGET_ENV=prod|staging bash rollback_prod.sh [快照目录名] [--prune-snapshot]"
      exit 0
      ;;
    *) TARGET="$arg" ;;
  esac
done

HOST="${ZJL_PROD_HOST:-root@47.98.35.86}"
DIR="${ZJL_PROD_DIR:-/opt/zjl-law-firm}"
DEFAULT_PROD_HOST="root@47.98.35.86"
TARGET_ENV="${ZJL_TARGET_ENV:-}"
if [ -z "$TARGET_ENV" ]; then
  if [ "$HOST" = "$DEFAULT_PROD_HOST" ]; then TARGET_ENV="prod"; else TARGET_ENV="staging"; fi
fi
if [ "$TARGET_ENV" != "prod" ] && [ "$TARGET_ENV" != "staging" ]; then
  echo "ERROR: ZJL_TARGET_ENV 仅允许 prod 或 staging（当前: '$TARGET_ENV'）" >&2
  exit 1
fi
if [ "$HOST" = "$DEFAULT_PROD_HOST" ] && [ "$TARGET_ENV" != "prod" ]; then
  echo "ERROR: 默认生产主机 $DEFAULT_PROD_HOST 不允许声明为 staging 目标" >&2
  exit 1
fi
if [ "${CONFIRM_TARGET_ENV:-}" != "$TARGET_ENV" ]; then
  echo "ERROR: 回滚目标环境确认失败：目标 HOST=$HOST 对应环境=$TARGET_ENV，须显式设置 CONFIRM_TARGET_ENV=$TARGET_ENV 后重试" >&2
  exit 1
fi
echo "== 回滚目标环境已确认: $TARGET_ENV ($HOST:$DIR)（保留快照: $([ "$PRUNE_SNAPSHOT" = "1" ] && echo '否(--prune-snapshot)' || echo '是')）=="

SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=10)

ssh "${SSH_OPTS[@]}" "$HOST" bash -s -- "$DIR" "$TARGET" "$PRUNE_SNAPSHOT" <<'REMOTE'
set -euo pipefail
DIR="$1"; TARGET="$2"; PRUNE="${3:-0}"
cd "$DIR"
[ -f releases/.latest ] || { echo "ERROR: 无发布快照 releases/.latest" >&2; exit 1; }
RAW_SNAP="${TARGET:-$(cat releases/.latest)}"
case "$RAW_SNAP" in
  releases/*) SNAP="$RAW_SNAP" ;;
  *) SNAP="releases/$RAW_SNAP" ;;
esac
[ -d "$SNAP" ] || { echo "ERROR: 快照目录不存在 $SNAP" >&2; exit 1; }
[ -s "$SNAP/image_tag" ] || { echo "ERROR: 快照无上一版镜像 tag（首次部署无旧镜像可回退）" >&2; exit 1; }
TAG="$(cat "$SNAP/image_tag")"
docker image inspect "$TAG" >/dev/null 2>&1 </dev/null || { echo "ERROR: 回滚镜像不存在 $TAG" >&2; exit 1; }
[ -f "$SNAP/code.tar.gz" ] || { echo "ERROR: 缺少快照归档 $SNAP/code.tar.gz" >&2; exit 1; }
tar -tzf "$SNAP/code.tar.gz" >/dev/null </dev/null || { echo "ERROR: 快照归档损坏" >&2; exit 1; }

# 当前镜像先保留一个 before-rollback tag，便于二次恢复
if docker image inspect zjl-api:latest >/dev/null 2>&1 </dev/null; then
  docker tag zjl-api:latest "zjl-api:failed-$(date +%Y%m%d_%H%M%S)" </dev/null || true
fi

# 注意：bash -s 脚本从 stdin 读取，所有外部命令必须 </dev/null 防止吃掉后续脚本行
beat_status() {
  docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' zjl-beat 2>/dev/null </dev/null || echo none
}
is_ready() {
  local b="$1"
  [ "$b" = "healthy" ] || [ "$b" = "running" ]
}

echo "== 1/4 切回旧镜像并恢复 api / worker / beat 三服务（等待 healthy）=="
docker tag "$TAG" zjl-api:latest </dev/null
docker compose -f docker-compose.prod.yml up -d --no-deps api worker beat </dev/null
for i in $(seq 1 30); do
  a="$(docker inspect -f '{{.State.Health.Status}}' zjl-api 2>/dev/null </dev/null || echo none)"
  w="$(docker inspect -f '{{.State.Health.Status}}' zjl-worker 2>/dev/null </dev/null || echo none)"
  b="$(beat_status)"
  if [ "$a" = "healthy" ] && [ "$w" = "healthy" ] && is_ready "$b" && curl -fsS -m 3 http://localhost:8000/api/v1/health >/dev/null 2>&1 </dev/null; then
    break
  fi
  [ "$i" = "30" ] && { echo "ERROR: 旧镜像回滚后 api/worker/beat 健康检查失败（api=$a worker=$w beat=$b），未改动宿主机代码目录" >&2; exit 1; }
  sleep 3
done

echo "== 2/4 原子清理并恢复宿主机快照（容器代码已烘焙在镜像内）=="
RESTORE="$SNAP/restore_tree"
rm -rf "$RESTORE"
mkdir -p "$RESTORE"
tar -xzf "$SNAP/code.tar.gz" -C "$RESTORE" </dev/null
for d in backend orchestrator worker alembic; do
  if [ -d "$RESTORE/$d" ]; then rm -rf "$DIR/$d"; fi
done
if [ -d "$RESTORE/frontend/dist" ]; then rm -rf "$DIR/frontend/dist"; fi
tar -C "$RESTORE" -cf - . </dev/null | tar -C "$DIR" -xf -
rm -rf "$RESTORE"

echo "== 3/4 重载 nginx 并复核 api / worker / beat / Web =="
docker compose -f docker-compose.prod.yml exec -T web nginx -t </dev/null
docker compose -f docker-compose.prod.yml exec -T web nginx -s reload </dev/null
curl -fsS -m 10 http://localhost:8000/api/v1/health >/dev/null </dev/null
curl -fsS -m 10 -o /dev/null http://localhost/ </dev/null
a="$(docker inspect -f '{{.State.Health.Status}}' zjl-api 2>/dev/null </dev/null || echo none)"
w="$(docker inspect -f '{{.State.Health.Status}}' zjl-worker 2>/dev/null </dev/null || echo none)"
b="$(beat_status)"
[ "$a" = "healthy" ] && [ "$w" = "healthy" ] && is_ready "$b" || { echo "ERROR: 恢复后最终健康复核未通过 api=$a worker=$w beat=$b" >&2; exit 1; }

CUR_SHA=""
if [ -s "$SNAP/previous_sha" ]; then
  CUR_SHA="$(tr -d '[:space:]' < "$SNAP/previous_sha")"
elif [ -f "$SNAP/release.txt" ]; then
  CUR_SHA="$(sed -n 's/^git_sha=//p' "$SNAP/release.txt" | head -n1 | tr -d '[:space:]')"
fi
[ -n "$CUR_SHA" ] || CUR_SHA="$(basename "$SNAP")"
echo "$CUR_SHA" > releases/.current_sha
echo "回滚后版本标识 releases/.current_sha=$CUR_SHA"

if [ "$PRUNE" = "1" ]; then
  echo "!! 显式指定 --prune-snapshot：删除快照目录 $SNAP（仅保留 image_tag 已切换）"
  rm -rf "$SNAP"
else
  echo "快照目录已默认保留（供二次回滚/事后审计）: $SNAP"
fi
echo "== 4/4 回滚完成 ✅（恢复镜像: $TAG；api=$a worker=$w beat=$b；数据库 schema 保持当前版本，未执行 schema downgrade）=="
REMOTE
