from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from admin_ui.utils.baseline_job import resolve_baseline_job_id


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


def test_resolve_baseline_job_id_uses_explicit_env_value(monkeypatch):
    monkeypatch.setenv("BASELINE_JOB_ID", "12345")
    monkeypatch.delenv("BASELINE_JOB_NAME", raising=False)

    job_id, source = resolve_baseline_job_id("https://example", "token")
    assert job_id == 12345
    assert source == "BASELINE_JOB_ID"


def test_resolve_baseline_job_id_rejects_non_numeric_env_value(monkeypatch):
    monkeypatch.setenv("BASELINE_JOB_ID", "abc")
    monkeypatch.delenv("BASELINE_JOB_NAME", raising=False)

    job_id, detail = resolve_baseline_job_id("https://example", "token")
    assert job_id is None
    assert detail == "BASELINE_JOB_ID must be a numeric Databricks job ID."


def test_resolve_baseline_job_id_falls_back_to_job_name_lookup(monkeypatch):
    monkeypatch.delenv("BASELINE_JOB_ID", raising=False)
    monkeypatch.setenv("BASELINE_JOB_NAME", "agent1-baseline-computation")

    def fake_get(url, headers, params, timeout):
        assert url.endswith("/api/2.1/jobs/list")
        assert params["name"] == "agent1-baseline-computation"
        return _FakeResponse({
            "jobs": [
                {"job_id": 999, "settings": {"name": "agent1-baseline-computation"}},
            ],
            "has_more": False,
        })

    monkeypatch.setattr("admin_ui.utils.baseline_job.requests.get", fake_get)
    job_id, source = resolve_baseline_job_id("https://example", "token")
    assert job_id == 999
    assert source == "BASELINE_JOB_NAME=agent1-baseline-computation"
