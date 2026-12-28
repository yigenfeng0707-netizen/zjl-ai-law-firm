#!/usr/bin/env bash
# 紫荆莲AI律所 — 生产回滚（SPEC SRE-02 / V3.0 OPS-02）
# 回滚到最近一次发布前的镜像与静态产物快照（保留最近 3 个版本）
# 注意：只回滚代码与镜像；数据库迁移默认不自动 downgrade（迁移必须向后兼容）。
#       若新迁移破坏了旧代码，应先恢复部署前备份（releases 同日的 backups/*.sql.gz）。
# 用法：bash ops/deploy/rollback_prod.sh
set -euo pipefail

HOST="${ZJL_PROD_HOST:-root@47.98.35.86}"
DIR="${ZJL_PROD_DIR:-/opt/zjl-law-firm}"
HEALTH_URL="${ZJL_HEALTH_URL:-https://dash.opcopcos.cn/api/v1/health}"
SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=10)
ssh_prod() { ssh "${SSH_OPTS[@]}" "$HOST" "$@"; }

echo "[1/5] 定位最近快照并回滚镜像/静态产物"
ssh_prod "set -euo pipefail; cd '$DIR'
[ -f releases/.latest ] || { echo 'ERROR: 无可用快照'; exit 1; }
TS=\$(cat releases/.latest)
[ -d \"releases/\$TS\" ] || { echo \"ERROR: 快照不存在: \$TS\"; exit 1; }
TAG=\$(cat \"releases/\$TS/image_tag\")
PREV=\$(cat \"releases/\$TS/previous_sha\" 2>/dev/null || echo unknown)
echo \"  回滚快照: \$TS (image: \$TAG, 回滚后基线: \$PREV)\"
docker image inspect \"\$TAG\" >/dev/null 2>&1 || { echo \"ERROR: 镜像不存在: \$TAG\"; exit 1; }
tar -xzf \"releases/\$TS/code.tar.gz\" -C '$DIR'
docker tag \"\$TAG\" zjl-api:latest
docker compose -f docker-compose.prod.yml up -d --force-recreate api worker 2>&1 | tail -4
if [ \"\$PREV\" != unknown ]; then echo \"\$PREV\" > releases/.current_sha; fi
rm -rf \"releases/\$TS\"
NEW=\$(ls -1dt releases/2* 2>/dev/null | head -1 || true)
if [ -n \"\$NEW\" ]; then basename \"\$NEW\" > releases/.latest; else rm -f releases/.latest; fi"

echo "[2/5] 重载 Nginx"
ssh_prod "docker exec zjl-web nginx -t >/dev/null 2>&1 && docker exec zjl-web nginx -s reload && echo '  nginx reloaded' || true"

echo "[3/5] 等待容器健康"
ssh_prod "for i in \$(seq 1 24); do
  a=\$(docker inspect -f '{{.State.Health.Status}}' zjl-api 2>/dev/null || echo none)
  w=\$(docker inspect -f '{{.State.Health.Status}}' zjl-worker 2>/dev/null || echo none)
  [ \"\$a\" = healthy ] && [ \"\$w\" = healthy ] && break
  sleep 5
done
echo \"api=\$a worker=\$w\"
[ \"\$a\" = healthy ] && [ \"\$w\" = healthy ] || { echo 'ERROR: 回滚后容器未达 healthy'; exit 1; }"

echo "[4/5] 公网健康校验"
curl -fsS -m 15 "$HEALTH_URL"; echo

echo "[5/5] 回滚完成（数据库迁移如需回退请走备份恢复演练流程）"
