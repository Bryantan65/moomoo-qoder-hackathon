#!/usr/bin/env python3
"""ExecCondition gate for trading-desk-signal.service.

Exit 0 only when a regular-session 30-minute bar closed within the last 10 minutes on a
known NYSE trading day. Exit 1 (systemd: skip, not failure) otherwise. Read-only; it only
consults app.market_calendar, the same calendar the backend uses.
"""
import sys
from datetime import datetime, timedelta

sys.path.insert(0, "/opt/trading-desk/app/backend")
from app import market_calendar as cal  # noqa: E402

now = datetime.now(cal.NY)
bar_close = now.replace(minute=30 if now.minute >= 30 else 0, second=0, microsecond=0)
s = cal.session_for(bar_close)

reasons = []
if not s.calendar_known:
    reasons.append(f"calendar year {s.date.year} unknown (fail closed)")
if not s.trading_day:
    reasons.append(f"not a trading day ({s.holiday or s.phase})")
if not (s.rth_open < bar_close <= s.rth_close):
    reasons.append(f"bar close {bar_close:%H:%M} ET outside RTH {s.rth_open:%H:%M}-{s.rth_close:%H:%M}")
if now - bar_close > timedelta(minutes=10):
    reasons.append("trigger more than 10 min after bar close")

if reasons:
    print("skip: " + "; ".join(reasons))
    sys.exit(1)
print(f"run: bar closed {bar_close.isoformat()} (early_close={s.early_close})")
sys.exit(0)
