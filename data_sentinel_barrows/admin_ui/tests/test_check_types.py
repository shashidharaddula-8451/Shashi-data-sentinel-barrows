import importlib
import pathlib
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


# ── Job schedules step: cron helpers and the two per-table jobs ──────────

def test_quartz_cron_builder_and_validator():
    b = onboarding._build_quartz_cron
    assert b("DAILY", 15, 0) == "0 0 15 * * ?"
    assert b("HOURLY", minute=30) == "0 30 * * * ?"
    assert b("WEEKLY", 9, 5, "FRI") == "0 5 9 ? * FRI"
    assert b("CUSTOM", custom="  0 30 14 * * ?  ") == "0 30 14 * * ?"
    assert b("DAILY", 99, -4) == "0 0 23 * * ?"            # clamped, never invalid
    v = onboarding._validate_quartz_cron
    for ok in ("0 0 15 * * ?", "0 30 * * * ?", "0 5 9 ? * FRI", "0 0 12 1 * ? 2030", "0 0 2 1,15 * ?"):
        assert v(ok) is None, ok
    for bad in ("", "0 0 15 * *", "0 0 15 * * *", "0 0 15 ? * ?", "0 0 15 * * ?; DROP"):
        assert v(bad), bad


def test_baseline_runs_on_the_1st_and_15th():
    assert onboarding._build_baseline_cron(2, 0) == "0 0 2 1,15 * ?"
    assert onboarding._build_baseline_cron(99, -5) == "0 0 23 1,15 * ?"
    assert onboarding._validate_quartz_cron(onboarding._build_baseline_cron(6, 30)) is None
    assert onboarding._describe_baseline_schedule(2, 0, "UTC") == "1st and 15th of every month at 02:00 UTC"


def test_schedule_description_and_job_names_follow_the_table_name():
    assert onboarding._describe_schedule("DAILY", 15, 0, "MON", "UTC") == "Every day at 15:00 UTC"
    assert onboarding._describe_schedule("WEEKLY", 9, 5, "FRI", "Asia/Kolkata") == "Every FRI at 09:05 Asia/Kolkata"
    assert onboarding._describe_schedule("HOURLY", 0, 7, "MON", "UTC").startswith("Every hour at minute 07")
    meta = {"catalog": "comms_media_prd", "schema": "exposure_data_asset",
            "table_name": "bronze_barrows_campaign"}
    assert onboarding._table_job_names(meta, "baseline") == (
        "bronze_barrows_campaign - baseline",
        "comms_media_prd.exposure_data_asset.bronze_barrows_campaign - baseline")
    assert onboarding._table_job_names(meta, "validation")[0] == "bronze_barrows_campaign - validation"
    assert len(onboarding._table_job_names(dict(meta, table_name="x" * 300), "baseline")[0]) == 100


class _NS:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _FakeJobsApi:
    """Just enough of w.jobs to prove create / update-in-place / pause / run_now."""
    def __init__(self, templates):
        self.templates, self.jobs, self.next_id = templates, {}, 1000
        self.fail_create, self.runs = False, []

    def get(self, job_id):
        return _NS(settings=self.templates[int(job_id)])

    def list(self, name=None):
        return [_NS(job_id=i, settings=s) for i, s in self.jobs.items() if s.name == name]

    def create(self, **kw):
        if self.fail_create:
            raise RuntimeError("PERMISSION_DENIED: cannot create jobs")
        self.next_id += 1
        self.jobs[self.next_id] = _NS(**kw)
        return _NS(job_id=self.next_id)

    def reset(self, job_id, new_settings):
        self.jobs[job_id] = new_settings

    def update(self, job_id, new_settings):
        self.jobs[job_id].schedule = new_settings.schedule

    def run_now(self, job_id, job_parameters):
        self.runs.append((job_id, job_parameters))
        return _NS(run_id=777)


