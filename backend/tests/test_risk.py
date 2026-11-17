from __future__ import annotations

from app import risk


def _portfolio(**overrides) -> risk.Portfolio:
    values = dict(equity=100_000.0, cash=100_000.0, day_start_equity=100_000.0, peak_equity=100_000.0)
    values.update(overrides)
    return risk.Portfolio(**values)


def _intent(**overrides) -> risk.OrderIntent:
    values = dict(strategy="A", symbol="SPY", side="buy", qty=10, price=100, idempotency="k-1", mode="paper")
    values.update(overrides)
    return risk.OrderIntent(**values)


def _market(**overrides) -> risk.MarketContext:
    values = dict(data_age_seconds=60, is_market_open=True, orders_today=10)
    values.update(overrides)
    return risk.MarketContext(**values)


def _rules(result: dict) -> dict[str, dict]:
    return {row["rule"]: row for row in result["checks"]}


def test_competition_order_cap_boundary() -> None:
    assert risk.evaluate(_intent(), _portfolio(), _market(orders_today=199))["allowed"] is True
    result = risk.evaluate(_intent(), _portfolio(), _market(orders_today=200))
    assert result["allowed"] is False
    assert _rules(result)["order_rate_limit"]["passed"] is False


def test_unknown_order_count_fails_closed() -> None:
    result = risk.evaluate(_intent(), _portfolio(), _market(orders_today=None))
    assert result["allowed"] is False
    assert "unknown" in _rules(result)["order_rate_limit"]["detail"]


def test_open_position_cap_blocks_new_symbol_only() -> None:
    full = {f"S{idx}": {"qty": 1.0, "price": 10.0} for idx in range(100)}
    result = risk.evaluate(_intent(symbol="SPY"), _portfolio(positions=full), _market())
    assert _rules(result)["open_position_limit"]["passed"] is False
    add_on = risk.evaluate(_intent(symbol="S0"), _portfolio(positions=full), _market())
    assert _rules(add_on)["open_position_limit"]["passed"] is True
    assert _rules(add_on)["symbol_weight"]["passed"] is True


def test_gross_exposure_counts_projected_position_once() -> None:
    positions = {
        "SPY": {"qty": 70.0, "price": 500.0},  # 35,000 existing
        "QQQ": {"qty": 70.0, "price": 500.0},  # 35,000
        "IWM": {"qty": 50.0, "price": 500.0},  # 25,000
    }
    result = risk.evaluate(_intent(symbol="SPY", qty=2, price=500.0), _portfolio(positions=positions), _market())
    rules = _rules(result)
    # 95% held + 1% added = 96%; the old double count reported 131% and denied the add-on.
    assert "96.00%" in rules["gross_exposure"]["detail"]
    assert rules["gross_exposure"]["passed"] is True
    assert rules["leverage"]["passed"] is True
    assert result["allowed"] is True


def test_gross_exposure_blocks_only_when_projected_total_breaches() -> None:
    positions = {
        "SPY": {"qty": 70.0, "price": 500.0},
        "QQQ": {"qty": 70.0, "price": 500.0},
        "IWM": {"qty": 50.0, "price": 500.0},
    }
    result = risk.evaluate(_intent(symbol="SPY", qty=12, price=500.0), _portfolio(positions=positions), _market())
    rules = _rules(result)
    # 95% + 6% = 101% genuinely exceeds the cap.
    assert "101.00%" in rules["gross_exposure"]["detail"]
    assert rules["gross_exposure"]["passed"] is False


def test_limits_expose_competition_caps() -> None:
    assert risk.LIMITS["max_orders_per_day"] == 200
    assert risk.LIMITS["max_open_positions"] == 100


def test_eod_forced_close_window() -> None:
    from datetime import datetime

    NY = risk.NY
    assert risk.eod_liquidation_due(datetime(2026, 11, 17, 15, 56, tzinfo=NY), True) is True
    assert risk.eod_liquidation_due(datetime(2026, 11, 17, 15, 40, tzinfo=NY), True) is False
    assert risk.eod_liquidation_due(datetime(2026, 11, 17, 16, 11, tzinfo=NY), True) is False
    assert risk.eod_liquidation_due(datetime(2026, 11, 17, 15, 56, tzinfo=NY), False) is False
    assert risk.eod_liquidation_due(datetime(2026, 11, 21, 15, 56, tzinfo=NY), True) is False
