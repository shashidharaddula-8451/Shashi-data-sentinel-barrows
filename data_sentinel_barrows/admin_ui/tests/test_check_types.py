import importlib
import pathlib
from datetime import date
import sys
import types

import pytest

ADMIN_UI_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ADMIN_UI_ROOT) not in sys.path:
    sys.path.insert(0, str(ADMIN_UI_ROOT))

# Lightweight stubs so onboarding can be imported in environments
# that do not have Dash/Databricks dependencies installed.
dash_stub = types.ModuleType("dash")

def _dash_component(*args, **kwargs):
    return {"args": args, "kwargs": kwargs}

class _DashNamespace:
    def __getattr__(self, _name):
        return _dash_component

dash_stub.dcc = _DashNamespace()
dash_stub.html = _DashNamespace()
dash_stub.register_page = lambda *args, **kwargs: None
dash_stub.ALL = "ALL"
dash_stub.MATCH = "MATCH"
dash_stub.ctx = types.SimpleNamespace(triggered_id=None)
dash_stub.exceptions = types.SimpleNamespace(PreventUpdate=Exception)
dash_stub.no_update = object()
dash_stub.Input = lambda *args, **kwargs: ("Input", args, kwargs)
dash_stub.Output = lambda *args, **kwargs: ("Output", args, kwargs)
dash_stub.State = lambda *args, **kwargs: ("State", args, kwargs)

def _callback(*args, **kwargs):
    def _decorator(fn):
        return fn
    return _decorator

dash_stub.callback = _callback
sys.modules.setdefault("dash", dash_stub)

dbc_stub = types.ModuleType("dash_bootstrap_components")

def _dbc_component(*args, **kwargs):
    return {"args": args, "kwargs": kwargs}

def _dbc_getattr(_name):
    return _dbc_component

dbc_stub.__getattr__ = _dbc_getattr
sys.modules.setdefault("dash_bootstrap_components", dbc_stub)

dmc_stub = types.ModuleType("dash_mantine_components")
dmc_stub.__getattr__ = _dbc_getattr
sys.modules.setdefault("dash_mantine_components", dmc_stub)

databricks_stub = types.ModuleType("databricks")
databricks_sql_stub = types.ModuleType("databricks.sql")
databricks_stub.sql = databricks_sql_stub
sys.modules.setdefault("databricks", databricks_stub)
sys.modules.setdefault("databricks.sql", databricks_sql_stub)

pandas_stub = types.ModuleType("pandas")
pandas_stub.DataFrame = object
sys.modules.setdefault("pandas", pandas_stub)

onboarding = importlib.import_module("pages.onboarding")
settings = importlib.import_module("config.settings")


@pytest.mark.parametrize(
    "dtype,column_name,expected",
    [
        # no profile: text-like strings may be category or free text
        ("STRING", "name", ["NULL_SPIKE", "CATEGORICAL_DOMAIN", "CARDINALITY_DRIFT", "FORMAT_PATTERN"]),
        ("STRING", "id", ["NULL_SPIKE", "CARDINALITY_DRIFT", "REFERENTIAL_INTEGRITY", "FORMAT_PATTERN"]),
        ("STRING", "partnerId", ["NULL_SPIKE", "CARDINALITY_DRIFT", "REFERENTIAL_INTEGRITY", "FORMAT_PATTERN"]),
        ("DOUBLE", "budget", ["NULL_SPIKE", "NUMERIC_RANGE", "DISTRIBUTION_DRIFT", "CROSS_COLUMN_CONSISTENCY"]),
        # numeric ids never get range / distribution / format checks
        ("BIGINT", "accounts.items.id", ["NULL_SPIKE", "CARDINALITY_DRIFT", "REFERENTIAL_INTEGRITY"]),
        ("INT", "stores.selected.items.id", ["NULL_SPIKE", "CARDINALITY_DRIFT", "REFERENTIAL_INTEGRITY"]),
        ("INT", "tickets.items", ["NULL_SPIKE", "NUMERIC_RANGE", "DISTRIBUTION_DRIFT", "CROSS_COLUMN_CONSISTENCY"]),
        ("BOOLEAN", "accounts.items.agency.billable", ["NULL_SPIKE", "DISTRIBUTION_DRIFT"]),
        ("TIMESTAMP", "x", ["NULL_SPIKE", "DATE_VALIDITY", "CROSS_COLUMN_CONSISTENCY"]),
        ("ARRAY<STRUCT<id:BIGINT>>", "accounts", ["NULL_SPIKE"]),
    ],
)
def test_get_available_checks_for_dtype(dtype, column_name, expected):
    actual = onboarding.get_available_checks_for_dtype(dtype, column_name)
    assert actual == expected


def test_decimal_has_numeric_range_not_format_pattern():
    checks = onboarding.get_available_checks_for_dtype("DOUBLE", "budget")
    assert "NUMERIC_RANGE" in checks
    assert "FORMAT_PATTERN" not in checks


def test_bigint_id_has_no_numeric_range():
    checks = onboarding.get_available_checks_for_dtype("BIGINT", "accounts.items.id")
    assert "NUMERIC_RANGE" not in checks
    assert "FORMAT_PATTERN" not in checks


def test_int_id_defaults_exclude_numeric_and_distribution():
    defaults = onboarding.get_default_checks_for_dtype("INT", "id")
    assert "NUMERIC_RANGE" not in defaults
    assert "DISTRIBUTION_DRIFT" not in defaults


def test_nothing_is_coming_soon():
    assert not onboarding.COMING_SOON_CHECKS


def test_every_offered_table_check_has_a_unit():
    for chk in onboarding.TABLE_CHECK_TYPES:
        assert chk.get("unit") is not None
        assert chk.get("unit_code")


def test_table_check_threshold_validation():
    ok = {"VOLUME_ANOMALY": {"enabled": True, "warn": 20, "crit": 50}}
    assert onboarding._validate_table_check_thresholds(ok) == []
    bad_order = {"VOLUME_ANOMALY": {"enabled": True, "warn": 60, "crit": 50}}
    assert onboarding._validate_table_check_thresholds(bad_order)
    blank = {"VOLUME_ANOMALY": {"enabled": True, "warn": None, "crit": 50}}
    assert onboarding._validate_table_check_thresholds(blank)
    off = {"VOLUME_ANOMALY": {"enabled": False, "warn": None, "crit": None}}
    assert onboarding._validate_table_check_thresholds(off) == []
    no_thr = {"SCHEMA_DRIFT": {"enabled": True, "warn": None, "crit": None}}
    assert onboarding._validate_table_check_thresholds(no_thr) == []


def test_step1_defaults():
    assert onboarding.DEFAULT_ONBOARD_CATALOG == "comms_media_prd"
    assert onboarding.DEFAULT_ONBOARD_SCHEMA == "exposure_data_asset"
    assert onboarding.DEFAULT_ONBOARD_LAYER == "BRONZE"
    assert onboarding.DEFAULT_ONBOARD_INGESTION == "FILE"
    assert onboarding.DEFAULT_ONBOARD_FREQUENCY == "DAILY"


# ── Schedules belong to the platform: no schedule step, no per-table jobs ─

class _NS:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _FakeJobsApi:
    """Just enough of the Databricks client: jobs.get / list / run_now, workspace.get_status, jobs/create."""
    def __init__(self):
        self.runs, self.created, self.jobs, self.missing_notebooks = [], [], {}, set()
        self.next_id = 5000
        self.jobs_api = self
        self.workspace = _NS(get_status=self._get_status)
        self.api_client = _NS(do=self._do)

    @property
    def jobs(self_):          # w.jobs is the fake itself
        return self_

    @jobs.setter
    def jobs(self_, value):
        self_._jobs = value

    def get(self, job_id):
        if int(job_id) not in self._jobs:
            raise RuntimeError(f"Job {job_id} does not exist.")
        return _NS(job_id=int(job_id))

    def list(self, name=None):
        return [_NS(job_id=i, settings=_NS(name=b["name"])) for i, b in self._jobs.items() if b["name"] == name]

    def run_now(self, job_id, job_parameters):
        self.runs.append((job_id, job_parameters))
        return _NS(run_id=777)

    def _get_status(self, path):
        if path in self.missing_notebooks:
            raise RuntimeError("RESOURCE_DOES_NOT_EXIST")
        return _NS(path=path)

    def _do(self, method, url, body=None):
        assert (method, url) == ("POST", "/api/2.1/jobs/create")
        self.next_id += 1
        self._jobs[self.next_id] = body
        self.created.append(body)
        return {"job_id": self.next_id}


@pytest.fixture
def fake_jobs(monkeypatch):
    api = _FakeJobsApi()
    monkeypatch.setattr(onboarding, "_workspace_client_pat", lambda: api)
    monkeypatch.delenv("DS_AGENT1_BASELINE_JOB_ID", raising=False)
    monkeypatch.delenv("DS_AGENT1_VALIDATION_JOB_ID", raising=False)
    from db import connection as agent1_jobs
    agent1_jobs._cache.clear()
    monkeypatch.setattr(onboarding, "DATABRICKS_HOST", "adb.example.net")
    return api


TABLE = {"catalog": "c", "schema": "s", "table_name": "t", "fqn": "c.s.t", "owner_email": "me@x.com"}


def test_wizard_has_five_steps_and_no_schedule_step():
    labels = [st["label"] for st in onboarding.STEPS]
    assert labels == ["Table Details", "Column Config", "Table Checks", "Baseline Options", "Review & Confirm"]
    assert [st["num"] for st in onboarding.STEPS] == [1, 2, 3, 4, 5]
    assert onboarding._nav_buttons(4)       # step 4 leads straight to the review
    assert "Schedule" not in _all_text(onboarding._nav_buttons(4))


def test_per_table_job_and_schedule_code_is_gone():
    for name in ("_upsert_table_job", "_table_job_names", "_find_table_job", "_table_job_settings",
                 "_job_summary", "_job_review_line", "_build_quartz_cron", "_build_baseline_cron",
                 "next_step5", "update_schedule_controls"):
        assert not hasattr(onboarding, name), name


