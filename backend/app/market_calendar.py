"""US equity session calendar for the competition paper account.

Sources (verified 2026-11-17):
  - NYSE "Holidays & Trading Hours": https://www.nyse.com/markets/hours-calendars
    2026 holidays and the 1:00 p.m. early closes on 2026-11-27 and 2026-12-24.
    Late trading sessions on early-close days end at 5:00 p.m. ET.
  - NYSE Arca Equities early trading session 4:00 a.m. - 9:30 a.m. ET and late
    session 4:00 p.m. - 8:00 p.m. ET (same page).

The competition paper account accepts orders 4:00 a.m. - 8:00 p.m. ET on trading
days. That window is the one enforced here; the exchange calendar decides which
days count as trading days and when the regular session ends.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")

PREMARKET_OPEN = dtime(4, 0)
RTH_OPEN = dtime(9, 30)
RTH_CLOSE = dtime(16, 0)
AFTER_HOURS_CLOSE = dtime(20, 0)

EARLY_CLOSE_RTH = dtime(13, 0)
EARLY_CLOSE_AFTER_HOURS = dtime(17, 0)
EOD_ENTRY_BUFFER = timedelta(minutes=5)

# NYSE full-day closures. 2026 is taken verbatim from the exchange page;
# 2025 and 2027 are included so historical/future sessions do not silently
# become trading days. Unknown years fail closed in session_for().
HOLIDAYS: dict[date, str] = {
    # 2025
    date(2025, 1, 1): "New Year's Day",
    date(2025, 1, 20): "Martin Luther King, Jr. Day",
    date(2025, 2, 17): "Washington's Birthday",
    date(2025, 4, 18): "Good Friday",
    date(2025, 5, 26): "Memorial Day",
    date(2025, 6, 19): "Juneteenth National Independence Day",
    date(2025, 7, 4): "Independence Day",
    date(2025, 9, 1): "Labor Day",
    date(2025, 11, 27): "Thanksgiving Day",
    date(2025, 12, 25): "Christmas Day",
    # 2026 (NYSE official calendar)
    date(2026, 1, 1): "New Year's Day",
    date(2026, 1, 19): "Martin Luther King, Jr. Day",
    date(2026, 2, 16): "Washington's Birthday",
    date(2026, 4, 3): "Good Friday",
    date(2026, 5, 25): "Memorial Day",
    date(2026, 6, 19): "Juneteenth National Independence Day",
    date(2026, 7, 3): "Independence Day (observed)",
    date(2026, 9, 7): "Labor Day",
    date(2026, 11, 26): "Thanksgiving Day",
    date(2026, 12, 25): "Christmas Day",
    # 2027
    date(2027, 1, 1): "New Year's Day",
    date(2027, 1, 18): "Martin Luther King, Jr. Day",
    date(2027, 2, 15): "Washington's Birthday",
    date(2027, 3, 26): "Good Friday",
    date(2027, 5, 31): "Memorial Day",
    date(2027, 6, 18): "Juneteenth National Independence Day (observed)",
    date(2027, 7, 5): "Independence Day (observed)",
    date(2027, 9, 6): "Labor Day",
    date(2027, 11, 25): "Thanksgiving Day",
    date(2027, 12, 24): "Christmas Day (observed)",
}

# Regular session closes at 1:00 p.m. ET; the late session closes at 5:00 p.m. ET.
EARLY_CLOSES: dict[date, str] = {
    date(2025, 7, 3): "Day before Independence Day",
    date(2025, 11, 28): "Day after Thanksgiving",
    date(2025, 12, 24): "Christmas Eve",
    date(2026, 11, 27): "Day after Thanksgiving",
    date(2026, 12, 24): "Christmas Eve",
    date(2027, 11, 26): "Day after Thanksgiving",
}

KNOWN_YEARS = {d.year for d in HOLIDAYS} | {d.year for d in EARLY_CLOSES}

PHASES = ("premarket", "open", "after_hours", "closed", "weekend", "holiday")
TRADING_PHASES = ("premarket", "open", "after_hours")


@dataclass(frozen=True)
class Session:
    date: date
    phase: str
    trading_day: bool
    holiday: str | None
    early_close: bool
    rth_open: datetime
    rth_close: datetime
    extended_open: datetime
    extended_close: datetime
    entry_cutoff: datetime
    calendar_known: bool

    @property
    def is_rth(self) -> bool:
        return self.phase == "open"

    @property
    def is_extended(self) -> bool:
        return self.phase in {"premarket", "after_hours"}

    @property
    def accepting_orders(self) -> bool:
        return self.phase in TRADING_PHASES

    def to_dict(self) -> dict:
        payload = asdict(self)
        for key in ("rth_open", "rth_close", "extended_open", "extended_close", "entry_cutoff"):
            payload[key] = payload[key].isoformat()
        payload["date"] = self.date.isoformat()
        payload["is_rth"] = self.is_rth
        payload["is_extended"] = self.is_extended
        payload["accepting_orders"] = self.accepting_orders
        return payload


def _at(day: date, clock: dtime) -> datetime:
    return datetime.combine(day, clock, tzinfo=NY)


def session_for(now: datetime | None = None) -> Session:
    now = now or datetime.now(NY)
    now = now.replace(tzinfo=NY) if now.tzinfo is None else now.astimezone(NY)
    day = now.date()
    holiday = HOLIDAYS.get(day)
    weekend = now.weekday() >= 5
    early = day in EARLY_CLOSES
    rth_close = _at(day, EARLY_CLOSE_RTH if early else RTH_CLOSE)
    extended_close = _at(day, EARLY_CLOSE_AFTER_HOURS if early else AFTER_HOURS_CLOSE)
    calendar_known = day.year in KNOWN_YEARS

    if weekend:
        phase = "weekend"
    elif holiday:
        phase = "holiday"
    elif now < _at(day, PREMARKET_OPEN) or now >= extended_close:
        phase = "closed"
    elif now < _at(day, RTH_OPEN):
        phase = "premarket"
    elif now < rth_close:
        phase = "open"
    else:
        phase = "after_hours"

    return Session(
        date=day,
        phase=phase,
        trading_day=not weekend and holiday is None,
        holiday=holiday,
        early_close=early,
        rth_open=_at(day, RTH_OPEN),
        rth_close=rth_close,
        extended_open=_at(day, PREMARKET_OPEN),
        extended_close=extended_close,
        entry_cutoff=rth_close - EOD_ENTRY_BUFFER,
        calendar_known=calendar_known,
    )


def phase_for(now: datetime | None = None) -> str:
    return session_for(now).phase


def order_type_allowed(phase: str, order_type: str) -> tuple[bool, str]:
    """Regular session accepts market and limit; extended sessions accept limit orders only.

    Liquidity outside regular hours is thin, so market orders are never allowed
    there even for exits. The moomoo paper ticket format's extended-hours field is
    unverified; the backend does not submit orders, so the restriction is enforced
    before a ticket could ever be dispatched.
    """
    if phase == "open":
        return order_type in {"market", "limit"}, f"{order_type} order in the regular session"
    if phase in {"premarket", "after_hours"}:
        if order_type == "limit":
            return True, f"limit order in the {phase.replace('_', '-')} session"
        return False, f"{order_type} orders are not allowed outside regular hours; use a limit order"
    return False, f"no orders accepted while the session is {phase}"


def strategy_allows_phase(strategy: str, phase: str) -> tuple[bool, str]:
    """Strategy A is a regular-hours strategy; its bands and stops assume RTH prices."""
    if str(strategy).upper() == "A":
        return phase == "open", "Strategy A trades the regular session only"
    return phase in TRADING_PHASES, f"strategy {strategy} may trade in the {phase} session"
