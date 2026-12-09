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


def _key_for(columns, recommended, monkeypatch, key):
    meta = advisor.Metadata(columns, size=1000)
    candidates = advisor.candidates_for(meta)
    monkeypatch.setattr(onboarding, "_resolve_key_advice", lambda **kwargs: {"recommended_key": list(key)})
    return onboarding._background_key_advice(
        "c.s.t", meta, candidates, {"recommended_column": recommended}
    )["recommended_key"]


def test_scd2_key_keeps_start_at_when_another_date_column_is_recommended(monkeypatch):
    columns = {"id": "BIGINT", "__START_AT": "TIMESTAMP", "__END_AT": "TIMESTAMP", "date": "STRING"}
    assert _key_for(columns, "date", monkeypatch, ["id", "__START_AT"]) == ["id", "__START_AT"]


def test_non_scd2_key_still_follows_the_recommended_date_column(monkeypatch):
    columns = {"id": "BIGINT", "created": "TIMESTAMP", "load_date": "DATE"}
    assert _key_for(columns, "load_date", monkeypatch, ["id", "created"]) == ["id", "load_date"]
