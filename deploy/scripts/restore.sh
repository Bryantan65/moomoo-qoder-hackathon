#!/usr/bin/env bash
# Restore a verified backup. Destructive by design: stops the stack, replaces the live database,
# keeps the previous file as trading.db.pre-restore.<stamp>, then restarts and checks health.
set -euo pipefail

BASE_DIR="${BASE_DIR:-/opt/tradingdesk}"
DB_PATH="${DB_PATH:-$BASE_DIR/data/trading.db}"
BACKUP_FILE="${1:-}"

if [ -z "$BACKUP_FILE" ] || [ ! -f "$BACKUP_FILE" ]; then
  echo "usage: restore.sh /var/backups/tradingdesk/trading-<stamp>.db.gz [--yes]" >&2
  exit 2
fi

if [ "${2:-}" != "--yes" ]; then
  echo "This will REPLACE $DB_PATH with $BACKUP_FILE." >&2
  printf 'Type RESTORE to continue: '
  read -r answer
  [ "$answer" = "RESTORE" ] || { echo "aborted"; exit 1; }
fi

if [ -f "$BACKUP_FILE.sha256" ]; then
  (cd "$(dirname "$BACKUP_FILE")" && sha256sum -c "$(basename "$BACKUP_FILE").sha256")
fi

TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT
gunzip -c "$BACKUP_FILE" > "$TMP"
[ "$(sqlite3 "$TMP" 'PRAGMA integrity_check;')" = "ok" ] || { echo "restore: backup is corrupt" >&2; exit 1; }

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
systemctl stop tradingdesk-signals.timer tradingdesk-backup.timer 2>/dev/null || true
(cd "$BASE_DIR/deploy" && docker compose stop backend)

if [ -f "$DB_PATH" ]; then
  mv "$DB_PATH" "$DB_PATH.pre-restore.$STAMP"
fi
rm -f "$DB_PATH-wal" "$DB_PATH-shm"
install -m 600 -o 1000 -g 1000 "$TMP" "$DB_PATH"

(cd "$BASE_DIR/deploy" && docker compose start backend)
for _ in $(seq 1 30); do
  if curl -fsS http://127.0.0.1:8000/api/health >/dev/null 2>&1; then
    break
  fi
  sleep 2
done
curl -fsS http://127.0.0.1:8000/api/health >/dev/null

systemctl start tradingdesk-signals.timer tradingdesk-backup.timer 2>/dev/null || true
echo "restore: database replaced from $BACKUP_FILE; previous file kept as $DB_PATH.pre-restore.$STAMP"