@pytest.fixture
def fake_jobs(monkeypatch):
    jobs_mod = types.ModuleType("databricks.sdk.service.jobs")
    for cls in ("CronSchedule", "JobParameterDefinition", "QueueSettings",
                "JobEmailNotifications", "JobSettings"):
        setattr(jobs_mod, cls, type(cls, (_NS,), {}))
    jobs_mod.PauseStatus = types.SimpleNamespace(PAUSED="PAUSED", UNPAUSED="UNPAUSED")
    service_mod = types.ModuleType("databricks.sdk.service")
    service_mod.jobs = jobs_mod
    for name, mod in (("databricks.sdk", types.ModuleType("databricks.sdk")),
                      ("databricks.sdk.service", service_mod),
                      ("databricks.sdk.service.jobs", jobs_mod)):
        monkeypatch.setitem(sys.modules, name, mod)

    def template(name, tasks, params):
        return _NS(name=name, tasks=tasks, tags={"agent": "agent_1"},
                   parameters=[_NS(name=n, default=d) for n, d in params],
                   environments=None, job_clusters=None, timeout_seconds=None, health=None)

    api = _FakeJobsApi({
        110: template("agent_1_baseline", ["baseline"],
                      [("catalog", "learning_dev"), ("run_mode", "INITIAL"), ("table_filter", ""),
                       ("refresh_days", "1,15")]),
        111: template("agent_1_validation", ["validation", "ai_summary(run_job)"],
                      [("catalog", "learning_dev"), ("table_filter", ""), ("triggered_by", "X")]),
    })
    monkeypatch.setattr(onboarding, "_workspace_client_pat", lambda: _NS(jobs=api))
    monkeypatch.setattr(onboarding, "DS_AGENT1_BASELINE_JOB_ID", "110")
    monkeypatch.setattr(onboarding, "DS_AGENT1_VALIDATION_JOB_ID", "111")
    monkeypatch.setattr(onboarding, "DATABRICKS_HOST", "adb.example.net")
    return api


TABLE = {"catalog": "c", "schema": "s", "table_name": "t", "fqn": "c.s.t", "owner_email": "me@x.com"}
VAL_SCHED = {"enabled": True, "cron": "0 0 15 * * ?", "timezone": "UTC", "paused": False}
BL_SCHED = {"enabled": True, "cron": "0 0 2 1,15 * ?", "timezone": "UTC", "paused": False}


def _job_named(api, name):
    return next(s for s in api.jobs.values() if s.name == name)


def test_each_table_gets_a_baseline_and_a_validation_job_named_after_it(fake_jobs):
    bl = onboarding._upsert_table_job(TABLE, "baseline", BL_SCHED)
    val = onboarding._upsert_table_job(TABLE, "validation", VAL_SCHED)
    assert (bl["action"], bl["name"]) == ("created", "t - baseline")
    assert (val["action"], val["name"]) == ("created", "t - validation")
    assert bl["job_url"].startswith("https://adb.example.net/jobs/")
    assert len(fake_jobs.jobs) == 2

    b = _job_named(fake_jobs, "t - baseline")
    assert b.tasks == ["baseline"] and b.schedule.quartz_cron_expression == "0 0 2 1,15 * ?"
    assert {p.name: p.default for p in b.parameters} == {
        "catalog": "learning_dev", "run_mode": "SCHEDULED", "table_filter": "c.s.t", "refresh_days": "1,15"}
    assert b.tags["table"] == "c.s.t" and b.tags["kind"] == "baseline" and b.tags["agent"] == "agent_1"

    v = _job_named(fake_jobs, "t - validation")
    assert v.tasks == ["validation", "ai_summary(run_job)"]        # same pipeline as the shared job
    assert {p.name: p.default for p in v.parameters} == {
        "catalog": "learning_dev", "table_filter": "c.s.t", "triggered_by": "SCHEDULED"}
    assert v.tags["kind"] == "validation" and v.tags["owner"] == "me@x.com"
    assert v.email_notifications.on_failure == ["me@x.com"] and v.max_concurrent_runs == 1
    assert v.schedule.pause_status == "UNPAUSED"


def test_modify_updates_the_same_jobs_instead_of_creating_more(fake_jobs):
    first = {k: onboarding._upsert_table_job(TABLE, k, s)
             for k, s in (("baseline", BL_SCHED), ("validation", VAL_SCHED))}
    again = onboarding._upsert_table_job(
        TABLE, "validation", dict(VAL_SCHED, cron="0 30 6 * * ?", timezone="Asia/Kolkata", paused=True))
    assert again["action"] == "updated" and again["job_id"] == first["validation"]["job_id"]
    assert onboarding._upsert_table_job(TABLE, "baseline", BL_SCHED)["job_id"] == first["baseline"]["job_id"]
    assert len(fake_jobs.jobs) == 2
    sch = _job_named(fake_jobs, "t - validation").schedule
    assert (sch.quartz_cron_expression, sch.timezone_id, sch.pause_status) == (
        "0 30 6 * * ?", "Asia/Kolkata", "PAUSED")


