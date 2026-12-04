from datetime import date

from components.baseline_window_policy import (
    days_in_window,
    first_validation_business_date,
    next_refresh_date,
    previous_month_window,
)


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


def test_first_validation_date_follows_the_validation_delay():
    assert first_validation_business_date(date(2026, 12, 2), 1) == date(2026, 12, 1)
    assert first_validation_business_date(date(2026, 12, 2), 3) == date(2026, 11, 29)
    assert first_validation_business_date(date(2026, 12, 2), 0) == date(2026, 12, 1)    # never below 1 day
