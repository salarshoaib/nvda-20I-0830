#!/bin/sh
# Alertmanager does not expand env vars in its config: render the webhook into a private file at start.
set -eu
umask 077
if [ -n "${SLACK_WEBHOOK_URL:-}" ]; then
  printf '%s' "$SLACK_WEBHOOK_URL" > /alertmanager/slack_webhook_url
else
  echo "WARNING: SLACK_WEBHOOK_URL is empty; Slack delivery will fail until it is set in .env" >&2
  printf '%s' "http://fake-slack:9100/slack" > /alertmanager/slack_webhook_url
fi
exec /bin/alertmanager --config.file=/etc/alertmanager/alertmanager.yml --storage.path=/alertmanager
