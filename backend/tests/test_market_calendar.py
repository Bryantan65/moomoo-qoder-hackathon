from __future__ import annotations

from datetime import datetime

from app import market_calendar as cal
from app import risk, watchdog

NY = cal.NY

# Wednesday 2026-11-18, an ordinary full session.
def _wed(hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, 18, hour, minute, tzinfo=NY)


def test_phase_boundaries_on_a_regular_session() -> None:
    assert cal.session_for(_wed(3, 59)).phase == "closed"
    assert cal.session_for(_wed(4, 0)).phase == "premarket"
    assert cal.session_for(_wed(9, 29)).phase == "premarket"
    assert cal.session_for(_wed(9, 30)).phase == "open"
    assert cal.session_for(_wed(15, 54)).phase == "open"
    assert cal.session_for(_wed(15, 55)).phase == "open"
    assert cal.session_for(_wed(16, 0)).phase == "after_hours"
    assert cal.session_for(_wed(19, 59)).phase == "after_hours"
    assert cal.session_for(_wed(20, 0)).phase == "closed"


def test_regular_session_windows() -> None:
    session = cal.session_for(_wed(11, 0))
    assert session.trading_day is True
    assert session.accepting_orders is True
    assert session.rth_close.hour == 16
    assert session.entry_cutoff.strftime("%H:%M") == "15:55"
    assert session.extended_close.strftime("%H:%M") == "20:00"


def test_thanksgiving_is_a_holiday() -> None:
    session = cal.session_for(datetime(2026, 11, 26, 12, 0, tzinfo=NY))
    assert session.phase == "holiday"
    assert session.trading_day is False
    assert session.accepting_orders is False
    assert session.holiday == "Thanksgiving Day"


def test_day_after_thanksgiving_early_close() -> None:
    assert cal.session_for(datetime(2026, 11, 27, 12, 54, tzinfo=NY)).phase == "open"
    session = cal.session_for(datetime(2026, 11, 27, 12, 56, tzinfo=NY))
    assert session.early_close is True
    assert session.rth_close.strftime("%H:%M") == "13:00"
    assert session.entry_cutoff.strftime("%H:%M") == "12:55"
    assert session.extended_close.strftime("%H:%M") == "17:00"
    assert cal.session_for(datetime(2026, 11, 27, 13, 1, tzinfo=NY)).phase == "after_hours"
    assert cal.session_for(datetime(2026, 11, 27, 17, 0, tzinfo=NY)).phase == "closed"


def test_christmas_eve_2026_early_close_and_weekend() -> None:
    eve = cal.session_for(datetime(2026, 12, 24, 12, 0, tzinfo=NY))
    assert eve.early_close is True and eve.phase == "open"
    assert cal.session_for(datetime(2026, 11, 21, 12, 0, tzinfo=NY)).phase == "weekend"


def test_order_types_are_restricted_outside_regular_hours() -> None:
    assert cal.order_type_allowed("open", "market")[0] is True
    assert cal.order_type_allowed("open", "limit")[0] is True
    assert cal.order_type_allowed("premarket", "limit")[0] is True
    assert cal.order_type_allowed("premarket", "market")[0] is False
    assert cal.order_type_allowed("after_hours", "market")[0] is False
    assert cal.order_type_allowed("closed", "limit")[0] is False


def test_strategy_a_is_regular_session_only() -> None:
    assert cal.strategy_allows_phase("A", "open")[0] is True
    assert cal.strategy_allows_phase("A", "premarket")[0] is False
    assert cal.strategy_allows_phase("A", "after_hours")[0] is False


def _portfolio(**overrides) -> risk.Portfolio:
    values = dict(equity=100_000.0, cash=100_000.0, day_start_equity=100_000.0, peak_equity=100_000.0)
    values.update(overrides)
    return risk.Portfolio(**values)


def _intent(**overrides) -> risk.OrderIntent:
    values = dict(strategy="A", symbol="SPY", side="buy", qty=10, price=100, idempotency="cal-1", mode="paper")
    values.update(overrides)
    return risk.OrderIntent(**values)


