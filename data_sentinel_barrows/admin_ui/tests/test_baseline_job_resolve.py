from pathlib import Path
import sys

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from admin_ui.utils.baseline_job import resolve_baseline_job_id, resolve_job_id


class _FakeResponse:
    def __init__(self, payload, status_code=200, text=""):
        self._payload = payload
        self.status_code = status_code
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


def test_resolve_uses_numeric_job_id(monkeypatch):
    monkeypatch.setenv("BASELINE_JOB_ID", "123")
    monkeypatch.delenv("BASELINE_JOB_NAME", raising=False)

    job_id, source = resolve_baseline_job_id("https://example", "token")
    assert job_id == 123
    assert source == "BASELINE_JOB_ID"


def test_resolve_job_id_generic_uses_explicit_env_id(monkeypatch):
    monkeypatch.setenv("VALIDATION_JOB_ID", "789")
    monkeypatch.setenv("VALIDATION_JOB_NAME", "agent1-validation")

    job_id, source = resolve_job_id(
        host="https://example",
        token="token",
        env_id_var="VALIDATION_JOB_ID",
        env_name_var="VALIDATION_JOB_NAME",
        default_name="agent1-validation",
    )
    assert job_id == 789
    assert source == "VALIDATION_JOB_ID"


def test_resolve_rejects_non_numeric_job_id(monkeypatch):
    monkeypatch.setenv("BASELINE_JOB_ID", "abc")
    monkeypatch.delenv("BASELINE_JOB_NAME", raising=False)

    job_id, source = resolve_baseline_job_id("https://example", "token")
    assert job_id is None
    assert "numeric Databricks job ID" in source


def test_resolve_finds_single_job_by_name(monkeypatch):
    monkeypatch.delenv("BASELINE_JOB_ID", raising=False)
    monkeypatch.setenv("BASELINE_JOB_NAME", "agent1-baseline-computation")

    def fake_get(url, headers, params, timeout):
        assert params["name"] == "agent1-baseline-computation"
        return _FakeResponse(
            {
                "jobs": [
                    {
                        "job_id": 456,
                        "settings": {"name": "agent1-baseline-computation"},
                    }
                ],
                "has_more": False,
            }
        )

    monkeypatch.setattr("admin_ui.utils.baseline_job.requests.get", fake_get)
    job_id, source = resolve_baseline_job_id("https://example", "token")
    assert job_id == 456
    assert source == "BASELINE_JOB_NAME=agent1-baseline-computation"


def test_resolve_returns_not_found_when_no_matching_job(monkeypatch):
    monkeypatch.delenv("BASELINE_JOB_ID", raising=False)
    monkeypatch.setenv("BASELINE_JOB_NAME", "agent1-baseline-computation")

    monkeypatch.setattr(
        "admin_ui.utils.baseline_job.requests.get",
        lambda *args, **kwargs: _FakeResponse({"jobs": [], "has_more": False}),
    )
    job_id, source = resolve_baseline_job_id("https://example", "token")
    assert job_id is None
    assert "no Databricks job named" in source


def test_resolve_returns_error_when_duplicate_job_names(monkeypatch):
    monkeypatch.delenv("BASELINE_JOB_ID", raising=False)
    monkeypatch.setenv("BASELINE_JOB_NAME", "agent1-baseline-computation")

    monkeypatch.setattr(
        "admin_ui.utils.baseline_job.requests.get",
        lambda *args, **kwargs: _FakeResponse(
            {
                "jobs": [
                    {"job_id": 101, "settings": {"name": "agent1-baseline-computation"}},
                    {"job_id": 202, "settings": {"name": "agent1-baseline-computation"}},
                ],
                "has_more": False,
            }
        ),
    )
    job_id, source = resolve_baseline_job_id("https://example", "token")
    assert job_id is None
    assert "Multiple Databricks jobs" in source


def test_resolve_paginates_when_has_more(monkeypatch):
    monkeypatch.delenv("BASELINE_JOB_ID", raising=False)
    monkeypatch.setenv("BASELINE_JOB_NAME", "agent1-baseline-computation")
    calls = []

    def fake_get(url, headers, params, timeout):
        calls.append(params["offset"])
        if params["offset"] == 0:
            return _FakeResponse({"jobs": [], "has_more": True})
        return _FakeResponse(
            {
                "jobs": [
                    {"job_id": 888, "settings": {"name": "agent1-baseline-computation"}},
                ],
                "has_more": False,
            }
        )

    monkeypatch.setattr("admin_ui.utils.baseline_job.requests.get", fake_get)
    job_id, source = resolve_baseline_job_id("https://example", "token")
    assert job_id == 888
    assert source == "BASELINE_JOB_NAME=agent1-baseline-computation"
    assert calls == [0, 100]


def test_step_e_job_missing_marks_error_without_raising(monkeypatch):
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

    class _Conn:
        def close(self):
            return None

    monkeypatch.setattr(onboarding, "get_connection", lambda: _Conn())
    monkeypatch.setattr(onboarding, "execute_query", lambda *args, **kwargs: pd.DataFrame())
    monkeypatch.setattr(onboarding, "execute_write", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        onboarding,
        "_resolve_cached_baseline_job_id",
        lambda host, token, force_refresh=False: (
            None,
            "Baseline job not found: no Databricks job named 'agent1-baseline-computation'. Create it from jobs/agent1_baseline_job.json or set BASELINE_JOB_ID.",
        ),
    )
    monkeypatch.setattr(
        onboarding.requests,
        "post",
        lambda *args, **kwargs: pytest.fail("run-now should not be called when job id is missing"),
    )
    monkeypatch.setenv("DATABRICKS_HOST", "adb.example.net")
    monkeypatch.setenv("DATABRICKS_TOKEN", "dummy-token")

    table_meta = {
        "catalog": "learning_dev",
        "schema": "s819534",
        "table_name": "bronze_barrows_campaign",
        "ingestion_type": "FILE",
        "layer": "BRONZE",
        "ingestion_frequency": "DAILY",
        "date_column": "__START_AT",
    }
    results = onboarding._run_onboarding(
        table_meta=table_meta,
        col_config={},
        table_checks={},
        baseline={"mode": "AUTOMATIC", "window_start": "2026-10-15", "window_end": "2026-11-14"},
    )
    baseline_step = [s for s in results["steps"] if s.get("label") == "Baseline computation"][-1]
    assert baseline_step["state"] == "error"
    assert "Baseline job not found" in str(baseline_step["detail"])
    assert results["done"] is True


def test_step5_renders_in_dash_app():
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
    step5 = onboarding.build_step5(
        table_meta=table_meta,
        col_config={},
        table_checks={},
        baseline={"mode": "AUTOMATIC", "window_start": "2026-10-15", "window_end": "2026-11-14"},
    )
    assert isinstance(step5, html.Div)