def test_a_missing_baseline_job_is_created_and_started_for_this_table_only(fake_jobs):
    baseline = {"baseline_mode": onboarding.BASELINE_MODE_PREVIOUS_MONTH}
    r = onboarding._trigger_agent1_baseline_job(dict(TABLE), baseline, "me@x.com")
    assert r["ok"] and len(fake_jobs.created) == 1
    assert "did not exist, so it was created" in r["job_created_note"]
    job_id = fake_jobs.runs[-1][0]
    params = fake_jobs.runs[-1][1]
    # no dates are sent: the job takes the previous calendar month of the as-of date
    assert params == {"run_mode": "INITIAL", "table_filter": "c.s.t", "as_of_date": str(onboarding._utc_today())}
    assert r["run_url"] == f"https://adb.example.net/jobs/{job_id}/runs/777"
    body = fake_jobs.created[0]
    assert body["name"] == onboarding.SHARED_JOB_NAMES["baseline"]
    assert body["schedule"]["quartz_cron_expression"] == "0 0 6 1 * ?" and body["schedule"]["timezone_id"] == "UTC"
    assert [t["task_key"] for t in body["tasks"]] == ["baseline"]
    assert body["tasks"][0]["notebook_task"]["notebook_path"].endswith("/agent1/pipeline/01_baseline_computation")
    assert [p["name"] for p in body["parameters"]] == ["run_mode", "table_filter", "as_of_date", "catalog", "schema"]
    assert {p["name"]: p["default"] for p in body["parameters"]}["table_filter"] == ""      # blank = every active table
    assert body["email_notifications"]["on_failure"] == ["me@x.com"]


def test_an_existing_job_is_reused_and_never_changed(fake_jobs):
    first = onboarding._ensure_shared_job("baseline")
    again = onboarding._ensure_shared_job("baseline")
    assert first["created"] and again["ok"] and not again["created"] and again["job_id"] == first["job_id"]
    assert len(fake_jobs.created) == 1


def test_a_stale_job_id_from_the_app_resource_is_ignored(fake_jobs, monkeypatch):
    monkeypatch.setenv("DS_AGENT1_BASELINE_JOB_ID", "186390768559684")      # deleted job
    r = onboarding._ensure_shared_job("baseline")
    assert r["ok"] and r["created"] and r["job_id"] != 186390768559684
    monkeypatch.setenv("DS_AGENT1_BASELINE_JOB_ID", str(r["job_id"]))        # valid id is honoured
    assert onboarding._ensure_shared_job("baseline") == dict(r, created=False, message="")


def test_the_validation_pipeline_is_validation_then_ai_summary_then_alerts_every_day(fake_jobs):
    r = onboarding._ensure_shared_job("validation")
    body = fake_jobs.created[-1]
    assert r["created"] and body["name"] == onboarding.SHARED_JOB_NAMES["validation"]
    assert body["schedule"]["quartz_cron_expression"] == "0 30 6 * * ?"
    keys = [t["task_key"] for t in body["tasks"]]
    assert keys == ["validation", "cond_ai_summary", "ai_summary", "alerts"]
    deps = {t["task_key"]: [d["task_key"] for d in t.get("depends_on", [])] for t in body["tasks"]}
    assert deps["ai_summary"] == ["cond_ai_summary"] and deps["alerts"] == ["ai_summary"]
    cond = next(x for x in body["tasks"] if x["task_key"] == "cond_ai_summary")
    assert "timeout_seconds" not in cond                  # Databricks: "If/else condition task cannot be timed out"
    assert all("timeout_seconds" in x for x in body["tasks"] if "notebook_task" in x)
    defaults = {p["name"]: p["default"] for p in body["parameters"]}
    assert defaults["business_date"] == "" and defaults["table_filter"] == ""             # all active tables
    assert defaults["triggered_by"] == "SCHEDULED"      # the Validate button passes triggered_by=UI:<email>
    assert "email_notifications" not in body                                              # no editor given


def test_creation_is_refused_with_a_clear_message_when_the_notebooks_are_missing(fake_jobs):
    fake_jobs.missing_notebooks = {f"{onboarding.AGENT1_NOTEBOOK_ROOT}/agent1/pipeline/01_baseline_computation"}
    r = onboarding._trigger_agent1_baseline_job(dict(TABLE), {})
    assert not r["ok"] and "01_baseline_computation" in r["message"] and "DS_AGENT1_NOTEBOOK_ROOT" in r["message"]
    assert fake_jobs.created == [] and fake_jobs.runs == []


# ── Edit mode: open a registered table from Onboarding History ────────────

def _find(node, component_id):
    """First stub component whose id is component_id (components are {'args', 'kwargs'} dicts)."""
    if isinstance(node, dict):
        kw = node.get("kwargs") if "kwargs" in node else None
        if isinstance(kw, dict) and kw.get("id") == component_id:
            return kw
        for value in node.values():
            found = _find(value, component_id)
            if found is not None:
                return found
    elif isinstance(node, (list, tuple)):
        for value in node:
            found = _find(value, component_id)
            if found is not None:
                return found
    return None


EDIT_META = {"catalog": "comms_media_prd", "schema": "exposure_data_asset",
             "table_name": "bronze_barrows_campaign", "layer": "BRONZE",
             "ingestion_type": "API", "ingestion_frequency": "HOURLY", "date_column": "start",
             "fqn": "comms_media_prd.exposure_data_asset.bronze_barrows_campaign"}


def test_edit_mode_locks_only_catalog_schema_and_table():
    locked = onboarding.build_step1(EDIT_META, locked=True)
    for cid in ("ob-catalog", "ob-schema", "ob-table"):
        assert _find(locked, cid)["disabled"] is True, cid
        assert _find(locked, cid)["value"] == EDIT_META[{"ob-catalog": "catalog", "ob-schema": "schema",
                                                         "ob-table": "table_name"}[cid]]
    assert _find(locked, "ob-table")["options"] == [
        {"label": "bronze_barrows_campaign", "value": "bronze_barrows_campaign"}]
    for cid in ("ob-layer", "ob-ingestion-type", "ob-frequency", "ob-date-col", "ob-owner"):
        assert not _find(locked, cid).get("disabled"), cid
    assert _find(locked, "ob-layer")["value"] == "BRONZE"
    assert _find(locked, "ob-ingestion-type")["value"] == "API"          # registered values, not defaults
    assert _find(locked, "ob-frequency")["value"] == "HOURLY"
    assert _find(locked, "ob-date-col")["value"] == "start"
    for cid in ("ob-catalog", "ob-schema", "ob-table"):          # locked fields must LOOK locked
        assert "ob-locked" in _find(locked, cid)["className"], cid
    for cid in ("ob-layer", "ob-ingestion-type", "ob-frequency", "ob-date-col"):
        assert "ob-locked" not in _find(locked, cid)["className"], cid
    normal = onboarding.build_step1()
    assert not _find(normal, "ob-catalog").get("disabled") and not _find(normal, "ob-table").get("disabled")
    assert "ob-locked" not in _find(normal, "ob-catalog")["className"]


def test_wizard_opens_step1_locked_only_in_edit_mode():
    content, _ = onboarding.render_step(1, EDIT_META, {}, {}, {"is_modify_flow": True}, {})
    assert _find(content, "ob-table")["disabled"] is True
    content, _ = onboarding.render_step(1, {}, {}, {}, {}, {})
    assert not _find(content, "ob-table").get("disabled")


def test_edit_mode_next_skips_the_already_registered_page_and_saves_changed_details():
    cfg = {"id": {"enabled": True}}
    out = onboarding.next_step1(
        1, "comms_media_prd", "exposure_data_asset", "bronze_barrows_campaign", "SILVER", "FILE", "DAILY",
        "__START_AT", "me@x.com", {}, cfg, {}, {"is_modify_flow": True})
    step, meta, cols = out[0], out[1], out[2]
    assert step == 2 and cols == cfg                              # straight to columns, config kept
    assert (meta["layer"], meta["ingestion_type"], meta["ingestion_frequency"], meta["date_column"]) == (
        "SILVER", "FILE", "DAILY", "__START_AT")                  # edited details are carried forward
    assert meta["fqn"] == EDIT_META["fqn"]


def test_initial_state_defaults_and_edit_requests(monkeypatch):
    state, err = onboarding._initial_wizard_state(None)
    assert state["step"] == 1 and state["baseline"] == {} and err is None

    monkeypatch.setattr(onboarding, "execute_query", lambda *a, **k: _NS(empty=True))
    state, err = onboarding._initial_wizard_state("c.s.t")
    assert "not an active registered table" in err and state["baseline"] == {}

    monkeypatch.setattr(onboarding, "execute_query", lambda *a, **k: _NS(empty=False))
    monkeypatch.setattr(onboarding, "_load_modify_state",
                        lambda fqn, meta: (EDIT_META, {"id": {}}, {"VOLUME_ANOMALY": {}}, {"is_modify_flow": True}))
    state, err = onboarding._initial_wizard_state("c.s.t")
    assert err is None and state["step"] == 1 and state["meta"] == EDIT_META
    assert state["baseline"]["is_modify_flow"] is True and state["cols"] == {"id": {}}

    state, err = onboarding._initial_wizard_state("c.s.t; DROP TABLE x")   # unsafe name never reaches SQL
    assert err and state["baseline"] == {}


class _FakeRow:
    def __init__(self, *vals):
        self.iloc = list(vals)


class _FakeDescribe:
    columns = [0, 1, 2]

    def __init__(self, cols):
        self._cols = cols

    def iterrows(self):
        return iter((i, _FakeRow(n, t, "")) for i, (n, t) in enumerate(self._cols))


def test_edit_mode_keeps_the_registered_date_column(monkeypatch):
    describe = _FakeDescribe([("id", "string"), ("start", "string"), ("end", "string"),
                              ("budget", "double"), ("__START_AT", "string"), ("__END_AT", "string")])
    monkeypatch.setattr(onboarding, "execute_query", lambda *a, **k: describe)
    args = ("bronze_barrows_campaign", "comms_media_prd", "exposure_data_asset")
    # normal flow: the suggestion wins
    options, value, _ = onboarding.load_date_columns(*args, "start", {})
    assert value == "__START_AT"
    # edit mode: what is registered is kept
    options, value, _ = onboarding.load_date_columns(*args, "start", {"is_modify_flow": True})
    assert value == "start"
    # edit mode with a registered column that is not date-like: kept and labelled, not replaced
    options, value, analysis = onboarding.load_date_columns(*args, "budget", {"is_modify_flow": True})
    assert value == "budget" and options[0]["value"] == "budget" and "current setting" in options[0]["label"]
    assert analysis["candidates"][0]["name"] == "budget"
    # edit mode, nothing registered: falls back to the suggestion
    assert onboarding.load_date_columns(*args, "", {"is_modify_flow": True})[1] == "__START_AT"


