from __future__ import annotations

import pytest

from app import costs, strategy_noise_band as strat


def test_retail_buy_pays_no_commission_and_only_cat() -> None:
    model = costs.get("moomoo_us_retail_2026_10")
    fee = model.fees(100, 740.0, is_buy=True)
    assert fee == pytest.approx(100 * 0.000003)  # CAT only; no commission, no SEC/TAF on buys


def test_retail_sell_pays_sec_fee_on_notional_with_minimum() -> None:
    model = costs.get("moomoo_us_retail_2026_10")
    fee = model.fees(100, 740.0, is_buy=False)
    assert fee == pytest.approx(100 * 0.000003 + 0.0000206 * 74_000)

    tiny = model.fees(1, 1.0, is_buy=False)
    assert tiny == pytest.approx(0.000003 + 0.01)  # SEC minimum $0.01 per sell trade


def test_retail_sell_fee_exceeds_legacy_assumption_at_etf_prices() -> None:
    retail = costs.get("moomoo_us_retail_2026_10")
    legacy = costs.get("paper_v2_legacy")
    # Ad valorem SEC fee on a $740 sale is larger than the old $0.0035/share assumption.
    assert retail.fees(100, 740.0, is_buy=False) > legacy.fees(100, 740.0, is_buy=False)
    assert legacy.fees(100, 740.0, is_buy=True) == pytest.approx(0.35)


def test_fill_price_moves_against_the_taker() -> None:
    model = costs.get("moomoo_us_retail_2026_10")
    assert model.fill_price(100.0, is_buy=True) > 100.0
    assert model.fill_price(100.0, is_buy=False) < 100.0


def test_unknown_cost_model_fails_loudly() -> None:
    with pytest.raises(ValueError):
        costs.get("not_a_model")


def test_paper_competition_charges_a_flat_platform_fee_per_order() -> None:
    model = costs.get("moomoo_paper_competition_2026_11")
    assert model.fees(100, 740.0, is_buy=True) == pytest.approx(0.99)
    assert model.fees(1, 1.0, is_buy=True) == pytest.approx(0.99)


def test_paper_competition_sell_adds_capped_taf_and_no_sec_fee() -> None:
    model = costs.get("moomoo_paper_competition_2026_11")
    assert model.fees(100, 740.0, is_buy=False) == pytest.approx(0.99 + 100 * 0.000166)
    capped = model.fees(100_000, 740.0, is_buy=False)
    assert capped == pytest.approx(0.99 + 8.30)


def test_paper_competition_model_is_selectable_by_params() -> None:
    params = strat.Params.from_dict({"cost_model": "moomoo_paper_competition_2026_11"})
    assert params.costs().model_id == "moomoo_paper_competition_2026_11"


def test_params_default_to_the_evidenced_model_and_allow_slippage_override() -> None:
    params = strat.Params.from_dict({})
    assert params.cost_model == "moomoo_us_retail_2026_10"
    assert params.costs().slippage_per_share == pytest.approx(0.001)

    overridden = strat.Params.from_dict({"slippage_per_share": 0.01})
    assert overridden.costs().slippage_per_share == pytest.approx(0.01)
    assert overridden.to_dict()["slippage_per_share"] == pytest.approx(0.01)
