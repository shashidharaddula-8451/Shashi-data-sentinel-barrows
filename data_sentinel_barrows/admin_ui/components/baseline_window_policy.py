from __future__ import annotations

from datetime import date, timedelta

# The baseline is always the whole previous calendar month, relative to the date a table is onboarded
# or the shared baseline job runs. Nobody chooses the dates.
#   onboard on 2 Dec  -> 1 Nov to 30 Nov (30 days)
#   run on 3 Mar      -> 1 Feb to 28 Feb (28 days; 29 in a leap year)
#   run on 1 Jan      -> 1 Dec to 31 Dec (31 days)
# The same rule is in agent1/pipeline/01_baseline_computation (previous_month_window); a test keeps
# the two identical.
# The shared baseline job runs on the 1st of each month, so the baseline moves on with the calendar.


def _as_int_or_default(raw, default: int) -> int:
    try:
        return int(raw)
    except Exception:
        return default


def normalize_lag_days(lag_days) -> int:
    return max(1, _as_int_or_default(lag_days, 1))


def previous_month_window(as_of_date: date):
    """(first day, last day) of the calendar month before `as_of_date`."""
    end_dt = as_of_date.replace(day=1) - timedelta(days=1)
    return end_dt.replace(day=1), end_dt


def days_in_window(start_dt: date, end_dt: date) -> int:
    return (end_dt - start_dt).days + 1


def next_refresh_date(today: date) -> date:
    """The next 1st of a month after `today` (when the shared baseline job moves the baseline on)."""
    return (today.replace(day=1) + timedelta(days=32)).replace(day=1)


def first_validation_business_date(today: date, validation_delay_days):
    lag = normalize_lag_days(validation_delay_days)
    return today - timedelta(days=lag)
