from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from typing import Any

from .config import settings


class MoomooError(RuntimeError):
    pass


class CommandNotAllowed(MoomooError):
    pass


# Structural read-only guard: no argv token may reference an order-writing verb.
_FORBIDDEN_TOKENS = {
    "order",
    "buy",
    "sell",
    "cancel",
    "modify",
    "place",
    "submit",
    "replace",
    "execute",
    "crypto",
    "deal",
    "transfer",
}

_ALLOWED_TOP = {
    "quote",
    "snapshot",
    "kline",
    "history-kline",
    "basicinfo",
    "market-state",
    "trading-days",
    "auth",
    "check",
    "version",
    "config",
    "sim",
    "account",
    "position",
    "capital",
    "news",
    "news-by-security",
    "news-by-source",
    "search",
    "rank",
    "rank-top-movers",
    "rank-hot-list",
    "ticker",
    "rt-data",
    "order-book",
}

# `sim order` is a write namespace (buy/sell/place/modify/cancel); only its two listing
# subcommands are read-only and therefore allowlisted as exact prefixes.
_SIM_READ_PREFIXES = (
    ("sim", "account", "funds"),
    ("sim", "account", "list"),
    ("sim", "order", "history"),
    ("sim", "order", "list"),
    ("sim", "position"),
)


@dataclass
class CliResult:
    args: list[str]
    ok: bool
    payload: Any
    stderr: str
    duration_ms: int


def _guard(args: list[str]) -> None:
    if not args:
        raise CommandNotAllowed("empty command")
    lowered = [arg.lower() for arg in args]
    if lowered[0] not in _ALLOWED_TOP:
        raise CommandNotAllowed(f"command not allowlisted: {args[0]}")
    if lowered[0] == "sim":
        matched = next((prefix for prefix in _SIM_READ_PREFIXES if tuple(lowered[: len(prefix)]) == prefix), None)
        if matched is None:
            raise CommandNotAllowed(f"sim subcommand is not read-only: {' '.join(args[:3])}")
        # The prefix names a read verb, but later argv can still smuggle a write verb
        # (e.g. `sim order list place`); scan the remainder instead of returning early.
        for token in lowered[len(matched) :]:
            if token in _FORBIDDEN_TOKENS:
                raise CommandNotAllowed(f"read-only guard blocked token: {token}")
        return
    for token in lowered:
        if token in _FORBIDDEN_TOKENS:
            raise CommandNotAllowed(f"read-only guard blocked token: {token}")


def _parse_json(stdout: str) -> Any:
    text = stdout.strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for idx, ch in enumerate(text):
        if ch in "{[":
            try:
                return json.loads(text[idx:])
            except json.JSONDecodeError:
                continue
    return None


def _resolve_binary() -> str:
    configured = settings.moomoo_bin
    if os.path.dirname(configured):
        return configured
    found = shutil.which(configured)
    if found:
        return found
    if os.name == "nt":
        for ext in (".cmd", ".exe", ".bat"):
            found = shutil.which(configured + ext)
            if found:
                return found
    return configured


def run(args: list[str], timeout: int = 90) -> CliResult:
    _guard(args)
    import time

    started = time.perf_counter()
    try:
        proc = subprocess.run(
            [_resolve_binary(), *args, "--format", "json"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise MoomooError(
            "moomoo CLI not found. Install it from https://github.com/MoomooOpen/moomoo-cli"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise MoomooError(f"moomoo CLI timed out after {timeout}s: {' '.join(args)}") from exc

    duration = int((time.perf_counter() - started) * 1000)
    payload = _parse_json(proc.stdout)
    return CliResult(
        args=args,
        ok=proc.returncode == 0,
        payload=payload,
        stderr=proc.stderr.strip(),
        duration_ms=duration,
    )


def envelope_data(payload: Any) -> Any:
    """Unwrap the common {"code":0,"data":...} envelopes."""
    if isinstance(payload, dict):
        for key in ("data", "result"):
            if key in payload and not isinstance(payload[key], (str, int, float)):
                return payload[key]
    return payload


def auth_status() -> dict:
    result = run(["auth", "status"])
    data = envelope_data(result.payload)
    if not isinstance(data, dict):
        data = {}
    data.setdefault("cli_ok", result.ok)
    if result.stderr and not result.ok:
        data.setdefault("error", result.stderr)
    return data


def kline(symbol: str, ktype: int, num: int = 370, extended_time: int = 0) -> CliResult:
    return run(
        [
            "history-kline",
            f"US.{symbol}",
            "--ktype",
            str(ktype),
            "--num",
            str(num),
            "--extended-time",
            str(extended_time),
            "--autype",
            "0",
        ]
    )


def history_kline(
    symbol: str,
    ktype: int,
    end: str,
    num: int = 370,
    extended_time: int = 0,
) -> CliResult:
    return run(
        [
            "history-kline",
            f"US.{symbol}",
            "--ktype",
            str(ktype),
            "--num",
            str(num),
            "--end",
            end,
            "--extended-time",
            str(extended_time),
            "--autype",
            "0",
        ]
    )


def quote(symbols: list[str]) -> CliResult:
    return run(["quote", *[f"US.{s}" for s in symbols]])


def snapshot(symbols: list[str]) -> CliResult:
    return run(["snapshot", *[f"US.{s}" for s in symbols]])


def market_state(symbols: list[str]) -> CliResult:
    return run(["market-state", *[f"US.{s}" for s in symbols]])


def sim_accounts() -> CliResult:
    return run(["sim", "account", "list"])


def account_funds(account_id: str) -> CliResult:
    return run(["account", "funds", "--account", account_id])


def positions(account_id: str) -> CliResult:
    return run(["position", "--account", account_id])


def sim_history_orders(
    account_id: str,
    market: str = "US",
    start_us: int | None = None,
    end_us: int | None = None,
    page_size: int = 50,
    next_key: str | None = None,
) -> CliResult:
    args = ["sim", "order", "history", "-a", account_id, "-m", market, "--page-size", str(page_size)]
    if start_us is not None:
        args.extend(["--start", str(start_us)])
    if end_us is not None:
        args.extend(["--end", str(end_us)])
    if next_key:
        args.extend(["--next-key", next_key])
    return run(args)


def sim_open_orders(account_id: str, market: str = "US") -> CliResult:
    return run(["sim", "order", "list", "-a", account_id, "-m", market])


def sim_positions(account_id: str, market: str = "US") -> CliResult:
    return run(["sim", "position", "-a", account_id, "-m", market])


def sim_funds(account_id: str) -> CliResult:
    return run(["sim", "account", "funds", "-a", account_id])


def news_by_security(symbol: str, page_size: int = 20) -> CliResult:
    return run(["news-by-security", "--symbol", f"US.{symbol}", "--page-size", str(page_size)])


def rank(kind: str, market: str = "US", count: int = 20) -> CliResult:
    return run(["rank", kind, "--market", market, "--count", str(count)])
