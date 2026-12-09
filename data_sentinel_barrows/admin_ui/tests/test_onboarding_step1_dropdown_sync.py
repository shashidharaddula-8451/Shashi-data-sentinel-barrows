from pathlib import Path
import sys

import dash
import dash_bootstrap_components as dbc
import pandas as pd
import pytest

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

import pages.onboarding as onboarding


def test_load_schemas_resets_value_and_matches_selected_catalog(monkeypatch):
    def fake_execute_query(sql):
        if sql == "SHOW SCHEMAS IN learning_dev":
            return pd.DataFrame({"databaseName": ["information_schema", "s819534", "s666078", "training"]})
        if sql == "SHOW SCHEMAS IN comms_media_prd":
            return pd.DataFrame({"databaseName": ["exposure_data_asset", "information_schema"]})
        raise AssertionError(f"Unexpected SQL: {sql}")

    monkeypatch.setattr(onboarding, "execute_query", fake_execute_query)
    monkeypatch.setattr(onboarding, "validate_identifier", lambda _x: None)

    _opts_old, old_value, _old_placeholder = onboarding.load_schemas("learning_dev", "learning_dev", {})
    assert old_value is None

    options, new_value, placeholder = onboarding.load_schemas("comms_media_prd", "comms_media_prd", {})
    values = [o["value"] for o in options]

    assert new_value is None
    assert placeholder == "Select schema…"
    assert "exposure_data_asset" in values
    assert "s819534" not in values


def test_load_schemas_ignores_late_stale_result(monkeypatch):
    monkeypatch.setattr(
        onboarding,
        "execute_query",
        lambda _sql: pd.DataFrame({"databaseName": ["information_schema", "s819534"]}),
    )
    monkeypatch.setattr(onboarding, "validate_identifier", lambda _x: None)

    with pytest.raises(dash.exceptions.PreventUpdate):
        onboarding.load_schemas("learning_dev", "comms_media_prd", {})


def test_load_tables_resets_value_and_ignores_late_stale_result(monkeypatch):
    monkeypatch.setattr(
        onboarding,
        "execute_query",
        lambda _sql: pd.DataFrame({"tableName": ["bronze_barrows_campaign", "bronze_barrows_placement"]}),
    )

    options, value, placeholder = onboarding.load_tables(
        "comms_media_prd",
        "exposure_data_asset",
        "comms_media_prd",
        "exposure_data_asset",
        {},
    )
    assert value is None
    assert placeholder == "Select table…"
    assert [o["value"] for o in options] == ["bronze_barrows_campaign", "bronze_barrows_placement"]

    with pytest.raises(dash.exceptions.PreventUpdate):
        onboarding.load_tables(
            "learning_dev",
            "s819534",
            "comms_media_prd",
            "exposure_data_asset",
            {},
        )


def test_modify_mode_keeps_saved_catalog_schema_table(monkeypatch):
    meta = {
        "mode": "modify",
        "catalog": "comms_media_prd",
        "schema": "exposure_data_asset",
        "table_name": "bronze_barrows_campaign",
    }

    schema_options, schema_value, schema_placeholder = onboarding.load_schemas(
        "learning_dev",
        "learning_dev",
        meta,
    )
    assert schema_options == [{"label": "exposure_data_asset", "value": "exposure_data_asset"}]
    assert schema_value == "exposure_data_asset"
    assert schema_placeholder == "Select schema…"

    table_options, table_value, table_placeholder = onboarding.load_tables(
        "learning_dev",
        "s819534",
        "learning_dev",
        "s819534",
        meta,
    )
    assert table_options == [{"label": "bronze_barrows_campaign", "value": "bronze_barrows_campaign"}]
    assert table_value == "bronze_barrows_campaign"
    assert table_placeholder == "Select table…"