def test_same_table_name_in_another_schema_gets_its_own_longer_name(fake_jobs):
    onboarding._upsert_table_job(TABLE, "baseline", BL_SCHED)
    other = dict(TABLE, catalog="c2", fqn="c2.s.t")
    r = onboarding._upsert_table_job(other, "baseline", BL_SCHED)
    assert r["action"] == "created" and r["name"] == "c2.s.t - baseline"
    assert len(fake_jobs.jobs) == 2
    # re-running either table finds ITS job and never touches the other one
    assert onboarding._upsert_table_job(other, "baseline", BL_SCHED)["name"] == "c2.s.t - baseline"
    assert onboarding._upsert_table_job(TABLE, "baseline", BL_SCHED)["name"] == "t - baseline"
    assert len(fake_jobs.jobs) == 2


def test_scheduling_off_never_creates_and_only_pauses(fake_jobs):
    off = dict(VAL_SCHED, enabled=False)
    assert onboarding._upsert_table_job(TABLE, "validation", off)["action"] == "skipped"
    assert fake_jobs.jobs == {}
    created = onboarding._upsert_table_job(TABLE, "validation", VAL_SCHED)
    assert onboarding._upsert_table_job(TABLE, "validation", off)["action"] == "paused"
    sch = fake_jobs.jobs[created["job_id"]].schedule
    assert sch.pause_status == "PAUSED" and sch.quartz_cron_expression == "0 0 15 * * ?"
    assert onboarding._upsert_table_job(TABLE, "validation", off)["action"] == "unchanged"
    assert len(fake_jobs.jobs) == 1


def test_job_problems_are_reported_not_raised(fake_jobs, monkeypatch):
    fake_jobs.fail_create = True
    r = onboarding._upsert_table_job(TABLE, "baseline", BL_SCHED)
    assert not r["ok"] and "PERMISSION_DENIED" in r["message"]
    monkeypatch.setattr(onboarding, "DS_AGENT1_BASELINE_JOB_ID", "")
    r = onboarding._upsert_table_job(TABLE, "baseline", BL_SCHED)
    assert not r["ok"] and "DS_AGENT1_BASELINE_JOB_ID" in r["message"]


def test_initial_baseline_runs_on_the_tables_own_job(fake_jobs):
    meta = dict(TABLE)
    baseline = {"baseline_mode": onboarding.BASELINE_MODE_CUSTOM,
                "window_start": "2026-10-15", "window_end": "2026-11-14"}
    own = onboarding._trigger_agent1_baseline_job(meta, baseline, job_id=1005)
    assert own["ok"] and fake_jobs.runs[-1][0] == 1005
    assert fake_jobs.runs[-1][1]["table_filter"] == "c.s.t" and fake_jobs.runs[-1][1]["run_mode"] == "CUSTOM"
    assert own["run_url"] == "https://adb.example.net/jobs/1005/runs/777"
    shared = onboarding._trigger_agent1_baseline_job(meta, baseline)          # no own job -> shared one
    assert shared["ok"] and fake_jobs.runs[-1][0] == 110


def test_review_summary_names_both_jobs():
    meta = {"table_name": "t", "fqn": "c.s.t"}
    bl = onboarding._job_summary(meta, {"baseline_schedule": {
        "enabled": True, "hour": 2, "minute": 0, "timezone": "UTC", "paused": False}}, "baseline")
    assert bl == "t - baseline · 1st and 15th of every month at 02:00 UTC · active"
    val = onboarding._job_summary(meta, {"validation_schedule": {
        "enabled": True, "frequency": "DAILY", "hour": 15, "minute": 0, "timezone": "UTC", "paused": True}},
        "validation")
    assert val == "t - validation · Every day at 15:00 UTC · paused"
    assert onboarding._job_summary(meta, {}, "baseline").startswith("Not scheduled")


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


def _metric(col, check, metric, mean):
    return {"column_name": col, "check_type": check, "metric_name": metric,
            "mean_value": str(mean), "mean_raw": mean}


