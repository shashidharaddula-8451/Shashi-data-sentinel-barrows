from datetime import date
from pathlib import Path
import sys

import dash
import dash_bootstrap_components as dbc

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

dash.Dash(
    __name__, use_pages=True, pages_folder="", suppress_callback_exceptions=True,
    external_stylesheets=[dbc.themes.BOOTSTRAP],
)

import pages.onboarding as onboarding  # noqa: E402
from components import date_column_advisor as advisor  # noqa: E402


def _stats(days, rows):
    return {
        "days_with_rows": days, "rows_per_day": rows, "null_pct": 0.0, "future_pct": 0.0,
        "distinct_days_all": days, "weekday_pct": 20.0, "weekday": 2, "monthday_pct": 5.0, "monthday": 1,
    }


def _text(node):
    if isinstance(node, str):
        return node
    children = getattr(node, "children", None)
    if children is None:
        return ""
    if not isinstance(children, (list, tuple)):
        children = [children]
    return "\n".join(t for t in (_text(c) for c in children) if t)


def _advice():
    meta = advisor.Metadata({"__START_AT": "STRING", "__END_AT": "STRING", "updated": "STRING", "created": "STRING"})
    candidates = advisor.candidates_for(meta)
    plan = advisor.read_plan("c.s.t", meta, candidates, date(2026, 12, 3))
    advice = advisor.make_advice(
        candidates, {"__START_AT": _stats(24, 2), "updated": _stats(24, 2), "created": _stats(19, 1)}, meta, plan
    )
    advice["pending"] = False
    return advice


def test_each_tied_column_is_described_on_its_own():
    start, _ = onboarding.render_date_col_note("__START_AT", _advice())
    text = _text(start)
    assert "Recommended: __START_AT" in text and "updated" not in text and "created" not in text
    assert "counted" not in text

    updated, _ = onboarding.render_date_col_note("updated", _advice())
    text = _text(updated)
    assert "Recommended: updated" in text and "updated: rows on 24 of 60 days" in text
    assert "Why:" not in text
    assert "__START_AT" not in text and "created" not in text
    assert "counted" not in text
    assert "Acceptable" not in text


def test_selecting_a_clearly_lower_column_still_explains_why():
    note, _ = onboarding.render_date_col_note("created", _advice())
    text = _text(note)
    assert text.startswith("Acceptable: created")
    assert "(24 vs 19)" in text
