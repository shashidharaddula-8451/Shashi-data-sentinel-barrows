from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, Iterable, List


REQUIRED_COLUMNS: Dict[str, List[str]] = {
    "uc1_date_column_profile_b": [
        "fully_qualified_name",
        "profiled_at",
        "sample_percent",
        "recommended_column",
        "profile_json",
        "duration_ms",
    ],
    "uc1_table_registry_b": [
        "table_id",
        "table_catalog",
        "table_schema",
        "table_name",
        "fully_qualified_name",
        "source_type",
        "ingestion_pattern",
        "ingestion_frequency",
        "partition_column",
        "business_date_column",
        "expected_arrival_window_minutes",
        "validation_lag_days",
        "schedule_enabled",
        "schedule_frequency",
        "schedule_days",
        "schedule_time",
        "schedule_timezone",
        "schedule_start_hour",
        "schedule_catchup_days",
        "schedule_notify_on",
        "baseline_mode",
        "baseline_window_start",
        "baseline_window_end",
        "baseline_window_type",
        "baseline_history_start",
        "validation_job_id",
        "validation_job_name",
        "job_sync_status",
        "job_sync_message",
        "job_synced_at",
        "is_active",
        "registered_timestamp",
        "last_modified_timestamp",
        "registered_by",
        "change_reason",
    ],
    "uc1_column_registry_b": [
        "column_id",
        "fully_qualified_name",
        "column_name",
        "expected_data_type",
        "is_nullable",
        "is_active",
        "is_business_key",
        "created_timestamp",
        "created_by",
    ],
    "uc1_column_validation_registry_b": [
        "column_validation_id",
        "fully_qualified_name",
        "column_name",
        "validation_name",
        "is_active",
        "warning_threshold",
        "critical_threshold",
        "threshold_unit",
        "custom_parameters",
        "created_timestamp",
        "created_by",
    ],
    "uc1_table_validation_registry_b": [
        "table_validation_id",
        "fully_qualified_name",
        "validation_name",
        "is_active",
        "warning_threshold",
        "critical_threshold",
        "threshold_unit",
        "custom_parameters",
        "created_timestamp",
        "created_by",
    ],
    "uc1_baseline_metrics_b": [
        "baseline_id",
        "fully_qualified_name",
        "column_name",
        "check_type",
        "metric_name",
        "baseline_date",
        "baseline_window_days",
        "baseline_window_start",
        "baseline_window_end",
        "baseline_mode",
        "expected_value",
        "mean_value",
        "stddev_value",
        "min_value",
        "max_value",
        "p25_value",
        "p50_value",
        "p75_value",
        "p95_value",
        "sample_count",
        "is_sufficient_data",
        "baseline_status",
        "computed_timestamp",
        "computed_by",
    ],
    "uc1_validation_run_b": [
        "validation_run_id",
        "fully_qualified_name",
        "business_date",
        "ingestion_timestamp",
        "triggered_by",
        "pipeline_run_id",
        "validation_start_timestamp",
        "validation_end_timestamp",
        "validation_duration_seconds",
        "overall_status",
        "total_checks_run",
        "total_checks_passed",
        "total_checks_warned",
        "total_checks_critical",
        "total_checks_errored",
        "ai_enrichment_status",
        "ai_enrichment_timestamp",
        "alert_sent",
        "alert_sent_timestamp",
        "alert_channel",
        "created_timestamp",
        "created_by",
        "run_type",
        "trigger_source",
        "status_reason",
        "job_id",
        "job_run_id",
        "parent_job_id",
        "parent_job_run_id",
        "is_superseded",
        "superseded_by_run_id",
        "superseded_timestamp",
    ],
    "uc1_validation_results_b": [
        "result_id",
        "validation_run_id",
        "fully_qualified_name",
        "business_date",
        "check_type",
        "check_level",
        "column_name",
        "check_status",
        "observed_value",
        "baseline_value",
        "deviation_percentage",
        "threshold_warning",
        "threshold_critical",
        "baseline_date",
        "baseline_window_start",
        "baseline_window_end",
        "check_detail",
        "check_duration_seconds",
        "ai_summary",
        "ai_recommended_action",
        "ai_failure_category",
        "ai_confidence_score",
        "ai_model_version",
        "ai_invocation_id",
        "created_timestamp",
        "ai_enriched_timestamp",
    ],
    "uc1_config_change_log_b": [
        "change_id",
        "table_id",
        "fully_qualified_name",
        "change_type",
        "changed_by",
        "changed_timestamp",
        "change_reason",
        "config_before",
        "config_after",
        "changes_summary",
        "version",
    ],
}

