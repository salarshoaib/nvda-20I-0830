#!/bin/sh
# Fire a real test alert through Alertmanager and record REDACTED delivery evidence (no webhook URL).
set -eu
OUT=evidence/alerts
mkdir -p "$OUT"
NOW=$(date -u +%Y-%m-%dT%H:%M:%SZ)
NAME="NvdaAlertPipelineTest"
before=$(curl -fsS localhost:9093/metrics | awk '/^alertmanager_notifications_total\{.*integration="slack"/{print $2}' | head -1)
curl -fsS -XPOST -H 'Content-Type: application/json' localhost:9093/api/v2/alerts -d "[{\"labels\":{\"alertname\":\"$NAME\",\"severity\":\"info\"},\"annotations\":{\"summary\":\"End-to-end alert test from nvda-20I-0830 at $NOW\"},\"startsAt\":\"$NOW\"}]"
sleep 25
m=$(curl -fsS localhost:9093/metrics)
sent=$(echo "$m" | awk '/^alertmanager_notifications_total\{.*integration="slack"/{print $2}' | head -1)
failed=$(echo "$m" | awk '/^alertmanager_notifications_failed_total\{.*integration="slack"/{s+=$2} END{print s+0}')
target=$(docker compose exec -T alertmanager sh -c 'case "$(cat /alertmanager/slack_webhook_url)" in https://hooks.slack.com/*) echo real-slack;; *) echo fake-slack;; esac')
cat > "$OUT/alert_test_$(date -u +%Y%m%dT%H%M%SZ).json" <<JSON
{"timestamp_utc":"$NOW","alertname":"$NAME","receiver":"slack","destination":"$target",
 "slack_notifications_total_before":"${before:-0}","slack_notifications_total_after":"${sent:-0}",
 "slack_notifications_failed_total":"$failed","webhook_url":"[REDACTED]"}
JSON
echo "destination=$target before=${before:-0} after=${sent:-0} failed=$failed"
