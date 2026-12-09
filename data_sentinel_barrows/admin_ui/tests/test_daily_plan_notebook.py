import json
from pathlib import Path


def _notebook_source(path: Path) -> str:
    nb = json.loads(path.read_text())
    return "\n".join(
        "".join(cell.get("source", []))
        for cell in nb.get("cells", [])
        if cell.get("cell_type") == "code"
    )


def test_daily_plan_notebook_does_not_call_ensure_baselines():
    nb_path = Path(__file__).resolve().parents[2] / "agent1/pipeline/05_daily_validation_ensure_baselines.ipynb"
    src = _notebook_source(nb_path)
    assert "ensure_baselines_for_plan" not in src
    assert "ensure_baselines_summary_json" not in src
    assert "\"baseline_summary\"" not in src


def test_daily_plan_notebook_keeps_plan_task_values_and_payload_shape():
    nb_path = Path(__file__).resolve().parents[2] / "agent1/pipeline/05_daily_validation_ensure_baselines.ipynb"
    src = _notebook_source(nb_path)
    assert 'dbutils.jobs.taskValues.set(key="dates", value=json.dumps([p.get("validation_date") for p in plan]))' in src
    assert 'dbutils.jobs.taskValues.set(key="validation_plan_json", value=json.dumps(plan))' in src
    assert '"plan": plan' in src
    assert '"skipped": skipped_dates' in src

    plan = [{"validation_date": "2026-11-29"}, {"validation_date": "2026-11-30"}]
    serialized = json.dumps([p.get("validation_date") for p in plan])
    assert serialized == '["2026-11-29", "2026-11-30"]'


def test_baseline_notebook_has_parent_run_guard():
    nb_path = Path(__file__).resolve().parents[2] / "agent1/pipeline/01_baseline_computation.ipynb"
    src = _notebook_source(nb_path)
    assert 'dbutils.widgets.text("parent_job_run_id", "", "Parent Job Run ID")' in src
    assert 'PARENT_JOB_RUN_ID = (dbutils.widgets.get("parent_job_run_id") or "").strip()' in src
    assert "if PARENT_JOB_RUN_ID and not BUSINESS_DATE_INPUT:" in src
    assert "refusing to default to yesterday" in src
    assert "ENSURE_BUSINESS_DATE = BUSINESS_DATE_INPUT or VALIDATE_DATE" in src


def test_daily_plan_notebook_reads_job_ids_from_widgets_without_context_tags():
    nb_path = Path(__file__).resolve().parents[2] / "agent1/pipeline/05_daily_validation_ensure_baselines.ipynb"
    src = _notebook_source(nb_path)
    assert 'dbutils.widgets.text("job_id", "", "Job ID")' in src
    assert 'dbutils.widgets.text("job_run_id", "", "Job Run ID")' in src
    assert "JOB_ID = int(JOB_ID_RAW) if JOB_ID_RAW.isdigit() else None" in src
    assert "JOB_RUN_ID = int(JOB_RUN_ID_RAW) if JOB_RUN_ID_RAW.isdigit() else None" in src


def test_daily_plan_notebook_does_not_isoformat_skipped_items():
    nb_path = Path(__file__).resolve().parents[2] / "agent1/pipeline/05_daily_validation_ensure_baselines.ipynb"
    src = _notebook_source(nb_path)
    assert "[d.isoformat() for d in skipped_dates" not in src
    assert 'target_dates = sorted(str(item.get("date") or "") for item in skipped_dates' in src
