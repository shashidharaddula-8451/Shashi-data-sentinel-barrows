from pathlib import Path
import math
import sys

import dash
import dash_bootstrap_components as dbc
from dash import html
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
from utils.config_change_log import build_changes_summary_list, build_config_snapshot


def _extract_text(node) -> str:
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    children = getattr(node, "children", None)
    if isinstance(children, (list, tuple)):
        return " ".join(_extract_text(child) for child in children)
    if children is None:
        return ""
    return _extract_text(children)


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


def _find_component(root, target_id):
    for node in _walk(root):
        if getattr(node, "id", None) == target_id:
            return node
    return None


def _base_table_meta(**overrides):
    base = {
        "mode": "modify",
        "catalog": "comms_media_prd",
        "schema": "exposure_data_asset",
        "table_name": "bronze_barrows_placement",
        "fqn": "comms_media_prd.exposure_data_asset.bronze_barrows_placement",
        "layer": "BRONZE",
        "ingestion_type": "FILE",
        "ingestion_frequency": "DAILY",
        "date_column": "__START_AT",
        "owner_email": "owner@example.com",
        "validation_lag_days": 1,
        "schedule_enabled": True,
        "schedule_time": "16:00",
        "schedule_frequency": "WEEKLY",
        "schedule_days": ["MONDAY"],
        "schedule_timezone": "Asia/Kolkata",
        "schedule_catchup_days": 3,
        "schedule_notify_on": "FAILURES_ONLY",
        "recommended_key": ["id", "__START_AT"],
        "recommended_key_scope": "ALL",
    }
    base.update(overrides)
    return base


def _base_col_config():
    return {
        "id": {
            "dtype": "STRING",
            "nullable": False,
            "enabled": True,
            "is_complex": False,
            "checks": ["NULL_SPIKE"],
            "warn_threshold": None,
            "crit_threshold": None,
            "check_parameters": {},
        }
    }


def _base_table_checks(cross_warn=0.1, with_rule=True):
    checks = {
        "ROW_COUNT_CHECK": {"enabled": True, "warn": 10, "crit": 20},
    }
    if with_rule:
        checks["__cross_column_rules__"] = [
            {
                "rule_name": "a",
                "rule_label": "Placement start is before end",
                "rule": "placement_start <= placement_end",
                "warn": cross_warn,
                "crit": 1.0,
                "enabled": True,
            }
        ]
    else:
        checks["__cross_column_rules__"] = []
    return checks


def _base_baseline():
    return {
        "mode": "AUTOMATIC",
        "window_start": "2026-11-01",
        "window_end": "2026-11-30",
        "auto_takeover_date": "2026-12-15",
        "baseline_window_type": "ROLLING",
        "baseline_history_start": None,
    }


def test_snapshot_and_change_summary_handle_cross_column_rules_list():
    snapshot = build_config_snapshot(
        _base_table_meta(),
        _base_col_config(),
        _base_table_checks(),
        _base_baseline(),
    )
    assert "ROW_COUNT_CHECK" in snapshot["table_checks"]
    assert "a" in snapshot["cross_column_rules"]
    changes = build_changes_summary_list(snapshot, snapshot)
    assert changes == []


def test_cross_column_warn_change_records_one_change():
    before = build_config_snapshot(
        _base_table_meta(),
        _base_col_config(),
        _base_table_checks(cross_warn=0.1),
        _base_baseline(),
    )
    after = build_config_snapshot(
        _base_table_meta(),
        _base_col_config(),
        _base_table_checks(cross_warn=0.5),
        _base_baseline(),
    )
    changes = [
        c for c in build_changes_summary_list(before, after)
        if c.get("area") == "cross_column_rules"
    ]
    assert len(changes) == 1
    assert changes[0]["item"] == "a"
    assert changes[0]["field"] == "warn"
    assert changes[0]["old"] == 0.1
    assert changes[0]["new"] == 0.5


def test_cross_column_rule_added_and_removed_status():
    base_before = build_config_snapshot(
        _base_table_meta(),
        _base_col_config(),
        _base_table_checks(with_rule=False),
        _base_baseline(),
    )
    base_after = build_config_snapshot(
        _base_table_meta(),
        _base_col_config(),
        _base_table_checks(with_rule=True),
        _base_baseline(),
    )
    add_status = [
        c for c in build_changes_summary_list(base_before, base_after)
        if c.get("area") == "cross_column_rules" and c.get("field") == "status"
    ]
    assert len(add_status) == 1
    assert add_status[0]["new"] == "added"

    remove_status = [
        c for c in build_changes_summary_list(base_after, base_before)
        if c.get("area") == "cross_column_rules" and c.get("field") == "status"
    ]
    assert len(remove_status) == 1
    assert remove_status[0]["new"] == "removed"


