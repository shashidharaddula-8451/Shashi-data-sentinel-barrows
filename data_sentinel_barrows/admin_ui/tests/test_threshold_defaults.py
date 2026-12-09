from pathlib import Path
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common.check_catalog import default_thresholds


def test_default_thresholds_by_check_type():
    assert default_thresholds("NULL_SPIKE") == (5, 10)
    assert default_thresholds("CARDINALITY_DRIFT") == (20, 50)
    assert default_thresholds("NUMERIC_RANGE") == (1, 5)
    assert default_thresholds("DATE_VALIDITY") == (1, 5)
    assert default_thresholds("CATEGORICAL_DOMAIN") == (1, 5)
    assert default_thresholds("FORMAT_PATTERN") == (1, 5)
    assert default_thresholds("DISTRIBUTION_DRIFT") == (0.1, 0.25)
    assert default_thresholds("CROSS_COLUMN_CONSISTENCY") == (0.1, 1)
    assert default_thresholds("UNKNOWN_CHECK") == (5, 10)


def test_modify_mode_keeps_saved_thresholds_and_warns_for_high_psi(monkeypatch):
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
                    ["amount", "DOUBLE"],
                ]
            )
        if "uc1_column_registry_b" in sql:
            return pd.DataFrame(
                [
                    {
                        "column_name": "amount",
                        "expected_data_type": "DOUBLE",
                        "is_nullable": True,
                        "is_active": True,
                        "is_business_key": False,
                    }
                ]
            )
        if "uc1_column_validation_registry_b" in sql:
            return pd.DataFrame(
                [
                    {
                        "column_name": "amount",
                        "validation_name": "DISTRIBUTION_DRIFT",
                        "is_active": True,
                        "warning_threshold": 5,
                        "critical_threshold": 10,
                        "custom_parameters": "{\"bins\":[0,1,2]}",
                    }
                ]
            )
        if "uc1_table_validation_registry_b" in sql:
            return pd.DataFrame(columns=["validation_name", "is_active", "warning_threshold", "critical_threshold", "custom_parameters"])
        raise AssertionError(f"Unexpected query: {sql}")

    monkeypatch.setattr(onboarding, "execute_query", fake_execute_query)
    monkeypatch.setattr(onboarding, "validate_identifier", lambda _x: None)

    loaded = onboarding._load_existing_config("learning_dev.s819534.sample_table")
    cfg = loaded["col_config"]["amount"]
    assert cfg["warn_threshold"] == 5
    assert cfg["crit_threshold"] == 10
    assert cfg["profile_note"] == "PSI is usually 0-1; this threshold can't fire"


def test_onboarding_has_no_hardcoded_warn_threshold_five_literal():
    source = (ROOT / "admin_ui/pages/onboarding.py").read_text(encoding="utf-8")
    assert '"warn_threshold": 5' not in source
