from pathlib import Path
import json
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

from pages.onboarding import (
    _apply_profile_suggestion_to_column,
    _column_check_custom_parameters,
    build_step5,
    get_available_checks_for_dtype,
    get_default_checks_for_dtype,
)


def _run_step2_flow(path: str, dtype: str, profile: dict, selected_date_col: str = "date") -> dict:
    cfg = {
        "dtype": dtype,
        "checks": get_default_checks_for_dtype(dtype, path, selected_date_col=selected_date_col),
        "checks_source": "default",
        "check_parameters": {},
        "profile_note": "",
        "enabled": True,
        "is_complex": False,
    }
    _apply_profile_suggestion_to_column(path, cfg, profile or {}, selected_date_col=selected_date_col)
    allowed = get_available_checks_for_dtype(
        dtype,
        path,
        profile=profile or {},
        selected_date_col=selected_date_col,
    )
    chips = list(cfg.get("checks") or [])
    dropdown = [c for c in allowed if c not in set(chips)]
    saved_params = {}
    for check_name in chips:
        raw = _column_check_custom_parameters(check_name, cfg)
        if raw:
            saved_params[check_name] = json.loads(raw)
    return {
        "chips": chips,
        "dropdown": dropdown,
        "saved_params": saved_params,
        "note": str(cfg.get("profile_note") or ""),
        "cfg": cfg,
    }


def _extract_text(node) -> str:
    if node is None:
        return ""
    children = getattr(node, "children", None)
    if isinstance(node, str):
        return node
    if isinstance(children, (list, tuple)):
        return " ".join(_extract_text(child) for child in children)
    if children is not None:
        return _extract_text(children)
    return ""


