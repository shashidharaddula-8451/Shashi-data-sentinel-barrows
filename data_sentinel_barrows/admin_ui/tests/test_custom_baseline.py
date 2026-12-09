from datetime import date
from pathlib import Path
import sys

import pytest
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from admin_ui.utils.baseline_anchor import auto_takeover_date, validate_custom_baseline_window
from agent1.lib.baseline_engine import filter_automatic_anchors


def test_custom_window_rejects_end_date_today():
    errors, _ = validate_custom_baseline_window(
        "2026-11-01",
        "2026-11-15",
        run_date=date(2026, 11, 15),
    )
    assert "End date must be before today." in errors


def test_custom_window_rejects_13_days():
    errors, days = validate_custom_baseline_window(
        "2026-11-18",
        "2026-11-30",
        run_date=date(2026, 12, 1),
    )
    assert days == 13
    assert "Pick at least 14 days (currently 13)." in errors


def test_custom_window_accepts_14_days():
    errors, days = validate_custom_baseline_window(
        "2026-11-17",
        "2026-11-30",
        run_date=date(2026, 12, 1),
    )
    assert days == 14
    assert errors == []


def test_custom_window_rejects_start_after_end():
    errors, _ = validate_custom_baseline_window(
        "2026-11-30",
        "2026-11-17",
        run_date=date(2026, 12, 1),
    )
    assert "Start date must be on or before the end date." in errors


def test_auto_takeover_date_rules():
    assert auto_takeover_date(date(2026, 11, 18)) == date(2026, 12, 1)
    assert auto_takeover_date(date(2026, 12, 1)) == date(2026, 12, 15)
    assert auto_takeover_date(date(2026, 12, 15)) == date(2027, 1, 1)


def test_engine_skip_rule_for_custom_baseline_date():
    anchors = [date(2026, 12, 1), date(2026, 12, 15)]
    filtered = filter_automatic_anchors(
        anchors=anchors,
        baseline_mode="CUSTOM",
        custom_baseline_date=date(2026, 12, 1),
    )
    assert filtered == [date(2026, 12, 15)]


def test_step4_and_step5_render_for_supported_modes():
    dash = pytest.importorskip("dash")
    dbc = pytest.importorskip("dash_bootstrap_components")
    from dash import html

    dash.Dash(
        __name__,
        use_pages=True,
        pages_folder="",
        suppress_callback_exceptions=True,
        external_stylesheets=[dbc.themes.BOOTSTRAP],
    )

    from admin_ui.pages import onboarding

    table_meta = {
        "catalog": "learning_dev",
        "schema": "s819534",
        "table_name": "bronze_barrows_campaign",
        "date_column": "__START_AT",
        "layer": "BRONZE",
        "ingestion_type": "FILE",
        "ingestion_frequency": "DAILY",
        "owner_email": "owner@example.com",
    }
    col_config = {}
    table_checks = {}

    automatic_baseline = {
        "mode": "AUTOMATIC",
        "window_start": "2026-10-15",
        "window_end": "2026-11-14",
        "auto_takeover_date": "2026-12-01",
    }
    custom_baseline = {
        "mode": "CUSTOM",
        "window_start": "2026-10-01",
        "window_end": "2026-10-31",
        "auto_takeover_date": "2026-12-01",
    }
    no_date_meta = {**table_meta, "date_column": "__NONE__"}

    step4_auto = onboarding.build_step4(table_meta, automatic_baseline)
    step4_custom = onboarding.build_step4(table_meta, custom_baseline)
    step4_no_date = onboarding.build_step4(no_date_meta, automatic_baseline)

    step5_auto = onboarding.build_step5(table_meta, col_config, table_checks, automatic_baseline)
    step5_custom = onboarding.build_step5(table_meta, col_config, table_checks, custom_baseline)
    step5_no_date = onboarding.build_step5(no_date_meta, col_config, table_checks, automatic_baseline)

    assert isinstance(step4_auto, html.Div)
    assert isinstance(step4_custom, html.Div)
    assert isinstance(step4_no_date, html.Div)
    assert isinstance(step5_auto, html.Div)
    assert isinstance(step5_custom, html.Div)
    assert isinstance(step5_no_date, html.Div)