def test_history_edit_action(monkeypatch):
    for name in ("dash_ag_grid",):
        monkeypatch.setitem(sys.modules, name, types.ModuleType(name))
    try:
        history = importlib.import_module("pages.onboarding_history")
    except ImportError as exc:                      # a dependency of the page is not in this sandbox
        pytest.skip(f"history page not importable here: {exc}")
    fqn = "comms_media_prd.exposure_data_asset.bronze_barrows_campaign"
    href, alert = history.edit_selected_table(1, [{"fully_qualified": fqn, "status": "Active"}])
    assert href == f"/onboarding?modify={fqn}"
    href, alert = history.edit_selected_table(1, [])
    assert href is sys.modules["dash"].no_update and alert                  # nothing selected -> message
    href, alert = history.edit_selected_table(1, [{"fully_qualified": fqn, "status": "Inactive"}])
    assert href is sys.modules["dash"].no_update and alert                  # inactive tables are not edited


# ── Baselines page: version history, active state, compare ────────────────

@pytest.fixture
def baselines_page(monkeypatch):
    monkeypatch.setitem(sys.modules, "dash_ag_grid", types.ModuleType("dash_ag_grid"))
    try:
        page = importlib.import_module("pages.baselines")
    except ImportError as exc:
        pytest.skip(f"baselines page not importable here: {exc}")
    # the grid is only rendered in these tests, so a stand-in that keeps its properties is enough
    monkeypatch.setattr(page.dag, "AgGrid", lambda **kw: {"args": (), "kwargs": kw}, raising=False)
    return page


def _version(vid, eff, end, valid=10, insufficient=0, other=0, computed=None):
    return {"baseline_version_id": vid, "effective_date": eff, "window_end": end,
            "window_start": "2026-10-01", "window_days": 32, "run_mode": "SCHEDULED",
            "computed_timestamp": computed or f"{eff} 02:00:00", "job_run_id": 1,
            "valid_rows": valid, "insufficient_rows": insufficient, "other_rows": other,
            "metric_rows": valid + insufficient + other, "checks": 5}


def _all_text(node):
    import json
    return json.dumps(node, default=str)


def test_edit_banner_shows_who_registered_the_table_and_when():
    meta = dict(EDIT_META, registered_at="2026-11-30 17:47", registered_by="onboarding_wizard")
    text = _all_text(onboarding.build_step1(meta, locked=True))
    assert "Registered 2026-11-30 17:47" in text and "by onboarding_wizard" in text
    assert "locked" in text.lower()
    assert "Editing" not in _all_text(onboarding.build_step1())          # normal onboarding has no banner


def _styles(node, found=None):
    found = [] if found is None else found
    if isinstance(node, dict):
        kw = node.get("kwargs")
        if isinstance(kw, dict) and isinstance(kw.get("style"), dict):
            found.append(kw["style"])
        for value in node.values():
            _styles(value, found)
    elif isinstance(node, (list, tuple)):
        for value in node:
            _styles(value, found)
    return found


def test_text_inside_the_green_date_box_is_readable(monkeypatch):
    stats = {"total_rows": 3536, "valid_dates": 3536, "days": 134,
             "first_day": "2026-06-28", "last_day": "2026-11-30"}
    monkeypatch.setattr(onboarding, "_date_column_stats", lambda *a, **k: stats)
    analysis = {"fqn": "c.s.t", "recommended_column": "__START_AT", "recommended_source": "rule",
                "explanation": "Each row is stamped with the time it arrived.",
                "candidates": [{"name": "__START_AT", "dtype": "string", "why": ""}], "is_scd2": True}
    alert = onboarding.show_date_justification("__START_AT", analysis)
    text = _all_text(alert)
    assert "134 different days" in text and "stamped with the time it arrived" in text and "Dates run from" in text
    assert "team rule" not in text.lower() and "__END_AT" not in text
    # grey (muted) text on the green alert was unreadable: no inner line may use the muted colour
    assert not [st for st in _styles(alert) if st.get("color") == onboarding.TEXT_MUTED]


# ── Modify flow: every edit recomputes the baseline and updates both jobs ──

MOD_BASELINE = {"is_modify_flow": True, "recompute": True, "recompute_checked": ["recompute"]}
MOD_TBL = {"VOLUME_ANOMALY": {"enabled": True}, "SCHEMA_DRIFT": {"enabled": False}}
MOD_COLS = {"reach": {"enabled": True, "checks": ["NULL_SPIKE"]}}


def _step3(baseline):
    out = onboarding.next_step3(
        1, [True, False], [{"index": "VOLUME_ANOMALY"}, {"index": "SCHEMA_DRIFT"}], [20, None], [50, None],
        MOD_COLS, baseline)
    return out[2]


def _step4(prior):
    return onboarding.next_step4(1, prior)[1]


def test_any_edit_recomputes_the_baseline_even_if_only_a_threshold_changed():
    assert _step3(dict(MOD_BASELINE, recompute=False))["recompute"] is True
    result = _step4(dict(MOD_BASELINE, recompute=False))
    assert result["recompute"] is True and result["recompute_checked"] == ["recompute"]
    assert result["is_modify_flow"] is True


def test_step4_has_nothing_to_fill_in_and_always_gives_the_previous_calendar_month():
    start, end = onboarding._baseline_window()
    for prior in ({}, MOD_BASELINE):
        out = onboarding.next_step4(1, prior)
        assert out[0] == 5
        bl = out[1]
        assert (bl["window_start"], bl["window_end"]) == (str(start), str(end))
        assert bl["baseline_mode"] == onboarding.BASELINE_MODE_PREVIOUS_MONTH and bl["recompute"] is True
    assert _step4({})["is_modify_flow"] is False


def test_step4_keeps_the_tables_existing_lag_settings():
    kept = _step4({"is_modify_flow": True, "validation_lag_days": 3, "baseline_lag_days": 2})
    assert (kept["validation_lag_days"], kept["baseline_lag_days"]) == (3, 2)
    default = _step4({})
    assert (default["validation_lag_days"], default["baseline_lag_days"]) == (1, 1)


def test_step4_is_read_only_and_shows_the_previous_calendar_month():
    start, end = onboarding._baseline_window()
    new = _all_text(onboarding.build_step4({}))
    assert "previous calendar month" in new.lower() and f"{start} to {end}" in new
    assert "On the 1st of every month at 06:00 UTC" in new
    edit = _all_text(onboarding.build_step4(MOD_BASELINE))
    assert "The baseline will be recomputed." in edit and "The baseline will be recomputed." not in new
    for removed in ("ob-baseline-mode-visible", "ob-baseline-start-visible", "ob-baseline-end-visible",
                    "ob-baseline-lag-visible", "ob-validation-lag-visible", "ob-baseline-options-visible",
                    "ob-preset", "Custom date range", "Advanced", "DatePicker"):
        assert removed not in new, removed
    page = onboarding.build_step4({})
    assert _find(page, "ob-back-4-visible") is not None and _find(page, "ob-next-4-visible") is not None


def test_review_step_shows_the_previous_calendar_month_baseline():
    start, end = onboarding._baseline_window()
    text = _all_text(onboarding.build_step5(
        {"catalog": "c", "schema": "s", "table_name": "t"}, {}, {}, {"validation_lag_days": 1}))
    assert f"Previous calendar month: {start} to {end}" in text
    assert "1st of every month" in text and "Custom" not in text and "Minimum" not in text


def test_review_texts_for_recompute_and_thresholds():
    assert onboarding._recompute_summary({"is_modify_flow": True}, True).startswith("Yes: the table is being edited")
    assert onboarding._recompute_summary({}, True) == "Yes"
    assert onboarding._recompute_summary({}, False) == "No"
    assert onboarding._fmt_threshold(5, "PARTITION_FRESHNESS") == "5 days"
    assert onboarding._fmt_threshold(1.0, "PARTITION_FRESHNESS") == "1 day"
    assert onboarding._fmt_threshold(20, "VOLUME_ANOMALY") == "20%"
    assert onboarding._fmt_threshold(None, "VOLUME_ANOMALY") == "—"


def test_review_step_states_that_schedules_are_managed_by_the_platform():
    text = _all_text(onboarding.build_step5(
        {"catalog": "c", "schema": "s", "table_name": "t"}, {}, {}, {"window_start": "2026-10-15", "window_end": "2026-11-14"}))
    assert "Managed by the platform team" in text and "shared validation job" in text
    assert "ob-sch-" not in text and "Validation job" not in text


@pytest.fixture
def save_flow(monkeypatch):
    """run_onboarding with the registry write and the Databricks calls faked; records the order."""
    calls = []
    monkeypatch.setattr(onboarding, "_run_onboarding", lambda *a, **k: {"all_ok": True})

    def trigger(table_meta, baseline, notify_email=""):
        calls.append(("run_baseline", baseline.get("window_start"), baseline.get("window_end"),
                      baseline.get("baseline_mode")))
        return {"ok": True, "run_id": 9, "run_url": "u", "job_parameters": {}}

    monkeypatch.setattr(onboarding, "_trigger_agent1_baseline_job", trigger)
    monkeypatch.setattr(onboarding, "_ensure_shared_job", lambda kind, email="": {
        "ok": True, "created": False, "job_id": 1, "message": ""})
    monkeypatch.setattr(onboarding, "_persist_last_baseline_run_id", lambda *a, **k: None)
    return calls


SAVE_META = {"catalog": "c", "schema": "s", "table_name": "t", "fqn": "c.s.t"}


def _save(baseline, sid):
    return onboarding.run_onboarding({"pending": True, "submission_id": sid}, SAVE_META, {}, {}, baseline)


def test_saving_an_edit_runs_the_shared_baseline_job_with_the_chosen_window(save_flow):
    baseline = dict(is_modify_flow=True, recompute=True, baseline_mode="PREVIOUS_MONTH",
                    window_start="2026-10-16", window_end="2026-11-15")
    _, st, _, _ = _save(baseline, "edit-1")
    assert save_flow == [("run_baseline", "2026-10-16", "2026-11-15", "PREVIOUS_MONTH")]
    assert st["baseline_run_id"] == 9 and st["is_edit"] is True
    assert "baseline_job" not in st and "validation_job" not in st      # no per-table jobs any more
    body = _all_text(onboarding._render_baseline_modal_status(st))
    assert "Baseline recomputed because the table was edited." in body
    assert "Validation job" not in body and "Baseline job updated" not in body


def test_saving_an_edit_with_the_default_window_runs_the_baseline_too(save_flow):
    baseline = dict(is_modify_flow=True, recompute=True, baseline_mode="PREVIOUS_MONTH",
                    window_start="2026-11-01", window_end="2026-11-30")
    _, st, _, _ = _save(baseline, "edit-2")
    assert ("run_baseline", "2026-11-01", "2026-11-30", "PREVIOUS_MONTH") in save_flow
    assert st["baseline_run_id"] == 9


