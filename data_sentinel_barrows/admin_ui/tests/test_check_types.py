from pathlib import Path
import sys

import dash
import dash_bootstrap_components as dbc

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

dash.Dash(
    __name__,
    use_pages=True,
    pages_folder="",
    suppress_callback_exceptions=True,
    external_stylesheets=[dbc.themes.BOOTSTRAP],
)

from common.check_catalog import IMPLEMENTED_COLUMN_CHECKS
from pages.onboarding import get_available_checks_for_dtype, get_default_checks_for_dtype


def test_system_like_string_columns_follow_normal_rules():
    assert get_available_checks_for_dtype("STRING", "__START_AT") == []
    assert get_default_checks_for_dtype("STRING", "__START_AT") == []
    assert get_available_checks_for_dtype("STRING", "__END_AT") == []


def test_string_with_profile_few_values_gets_domain():
    profile = {"approx_distinct": 3, "distinct_values": ["A", "B", "C"]}
    assert get_available_checks_for_dtype("STRING", "media.format", profile=profile) == [
        "NULL_SPIKE",
        "CATEGORICAL_DOMAIN",
        "CARDINALITY_DRIFT",
        "FORMAT_PATTERN",
    ]
    assert get_default_checks_for_dtype("STRING", "media.format", profile=profile) == [
        "NULL_SPIKE",
        "CATEGORICAL_DOMAIN",
    ]


def test_numeric_without_profile_still_has_range():
    assert get_available_checks_for_dtype("DOUBLE", "budget", profile={}) == [
        "NULL_SPIKE",
        "NUMERIC_RANGE",
        "CARDINALITY_DRIFT",
        "DISTRIBUTION_DRIFT",
    ]
    assert get_default_checks_for_dtype("DOUBLE", "budget", profile={}) == [
        "NULL_SPIKE",
        "NUMERIC_RANGE",
    ]


def test_numeric_with_profile_has_range():
    profile = {"min_value": 0.0, "max_value": 100.0}
    assert get_available_checks_for_dtype("DOUBLE", "uptime", profile=profile) == [
        "NULL_SPIKE",
        "NUMERIC_RANGE",
        "CARDINALITY_DRIFT",
        "DISTRIBUTION_DRIFT",
    ]
    assert get_default_checks_for_dtype("DOUBLE", "uptime", profile=profile) == [
        "NULL_SPIKE",
        "NUMERIC_RANGE",
    ]


def test_no_offered_check_is_outside_implemented_set():
    samples = [
        ("STRING", "media.format", {"approx_distinct": 3, "distinct_values": ["a", "b", "c"]}),
        ("DOUBLE", "uptime", {"min_value": 0.0, "max_value": 100.0}),
        ("INT", "impressions", {"min_value": 0, "max_value": 100}),
        ("BOOLEAN", "is_active", {}),
        ("TIMESTAMP", "updated_at", {}),
        ("ARRAY<INT>", "tickets", {}),
    ]
    for dtype, path, profile in samples:
        for check in get_available_checks_for_dtype(dtype, path, profile=profile):
            assert check in IMPLEMENTED_COLUMN_CHECKS