def test_compare_shows_percent_change_new_and_same_rows(baselines_page):
    cmp = baselines_page.compare_with_previous
    prev = [_metric("__table__", "VOLUME_ANOMALY", "daily_row_count", 1000.0),
            _metric("reach", "NULL_SPIKE", "null_rate", 0.0977),
            _metric("id", "SCHEMA_CONFORMANCE", "schema_col:bigint", 1.0),
            _metric("gone", "NULL_SPIKE", "null_rate", 0.1)]
    cur = [_metric("__table__", "VOLUME_ANOMALY", "daily_row_count", 1250.0),
           _metric("reach", "NULL_SPIKE", "null_rate", 0.0977),
           _metric("id", "SCHEMA_CONFORMANCE", "schema_col:bigint", 1.0),
           _metric("placementId", "SCHEMA_CONFORMANCE", "schema_col:string", 1.0),
           _metric("x", "NUMERIC_RANGE", "value_distribution", 5.0)]
    rows, only_prev = cmp(cur, prev)
    by = {(r["column_name"], r["metric_name"]): r for r in rows}
    assert by[("__table__", "daily_row_count")]["change"] == "+25.0%"
    assert by[("reach", "null_rate")]["change"] == "+0.0%"          # raw values, not the rounded 0.10
    assert by[("id", "schema_col:bigint")]["change"] == "same"
    assert by[("placementId", "schema_col:string")]["change"] == "new"
    assert by[("x", "value_distribution")]["change"] == "new"
    assert only_prev == 1                                           # 'gone' only exists in the previous version
    first, _ = cmp(cur, [])
    assert all(r["change"] == "—" for r in first)                   # first version: nothing to compare with
    zero_prev = cmp([_metric("a", "NULL_SPIKE", "null_rate", 0.2)], [_metric("a", "NULL_SPIKE", "null_rate", 0.0)])[0]
    assert zero_prev[0]["change"] == "n/a (was 0)"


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
                "explanation": "Team rule: campaign and placement tables are versioned.",
                "candidates": [{"name": "__START_AT", "dtype": "string", "why": ""}], "is_scd2": True}
    alert = onboarding.show_date_justification("__START_AT", analysis)
    text = _all_text(alert)
    assert "134 different days" in text and "Suggested by team rule" in text and "Dates run from" in text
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


def _step4(prior, mode=None, lag=1, start="2026-10-01", end="2026-11-01", options=()):
    mode = mode or onboarding.BASELINE_MODE_CUSTOM
    return onboarding.next_step4(1, mode, lag, 1, start, end, list(options), prior)[1]


def test_any_edit_recomputes_the_baseline_even_if_only_a_threshold_changed():
    assert _step3(dict(MOD_BASELINE, recompute=False))["recompute"] is True
    default_window = _step4(dict(MOD_BASELINE, recompute=False), mode=onboarding.BASELINE_MODE_LAST30)
    custom_window = _step4(dict(MOD_BASELINE, recompute=False), start="2026-10-16", end="2026-11-15")
    for result in (default_window, custom_window):
        assert result["recompute"] is True and result["recompute_checked"] == ["recompute"]
        assert result["is_modify_flow"] is True
    assert (custom_window["window_start"], custom_window["window_end"]) == ("2026-10-16", "2026-11-15")
    assert default_window["baseline_mode"] == onboarding.BASELINE_MODE_LAST30


def test_new_onboarding_still_follows_its_own_option():
    assert _step4({}, options=["recompute"])["recompute"] is True
    assert _step4({}, options=[])["recompute"] is False
    assert _step4({}, options=["recompute"])["is_modify_flow"] is False


def test_step4_tells_the_user_the_baseline_will_be_recomputed_when_editing():
    edit = _all_text(onboarding.build_step4(dict(MOD_BASELINE, window_start="2026-10-01", window_end="2026-11-01")))
    assert "The baseline will be recomputed." in edit and "last 30 complete days" in edit
    assert _find(onboarding.build_step4(MOD_BASELINE), "ob-baseline-options-visible")["options"][0]["disabled"] is True
    new = _all_text(onboarding.build_step4({}))
    assert "The baseline will be recomputed." not in new and "always triggered for new onboarding" in new


def test_review_texts_for_recompute_and_thresholds():
    assert onboarding._recompute_summary({"is_modify_flow": True}, True).startswith("Yes: the table is being edited")
    assert onboarding._recompute_summary({}, True) == "Yes"
    assert onboarding._recompute_summary({}, False) == "No"
    assert onboarding._fmt_threshold(5, "PARTITION_FRESHNESS") == "5 days"
    assert onboarding._fmt_threshold(1.0, "PARTITION_FRESHNESS") == "1 day"
    assert onboarding._fmt_threshold(20, "VOLUME_ANOMALY") == "20%"
    assert onboarding._fmt_threshold(None, "VOLUME_ANOMALY") == "—"


def test_review_says_whether_a_job_is_created_or_updated(fake_jobs):
    meta = {"catalog": "c", "schema": "s", "table_name": "t", "fqn": "c.s.t"}
    baseline = {"validation_schedule": {"enabled": True, "frequency": "DAILY", "hour": 15, "minute": 0,
                                        "timezone": "UTC", "paused": False, "cron": "0 0 15 * * ?"}}
    assert onboarding._job_review_line(meta, baseline, "validation").endswith("will create a new job")
    onboarding._upsert_table_job(dict(meta, owner_email=""), "validation", baseline["validation_schedule"])
    assert "will update the existing job (id" in onboarding._job_review_line(meta, baseline, "validation")
    off = {"validation_schedule": {"enabled": False}}
    assert onboarding._job_review_line(meta, off, "validation").startswith("Not scheduled")


