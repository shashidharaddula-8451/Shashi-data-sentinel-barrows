from datetime import date
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from admin_ui.utils.baseline_anchor import anchor_for as ui_anchor_for
from admin_ui.utils.baseline_anchor import window_for as ui_window_for
from agent1.lib.baseline_engine import anchor_for as engine_anchor_for
from agent1.lib.baseline_engine import window_for as engine_window_for


def test_anchor_2026_11_13_window():
    anchor = ui_anchor_for(date(2026, 11, 13))
    assert anchor == date(2026, 11, 1)
    start, end = ui_window_for(anchor)
    assert start == date(2026, 10, 1)
    assert end == date(2026, 10, 31)


def test_anchor_2026_11_15_window():
    anchor = ui_anchor_for(date(2026, 11, 15))
    assert anchor == date(2026, 11, 15)
    start, end = ui_window_for(anchor)
    assert start == date(2026, 10, 15)
    assert end == date(2026, 11, 14)


def test_anchor_2026_11_17():
    assert ui_anchor_for(date(2026, 11, 17)) == date(2026, 11, 15)


def test_anchor_2026_12_01_window():
    anchor = ui_anchor_for(date(2026, 12, 1))
    assert anchor == date(2026, 12, 1)
    start, end = ui_window_for(anchor)
    assert start == date(2026, 11, 1)
    assert end == date(2026, 11, 30)


def test_anchor_2027_01_14_window():
    anchor = ui_anchor_for(date(2027, 1, 14))
    assert anchor == date(2027, 1, 1)
    start, end = ui_window_for(anchor)
    assert start == date(2026, 12, 1)
    assert end == date(2026, 12, 31)


def test_anchor_2028_03_01_leap_window():
    start, end = ui_window_for(date(2028, 3, 1))
    assert start == date(2028, 2, 1)
    assert end == date(2028, 2, 29)


def test_anchor_2027_03_15_window():
    start, end = ui_window_for(date(2027, 3, 15))
    assert start == date(2027, 2, 15)
    assert end == date(2027, 3, 14)


def test_ui_and_engine_anchor_window_are_identical():
    days = [
        date(2026, 11, 13),
        date(2026, 11, 15),
        date(2026, 11, 17),
        date(2026, 12, 1),
        date(2027, 1, 14),
        date(2028, 3, 1),
        date(2027, 3, 15),
    ]
    for d in days:
        assert ui_anchor_for(d) == engine_anchor_for(d)
        assert ui_window_for(ui_anchor_for(d)) == engine_window_for(engine_anchor_for(d))
