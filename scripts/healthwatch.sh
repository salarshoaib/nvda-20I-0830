#!/bin/sh
# Cron every 5 minutes on the host: post to Slack if the agent stalls or a container is down.
# */5 * * * * cd /opt/nvda-20I-0830 && sh scripts/healthwatch.sh >> healthwatch.log 2>&1
set -u
. ./.env 2>/dev/null || true
problems=""
curl -fsS -m 5 localhost:8000/health >/dev/null || problems="$problems app /health failed;"
hb=$(curl -fsS -m 5 localhost:8000/metrics | awk '/^nvda_agent_heartbeat_timestamp_seconds/{print int($2)}')
now=$(date +%s)
[ -n "${hb:-}" ] && [ $((now - hb)) -lt 300 ] || problems="$problems agent heartbeat stale (${hb:-none});"
for s in app mlflow prometheus alertmanager grafana; do
  docker compose ps --status running --services 2>/dev/null | grep -qx "$s" || problems="$problems $s not running;"
done
curl -fsS -m 5 'localhost:9090/api/v1/query?query=up%7Bjob%3D%22nvda-app%22%7D' | grep -q '"1"' || problems="$problems prometheus target down;"
if [ -n "$problems" ]; then
  echo "$(date -u +%FT%TZ) PROBLEM:$problems"
  [ -n "${SLACK_WEBHOOK_URL:-}" ] && curl -fsS -m 10 -XPOST -H 'Content-Type: application/json' \
    -d "{\"text\":\"[nvda-20I-0830 healthwatch] $problems\"}" "$SLACK_WEBHOOK_URL" >/dev/null
else
  echo "$(date -u +%FT%TZ) ok"
fi
