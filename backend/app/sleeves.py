"""Strategy sleeves: which strategy owns which symbols, how much capital it gets, and whether it holds overnight.

Config (`config/trading.json`):
    "sleeves": {
      "A":     {"weight": 0.30},                                         # symbols from strategy_a.symbols, intraday
      "DIP":   {"kind": "dip",   "weight": 0.35, "symbols": [...]},     # overnight, long-only
      "TREND": {"kind": "trend", "weight": 0.35, "symbols": [...]}      # overnight, long-only
    }

Fails closed: if the block is invalid (unknown kind, symbol outside the universe, a symbol owned by two sleeves,
negative weights or a weight sum above the gross budget), no overnight sleeve is active and Strategy A keeps its
pre-sleeve sizing. Exits and the close flatten never depend on this module being valid: an unknown position is
always flattened like an intraday one.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from . import market_calendar
from .config import settings

OVERNIGHT_KINDS = {"dip", "trend"}
DYNAMIC_KINDS = {"sip"}  # symbols come from today's scout nominations, intraday only


@dataclass(frozen=True)
class Sleeve:
    key: str
    kind: str          # "a" | "dip" | "trend"
    symbols: tuple[str, ...]
    weight: float

    @property
    def overnight(self) -> bool:
        return self.kind in OVERNIGHT_KINDS


def configured(gross_budget: float = 1.0) -> tuple[list[Sleeve], list[str]]:
    """(valid sleeves, problems). With any problem the overnight sleeves are dropped (fail closed)."""
    from . import strategy_noise_band as strat

    raw = settings.raw.get("sleeves")
    if not raw:
        return [], []
    problems: list[str] = []
    sleeves: list[Sleeve] = []
    for key, spec in raw.items():
        if not isinstance(spec, dict) or spec.get("enabled", True) is False:
            continue
        kind = "a" if key == "A" else str(spec.get("kind", ""))
        if kind not in {"a"} | OVERNIGHT_KINDS | DYNAMIC_KINDS:
            problems.append(f"{key}: unknown kind {kind!r}")
            continue
        try:
            weight = float(spec.get("weight"))
        except (TypeError, ValueError):
            problems.append(f"{key}: weight missing")
            continue
        if not 0.0 <= weight <= 1.0:
            problems.append(f"{key}: weight {weight} outside [0, 1]")
        symbols = tuple(strat.live_symbols()) if kind == "a" else tuple(spec.get("symbols") or ())
        outside = [s for s in symbols if s not in settings.universe]
        if outside:
            problems.append(f"{key}: symbols outside the universe {outside}")
        if not symbols and kind not in DYNAMIC_KINDS:
            problems.append(f"{key}: no symbols")
        sleeves.append(Sleeve(key=key, kind=kind, symbols=symbols, weight=weight))
    owners: dict[str, str] = {}
    for sleeve in sleeves:
        for symbol in sleeve.symbols:
            if symbol in owners:
                problems.append(f"{symbol} owned by both {owners[symbol]} and {sleeve.key}")
            owners[symbol] = sleeve.key
    if not problems:
        from . import ai_agents  # allocator weights apply only when enabled, clamped, for today's session

        tilted = ai_agents.applied_weights()
        if tilted:
            sleeves = [Sleeve(s.key, s.kind, s.symbols, tilted.get(s.key, s.weight)) for s in sleeves]
    total = sum(s.weight for s in sleeves)
    if total > gross_budget + 1e-9:
        problems.append(f"sleeve weights sum {total:.2f} > gross budget {gross_budget:.2f}")
    if problems:
        return [], problems
    return sleeves, []


def flatten_day(now: datetime | None) -> bool:
    """True on owner-listed sessions (`overnight_flatten.dates`, NY dates) when overnight sleeves must end flat:
    they exit at the decision bar, take no entries, and lose their close-flatten exemption."""
    if now is None:
        return False
    from . import advisor

    dates = (advisor.overlay(settings.raw, now).get("overnight_flatten") or {}).get("dates") or []
    return now.astimezone(market_calendar.NY).date().isoformat() in {str(d) for d in dates}


OWNER_KEY = "OWNER"


def owner_picks(now: datetime | None = None) -> dict[str, dict]:
    """Owner discretionary picks (`owner_picks` in config): {symbol: {notional, max_price, stop_close_below, from,
    until, optional sell_from}}. Invalid entries are dropped (fail closed). With `now`, only picks whose [from, until] covers today."""
    raw = settings.raw.get("owner_picks") or {}
    out: dict[str, dict] = {}
    today = now.astimezone(market_calendar.NY).date().isoformat() if now else None
    for symbol, spec in raw.items():
        if not isinstance(spec, dict) or not str(symbol).isupper():
            continue
        try:
            pick = {"notional": float(spec["notional"]), "max_price": float(spec["max_price"]),
                    "stop_close_below": float(spec["stop_close_below"]), "from": str(spec["from"]), "until": str(spec["until"])}
        except (KeyError, TypeError, ValueError):
            continue
        if not (0 < pick["notional"] <= 20_000 and 0 < pick["stop_close_below"] < pick["max_price"]):
            continue
        if spec.get("sell_from") is not None:
            sell_from = str(spec["sell_from"])
            if not (len(sell_from) == 10 and pick["from"] <= sell_from <= pick["until"]):
                continue
            pick["sell_from"] = sell_from
        if today and not (pick["from"] <= today <= pick["until"]):
            continue
        out[str(symbol)] = pick
    return out


def overnight_symbols(now: datetime | None = None) -> set[str]:
    """Symbols whose LONG positions are allowed to stay open overnight. Empty when the config is invalid, or on a
    flatten day when `now` is given. Owner picks are held overnight inside their date window (with `now`)."""
    if flatten_day(now):
        return set()
    sleeves, problems = configured()
    if problems:
        return set(owner_picks(now)) if now else set()
    if now is not None:
        return {symbol for sleeve in sleeves if sleeve.overnight for symbol in sleeve.symbols} | set(owner_picks(now))
    return {symbol for sleeve in sleeves if sleeve.overnight for symbol in sleeve.symbols}


def a_weight() -> float | None:
    sleeves, problems = configured()
    if problems:
        return None
    for sleeve in sleeves:
        if sleeve.kind == "a":
            return sleeve.weight
    return None


def decision_bar_ts(now: datetime) -> int | None:
    """Label (epoch) of today's overnight-sleeve decision bar: the 30m bar ending 30 minutes before the regular
    close (15:30 ET, or 12:30 ET on early closes). None outside the regular session."""
    calendar = market_calendar.session_for(now)
    if calendar.phase != "open":
        return None
    return int((calendar.rth_close - timedelta(minutes=30)).timestamp())


def static_symbols() -> set[str]:
    """Symbols owned by a fixed-universe sleeve (A, DIP, TREND). A scout pick never trades one of these."""
    sleeves, problems = configured()
    return {symbol for sleeve in sleeves for symbol in sleeve.symbols} | set(owner_picks())


def sip_config() -> dict | None:
    """The SIP sleeve's settings, or None when it is absent, disabled or the sleeve config is invalid."""
    sleeves, problems = configured()
    if problems:
        return None
    for sleeve in sleeves:
        if sleeve.kind == "sip":
            from . import advisor

            spec = (advisor.overlay(settings.raw).get("sleeves") or {}).get(sleeve.key) or {}
            return {
                "key": sleeve.key,
                "weight": sleeve.weight,
                "max_names": int(spec.get("max_names", 2)),
                "min_rvol": float(spec.get("min_rvol", 1.5)),
                "min_confidence": float(spec.get("min_confidence", 0.6)),
                "judgements": tuple(spec.get("judgements") or ("genuine_surprise", "partially_priced")),
            }
    return None


def first_bar_ts(now: datetime) -> int | None:
    """Label of today's first regular-session 30m bar (10:00 ET)."""
    calendar = market_calendar.session_for(now)
    if calendar.phase != "open":
        return None
    return int((calendar.rth_open + timedelta(minutes=30)).timestamp())
