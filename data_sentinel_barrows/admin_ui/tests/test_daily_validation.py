from types import SimpleNamespace
from pathlib import Path
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agent1.lib import daily_validation


class _Response:
    def __init__(self, payload=None, error=None):
        self._payload = payload or {}
        self._error = error

    def raise_for_status(self):
        if self._error is not None:
            raise self._error

    def json(self):
        return self._payload


def _base_monkeypatches(monkeypatch):
    monkeypatch.setattr(daily_validation, "_workspace_auth", lambda _dbutils: ("https://ws", "tok"))
    monkeypatch.setattr(daily_validation, "_resolve_job_id", lambda *_a, **_k: 777)
    monkeypatch.setattr(daily_validation, "_current_run_id", lambda _dbutils: "pipe-123")
    monkeypatch.setattr(daily_validation, "_already_validated", lambda *_a, **_k: False)
    monkeypatch.setattr(daily_validation, "_has_active_manual_run_for_date", lambda *_a, **_k: False)


def test_run_validations_reads_validate_task_output(monkeypatch):
    _base_monkeypatches(monkeypatch)
    monkeypatch.setattr(
        daily_validation,
        "_job_parameter_names",
        lambda *_a, **_k: {
            "catalog",
            "schema",
            "fqn",
            "business_date",
            "trigger_source",
            "run_type",
            "pipeline_run_id",
            "send_alerts",
        },
    )
    monkeypatch.setattr(
        daily_validation,
        "_wait_for_run",
        lambda *_a, **_k: {
            "state": {"result_state": "SUCCESS"},
            "tasks": [
                {"task_key": "ensure_baseline", "run_id": 1001},
                {"task_key": "validate", "run_id": 1002},
                {"task_key": "ai_summary", "run_id": 1003},
            ],
        },
    )

    calls = {"get_output_run_ids": []}

    def fake_post(url, headers=None, json=None, timeout=None):
        del url, headers, json, timeout
        return _Response({"run_id": 9001})

    def fake_get(url, headers=None, params=None, timeout=None):
        del headers, timeout
        if url.endswith("/api/2.1/jobs/runs/get-output"):
            calls["get_output_run_ids"].append(int(params["run_id"]))
            return _Response({"notebook_output": {"result": "{\"validation_run_id\":\"vr-1\"}"}})
        raise AssertionError(f"Unexpected GET call: {url}")

    monkeypatch.setattr(daily_validation.requests, "post", fake_post)
    monkeypatch.setattr(daily_validation.requests, "get", fake_get)

    summary = daily_validation.run_validations_for_plan(
        spark=object(),
        dbutils=SimpleNamespace(),
        catalog="learning_dev",
        schema="s819534",
        plan=[{"fully_qualified_name": "learning_dev.s819534.tbl", "validation_date": "2026-11-29"}],
    )

    assert calls["get_output_run_ids"] == [1002]
    assert summary["run_ids"] == ["vr-1"]
    assert summary["failures"] == []


def test_run_validations_uses_table_lookup_when_output_read_fails(monkeypatch):
    _base_monkeypatches(monkeypatch)
    monkeypatch.setattr(
        daily_validation,
        "_job_parameter_names",
        lambda *_a, **_k: {
            "catalog",
            "schema",
            "fqn",
            "business_date",
            "trigger_source",
            "run_type",
            "pipeline_run_id",
            "send_alerts",
        },
    )
    monkeypatch.setattr(
        daily_validation,
        "_wait_for_run",
        lambda *_a, **_k: {
            "state": {"result_state": "SUCCESS"},
            "tasks": [{"task_key": "validate", "run_id": 2002}],
        },
    )
    monkeypatch.setattr(daily_validation, "_lookup_latest_validation_run_id", lambda *_a, **_k: "vr-fallback")

    def fake_post(url, headers=None, json=None, timeout=None):
        del url, headers, json, timeout
        return _Response({"run_id": 9002})

    def fake_get(url, headers=None, params=None, timeout=None):
        del url, headers, params, timeout
        return _Response(error=RuntimeError("cannot read output"))

    monkeypatch.setattr(daily_validation.requests, "post", fake_post)
    monkeypatch.setattr(daily_validation.requests, "get", fake_get)

    summary = daily_validation.run_validations_for_plan(
        spark=object(),
        dbutils=SimpleNamespace(),
        catalog="learning_dev",
        schema="s819534",
        plan=[{"fully_qualified_name": "learning_dev.s819534.tbl", "validation_date": "2026-11-29"}],
    )

    assert summary["failures"] == []
    assert summary["run_ids"] == ["vr-fallback"]
    assert summary["executed"][0]["validation_run_id"] == "vr-fallback"


def test_run_validations_sends_only_job_defined_parameters(monkeypatch):
    _base_monkeypatches(monkeypatch)
    monkeypatch.setattr(
        daily_validation,
        "_job_parameter_names",
        lambda *_a, **_k: {"catalog", "schema", "fqn", "business_date"},
    )
    monkeypatch.setattr(
        daily_validation,
        "_wait_for_run",
        lambda *_a, **_k: {"state": {"result_state": "SUCCESS"}, "tasks": [{"task_key": "validate", "run_id": 3002}]},
    )
    monkeypatch.setattr(daily_validation, "_fetch_notebook_output", lambda *_a, **_k: {"validation_run_id": "vr-3"})

    posted = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        del url, headers, timeout
        posted["payload"] = json
        return _Response({"run_id": 9003})

    monkeypatch.setattr(daily_validation.requests, "post", fake_post)

    summary = daily_validation.run_validations_for_plan(
        spark=object(),
        dbutils=SimpleNamespace(),
        catalog="learning_dev",
        schema="s819534",
        plan=[{"fully_qualified_name": "learning_dev.s819534.tbl", "validation_date": "2026-11-29"}],
    )

    assert summary["failures"] == []
    sent = posted["payload"]["job_parameters"]
    assert set(sent.keys()) == {"catalog", "schema", "fqn", "business_date"}


