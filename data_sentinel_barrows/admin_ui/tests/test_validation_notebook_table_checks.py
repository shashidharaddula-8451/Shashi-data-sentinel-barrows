import json
from pathlib import Path


def _notebook_source() -> str:
    nb_path = Path(__file__).resolve().parents[2] / "agent1/pipeline/02_validation_agent.ipynb"
    nb = json.loads(nb_path.read_text())
    return "\n".join(
        "".join(cell.get("source", []))
        for cell in nb.get("cells", [])
        if cell.get("cell_type") == "code"
    )


def test_validation_notebook_canonicalizes_and_flags_unsupported_checks():
    src = _notebook_source()
    assert "from common.check_catalog import (" in src
    assert "val_name = canonical_check_name(tv.get(\"validation_name\"))" in src
    assert "if val_name not in IMPLEMENTED_TABLE_CHECKS:" in src
    assert "if val_name not in IMPLEMENTED_COLUMN_CHECKS:" in src
    assert "check_status=STATUS_ERROR" in src
    assert '"reason": "NOT_SUPPORTED"' in src
    assert 'is not implemented; deactivate it in Modify' in src


def test_validation_notebook_uses_schema_conformance_canonical_name():
    src = _notebook_source()
    assert 'elif val_name == "SCHEMA_CONFORMANCE":' in src
    assert 'check_type         = "SCHEMA_CONFORMANCE"' in src


def test_validation_notebook_runs_duplicate_and_partition_checks():
    src = _notebook_source()
    assert '"VOLUME_ANOMALY"' in src
    assert '"SCHEMA_CONFORMANCE"' in src
    assert '"DUPLICATE_CHECK"' in src
    assert '"PARTITION_FRESHNESS"' in src
    assert '"MALFORMED_RECORDS"' in src
    assert 'elif val_name == "DUPLICATE_CHECK":' in src
    assert 'elif val_name == "PARTITION_FRESHNESS":' in src
    assert '"DATA_STILL_ARRIVING"' in src
    assert "minutes_since_latest_arrival" in src


def test_validation_notebook_requires_parameters_and_baseline():
    src = _notebook_source()
    assert '"reason": "MISSING_PARAMETERS"' in src
    assert "NUMERIC_RANGE requires min_value or max_value" in src
    assert "CATEGORICAL_DOMAIN requires valid_values" in src
    assert '"message": "Baseline pending"' in src
    assert "FORMAT_PATTERN requires regex or pattern_name" in src
    assert "DATE_VALIDITY requires format" in src
    assert "REFERENTIAL_INTEGRITY requires ref_table and ref_column" in src
    assert "DISTRIBUTION_DRIFT requires bins" in src
    assert "CROSS_COLUMN_CONSISTENCY requires rule" in src
    assert 'check_type="NUMERIC_RANGE"' in src
    assert 'check_type="FORMAT_PATTERN"' in src
    assert 'check_type="DATE_VALIDITY"' in src


def test_validation_notebook_null_spike_uses_relative_percent_in_natural_rate_case():
    src = _notebook_source()
    assert 'deviation = ((observed_pct - baseline_pct) / baseline_pct) * 100.0' in src


def test_validation_notebook_dispatches_new_column_checks():
    src = _notebook_source()
    assert 'elif val_name == "FORMAT_PATTERN":' in src
    assert 'elif val_name == "DATE_VALIDITY":' in src
    assert 'elif val_name == "REFERENTIAL_INTEGRITY":' in src
    assert 'elif val_name == "DISTRIBUTION_DRIFT":' in src


def test_validation_notebook_cross_column_generic_logic():
    src = _notebook_source()
    assert "validate_cross_rule(" in src
    assert '"reason": "INVALID_RULE"' in src
    assert '"NO_COMPARABLE_ROWS"' in src
    assert '"reason": "MISSING_PARAMETERS"' in src
    assert '"rule_label"' in src
    assert '"violation_rows"' in src
    assert '"null_rule_rows"' in src
    assert '"examples"' in src


def test_validation_notebook_uses_shared_system_column_rule_and_info_rows():
    src = _notebook_source()
    assert "is_system_column," in src
    assert "def is_excluded_system_column" not in src
    assert 'if is_system_column(col_name):' in src
    assert '"reason": "SYSTEM_COLUMN", "message": "Not run: system column"' in src

