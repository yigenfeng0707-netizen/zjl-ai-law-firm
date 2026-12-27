#!/usr/bin/env bash
# 紫荆莲AI律所 — 生产轻量监控（SPEC OBS-01 / T-07）
# 每分钟由 cron 执行：健康检查 + 容器健康 + 磁盘/内存阈值；异常时告警（去重 30 分钟）
# 告警通道：ALERT_WEBHOOK_URL（企业微信/通用 JSON webhook）；未配置则写本地告警日志
set -uo pipefail

APP_DIR="${ZJL_APP_DIR:-/opt/zjl-law-firm}"
HEALTH_URL="${ZJL_HEALTH_URL:-https://dash.opcopcos.cn/api/v1/health}"
STATE_DIR="${ZJL_MONITOR_STATE_DIR:-/var/lib/zjl-monitor}"
ALERT_LOG="${ZJL_ALERT_LOG:-/var/log/zjl-monitor-alerts.log}"
DEDUP_SECONDS="${ZJL_ALERT_DEDUP_SECONDS:-1800}"
DISK_THRESHOLD="${ZJL_DISK_THRESHOLD:-85}"
MEM_MIN_MB="${ZJL_MEM_MIN_MB:-150}"

mkdir -p "$STATE_DIR" 2>/dev/null || true

if [ -f "$APP_DIR/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$APP_DIR/.env"
  set +a
fi

ISSUES=()

# 1) 公网健康检查
HEALTH_BODY="$(curl -fsS -m 10 "$HEALTH_URL" 2>/dev/null || true)"
if [ -z "$HEALTH_BODY" ] || ! printf '%s' "$HEALTH_BODY" | grep -q '"status":"ok"'; then
  ISSUES+=("公网健康检查失败: ${HEALTH_BODY:-无响应}")
fi

# 2) 容器健康
for c in zjl-api zjl-worker zjl-postgres zjl-redis zjl-minio; do
  st="$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$c" 2>/dev/null || echo missing)"
  case "$c" in
    zjl-api|zjl-worker|zjl-postgres|zjl-redis|zjl-minio)
      if [ "$st" != "healthy" ] && [ "$st" != "running" ]; then
        ISSUES+=("容器异常: $c=$st")
      fi
      ;;
  esac
done

# 3) 磁盘
DISK_PCT="$(df -P / | awk 'NR==2 {gsub("%","",$5); print $5}')"
if [ "${DISK_PCT:-0}" -ge "$DISK_THRESHOLD" ]; then
  ISSUES+=("磁盘使用率 ${DISK_PCT}% ≥ ${DISK_THRESHOLD}%")
fi

# 4) 内存（可用 MB）
MEM_AVAIL_MB="$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || echo 9999)"
if [ "${MEM_AVAIL_MB:-9999}" -lt "$MEM_MIN_MB" ]; then
  ISSUES+=("可用内存 ${MEM_AVAIL_MB}MB < ${MEM_MIN_MB}MB")
fi

if [ "${#ISSUES[@]}" -eq 0 ]; then
  exit 0
fi

MSG="[紫荆莲AI律所告警] $(date '+%F %T') | $(IFS='; '; echo "${ISSUES[*]}")"
HASH="$(printf '%s' "$MSG" | sed -E 's/[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9:]+ \| //' | sha256sum | cut -d' ' -f1)"
NOW="$(date +%s)"
LAST_HASH="$(cat "$STATE_DIR/last_hash" 2>/dev/null || true)"
LAST_TS="$(cat "$STATE_DIR/last_ts" 2>/dev/null || echo 0)"
if [ "$HASH" = "$LAST_HASH" ] && [ $((NOW - LAST_TS)) -lt "$DEDUP_SECONDS" ]; then
  exit 0
fi
printf '%s\n' "$HASH" > "$STATE_DIR/last_hash"
printf '%s\n' "$NOW" > "$STATE_DIR/last_ts"
printf '%s\n' "$MSG" >> "$ALERT_LOG"

if [ -n "${ALERT_WEBHOOK_URL:-}" ]; then
  curl -fsS -m 10 -X POST "$ALERT_WEBHOOK_URL" \
    -H 'Content-Type: application/json' \
    -d "{\"msgtype\":\"text\",\"text\":{\"content\":\"${MSG//\"/\\\"}\"}}" >/dev/null 2>&1 || true
fi
exit 1
