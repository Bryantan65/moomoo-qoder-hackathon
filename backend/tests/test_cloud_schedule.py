from __future__ import annotations

from datetime import date, datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

from app import cloud_schedule as cs

NY = ZoneInfo("America/New_York")


def test_grid_skips_holidays_and_weekends():
    days = {run["date_et"] for run in cs.run_grid()}
    assert days == {
        "2026-11-18",
        "2026-11-19",
        "2026-11-20",
        "2026-11-23",
        "2026-11-24",
        "2026-11-25",
        "2026-11-27",
    }
    assert "2026-11-26" not in days  # Thanksgiving
    assert "2026-11-21" not in days and "2026-11-22" not in days


def test_grid_is_30m_aligned_and_inside_rth():
    runs = cs.run_grid()
    assert len(runs) == 6 * 13 + 7
    for run in runs:
        run_at = datetime.fromisoformat(run["run_at_et"])
        close = datetime.fromisoformat(run["bar_close_et"])
        assert (run_at.minute, run_at.second) in {(1, 0), (31, 0)}
        assert (close.minute, close.second) in {(0, 0), (30, 0)}
        session = cs.cal.session_for(datetime.combine(close.date(), dtime(12, 0), tzinfo=NY))
        assert session.rth_open < close <= session.rth_close
        assert run_at == close.replace(minute=close.minute) + cs.RUN_OFFSET


def test_early_close_day_stops_at_1301():
    runs = [r for r in cs.run_grid() if r["date_et"] == "2026-11-27"]
    assert len(runs) == 7
    assert runs[0]["run_at_et"] == "2026-11-27T10:01:00-05:00"
    assert runs[-1]["run_at_et"] == "2026-11-27T13:01:00-05:00"


def test_plans_split_around_thanksgiving_only():
    plans = cs.prepared_plans()
    assert len(plans) == 2
    first, second = plans
    assert first["covers"] == "2026-11-18..2026-11-25"
    assert [s["expression"] for s in first["schedules"]] == ["1,31 10-15 * * 1-5", "1 16 * * 1-5"]
    assert first["schedules"][0]["stop_at"].startswith("2026-11-25T15:32")
    assert first["schedules"][1]["start_at"].startswith("2026-11-18T16:01")
    assert first["schedules"][1]["stop_at"].startswith("2026-11-25T16:02")
    assert second["covers"] == "2026-11-27..2026-11-27"
    assert [s["expression"] for s in second["schedules"]] == ["1,31 10-12 * * 1-5", "1 13 * * 1-5"]
    assert second["schedules"][0]["stop_at"].startswith("2026-11-27T12:32")
    assert second["schedules"][1]["start_at"].startswith("2026-11-27T13:01")
    assert second["schedules"][1]["stop_at"].startswith("2026-11-27T13:02")
    for plan in plans:
        assert plan["execution"] == {"max_concurrent_runs": 1, "max_attempts": 1, "timeout_ms": 600000}


def _cron_fires(expression: str, start_at: str, stop_at: str) -> list[datetime]:
    """Every minute the expression matches inside its start/stop window.

    Supports the exact restricted form the plans use (``m[,m] h[-h] * * 1-5``),
    so the test proves the schedule fires on the 30-minute grid and nowhere else.
    """
    minute_field, hour_field, _, _, dow_field = expression.split()
    minutes = {int(m) for m in minute_field.split(",")}
    hours = [int(h) for h in hour_field.split("-")]
    lo_hour, hi_hour = min(hours), max(hours)
    dow = [int(d) for d in dow_field.split("-")]
    weekdays = set(range(min(dow), max(dow) + 1))
    start = datetime.fromisoformat(start_at)
    stop = datetime.fromisoformat(stop_at)
    fires: list[datetime] = []
    cursor = start
    while cursor <= stop:
        if cursor.minute in minutes and lo_hour <= cursor.hour <= hi_hour and (cursor.weekday() + 1) in weekdays:
            fires.append(cursor)
        cursor += timedelta(minutes=1)
    return fires


def test_each_plan_fires_exactly_the_grid_inside_its_window():
    grid = {r["run_at_et"] for r in cs.run_grid()}
    fired: set[str] = set()
    for plan in cs.prepared_plans():
        start, end = plan["covers"].split("..")
        expected = {
            r["run_at_et"]
            for r in cs.run_grid(date.fromisoformat(start), date.fromisoformat(end))
        }
        actual = {
            fire.isoformat()
            for schedule in plan["schedules"]
            for fire in _cron_fires(schedule["expression"], schedule["start_at"], schedule["stop_at"])
        }
        assert actual == expected
        fired |= actual
    assert fired == grid


def test_no_fire_lands_where_no_bar_closed():
    for plan in cs.prepared_plans():
        for schedule in plan["schedules"]:
            for fire in _cron_fires(schedule["expression"], schedule["start_at"], schedule["stop_at"]):
                session = cs.cal.session_for(fire)
                assert session.trading_day
                assert session.rth_open < fire <= session.rth_close + cs.RUN_OFFSET


def test_no_plan_covers_a_holiday():
    for plan in cs.prepared_plans():
        start, end = plan["covers"].split("..")
        for run in cs.run_grid(date.fromisoformat(start), date.fromisoformat(end)):
            assert run["date_et"] != "2026-11-26"
