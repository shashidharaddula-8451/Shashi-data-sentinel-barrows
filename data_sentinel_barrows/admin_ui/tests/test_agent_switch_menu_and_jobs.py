"""Menu visibility and schedule pause/resume that follow the per-domain agent switches."""
import json

from common.agent_domains import latest_settings
from utils import agent_domain_state as ads

BARROWS = "comms_media_prd.exposure_data_asset.bronze_barrows_campaign"
DEMO = "learning_dev.s819534.uc1_raw_store_transactions"


def _state(off):
    """off = [(domain, agent)] switched off."""
    st = ads._empty_state()
    st.update(
        ready=True,
        domains=[
            {"domain_name": "barrows", "table_patterns": json.dumps(["comms_media_prd.exposure_data_asset.*barrows*"]), "is_active": True},
            {"domain_name": "demo", "table_patterns": json.dumps(["learning_dev.s819534.*"]), "is_active": True},
        ],
        settings=latest_settings([
            {"domain_name": d, "agent_key": a, "is_enabled": False, "changed_timestamp": "2026-12-08T10:00:00"} for d, a in off
        ]),
        tables={"VALIDATION": [BARROWS, DEMO], "RECONCILIATION": [BARROWS, DEMO],
                "TRANSFORMATION_REVIEW": [BARROWS], "KPI_ASSURANCE": [DEMO]},
    )
    return st


def test_domain_scope_shows_only_agents_switched_on_for_that_domain():
    st = _state([("barrows", "RECONCILIATION"), ("barrows", "KPI_ASSURANCE")])
    assert ads.visible_agents("barrows", st) == ["VALIDATION", "TRANSFORMATION_REVIEW"]
    assert ads.visible_agents("demo", st) == ads.AGENT_KEYS


def test_all_domains_hides_an_agent_only_when_off_everywhere():
    st = _state([("barrows", "KPI_ASSURANCE")])
    assert "KPI_ASSURANCE" in ads.visible_agents("ALL", st)          # still on for demo
    st = _state([("barrows", "KPI_ASSURANCE"), ("demo", "KPI_ASSURANCE")])
    assert "KPI_ASSURANCE" not in ads.visible_agents(None, st)
    assert "VALIDATION" in ads.visible_agents(None, st)


def test_agent_with_tables_outside_every_domain_stays_visible():
    st = _state([("barrows", "VALIDATION"), ("demo", "VALIDATION")])
    st["tables"]["VALIDATION"].append("other_catalog.s.t")  # belongs to no domain, always runs
    assert "VALIDATION" in ads.visible_agents(None, st)


def test_fails_open_when_settings_unreadable():
    st = ads._empty_state()
    assert ads.visible_agents("barrows", st) == ads.AGENT_KEYS


class _Resp:
    def __init__(self, data=None):
        self._d = data or {}

    def raise_for_status(self):
        pass

    def json(self):
        return self._d


def _fake_api(monkeypatch, jobs):
    """jobs: {name: settings}. Records every update body."""
    calls = []
    monkeypatch.setenv("DATABRICKS_HOST", "https://example.azuredatabricks.net")
    monkeypatch.setenv("DATABRICKS_TOKEN", "x")

    def get(url, headers=None, params=None, timeout=None):
        name = (params or {}).get("name")
        if name in jobs:
            return _Resp({"jobs": [{"job_id": abs(hash(name)) % 1000, "settings": {"name": name, **jobs[name]}}]})
        return _Resp({"jobs": []})

    def post(url, headers=None, json=None, timeout=None):
        calls.append(json)
        return _Resp()

    monkeypatch.setattr(ads.requests, "get", get)
    monkeypatch.setattr(ads.requests, "post", post)
    return calls


def _sched(paused):
    return {"schedule": {"quartz_cron_expression": "0 0 2 * * ?", "timezone_id": "America/New_York",
                         "pause_status": "PAUSED" if paused else "UNPAUSED"}}


def test_schedule_paused_when_agent_off_everywhere(monkeypatch):
    calls = _fake_api(monkeypatch, {"agent1-validation": _sched(False), "agent1-baseline-computation": _sched(False)})
    notes = ads.sync_job_schedules(_state([("barrows", "VALIDATION"), ("demo", "VALIDATION")]))
    assert len(calls) == 2 and len(notes) == 2
    for c in calls:
        assert c["new_settings"]["schedule"]["pause_status"] == "PAUSED"
        assert c["new_settings"]["tags"][ads.PAUSED_BY_TAG] == "true"
        assert c["new_settings"]["schedule"]["quartz_cron_expression"] == "0 0 2 * * ?"


def test_schedule_untouched_when_agent_is_off_for_only_one_domain(monkeypatch):
    calls = _fake_api(monkeypatch, {"agent1-validation": _sched(False)})
    assert ads.sync_job_schedules(_state([("barrows", "VALIDATION")])) == []
    assert calls == []


def test_schedule_resumed_only_if_this_app_paused_it(monkeypatch):
    own = {**_sched(True), "tags": {ads.PAUSED_BY_TAG: "true"}}
    manual = _sched(True)  # someone paused it on purpose
    calls = _fake_api(monkeypatch, {"agent1-validation": own, "agent1-baseline-computation": manual})
    ads.sync_job_schedules(_state([]))
    assert len(calls) == 1
    assert calls[0]["new_settings"]["schedule"]["pause_status"] == "UNPAUSED"
    assert calls[0]["fields_to_remove"] == ["tags"]


def test_no_credentials_or_missing_jobs_do_nothing(monkeypatch):
    monkeypatch.delenv("DATABRICKS_TOKEN", raising=False)
    assert ads.sync_job_schedules(_state([("barrows", "VALIDATION"), ("demo", "VALIDATION")])) == []
    calls = _fake_api(monkeypatch, {})
    assert ads.sync_job_schedules(_state([("barrows", "VALIDATION"), ("demo", "VALIDATION")])) == []
    assert calls == []
