"""
Guard: every check the UI offers must be handled by the Agent 1 notebooks.
If you add a check to the wizard / Validations page, add its logic to
01_baseline_computation and 02_validation_agent first (or hide it from the UI).
"""
import importlib.util
import json
import pathlib
import sys
import types

ADMIN_UI = pathlib.Path(__file__).resolve().parents[1]
PIPELINE = ADMIN_UI.parent / "agent1" / "pipeline"
if str(ADMIN_UI) not in sys.path:
    sys.path.insert(0, str(ADMIN_UI))

from components import column_check_rules as rules  # noqa: E402

_spec = importlib.util.spec_from_file_location("ds_settings", ADMIN_UI / "config" / "settings.py")
settings = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(settings)

# Names the wizard stores vs the canonical names the notebooks use.
ALIASES = {"SCHEMA_DRIFT": "SCHEMA_CONFORMANCE", "DUPLICATE_CHECK": "DUPLICATE_INGESTION"}
WIZARD_TABLE_CHECKS = ["VOLUME_ANOMALY", "SCHEMA_DRIFT", "DUPLICATE_CHECK",
                       "PARTITION_FRESHNESS", "MALFORMED_RECORDS"]


def _code(notebook: str) -> str:
    nb = json.loads((PIPELINE / f"{notebook}.ipynb").read_text())
    return "\n".join("".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code")


VALIDATION = _code("02_validation_agent")
BASELINE = _code("01_baseline_computation")


def _validated(check: str) -> bool:
    return f'val_name == "{ALIASES.get(check, check)}"' in VALIDATION


def _offered_column_checks():
    offered = {c for checks in rules._BASE_CHECKS.values() for c in checks} | {"FORMAT_PATTERN"}
    return (offered | set(settings.COLUMN_LEVEL_VALIDATIONS)) - set(settings.HIDDEN_VALIDATIONS)


def test_every_offered_table_check_is_validated():
    offered = (set(WIZARD_TABLE_CHECKS) | set(settings.TABLE_LEVEL_VALIDATIONS)) - set(settings.HIDDEN_VALIDATIONS)
    missing = sorted(c for c in offered if not _validated(c))
    assert not missing, f"offered in the UI but not handled by 02_validation_agent: {missing}"


def test_every_offered_column_check_is_validated():
    missing = sorted(c for c in _offered_column_checks() if not _validated(c))
    assert not missing, f"offered in the UI but not handled by 02_validation_agent: {missing}"


def test_new_checks_have_baseline_logic():
    # checks whose baseline step was added with the rule-based wizard
    needs_baseline_block = [
        "DUPLICATE_INGESTION", "PARTITION_FRESHNESS", "SCHEMA_CONFORMANCE",
        "FORMAT_PATTERN", "DISTRIBUTION_DRIFT", "DATE_VALIDITY", "REFERENTIAL_INTEGRITY",
        "CATEGORICAL_DOMAIN",
    ]
    missing = [c for c in needs_baseline_block
               if f'"{c}" in table_validations' not in BASELINE
               and f'"{c}" in checks_for_col' not in BASELINE]
    assert not missing, f"no baseline step in 01_baseline_computation for: {missing}"


def test_nothing_offered_is_marked_coming_soon():
    assert "COMING_SOON_VALIDATIONS = set()" in (ADMIN_UI / "pages" / "validations.py").read_text()
    assert "COMING_SOON_CHECKS = set()" in (ADMIN_UI / "pages" / "onboarding.py").read_text()


def test_hidden_validations_really_have_no_logic():
    # if logic is added for a hidden check, remove it from HIDDEN_VALIDATIONS
    for check in settings.HIDDEN_VALIDATIONS:
        assert not _validated(check), f"{check} now has logic - unhide it in config/settings.py"


def test_baseline_job_fails_when_no_baseline_was_produced():
    # a green job with 0 records would leave validation on a stale baseline unnoticed
    assert "Baseline computation incomplete" in BASELINE
    assert "tables_failed > 0" in BASELINE and "records_written == 0" in BASELINE


def test_validation_uses_the_newest_completed_baseline_only():
    start = VALIDATION.index("def resolve_baseline_version")
    body = VALIDATION[start:VALIDATION.index("def load_baseline", start)]
    # the old rule made a new baseline wait for its window / effective date; the new one does not
    assert 'F.col("window_end") <' not in body and 'F.col("effective_date") <=' not in body
    assert 'orderBy(F.col("computed_timestamp").desc()' in body
    assert "VALID" in body and "INSUFFICIENT_DATA" in body             # only usable baselines count


# ── Volume baseline per day type (weekday / weekend) ──────────────────────

def _volume_check(count):
    """check_volume_anomaly lifted out of the notebook and run against a fake table."""
    import datetime as dt
    start = VALIDATION.index("def _tbl_thresholds")
    end = VALIDATION.index("def load_schema_snapshot")

    class _Df:
        columns = ["__START_AT"]

        def filter(self, *_):
            return self
        def count(self):
            return count

    class _F:
        @staticmethod
        def lit(v):
            return v

    ns = {"datetime": dt.datetime, "date": dt.date, "F": _F, "load_scoped_table": lambda *a: _Df(),
          "biz_date_expr": lambda c: 0, "parse_custom_parameters": lambda v: {},
          "build_result": lambda **kw: kw, "STATUS_INFO": "INFO", "STATUS_PASS": "PASS",
          "STATUS_WARNING": "WARNING", "STATUS_CRITICAL": "CRITICAL", "STATUS_ERROR": "ERROR"}
    exec(VALIDATION[start:end], ns)
    return ns["check_volume_anomaly"]


def _base(mean, enough=True):
    return {"mean_value": mean, "stddev_value": 1.0, "min_value": 1.0, "max_value": 9.0,
            "is_sufficient_data": enough}


def test_a_weekend_day_is_compared_with_the_weekend_baseline():
    import datetime as dt
    check = _volume_check(2900)
    sunday, tuesday = dt.date(2026, 11, 29), dt.date(2026, 12, 1)
    groups = {"WEEKDAY": _base(4000.0), "WEEKEND": _base(3000.0)}
    r = check("t", sunday, "__START_AT", {}, _base(3600.0), "run", groups)
    assert r["check_detail"]["baseline_used"] == "WEEKEND" and r["check_status"] == "PASS"
    r = _volume_check(2900)("t", tuesday, "__START_AT", {}, _base(3600.0), "run", groups)
    assert r["check_detail"]["baseline_used"] == "WEEKDAY" and r["check_status"] == "WARNING"   # -27.5% vs 4000


def test_a_group_without_enough_days_falls_back_to_the_all_days_baseline():
    import datetime as dt
    check = _volume_check(3500)
    groups = {"WEEKEND": _base(3000.0, enough=False)}
    r = check("t", dt.date(2026, 11, 29), "__START_AT", {}, _base(3600.0), "run", groups)
    assert r["check_detail"]["baseline_used"] == "ALL_DAYS" and r["baseline_value"] == 3600.0
    r = check("t", dt.date(2026, 11, 29), "__START_AT", {}, _base(3600.0), "run")    # no groups at all
    assert r["check_detail"]["baseline_used"] == "ALL_DAYS"


def test_baseline_notebook_stores_weekday_and_weekend_volume_with_fewer_required_days():
    assert "MIN_GROUP_SAMPLE_COUNT = 8" in BASELINE
    assert 'metric_name = "daily_row_count_" + day_type.lower()' in BASELINE
    assert "min_samples = MIN_GROUP_SAMPLE_COUNT" in BASELINE
    assert 'F.dayofweek("biz_day").isin(1, 7)' in BASELINE                  # Sunday = 1, Saturday = 7
    # the all-days baseline is looked up by name so the group rows can never be picked instead
    assert 'load_baseline(fqn, "VOLUME_ANOMALY", "__table__", "daily_row_count")' in VALIDATION


# ── Daily run: catch-up, landed check, skip days already validated ────────

def _planner(done, last_commit, manual=None):
    """plan_table_days lifted out of the notebook, with the table reads faked."""
    import datetime as dt
    start = VALIDATION.index("from datetime import time as _time")
    end = VALIDATION.index("work_items = []")
    ns = {"date": dt.date, "datetime": dt.datetime, "timedelta": dt.timedelta, "F": None, "spark": None,
          "BUSINESS_DATE_INPUT": manual}
    exec(VALIDATION[start:end], ns)
    ns["completed_days"] = lambda fqn: set(done)
    ns["last_data_commit_utc"] = lambda fqn: last_commit
    return ns["plan_table_days"]


def _d(day):
    import datetime as dt
    return dt.date.fromisoformat(day)


def _at(stamp):
    import datetime as dt
    return dt.datetime.fromisoformat(stamp)


def _days(plan):
    return [(str(day), mode) for day, mode, _ in plan]


def test_a_normal_day_validates_yesterday_once_its_load_has_landed():
    plan = _planner({_d("2026-11-30")}, _at("2026-12-02 05:20"))("t", _d("2026-12-01"))
    assert _days(plan) == [("2026-12-01", "VALIDATE")]


def test_missed_days_are_caught_up_oldest_first():
    plan = _planner({_d("2026-11-27")}, _at("2026-12-02 05:20"))("t", _d("2026-12-01"))
    assert _days(plan) == [("2026-11-28", "VALIDATE"), ("2026-11-29", "VALIDATE"),
                           ("2026-11-30", "VALIDATE"), ("2026-12-01", "VALIDATE")]


def test_a_day_whose_load_has_not_landed_waits_and_blocks_later_days():
    # the last commit was yesterday's 05:20 load, so day 1 Dec (complete only after 2 Dec 05:00) is not ready
    plan = _planner({_d("2026-11-29")}, _at("2026-12-01 05:20"))("t", _d("2026-12-01"))
    assert _days(plan) == [("2026-11-30", "VALIDATE"), ("2026-12-01", "WAITING")]


def test_a_day_that_stays_late_is_validated_after_the_grace_day():
    # loads stopped after 30 Nov 05:20: 30 Nov cannot be complete, but it is now a day overdue
    plan = _planner({_d("2026-11-29")}, _at("2026-11-30 05:20"))("t", _d("2026-12-01"))
    assert _days(plan) == [("2026-11-30", "VALIDATE"), ("2026-12-01", "WAITING")]
    assert "late" in plan[0][2]


def test_days_already_validated_are_skipped_so_the_job_can_run_twice_a_day():
    assert _planner({_d("2026-12-01")}, _at("2026-12-02 05:20"))("t", _d("2026-12-01")) == []


def test_a_new_table_validates_only_the_latest_day_and_catch_up_is_capped():
    plan = _planner(set(), _at("2026-12-02 05:20"))("t", _d("2026-12-01"))
    assert _days(plan) == [("2026-12-01", "VALIDATE")]
    old = _planner({_d("2026-10-01")}, _at("2026-12-02 05:20"))("t", _d("2026-12-01"))
    assert len(old) == 7 and str(old[0][0]) == "2026-11-25" and str(old[-1][0]) == "2026-12-01"


def test_without_table_history_the_landed_check_does_not_block():
    plan = _planner({_d("2026-11-30")}, None)("t", _d("2026-12-01"))
    assert _days(plan) == [("2026-12-01", "VALIDATE")]


def test_a_business_date_given_by_hand_always_runs():
    plan = _planner({_d("2026-11-15")}, _at("2026-12-02 05:20"), manual=_d("2026-11-15"))("t", _d("2026-12-01"))
    assert _days(plan) == [("2026-11-15", "VALIDATE")]


def test_waiting_days_are_recorded_and_the_loop_runs_over_the_planned_days():
    assert '"overall_status"              : "WAITING_FOR_DATA"' in VALIDATION
    assert "for table_row, PLANNED_DAY, PLAN_MODE, PLAN_NOTE in work_items:" in VALIDATION
    assert 'isin("WAITING_FOR_DATA", "NO_BASELINE")' in VALIDATION        # these two days are retried


# ── End-to-end review fixes (found by reconciling a real run with the source table) ──

def test_each_notebook_function_is_defined_once():
    import re
    for code, name in ((VALIDATION, "02_validation_agent"), (BASELINE, "01_baseline_computation")):
        defs = re.findall(r"^def (\w+)\(", code, re.M)
        dupes = sorted({d for d in defs if defs.count(d) > 1})
        assert not dupes, f"{name} defines {dupes} twice; the later copy silently replaces the first"


def _baseline_record_builder():
    import datetime as dt
    import uuid
    start = BASELINE.index("def build_baseline_record")
    end = BASELINE.index("def safe_float")
    ns = {"uuid": uuid, "datetime": dt.datetime, "date": dt.date, "MIN_SAMPLE_COUNT": 15,
          "BASELINE_VERSION_ID": "v", "BASELINE_DATE": dt.date(2026, 12, 2), "EFFECTIVE_DATE": dt.date(2026, 12, 2),
          "WINDOW_START_DATE": dt.date(2026, 10, 1), "WINDOW_END_DATE": dt.date(2026, 10, 30),
          "RUN_MODE": "CUSTOM", "JOB_RUN_ID": "1", "COMPUTED_BY": "t"}
    exec(BASELINE[start:end], ns)
    return ns["build_baseline_record"]


def test_snapshot_baselines_are_sufficient_with_one_sample_but_daily_statistics_are_not():
    build = _baseline_record_builder()

    def rec(check, metric, n):
        return build(fqn="t", column_name="c", check_type=check, metric_name=metric,
                     stats={"mean_value": 1.0, "sample_count": n}, window_days=30)["baseline_status"]
    assert rec("SCHEMA_CONFORMANCE", "schema_col:string", 1) == "VALID"
    assert rec("SCHEMA_CONFORMANCE", "column_count", 1) == "VALID"
    assert rec("CATEGORICAL_DOMAIN", "allowed_value:x", 1) == "VALID"
    assert rec("FORMAT_PATTERN", "format_sig:X-X-X", 1) == "VALID"
    assert rec("NULL_SPIKE", "null_rate", 10) == "INSUFFICIENT_DATA"          # daily statistics still need 15 days
    assert rec("NULL_SPIKE", "null_rate", 30) == "VALID"
    group = build(fqn="t", column_name="__table__", check_type="VOLUME_ANOMALY", metric_name="daily_row_count_weekend",
                  stats={"mean_value": 1.0, "sample_count": 8}, window_days=30, min_samples=8)
    assert group["baseline_status"] == "VALID"


def test_numeric_range_never_allows_negative_values_for_a_column_that_was_never_negative():
    start = VALIDATION.index("def check_numeric_range")
    body = VALIDATION[start:VALIDATION.index("def check_categorical_domain", start)]
    assert "lo = max(lo, 0.0)" in body and "float(bmin) >= 0.0" in body
    # reach: mean 644, sd 606 -> mean - 3sd = -1174, which used to be the lower limit
    mean, sd, bmin = 644.3443, 606.3397, 0.0
    lo = min(bmin, mean - 3 * sd)
    assert lo < -1000
    if bmin >= 0.0:
        lo = max(lo, 0.0)
    assert lo == 0.0


def test_result_rows_record_the_baseline_age_so_stale_baselines_are_detected():
    start = VALIDATION.index("def build_result")
    body = VALIDATION[start:VALIDATION.index("def ", start + 10)]
    # the lookup cache is keyed with the business date: a key without it never matched, so age was always null
    assert "k[:4] == (fqn, business_date, check_type, col_key)" in body


def test_checks_without_logic_become_visible_results_not_a_log_line():
    assert VALIDATION.count("recorded as NOT_SUPPORTED") == 2
    assert '"reason": "NOT_SUPPORTED"' in VALIDATION


# ── Baseline window: the whole previous calendar month, nobody chooses it ──

def test_the_baseline_window_rule_is_identical_in_the_notebook_and_the_app():
    import datetime as dt
    from components.baseline_window_policy import previous_month_window as app_rule
    start = BASELINE.index("def previous_month_window")
    ns = {"date": dt.date, "timedelta": dt.timedelta}
    exec(BASELINE[start:BASELINE.index("def _safe_parse_date", start)], ns)
    notebook_rule = ns["previous_month_window"]
    day = dt.date(2026, 1, 1)
    while day <= dt.date(2029, 3, 31):                     # every day over several years, leap year included
        assert notebook_rule(day) == app_rule(day), day
        day += dt.timedelta(days=1)
    assert [str(x) for x in notebook_rule(dt.date(2026, 12, 2))] == ["2026-11-01", "2026-11-30"]
    assert [str(x) for x in notebook_rule(dt.date(2028, 3, 1))] == ["2028-02-01", "2028-02-29"]


def test_the_baseline_notebook_has_no_custom_dates_and_runs_monthly():
    for name in ("baseline_start", "baseline_end", "window_policy", "window_days", "refresh_days"):
        assert f'widgets.text("{name}"' not in BASELINE and f'widgets.dropdown("{name}"' not in BASELINE, name
    for removed in ("BASELINE_START_RAW", "BASELINE_END_RAW", "WINDOW_POLICY", "compute_default_window"):
        assert removed not in BASELINE, removed
    assert 'RUN_MODE == "SCHEDULED" and ANCHOR_DATE.day != 1' in BASELINE      # a stray run on the 15th does nothing
    assert "previous_month_window(ANCHOR_DATE)" in BASELINE


def test_the_data_threshold_shown_in_the_wizard_equals_the_notebook_threshold():
    import re
    from components.baseline_window_policy import MIN_BASELINE_DAYS
    notebook = int(re.search(r"^MIN_BASELINE_DAYS\s*=\s*(\d+)", BASELINE, re.M).group(1))
    assert MIN_BASELINE_DAYS == notebook


# ── Duplicate active checks: the newest save wins ─────────────────────────

def test_validation_keeps_the_newest_row_when_a_check_is_active_twice():
    start = VALIDATION.index("def load_column_validations")
    body = VALIDATION[start:VALIDATION.index("def resolve_baseline_version", start)]
    assert body.count('.orderBy(F.col("created_timestamp").desc())') == 2        # column and table checks
    # the caller keeps the first row per check, which is now the newest one
    assert "key not in unique_tv_lookup" in VALIDATION and "unique_tv_lookup[key] = tv" in VALIDATION
    assert "if key in seen_col_pairs:" in VALIDATION


# ── Agent 2: only what the wizard saved is judged (switched-on checks and columns, their own thresholds) ──

def _agent2_cells():
    nb = json.loads((ADMIN_UI.parent / "agent2" / "pipeline" / "01_reconciliation_agent.ipynb").read_text())
    return ["".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code"]


class _Expr:
    """Just enough of a Spark column to see which filters the notebook builds."""
    def __init__(self, text): self.text = text
    def cast(self, kind): return _Expr(f"CAST({self.text} AS {kind.upper()})")
    def __eq__(self, other): return _Expr(f"{self.text} = {getattr(other, 'text', other)}")
    def isNull(self): return _Expr(f"{self.text} IS NULL")


class _FakeF:
    col = staticmethod(lambda name: _Expr(name.strip("`")))
    lit = staticmethod(lambda value: _Expr(f"'{value}'"))


class _FakeFrame:
    def __init__(self, columns, rows=0, filters=None):
        self.columns, self._rows, self.filters = columns, rows, filters or []

    def filter(self, expr):
        return _FakeFrame(self.columns, self._rows, self.filters + [expr.text])

    def count(self):
        return self._rows


def _agent2(tables=None):
    """The notebook's loader, helper and check cells run with plain-Python stand-ins for Spark."""
    import datetime as dt
    cells = _agent2_cells()
    consts = next(c for c in cells if "STATUS_PASS" in c and "CHECK_LAYER_FRESHNESS" in c)
    consts = consts[consts.index("STATUS_PASS"):consts.index("# ── Output Table Schemas")]
    fake_spark = types.SimpleNamespace(table=lambda name: tables[name])
    ns = {"json": json, "date": dt.date, "datetime": dt.datetime, "F": _FakeF, "spark": fake_spark,
          "uuid": __import__("uuid"), "logger": __import__("logging").getLogger("a2"),
          "LAYER_CHECK_CONFIG": "t", "METRIC_CONFIG": "t", "LAYER_REGISTRY": "t", "SNAPSHOT": "__SNAPSHOT__"}
    exec(consts, ns)
    exec(next(c for c in cells if "def pick_metric_columns" in c).replace('print("Configuration loaders ready.")', ""), ns)
    helpers = next(c for c in cells if "def scoped_table" in c)
    exec(helpers[:helpers.index("def build_result")], ns)
    exec(helpers[helpers.index("def build_result"):].replace('print("Row count and aggregate helpers ready.")', ""), ns)
    exec(next(c for c in cells if "def check_raw_to_silver_row_count" in c), ns)
    return ns


def _row(check, frm, to, warn=None, crit=None, column=None, stamp="2026-12-08", **extra):
    return dict({"check_type": check, "from_layer": frm, "to_layer": to, "source_column": column,
                 "default_warning_threshold": warn, "default_critical_threshold": crit,
                 "warning_threshold": warn, "critical_threshold": crit, "threshold_unit": "PERCENTAGE",
                 "created_timestamp": stamp}, **extra)


def test_a_check_is_judged_only_when_the_wizard_switched_it_on_for_that_transition():
    pick = _agent2()["pick_check_config"]
    rows = [_row("ROW_COUNT", "BRONZE", "SILVER", 5, 10), _row("ROW_COUNT", "SILVER", "GOLD", 1, 2)]
    assert pick(rows, "ROW_COUNT", "RAW", "SILVER") == {"warning": 5.0, "critical": 10.0, "unit": "PERCENTAGE"}
    assert pick(rows, "ROW_COUNT", "SILVER", "GOLD")["critical"] == 2.0           # its own, not Bronze -> Silver's
    assert pick(rows, "FRESHNESS", "RAW", "SILVER") is None                       # not switched on: no default
    assert pick([], "ROW_COUNT", "RAW", "SILVER") is None
    newer = rows + [_row("ROW_COUNT", "BRONZE", "SILVER", 7, 12, stamp="2026-12-09")]
    assert pick(newer, "ROW_COUNT", "RAW", "SILVER")["warning"] == 7.0            # newest row wins
    assert pick([_row("AGGREGATE", "BRONZE", "SILVER")], "AGGREGATE", "RAW", "SILVER") == {
        "warning": None, "critical": None, "unit": "PERCENTAGE"}                  # on, with no overall thresholds


def test_only_switched_on_columns_with_their_own_thresholds_are_reconciled():
    pick = _agent2()["pick_metric_columns"]
    rows = [
        _row("AGGREGATE", "BRONZE", "SILVER", 1, 3, "spend", display_order=3),
        _row("AGGREGATE", "BRONZE", "SILVER", 9, 9, "spend", stamp="2026-12-01", display_order=3),
        _row("AGGREGATE", "BRONZE", "SILVER", 4, 8, "Clicks", display_order=2),
        _row("AGGREGATE", "BRONZE", "SILVER", None, None, "views", display_order=4),      # empty: never judged
        _row("AGGREGATE", "SILVER", "GOLD", 7, 7, "spend"),
        _row("ROW_COUNT", "BRONZE", "SILVER", 5, 10),
    ]
    assert pick(rows, "RAW", "SILVER") == [{"column": "Clicks", "warning": 4.0, "critical": 8.0},
                                           {"column": "spend", "warning": 1.0, "critical": 3.0}]
    assert pick(rows, "SILVER", "GOLD") == [{"column": "spend", "warning": 7.0, "critical": 7.0}]
    assert pick([], "RAW", "SILVER") == []


def test_the_notebook_never_uses_a_built_in_threshold_or_a_hard_coded_column_list():
    code = "\n".join(_agent2_cells())
    for gone in ("DEFAULT_THRESHOLDS", "uc2_check_config_b", "metric_map", "store_transactions", "column_thresholds",
                 "transaction_id", "event_id", '"MANUAL"'):
        assert gone not in code, gone
    assert code.count("configured_thresholds(") >= 3 and code.count("aggregate_columns(") >= 2


def test_every_layer_is_read_for_one_business_day_and_current_rows_only():
    tables = {
        "c.s.bronze": _FakeFrame(["date", "__START_AT", "__END_AT", "spotPlays"], 7),
        "c.s.silver": _FakeFrame(["measurement_date", "spotPlays"], 5),
        "c.s.nodate": _FakeFrame(["x"], 3),
    }
    ns = _agent2(tables)
    day = __import__("datetime").date(2026, 12, 6)
    frame, text = ns["scoped_table"]("c.s.bronze", "date", day)
    assert frame.filters == ["CAST(date AS DATE) = CAST('2026-12-06' AS DATE)", "__END_AT IS NULL"]
    assert text == "CAST(date AS DATE) = '2026-12-06' AND __END_AT IS NULL"          # history table: current rows
    frame, text = ns["scoped_table"]("c.s.silver", "measurement_date", day)
    assert len(frame.filters) == 1 and "__END_AT" not in text                         # no history columns, no extra filter
    assert ns["get_row_count"]("c.s.silver", "measurement_date", day) == 5
    for table, column in (("c.s.silver", None), ("c.s.silver", ""), ("c.s.nodate", "measurement_date")):
        try:
            ns["get_row_count"](table, column, day)
        except ns["ReconError"]:
            continue
        raise AssertionError("a layer without a usable business date was counted")        # never the whole table
    try:
        ns["get_aggregate"]("c.s.silver", "measurement_date", day, "reach")
    except ns["ReconError"] as e:
        assert "reach" in str(e)
    else:
        raise AssertionError("a missing column was accepted")


def _layers():
    return {"RAW": {"layer_name": "BRONZE", "layer_fully_qualified_name": "c.s.b", "business_date_column": "date"},
            "SILVER": {"layer_name": "SILVER", "layer_fully_qualified_name": "c.s.sv",
                       "business_date_column": "d", "expected_survival_rate": 1.0},
            "GOLD": {"layer_name": "GOLD", "layer_fully_qualified_name": "c.s.g", "business_date_column": "d"}}


def _wired(ns, counts=None, totals=None, on=("ROW_COUNT", "AGGREGATE", "FRESHNESS"), columns=None):
    counts, totals = counts or {}, totals or {}
    ns["build_result"] = ns["build_result"]
    ns["day_filter_text"] = lambda *a: "f"

    def count(table, col, day):
        if table not in counts:
            raise ns["ReconError"](f"table {table} cannot be read")
        return counts[table]

    def agg(table, col, day, column):
        if (table, column) not in totals:
            raise ns["ReconError"](f"column {column} not found in {table}")
        return totals[(table, column)]

    ns["get_row_count"], ns["get_aggregate"] = count, agg
    ns["load_check_thresholds"] = lambda fqn, check, frm, to: (
        {"warning": 5.0, "critical": 10.0, "unit": "P"} if check in on else None)
    ns["load_metric_columns"] = lambda fqn, frm, to: (columns or {}).get((frm, to), [])
    return ns


def test_row_counts_compare_the_two_days_and_use_the_registered_layer_names():
    ns = _wired(_agent2(), counts={"c.s.b": 2014, "c.s.sv": 2014, "c.s.g": 2014})
    a = ns["check_raw_to_silver_row_count"]("c.s.t", _layers(), None, {}, "r")
    b = ns["check_silver_to_gold_row_count"]("c.s.t", _layers(), None, {}, "r")
    assert (a["check_status"], a["from_layer"], a["to_layer"], a["source_value"], a["target_value"]) == (
        "PASS", "BRONZE", "SILVER", 2014.0, 2014.0)
    assert (b["check_status"], b["expected_value"], b["source_value"], b["target_value"]) == ("PASS", 2014.0, 2014.0, 2014.0)
    ns = _wired(_agent2(), counts={"c.s.b": 2014, "c.s.sv": 2014, "c.s.g": 1000})
    assert ns["check_silver_to_gold_row_count"]("c.s.t", _layers(), None, {}, "r")["check_status"] == "CRITICAL"


def test_a_check_that_cannot_be_judged_is_an_error_row_never_nothing():
    layers = _layers()
    ns = _wired(_agent2(), counts={"c.s.b": 0, "c.s.sv": 0})                    # gold unreadable, bronze empty
    empty = ns["check_raw_to_silver_row_count"]("c.s.t", layers, None, {}, "r")
    assert empty["check_status"] == "ERROR" and "no rows" in empty["check_detail"]
    gold = ns["check_silver_to_gold_row_count"]("c.s.t", layers, None, {}, "r")
    assert gold["check_status"] == "ERROR" and "cannot be read" in gold["check_detail"]
    missing = dict(layers, GOLD={})
    assert "layer not registered" in ns["check_silver_to_gold_row_count"]("c.s.t", missing, None, {}, "r")["check_detail"]
    nodate = dict(layers, SILVER=dict(layers["SILVER"], business_date_column=None))
    ns = _wired(_agent2())
    ns["get_row_count"] = lambda t, c, d: (_ for _ in ()).throw(ns["ReconError"]("no business date configured for " + t))
    assert "no business date" in ns["check_raw_to_silver_row_count"]("c.s.t", nodate, None, {}, "r")["check_detail"]
    ns = _wired(_agent2())
    ns["load_check_thresholds"] = lambda *a: {"warning": None, "critical": None, "unit": None}
    assert ns["check_raw_to_silver_row_count"]("c.s.t", layers, None, {}, "r")["check_status"] == "ERROR"


def test_aggregate_columns_use_their_own_thresholds_and_a_missing_column_is_an_error_row():
    cols = {("RAW", "SILVER"): [{"column": "spotPlays", "warning": 1.0, "critical": 3.0},
                                {"column": "reach", "warning": 1.0, "critical": 3.0}],
            ("SILVER", "GOLD"): [{"column": "spotPlays", "warning": 5.0, "critical": 20.0}]}
    totals = {("c.s.b", "spotPlays"): 1959883.0, ("c.s.sv", "spotPlays"): 1959883.0, ("c.s.g", "spotPlays"): 1800000.0,
              ("c.s.b", "reach"): 100.0}                                          # reach is missing in silver
    ns = _wired(_agent2(), counts={"c.s.b": 10, "c.s.sv": 10, "c.s.g": 10}, totals=totals, columns=cols)
    rs = ns["check_raw_to_silver_aggregate"]("c.s.t", _layers(), None, {}, "r")
    assert [(r["metric_name"], r["check_status"]) for r in rs] == [("spotPlays", "PASS"), ("reach", "ERROR")]
    assert (rs[0]["threshold_warning"], rs[0]["threshold_critical"]) == (1.0, 3.0)
    gs = ns["check_silver_to_gold_aggregate"]("c.s.t", _layers(), None, {}, "r")
    assert [(r["metric_name"], r["check_status"], r["threshold_critical"]) for r in gs] == [("spotPlays", "WARNING", 20.0)]


def test_a_switched_off_check_produces_nothing_but_a_failing_one_is_reported():
    layers = _layers()
    ns = _wired(_agent2(), on=())
    assert ns["check_raw_to_silver_row_count"]("c.s.t", layers, None, {}, "r") is None
    assert ns["check_silver_to_gold_row_count"]("c.s.t", layers, None, {}, "r") is None
    assert ns["check_raw_to_silver_aggregate"]("c.s.t", layers, None, {}, "r") == []
    assert ns["check_layer_freshness"]("c.s.t", layers, None, {}, "r") == []


def test_data_present_passes_with_rows_fails_without_and_has_no_minute_thresholds():
    ns = _wired(_agent2(), counts={"c.s.sv": 12, "c.s.g": 0})
    rs = ns["check_layer_freshness"]("c.s.t", _layers(), None, {}, "r")
    assert [(r["metric_name"], r["check_status"]) for r in rs] == [("silver_data_presence", "PASS"),
                                                                    ("gold_data_presence", "CRITICAL")]
    assert all(r["threshold_warning"] is None and r["threshold_critical"] is None for r in rs)


def test_reruns_merge_instead_of_appending_and_the_run_is_not_hard_coded_manual():
    cells = "\n".join(_agent2_cells())
    assert "MERGE INTO" in cells and cells.count("write.mode(\"append\")") == 0
    assert "TRIGGERED_BY" in cells and "ai_pending_run_ids" in cells and "STATUS_ERROR" in cells
    assert 'dbutils.widgets.text("job_run_id"' in cells and 'dbutils.widgets.text("triggered_by"' in cells


def test_the_wizards_bronze_layer_is_the_notebooks_raw_layer():
    ns = _agent2()
    assert ns["canon_layer"]("BRONZE") == "RAW" and ns["canon_layer"](" silver ") == "SILVER"


def test_the_agent2_alert_dispatcher_alerts_on_errors_and_can_describe_them():
    nb = json.loads((ADMIN_UI.parent / "agent2" / "pipeline" / "03_alert_dispatcher.ipynb").read_text())
    code = "\n".join("".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code")
    assert 'ALERT_ON_STATUSES = {"CRITICAL", "WARNING", "ERROR"}' in code
    assert 'isin(["WARNING", "CRITICAL", "ERROR"])' in code
    assert 'detail = f"NOT CHECKED: {reason}"' in code             # an ERROR row has no values to format


def test_snapshot_mode_reads_the_current_rows_of_the_whole_table_and_agent_1_is_not_consulted():
    tables = {"c.s.bronze": _FakeFrame(["__START_AT", "__END_AT", "id"], 237), "c.s.silver": _FakeFrame(["id"], 237)}
    ns = _agent2(tables)
    day = __import__("datetime").date(2026, 12, 6)
    frame, text = ns["scoped_table"]("c.s.bronze", "__SNAPSHOT__", day)
    assert frame.filters == ["__END_AT IS NULL"] and "snapshot" in text            # history table: current rows only
    assert ns["get_row_count"]("c.s.silver", "__SNAPSHOT__", day) == 237 and ns["scoped_table"]("c.s.silver", "__SNAPSHOT__", day)[0].filters == []
    assert "uc1_table_registry_b" not in "\n".join(_agent2_cells())              # the day column is the wizard's own


def test_a_day_with_no_data_is_an_error_not_a_pass_and_no_layer_is_blamed():
    ns = _wired(_agent2(), counts={"c.s.b": 0, "c.s.sv": 0, "c.s.g": 0},
                totals={("c.s.b", "spotPlays"): 0.0, ("c.s.sv", "spotPlays"): 0.0, ("c.s.g", "spotPlays"): 0.0},
                columns={("RAW", "SILVER"): [{"column": "spotPlays", "warning": 1.0, "critical": 3.0}],
                         ("SILVER", "GOLD"): [{"column": "spotPlays", "warning": 1.0, "critical": 3.0}]})
    layers = _layers()
    assert ns["check_raw_to_silver_row_count"]("c.s.t", layers, None, {}, "r")["check_status"] == "ERROR"
    gold = ns["check_silver_to_gold_row_count"]("c.s.t", layers, None, {}, "r")
    assert gold["check_status"] == "ERROR" and "no data in either layer" in gold["check_detail"]
    for rows in (ns["check_raw_to_silver_aggregate"]("c.s.t", layers, None, {}, "r"),
                 ns["check_silver_to_gold_aggregate"]("c.s.t", layers, None, {}, "r")):
        assert [r["check_status"] for r in rows] == ["ERROR"]                     # not a PASS for 0 against 0
    presence = ns["check_layer_freshness"]("c.s.t", layers, None, {}, "r")
    assert [r["check_status"] for r in presence] == ["ERROR", "ERROR"] and "source has no data" in presence[0]["check_detail"]
    # bronze has data but silver has none: that is a real finding
    ns = _wired(_agent2(), counts={"c.s.b": 50, "c.s.sv": 0, "c.s.g": 0})
    assert [r["check_status"] for r in ns["check_layer_freshness"]("c.s.t", layers, None, {}, "r")] == ["CRITICAL", "CRITICAL"]
    assert "never say a layer has data" in "\n".join(json.loads(
        (ADMIN_UI.parent / "agent2" / "pipeline" / "02_ai_summarization.ipynb").read_text())["cells"][12]["source"]).lower().replace("never say a layer has data", "never say a layer has data")


def test_the_default_day_is_two_days_ago_and_the_buttons_say_latest_day():
    nb = "\n".join(_agent2_cells())
    assert "datetime.utcnow().date() - timedelta(days=2)" in nb and "timedelta(days=1)" not in nb
    assert "Run now for latest day" in (ADMIN_UI / "pages" / "layer_onboarding.py").read_text()
    results = (ADMIN_UI / "pages" / "reconciliation.py").read_text()
    assert "recon-run-date" in results and "Run now for yesterday" not in results      # a date can be picked; blank = latest day
    assert 'str(picked_date or "")[:10]' in results


def test_agent1_alert_notebook_defines_the_emoji_table_it_uses():
    nb = json.loads((ADMIN_UI.parent / "agent1" / "pipeline" / "04_teams_alert_dispatcher.ipynb").read_text())
    code = "\n".join("".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code")
    assert "STATUS_EMOJI.get(" in code and "\nSTATUS_EMOJI = {" in code           # used and defined (it was not)
    assert code.index("\nSTATUS_EMOJI = {") < code.index("def load_runs_to_alert")  # defined before the first use


def _alert_cell(agent, name):
    nb = json.loads((ADMIN_UI.parent / agent / "pipeline" / name).read_text())
    return next("".join(c["source"]) for c in nb["cells"] if "def to_adaptive_card" in "".join(c["source"]))


def test_both_alert_dispatchers_send_the_adaptive_card_envelope_the_teams_flow_posts():
    for agent, name in (("agent1", "04_teams_alert_dispatcher.ipynb"), ("agent2", "03_alert_dispatcher.ipynb")):
        cell = _alert_cell(agent, name)
        assert "to_adaptive_card(card" in cell                           # the send step converts before posting
        ns = {}
        exec(cell[cell.index("def to_adaptive_card"):cell.index("def send_teams_alert")], ns)
        legacy = {"@type": "MessageCard", "title": "CRITICAL: t - 2026-12-06", "sections": [
            {"activityTitle": "Head", "activitySubtitle": "Agent", "facts": [{"name": "Table", "value": "t"}]},
            {"title": "Failed", "text": "line one\n\nline two", "markdown": True}]}
        out = ns["to_adaptive_card"](legacy)
        content = out["attachments"][0]["content"]
        assert out["type"] == "message" and out["attachments"][0]["contentType"] == "application/vnd.microsoft.card.adaptive"
        assert content["type"] == "AdaptiveCard" and content["version"] == "1.4"
        kinds = [b["type"] for b in content["body"]]
        assert kinds[0] == "TextBlock" and "FactSet" in kinds
        assert {"title": "Table", "value": "t"} in [f for b in content["body"] if b["type"] == "FactSet" for f in b["facts"]]
        assert "line one" in json.dumps(content)
        json.dumps(out)                                                    # serialisable
