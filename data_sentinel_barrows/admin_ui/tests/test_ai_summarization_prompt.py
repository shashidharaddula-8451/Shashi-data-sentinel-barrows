import ast
import json
from pathlib import Path


def _load_notebook_code() -> str:
    nb_path = Path(__file__).resolve().parents[2] / "agent1/pipeline/03_ai_summarization.ipynb"
    nb = json.loads(nb_path.read_text())
    return "\n".join(
        "".join(cell.get("source", []))
        for cell in nb.get("cells", [])
        if cell.get("cell_type") == "code"
    )


def _load_functions(*names):
    code = _load_notebook_code()
    mod = ast.parse(code)
    selected = []
    for node in mod.body:
        if isinstance(node, ast.FunctionDef) and node.name in names:
            selected.append(ast.get_source_segment(code, node))
    namespace = {"json": json}
    exec("\n\n".join(selected), namespace)  # noqa: S102
    return namespace


def test_build_prompt_handles_deviation_percentage_and_string_detail():
    funcs = _load_functions("_format_check_detail", "build_prompt")
    build_prompt = funcs["build_prompt"]

    evidence_bundle = {
        "context": {
            "fully_qualified_name": "learning_dev.s819534.sample_table",
            "business_date": "2026-11-10",
            "source_type": "DELTA",
            "ingestion_pattern": "BATCH",
            "ingestion_frequency": "DAILY",
            "table_context_note": "Loaded from table registry.",
        },
        "run_summary": {"overall_status": "CRITICAL"},
        "failed_checks": [
            {
                "check_type": "CARDINALITY_DRIFT",
                "check_level": "COLUMN",
                "column_name": "partnerId",
                "check_status": "CRITICAL",
                "observed_value": 0,
                "baseline_value": 10,
                "deviation_percentage": -100.0,
                "threshold_warning": 20,
                "threshold_critical": 40,
                "check_detail": "{\"reason\":\"NOT_SUPPORTED\",\"message\":\"FORMAT_PATTERN is not implemented\"}",
            },
            {
                "check_type": "NULL_SPIKE",
                # optional fields intentionally omitted
            },
        ],
        "baseline_context": [
            {
                "check_type": "CARDINALITY_DRIFT",
                "column_name": "partnerId",
                "baseline_mean": 12.5,
                "baseline_stddev": 2.1,
                "sample_count": 30,
                "window_days": 30,
            }
        ],
    }

    prompt = build_prompt(evidence_bundle)

    assert "Deviation   : -100.0%" in prompt
    assert '"reason": "NOT_SUPPORTED"' in prompt
    assert "FORMAT_PATTERN is not implemented" in prompt
    assert "Type        : NULL_SPIKE" in prompt
    assert "Level       : n/a" in prompt
    assert "Observed    : n/a" in prompt


def test_ai_notebook_includes_retry_and_exit_counters():
    src = _load_notebook_code()
    assert "check.get('deviation_percentage', 'n/a')" in src
    assert 'status_col == "PENDING"' in src
    assert '(status_col == "FAILED")' in src
    assert 'update_run_status(run_id, fqn, "SKIPPED", datetime.now())' in src
    assert '"processed": int(runs_processed)' in src
    assert '"succeeded": int(runs_succeeded)' in src
    assert '"failed": int(runs_failed)' in src
    assert '"skipped": int(runs_skipped)' in src
    assert '"first_error": first_error or ""' in src
    assert "detail_rule_label = detail_obj.get('rule_label', 'n/a')" in src


def test_evidence_bundle_contains_table_kind_duplicate_and_prompt_rule():
    funcs = _load_functions("assemble_evidence_bundle", "_format_check_detail", "build_prompt")
    assemble_evidence_bundle = funcs["assemble_evidence_bundle"]
    build_prompt = funcs["build_prompt"]

    run_record = {
        "validation_run_id": "run-measurement-2026-11-25",
        "fully_qualified_name": "comms_media_prd.exposure_data_asset.bronze_barrows_measurement",
        "business_date": "2026-11-25",
        "overall_status": "CRITICAL",
        "total_checks_run": 21,
        "total_checks_passed": 18,
        "total_checks_warned": 2,
        "total_checks_critical": 1,
        "total_checks_errored": 0,
    }
    failed_checks = [
        {
            "check_type": "VOLUME_ANOMALY",
            "check_level": "TABLE",
            "column_name": None,
            "check_status": "CRITICAL",
            "observed_value": 24.0,
            "baseline_value": 14.1,
            "deviation_percentage": 70.2,
            "threshold_warning": 5,
            "threshold_critical": 10,
            "check_detail": {"direction": "higher"},
        }
    ]
    baselines = []
    table_context = {
        "source_type": "DELTA",
        "ingestion_pattern": "BATCH",
        "ingestion_frequency": "DAILY",
        "partition_column": "__START_AT",
        "business_date_column": "__START_AT",
        "expected_arrival_window_minutes": 120,
        "table_kind": "SCD2 (history versions: __START_AT/__END_AT)",
        "table_context_note": "Loaded from table registry.",
    }
    duplicate_check = {
        "status": "PASS",
        "key_columns": ["id", "__START_AT"],
        "scope": "CURRENT_DAY",
        "duplicate_rows": 0,
    }
    passed_checks = [
        {"check_type": "DUPLICATE_CHECK", "column": "__table__"},
        {"check_type": "NULL_SPIKE", "column": "id"},
    ]

    bundle = assemble_evidence_bundle(
        run_record,
        failed_checks,
        baselines,
        table_context,
        duplicate_check,
        passed_checks,
    )
    assert bundle["context"]["table_kind"] == "SCD2 (history versions: __START_AT/__END_AT)"
    assert bundle["duplicate_check"]["status"] == "PASS"
    prompt = build_prompt(bundle)
    assert "Never recommend a uniqueness constraint on id unless DUPLICATE_CHECK failed." in prompt

