#!/bin/sh
# Pre-replay checks: .env values, ONE GET /v1/session (never submits), disk, service health.
set -u
fail=0
[ -f .env ] || { echo "FAIL .env missing"; exit 1; }
set -a; . ./.env; set +a
for k in ROLL_NO DATA_MODE MARKET_API_URL MARKET_API_TOKEN SESSION_ID SLACK_WEBHOOK_URL; do
  eval v=\${$k:-}; [ -n "$v" ] && echo "ok   $k set" || { echo "FAIL $k empty"; fail=1; }
done
[ "${DATA_MODE:-}" = "replay" ] || { echo "FAIL DATA_MODE must be replay"; fail=1; }
case "${MARKET_API_URL:-}" in */v1|*/v1/) echo "FAIL MARKET_API_URL must not end with /v1"; fail=1;; esac
code=$(curl -s -o /tmp/nvda_session.json -w '%{http_code}' -H "Authorization: Bearer ${MARKET_API_TOKEN:-}" "${MARKET_API_URL:-http://invalid}/v1/session")
echo "GET /v1/session -> HTTP $code"; [ "$code" = 200 ] && cat /tmp/nvda_session.json && echo || fail=1
avail=$(df -Pk . | awk 'NR==2{print int($4/1024/1024)}'); echo "disk free: ${avail} GB"; [ "$avail" -ge 5 ] || fail=1
docker compose ps 2>/dev/null
curl -fsS localhost:8000/health && echo && curl -sS localhost:8000/ready && echo
[ $fail = 0 ] && echo "PREFLIGHT OK" || { echo "PREFLIGHT FAILED"; exit 1; }
