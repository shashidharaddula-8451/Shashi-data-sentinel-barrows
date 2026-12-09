from pathlib import Path
import sys

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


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


def test_modify_save_keeps_registered_and_sets_last_modified(monkeypatch):
    _init_dash()
    from admin_ui.pages import onboarding

    class _Conn:
        def close(self):
            return None

    writes = []

    monkeypatch.setattr(onboarding, "get_connection", lambda: _Conn())
    monkeypatch.setattr(onboarding, "execute_query", lambda *args, **kwargs: pd.DataFrame())
    monkeypatch.setattr(
        onboarding,
        "execute_write",
        lambda sql, params=None, **kwargs: writes.append((sql, params or {})),
    )
    monkeypatch.setattr(onboarding, "write_config_change_log", lambda **kwargs: None)
    monkeypatch.setattr(
        onboarding,
        "_resolve_cached_baseline_job_id",
        lambda *_args, **_kwargs: (None, "Baseline job not found"),
    )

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

    onboarding._run_onboarding(
        table_meta=table_meta,
        col_config={},
        table_checks={},
        baseline={"mode": "AUTOMATIC", "window_start": None, "window_end": None, "auto_takeover_date": None},
        original_config={"table_meta": table_meta, "col_config": {}, "table_checks": {}, "baseline": {"mode": "AUTOMATIC", "window_start": None, "window_end": None}},
    )

    registry_updates = [
        (sql, params)
        for sql, params in writes
        if "UPDATE" in sql and "uc1_table_registry_b" in sql
    ]
    assert registry_updates, "Expected registry update SQL during modify save."
    sql, params = registry_updates[0]
    assert "last_modified_timestamp = current_timestamp()" in sql
    assert "registered_timestamp = current_timestamp()" not in sql
    assert "registered_timestamp" not in (params or {})
