from pathlib import Path
import sys

import dash
import dash_bootstrap_components as dbc
import pandas as pd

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


def _walk(node):
    if node is None:
        return
    yield node
    children = getattr(node, "children", None)
    if children is None:
        return
    if isinstance(children, (list, tuple)):
        for child in children:
            yield from _walk(child)
    else:
        yield from _walk(children)


def _find_by_id(root, target_id):
    for node in _walk(root):
        if getattr(node, "id", None) == target_id:
            return node
    return None


def _contains_text(root, snippet):
    for node in _walk(root):
        text = getattr(node, "children", None)
        if isinstance(text, str) and snippet in text:
            return True
    return False


def test_step1_shows_validation_lag_under_owner():
    step1 = onboarding.build_step1({"validation_lag_days": 4})
    lag_input = _find_by_id(step1, "ob-validation-lag-days")
    assert lag_input is not None
    assert lag_input.value == 4
    assert _contains_text(step1, "How many days after a date the data is complete.")


def test_step5_schedule_uses_lag_from_step1_and_has_no_lag_input():
    step5 = onboarding.build_step5_schedule({"validation_lag_days": 3})
    assert _find_by_id(step5, "ob-schedule-validation-lag-days") is None
    assert _find_by_id(step5, "ob-schedule-end-hour") is None
    assert _find_by_id(step5, "ob-schedule-interval-mins") is None
    assert _find_by_id(step5, "ob-schedule-hour") is None
    assert _find_by_id(step5, "ob-schedule-minute") is None
    assert _find_by_id(step5, "ob-schedule-ampm") is None
    assert _find_by_id(step5, "ob-schedule-timezone") is None
    assert _find_by_id(step5, "ob-schedule-frequency") is None
    assert _find_by_id(step5, "ob-schedule-summary") is not None
    assert _find_by_id(step5, "ob-schedule-next-runs") is not None
    assert _contains_text(step5, "Validation runs automatically every day at 2:00 AM New York time")


def test_next_step5_keeps_lag_and_applies_fixed_schedule_fields():
    step, updated_meta, alert = onboarding.next_step5(
        1,
        {"validation_lag_days": 7},
    )
    assert step == 6
    assert updated_meta["validation_lag_days"] == 7
    assert updated_meta["schedule_enabled"] is True
    assert updated_meta["schedule_frequency"] == "DAILY"
    assert updated_meta["schedule_days"] == []
    assert updated_meta["schedule_time"] == "02:00"
    assert updated_meta["schedule_timezone"] == "America/New_York"
    assert updated_meta["schedule_notify_on"] == "FAILURES_ONLY"
    assert getattr(alert, "children", None) in (None, [])


def test_modify_mode_loads_new_schedule_fields(monkeypatch):
    def fake_execute_query(sql, params=None):
        if "uc1_table_registry_b" in sql:
            return pd.DataFrame(
                [
                    {
                        "table_id": "tbl-1",
                        "table_catalog": "learning_dev",
                        "table_schema": "s819534",
                        "table_name": "sample_table",
                        "fully_qualified_name": "learning_dev.s819534.sample_table",
                        "business_date_column": "__START_AT",
                        "ingestion_pattern": "BRONZE",
                        "source_type": "FILE",
                        "ingestion_frequency": "DAILY",
                        "baseline_mode": "AUTOMATIC",
                        "validation_lag_days": 1,
                        "schedule_enabled": True,
                        "schedule_frequency": "DAILY",
                        "schedule_days": "[]",
                        "schedule_time": "12:00",
                        "schedule_timezone": "Asia/Kolkata",
                        "schedule_catchup_days": 3,
                        "schedule_notify_on": "FAILURES_ONLY",
                    }
                ]
            )
        if sql.startswith("DESCRIBE TABLE learning_dev.s819534.sample_table"):
            return pd.DataFrame([["id", "BIGINT"], ["__START_AT", "TIMESTAMP"]])
        if "uc1_column_registry_b" in sql:
            return pd.DataFrame(columns=["column_name", "expected_data_type", "is_nullable", "is_active", "is_business_key"])
        if "uc1_column_validation_registry_b" in sql:
            return pd.DataFrame(columns=["column_name", "validation_name", "is_active", "warning_threshold", "critical_threshold", "custom_parameters"])
        if "uc1_table_validation_registry_b" in sql:
            return pd.DataFrame(columns=["validation_name", "is_active", "warning_threshold", "critical_threshold", "custom_parameters"])
        raise AssertionError(f"Unexpected query: {sql}")

    monkeypatch.setattr(onboarding, "execute_query", fake_execute_query)
    monkeypatch.setattr(onboarding, "validate_identifier", lambda _x: None)

    loaded = onboarding._load_existing_config("learning_dev.s819534.sample_table")
    assert loaded["ok"] is True
    table_meta = loaded["table_meta"]
    assert table_meta["schedule_frequency"] == "DAILY"
    assert table_meta["schedule_days"] == []
    assert table_meta["schedule_time"] == "02:00"
    assert table_meta["schedule_timezone"] == "America/New_York"


