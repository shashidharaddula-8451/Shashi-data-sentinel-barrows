from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

# The baseline is always the whole previous calendar month, relative to the date a table is onboarded
# or the shared baseline job runs. Nobody chooses the dates.
#   onboard on 2 Dec  -> 1 Nov to 30 Nov (30 days)
#   run on 3 Mar      -> 1 Feb to 28 Feb (28 days; 29 in a leap year)
#   run on 1 Jan      -> 1 Dec to 31 Dec (31 days)
# The same rule is in agent1/pipeline/01_baseline_computation (previous_month_window); a test keeps
# the two identical.
# The shared baseline job runs on the 1st of each month, so the baseline moves on with the calendar.

# Times the shared jobs run (UTC). They must equal JOB_CRONS in db/connection.py; a test checks that.
BASELINE_RUN_TIME_UTC = time(6, 0)
VALIDATION_RUN_TIME_UTC = time(6, 30)

# Days of data the baseline window needs for statistical baselines to be VALID. Must equal
# MIN_BASELINE_DAYS in agent1/pipeline/01_baseline_computation; a test checks that.
MIN_BASELINE_DAYS = 15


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


def _utc(now_utc: datetime) -> datetime:
    return now_utc.replace(tzinfo=timezone.utc) if now_utc.tzinfo is None else now_utc.astimezone(timezone.utc)


def next_validation_run(now_utc: datetime) -> datetime:
    """Next start of the daily validation job: today 06:30 UTC if that is still ahead, else tomorrow."""
    now = _utc(now_utc)
    today_run = datetime.combine(now.date(), VALIDATION_RUN_TIME_UTC, tzinfo=timezone.utc)
    return today_run if now < today_run else today_run + timedelta(days=1)


def first_validated_day_new_table(now_utc: datetime, validation_lag_days) -> date:
    """
    The first business day a table saved at `now_utc` is validated. A table with no validated days starts at
    (date of its first validation run) - lag, as plan_table_days in 02_validation_agent does.
    """
    return next_validation_run(now_utc).date() - timedelta(days=normalize_lag_days(validation_lag_days))


def next_day_for_existing_table(last_validated_day: date) -> date:
    """A table with validation history continues with the day after its last validated day."""
    return last_validated_day + timedelta(days=1)
