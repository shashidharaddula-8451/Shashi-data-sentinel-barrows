from pathlib import Path
import importlib
import sys

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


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


def _import_page():
    dash = pytest.importorskip("dash")
    dbc = pytest.importorskip("dash_bootstrap_components")
    dash.Dash(
        __name__,
        use_pages=True,
        pages_folder="",
        suppress_callback_exceptions=True,
        external_stylesheets=[dbc.themes.BOOTSTRAP],
    )
    return importlib.import_module("admin_ui.pages.validations_results")


def test_extract_range_iterations_resolves_children_from_runs_list(monkeypatch):
    page = _import_page()

    parent_run_id = 584651429848478
    for_each_task_run_id = 910000001
    parent_start_ms = 1764373920000
    fqn = "comms_media_prd.exposure_data_asset.bronze_barrows_placement"
    expected_dates = ["2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13"]
    expected_run_ids = {
        "2026-11-10": 70010,
        "2026-11-11": 70011,
        "2026-11-12": 70012,
        "2026-11-13": 70013,
    }

    def fake_get(url, headers, params, timeout):
        assert timeout == 30
        if url.endswith("/api/2.1/jobs/runs/get"):
            run_id = int(params["run_id"])
            if run_id == for_each_task_run_id:
                return _FakeResponse(
                    {
                        "run_id": for_each_task_run_id,
                        "iterations": [
                            {
                                "run_id": expected_run_ids["2026-11-10"],
                                "input": "{{input}}",
                                "job_parameters": [
                                    {"name": "business_date", "value": "{{input}}"},
                                    {"name": "fqn", "value": fqn},
                                ],
                                "state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"},
                            },
                            {
                                "run_id": expected_run_ids["2026-11-11"],
                                "input": "{{input}}",
                                "job_parameters": [
                                    {"name": "business_date", "value": "{{input}}"},
                                    {"name": "fqn", "value": fqn},
                                ],
                                "state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"},
                            },
                            {
                                "run_id": expected_run_ids["2026-11-12"],
                                "input": "{{input}}",
                                "job_parameters": [
                                    {"name": "business_date", "value": "{{input}}"},
                                    {"name": "fqn", "value": fqn},
                                ],
                                "state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"},
                            },
                            {
                                "run_id": expected_run_ids["2026-11-13"],
                                "input": "{{input}}",
                                "job_parameters": [
                                    {"name": "business_date", "value": "{{input}}"},
                                    {"name": "fqn", "value": fqn},
                                ],
                                "state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"},
                            },
                        ],
                    }
                )
            if run_id in expected_run_ids.values():
                return _FakeResponse(
                    {
                        "run_id": run_id,
                        "state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"},
                        "tasks": [
                            {
                                "task_key": "validate",
                                "state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"},
                            }
                        ],
                    }
                )
            return _FakeResponse({"run_id": run_id, "state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"}})

        if url.endswith("/api/2.1/jobs/runs/list"):
            assert int(params["limit"]) == 25
            return _FakeResponse(
                {
                    "runs": [
                        {
                            "run_id": expected_run_ids["2026-11-13"],
                            "start_time": parent_start_ms + 5000,
                            "job_parameters": [
                                {"name": "fqn", "value": fqn.upper()},
                                {"name": "business_date", "value": "2026-11-13"},
                            ],
                            "state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"},
                        },
                        {
                            "run_id": expected_run_ids["2026-11-12"],
                            "start_time": parent_start_ms + 4000,
                            "job_parameters": [
                                {"name": "fqn", "value": fqn},
                                {"name": "business_date", "value": "2026-11-12"},
                            ],
                            "state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"},
                        },
                        {
                            "run_id": expected_run_ids["2026-11-11"],
                            "start_time": parent_start_ms + 3000,
                            "job_parameters": [
                                {"name": "fqn", "value": fqn},
                                {"name": "business_date", "value": "2026-11-11"},
                            ],
                            "state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"},
                        },
                        {
                            "run_id": expected_run_ids["2026-11-10"],
                            "start_time": parent_start_ms + 2000,
                            "job_parameters": [
                                {"name": "fqn", "value": fqn},
                                {"name": "business_date", "value": "2026-11-10"},
                            ],
                            "state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"},
                        },
                    ],
                    "has_more": False,
                }
            )
        raise AssertionError(f"Unexpected URL {url}")

    monkeypatch.setattr(page.requests, "get", fake_get)

    parent_payload = {
        "run_id": parent_run_id,
        "start_time": parent_start_ms,
        "state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"},
        "tasks": [
            {
                "task_key": "validate_each_date",
                "run_id": for_each_task_run_id,
                "for_each_task": {"inputs": "{{job.parameters.dates}}", "task": {"task_key": "validate_one_date"}},
                "iterations": [],
            }
        ],
    }

    iterations, warning = page._extract_range_iterations(
        host="https://example",
        token="token",
        parent_payload=parent_payload,
        expected_dates=expected_dates,
        validation_job_id=123,
        fqn=fqn,
    )

    assert warning == ""
    assert [it["date"] for it in iterations] == expected_dates
    for it in iterations:
        assert page.map_task_state(it.get("life_cycle", ""), it.get("result_state", "")) == "done"
        assert int(it["run_id"]) == expected_run_ids[it["date"]]


