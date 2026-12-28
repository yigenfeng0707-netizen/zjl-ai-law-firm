#!/usr/bin/env bash
# 紫荆莲AI律所 — 生产一键回滚（恢复到上一个镜像 tag + 快照文件）
# 原则：先切回旧镜像并确认 API/Web 健康，再清理并恢复宿主机快照，避免“半回滚混合树”
# 注意：数据库迁移不自动 downgrade；0006–0009 兼容性矩阵见 docs/upgrade/R1_RUNBOOK.md
# 用法：bash ops/deploy/rollback_prod.sh [快照时间戳目录名，默认最近一次]
set -euo pipefail

HOST="${ZJL_PROD_HOST:-root@47.98.35.86}"
DIR="${ZJL_PROD_DIR:-/opt/zjl-law-firm}"
TARGET="${1:-}"
SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=10)

ssh "${SSH_OPTS[@]}" "$HOST" bash -s -- "$DIR" "$TARGET" <<'REMOTE'
set -euo pipefail
DIR="$1"; TARGET="$2"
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
docker image inspect "$TAG" >/dev/null 2>&1 || { echo "ERROR: 回滚镜像不存在 $TAG" >&2; exit 1; }
[ -f "$SNAP/code.tar.gz" ] || { echo "ERROR: 缺少快照归档 $SNAP/code.tar.gz" >&2; exit 1; }
tar -tzf "$SNAP/code.tar.gz" >/dev/null || { echo "ERROR: 快照归档损坏" >&2; exit 1; }

# 当前镜像先保留一个 before-rollback tag，便于二次恢复
if docker image inspect zjl-api:latest >/dev/null 2>&1; then
  docker tag zjl-api:latest "zjl-api:failed-$(date +%Y%m%d_%H%M%S)" || true
fi

echo "== 1/4 切回旧镜像 api/worker 并验证运行健康 =="
docker tag "$TAG" zjl-api:latest
docker compose -f docker-compose.prod.yml up -d --no-deps api worker
for i in $(seq 1 20); do
  if curl -fsS -m 3 http://localhost:8000/api/v1/health >/dev/null 2>&1; then
    break
  fi
  [ "$i" = "20" ] && { echo "ERROR: 旧镜像回滚后健康检查失败，未改动宿主机代码目录" >&2; exit 1; }
  sleep 3
done

echo "== 2/4 原子清理并恢复宿主机快照（容器代码已烘焙在镜像内）=="
RESTORE="$SNAP/restore_tree"
rm -rf "$RESTORE"
mkdir -p "$RESTORE"
tar -xzf "$SNAP/code.tar.gz" -C "$RESTORE"
for d in backend orchestrator worker alembic; do
  if [ -d "$RESTORE/$d" ]; then rm -rf "$DIR/$d"; fi
done
if [ -d "$RESTORE/frontend/dist" ]; then rm -rf "$DIR/frontend/dist"; fi
tar -C "$RESTORE" -cf - . | tar -C "$DIR" -xf -
rm -rf "$RESTORE"

echo "== 3/4 重载 nginx 并复核 API/Web/Compose =="
docker compose -f docker-compose.prod.yml exec -T web nginx -t
docker compose -f docker-compose.prod.yml exec -T web nginx -s reload
curl -fsS -m 10 http://localhost:8000/api/v1/health >/dev/null
curl -fsS -m 10 -o /dev/null http://localhost/
PREV="$(basename "$SNAP")"
echo "$PREV" > releases/.current_sha
# 成功后消费本次快照，使再次执行回滚可指向更早一份快照
rm -rf "$SNAP"
echo "== 4/4 回滚完成 ✅（恢复镜像: $TAG；数据库 schema 保持当前版本，未执行 downgrade）=="
REMOTE
