from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

try:
    from agent1.lib.baseline_engine import (
        ANCHOR_DAYS,
        SETTLE_LAG_DAYS,
        anchor_for,
        anchors_between,
        window_for,
    )
except Exception:
    ANCHOR_DAYS = (1, 15)
    SETTLE_LAG_DAYS: Dict[str, int] = {}

    def _as_date(value: Any) -> date:
        if isinstance(value, date):
            return value
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, str) and value.strip():
            return date.fromisoformat(value.strip()[:10])
        raise ValueError(f"Cannot coerce to date: {value!r}")

    def anchor_for(value: Any) -> date:
        d = _as_date(value)
        if d.day >= 15:
            return date(d.year, d.month, 15)
        return date(d.year, d.month, 1)

    def _subtract_one_month_same_day(d: date) -> date:
        if d.month == 1:
            return date(d.year - 1, 12, d.day)
        return date(d.year, d.month - 1, d.day)

    def window_for(anchor: Any, fqn: Optional[str] = None) -> Tuple[date, date]:
        anchor_dt = _as_date(anchor)
        start_dt = _subtract_one_month_same_day(anchor_dt)
        settle_lag = int(SETTLE_LAG_DAYS.get(str(fqn or ""), 0))
        end_dt = anchor_dt - timedelta(days=1 + settle_lag)
        return start_dt, end_dt

    def anchors_between(start: Any, end: Any) -> List[date]:
        start_dt = _as_date(start)
        end_dt = _as_date(end)
        if start_dt > end_dt:
            return []
        cursor = date(start_dt.year, start_dt.month, 1)
        anchors: List[date] = []
        while cursor <= end_dt:
            for day in ANCHOR_DAYS:
                a = date(cursor.year, cursor.month, day)
                if start_dt <= a <= end_dt:
                    anchors.append(a)
            if cursor.month == 12:
                cursor = date(cursor.year + 1, 1, 1)
            else:
                cursor = date(cursor.year, cursor.month + 1, 1)
        return anchors


def _coerce_date(value: Any) -> date:
    if isinstance(value, date):
        return value
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, str) and value.strip():
        return date.fromisoformat(value.strip()[:10])
    raise ValueError(f"Cannot coerce to date: {value!r}")


def next_anchor_after(value: Any) -> date:
    d = _coerce_date(value)
    if d.day < 15:
        return date(d.year, d.month, 15)
    if d.month == 12:
        return date(d.year + 1, 1, 1)
    return date(d.year, d.month + 1, 1)


def auto_takeover_date(registration_date: Any) -> date:
    return next_anchor_after(_coerce_date(registration_date))


def format_human_date(value: Any) -> str:
    return _coerce_date(value).strftime("%d %b %Y")


def validate_custom_baseline_window(
    window_start: Any,
    window_end: Any,
    run_date: Optional[Any] = None,
) -> Tuple[List[str], Optional[int]]:
    errors: List[str] = []
    start_dt = _coerce_date(window_start)
    end_dt = _coerce_date(window_end)
    run_dt = _coerce_date(run_date or date.today())

    if end_dt >= run_dt:
        errors.append("End date must be before today.")
    if start_dt > end_dt:
        errors.append("Start date must be on or before the end date.")

    days_selected: Optional[int] = None
    if start_dt <= end_dt:
        days_selected = (end_dt - start_dt).days + 1
        if days_selected < 14:
            errors.append(f"Pick at least 14 days (currently {days_selected}).")

    return errors, days_selected