MIGRATION_HINTS: Dict[str, Dict[str, str]] = {
    "uc1_table_registry_b": {
        "validation_lag_days": "migration/add_validation_lag_days_to_table_registry.sql",
        "schedule_enabled": "migration/add_table_registry_schedule_policy_columns.sql",
        "schedule_start_hour": "migration/add_table_registry_schedule_policy_columns.sql",
        "schedule_catchup_days": "migration/add_table_registry_schedule_policy_columns.sql",
        "schedule_notify_on": "migration/add_table_registry_schedule_policy_columns.sql",
        "schedule_frequency": "migration/add_table_schedule_columns.sql",
        "schedule_days": "migration/add_table_schedule_columns.sql",
        "schedule_time": "migration/add_table_schedule_columns.sql",
        "schedule_timezone": "migration/add_table_schedule_columns.sql",
        "baseline_mode": "migration/add_baseline_mode_to_table_registry.sql",
        "baseline_window_start": "migration/add_baseline_mode_to_table_registry.sql",
        "baseline_window_end": "migration/add_baseline_mode_to_table_registry.sql",
        "baseline_window_type": "migration/add_baseline_window_type.sql",
        "baseline_history_start": "migration/add_baseline_window_type.sql",
        "validation_job_id": "migration/add_table_job_tracking_columns.sql",
        "validation_job_name": "migration/add_table_job_tracking_columns.sql",
        "job_sync_status": "migration/add_table_job_tracking_columns.sql",
        "job_sync_message": "migration/add_table_job_tracking_columns.sql",
        "job_synced_at": "migration/add_table_job_tracking_columns.sql",
        "last_modified_timestamp": "migration/add_last_modified_timestamp.sql",
    },
    "uc1_baseline_metrics_b": {
        "baseline_window_start": "migration/add_baseline_period_columns.sql",
        "baseline_window_end": "migration/add_baseline_period_columns.sql",
        "baseline_mode": "migration/add_baseline_period_columns.sql",
    },
    "uc1_validation_run_b": {
        "run_type": "migration/add_run_type_to_validation_run.sql",
        "trigger_source": "migration/add_trigger_source_to_validation_run.sql",
        "status_reason": "migration/add_run_status_reason.sql",
        "job_id": "migration/add_table_job_tracking_columns.sql",
        "job_run_id": "migration/add_table_job_tracking_columns.sql",
        "parent_job_id": "migration/add_table_job_tracking_columns.sql",
        "parent_job_run_id": "migration/add_table_job_tracking_columns.sql",
        "is_superseded": "migration/add_run_superseded.sql",
        "superseded_by_run_id": "migration/add_run_superseded.sql",
        "superseded_timestamp": "migration/add_run_superseded.sql",
    },
    "uc1_validation_results_b": {
        "baseline_date": "migration/add_baseline_ref_to_validation_results.sql",
        "baseline_window_start": "migration/add_baseline_ref_to_validation_results.sql",
        "baseline_window_end": "migration/add_baseline_ref_to_validation_results.sql",
    },
}


def _migration_for(table_name: str, column_name: str) -> str:
    return MIGRATION_HINTS.get(table_name, {}).get(column_name, "agent1/admin/ddl_scripts.ipynb")


def require_columns(spark, table: str, columns: Iterable[str]) -> None:
    available = {str(c).lower() for c in spark.table(table).columns}
    missing = [c for c in columns if str(c).lower() not in available]
    if not missing:
        return
    table_name = str(table).split(".")[-1]
    migrations = sorted({_migration_for(table_name, col) for col in missing})
    raise RuntimeError(
        f"Database update needed: {table_name} is missing {', '.join(missing)}. "
        f"Run {', '.join(migrations)}."
    )


def _all_migration_files_exist(repo_root: Path) -> List[str]:
    missing_files: List[str] = []
    for table_map in MIGRATION_HINTS.values():
        for migration_file in table_map.values():
            if not (repo_root / migration_file).exists():
                missing_files.append(migration_file)
    return sorted(set(missing_files))


def main() -> int:
    from pyspark.sql import SparkSession

    spark = SparkSession.builder.getOrCreate()
    catalog = str(spark.conf.get("spark.sql.defaultCatalog", os.environ.get("TARGET_CATALOG", "learning_dev")))
    schema = str(spark.conf.get("spark.databricks.schemaName", os.environ.get("TARGET_SCHEMA", "s819534")))
    repo_root = Path(__file__).resolve().parents[1]

    missing_migrations = _all_migration_files_exist(repo_root)
    if missing_migrations:
        print("Missing migration files:")
        for name in missing_migrations:
            print(f"- {name}")
        return 1

    errors = []
    for table_name, cols in REQUIRED_COLUMNS.items():
        full_name = f"{catalog}.{schema}.{table_name}"
        try:
            require_columns(spark, full_name, cols)
        except Exception as exc:
            errors.append(str(exc))

    if errors:
        for err in errors:
            print(err)
        return 1

    print("All tables OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