def test_baseline_window_policy_for_campaign_placement_and_measurement():
    dash = pytest.importorskip("dash")
    dbc = pytest.importorskip("dash_bootstrap_components")

    dash.Dash(
        __name__,
        use_pages=True,
        pages_folder="",
        suppress_callback_exceptions=True,
        external_stylesheets=[dbc.themes.BOOTSTRAP],
    )

    from admin_ui.pages import onboarding

    campaign_meta = {"catalog": "learning_dev", "schema": "s819534", "table_name": "bronze_barrows_campaign"}
    placement_meta = {"catalog": "learning_dev", "schema": "s819534", "table_name": "bronze_barrows_placement"}
    measurement_meta = {"catalog": "learning_dev", "schema": "s819534", "table_name": "bronze_barrows_measurement"}

    assert onboarding._baseline_window_type_for_table(campaign_meta) == "ROLLING"
    assert onboarding._baseline_window_type_for_table(placement_meta) == "ROLLING"
    assert onboarding._baseline_window_type_for_table(measurement_meta) == "ROLLING"


def test_table_check_custom_parameters_and_units():
    from admin_ui.pages import onboarding

    table_meta = {
        "top_level_schema": {"id": "BIGINT", "__START_AT": "TIMESTAMP", "_rescued_data": "STRING"},
        "recommended_key": ["id", "__START_AT"],
        "recommended_key_scope": "CURRENT",
        "ingestion_frequency": "DAILY",
    }

    schema_params = onboarding._table_check_custom_parameters("SCHEMA_DRIFT", table_meta)
    assert schema_params == '{"expected_columns":{"id":"BIGINT","__START_AT":"TIMESTAMP","_rescued_data":"STRING"}}'

    dup_params = onboarding._table_check_custom_parameters("DUPLICATE_CHECK", table_meta)
    assert dup_params == '{"key_columns":["id","__START_AT"],"scope":"CURRENT"}'

    fresh_params = onboarding._table_check_custom_parameters("PARTITION_FRESHNESS", table_meta)
    assert fresh_params == '{"expected_frequency":"DAILY"}'

    assert onboarding._table_check_threshold_unit("DUPLICATE_CHECK") == "PERCENT"
    assert onboarding._table_check_threshold_unit("PARTITION_FRESHNESS") == "DAYS"


def test_profile_candidate_keys_includes_start_at_for_composite(monkeypatch):
    from admin_ui.pages import onboarding

    captured = {"sql": ""}

    def fake_execute_query(sql, params=None):
        captured["sql"] = sql
        return pd.DataFrame(
            [
                {
                    "row_type": "single",
                    "candidate": "id",
                    "columns_json": "[\"id\"]",
                    "rows_all": 10,
                    "rows_current": 10,
                    "distinct_all": 10,
                    "null_all": 0,
                    "distinct_current": 10,
                    "null_current": 0,
                }
            ]
        )

    monkeypatch.setattr(onboarding, "execute_query", fake_execute_query)
    monkeypatch.setattr(onboarding, "validate_identifier", lambda _x: None)

    onboarding._profile_candidate_keys(
        fqn="learning_dev.s819534.sample",
        all_columns=[
            {"name": "id", "dtype": "BIGINT"},
            {"name": "__START_AT", "dtype": "TIMESTAMP"},
            {"name": "__END_AT", "dtype": "TIMESTAMP"},
        ],
        date_candidate_names=["__START_AT"],
        recommended_date_col="__START_AT",
        has_end_at=True,
    )

    assert "`__START_AT` AS `__START_AT`" in captured["sql"]
