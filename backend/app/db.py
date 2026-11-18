from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from .config import settings

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS bars (
    symbol      TEXT NOT NULL,
    timeframe   TEXT NOT NULL,
    ts          INTEGER NOT NULL,
    open        REAL NOT NULL,
    high        REAL NOT NULL,
    low         REAL NOT NULL,
    close       REAL NOT NULL,
    volume      REAL NOT NULL DEFAULT 0,
    turnover    REAL NOT NULL DEFAULT 0,
    source      TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    PRIMARY KEY (symbol, timeframe, ts)
);
CREATE INDEX IF NOT EXISTS idx_bars_symbol_tf_ts ON bars(symbol, timeframe, ts);

CREATE TABLE IF NOT EXISTS data_imports (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol       TEXT NOT NULL,
    timeframe    TEXT NOT NULL,
    requested    TEXT NOT NULL,
    rows_written INTEGER NOT NULL,
    status       TEXT NOT NULL,
    detail       TEXT NOT NULL DEFAULT '',
    started_at   TEXT NOT NULL,
    finished_at  TEXT
);

CREATE TABLE IF NOT EXISTS account_snapshots (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id        TEXT NOT NULL,
    market            TEXT NOT NULL,
    ts                TEXT NOT NULL,
    total_asset       REAL,
    cash              REAL,
    market_value      REAL,
    buying_power      REAL,
    realized_profit   REAL,
    unrealized_profit REAL,
    source            TEXT NOT NULL,
    raw_json          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS account_checks (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id     TEXT NOT NULL,
    ts             TEXT NOT NULL,
    checks_json    TEXT NOT NULL,
    passed         INTEGER NOT NULL,
    detail         TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS signals (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy     TEXT NOT NULL,
    symbol       TEXT NOT NULL,
    bar_ts       INTEGER NOT NULL,
    action       TEXT NOT NULL,
    reason       TEXT NOT NULL,
    price        REAL,
    band_upper   REAL,
    band_lower   REAL,
    vwap         REAL,
    sigma        REAL,
    meta_json    TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL,
    UNIQUE(strategy, symbol, bar_ts, action, reason)
);
CREATE INDEX IF NOT EXISTS idx_signals_strategy ON signals(strategy, symbol, bar_ts);

CREATE TABLE IF NOT EXISTS backtest_runs (
    id            TEXT PRIMARY KEY,
    strategy      TEXT NOT NULL,
    symbol        TEXT NOT NULL,
    config_json   TEXT NOT NULL,
    metrics_json  TEXT NOT NULL,
    diagnostics   TEXT NOT NULL DEFAULT '{}',
    data_from     INTEGER,
    data_to       INTEGER,
    bars_used     INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS backtest_trades (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    side        TEXT NOT NULL,
    qty         REAL NOT NULL,
    entry_ts    INTEGER NOT NULL,
    entry_price REAL NOT NULL,
    exit_ts     INTEGER NOT NULL,
    exit_price  REAL NOT NULL,
    pnl         REAL NOT NULL,
    return_pct  REAL NOT NULL,
    fees        REAL NOT NULL,
    exit_reason TEXT NOT NULL,
    FOREIGN KEY (run_id) REFERENCES backtest_runs(id)
);
CREATE INDEX IF NOT EXISTS idx_bt_trades_run ON backtest_trades(run_id);

CREATE TABLE IF NOT EXISTS backtest_equity (
    run_id TEXT NOT NULL,
    ts     INTEGER NOT NULL,
    equity REAL NOT NULL,
    PRIMARY KEY (run_id, ts)
);

CREATE TABLE IF NOT EXISTS strategy_state (
    strategy   TEXT NOT NULL,
    symbol     TEXT NOT NULL,
    mode       TEXT NOT NULL,
    status     TEXT NOT NULL,
    qty        REAL NOT NULL DEFAULT 0,
    avg_price  REAL NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (strategy, symbol)
);

CREATE TABLE IF NOT EXISTS shadow_trades (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id      TEXT,
    strategy    TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    side        TEXT NOT NULL,
    qty         REAL NOT NULL,
    entry_ts    INTEGER NOT NULL,
    entry_price REAL NOT NULL,
    exit_ts     INTEGER,
    exit_price  REAL,
    pnl         REAL,
    fees        REAL NOT NULL DEFAULT 0,
    status      TEXT NOT NULL,
    reason      TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shadow_runs (
    id           TEXT PRIMARY KEY,
    strategy     TEXT NOT NULL,
    symbols      TEXT NOT NULL,
    status       TEXT NOT NULL,
    metrics_json TEXT NOT NULL DEFAULT '{}',
    note         TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS risk_events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL,
    strategy   TEXT NOT NULL,
    rule       TEXT NOT NULL,
    severity   TEXT NOT NULL,
    detail     TEXT NOT NULL,
    resolved   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS paper_orders (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency   TEXT NOT NULL UNIQUE,
    strategy      TEXT NOT NULL,
    symbol        TEXT NOT NULL,
    side          TEXT NOT NULL,
    qty           REAL NOT NULL,
    order_type    TEXT NOT NULL,
    limit_price   REAL,
    status        TEXT NOT NULL,
    broker_order_id TEXT,
    request_json  TEXT NOT NULL,
    response_json TEXT NOT NULL DEFAULT '{}',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS decisions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    actor       TEXT NOT NULL,
    kind        TEXT NOT NULL,
    summary     TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_decisions_ts ON decisions(ts DESC);

CREATE TABLE IF NOT EXISTS agent_runs (
    id          TEXT PRIMARY KEY,
    agent       TEXT NOT NULL,
    role        TEXT NOT NULL,
    status      TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    credits     REAL,
    summary     TEXT NOT NULL DEFAULT '',
    session_id  TEXT,
    source      TEXT NOT NULL,
    meta_json   TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS watchlist (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy   TEXT NOT NULL,
    symbol     TEXT NOT NULL,
    reason     TEXT NOT NULL,
    confidence REAL,
    active     INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    UNIQUE(strategy, symbol)
);

CREATE TABLE IF NOT EXISTS news_items (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    symbol      TEXT,
    headline    TEXT NOT NULL,
    source      TEXT NOT NULL,
    url         TEXT,
    sentiment   REAL,
    catalyst    TEXT,
    confidence  REAL,
    raw_json    TEXT NOT NULL DEFAULT '{}',
    UNIQUE(headline, source)
);

CREATE TABLE IF NOT EXISTS system_state (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS execution_fills (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency     TEXT NOT NULL,
    broker_order_id TEXT,
    ts              TEXT NOT NULL,
    qty             REAL NOT NULL,
    price           REAL NOT NULL,
    commission      REAL NOT NULL DEFAULT 0,
    raw_json        TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_fills_order ON execution_fills(idempotency);

CREATE TABLE IF NOT EXISTS execution_positions (
    account_id TEXT NOT NULL,
    symbol     TEXT NOT NULL,
    qty        REAL NOT NULL,
    avg_price  REAL NOT NULL,
    source     TEXT NOT NULL DEFAULT 'broker',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (account_id, symbol)
);

CREATE TABLE IF NOT EXISTS reconciliation_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    status      TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}'
);

-- Read-only observations pulled from the broker. They never feed the execution engine
-- ledger: a supervised/manual order appears here precisely because the engine did not route it.
CREATE TABLE IF NOT EXISTS broker_orders (
    account_id      TEXT NOT NULL,
    broker_order_id TEXT NOT NULL,
    market          INTEGER NOT NULL,
    symbol          TEXT NOT NULL,
    stock_name      TEXT,
    side            TEXT NOT NULL,
    qty             REAL NOT NULL,
    order_type      TEXT NOT NULL,
    status_code     INTEGER NOT NULL,
    status          TEXT NOT NULL,
    cum_qty         REAL NOT NULL DEFAULT 0,
    avg_fill_price  REAL,
    order_time_type INTEGER,
    remark          TEXT,
    create_us       INTEGER NOT NULL,
    update_us       INTEGER,
    create_ts       TEXT NOT NULL,
    update_ts       TEXT,
    source          TEXT NOT NULL,
    first_seen_at   TEXT NOT NULL,
    observed_at     TEXT NOT NULL,
    raw_json        TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (account_id, broker_order_id)
);
CREATE INDEX IF NOT EXISTS idx_broker_orders_time ON broker_orders(account_id, create_us DESC);

CREATE TABLE IF NOT EXISTS broker_fills (
    account_id      TEXT NOT NULL,
    broker_order_id TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    side            TEXT NOT NULL,
    qty             REAL NOT NULL,
    price           REAL NOT NULL,
    filled_us       INTEGER NOT NULL,
    filled_ts       TEXT NOT NULL,
    fee             REAL,
    fee_source      TEXT NOT NULL DEFAULT 'not_reported',
    source          TEXT NOT NULL,
    first_seen_at   TEXT NOT NULL,
    observed_at     TEXT NOT NULL,
    raw_json        TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (account_id, broker_order_id)
);
CREATE INDEX IF NOT EXISTS idx_broker_fills_time ON broker_fills(account_id, filled_us DESC);

CREATE TABLE IF NOT EXISTS broker_accounts (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id        TEXT NOT NULL,
    market            TEXT NOT NULL,
    ts                TEXT NOT NULL,
    total_asset       REAL,
    cash              REAL,
    market_value      REAL,
    long_market_value REAL,
    short_market_value REAL,
    buying_power      REAL,
    hold              REAL,
    positions_json    TEXT NOT NULL DEFAULT '[]',
    source            TEXT NOT NULL,
    raw_json          TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_broker_accounts_ts ON broker_accounts(account_id, ts DESC);

CREATE TABLE IF NOT EXISTS broker_reconciliations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    account_id  TEXT NOT NULL,
    status      TEXT NOT NULL,
    routing     TEXT NOT NULL,
    detail_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS broker_sync_runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    account_id  TEXT NOT NULL,
    status      TEXT NOT NULL,
    orders_seen INTEGER NOT NULL DEFAULT 0,
    orders_new  INTEGER NOT NULL DEFAULT 0,
    fills_seen  INTEGER NOT NULL DEFAULT 0,
    fills_new   INTEGER NOT NULL DEFAULT 0,
    snapshot    TEXT NOT NULL DEFAULT 'skipped',
    error       TEXT,
    duration_ms INTEGER
);
"""


def connect(path: Path | None = None) -> sqlite3.Connection:
    target = path or settings.db_path
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(target, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init_db(path: Path | None = None) -> None:
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(shadow_trades)")}
        if "run_id" not in columns:
            conn.execute("ALTER TABLE shadow_trades ADD COLUMN run_id TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_shadow_run ON shadow_trades(run_id)")
        order_columns = {row["name"] for row in conn.execute("PRAGMA table_info(paper_orders)")}
        for column, ddl in (
            ("account_id", "TEXT"),
            ("broker_status", "TEXT"),
            ("filled_qty", "REAL NOT NULL DEFAULT 0"),
            ("avg_fill_price", "REAL"),
            ("error", "TEXT"),
            ("submitted_at", "TEXT"),
            # MCP ticket dispatch (UTC ISO timestamps; see execution.py ticket lifecycle)
            ("ticket_expires_at", "TEXT"),
            ("claimed_by", "TEXT"),
            ("claimed_at", "TEXT"),
            ("lease_expires_at", "TEXT"),
            # Price the strategy decided on (signal-bar close); fill vs this = live execution cost
            ("reference_price", "REAL"),
        ):
            if column not in order_columns:
                conn.execute(f"ALTER TABLE paper_orders ADD COLUMN {column} {ddl}")
    finally:
        conn.close()


@contextmanager
def session() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()
