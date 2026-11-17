#!/usr/bin/env python3
"""Online SQLite backup (WAL-safe backup API) + integrity check + gzip + sha256; keep newest 30."""
import gzip, hashlib, os, shutil, sqlite3, sys, time
from pathlib import Path

SRC = Path(os.environ.get("TRADING_DB_PATH", "/var/lib/trading-desk/trading.db"))
DST = Path(os.environ.get("DESK_BACKUP_DIR", "/var/backups/trading-desk"))
KEEP = 30

if not SRC.exists():
    print(f"backup: database not found at {SRC}", file=sys.stderr); sys.exit(1)
stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
raw = DST / f"trading-{stamp}.db"
src = sqlite3.connect(f"file:{SRC}?mode=ro", uri=True)
dst = sqlite3.connect(raw)
src.backup(dst)
result = dst.execute("PRAGMA integrity_check").fetchone()[0]
dst.close(); src.close()
if result != "ok":
    raw.unlink(missing_ok=True)
    print(f"backup: integrity check failed: {result}", file=sys.stderr); sys.exit(1)
gz = raw.with_suffix(".db.gz")
with raw.open("rb") as fin, gzip.open(gz, "wb", compresslevel=9) as fout:
    shutil.copyfileobj(fin, fout)
raw.unlink()
gz.chmod(0o640)
digest = hashlib.sha256(gz.read_bytes()).hexdigest()
Path(f"{gz}.sha256").write_text(f"{digest}  {gz.name}\n")
backups = sorted(DST.glob("trading-*.db.gz"), key=lambda p: p.stat().st_mtime, reverse=True)
for old in backups[KEEP:]:
    old.unlink(missing_ok=True); Path(f"{old}.sha256").unlink(missing_ok=True)
print(f"backup: wrote {gz.name} ({gz.stat().st_size // 1024} KiB), integrity ok, kept {min(len(backups), KEEP)}")