def test_build_validation_plan_only_includes_due_tables(monkeypatch):
    monkeypatch.setattr(
        daily_validation,
        "load_active_daily_tables",
        lambda *_a, **_k: [
            {
                "fully_qualified_name": "learning_dev.s819534.tbl_due",
                "validation_lag_days": 1,
                "schedule_enabled": True,
                "schedule_frequency": "DAILY",
                "schedule_days": "[]",
                "schedule_time": "12:00",
                "schedule_timezone": "Asia/Kolkata",
                "schedule_catchup_days": 2,
                "schedule_notify_on": "FAILURES_ONLY",
            },
            {
                "fully_qualified_name": "learning_dev.s819534.tbl_not_due",
                "validation_lag_days": 1,
                "schedule_enabled": True,
                "schedule_frequency": "DAILY",
                "schedule_days": "[]",
                "schedule_time": "13:00",
                "schedule_timezone": "Asia/Kolkata",
                "schedule_catchup_days": 2,
                "schedule_notify_on": "FAILURES_ONLY",
            },
        ],
    )
    monkeypatch.setattr(daily_validation, "_successful_dates", lambda *_a, **_k: set())

    plan = daily_validation.build_validation_plan(
        spark=object(),
        catalog="learning_dev",
        schema="s819534",
        validation_date_override="",
        now_ist=datetime(2026, 11, 30, 2, 5, tzinfo=ZoneInfo("America/New_York")),
    )

    assert [it["fully_qualified_name"] for it in plan] == [
        "learning_dev.s819534.tbl_due",
        "learning_dev.s819534.tbl_not_due",
    ]
    assert [it["validation_date"] for it in plan] == ["2026-11-29", "2026-11-29"]
    assert plan[-1]["reason"] == "target"


def test_build_validation_plan_second_run_same_hour_skips_already_validated(monkeypatch):
    monkeypatch.setattr(
        daily_validation,
        "load_active_daily_tables",
        lambda *_a, **_k: [
            {
                "fully_qualified_name": "learning_dev.s819534.tbl_due",
                "validation_lag_days": 1,
                "schedule_enabled": True,
                "schedule_frequency": "DAILY",
                "schedule_days": "[]",
                "schedule_time": "12:00",
                "schedule_timezone": "Asia/Kolkata",
                "schedule_catchup_days": 0,
                "schedule_notify_on": "FAILURES_ONLY",
            }
        ],
    )
    state = {"calls": 0}

    def fake_successful_dates(*_a, **_k):
        state["calls"] += 1
        if state["calls"] == 1:
            return set()
        return {datetime(2026, 11, 29).date()}

    monkeypatch.setattr(daily_validation, "_successful_dates", fake_successful_dates)
    now = datetime(2026, 11, 30, 2, 5, tzinfo=ZoneInfo("America/New_York"))

    first_plan = daily_validation.build_validation_plan(
        spark=object(),
        catalog="learning_dev",
        schema="s819534",
        validation_date_override="",
        now_ist=now,
    )
    second_plan = daily_validation.build_validation_plan(
        spark=object(),
        catalog="learning_dev",
        schema="s819534",
        validation_date_override="",
        now_ist=now,
    )

    assert len(first_plan) == 1
    assert first_plan[0]["validation_date"] == "2026-11-29"
    assert second_plan == []


def test_run_validations_disable_alerts_when_notify_none(monkeypatch):
    _base_monkeypatches(monkeypatch)
    monkeypatch.setattr(
        daily_validation,
        "_job_parameter_names",
        lambda *_a, **_k: {
            "catalog",
            "schema",
            "fqn",
            "business_date",
            "trigger_source",
            "run_type",
            "pipeline_run_id",
            "send_alerts",
        },
    )
    monkeypatch.setattr(
        daily_validation,
        "_wait_for_run",
        lambda *_a, **_k: {"state": {"result_state": "SUCCESS"}, "tasks": [{"task_key": "validate", "run_id": 3002}]},
    )
    monkeypatch.setattr(daily_validation, "_fetch_notebook_output", lambda *_a, **_k: {"validation_run_id": "vr-3"})

    posted = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        del url, headers, timeout
        posted["payload"] = json
        return _Response({"run_id": 9003})

    monkeypatch.setattr(daily_validation.requests, "post", fake_post)

    summary = daily_validation.run_validations_for_plan(
        spark=object(),
        dbutils=SimpleNamespace(),
        catalog="learning_dev",
        schema="s819534",
        plan=[
            {
                "fully_qualified_name": "learning_dev.s819534.tbl",
                "validation_date": "2026-11-29",
                "schedule_notify_on": "NONE",
            }
        ],
    )

    assert summary["failures"] == []
    sent = posted["payload"]["job_parameters"]
    assert sent["send_alerts"] == "false"

