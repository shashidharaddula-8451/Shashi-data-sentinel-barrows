from datetime import date, datetime, time, timezone

from components.baseline_window_policy import (
    BASELINE_RUN_TIME_UTC,
    VALIDATION_RUN_TIME_UTC,
    days_in_window,
    first_validated_day_new_table,
    next_day_for_existing_table,
    next_refresh_date,
    next_validation_run,
    previous_month_window,
)


def _utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


def _assert_window(as_of, expected_start, expected_end):
    start_dt, end_dt = previous_month_window(as_of)
    assert (str(start_dt), str(end_dt)) == (expected_start, expected_end)


def test_onboarding_on_2_dec_uses_all_of_november():
    _assert_window(date(2026, 12, 2), "2026-11-01", "2026-11-30")
    assert days_in_window(*previous_month_window(date(2026, 12, 2))) == 30


def test_any_day_of_a_month_gives_the_same_baseline():
    for day in (1, 2, 15, 30, 31):
        _assert_window(date(2026, 12, day), "2026-11-01", "2026-11-30")


def test_month_length_follows_the_calendar():
    _assert_window(date(2026, 3, 3), "2026-02-01", "2026-02-28")      # February, 28 days
    _assert_window(date(2028, 3, 1), "2028-02-01", "2028-02-29")      # leap year, 29 days
    _assert_window(date(2026, 11, 20), "2026-10-01", "2026-10-31")    # 31 days
    assert days_in_window(*previous_month_window(date(2026, 3, 3))) == 28
    assert days_in_window(*previous_month_window(date(2028, 3, 1))) == 29
    assert days_in_window(*previous_month_window(date(2026, 11, 20))) == 31


def test_january_uses_december_of_the_year_before():
    _assert_window(date(2026, 1, 1), "2025-12-01", "2025-12-31")


def test_the_baseline_is_refreshed_on_the_1st_of_the_next_month():
    assert next_refresh_date(date(2026, 12, 2)) == date(2027, 1, 1)
    assert next_refresh_date(date(2026, 12, 31)) == date(2027, 1, 1)
    assert next_refresh_date(date(2026, 1, 1)) == date(2026, 2, 1)


def test_the_next_validation_run_is_06_30_utc_today_or_tomorrow():
    assert next_validation_run(_utc(2026, 12, 4, 5, 0)) == _utc(2026, 12, 4, 6, 30)
    assert next_validation_run(_utc(2026, 12, 4, 6, 29)) == _utc(2026, 12, 4, 6, 30)
    assert next_validation_run(_utc(2026, 12, 4, 6, 30)) == _utc(2026, 12, 5, 6, 30)     # already started
    assert next_validation_run(_utc(2026, 12, 4, 17, 30)) == _utc(2026, 12, 5, 6, 30)
    assert next_validation_run(_utc(2026, 12, 31, 23, 0)) == _utc(2027, 1, 1, 6, 30)
    assert next_validation_run(datetime(2026, 12, 4, 5, 0)) == _utc(2026, 12, 4, 6, 30)  # naive time counts as UTC


def test_first_checked_day_of_a_new_table_depends_on_when_it_is_saved():
    # saved before the 06:30 run: that run checks yesterday
    assert first_validated_day_new_table(_utc(2026, 12, 4, 5, 0), 1) == date(2026, 12, 3)
    # saved after it: the next run is tomorrow, so the first checked day is today
    assert first_validated_day_new_table(_utc(2026, 12, 4, 17, 30), 1) == date(2026, 12, 4)
    assert first_validated_day_new_table(_utc(2026, 12, 31, 23, 0), 1) == date(2026, 12, 31)
    # a longer validation delay moves it back
    assert first_validated_day_new_table(_utc(2026, 12, 4, 5, 0), 2) == date(2026, 12, 2)
    assert first_validated_day_new_table(_utc(2026, 12, 4, 17, 30), 2) == date(2026, 12, 3)
    assert first_validated_day_new_table(_utc(2026, 12, 4, 5, 0), 0) == date(2026, 12, 3)   # never below 1 day


def test_a_table_with_history_continues_the_day_after_its_last_validated_day():
    assert next_day_for_existing_table(date(2026, 12, 3)) == date(2026, 12, 4)
    assert next_day_for_existing_table(date(2026, 12, 31)) == date(2027, 1, 1)


def test_job_times_are_6_00_and_6_30():
    assert BASELINE_RUN_TIME_UTC == time(6, 0) and VALIDATION_RUN_TIME_UTC == time(6, 30)
