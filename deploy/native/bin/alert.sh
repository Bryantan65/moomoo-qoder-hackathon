#!/usr/bin/env bash
# Called by tradingdesk-alert@.service on a failed unit. Posts only if ALERT_WEBHOOK_URL is set in
# /etc/tradingdesk/alert.env; otherwise the failure is already in the journal.
set -euo pipefail

UNIT="${1:-unknown}"
MESSAGE="tradingdesk alert: unit ${UNIT} failed on $(hostname) at $(date -u +%FT%TZ)"

if [ -n "${ALERT_WEBHOOK_URL:-}" ]; then
  curl -fsS -m 10 -H 'Content-Type: application/json' \
    --data "$(printf '{"text":"%s"}' "$MESSAGE")" \
    "$ALERT_WEBHOOK_URL" >/dev/null || echo "alert: webhook post failed" >&2
fi

echo "$MESSAGE"
