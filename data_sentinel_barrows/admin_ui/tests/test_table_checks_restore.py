from pathlib import Path
import sys

import pandas as pd
import pytest

ADMIN_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[2]
for root in (ADMIN_ROOT, REPO_ROOT):
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

from common.check_catalog import IMPLEMENTED_TABLE_CHECKS, LABELS, canonical_check_name


def _init_dash():
    dash = pytest.importorskip("dash")
    dbc = pytest.importorskip("dash_bootstrap_components")
    dash.Dash(
        __name__,
        use_pages=True,
        pages_folder="",
        suppress_callback_exceptions=True,
        external_stylesheets=[dbc.themes.BOOTSTRAP],
    )


def _collect_table_check_ids(component):
    ids = []
    node_id = getattr(component, "id", None)
    if isinstance(node_id, dict) and node_id.get("type") == "ob-tbl-check-enabled":
        ids.append(node_id.get("index"))
    children = getattr(component, "children", None)
    if isinstance(children, (list, tuple)):
        for child in children:
            ids.extend(_collect_table_check_ids(child))
    elif children is not None:
        ids.extend(_collect_table_check_ids(children))
    return ids


def test_table_check_catalog_restored_duplicate_and_partition():
    assert canonical_check_name("DUPLICATE_CHECK") == "DUPLICATE_CHECK"
    assert canonical_check_name("DUPLICATE_INGESTION") == "DUPLICATE_CHECK"
    assert canonical_check_name("SCHEMA_DRIFT") == "SCHEMA_CONFORMANCE"
    assert LABELS["SCHEMA_CONFORMANCE"] == "Schema drift"
    assert IMPLEMENTED_TABLE_CHECKS == {
        "VOLUME_ANOMALY",
        "SCHEMA_CONFORMANCE",
        "DUPLICATE_CHECK",
        "PARTITION_FRESHNESS",
        "MALFORMED_RECORDS",
    }


def test_step3_row_counts_with_and_without_rescued_data():
    _init_dash()
    from admin_ui.pages import onboarding

    with_rescued = onboarding.build_step3(
        table_meta={"top_level_schema": {"id": "BIGINT", "_rescued_data": "STRING"}}
    )
    without_rescued = onboarding.build_step3(
        table_meta={"top_level_schema": {"id": "BIGINT"}}
    )

    with_ids = _collect_table_check_ids(with_rescued)
    without_ids = _collect_table_check_ids(without_rescued)

    assert len(with_ids) == 5
    assert len(without_ids) == 4
    assert "MALFORMED_RECORDS" in with_ids
    assert "MALFORMED_RECORDS" not in without_ids
    assert "DUPLICATE_CHECK" in with_ids
    assert "PARTITION_FRESHNESS" in with_ids


def test_modify_mode_loads_saved_duplicate_check_settings(monkeypatch):
    _init_dash()
    from admin_ui.pages import onboarding

    def fake_execute_query(sql, params=None):
        if "uc1_table_registry_b" in sql:
            return pd.DataFrame(
                [
                    {
                        "table_id": "tbl-1",
                        "business_date_column": "__START_AT",
                        "ingestion_pattern": "BRONZE",
                        "source_type": "FILE",
                        "ingestion_frequency": "DAILY",
                        "baseline_mode": "AUTOMATIC",
                    }
                ]
            )
        if sql.startswith("DESCRIBE TABLE learning_dev.s819534.sample_table"):
            return pd.DataFrame(
                [
                    ["id", "BIGINT"],
                    ["__START_AT", "TIMESTAMP"],
                    ["_rescued_data", "STRING"],
                ]
            )
        if "uc1_column_registry_b" in sql:
            return pd.DataFrame(
                columns=["column_name", "expected_data_type", "is_nullable", "is_active", "is_business_key"]
            )
        if "uc1_column_validation_registry_b" in sql:
            return pd.DataFrame(
                columns=["column_name", "validation_name", "is_active", "warning_threshold", "critical_threshold", "custom_parameters"]
            )
        if "uc1_table_validation_registry_b" in sql:
            return pd.DataFrame(
                [
                    {
                        "validation_name": "DUPLICATE_CHECK",
                        "is_active": True,
                        "warning_threshold": 1,
                        "critical_threshold": 5,
                        "custom_parameters": '{"key_columns":["id"],"scope":"CURRENT"}',
                    }
                ]
            )
        raise AssertionError(f"Unexpected query: {sql}")

    monkeypatch.setattr(onboarding, "execute_query", fake_execute_query)
    monkeypatch.setattr(onboarding, "validate_identifier", lambda _x: None)

    loaded = onboarding._load_existing_config("learning_dev.s819534.sample_table")
    assert loaded["ok"] is True
    assert loaded["table_checks"]["DUPLICATE_CHECK"]["enabled"] is True
    assert loaded["table_checks"]["DUPLICATE_CHECK"]["warn"] == 1
    assert loaded["table_checks"]["DUPLICATE_CHECK"]["crit"] == 5
    assert loaded["table_meta"]["recommended_key"] == ["id"]
    assert loaded["table_meta"]["recommended_key_scope"] == "CURRENT"