@pytest.fixture
def save_flow(monkeypatch):
    """run_onboarding with the registry write and the Databricks calls faked; records the order."""
    calls = []
    monkeypatch.setattr(onboarding, "_run_onboarding", lambda *a, **k: {"all_ok": True})

    def upsert(table_meta, kind, schedule):
        calls.append(("upsert", kind))
        return {"ok": True, "kind": kind, "action": "updated", "job_id": 500 if kind == "baseline" else 600,
                "name": f"t - {kind}", "cron": schedule.get("cron"), "timezone": "UTC", "paused": False}

    def trigger(table_meta, baseline, job_id=None):
        calls.append(("run_baseline", job_id, baseline.get("window_start"), baseline.get("window_end"),
                      baseline.get("baseline_mode")))
        return {"ok": True, "run_id": 9, "run_url": "u", "job_parameters": {}}

    monkeypatch.setattr(onboarding, "_upsert_table_job", upsert)
    monkeypatch.setattr(onboarding, "_trigger_agent1_baseline_job", trigger)
    monkeypatch.setattr(onboarding, "_persist_last_baseline_run_id", lambda *a, **k: None)
    return calls


SAVE_META = {"catalog": "c", "schema": "s", "table_name": "t", "fqn": "c.s.t"}
SCHEDULES = {"validation_schedule": {"enabled": True, "cron": "0 0 15 * * ?"},
             "baseline_schedule": {"enabled": True, "cron": "0 0 2 1,15 * ?"}}


def _save(baseline, sid):
    return onboarding.run_onboarding({"pending": True, "submission_id": sid}, SAVE_META, {}, {}, baseline)


def test_saving_an_edit_updates_the_baseline_job_runs_it_with_the_chosen_window_then_updates_validation(save_flow):
    baseline = dict(SCHEDULES, is_modify_flow=True, recompute=True, baseline_mode="CUSTOM_DATES",
                    window_start="2026-10-16", window_end="2026-11-15")
    _, st, _, _ = _save(baseline, "edit-1")
    assert save_flow == [("upsert", "baseline"),
                         ("run_baseline", 500, "2026-10-16", "2026-11-15", "CUSTOM_DATES"),
                         ("upsert", "validation")]
    assert st["baseline_job_id"] == 500 and st["baseline_run_id"] == 9 and st["is_edit"] is True
    assert st["baseline_job"]["action"] == "updated" and st["validation_job"]["action"] == "updated"
    body = _all_text(onboarding._render_baseline_modal_status(st))
    assert "Baseline recomputed because the table was edited." in body
    assert "Baseline job updated" in body and "Validation job updated" in body


def test_saving_an_edit_with_the_default_window_runs_the_baseline_too(save_flow):
    baseline = dict(SCHEDULES, is_modify_flow=True, recompute=True, baseline_mode="LAST_30_COMPLETE_DAYS",
                    window_start="2026-11-01", window_end="2026-11-30")
    _, st, _, _ = _save(baseline, "edit-2")
    assert ("run_baseline", 500, "2026-11-01", "2026-11-30", "LAST_30_COMPLETE_DAYS") in save_flow
    assert st["baseline_run_id"] == 9


def test_saving_without_a_schedule_step_still_recomputes_and_reports_the_jobs_unchanged(save_flow):
    _, st, _, _ = _save({"is_modify_flow": True, "recompute": True, "window_start": "a", "window_end": "b"}, "edit-3")
    assert [c[0] for c in save_flow] == ["run_baseline"] and save_flow[0][1] is None    # shared job as fallback
    assert st["baseline_job"]["action"] == "unchanged" and st["validation_job"]["action"] == "unchanged"


def test_a_failed_registry_save_touches_no_jobs_and_runs_no_baseline(save_flow, monkeypatch):
    monkeypatch.setattr(onboarding, "_run_onboarding", lambda *a, **k: {"all_ok": False})
    _, st, _, _ = _save(dict(SCHEDULES, is_modify_flow=True, recompute=True), "edit-4")
    assert save_flow == [] and "validation_job" not in st and "baseline_job" not in st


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
                              dict(SCHEDULES, is_modify_flow=True, recompute=True))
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
    assert "no baseline, no jobs" in text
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
    assert baseline["recompute"] is True and baseline["baseline_mode"] == onboarding.BASELINE_MODE_LAST30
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
    assert (s["newbasel"]["active_from"], s["newbasel"]["active_until"]) == ("2026-11-15 02:00:00", "now")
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