def test_schedule_time_change_is_tracked():
    before = build_config_snapshot(
        _base_table_meta(schedule_time="16:00"),
        _base_col_config(),
        _base_table_checks(),
        _base_baseline(),
    )
    after = build_config_snapshot(
        _base_table_meta(schedule_time="16:50"),
        _base_col_config(),
        _base_table_checks(),
        _base_baseline(),
    )
    changes = [
        c for c in build_changes_summary_list(before, after)
        if c.get("area") == "table_settings" and c.get("field") == "schedule_time"
    ]
    assert len(changes) == 1
    assert changes[0]["old"] == "16:00"
    assert changes[0]["new"] == "16:50"


def test_build_step6_modify_mode_with_cross_rule_returns_div():
    original_config = {
        "table_meta": _base_table_meta(schedule_time="16:00"),
        "col_config": _base_col_config(),
        "table_checks": _base_table_checks(cross_warn=0.1),
        "baseline": _base_baseline(),
    }
    step6 = onboarding.build_step6(
        _base_table_meta(schedule_time="16:50"),
        _base_col_config(),
        _base_table_checks(cross_warn=0.5),
        _base_baseline(),
        original_config=original_config,
    )
    assert isinstance(step6, html.Div)
    text = _extract_text(step6)
    assert "Cross column rule Placement start is before end" in text


def test_render_step_returns_error_alert_when_builder_raises(monkeypatch):
    def _boom(_table_meta):
        raise RuntimeError("boom")

    monkeypatch.setattr(onboarding, "build_step5_schedule", _boom)
    content, _progress = onboarding.render_step(5, {}, {}, {}, {}, {})
    text = _extract_text(content)
    assert "Couldn't open this step: boom. Please refresh and try again." in text


def test_modify_mode_change_only_run_time_has_single_change_and_preserves_saved_values(monkeypatch):
    monkeypatch.setattr(onboarding, "execute_query", lambda *_args, **_kwargs: pd.DataFrame())
    original_meta = _base_table_meta(schedule_time="16:00", recommended_key=["date", "id"], recommended_key_scope="ALL")
    original_col = _base_col_config()
    original_checks = {
        "DUPLICATE_CHECK": {"enabled": True, "warn": 1, "crit": 2},
        "SCHEMA_CONFORMANCE": {"enabled": True, "warn": None, "crit": None},
        "__cross_column_rules__": [],
    }
    original_baseline = _base_baseline()
    original_config = {
        "table_meta": dict(original_meta),
        "col_config": dict(original_col),
        "table_checks": dict(original_checks),
        "baseline": dict(original_baseline),
    }

    step, updated_meta, kept_col, alert, modal_open, _modal_body, _modal_href = onboarding.next_step1(
        1,
        original_meta["catalog"],
        original_meta["schema"],
        original_meta["table_name"],
        original_meta["layer"],
        original_meta["ingestion_type"],
        original_meta["ingestion_frequency"],
        original_meta["date_column"],
        {"key_advice": {"recommended_key": [], "scope": "ALL"}},
        original_meta["owner_email"],
        original_meta["validation_lag_days"],
        original_meta,
        original_col,
        original_checks,
        original_baseline,
    )
    assert step == 2
    assert modal_open is False
    assert _extract_text(alert) == ""
    assert kept_col == original_col
    assert updated_meta["recommended_key"] == ["date", "id"]
    assert updated_meta["recommended_key_scope"] == "ALL"
    assert updated_meta["schedule_time"] == "02:00"

    step3_next, updated_checks, step3_alert = onboarding.next_step3(
        1,
        [True, True],
        [
            {"type": "ob-tbl-check-enabled", "index": "DUPLICATE_CHECK"},
            {"type": "ob-tbl-check-enabled", "index": "SCHEMA_CONFORMANCE"},
        ],
        [1],
        [{"type": "ob-tbl-check-warn", "index": "DUPLICATE_CHECK"}],
        [2],
        [{"type": "ob-tbl-check-crit", "index": "DUPLICATE_CHECK"}],
        [],
        [],
        [],
        [],
        [],
        [],
        [],
        [],
        [],
        original_checks,
        updated_meta,
        kept_col,
    )
    assert step3_next == 4
    assert _extract_text(step3_alert) == ""
    assert updated_checks["DUPLICATE_CHECK"]["crit"] == 2
    assert updated_checks["SCHEMA_CONFORMANCE"]["warn"] is None
    assert updated_checks["SCHEMA_CONFORMANCE"]["crit"] is None

    updated_meta = dict(updated_meta)
    updated_meta["schedule_time"] = "16:50"
    after_snapshot = build_config_snapshot(updated_meta, original_col, updated_checks, original_baseline)
    before_snapshot = build_config_snapshot(original_meta, original_col, original_checks, original_baseline)
    changes = build_changes_summary_list(before_snapshot, after_snapshot)
    schedule_changes = [c for c in changes if c.get("area") == "table_settings"]
    fields = {c.get("field") for c in schedule_changes}
    # The saved legacy config (Asia/Kolkata) is replaced by the fixed America/New_York schedule.
    assert fields == {"schedule_frequency", "schedule_days", "schedule_time", "schedule_timezone"}
    time_change = next(c for c in schedule_changes if c.get("field") == "schedule_time")
    assert time_change["old"] == "16:00"
    assert time_change["new"] == "16:50"
    assert updated_meta["recommended_key"] == ["date", "id"]
    assert updated_checks["DUPLICATE_CHECK"]["crit"] == 2


