"""The single agent1-validation job: validate every table, then AI summary, on a daily schedule."""
import importlib.util
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parent
PIPELINE = REPO / "agent1" / "pipeline"
JOBS = REPO / "jobs"


def _code(path: Path) -> str:
    nb = json.loads(path.read_text())
    return "\n".join("".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code")


def _job():
    return json.loads((JOBS / "agent1_validation_job.json").read_text())


def test_validation_job_is_validate_then_ai_summary_then_alerts():
    job = _job()
    assert job["name"] == "agent1-validation"
    assert [t["task_key"] for t in job["tasks"]] == ["validate", "ai_summary", "alerts"]
    text = json.dumps(job)
    for gone in ("ensure_baseline", "01_baseline_computation", "plan_dates", "for_each"):
        assert gone not in text, gone
    ai = next(t for t in job["tasks"] if t["task_key"] == "ai_summary")
    assert ai["depends_on"] == [{"task_key": "validate"}]
    alerts = next(t for t in job["tasks"] if t["task_key"] == "alerts")
    assert alerts["depends_on"] == [{"task_key": "ai_summary"}] and alerts["run_if"] == "ALL_DONE"


def test_extra_runs_wait_in_a_queue_so_a_date_range_is_not_dropped():
    job = _job()
    assert job["queue"] == {"enabled": True} and job["max_concurrent_runs"] >= 2


def test_validation_job_runs_daily_at_2am_new_york():
    schedule = _job()["schedule"]
    assert schedule == {"quartz_cron_expression": "0 0 2 * * ?", "timezone_id": "America/New_York", "pause_status": "UNPAUSED"}


def test_validate_task_runs_the_validation_notebook_for_one_date_and_all_or_one_table():
    validate = next(t for t in _job()["tasks"] if t["task_key"] == "validate")["notebook_task"]
    assert validate["notebook_path"].endswith("/agent1/pipeline/02_validation_agent")
    params = validate["base_parameters"]
    assert params["business_date"] == "{{job.parameters.business_date}}"  # blank = yesterday
    assert params["table_filter"] == "{{job.parameters.fqn}}"  # blank = every active table
    assert params["pipeline_run_id"] == "{{job.run_id}}"
    ai = next(t for t in _job()["tasks"] if t["task_key"] == "ai_summary")["notebook_task"]
    assert ai["notebook_path"].endswith("/agent1/pipeline/03_ai_summarization")
    assert ai["base_parameters"]["validation_run_id"] == "{{tasks.validate.values.validation_run_id}}"


def test_job_notebooks_exist_and_job_parameters_are_defined():
    job = _job()
    defined = {p["name"] for p in job["parameters"]}
    text = json.dumps(job)
    assert set(re.findall(r"\{\{job\.parameters\.(\w+)\}\}", text)) <= defined
    for path in re.findall(r'"notebook_path": "([^"]+)"', text):
        assert (PIPELINE / (path.rsplit("/", 1)[1] + ".ipynb")).exists(), path


def test_validation_notebook_supports_the_blank_parameters_and_hands_over_its_run_id():
    src = _code(PIPELINE / "02_validation_agent.ipynb")
    assert "Table Filter (leave blank for all active tables)" in src
    assert "leave blank for yesterday" in src
    assert '_set_task_value("validation_run_id", VALIDATION_RUN_ID)' in src


def test_baseline_job_follow_on_validation_uses_parameters_the_validation_job_defines():
    baseline = json.loads((JOBS / "agent1_baseline_job.json").read_text())
    follow_on = next(t for t in baseline["tasks"] if t["task_key"] == "trigger_validation")["run_job_task"]["job_parameters"]
    assert set(follow_on) <= {p["name"] for p in _job()["parameters"]}
    assert follow_on["run_type"] == "MANUAL" and follow_on["trigger_source"] == "ONBOARDING"


# ── retiring the per-table jobs ───────────────────────────────────────────────

def _retire_module():
    sys.path.insert(0, str(JOBS))
    try:
        spec = importlib.util.spec_from_file_location("retire_table_jobs", JOBS / "retire_table_jobs.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.remove(str(JOBS))


def test_retire_script_selects_only_table_validation_jobs():
    module = _retire_module()
    jobs = [
        {"job_id": 1, "settings": {"name": "data-sentinel-validate-a", "tags": {"data_sentinel": "true", "type": "table_validation"}}},
        {"job_id": 2, "settings": {"name": "agent1-validation", "tags": {}}},
        {"job_id": 3, "settings": {"name": "other", "tags": {"type": "table_validation"}}},
        {"job_id": 4, "settings": {"name": "no tags"}},
    ]
    assert [j["job_id"] for j in module.table_validation_jobs(jobs)] == [1]


def _load_baseline_source() -> str:
    nb = json.loads((PIPELINE / "02_validation_agent.ipynb").read_text())
    for cell in nb["cells"]:
        src = "".join(cell["source"])
        if cell["cell_type"] == "code" and "def load_baseline(" in src:
            start = src.index("def load_baseline(")
            return src[start:src.index("def parse_custom_parameters")]
    raise AssertionError("load_baseline not found")


def test_custom_baseline_covers_dates_after_its_window_but_before_its_save_date():
    src = _load_baseline_source()
    # The normal lookup (latest baseline on or before the date) still comes first.
    assert src.index('F.col("baseline_date") <= F.lit(as_of_date)') < src.index("fallback = (")
    start = src.index("fallback = (")
    fallback = src[start:src.index(".limit(1).collect()", start)]
    assert 'F.col("baseline_mode") == "CUSTOM"' in fallback
    assert 'F.col("baseline_window_end") < F.lit(as_of_date)' in fallback
    assert 'F.col("baseline_status") == "VALID"' in fallback
    # Automatic baselines are never used for dates before their own date.
    assert fallback.count("baseline_mode") == 1 and '"AUTOMATIC"' not in fallback


# ── on-demand baseline for the date being validated ──────────────────────────

def _ensure_helper(ensure):
    import ast
    import logging
    from datetime import date as _date

    nb = json.loads((PIPELINE / "02_validation_agent.ipynb").read_text())
    for cell in nb["cells"]:
        src = "".join(cell["source"])
        if cell["cell_type"] == "code" and "def ensure_baseline_if_missing" in src:
            node = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "ensure_baseline_if_missing")
            namespace = {
                "spark": object(), "CATALOG": "cat", "SCHEMA": "sch", "date": _date,
                "logger": logging.getLogger("test"), "ensure_baseline_for_date": ensure,
            }
            exec(compile(ast.get_source_segment(src, node), "ensure_helper", "exec"), namespace)
            return namespace["ensure_baseline_if_missing"]
    raise AssertionError("ensure_baseline_if_missing not found")


def test_validation_computes_the_baseline_that_covers_an_older_date():
    from datetime import date
    seen = {}
    helper = _ensure_helper(lambda **kwargs: seen.update(kwargs) or {"action": "computed", "baseline_date": "2026-11-01"})
    helper("c.s.t", date(2026, 11, 10))
    assert seen["fqn"] == "c.s.t" and seen["business_date"] == "2026-11-10"
    assert seen["catalog"] == "cat" and seen["schema"] == "sch" and seen["dry_run"] is False


def test_a_failed_baseline_computation_does_not_stop_the_validation():
    from datetime import date

    def boom(**kwargs):
        raise RuntimeError("All tables failed in ensure mode")

    _ensure_helper(boom)("c.s.t", date(2026, 11, 10))  # must not raise


def test_baseline_step_is_skipped_when_the_library_is_not_importable():
    from datetime import date
    _ensure_helper(None)("c.s.t", date(2026, 11, 10))


def test_validation_notebook_ensures_the_baseline_before_running_each_tables_checks():
    src = _code(PIPELINE / "02_validation_agent.ipynb")
    assert "from agent1.lib.baseline_engine import ensure_baseline_for_date" in src
    assert "ensure_baseline_for_date = None" in src  # fallback when the import fails
    assert src.index("ensure_baseline_if_missing(fqn, BUSINESS_DATE)") < src.index("table_validations = load_table_validations(fqn)")
