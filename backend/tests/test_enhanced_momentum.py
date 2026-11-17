from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from app import enhanced_momentum as em
from app import strategy_noise_band as strat


def _volume_frame() -> pd.DataFrame:
    rows = []
    for session in range(1, 23):
        for bar in range(13):
            volume = 300.0 if session == 22 else 100.0
            rows.append({"session": session, "bar_index": bar, "volume": volume})
    return pd.DataFrame(rows)


def test_relative_volume_uses_prior_sessions_only() -> None:
    frame = _volume_frame()
    rel = em.relative_volume(frame, sessions=20)
    frame = frame.assign(rel=rel.to_numpy())
    last = frame[(frame["session"] == 22) & (frame["bar_index"] == 12)]["rel"].iloc[0]
    assert last == pytest.approx(3.0)
    baseline = frame[(frame["session"] == 15) & (frame["bar_index"] == 12)]["rel"].iloc[0]
    assert baseline == pytest.approx(1.0)

    changed = _volume_frame()
    changed.loc[changed["session"] == 22, "volume"] = 900.0
    rel_changed = em.relative_volume(changed, sessions=20)
    check = changed.assign(rel=rel_changed.to_numpy())
    earlier = check[(check["session"] == 20) & (check["bar_index"] == 12)]["rel"].iloc[0]
    original = frame[(frame["session"] == 20) & (frame["bar_index"] == 12)]["rel"].iloc[0]
    assert earlier == pytest.approx(original)


def test_breadth_is_share_above_vwap() -> None:
    def frame(values: list[tuple[int, float, float]]) -> pd.DataFrame:
        return pd.DataFrame(
            [{"ts": ts, "close": close, "vwap": 100.0, "sigma": 0.01} for ts, close in values]
        )

    frames = {
        "SPY": frame([(1, 101.0), (2, 99.0)]),
        "QQQ": frame([(1, 99.0), (2, 101.0)]),
        "IWM": frame([(1, 101.0), (2, 101.0)]),
    }
    breadth = em.breadth_series(frames)
    assert breadth.loc[1] == pytest.approx(2 / 3)
    assert breadth.loc[2] == pytest.approx(2 / 3)


def _gate_frame(breadth: float) -> pd.DataFrame:
    rows = [
        {"ts": 1000, "session": 1, "open": 100.0, "close": 100.0, "band_upper": 101.0, "band_lower": 99.0, "vwap": 100.0, "sigma": 0.01, "is_last_bar": False, "session_open": 100.0, "session_vol": 0.01, "rel_volume": 1.0, "vol_rank": 0.5, "breadth": breadth},
        {"ts": 2800, "session": 1, "open": 100.0, "close": 102.0, "band_upper": 101.0, "band_lower": 99.0, "vwap": 100.5, "sigma": 0.01, "is_last_bar": False, "session_open": 100.0, "session_vol": 0.01, "rel_volume": 2.0, "vol_rank": 0.9, "breadth": breadth},
        {"ts": 4600, "session": 1, "open": 102.0, "close": 102.0, "band_upper": 101.0, "band_lower": 99.0, "vwap": 101.0, "sigma": 0.01, "is_last_bar": False, "session_open": 100.0, "session_vol": 0.01, "rel_volume": 2.0, "vol_rank": 0.9, "breadth": breadth},
        {"ts": 6400, "session": 1, "open": 102.0, "close": 102.0, "band_upper": 101.0, "band_lower": 99.0, "vwap": 101.0, "sigma": 0.01, "is_last_bar": True, "session_open": 100.0, "session_vol": 0.01, "rel_volume": 2.0, "vol_rank": 0.9, "breadth": breadth},
    ]
    frame = pd.DataFrame(rows)
    frame.attrs.update({"partial_sessions": 0, "partial_bars_dropped": 0, "vwap_source": "30m typical price"})
    return frame


def test_breadth_gate_blocks_a_breakout_when_the_universe_disagrees() -> None:
    params = strat.Params()
    gates = em.Gates()
    blocked = em.run_backtest("SPY", _gate_frame(breadth=0.33), params, gates)
    assert blocked["trades"] == []
    assert blocked["signals"] == []

    allowed = em.run_backtest("SPY", _gate_frame(breadth=1.0), params, gates)
    assert len(allowed["trades"]) == 1
    assert allowed["signals"][0]["action"] == "enter_long"
    assert allowed["signals"][0]["bar_ts"] == 2800


def test_gates_are_deterministic_and_serializable() -> None:
    gates = em.Gates.from_dict({"min_rel_volume": 1.2, "unknown": 1})
    assert gates.min_rel_volume == 1.2
    assert gates.to_dict()["min_vol_rank"] == 0.60
    assert np.isclose(em.Gates().long_breadth, 0.66)
