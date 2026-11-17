import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_db = ROOT / ".pytest-trading.db"
for suffix in ("", "-wal", "-shm"):
    Path(str(_db) + suffix).unlink(missing_ok=True)
os.environ.setdefault("TRADING_DB_PATH", str(_db))
