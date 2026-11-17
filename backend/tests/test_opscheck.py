from __future__ import annotations

import importlib.util
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load_opscheck():
    spec = importlib.util.spec_from_file_location("opscheck", ROOT / "deploy" / "scripts" / "opscheck.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(health: dict, now: datetime) -> tuple[bool, dict]:
    ops = _load_opscheck()
    ops.checks.clear()
    rth = ops.check_market_data(health, now)
    return rth, ops.checks[-1]


def test_market_data_check_uses_the_closed_30m_bar_not_the_daily_one():
    now = datetime(2026, 11, 17, 17, 0, tzinfo=timezone.utc)  # 12:00 ET
    health = {
        "session": {"is_rth": True},
        "latest_bar": "2026-11-17T21:00:00+00:00",  # today's daily bar, future-stamped
        "latest_closed_30m": "2026-11-17T16:30:00+00:00",  # 11:30 ET bar closes at 12:00 ET
    }
    rth, check = _run(health, now)
    assert rth is True
    assert check["ok"] is True
    assert "latest_closed_30m=2026-11-17T16:30:00+00:00" in check["detail"]


def test_market_data_check_fails_when_the_30m_feed_stopped_even_if_latest_bar_is_future():
    now = datetime(2026, 11, 17, 17, 0, tzinfo=timezone.utc)
    health = {
        "session": {"is_rth": True},
        "latest_bar": "2026-11-17T21:00:00+00:00",
        "latest_closed_30m": "2026-11-17T14:00:00+00:00",  # 09:00 ET bar: feed stalled hours ago
    }
    _, check = _run(health, now)
    assert check["ok"] is False
    assert "latest_closed_30m=2026-11-17T14:00:00+00:00" in check["detail"]


def test_market_data_check_fails_when_the_backend_does_not_report_a_closed_30m_bar():
    now = datetime(2026, 11, 17, 17, 0, tzinfo=timezone.utc)
    health = {"session": {"is_rth": True}, "latest_bar": "2026-11-17T21:00:00+00:00"}
    _, check = _run(health, now)
    assert check["ok"] is False
    assert "latest_closed_30m" in check["detail"]