def test_a_new_table_starts_its_first_baseline_without_asking_for_a_schedule(save_flow):
    _, st, _, _ = _save({"window_start": "2026-10-15", "window_end": "2026-11-14"}, "new-1")
    assert [c[0] for c in save_flow] == ["run_baseline"] and st["registry_ok"] is True


def test_an_edit_without_recompute_starts_nothing(save_flow):
    _, st, _, _ = _save({"is_modify_flow": True, "recompute": False}, "edit-3")
    assert save_flow == [] and st["baseline_note"]


def test_a_failed_registry_save_runs_no_baseline(save_flow, monkeypatch):
    monkeypatch.setattr(onboarding, "_run_onboarding", lambda *a, **k: {"all_ok": False})
    _, st, _, _ = _save(dict(is_modify_flow=True, recompute=True), "edit-4")
    assert save_flow == [] and st["registry_ok"] is False


def test_an_edit_records_who_made_it():
    assert onboarding._change_reason("me@x.com") == "modify by me@x.com"
    assert onboarding._change_reason("") == "modify" and onboarding._change_reason(None) == "modify"
    assert onboarding._change_reason("a@x.com'; DROP TABLE t; --") == "modify by a@x.com DROP TABLE t --"
    assert len(onboarding._change_reason("x" * 500)) <= len("modify by ") + 120


def test_the_editor_is_captured_at_click_time_and_reaches_the_save(monkeypatch, save_flow):
    monkeypatch.setattr(onboarding, "_default_owner_email", lambda: "me@x.com")
    pending = onboarding.open_exec_modal(1, {"table_name": "t", "fqn": "c.s.t"})[2]
    assert pending["pending"] is True and pending["editor"] == "me@x.com"
    seen = {}
    monkeypatch.setattr(onboarding, "_run_onboarding", lambda *a, **k: seen.update(k) or {"all_ok": True})
    onboarding.run_onboarding(dict(pending, submission_id="editor-1"), SAVE_META, {}, {},
                              dict(is_modify_flow=True, recompute=True))
    assert seen["editor"] == "me@x.com"


# ── The save: previous config deactivated by row id (the pandas-Timestamp crash) ──

class _Frame:
    """Tiny DataFrame stand-in: a list of dict rows."""
    def __init__(self, rows, columns=None):
        self.rows = rows
        self.columns = columns if columns is not None else (list(rows[0].keys()) if rows else [])

    @property
    def empty(self):
        return not self.rows

    @property
    def iloc(self):
        return self.rows

    def iterrows(self):
        return iter(enumerate(self.rows))

    def to_dict(self, orient="records"):
        return [dict(r) for r in self.rows]


SAVE_TABLE_META = {"catalog": "c", "schema": "s", "table_name": "t", "fqn": "c.s.t", "ingestion_type": "FILE",
                   "layer": "BRONZE", "ingestion_frequency": "DAILY", "date_column": "date"}
SAVE_COLS = {
    "reach": {"dtype": "INT", "nullable": True, "enabled": True,
              "checks": ["NULL_SPIKE", "NULL_SPIKE", "NUMERIC_RANGE"], "warn_threshold": 5, "crit_threshold": 10},
    "id": {"dtype": "BIGINT", "nullable": True, "enabled": True, "checks": ["NULL_SPIKE"],
           "warn_threshold": 5, "crit_threshold": 10},
}
SAVE_TABLE_CHECKS = {"VOLUME_ANOMALY": {"enabled": True, "warn": 20, "crit": 50}}


@pytest.fixture
def save_env(monkeypatch):
    env = types.SimpleNamespace(writes=[], existing_active=True, fail_deactivation=False)
    monkeypatch.setattr(onboarding, "get_connection", lambda: _NS(close=lambda: None))

    def fake_query(sql, params=None, conn=None):
        if "uc1_table_registry_b" in sql and "is_active = true" in sql:
            return _Frame([{"x": 1}] if env.existing_active else [])
        return _Frame([])

    def fake_write(sql, params=None, conn=None):
        if env.fail_deactivation and "SET is_active = false" in sql:
            raise RuntimeError("warehouse said no")
        env.writes.append((sql, dict(params or {})))
        return True

    monkeypatch.setattr(onboarding, "execute_query", fake_query)
    monkeypatch.setattr(onboarding, "execute_write", fake_write)
    monkeypatch.setattr(onboarding, "_table_columns",
                        lambda *a, **k: {"baseline_lag_days", "validation_lag_days", "change_reason"})
    monkeypatch.setattr(onboarding, "_active_config_counts",
                        lambda *a, **k: {"columns": 2, "column_validations": 3, "table_validations": 1})
    monkeypatch.setattr(onboarding, "_verify_active_config_uniqueness", lambda *a, **k: [])
    monkeypatch.setattr(onboarding, "_persist_table_lags", lambda *a, **k: None)
    return env


def _save_registry(editor="me@x.com"):
    return onboarding._run_onboarding(SAVE_TABLE_META, SAVE_COLS, SAVE_TABLE_CHECKS,
                                      {"is_modify_flow": True, "recompute": True}, editor=editor)


def _inserted_ids(writes, table, prefix):
    for sql, params in writes:
        if sql.lstrip().startswith("INSERT INTO") and table in sql:
            return {v for k, v in params.items() if k.startswith(prefix)}
    return set()


def test_deactivate_sql_keeps_only_the_new_rows_and_rejects_odd_ids():
    new = "11111111-2222-4333-8444-555555555555"
    sql = onboarding._deactivate_previous_sql("uc1_table_validation_registry_b", "table_validation_id", [new])
    assert "SET is_active = false" in sql and f"table_validation_id NOT IN ('{new}')" in sql
    assert "NOT IN" not in onboarding._deactivate_previous_sql("uc1_column_registry_b", "column_id", [])
    with pytest.raises(ValueError):
        onboarding._deactivate_previous_sql("t", "id", ["x'); DROP TABLE y; --"])


def test_an_edit_deactivates_the_previous_config_by_id_without_timestamp_parameters(save_env):
    result = _save_registry()
    assert result["all_ok"] is True
    # the pandas-Timestamp bind parameter made the old step crash; nothing like it may be sent now
    for _, params in save_env.writes:
        assert "batch_ts" not in params
        assert all(isinstance(v, (str, int, float, bool, type(None))) for v in params.values())
    deactivations = [(sql, p) for sql, p in save_env.writes if "SET is_active = false" in sql]
    assert len(deactivations) == 3
    expected = {
        "uc1_column_registry_b": _inserted_ids(save_env.writes, "uc1_column_registry_b", "column_id_"),
        "uc1_column_validation_registry_b": _inserted_ids(save_env.writes, "uc1_column_validation_registry_b",
                                                          "column_validation_id_"),
        "uc1_table_validation_registry_b": _inserted_ids(save_env.writes, "uc1_table_validation_registry_b",
                                                         "table_validation_id_"),
    }
    for table, ids in expected.items():
        sql = next(s for s, _ in deactivations if table in s)
        assert ids and all(f"'{i}'" in sql for i in ids), table       # every NEW row is kept
    assert next(s for s in result["steps"] if s["label"] == "Replaced previous configuration")["state"] == "done"


def test_the_same_check_is_never_inserted_twice_and_the_editor_is_recorded(save_env):
    _save_registry()
    inserts = [p for sql, p in save_env.writes if "INSERT INTO" in sql and "uc1_column_validation_registry_b" in sql]
    pairs = [(p[f"column_name_{i}"], p[f"validation_name_{i}"]) for p in inserts for i in range(20)
             if f"column_name_{i}" in p]
    assert sorted(pairs) == sorted(set(pairs)) and len(pairs) == 3
    registry_update = next(p for sql, p in save_env.writes if "UPDATE" in sql and "uc1_table_registry_b" in sql)
    assert registry_update["change_reason"] == "modify by me@x.com"


def test_a_deactivation_failure_is_reported_not_raised(save_env):
    save_env.fail_deactivation = True
    result = _save_registry()                                         # used to raise out of the callback
    step = next(s for s in result["steps"] if s["label"] == "Replaced previous configuration")
    assert result["all_ok"] is False and step["state"] == "error" and "warehouse said no" in step["detail"]


def test_a_new_registration_deactivates_nothing(save_env):
    save_env.existing_active = False
    assert _save_registry()["all_ok"] is True
    assert not [1 for sql, _ in save_env.writes if "SET is_active = false" in sql]