def test_extract_run_params_supports_job_parameters_list_defaults():
    page = _import_page()
    params = page._extract_run_params(
        {
            "job_parameters": [
                {"name": "fqn", "value": "x.y.z"},
                {"name": "business_date", "default": "2026-11-10"},
            ]
        }
    )
    assert params["fqn"] == "x.y.z"
    assert params["business_date"] == "2026-11-10"


def test_render_run_tracker_terminal_range_uses_result_rows(monkeypatch):
    page = _import_page()
    monkeypatch.setenv("DATABRICKS_TOKEN", "token")

    parent_start_ms = 1764373920000
    fqn = "comms_media_prd.exposure_data_asset.bronze_barrows_placement"
    expected_dates = ["2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13"]
    expected_run_ids = {
        "2026-11-10": 70010,
        "2026-11-11": 70011,
        "2026-11-12": 70012,
        "2026-11-13": 70013,
    }
    status_map = {
        "2026-11-10": "WARNING",
        "2026-11-11": "PASS",
        "2026-11-12": "WARNING",
        "2026-11-13": "WARNING",
    }

    monkeypatch.setattr(page, "_resolve_validation_jobs", lambda host, token: (123, "x", 456, "y"))

    def fake_execute_query(query, params=None):
        business_date = (params or {}).get("business_date")
        status = status_map.get(str(business_date))
        if status:
            return pd.DataFrame([{"overall_status": status}])
        return pd.DataFrame([])

    monkeypatch.setattr(page, "execute_query", fake_execute_query)

    def fake_get(url, headers, params, timeout):
        if url.endswith("/api/2.1/jobs/runs/get"):
            run_id = int(params["run_id"])
            if run_id == 584651429848478:
                return _FakeResponse(
                    {
                        "run_id": run_id,
                        "start_time": parent_start_ms,
                        "end_time": parent_start_ms + 60_000,
                        "state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"},
                        "tasks": [
                            {
                                "task_key": "validate_each_date",
                                "run_id": 910000001,
                                "for_each_task": {"inputs": "{{job.parameters.dates}}", "task": {"task_key": "validate_one_date"}},
                                "iterations": [],
                            }
                        ],
                    }
                )
            if run_id == 910000001:
                return _FakeResponse(
                    {
                        "run_id": run_id,
                        "iterations": [
                            {
                                "run_id": expected_run_ids[d],
                                "input": "{{input}}",
                                "job_parameters": [{"name": "business_date", "value": "{{input}}"}],
                                "state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"},
                            }
                            for d in expected_dates
                        ],
                    }
                )
            return _FakeResponse(
                {
                    "run_id": run_id,
                    "state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"},
                    "tasks": [{"task_key": "validate", "state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"}}],
                }
            )
        if url.endswith("/api/2.1/jobs/runs/list"):
            return _FakeResponse(
                {
                    "runs": [
                        {
                            "run_id": expected_run_ids[d],
                            "start_time": parent_start_ms + (i + 1) * 1000,
                            "job_parameters": [
                                {"name": "fqn", "value": fqn},
                                {"name": "business_date", "value": d},
                            ],
                            "state": {"life_cycle_state": "TERMINATED", "result_state": "SUCCESS"},
                        }
                        for i, d in enumerate(expected_dates)
                    ],
                    "has_more": False,
                }
            )
        raise AssertionError(f"Unexpected URL {url}")

    monkeypatch.setattr(page.requests, "get", fake_get)

    tracker, disabled, _alerts, _cancel = page.render_run_tracker(
        {
            "mode": "range",
            "run_id": 584651429848478,
            "job_id": 456,
            "host": "https://example",
            "fqn": fqn,
            "dates": expected_dates,
            "started_at_ms": parent_start_ms,
        },
        0,
    )

    assert disabled is True
    header_text = getattr(tracker.children[0], "children", "")
    assert "4 of 4 dates" in str(header_text)
    summary_text = str(getattr(tracker.children[1], "children", ""))
    assert summary_text == "Completed: PASS 1, WARNING 3, CRITICAL 0, FAILED 0"
