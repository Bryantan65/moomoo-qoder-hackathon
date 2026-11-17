#!/usr/bin/env bash
# Online SQLite backup using the backup API (safe with WAL), verified, compressed, retained.
set -euo pipefail

BASE_DIR="${BASE_DIR:-/opt/tradingdesk}"
DB_PATH="${DB_PATH:-$BASE_DIR/data/trading.db}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/tradingdesk}"
KEEP="${KEEP:-30}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
TARGET="$BACKUP_DIR/trading-$STAMP.db"

umask 077
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

if [ ! -f "$DB_PATH" ]; then
  echo "backup: database not found at $DB_PATH" >&2
  exit 1
fi

sqlite3 "$DB_PATH" ".backup '$TARGET'"
RESULT="$(sqlite3 "$TARGET" 'PRAGMA integrity_check;')"
if [ "$RESULT" != "ok" ]; then
  echo "backup: integrity check failed: $RESULT" >&2
  rm -f "$TARGET"
  exit 1
fi

gzip -9 "$TARGET"
chmod 600 "$TARGET.gz"
sha256sum "$TARGET.gz" > "$TARGET.gz.sha256"

# Keep the newest $KEEP verified backups.
find "$BACKUP_DIR" -maxdepth 1 -name 'trading-*.db.gz' -type f -printf '%T@ %p\n' \
  | sort -rn | tail -n +$((KEEP + 1)) | cut -d' ' -f2- | xargs -r rm -f --
find "$BACKUP_DIR" -maxdepth 1 -name 'trading-*.db.gz.sha256' -type f -mtime +$((KEEP + 1)) -delete

echo "backup: wrote $TARGET.gz ($(du -h "$TARGET.gz" | cut -f1))"

# Optional offsite copy; enable by setting RCLONE_REMOTE (e.g. remote:tradingdesk-backups) in
# /etc/tradingdesk/alert.env. Disabled by default so no third-party credential is required.
if [ -n "${RCLONE_REMOTE:-}" ] && command -v rclone >/dev/null 2>&1; then
  rclone copy "$TARGET.gz" "$RCLONE_REMOTE" --quiet
  echo "backup: copied to $RCLONE_REMOTE"
fi
