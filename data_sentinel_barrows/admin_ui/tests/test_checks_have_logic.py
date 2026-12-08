"""
Guard: every check the UI offers must be handled by the Agent 1 notebooks.
If you add a check to the wizard / Validations page, add its logic to
01_baseline_computation and 02_validation_agent first (or hide it from the UI).
"""
import importlib.util
import json
import pathlib
import sys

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


def _agent2():
    """The notebook's loader and check cells run with plain-Python stand-ins for Spark."""
    import datetime as dt
    cells = _agent2_cells()
    consts = next(c for c in cells if "STATUS_PASS" in c and "CHECK_LAYER_FRESHNESS" in c)
    consts = consts[consts.index("STATUS_PASS"):consts.index("# ── Output Table Schemas")]
    ns = {"json": json, "date": dt.date, "datetime": dt.datetime, "F": None, "spark": None,
          "logger": __import__("logging").getLogger("a2"), "LAYER_CHECK_CONFIG": "t", "METRIC_CONFIG": "t",
          "LAYER_REGISTRY": "t"}
    exec(consts, ns)
    exec(next(c for c in cells if "def pick_metric_columns" in c).replace('print("Configuration loaders ready.")', ""), ns)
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
    for gone in ("DEFAULT_THRESHOLDS", "uc2_check_config_b", "metric_map", "store_transactions",
                 "column_thresholds", "reconciliation_metrics\", \"[]\""):
        assert gone not in code, gone
    assert code.count("configured_thresholds(") >= 5 and code.count("aggregate_columns(") >= 3


def test_aggregate_checks_run_only_the_switched_on_columns_with_each_columns_own_thresholds():
    ns = _agent2()
    layers = {"RAW": {"layer_fully_qualified_name": "c.s.b"}, "SILVER": {"layer_fully_qualified_name": "c.s.sv"},
              "GOLD": {"layer_fully_qualified_name": "c.s.g"}}
    seen = []
    ns["build_result"] = lambda **k: seen.append(k) or k
    totals = {("c.s.b", "spend"): 100.0, ("c.s.sv", "spend"): 98.0, ("c.s.g", "spend"): 90.0,
              ("c.s.b", "clicks"): 100.0, ("c.s.sv", "clicks"): 100.0}
    ns["get_aggregate"] = lambda table, date_col, day, column: totals.get((table, column))
    config = {("RAW", "SILVER"): [{"column": "spend", "warning": 1.0, "critical": 3.0}],
              ("SILVER", "GOLD"): [{"column": "spend", "warning": 5.0, "critical": 20.0}]}
    ns["load_check_thresholds"] = lambda fqn, check, frm, to: {"warning": None, "critical": None, "unit": "PERCENTAGE"}
    ns["load_metric_columns"] = lambda fqn, frm, to: config[(frm, to)]
    rs = ns["check_raw_to_silver_aggregate"]("c.s.t", layers, None, {}, "r")
    assert [(r["metric_name"], r["check_status"], r["threshold_warning"], r["threshold_critical"]) for r in rs] == [
        ("spend", "WARNING", 1.0, 3.0)]                                   # 2% is a warning for THIS column only
    gs = ns["check_silver_to_gold_aggregate"]("c.s.t", layers, None, {}, "r")
    assert [(r["metric_name"], r["check_status"], r["threshold_critical"]) for r in gs] == [
        ("spend_vs_spend", "WARNING", 20.0)]                              # 8.2% against 5 / 20, not a built-in value


def test_a_switched_off_check_or_a_column_less_aggregate_produces_nothing():
    ns = _agent2()
    layers = {"RAW": {"layer_fully_qualified_name": "c.s.b"}, "SILVER": {"layer_fully_qualified_name": "c.s.sv"},
              "GOLD": {"layer_fully_qualified_name": "c.s.g"}}
    ns["build_result"] = lambda **k: k
    ns["load_check_thresholds"] = lambda *a: None                          # nothing switched on
    assert ns["check_raw_to_silver_row_count"]("c.s.t", layers, None, {}, "r") is None
    assert ns["check_silver_to_gold_row_count"]("c.s.t", layers, None, {}, "r") is None
    assert ns["check_raw_to_silver_aggregate"]("c.s.t", layers, None, {}, "r") == []
    assert ns["check_layer_freshness"]("c.s.t", layers, None, {}, "r") == []
    ns["load_check_thresholds"] = lambda *a: {"warning": None, "critical": None, "unit": "PERCENTAGE"}
    ns["load_metric_columns"] = lambda *a: []                              # on, but every column off
    assert ns["check_silver_to_gold_aggregate"]("c.s.t", layers, None, {}, "r") == []
    assert ns["check_raw_to_silver_row_count"]("c.s.t", layers, None, {}, "r") is None   # empty thresholds


def test_the_wizards_bronze_layer_is_the_notebooks_raw_layer():
    ns = _agent2()
    assert ns["canon_layer"]("BRONZE") == "RAW" and ns["canon_layer"](" silver ") == "SILVER"