def _market(now: datetime, *, extended: bool = False) -> risk.MarketContext:
    return risk.MarketContext(
        data_age_seconds=60,
        is_market_open=None,
        now=now,
        orders_today=10,
        session=cal.session_for(now).to_dict(),
        extended_hours=extended,
    )


def _rules(result: dict) -> dict[str, dict]:
    return {row["rule"]: row for row in result["checks"]}


def test_risk_blocks_entries_at_the_early_close_cutoff() -> None:
    cutoff = datetime(2026, 11, 27, 12, 55, tzinfo=NY)
    blocked = risk.evaluate(_intent(), _portfolio(), _market(cutoff))
    assert _rules(blocked)["eod_window"]["passed"] is False

    allowed = risk.evaluate(_intent(), _portfolio(), _market(datetime(2026, 11, 27, 12, 54, tzinfo=NY)))
    assert _rules(allowed)["eod_window"]["passed"] is True
    assert allowed["allowed"] is True


def test_risk_denies_everything_on_a_holiday() -> None:
    now = datetime(2026, 11, 26, 12, 0, tzinfo=NY)
    result = risk.evaluate(_intent(), _portfolio(), _market(now))
    assert result["allowed"] is False
    assert _rules(result)["market_open"]["passed"] is False


def test_risk_denies_unknown_calendar_years() -> None:
    now = datetime(2030, 1, 15, 11, 0, tzinfo=NY)
    result = risk.evaluate(_intent(), _portfolio(), _market(now))
    assert _rules(result)["market_open"]["passed"] is False
    assert "not in the verified exchange calendar" in _rules(result)["market_open"]["detail"]


def test_risk_extended_hours_entry_needs_explicit_strategy_opt_in() -> None:
    now = datetime(2026, 11, 18, 17, 0, tzinfo=NY)
    denied = risk.evaluate(_intent(), _portfolio(), _market(now, extended=False))
    assert _rules(denied)["extended_hours_entry"]["passed"] is False

    opted_in = risk.evaluate(_intent(), _portfolio(), _market(now, extended=True))
    # The EOD window still blocks new exposure after the regular close.
    assert _rules(opted_in)["eod_window"]["passed"] is False

    exit_only = risk.evaluate(
        _intent(side="sell", idempotency="cal-exit"),
        _portfolio(positions={"SPY": {"qty": 10.0, "price": 100.0}}),
        _market(now, extended=False),
    )
    assert _rules(exit_only)["extended_hours_entry"]["passed"] is True
    assert _rules(exit_only)["eod_window"]["passed"] is True


def test_eod_liquidation_due_follows_the_early_close() -> None:
    assert risk.eod_liquidation_due(datetime(2026, 11, 27, 12, 56, tzinfo=NY), True) is True
    assert risk.eod_liquidation_due(datetime(2026, 11, 27, 12, 50, tzinfo=NY), True) is False
    assert risk.eod_liquidation_due(datetime(2026, 11, 27, 13, 11, tzinfo=NY), True) is False
    assert risk.eod_liquidation_due(datetime(2026, 11, 26, 12, 56, tzinfo=NY), True) is False


def test_watchdog_reports_session_and_only_checks_trading_phases() -> None:
    from datetime import timedelta

    from app.db import init_db, session as db_session

    init_db()
    with db_session() as conn:
        conn.execute("DELETE FROM bars")
        now = datetime(2026, 11, 18, 17, 30, tzinfo=NY)
        conn.execute(
            "INSERT INTO bars(symbol, timeframe, ts, open, high, low, close, volume, turnover, source, ingested_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("SPY", "30m", int((now - timedelta(hours=2)).timestamp()), 1, 1, 1, 1, 0, 0, "test", now.isoformat()),
        )
    result = watchdog.data_health(now=now)
    assert result["phase"] == "after_hours"
    assert result["session"]["accepting_orders"] is True
    assert result["stale_streams"] == 1

    closed = watchdog.data_health(now=datetime(2026, 11, 18, 21, 0, tzinfo=NY))
    assert closed["phase"] == "closed"
    assert closed["stale_streams"] == 0