def test_full_measurement_profile_table():
    cases = [
        ("id", "BIGINT", {"approx_distinct": 29339, "distinct_values": []}, ["NULL_SPIKE", "CARDINALITY_DRIFT"], ["REFERENTIAL_INTEGRITY"], {}),
        ("placementId", "STRING", {"approx_distinct": 30, "distinct_values": [str(i) for i in range(30)]}, ["NULL_SPIKE", "CARDINALITY_DRIFT"], ["REFERENTIAL_INTEGRITY"], {}),
        ("date", "STRING", {"approx_distinct": 29, "distinct_values": [str(i) for i in range(1, 30)]}, ["NULL_SPIKE", "DATE_VALIDITY"], ["CARDINALITY_DRIFT", "FORMAT_PATTERN"], {"DATE_VALIDITY": {"format": "AUTO"}}),
        ("uptime", "DOUBLE", {"min_value": 0.0, "max_value": 100.0, "approx_distinct": 63, "distinct_values": []}, ["NULL_SPIKE", "NUMERIC_RANGE"], ["CARDINALITY_DRIFT", "DISTRIBUTION_DRIFT"], {"NUMERIC_RANGE": {"min_value": 0.0, "max_value": 100.0}}),
        ("spotPlays", "INT", {"min_value": 0.0, "max_value": 4624.0, "approx_distinct": 1124, "distinct_values": []}, ["NULL_SPIKE", "NUMERIC_RANGE"], ["CARDINALITY_DRIFT", "DISTRIBUTION_DRIFT"], {"NUMERIC_RANGE": {"min_value": 0.0, "max_value": 5600.0}}),
        ("impressions", "INT", {"min_value": 0.0, "max_value": 18309.0, "approx_distinct": 1900, "distinct_values": []}, ["NULL_SPIKE", "NUMERIC_RANGE", "DISTRIBUTION_DRIFT"], ["CARDINALITY_DRIFT"], {"NUMERIC_RANGE": {"min_value": 0.0, "max_value": 22000.0}, "DISTRIBUTION_DRIFT": "__BINS__"}),
        ("reach", "INT", {"min_value": 0.0, "max_value": 5504.0, "approx_distinct": 800, "distinct_values": []}, ["NULL_SPIKE", "NUMERIC_RANGE"], ["CARDINALITY_DRIFT", "DISTRIBUTION_DRIFT"], {"NUMERIC_RANGE": {"min_value": 0.0, "max_value": 6700.0}}),
        ("frequency", "DOUBLE", {"min_value": 0.0, "max_value": 6.43, "approx_distinct": 700, "distinct_values": []}, ["NULL_SPIKE", "NUMERIC_RANGE"], ["CARDINALITY_DRIFT", "DISTRIBUTION_DRIFT"], {"NUMERIC_RANGE": {"min_value": 0.0, "max_value": 7.8}}),
        ("sov", "DOUBLE", {"min_value": 0.0, "max_value": 0.43, "approx_distinct": 38, "distinct_values": [str(i) for i in range(38)]}, ["NULL_SPIKE", "NUMERIC_RANGE"], ["CARDINALITY_DRIFT", "DISTRIBUTION_DRIFT"], {"NUMERIC_RANGE": {"min_value": 0.0, "max_value": 1.0}}),
        ("averageDwellSeconds", "DOUBLE", {"min_value": 0.0, "max_value": 13.32, "approx_distinct": 320, "distinct_values": []}, ["NULL_SPIKE", "NUMERIC_RANGE"], ["CARDINALITY_DRIFT", "DISTRIBUTION_DRIFT"], {"NUMERIC_RANGE": {"min_value": 0.0, "max_value": 16.0}}),
        ("reachPercent", "DOUBLE", {"min_value": 0.0, "max_value": 71.43, "approx_distinct": 500, "distinct_values": []}, ["NULL_SPIKE", "NUMERIC_RANGE"], ["CARDINALITY_DRIFT", "DISTRIBUTION_DRIFT"], {"NUMERIC_RANGE": {"min_value": 0.0, "max_value": 100.0}}),
        ("updated", "STRING", {"approx_distinct": 298, "distinct_values": []}, ["NULL_SPIKE"], ["DATE_VALIDITY", "CARDINALITY_DRIFT", "FORMAT_PATTERN"], {}),
        ("__START_AT", "STRING", {"approx_distinct": 298, "distinct_values": []}, [], [], {}),
        ("__END_AT", "STRING", {"null_pct": 100.0, "approx_distinct": 0, "distinct_values": []}, [], [], {}),
        ("screenshot", "STRING", {"approx_distinct": 28771, "distinct_values": []}, ["NULL_SPIKE", "FORMAT_PATTERN"], ["CARDINALITY_DRIFT"], {"FORMAT_PATTERN": {"pattern_name": "URL", "regex": "^https?://[^\\s]+$"}}),
        ("_rescued_data", "STRING", {"approx_distinct": 83, "distinct_values": []}, [], [], {}),
        ("hasSensor", "BOOLEAN", {"approx_distinct": 2, "distinct_values": ["true", "false"]}, ["NULL_SPIKE"], ["CARDINALITY_DRIFT", "CATEGORICAL_DOMAIN"], {}),
        ("isHoldoutReplacement", "BOOLEAN", {"null_pct": 100.0, "approx_distinct": 0, "distinct_values": []}, ["NULL_SPIKE"], ["CARDINALITY_DRIFT", "CATEGORICAL_DOMAIN"], {}),
        ("media.format", "STRING", {"approx_distinct": 3, "distinct_values": ["video", "banner", "native"]}, ["NULL_SPIKE", "CATEGORICAL_DOMAIN"], ["CARDINALITY_DRIFT", "FORMAT_PATTERN"], {"CATEGORICAL_DOMAIN": {"valid_values": ["video", "banner", "native"]}}),
    ]

    for path, dtype, profile, exp_chips, exp_dropdown, exp_params in cases:
        result = _run_step2_flow(path, dtype, profile)
        assert result["chips"] == exp_chips
        assert result["dropdown"] == exp_dropdown
        for key, expected_value in exp_params.items():
            assert key in result["saved_params"]
            if expected_value == "__BINS__":
                bins = result["saved_params"][key].get("bins")
                assert isinstance(bins, list)
                assert len(bins) >= 3
            else:
                assert result["saved_params"][key] == expected_value
        for key in result["saved_params"].keys():
            assert key in exp_params

    assert "always empty in the last 30 days" in _run_step2_flow(
        "__END_AT",
        "STRING",
        {"null_pct": 100.0, "approx_distinct": 0, "distinct_values": []},
    )["note"]


