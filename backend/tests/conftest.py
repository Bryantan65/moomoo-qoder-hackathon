import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_db = ROOT / ".pytest-trading.db"
for suffix in ("", "-wal", "-shm"):
    Path(str(_db) + suffix).unlink(missing_ok=True)
os.environ.setdefault("TRADING_DB_PATH", str(_db))

# Tests assert fail-closed defaults; they must not inherit the deployed trading configuration or env flags.
os.environ["TRADING_CONFIG_PATH"] = str(ROOT / "tests" / "fixtures" / "trading.safe.json")
for _flag in ("MOOMOO_ALLOW_ORDERS", "EXECUTION_AUTOMATION", "EXECUTION_AGENT_TOKEN", "CONTROL_TOKEN"):
    os.environ.pop(_flag, None)
