from datetime import date
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from admin_ui.utils.baseline_window import get_baseline_window as ui_get_baseline_window
from agent1.lib.baseline_engine import get_baseline_window as engine_get_baseline_window


def test_initial_window_nov_1_uses_previous_month():
    start, end = ui_get_baseline_window("INITIAL", date(2026, 11, 1), date(2026, 11, 1))
    assert start == date(2026, 10, 1)
    assert end == date(2026, 10, 31)


def test_initial_window_nov_15_uses_previous_month_from_15th_anchor():
    start, end = ui_get_baseline_window("INITIAL", date(2026, 11, 15), date(2026, 11, 15))
    assert start == date(2026, 10, 15)
    assert end == date(2026, 11, 14)


def test_initial_window_nov_20_uses_15th_anchor_window():
    start, end = ui_get_baseline_window("INITIAL", date(2026, 11, 20), date(2026, 11, 20))
    assert start == date(2026, 10, 15)
    assert end == date(2026, 11, 14)


def test_monthly_window_dec_1_uses_november():
    start, end = ui_get_baseline_window("MONTHLY", date(2026, 12, 1), date(2026, 12, 1))
    assert start == date(2026, 11, 1)
    assert end == date(2026, 11, 30)


def test_monthly_window_jan_1_uses_previous_december():
    start, end = ui_get_baseline_window("MONTHLY", date(2027, 1, 1), date(2027, 1, 1))
    assert start == date(2026, 12, 1)
    assert end == date(2026, 12, 31)


def test_monthly_window_leap_year_february():
    start, end = ui_get_baseline_window("MONTHLY", date(2028, 3, 1), date(2028, 3, 1))
    assert start == date(2028, 2, 1)
    assert end == date(2028, 2, 29)


def test_ui_and_engine_get_baseline_window_are_identical():
    scenarios = [
        ("INITIAL", date(2026, 11, 1), date(2026, 11, 1)),
        ("INITIAL", date(2026, 11, 15), date(2026, 11, 15)),
        ("INITIAL", date(2026, 11, 20), date(2026, 11, 20)),
        ("MONTHLY", date(2026, 12, 1), date(2026, 12, 1)),
        ("MONTHLY", date(2027, 1, 1), date(2027, 1, 1)),
        ("MONTHLY", date(2028, 3, 1), date(2028, 3, 1)),
    ]
    for mode, registration_date, run_date in scenarios:
        assert ui_get_baseline_window(mode, registration_date, run_date) == engine_get_baseline_window(
            mode, registration_date, run_date
        )
