"""Prepared cloud run grid for the Market Intelligence Agent.

Planning only: this module computes which 30-minute runs a schedule would fire and
how to express them as forward-schedule cron segments. It creates nothing, calls no
API and is not wired to any scheduler. Runs are one minute after each RTH bar close,
inside the regular session only; holidays and 1:00 p.m. early closes come from
``market_calendar``.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from . import market_calendar as cal

BAR_INTERVAL = timedelta(minutes=30)
RUN_OFFSET = timedelta(minutes=1)
COMPETITION_START = date(2026, 11, 18)
COMPETITION_END = date(2026, 11, 27)


def run_grid(start: date = COMPETITION_START, end: date = COMPETITION_END) -> list[dict]:
    runs: list[dict] = []
    day = start
    while day <= end:
        session = cal.session_for(datetime.combine(day, time(12, 0), tzinfo=cal.NY))
        if session.trading_day and session.calendar_known:
            bar_close = session.rth_open + BAR_INTERVAL
            while bar_close <= session.rth_close:
                runs.append(
                    {
                        "date_et": day.isoformat(),
                        "bar_close_et": bar_close.isoformat(),
                        "run_at_et": (bar_close + RUN_OFFSET).isoformat(),
                    }
                )
                bar_close += BAR_INTERVAL
        day += timedelta(days=1)
    return runs


def _segment(start: date, end: date) -> dict:
    """Two cron lines per segment so no fire lands where no bar closed.

    A single ``1,31 h1-h2`` line would also fire at :31 of the closing hour
    (16:31, or 13:31 on an early close), after the last regular bar. The body
    line covers :01/:31 up to the second-to-last hour; the closing-hour line
    fires only at :01 for the final bar. Windows are closed right after the
    last intended fire of each line.
    """
    session = cal.session_for(datetime.combine(end, time(12, 0), tzinfo=cal.NY))
    closing_hour = session.rth_close.hour
    final_run = session.rth_close + RUN_OFFSET
    final_first = datetime.combine(start, session.rth_close.time(), tzinfo=cal.NY) + RUN_OFFSET
    body_stop = datetime.combine(end, time(closing_hour - 1, 31), tzinfo=cal.NY) + timedelta(minutes=1)
    schedules = [
        {
            "expression": f"1,31 10-{closing_hour - 1} * * 1-5",
            "start_at": datetime.combine(start, time(10, 1), tzinfo=cal.NY).isoformat(),
            "stop_at": body_stop.isoformat(),
        },
        {
            "expression": f"1 {closing_hour} * * 1-5",
            "start_at": final_first.isoformat(),
            "stop_at": (final_run + timedelta(minutes=1)).isoformat(),
        },
    ]
    return {
        "name": f"mia-30m-rth-{start:%Y-%m-%d}to{end:%m-%d}",
        "schedules": schedules,
        "execution": {"max_concurrent_runs": 1, "max_attempts": 1, "timeout_ms": 600000},
        "covers": f"{start.isoformat()}..{end.isoformat()}",
    }


def _weekday_between(a: date, b: date) -> bool:
    day = a + timedelta(days=1)
    while day < b:
        if day.weekday() < 5:
            return True
        day += timedelta(days=1)
    return False


def prepared_plans(start: date = COMPETITION_START, end: date = COMPETITION_END) -> list[dict]:
    """Split the trading days into the fewest cron segments holidays allow.

    A weekday between two trading days (a holiday) would be hit by the cron, so it
    starts a new segment; weekend gaps do not because the expression is weekdays-only.
    """
    days = sorted({date.fromisoformat(run["date_et"]) for run in run_grid(start, end)})
    if not days:
        return []
    segments: list[tuple[date, date]] = []
    first = previous = days[0]
    for day in days[1:]:
        if _weekday_between(previous, day):
            segments.append((first, previous))
            first = day
        previous = day
    segments.append((first, previous))
    return [_segment(a, b) for a, b in segments]
