from __future__ import annotations

from datetime import date
from typing import Tuple

from .baseline_anchor import anchor_for, window_for

THRESHOLD_DAY = 15
WINDOW_MODE = "SEMI_MONTHLY_ANCHOR"


def get_baseline_window(mode: str, registration_date: date, run_date: date) -> Tuple[date, date]:
    mode_u = (mode or "").upper()
    if mode_u == "INITIAL":
        return window_for(anchor_for(registration_date))
    if mode_u == "MONTHLY":
        return window_for(anchor_for(run_date))
    raise ValueError(f"Unsupported mode: {mode_u}")
