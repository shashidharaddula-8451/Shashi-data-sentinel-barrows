from datetime import date
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common.job_planning import SKIPPED_RUN_INSERT_SQL, build_skipped_run_row, plan_dates_for_table


def test_plan_dates_for_table_target_date_only():
    planned, skipped = plan_dates_for_table(
        today_local=date(2026, 12, 2),
        validation_lag_days=1,
        existing_dates=[],
        skip_validated=True,
    )
    assert [d.isoformat() for d in planned] == ["2026-12-01"]
    assert skipped == []


def test_plan_dates_for_table_scheduled_target_skips_already_validated():
    planned, skipped = plan_dates_for_table(
        today_local=date(2026, 12, 2),
        validation_lag_days=1,
        existing_dates=[date(2026, 12, 1)],
        skip_validated=True,
    )
    assert planned == []
    assert skipped == [{"date": "2026-12-01", "reason": "already validated"}]


def test_plan_dates_for_table_manual_range_allows_dates_before_onboarding():
    planned, skipped = plan_dates_for_table(
        today_local=date(2026, 12, 2),
        validation_lag_days=1,
        existing_dates=[],
        start_date="2026-10-01",
        end_date="2026-10-05",
        skip_validated=True,
    )
    assert [d.isoformat() for d in planned] == [
        "2026-10-01", "2026-10-02", "2026-10-03", "2026-10-04", "2026-10-05"
    ]
    assert skipped == []


def test_plan_dates_for_table_all_already_validated_collects_skipped_reasons():
    planned, skipped = plan_dates_for_table(
        today_local=date(2026, 12, 1),
        validation_lag_days=1,
        existing_dates=[date(2026, 11, 30)],
        skip_validated=True,
    )
    assert planned == []
    assert skipped == [
        {"date": "2026-11-30", "reason": "already validated"},
    ]


def test_plan_dates_for_table_business_date_override():
    planned, skipped = plan_dates_for_table(
        today_local=date(2026, 12, 2),
        validation_lag_days=1,
        existing_dates=[date(2026, 11, 15)],
        business_date="2026-11-15",
        skip_validated=True,
    )
    assert [d.isoformat() for d in planned] == ["2026-11-15"]
    assert skipped == []


def test_plan_dates_for_table_manual_range_over_62_days_raises():
    try:
        plan_dates_for_table(
            today_local=date(2026, 12, 2),
            validation_lag_days=1,
            existing_dates=[],
            start_date="2026-10-01",
            end_date="2026-12-02",
            skip_validated=False,
        )
    except ValueError as exc:
        assert "cannot exceed 62 days" in str(exc)
    else:
        raise AssertionError("Expected ValueError for >62-day range")


def test_build_skipped_run_row_formats_reason_and_business_date():
    row = build_skipped_run_row(
        [{"date": "2026-12-01", "reason": "already validated"}],
        business_date="",
        today_local=date(2026, 12, 2),
    )
    assert row["business_date"] == "2026-12-01"
    assert row["status_reason"] == "Skipped: 2026-12-01 already validated"


def test_skipped_run_insert_sql_uses_select_not_values():
    assert "VALUES" not in SKIPPED_RUN_INSERT_SQL.upper()


def test_skipped_run_insert_sql_contains_status_reason_column():
    sql_upper = SKIPPED_RUN_INSERT_SQL.upper()
    assert "STATUS_REASON" in sql_upper
    assert ":TRIGGERED_BY" in sql_upper