def test_default_checks_are_recomputed_after_profile_for_default_source():
    cfg = {
        "dtype": "STRING",
        "checks": get_default_checks_for_dtype("STRING", "media.format", selected_date_col="date"),
        "checks_source": "default",
        "check_parameters": {},
        "profile_note": "",
        "enabled": True,
        "is_complex": False,
    }
    assert cfg["checks"] == ["NULL_SPIKE", "CARDINALITY_DRIFT"]
    _apply_profile_suggestion_to_column(
        "media.format",
        cfg,
        {"approx_distinct": 3, "distinct_values": ["video", "banner", "native"]},
        selected_date_col="date",
    )
    assert cfg["checks"] == ["NULL_SPIKE", "CATEGORICAL_DOMAIN"]


def test_new_onboarding_uptime_flow_shows_numeric_range_in_review():
    cfg = {
        "dtype": "DOUBLE",
        "checks": get_default_checks_for_dtype("DOUBLE", "uptime", selected_date_col="date"),
        "checks_source": "default",
        "check_parameters": {},
        "profile_note": "",
        "enabled": True,
        "is_complex": False,
        "nullable": True,
        "warn_threshold": 5,
        "crit_threshold": 10,
    }
    _apply_profile_suggestion_to_column(
        "uptime",
        cfg,
        {"min_value": 0.0, "max_value": 100.0, "approx_distinct": 63, "distinct_values": []},
        selected_date_col="date",
    )
    assert cfg["checks_source"] == "default"
    assert cfg["checks"] == ["NULL_SPIKE", "NUMERIC_RANGE"]
    assert cfg["check_parameters"]["NUMERIC_RANGE"] == {"min_value": 0.0, "max_value": 100.0}

    step5 = build_step5(
        table_meta={
            "catalog": "learning_dev",
            "schema": "s819534",
            "table_name": "bronze_barrows_measurement",
            "date_column": "date",
            "ingestion_type": "FILE",
            "layer": "BRONZE",
            "ingestion_frequency": "DAILY",
            "owner_email": "owner@example.com",
        },
        col_config={"uptime": cfg},
        table_checks={},
        baseline={"mode": "AUTOMATIC", "window_start": "2026-11-01", "window_end": "2026-11-30"},
    )
    text = _extract_text(step5)
    assert "Numeric Range (min: 0.0, max: 100.0)" in text


def test_modify_mode_saved_checks_are_preserved():
    cfg = {
        "dtype": "DOUBLE",
        "checks": ["NULL_SPIKE"],
        "checks_source": "saved",
        "check_parameters": {},
        "profile_note": "",
        "enabled": True,
        "is_complex": False,
    }
    _apply_profile_suggestion_to_column(
        "uptime",
        cfg,
        {"min_value": 0.0, "max_value": 100.0, "approx_distinct": 63},
        selected_date_col="date",
    )
    assert cfg["checks"] == ["NULL_SPIKE"]


def test_user_choice_is_preserved_on_reprofile():
    cfg = {
        "dtype": "DOUBLE",
        "checks": ["NULL_SPIKE"],
        "checks_source": "user",
        "check_parameters": {},
        "profile_note": "",
        "enabled": True,
        "is_complex": False,
    }
    _apply_profile_suggestion_to_column(
        "uptime",
        cfg,
        {"min_value": 0.0, "max_value": 100.0, "approx_distinct": 63},
        selected_date_col="date",
    )
    assert cfg["checks"] == ["NULL_SPIKE"]
    assert cfg["checks_source"] == "user"


