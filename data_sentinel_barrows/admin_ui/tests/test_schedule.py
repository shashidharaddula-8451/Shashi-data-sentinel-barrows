from datetime import date, datetime
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common import schedule


def test_normalize_defaults():
    cfg = schedule.normalize({})
    assert cfg["schedule_enabled"] is True
    assert cfg["schedule_frequency"] == "DAILY"
    assert cfg["schedule_days"] == []
    assert cfg["schedule_time"] == "02:00"
    assert cfg["schedule_timezone"] == "America/New_York"
    assert cfg["schedule_notify_on"] == "FAILURES_ONLY"
    assert cfg["validation_lag_days"] == 1


def test_normalize_overrides_user_schedule_inputs_with_fixed_schedule():
    cfg = schedule.normalize(
        {
            "schedule_enabled": False,
            "schedule_frequency": "WEEKLY",
            "schedule_days": ["MONDAY"],
            "schedule_time": "10:00",
            "schedule_timezone": "UTC",
            "schedule_notify_on": "ALL",
            "validation_lag_days": 3,
        }
    )
    assert cfg["schedule_enabled"] is True
    assert cfg["schedule_frequency"] == "DAILY"
    assert cfg["schedule_days"] == []
    assert cfg["schedule_time"] == "02:00"
    assert cfg["schedule_timezone"] == "America/New_York"
    assert cfg["schedule_notify_on"] == "FAILURES_ONLY"
    assert cfg["validation_lag_days"] == 3


def test_is_due_daily_new_york_false_before_time_true_after():
    cfg = {
        "schedule_enabled": True,
        "schedule_frequency": "DAILY",
        "schedule_time": "12:00",
        "schedule_timezone": "Asia/Kolkata",
    }
    # The fixed schedule (02:00 America/New_York) overrides the inputs above.
    assert schedule.is_due(
        datetime(2026, 11, 30, 1, 30, tzinfo=ZoneInfo("America/New_York")),
        cfg,
    ) is False
    assert schedule.is_due(
        datetime(2026, 11, 30, 2, 5, tzinfo=ZoneInfo("America/New_York")),
        cfg,
    ) is True


def test_next_runs_are_fixed_to_2am_new_york_time():
    cfg = {"schedule_time": "14:30", "schedule_frequency": "WEEKLY", "schedule_timezone": "UTC"}
    now_ist = datetime(2026, 11, 30, 12, 5, tzinfo=ZoneInfo("Asia/Kolkata"))
    runs = schedule.next_runs(now_ist, cfg, count=3)
    assert len(runs) == 3
    assert all((run.hour, run.minute) == (2, 0) for run in runs)
    assert all(str(run.tzinfo) == "America/New_York" for run in runs)


def test_dates_to_validate_target_only_and_override():
    cfg = {"validation_lag_days": 1}
    out = schedule.dates_to_validate(today_ist=date(2026, 11, 30), config=cfg)
    assert [d.isoformat() for d in out] == ["2026-11-29"]

    override = schedule.dates_to_validate(
        today_ist=date(2026, 11, 30),
        config=cfg,
        validation_date_override="2026-11-10",
    )
    assert [d.isoformat() for d in override] == ["2026-11-10"]


def test_describe_paused():
    text = schedule.describe({"schedule_enabled": False})
    assert text == "Runs every day at 2:00 AM New York time"


def test_describe_campaign_and_placement_default_sentence():
    text_campaign = schedule.describe(
        {
            "schedule_enabled": True,
            "schedule_frequency": "DAILY",
            "schedule_time": "12:00",
            "schedule_timezone": "Asia/Kolkata",
        }
    )
    text_placement = schedule.describe(
        {
            "schedule_enabled": True,
            "schedule_frequency": "DAILY",
            "schedule_time": "12:00",
            "schedule_timezone": "Asia/Kolkata",
        }
    )
    assert text_campaign == "Runs every day at 2:00 AM New York time"
    assert text_placement == "Runs every day at 2:00 AM New York time"


def test_normalize_time_handles_twelve_hour_and_minutes():
    assert schedule.normalize({"schedule_time": "12:05 AM"})["schedule_time"] == "02:00"
    assert schedule.normalize({"schedule_time": "12:15 PM"})["schedule_time"] == "02:00"
    assert schedule.normalize({"schedule_time": "7:15 PM"})["schedule_time"] == "02:00"
