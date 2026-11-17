from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from . import moomoo
from .config import settings
from .db import session

CONTESTS = {"5829922": "Moomoo x Qoder AI Paper Trading Agent Challenge"}
KNOWN_PAPER = {
    "5825014": "HK paper",
    "5825015": "SG paper",
    "5825016": "JP paper",
    "5825017": "US futures paper",
    "5825018": "SG futures paper",
    "5825020": "US standard paper (1,000,000)",
    "5825021": "KR paper",
    "5829922": "US competition paper (100,000)",
}


def _walk(node: Any):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def _first(record: dict, keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in record and record[key] not in (None, ""):
            return record[key]
    lowered = {str(k).lower(): v for k, v in record.items()}
    for key in keys:
        if key.lower() in lowered and lowered[key.lower()] not in (None, ""):
            return lowered[key.lower()]
    return None


def list_sim_accounts() -> list[dict]:
    result = moomoo.sim_accounts()
    if not result.ok:
        return []
    accounts = []
    for record in _walk(result.payload):
        acc_id = _first(record, ("acc_id", "account_id", "accid", "id"))
        if acc_id is None:
            continue
        accounts.append(
            {
                "account_id": str(acc_id),
                "market": str(_first(record, ("market", "trd_market", "market_id")) or ""),
                "account_type": _first(record, ("acc_type", "account_type", "trd_env")),
                "label": KNOWN_PAPER.get(str(acc_id), ""),
                "raw": record,
            }
        )
    dedup: dict[str, dict] = {}
    for account in accounts:
        dedup.setdefault(account["account_id"], account)
    return list(dedup.values())


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def funds_snapshot() -> dict:
    result = moomoo.account_funds(settings.account_id)
    data = moomoo.envelope_data(result.payload)
    id_keys = ("acc_id", "account_id", "accid")
    candidates = [r for r in _walk(data) if any(k in r for k in ("total_asset", "total_assets"))]
    tagged = [r for r in candidates if _first(r, id_keys) is not None]
    record = next((r for r in tagged if str(_first(r, id_keys)) == settings.account_id), None)
    if record is None and not tagged:
        record = candidates[0] if candidates else {}
    record = record or {}
    snapshot = {
        "account_id": settings.account_id,
        "market": "US",
        "ts": datetime.now(timezone.utc).isoformat(),
        "total_asset": _num(_first(record, ("total_asset", "total_assets", "net_assets"))),
        "cash": _num(_first(record, ("cash", "cash_balance", "available_cash", "avl_withdrawal_cash"))),
        "market_value": _num(_first(record, ("market_val", "market_value", "securities_assets", "mv"))),
        "buying_power": _num(_first(record, ("power", "buying_power", "max_power_long"))),
        "realized_profit": _num(_first(record, ("realized_pl", "realized_profit"))),
        "unrealized_profit": _num(_first(record, ("unrealized_pl", "unrealized_profit"))),
        "source": "moomoo-cli:account funds",
        "raw": data if isinstance(data, (dict, list)) else {},
        "ok": result.ok,
        "error": None if result.ok else (result.stderr or "account funds failed")[:500],
    }
    return snapshot


def store_snapshot(snapshot: dict) -> None:
    with session() as conn:
        conn.execute(
            """
            INSERT INTO account_snapshots(account_id, market, ts, total_asset, cash, market_value,
                                          buying_power, realized_profit, unrealized_profit, source, raw_json)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                snapshot["account_id"],
                snapshot["market"],
                snapshot["ts"],
                snapshot["total_asset"],
                snapshot["cash"],
                snapshot["market_value"],
                snapshot["buying_power"],
                snapshot["realized_profit"],
                snapshot["unrealized_profit"],
                snapshot["source"],
                json.dumps(snapshot.get("raw", {}))[:20000],
            ),
        )


def latest_snapshot() -> dict | None:
    with session() as conn:
        row = conn.execute("SELECT * FROM account_snapshots ORDER BY ts DESC LIMIT 1").fetchone()
    if not row:
        return None
    return {k: row[k] for k in row.keys() if k != "raw_json"}


def verify() -> dict:
    """Verifies the competition paper account is the one configured. Never touches other accounts."""
    accounts = list_sim_accounts()
    match = next((a for a in accounts if a["account_id"] == settings.account_id), None)
    funds = funds_snapshot()
    checks = [
        {
            "rule": "account_configured",
            "passed": bool(settings.account_id),
            "detail": f"account_id={settings.account_id or 'missing'}",
        },
        {
            "rule": "account_visible",
            "passed": match is not None,
            "detail": "found in sim account list" if match else "not returned by sim account list",
        },
        {
            "rule": "is_competition_account",
            "passed": settings.account_id in CONTESTS,
            "detail": CONTESTS.get(settings.account_id, "unknown account id"),
        },
        {
            "rule": "not_legacy_practice",
            "passed": settings.account_id != "5825020",
            "detail": "must not be the US$1,000,000 standard paper account",
        },
        {
            "rule": "paper_permissions",
            "passed": funds.get("ok", False),
            "detail": "read-only funds query" if funds.get("ok") else str(funds.get("error")),
        },
    ]
    if funds.get("total_asset") is not None:
        checks.append(
            {
                "rule": "starting_capital",
                "passed": abs(funds["total_asset"] - 100_000) < 1,
                "detail": f"total_asset={funds['total_asset']:.2f}",
            }
        )
    passed = all(c["passed"] for c in checks)
    with session() as conn:
        conn.execute(
            "INSERT INTO account_checks(account_id, ts, checks_json, passed, detail) VALUES (?,?,?,?,?)",
            (
                settings.account_id,
                datetime.now(timezone.utc).isoformat(),
                json.dumps(checks),
                1 if passed else 0,
                "" if passed else "one or more account checks failed",
            ),
        )
    if funds.get("ok"):
        store_snapshot(funds)
    return {"account_id": settings.account_id, "passed": passed, "checks": checks, "funds": {k: v for k, v in funds.items() if k != "raw"}}