def test_next_step2_blocks_when_numeric_range_limits_cannot_be_computed(monkeypatch):
    monkeypatch.setattr(onboarding, "_compute_numeric_range_from_table", lambda *args, **kwargs: ({}, "failed"))

    col_config = {
        "budget": {
            "dtype": "DOUBLE",
            "checks": ["NULL_SPIKE", "NUMERIC_RANGE"],
            "checks_source": "user",
            "check_parameters": {},
            "profile_excluded_checks": [],
            "step1_date_column": "date",
            "enabled": True,
            "profile_approx_distinct": None,
            "profile_domain_values": [],
            "profile_min_value": None,
            "profile_max_value": None,
        }
    }
    table_meta = {
        "fqn": "c.s.t",
        "date_column": "date",
        "top_level_schema": {"date": "DATE", "budget": "DOUBLE", "__END_AT": "STRING"},
    }
    step, updated_col_config, alert = onboarding.next_step2(
        1,
        [True],
        [{"index": "budget"}],
        [["NULL_SPIKE", "NUMERIC_RANGE"]],
        [5],
        [10],
        col_config,
        table_meta,
    )
    assert step == 2
    assert "Could not compute NumericRange limits" in str(alert)
    assert updated_col_config["budget"]["profile_note_level"] == "error"


def test_modify_save_path_deactivates_non_selected_column_checks(monkeypatch):
    executed_sql = []

    class _DummyConn:
        def close(self):
            return None

    monkeypatch.setattr(onboarding, "get_connection", lambda: _DummyConn())
    monkeypatch.setattr(
        onboarding,
        "execute_query",
        lambda *args, **kwargs: pd.DataFrame(),
    )
    monkeypatch.setattr(
        onboarding,
        "execute_write",
        lambda sql, *args, **kwargs: executed_sql.append(sql) or None,
    )
    monkeypatch.setattr(onboarding, "write_config_change_log", lambda **kwargs: None)
    monkeypatch.setattr(onboarding, "resolve_baseline_job_id", lambda *_args, **_kwargs: None)

    table_meta = {
        "mode": "modify",
        "table_id": "tid",
        "catalog": "learning_dev",
        "schema": "s819534",
        "table_name": "demo_table",
        "fqn": "learning_dev.s819534.demo_table",
        "ingestion_type": "FILE",
        "layer": "BRONZE",
        "ingestion_frequency": "DAILY",
        "date_column": "date",
        "validation_lag_days": 1,
        "recommended_key": [],
        "_original_date_column": "date",
        "_original_baseline_mode": "AUTOMATIC",
        "_original_baseline_window_start": "",
        "_original_baseline_window_end": "",
    }
    col_config = {
        "media.format": {
            "dtype": "STRING",
            "nullable": True,
            "enabled": True,
            "checks": ["NULL_SPIKE"],
            "check_parameters": {},
            "warn_threshold": 5,
            "crit_threshold": 10,
        }
    }
    result = onboarding._run_onboarding(
        table_meta=table_meta,
        col_config=col_config,
        table_checks={},
        baseline={"mode": "AUTOMATIC", "window_start": None, "window_end": None, "auto_takeover_date": None},
        original_config={"table_meta": table_meta, "col_config": col_config, "table_checks": {}, "baseline": {"mode": "AUTOMATIC", "window_start": None, "window_end": None}},
    )
    assert isinstance(result, dict)
    deactivation_sql = [
        sql for sql in executed_sql
        if "UPDATE" in sql and "uc1_column_validation_registry_b" in sql and "SET is_active = false" in sql
    ]
    assert deactivation_sql, "Expected modify save to deactivate non-selected column checks."


def test_partnerid_gets_referential_integrity_suggestion():
    suggestion = onboarding.suggest_column_checks_from_profile(
        column_name="partnerId",
        dtype="STRING",
        profile={"approx_distinct": 5, "distinct_values": ["p1", "p2"]},
        selected_date_column="__START_AT",
        table_meta={
            "catalog": "comms_media_prd",
            "schema": "exposure_data_asset",
            "table_name": "bronze_barrows_placement",
            "fqn": "comms_media_prd.exposure_data_asset.bronze_barrows_placement",
            "top_level_schema": {"partnerId": "STRING", "__START_AT": "TIMESTAMP"},
        },
    )
    assert "REFERENTIAL_INTEGRITY" in suggestion["checks"]
    params = suggestion["check_parameters"]["REFERENTIAL_INTEGRITY"]
    assert params["ref_table"].endswith("bronze_barrows_campaign")
    assert params["ref_column"] == "partnerId"