def test_a_crash_in_the_save_is_shown_in_the_window_and_the_button_comes_back(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("could not infer parameter type")
    monkeypatch.setattr(onboarding, "_run_onboarding", boom)
    body, status, poll_disabled, button_disabled = onboarding.run_onboarding(
        {"pending": True, "submission_id": "crash-1"}, SAVE_META, {}, {}, {"is_modify_flow": True})
    text = _all_text(body)
    assert "Registry save failed." in text and "could not infer parameter type" in text
    assert "no baseline" in text
    assert status["registry_ok"] is False and poll_disabled is True and button_disabled is False


# ── Loading an edit: duplicates in the registry never show twice ──────────

def test_edit_mode_shows_each_previously_selected_check_once_with_the_newest_settings(monkeypatch):
    describe = _FakeDescribe([("start", "string"), ("end", "string")])
    registry_row = {"source_type": "FILE", "ingestion_pattern": "BRONZE", "ingestion_frequency": "DAILY",
                    "business_date_column": "start", "registered_timestamp": "2026-11-30 19:08:03",
                    "registered_by": "onboarding_wizard", "baseline_lag_days": 1, "validation_lag_days": 1}
    newest = {"column_name": "start", "is_active": True, "custom_parameters": None}
    old = dict(newest)

    def rule(check, warn, crit, base=newest):
        return dict(base, validation_name=check, warning_threshold=warn, critical_threshold=crit)

    frames = {
        "DESCRIBE TABLE": describe,
        "uc1_table_registry_b": _Frame([registry_row]),
        "uc1_column_registry_b": _Frame([                                    # newest first
            {"column_name": "start", "expected_data_type": "string", "is_nullable": True, "is_active": True},
            {"column_name": "start", "expected_data_type": "string", "is_nullable": True, "is_active": False},
            {"column_name": "end", "expected_data_type": "string", "is_nullable": True, "is_active": True}]),
        "uc1_column_validation_registry_b": _Frame(
            [rule("NULL_SPIKE", 7, 12), rule("DATE_VALIDITY", 7, 12)]
            + [rule("NULL_SPIKE", 5, 10, old), rule("DATE_VALIDITY", 5, 10, old)] * 3),   # 4 copies saved so far
        "uc1_table_validation_registry_b": _Frame(
            [{"validation_name": "VOLUME_ANOMALY", "warning_threshold": 25, "critical_threshold": 60, "is_active": True}]
            + [{"validation_name": "VOLUME_ANOMALY", "warning_threshold": 20, "critical_threshold": 50,
                "is_active": True}] * 3),
    }

    def fake_query(sql, params=None, conn=None):
        for key, frame in frames.items():
            if key in sql:
                return frame
        return _Frame([])

    monkeypatch.setattr(onboarding, "execute_query", fake_query)
    meta, cols, checks, baseline = onboarding._load_modify_state("c.s.t", {})
    assert cols["start"]["checks"] == ["NULL_SPIKE", "DATE_VALIDITY"]            # once each, not 4 times
    assert (cols["start"]["warn_threshold"], cols["start"]["crit_threshold"]) == (7.0, 12.0)   # newest settings
    assert cols["start"]["enabled"] is True                                       # newest row decides
    assert (checks["VOLUME_ANOMALY"]["warn"], checks["VOLUME_ANOMALY"]["crit"]) == (25, 60)
    assert meta["date_column"] == "start" and meta["layer"] == "BRONZE"
    assert baseline["recompute"] is True and baseline["baseline_mode"] == onboarding.BASELINE_MODE_PREVIOUS_MONTH
    assert not [k for k in baseline if k.startswith("_original")]


def test_step2_never_renders_the_same_check_chip_twice():
    row = onboarding._step2_col_row_base(
        "start", "STRING", {"enabled": True, "checks": ["NULL_SPIKE", "DATE_VALIDITY", "NULL_SPIKE", "DATE_VALIDITY"]})
    assert _find(row, {"type": "ob-col-checks", "index": "start"})["value"] == ["NULL_SPIKE", "DATE_VALIDITY"]


# ── Baseline versions: ONE active (the newest completed one), the rest inactive ──

def _states(page, versions):
    return {v["baseline_version_id"]: v for v in page.derive_version_states(versions)}


def test_a_new_baseline_becomes_active_at_once_and_the_old_one_becomes_inactive(baselines_page):
    # the example: a baseline for Oct 1 -> Nov 1 exists, then Oct 15 -> Nov 14 is computed
    old = dict(_version("oldbasel", "2026-11-02", "2026-11-01", computed="2026-11-02 02:00:00"),
               window_start="2026-10-01")
    new = dict(_version("newbasel", "2026-11-15", "2026-11-14", computed="2026-11-15 02:00:00"),
               window_start="2026-10-15")
    s = _states(baselines_page, [old, new])
    assert s["newbasel"]["state"] == "Active" and s["oldbasel"]["state"] == "Inactive"
    assert s["oldbasel"]["state_note"] == "replaced by newbasel"
    assert (s["oldbasel"]["active_from"], s["oldbasel"]["active_until"]) == ("2026-11-02 02:00:00", "2026-11-15 02:00:00")
    assert (s["newbasel"]["active_from"], s["newbasel"]["active_until"]) == ("2026-11-15 02:00:00", "Until the next baseline")
    rows = {r["version_id"]: r for r in baselines_page._version_grid_rows(list(s.values()))}
    assert (rows["oldbasel"]["window_start"], rows["oldbasel"]["window_end"]) == ("2026-10-01", "2026-11-01")
    assert (rows["newbasel"]["window_start"], rows["newbasel"]["window_end"]) == ("2026-10-15", "2026-11-14")
    assert rows["oldbasel"]["state"] == "Inactive" and rows["newbasel"]["window_days"] == "32"


def test_activation_does_not_wait_for_the_window_or_depend_on_the_run_mode(baselines_page):
    manual = dict(_version("manual01", "2026-11-02", "2026-11-01", computed="2026-11-02 02:00:00"), run_mode="CUSTOM")
    sched = dict(_version("sched001", "2026-12-01", "2099-01-01", computed="2026-12-01 02:00:00"), run_mode="SCHEDULED")
    s = _states(baselines_page, [manual, sched])
    assert s["sched001"]["state"] == "Active"                       # window end in the future does not matter
    later_manual = dict(_version("manual02", "2026-11-05", "2026-11-04", computed="2026-12-03 09:00:00"), run_mode="INITIAL")
    s = _states(baselines_page, [manual, sched, later_manual])
    assert s["manual02"]["state"] == "Active"                       # newest wins, whatever started it
    assert {v["state"] for k, v in s.items() if k != "manual02"} == {"Inactive"}


def test_exactly_one_version_is_active_whatever_the_order_of_the_input(baselines_page):
    import itertools
    versions = [_version(f"v{i}", f"2026-11-0{i}", f"2026-10-0{i}", computed=f"2026-11-0{i} 02:00:00") for i in range(1, 5)]
    for perm in itertools.permutations(versions):
        states = _states(baselines_page, list(perm))
        assert [k for k, v in states.items() if v["state"] == "Active"] == ["v4"]


def test_a_newer_version_without_usable_metrics_never_replaces_the_active_one(baselines_page):
    good = _version("good0001", "2026-11-02", "2026-11-01", computed="2026-11-02 02:00:00")
    broken = _version("broken01", "2026-11-20", "2026-11-19", valid=0, insufficient=0, other=5,
                      computed="2026-11-20 02:00:00")
    s = _states(baselines_page, [good, broken])
    assert s["good0001"]["state"] == "Active"
    assert s["broken01"]["state"] == "Inactive" and s["broken01"]["state_note"].startswith("never active")
    assert not [k for k, v in _states(baselines_page, [broken]).items() if v["state"] == "Active"]


def test_a_version_with_only_thin_data_is_still_a_usable_active_baseline(baselines_page):
    s = _states(baselines_page, [_version("thin0001", "2026-11-02", "2026-11-01", valid=0, insufficient=7)])
    assert s["thin0001"]["state"] == "Active"
    assert baselines_page._version_grid_rows(list(s.values()))[0]["data_quality"] == "7 of 7 metrics need more data"


def test_the_page_names_the_active_version_and_counts_the_inactive_ones(baselines_page, monkeypatch):
    rows = [dict(_version("newbasel0", "2026-11-15", "2026-11-14", computed="2026-11-15 02:00:00"),
                 run_mode="SCHEDULED", window_start="2026-10-15"),
            dict(_version("oldbasel0", "2026-11-02", "2026-11-01", computed="2026-11-02 02:00:00"),
                 run_mode="CUSTOM", window_start="2026-10-01")]
    monkeypatch.setattr(baselines_page, "execute_query", lambda *a, **k: _Frame(rows))
    alert, container, store = baselines_page.load_versions(1, "c.s.t")
    text = _all_text(container)
    assert "Validation uses: " in text and "version newbasel" in text and "window 2026-10-15 to 2026-11-14" in text
    assert "1 older version(s) are inactive" in text
    for retired_word in ("Pending", "Superseded", "business date"):
        assert retired_word not in text
    assert store["states"] == {"newbasel0": "Active", "oldbasel0": "Inactive"}
    assert store["active_version_id"] == "newbasel0"


def test_next_scheduled_refresh_is_the_1st_of_next_month(baselines_page):
    from datetime import date
    f = baselines_page.next_scheduled_refresh
    assert f(date(2026, 12, 1)) == date(2027, 1, 1)
    assert f(date(2026, 12, 15)) == date(2027, 1, 1)
    assert f(date(2026, 1, 31)) == date(2026, 2, 1)


# ── Validation Results page: the Validate button uses the shared job found or created by name ──

@pytest.fixture
def validations_page(monkeypatch):
    monkeypatch.setitem(sys.modules, "dash_ag_grid", types.ModuleType("dash_ag_grid"))
    flask_stub = types.ModuleType("flask")                     # only the request headers are read
    flask_stub.request = types.SimpleNamespace(headers={"X-Forwarded-Email": "me@x.com"})
    monkeypatch.setitem(sys.modules, "flask", flask_stub)
    grid_stub = types.ModuleType("dash_ag_grid")
    grid_stub.AgGrid = lambda **kw: {"args": (), "kwargs": kw}
    monkeypatch.setitem(sys.modules, "dash_ag_grid", grid_stub)
    try:
        page = importlib.import_module("pages.validations_results")
    except ImportError as exc:
        pytest.skip(f"validation results page not importable here: {exc}")
    monkeypatch.setattr(page.pd, "isna", lambda value: value is None, raising=False)    # the sandbox has no pandas
    return page


def test_validate_button_starts_the_shared_validation_job_without_any_configured_id(validations_page, fake_jobs):
    validations_page._workspace_client_pat = lambda: fake_jobs
    out = validations_page.submit_validation_runs(1, "c.s.t", ["2026-11-30"], None)
    run = out["runs"][-1]
    assert run["status"] == "SUBMITTED", run.get("message")      # no "DS_AGENT1_VALIDATION_JOB_ID is not configured"
    job_id, params = fake_jobs.runs[-1]
    assert fake_jobs.created[-1]["name"] == onboarding.SHARED_JOB_NAMES["validation"]
    assert params["business_date"] == "2026-11-30" and params["table_filter"] == "c.s.t"
    assert params["triggered_by"].startswith("UI:")
    again = validations_page.submit_validation_runs(1, "c.s.t", ["2026-11-29"], None)
    assert len(fake_jobs.created) == 1 and again["runs"][-1]["status"] == "SUBMITTED"      # job is reused


def test_validate_button_reports_why_the_job_cannot_be_created(validations_page, fake_jobs):
    validations_page._workspace_client_pat = lambda: fake_jobs
    fake_jobs.missing_notebooks = {f"{onboarding.AGENT1_NOTEBOOK_ROOT}/agent1/pipeline/02_validation_agent"}
    out = validations_page.submit_validation_runs(1, "c.s.t", ["2026-11-30"], None)
    assert out["runs"][-1]["status"] == "FAILED" and "02_validation_agent" in out["runs"][-1]["message"]
    assert fake_jobs.runs == []


# ── Step 4 and Review: the same baseline facts, with a data-in-window check ──

from datetime import datetime, timezone  # noqa: E402


def _utc_dt(*args):
    return datetime(*args, tzinfo=timezone.utc)


FACT_META = {"catalog": "c", "schema": "s", "table_name": "t", "fqn": "c.s.t", "date_column": "__START_AT"}
FACT_COLS = {"id": {}, "__START_AT": {}, "__END_AT": {}}


@pytest.fixture
def facts_env(monkeypatch):
    env = types.SimpleNamespace(days=28, last_validated=None, active=None, sql=[])
    monkeypatch.setattr(onboarding, "_days_with_data", lambda *a, **k: env.days)
    monkeypatch.setattr(onboarding, "_last_validated_day", lambda fqn: env.last_validated)
    monkeypatch.setattr(onboarding, "_active_baseline_summary", lambda fqn: env.active)
    return env


def test_step4_says_how_many_days_have_data_and_never_blocks_the_save(facts_env):
    page = None
    for n, color, text in ((28, None, "28 of 30 days have data"),
                           (10, "warning", "Only 10 of 30 days have data. Checks that need a baseline will be "
                                           "marked Insufficient data until next month's refresh."),
                           (0, "danger", "No baseline can be built; validation will report no baseline."),
                           (None, None, "Could not check data in the window")):
        facts_env.days = n
        facts = onboarding._baseline_facts(FACT_META, FACT_COLS, {}, _utc_dt(2026, 12, 4, 5, 0))
        page = _all_text(onboarding.build_step4({}, FACT_META, FACT_COLS))
        assert text in (facts["data_alert"][1] if facts["data_alert"] else facts["data_text"]) or text in page
        assert (facts["data_alert"][0] if facts["data_alert"] else None) == color
        assert not _find(onboarding.build_step4({}, FACT_META, FACT_COLS), "ob-next-4-visible").get("disabled")


def test_step4_and_review_show_the_same_baseline_facts(facts_env):
    facts_env.days = 28
    step4 = _all_text(onboarding.build_step4({}, FACT_META, FACT_COLS))
    review = _all_text(onboarding.build_step5(FACT_META, FACT_COLS, {}, {}))
    facts = onboarding._baseline_facts(FACT_META, FACT_COLS, {})
    for fragment in (facts["window"], facts["data_text"], facts["refreshed"], facts["validation_text"]):
        assert fragment in step4 and fragment in review, fragment
    assert facts["validation_label"] in step4 and facts["validation_label"] in review


def test_a_new_table_is_first_checked_by_the_next_06_30_run(facts_env):
    early = onboarding._baseline_facts(FACT_META, FACT_COLS, {}, _utc_dt(2026, 12, 4, 5, 0))
    assert early["validation_label"] == "First check"
    assert early["validation_text"].startswith("2026-12-03, run at 06:30 UTC on 2026-12-04.")
    late = onboarding._baseline_facts(FACT_META, FACT_COLS, {}, _utc_dt(2026, 12, 4, 17, 30))
    assert late["validation_text"].startswith("2026-12-04, run at 06:30 UTC on 2026-12-05.")
    year_end = onboarding._baseline_facts(FACT_META, FACT_COLS, {}, _utc_dt(2026, 12, 31, 23, 0))
    assert year_end["validation_text"].startswith("2026-12-31, run at 06:30 UTC on 2027-01-01.")
    assert year_end["window"] == "2026-11-01 to 2026-11-30 (30 days)"       # on 31 Dec the previous month is November
    assert year_end["refreshed"] == ("On the 1st of every month at 06:00 UTC. "
                                     "Next: 2027-01-01 (window 2026-12-01 to 2026-12-31)")
    long_lag = onboarding._baseline_facts(FACT_META, FACT_COLS, {"validation_lag_days": 2}, _utc_dt(2026, 12, 4, 5, 0))
    assert long_lag["validation_text"].startswith("2026-12-02, run at 06:30 UTC on 2026-12-04.")


def test_editing_a_table_continues_after_its_last_validated_day_and_names_the_baseline_it_replaces(facts_env):
    facts_env.last_validated = date(2026, 12, 3)
    facts_env.active = {"version": "abcd1234", "window_start": "2026-10-01", "window_end": "2026-10-30"}
    edit = {"is_modify_flow": True}
    facts = onboarding._baseline_facts(FACT_META, FACT_COLS, edit, _utc_dt(2026, 12, 4, 17, 30))
    assert facts["validation_label"] == "Continues from"
    assert facts["validation_text"].startswith("2026-12-04 (last validated day 2026-12-03)")
    assert facts["replaces_text"] == "It replaces baseline abcd1234 (2026-10-01 to 2026-10-30)."
    page = _all_text(onboarding.build_step4(edit, FACT_META, FACT_COLS))
    assert "The baseline will be recomputed." in page and "It replaces baseline abcd1234" in page
    # no validated days yet: the new-table wording
    facts_env.last_validated = None
    facts_env.active = None
    again = onboarding._baseline_facts(FACT_META, FACT_COLS, edit, _utc_dt(2026, 12, 4, 5, 0))
    assert again["validation_label"] == "First check" and again["replaces_text"] == ""
    # a new table never asks for either
    facts_env.last_validated = date(2026, 12, 3)
    assert onboarding._baseline_facts(FACT_META, FACT_COLS, {}, _utc_dt(2026, 12, 4, 5, 0))["validation_label"] == "First check"


@pytest.fixture
def data_days_env(monkeypatch):
    env = types.SimpleNamespace(calls=[], rows=[{"days": 28}])
    onboarding._DATA_DAYS_CACHE.clear()

    def fake_query(sql, params=None, conn=None):
        env.calls.append((sql, params))
        return _Frame(env.rows)

    monkeypatch.setattr(onboarding, "execute_query", fake_query)
    return env


def test_days_with_data_counts_like_the_baseline_notebook(data_days_env):
    start, end = date(2026, 11, 1), date(2026, 11, 30)
    cols = ["id", "date", "__START_AT", "__END_AT"]
    # arrival column: every version that landed counts, no current-row filter
    assert onboarding._days_with_data("c.s.t", "__START_AT", cols, start, end) == 28
    sql, params = data_days_env.calls[-1]
    assert "__END_AT" not in sql and "try_cast(`__START_AT` AS DATE)" in sql and "`c`.`s`.`t`" in sql
    assert params == {"window_start": "2026-11-01", "window_end": "2026-11-30"}       # bound, not pasted into the SQL
    assert "2026-11-01" not in sql
    # any other date column on a table with __END_AT: current rows only
    onboarding._days_with_data("c.s.t", "date", cols, start, end)
    assert "`__END_AT` IS NULL" in data_days_env.calls[-1][0]
    # a table without __END_AT has no such filter
    onboarding._days_with_data("c.s.t2", "date", ["id", "date"], start, end)
    assert "__END_AT" not in data_days_env.calls[-1][0]


def test_days_with_data_refuses_unknown_columns_and_unsafe_names_and_never_raises(data_days_env):
    start, end = date(2026, 11, 1), date(2026, 11, 30)
    assert onboarding._days_with_data("c.s.t", "nope", ["id", "date"], start, end) is None     # not a real column
    assert onboarding._days_with_data("c.s.t; DROP TABLE x", "date", ["date"], start, end) is None
    assert onboarding._days_with_data("c.s.t", onboarding._NO_DATE_COL_VALUE, ["date"], start, end) is None
    assert onboarding._days_with_data("c.s.t", "", ["date"], start, end) is None
    assert data_days_env.calls == []                                                           # nothing was queried
    data_days_env.rows = []                                                                    # execute_query's error result
    assert onboarding._days_with_data("c.s.t", "date", ["date"], start, end) is None


def test_days_with_data_is_cached_and_the_wait_is_limited(data_days_env, monkeypatch):
    start, end = date(2026, 11, 1), date(2026, 11, 30)
    onboarding._days_with_data("c.s.t", "date", ["date"], start, end)
    onboarding._days_with_data("c.s.t", "date", ["date"], start, end)
    assert len(data_days_env.calls) == 1                                                       # second call from cache
    import time as _time

    def slow(sql, params=None, conn=None):
        _time.sleep(0.5)
        return _Frame([{"days": 5}])

    monkeypatch.setattr(onboarding, "execute_query", slow)
    started = _time.time()
    assert onboarding._query_with_timeout("select 1", {}, 0.05) is None
    assert _time.time() - started < 0.4                                                        # did not wait for the query


def test_last_validated_day_ignores_days_that_the_validation_agent_would_redo(data_days_env):
    data_days_env.rows = [{"last_day": "2026-12-03"}]
    assert onboarding._last_validated_day("c.s.t") == date(2026, 12, 3)
    sql, params = data_days_env.calls[-1]
    assert "overall_status NOT IN ('WAITING_FOR_DATA', 'NO_BASELINE')" in sql and params == {"fqn": "c.s.t"}
    data_days_env.rows = [{"last_day": None}]
    assert onboarding._last_validated_day("c.s.t") is None
    data_days_env.rows = []
    assert onboarding._last_validated_day("c.s.t") is None
    assert onboarding._last_validated_day("") is None


def test_the_active_baseline_it_replaces_is_the_newest_completed_version(data_days_env):
    data_days_env.rows = [
        {"baseline_version_id": "ffff0000-1", "window_start": "2026-11-01", "window_end": "2026-11-30",
         "valid_rows": 0, "insufficient_rows": 0},                                # newest, nothing usable
        {"baseline_version_id": "7af92638-cb64", "window_start": "2026-10-01", "window_end": "2026-10-30",
         "valid_rows": 70, "insufficient_rows": 4},
    ]
    assert onboarding._active_baseline_summary("c.s.t") == {
        "version": "7af92638", "window_start": "2026-10-01", "window_end": "2026-10-30"}
    data_days_env.rows = []
    assert onboarding._active_baseline_summary("c.s.t") is None


def test_job_times_and_the_data_threshold_match_the_backend():
    from db.connection import JOB_CRONS
    from components import baseline_window_policy as policy

    def clock(cron):                                        # Quartz: seconds minutes hours ...
        _sec, minute, hour = cron.split()[:3]
        return int(hour), int(minute)

    assert clock(JOB_CRONS["baseline"]) == (policy.BASELINE_RUN_TIME_UTC.hour, policy.BASELINE_RUN_TIME_UTC.minute)
    assert clock(JOB_CRONS["validation"]) == (policy.VALIDATION_RUN_TIME_UTC.hour, policy.VALIDATION_RUN_TIME_UTC.minute)
    assert JOB_CRONS["baseline"].split()[3] == "1"          # the 1st of the month


def test_step4_and_review_never_break_when_the_extra_queries_fail(monkeypatch):
    """execute_query raises on an error: the baseline facts must show 'could not check', not crash the page."""
    def boom(*a, **k):
        raise RuntimeError("warehouse unavailable")

    monkeypatch.setattr(onboarding, "execute_query", boom)
    onboarding._DATA_DAYS_CACHE.clear()
    edit = {"is_modify_flow": True}
    step4 = _all_text(onboarding.build_step4(edit, FACT_META, FACT_COLS))
    review = _all_text(onboarding.build_step5(FACT_META, FACT_COLS, {}, edit))
    for page in (step4, review):
        assert "Could not check data in the window" in page
        assert "First check" in page and "Continues from" not in page and "It replaces baseline" not in page
    assert onboarding._last_validated_day("c.s.t") is None
    assert onboarding._active_baseline_summary("c.s.t") is None


# ── Agent 2 wizard: tables from Agent 1, overall aggregate switch, per-column thresholds ──

@pytest.fixture
def layer_page(monkeypatch):
    flask_stub = types.ModuleType("flask")
    flask_stub.request = types.SimpleNamespace(headers={})
    monkeypatch.setitem(sys.modules, "flask", flask_stub)
    return importlib.import_module("pages.layer_onboarding")


def _agg(**kw):
    return dict({"enabled": True, "warn": 2, "crit": 5}, **kw)


def test_only_columns_present_in_both_layers_are_offered_as_aggregate_candidates(layer_page):
    both, target_only = layer_page.metric_candidates(
        [("spend", "double"), ("clicks", "bigint"), ("store_id", "bigint"), ("name", "string")],
        [("spend", "double"), ("storeId", "bigint"), ("store_id", "bigint"), ("revenue", "double"), ("name", "string")])
    assert [c["column"] for c in both] == ["spend"] and target_only == ["revenue"]


def test_every_switched_on_column_is_saved_with_its_own_thresholds(layer_page):
    rows = layer_page.aggregate_column_rows(_agg(metrics=[
        {"column": "spend", "enabled": True, "warn": 1, "crit": 3},
        {"column": "clicks", "enabled": False, "warn": 4, "crit": 8},
        {"column": "views", "enabled": True, "warn": 0.5, "crit": 2}]))
    assert rows == [{"column": "spend", "warn": 1, "crit": 3}, {"column": "views", "warn": 0.5, "crit": 2}]
    old = layer_page.aggregate_column_rows(_agg(columns=["spend"], warn=3, crit=6))
    assert old == [{"column": "spend", "warn": 3, "crit": 6}]            # saved before per-column thresholds


def test_the_overall_switch_opens_the_column_list_and_off_columns_are_locked(layer_page):
    agg_on = {"index": "BRONZE_SILVER__AGGREGATE"}
    agg_off = {"index": "SILVER_GOLD__AGGREGATE"}
    cols = [{"index": layer_page._metric_index("BRONZE_SILVER", "spend")},
            {"index": layer_page._metric_index("BRONZE_SILVER", "clicks")}]
    on, locked, check_locked = layer_page.agg_inputs_state([True, False], cols, [True, False], [agg_on, agg_off])
    assert on == {"BRONZE_SILVER": True, "SILVER_GOLD": False}
    assert locked == {cols[0]["index"]: False, cols[1]["index"]: True}
    assert check_locked == {"BRONZE_SILVER__AGGREGATE": False, "SILVER_GOLD__AGGREGATE": True}


def test_next_on_step2_collects_per_column_thresholds_and_refuses_bad_input(layer_page):
    ids = [{"index": "BRONZE_SILVER__ROW_COUNT"}, {"index": "BRONZE_SILVER__AGGREGATE"}]
    box_ids = [{"index": "BRONZE_SILVER__ROW_COUNT"}]          # the aggregate row has no overall Warn / Crit boxes
    mid = [{"index": "BRONZE_SILVER||spend"}, {"index": "BRONZE_SILVER||clicks"}]

    def call(agg_on, m_en, m_warn, m_crit):
        return layer_page.next_step2(1, [True, agg_on], ids, [5], [10], box_ids, box_ids,
                                     m_en, mid, m_warn, m_crit, {})

    step, checks, alert = call(True, [True, False], [1, 4], [3, 8])
    assert step == 3
    assert checks["BRONZE_SILVER"]["ROW_COUNT"]["warn"] == 5.0 and checks["BRONZE_SILVER"]["ROW_COUNT"]["crit"] == 10.0
    assert checks["BRONZE_SILVER"]["AGGREGATE"]["warn"] is None and checks["BRONZE_SILVER"]["AGGREGATE"]["crit"] is None
    agg = checks["BRONZE_SILVER"]["AGGREGATE"]
    assert agg["columns"] == ["spend"] and agg["metrics"][0] == {"column": "spend", "enabled": True, "warn": 1.0, "crit": 3.0}
    assert agg["metrics"][1]["enabled"] is False
    out = call(True, [False, False], [1, 4], [3, 8])
    assert out[0] is layer_page.dash.no_update and "no column is selected" in _all_text(out[2])
    out = call(True, [True, False], [9, 4], [3, 8])
    assert "warning above its critical" in _all_text(out[2])
    assert call(False, [False, False], [1, 4], [3, 8])[0] == 3


def test_the_aggregate_row_has_no_overall_thresholds_but_the_other_checks_do(layer_page):
    state = {"BRONZE_SILVER": {c["id"]: {"enabled": True, "warn": c["warn"], "crit": c["crit"]}
                               for c in layer_page.CHECK_TYPES}}
    layers = [{"layer_name": "SILVER", "fqn": "c.s.sv"}]
    page = layer_page.build_step2(layers, state, "c.s.t")
    text = _all_text(page)
    assert "Default warn" not in text and "Default crit" not in text


def test_both_silver_and_gold_are_needed_before_leaving_step_1(layer_page, monkeypatch):
    monkeypatch.setattr(layer_page, "has_active_config", lambda fqn: False)
    problem = layer_page.layer_chain_problem
    assert problem([{"layer_name": "SILVER"}, {"layer_name": "GOLD"}]) == ""
    assert "Gold" in problem([{"layer_name": "SILVER"}]) and "Silver" in problem([{"layer_name": "GOLD"}])
    assert "more than once" in problem([{"layer_name": "SILVER"}, {"layer_name": "SILVER"}, {"layer_name": "GOLD"}])
    out = layer_page.next_step1(1, "c.s.t", ["SILVER"], [{"index": 0}], ["comms_media_prd"],
                                ["exposure_data_asset"], ["silver_t"], [92], [120], ["measurement_date"], "date", {})
    assert out[0] is layer_page.dash.no_update and "Gold" in _all_text(out[3])
    both = layer_page.next_step1(1, "c.s.t", ["SILVER", "GOLD"], [{"index": 0}, {"index": 1}],
                                 ["comms_media_prd"] * 2, ["exposure_data_asset"] * 2, ["silver_t", "gold_t"],
                                 [92, 92], [120, 60], ["measurement_date", "measurement_date"], "date", {})
    assert both[0] == 2 and both[1]["date_column"] == "date" and both[2][0]["date_column"] == "measurement_date"


def test_step_1_starts_with_silver_and_gold_in_the_test_catalog_and_schema(layer_page):
    text = _all_text(layer_page.build_step1({}, [], {}))
    assert text.count("comms_media_prd") >= 2 and text.count("exposure_data_asset") >= 2
    assert "SILVER" in text and "GOLD" in text


def test_saved_configuration_is_rebuilt_for_modify_and_newest_row_wins(layer_page):
    layers = [
        {"layer_name": "BRONZE", "source_fully_qualified_name": "c.s.t", "layer_fully_qualified_name": "c.s.t",
         "registered_by": "me", "registered_timestamp": "2026-12-04 10:00:00"},
        {"layer_name": "SILVER", "source_fully_qualified_name": "c.s.t", "layer_fully_qualified_name": "c.s.sv",
         "layer_catalog": "c", "layer_schema": "s", "layer_table": "sv", "expected_survival_rate": 0.9,
         "expected_latency_minutes": 60, "registered_timestamp": "2026-12-04 10:00:00"}]
    checks = [{"from_layer": "BRONZE", "to_layer": "SILVER", "check_type": "AGGREGATE",
               "default_warning_threshold": 2, "default_critical_threshold": 5, "created_timestamp": "2026-12-04"}]
    metrics = [
        {"check_type": "AGGREGATE", "from_layer": "BRONZE", "to_layer": "SILVER", "source_column": "spend",
         "warning_threshold": 1, "critical_threshold": 3, "created_timestamp": "2026-12-04"},
        {"check_type": "AGGREGATE", "from_layer": "BRONZE", "to_layer": "SILVER", "source_column": "spend",
         "warning_threshold": 9, "critical_threshold": 9, "created_timestamp": "2026-12-01"}]
    state = layer_page.build_existing_state(layers, checks, metrics)
    agg = state["checks"]["BRONZE_SILVER"]["AGGREGATE"]
    assert agg["enabled"] and agg["metrics"] == [{"column": "spend", "enabled": True, "warn": 1.0, "crit": 3.0}]
    assert state["layers"][0]["survival_rate"] == 90.0 and state["layers"][0]["latency"] == 60
    assert state["checks"]["BRONZE_SILVER"]["ROW_COUNT"]["enabled"] is False
    assert layer_page.build_existing_state([], [], []) is None


def test_modify_mode_only_applies_to_the_table_it_was_started_for(layer_page):
    assert layer_page.is_modifying({"modify": True, "source": "c.s.t"}, "c.s.t") is True
    assert layer_page.is_modifying({"modify": True, "source": "c.s.t"}, "c.s.other") is False
    assert layer_page.is_modifying({}, "c.s.t") is False and layer_page.is_modifying(None, "c.s.t") is False


def test_registered_table_check_reads_the_active_rows_and_raises_when_it_cannot(layer_page, monkeypatch):
    monkeypatch.setattr(layer_page, "execute_query", lambda sql, params=None, **k: _Frame([{"x": 1}]))
    assert layer_page.has_active_config("c.s.t") is True
    monkeypatch.setattr(layer_page, "execute_query", lambda sql, params=None, **k: _Frame([]))
    assert layer_page.has_active_config("c.s.t") is False
    def boom(*a, **k):
        raise RuntimeError("no warehouse")
    monkeypatch.setattr(layer_page, "execute_query", boom)
    with pytest.raises(RuntimeError):
        layer_page.has_active_config("c.s.t")


def test_deactivation_sql_keeps_only_the_new_rows_and_rejects_odd_ids(layer_page):
    new = "11111111-2222-4333-8444-555555555555"
    sql = layer_page.deactivate_previous_sql("uc2_layer_registry_b", "layer_id", [new])
    assert "SET is_active = false" in sql and f"layer_id NOT IN ('{new}')" in sql and ":fqn" in sql
    assert "NOT IN" not in layer_page.deactivate_previous_sql("uc2_layer_registry_b", "layer_id", [])
    with pytest.raises(ValueError):
        layer_page.deactivate_previous_sql("t", "id", ["x'); DROP TABLE y; --"])


def test_saving_a_new_registration_is_refused_when_the_table_is_already_configured(layer_page, monkeypatch):
    monkeypatch.setattr(layer_page, "has_active_config", lambda fqn: True)
    monkeypatch.setattr(layer_page, "get_connection", lambda: pytest.fail("must not open a connection"))
    done, body = layer_page.execute_onboarding(1, {"source_fqn": "c.s.t", "date_column": "date"},
                                               [{"date_column": "d"}], {}, {})
    assert done is True and "already has a layer reconciliation configuration" in _all_text(body)


def test_layer_registry_refuses_a_second_registration_of_the_same_layer(monkeypatch):
    queries = importlib.import_module("db.queries")
    seen = {}
    monkeypatch.setattr(queries, "execute_query", lambda sql, params=None, **k: seen.update(p=params) or _Frame([{"x": 1}]))
    assert queries.active_layer_exists("c.s.t", "BRONZE") is True
    assert set(v for k, v in seen["p"].items() if k.startswith("layer_")) == {"BRONZE", "RAW"}
    monkeypatch.setattr(queries, "execute_query", lambda *a, **k: _Frame([]))
    assert queries.active_layer_exists("c.s.t", "SILVER") is False


def test_an_aggregate_check_is_saved_without_overall_thresholds_but_other_checks_keep_theirs(layer_page, monkeypatch):
    writes = []
    monkeypatch.setattr(layer_page, "has_active_config", lambda fqn: False)
    monkeypatch.setattr(layer_page, "get_connection", lambda: types.SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(layer_page, "execute_write", lambda sql, params=None, conn=None: writes.append((sql, params)) or True)
    layers = [{"layer_name": "SILVER", "catalog": "c", "schema": "s", "table": "sv", "fqn": "c.s.sv",
               "survival_rate": 92, "latency": 120, "date_column": "measurement_date"}]
    checks = {"BRONZE_SILVER": {
        "ROW_COUNT": {"enabled": True, "warn": 5.0, "crit": 10.0},
        "AGGREGATE": {"enabled": True, "warn": None, "crit": None, "columns": ["spend"],
                      "metrics": [{"column": "spend", "enabled": True, "warn": 1.0, "crit": 3.0}]},
        "FRESHNESS": {"enabled": True, "warn": None, "crit": None}}}
    layer_page.execute_onboarding(1, {"source_fqn": "c.s.t", "date_column": "date"}, layers, checks, {})
    layer_insert = next((q, p) for q, p in writes if q.lstrip().startswith("INSERT") and "uc2_layer_registry_b" in q)
    assert "business_date_column" in layer_insert[0]
    assert set(layer_insert[1].values()) >= {"date", "measurement_date"}               # source and layer date columns
    sql, params = next((q, p) for q, p in writes if "INTO learning_dev.s819534.uc2_layer_check_config_b" in q
                       or "uc2_layer_check_config_b" in q and q.lstrip().startswith("INSERT"))
    assert sql.count("NULL") == 4 and "default_warning_threshold_1" not in params      # aggregate and data present
    assert params["default_warning_threshold_0"] == 5.0 and params["default_critical_threshold_0"] == 10.0
    assert [k for k in params if k.startswith("default_warning_threshold_")] == ["default_warning_threshold_0"]
    metric = next(p for q, p in writes if q.lstrip().startswith("INSERT") and "uc2_reconciliation_metric_config_b" in q)
    assert 1.0 in metric.values() and 3.0 in metric.values()


# ── Agent 2: one shared job, found or created by name; run now; results page ──

def test_the_reconciliation_job_is_created_once_daily_after_agent1_and_found_on_the_second_call(fake_jobs):
    first = onboarding._ensure_shared_job("reconciliation")
    body = fake_jobs.created[-1]
    assert first["created"] and body["name"] == "DataSentinel Agent2 - Layer Reconciliation, AI Summary and Alerts"
    assert body["schedule"]["quartz_cron_expression"] == "0 0 7 * * ?" and body["schedule"]["timezone_id"] == "UTC"
    assert [t["task_key"] for t in body["tasks"]] == ["reconciliation", "cond_ai_summary", "ai_summary", "alerts"]
    paths = [t.get("notebook_task", {}).get("notebook_path", "") for t in body["tasks"]]
    assert [p.rsplit("/", 2)[-2:] for p in paths if p] == [["pipeline", "01_reconciliation_agent"],
                                                           ["pipeline", "02_ai_summarization"],
                                                           ["pipeline", "03_alert_dispatcher"]]
    assert all("/agent2/pipeline/" in p for p in paths if p)
    assert {p["name"] for p in body["parameters"]} == {"business_date", "table_filter", "triggered_by", "catalog", "schema"}
    cond = next(t for t in body["tasks"] if t["task_key"] == "cond_ai_summary")
    assert "timeout_seconds" not in cond                                  # the Jobs API rejects a timed condition task
    assert cond["condition_task"]["left"] == "{{tasks.reconciliation.values.ai_pending_run_ids}}"
    ai = next(t for t in body["tasks"] if t["task_key"] == "ai_summary")
    assert ai["depends_on"] == [{"task_key": "cond_ai_summary", "outcome": "false"}]
    alerts = next(t for t in body["tasks"] if t["task_key"] == "alerts")
    assert [d["task_key"] for d in alerts["depends_on"]] == ["cond_ai_summary", "ai_summary"]
    assert alerts["run_if"] == "NONE_FAILED"                      # alerts still go out when the AI summary is skipped
    again = onboarding._ensure_shared_job("reconciliation")
    assert again["ok"] and not again["created"] and len(fake_jobs.created) == 1


def test_run_now_passes_the_table_the_user_and_leaves_the_day_to_the_job(fake_jobs, monkeypatch):
    from db import connection
    monkeypatch.setattr(connection, "DATABRICKS_HOST", "adb.example.net")
    out = connection.start_job_run("reconciliation", {"business_date": "", "table_filter": "c.s.t",
                                                      "triggered_by": "UI:me@x.com"}, w=fake_jobs)
    assert out["ok"] and out["run_id"] == 777 and out["run_url"].endswith(f"/jobs/{out['job_id']}/runs/777")
    assert fake_jobs.runs[-1][1] == {"business_date": "", "table_filter": "c.s.t", "triggered_by": "UI:me@x.com"}
    fake_jobs.missing_notebooks = {f"{onboarding.AGENT1_NOTEBOOK_ROOT}/agent2/pipeline/01_reconciliation_agent"}
    fake_jobs.jobs = {}
    failed = connection.start_job_run("reconciliation", {}, w=fake_jobs)
    assert not failed["ok"] and "01_reconciliation_agent" in failed["message"]


def test_results_page_shows_the_stored_deviation_the_error_text_and_who_triggered_the_run():
    src = (ADMIN_UI_ROOT / "pages" / "reconciliation.py").read_text()
    assert "compute_signed_deviation(" not in src                      # the stored deviation is shown, never recomputed
    assert 'signed_dev = safe_float(dev_raw)' in src
    assert '"message"' in src and 'json.loads(r.get("check_detail")' in src      # an ERROR row says why
    assert '"triggered_by"' in src and "recon-run-now-btn" in src and "start_job_run(" in src
    queries = (ADMIN_UI_ROOT / "db" / "queries.py").read_text()
    assert "triggered_by," in queries and "WHEN 'ERROR'    THEN 0" in queries


def test_day_column_suggestion_never_offers_load_times_and_falls_back_to_snapshot(layer_page):
    measurement_bronze = [("id", "bigint"), ("date", "string"), ("__START_AT", "string"), ("__END_AT", "string"),
                          ("spotPlays", "bigint")]
    measurement_silver = [("measurement_date", "date"), ("updated", "timestamp"), ("start_date", "date"), ("reach", "bigint")]
    placement = [("id", "bigint"), ("start_date", "date"), ("end_date", "date"), ("__START_AT", "string"), ("__END_AT", "string")]
    assert layer_page.suggest_day_column(measurement_bronze) == "date"
    assert layer_page.suggest_day_column(measurement_silver, prefer="date") == "measurement_date"
    assert layer_page.suggest_day_column(placement) is None                      # flight dates and load times: no day
    options, selected = layer_page.day_column_options(placement, None)
    assert selected == layer_page.SNAPSHOT and [o["value"] for o in options] == [layer_page.SNAPSHOT]
    options, selected = layer_page.day_column_options(measurement_bronze, "date")
    assert "★ suggested" in options[0]["label"] and selected == "date" and "__START_AT" not in [o["value"] for o in options]
    assert layer_page.day_column_options(measurement_bronze, "date", current="id")[1] == "id"   # a kept choice wins


def test_day_column_suggestion_for_the_real_barrows_tables(layer_page):
    def cols(*names):
        return [(n, "timestamp" if n in ("updated", "media_updated", "_commit_timestamp", "created") else
                 "date" if n in ("measurement_date", "start_date", "end_date") else "string") for n in names]

    def chain(source, *layers):
        picked = [layer_page.suggest_day_column(source)]
        for layer in layers:
            prefer = picked[0] if picked[0] else None
            picked.append(layer_page.suggest_day_column(layer, prefer) if picked[0] else None)
        return [p or layer_page.SNAPSHOT for p in picked]

    meas = chain(cols("date", "updated", "__START_AT", "__END_AT"),
                 cols("measurement_date", "media_updated", "updated", "_commit_timestamp"),
                 cols("measurement_date", "media_updated", "updated"))
    assert meas == ["date", "measurement_date", "measurement_date"]
    offered = [o["value"] for o in layer_page.day_column_options(cols("measurement_date", "media_updated", "updated", "_commit_timestamp"), "measurement_date")[0]]
    assert offered == ["measurement_date", layer_page.SNAPSHOT]
    for _ in ("placement", "campaign"):
        assert chain(cols("updated", "__START_AT", "__END_AT"),
                     cols("start_date", "end_date", "created", "updated", "_commit_timestamp"),
                     cols("start_date", "end_date", "created", "updated")) == [layer_page.SNAPSHOT] * 3
    assert layer_page.day_column_options(cols("start_date", "updated"), None, current=None)[1] == layer_page.SNAPSHOT