def test_saved_key_survives_empty_ai_suggestion(monkeypatch):
    monkeypatch.setattr(onboarding, "execute_query", lambda *_args, **_kwargs: pd.DataFrame())
    meta = _base_table_meta(recommended_key=["date", "id"], recommended_key_scope="ALL")
    step, new_meta, _col, _alert, _open, _body, _href = onboarding.next_step1(
        1,
        meta["catalog"],
        meta["schema"],
        meta["table_name"],
        meta["layer"],
        meta["ingestion_type"],
        meta["ingestion_frequency"],
        meta["date_column"],
        {"key_advice": {"recommended_key": []}},
        meta["owner_email"],
        meta["validation_lag_days"],
        meta,
        _base_col_config(),
        _base_table_checks(),
        _base_baseline(),
    )
    assert step == 2
    assert new_meta["recommended_key"] == ["date", "id"]


def test_step3_prefills_saved_duplicate_check_critical():
    step3 = onboarding.build_step3(
        {
            "DUPLICATE_CHECK": {"enabled": True, "warn": 1, "crit": 2},
            "__cross_column_rules__": [],
        },
        _base_table_meta(),
        _base_col_config(),
    )
    crit_input = _find_component(step3, {"type": "ob-tbl-check-crit", "index": "DUPLICATE_CHECK"})
    assert crit_input is not None
    assert crit_input.value == 2


def test_step2_keeps_saved_checks_and_thresholds_without_user_change():
    table_meta = _base_table_meta()
    col_config = {
        "id": {
            "dtype": "STRING",
            "nullable": False,
            "enabled": True,
            "is_complex": False,
            "checks": ["NULL_SPIKE"],
            "checks_source": "saved",
            "warn_threshold": 3,
            "crit_threshold": 7,
            "check_parameters": {},
            "profile_excluded_checks": [],
            "step1_date_column": "__START_AT",
        }
    }
    step, updated_col, alert = onboarding.next_step2(
        1,
        [True],
        [{"type": "ob-col-enabled", "index": "id"}],
        [["NULL_SPIKE"]],
        [3],
        [7],
        col_config,
        table_meta,
    )
    assert step == 3
    assert _extract_text(alert) == ""
    assert updated_col["id"]["checks"] == ["NULL_SPIKE"]
    assert updated_col["id"]["warn_threshold"] == 3
    assert updated_col["id"]["crit_threshold"] == 7


def test_column_off_before_and_after_with_stale_checks_has_no_change():
    col_before = {
        "id": {
            "dtype": "STRING",
            "nullable": True,
            "enabled": False,
            "is_complex": False,
            "checks": ["NULL_SPIKE", "CARDINALITY_DRIFT"],
            "warn_threshold": 5,
            "crit_threshold": 10,
        }
    }
    col_after = {
        "id": {
            "dtype": "STRING",
            "nullable": True,
            "enabled": False,
            "is_complex": False,
            "checks": [],
            "warn_threshold": None,
            "crit_threshold": None,
        }
    }
    before = build_config_snapshot(_base_table_meta(), col_before, _base_table_checks(), _base_baseline())
    after = build_config_snapshot(_base_table_meta(), col_after, _base_table_checks(), _base_baseline())
    changes = [c for c in build_changes_summary_list(before, after) if c.get("area") == "columns"]
    assert changes == []


def test_nan_and_none_are_treated_as_equal_empty():
    checks_before = {
        "DUPLICATE_CHECK": {"enabled": True, "warn": math.nan, "crit": None},
        "__cross_column_rules__": [],
    }
    checks_after = {
        "DUPLICATE_CHECK": {"enabled": True, "warn": None, "crit": ""},
        "__cross_column_rules__": [],
    }
    before = build_config_snapshot(_base_table_meta(), _base_col_config(), checks_before, _base_baseline())
    after = build_config_snapshot(_base_table_meta(), _base_col_config(), checks_after, _base_baseline())
    changes = [c for c in build_changes_summary_list(before, after) if c.get("area") == "table_checks"]
    assert changes == []
