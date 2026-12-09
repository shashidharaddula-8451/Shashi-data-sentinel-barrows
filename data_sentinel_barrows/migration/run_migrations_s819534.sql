-- run_migrations_s819534.sql  (generated from migration/*.sql; target learning_dev.s819534)
-- Run each statement block once, in order. ADD COLUMNS only; no DROP / CREATE OR REPLACE.
-- SKIPPED on purpose: add_validation_lag_days_to_table_registry.sql (validation_lag_days already exists live).
-- ALTER ... ADD COLUMNS errors if a column already exists: if one does, delete just that column from its block.
-- Order matters: registry columns (09, 08) are added before the blocks (05, 07) whose backfills read them.

-- ===== 01  add_run_type_to_validation_run.sql  [uc1_validation_run_b.run_type] =====
-- Add run type tracking (SCHEDULED / MANUAL) to validation runs
ALTER TABLE learning_dev.s819534.uc1_validation_run_b
ADD COLUMNS (
  run_type STRING
);

-- ===== 02  add_run_superseded.sql  [is_superseded, superseded_by_run_id, superseded_timestamp] =====
ALTER TABLE learning_dev.s819534.uc1_validation_run_b
ADD COLUMNS (
  is_superseded BOOLEAN,
  superseded_by_run_id STRING,
  superseded_timestamp TIMESTAMP
);

-- ===== 03  add_run_status_reason.sql  [status_reason] =====
ALTER TABLE learning_dev.s819534.uc1_validation_run_b
  ADD COLUMNS (status_reason STRING);

-- ===== 04  add_trigger_source_to_validation_run.sql  [trigger_source] =====
ALTER TABLE learning_dev.s819534.uc1_validation_run_b
ADD COLUMNS (trigger_source STRING);

-- ===== 05  add_baseline_mode_to_table_registry.sql  [baseline_mode, baseline_window_start/end] =====
-- Run once per environment before enabling custom baseline mode.
-- Dev example: learning_dev.s819534
-- Existing rows remain NULL; UI treats NULL baseline_mode as AUTOMATIC.
ALTER TABLE learning_dev.s819534.uc1_table_registry_b ADD COLUMNS (
  baseline_mode STRING COMMENT 'AUTOMATIC or CUSTOM: how the initial baseline window was chosen',
  baseline_window_start DATE COMMENT 'Start of the initial baseline window',
  baseline_window_end DATE COMMENT 'End of the initial baseline window'
);

-- ===== 06  add_baseline_window_type.sql  [baseline_window_type, baseline_history_start] =====
ALTER TABLE learning_dev.s819534.uc1_table_registry_b
ADD COLUMNS (
  baseline_window_type STRING,
  baseline_history_start DATE
);

-- ===== 07  add_baseline_period_columns.sql  [uc1_baseline_metrics_b: baseline_window_start/end, baseline_mode (+backfill)] =====
ALTER TABLE learning_dev.s819534.uc1_baseline_metrics_b
ADD COLUMNS (
  baseline_window_start DATE,
  baseline_window_end DATE,
  baseline_mode STRING
);

MERGE INTO learning_dev.s819534.uc1_baseline_metrics_b AS baseline
USING (
  WITH latest_registry AS (
    SELECT
      fully_qualified_name,
      baseline_mode,
      baseline_window_start,
      baseline_window_end,
      ROW_NUMBER() OVER (
        PARTITION BY LOWER(TRIM(fully_qualified_name))
        ORDER BY registered_timestamp DESC
      ) AS rn
    FROM learning_dev.s819534.uc1_table_registry_b
  )
  SELECT
    LOWER(TRIM(fully_qualified_name)) AS fully_qualified_name_key,
    baseline_window_start,
    baseline_window_end
  FROM latest_registry
  WHERE rn = 1
    AND UPPER(COALESCE(baseline_mode, 'AUTOMATIC')) = 'CUSTOM'
    AND baseline_window_start IS NOT NULL
    AND baseline_window_end IS NOT NULL
) AS custom_registry
ON LOWER(TRIM(baseline.fully_qualified_name)) = custom_registry.fully_qualified_name_key
   AND baseline.baseline_window_start IS NULL
WHEN MATCHED THEN UPDATE SET
  baseline.baseline_window_start = custom_registry.baseline_window_start,
  baseline.baseline_window_end = custom_registry.baseline_window_end,
  baseline.baseline_mode = 'CUSTOM';

UPDATE learning_dev.s819534.uc1_baseline_metrics_b
SET
  baseline_window_start = date_sub(baseline_date, baseline_window_days),
  baseline_window_end = date_sub(baseline_date, 1),
  baseline_mode = 'AUTOMATIC'
WHERE baseline_window_start IS NULL;

-- ===== 08  add_baseline_ref_to_validation_results.sql  [baseline_date, baseline_window_start/end] =====
-- Run once. Already applied in dev on 2026-12-02.
ALTER TABLE learning_dev.s819534.uc1_validation_results_b
  ADD COLUMNS (
    baseline_date DATE,
    baseline_window_start DATE,
    baseline_window_end DATE
  );

-- ===== 09  add_table_registry_schedule_policy_columns.sql  [schedule_enabled/start_hour/catchup_days/notify_on (+defaults)] =====
-- Adds the schedule policy columns that common/schema_guard.py requires on
-- uc1_table_registry_b and that no earlier migration created.
-- Run once; ADD COLUMNS fails if a column already exists, so skip any that are present.
ALTER TABLE learning_dev.s819534.uc1_table_registry_b
ADD COLUMNS (
  schedule_enabled BOOLEAN,
  schedule_start_hour INT,
  schedule_catchup_days INT,
  schedule_notify_on STRING
);

-- Safe defaults for rows that already exist (matches common/schedule.py FIXED_SCHEDULE).
UPDATE learning_dev.s819534.uc1_table_registry_b
SET
  schedule_enabled = COALESCE(schedule_enabled, true),
  schedule_catchup_days = COALESCE(schedule_catchup_days, 0),
  schedule_notify_on = COALESCE(schedule_notify_on, 'FAILURES_ONLY')
WHERE schedule_enabled IS NULL OR schedule_catchup_days IS NULL OR schedule_notify_on IS NULL;

-- ===== 10  add_table_schedule_columns.sql  [schedule_frequency/days/time/timezone (+backfill)] =====
-- Add frequency/timezone based per-table schedule controls.
ALTER TABLE learning_dev.s819534.uc1_table_registry_b
ADD COLUMNS (
  schedule_frequency STRING,
  schedule_days STRING,
  schedule_time STRING,
  schedule_timezone STRING
);

-- Backfill defaults for active rows where values are missing.
UPDATE learning_dev.s819534.uc1_table_registry_b
SET
  schedule_frequency = COALESCE(schedule_frequency, 'DAILY'),
  schedule_days = COALESCE(schedule_days, '[]'),
  schedule_time = COALESCE(schedule_time, printf('%02d:00', COALESCE(schedule_start_hour, 12))),
  schedule_timezone = COALESCE(schedule_timezone, 'Asia/Kolkata')
WHERE COALESCE(is_active, true) = true
  AND (
    schedule_frequency IS NULL
    OR schedule_days IS NULL
    OR schedule_time IS NULL
    OR schedule_timezone IS NULL
  );

-- ===== 11  add_table_job_tracking_columns.sql  [validation_job_id/name, job_sync_*, run job ids] =====
-- Track one managed validation job per table in the registry.
ALTER TABLE learning_dev.s819534.uc1_table_registry_b
ADD COLUMNS (
  validation_job_id BIGINT,
  validation_job_name STRING,
  job_sync_status STRING,
  job_sync_message STRING,
  job_synced_at TIMESTAMP
);

-- Track worker and parent job lineage for validation runs.
ALTER TABLE learning_dev.s819534.uc1_validation_run_b
ADD COLUMNS (
  job_id BIGINT,
  job_run_id BIGINT,
  parent_job_id BIGINT,
  parent_job_run_id BIGINT
);

-- ===== 12  add_last_modified_timestamp.sql  [last_modified_timestamp (self-guarding)] =====
DECLARE has_last_modified_timestamp INT;

SET has_last_modified_timestamp = (
  SELECT COUNT(*)
  FROM learning_dev.information_schema.columns
  WHERE table_schema = 's819534'
    AND table_name = 'uc1_table_registry_b'
    AND lower(column_name) = 'last_modified_timestamp'
);

IF has_last_modified_timestamp = 0 THEN
  ALTER TABLE learning_dev.s819534.uc1_table_registry_b
  ADD COLUMNS (
    last_modified_timestamp TIMESTAMP
  );
END IF;

-- ===== 13  create_uc1_date_column_profile_b.sql  [new table] =====
CREATE TABLE IF NOT EXISTS learning_dev.s819534.uc1_date_column_profile_b (
    fully_qualified_name STRING,
    profiled_at TIMESTAMP,
    sample_percent DOUBLE,
    recommended_column STRING,
    profile_json STRING,
    duration_ms BIGINT
);

-- ===== 14  create_uc1_config_change_log_b.sql  [new table] =====
-- Run manually in Databricks SQL. Do not run from app code.
CREATE TABLE IF NOT EXISTS learning_dev.s819534.uc1_config_change_log_b (
    change_id STRING,
    table_id STRING,
    fully_qualified_name STRING,
    change_type STRING,
    changed_by STRING,
    changed_timestamp TIMESTAMP,
    change_reason STRING,
    config_before STRING,
    config_after STRING,
    changes_summary STRING,
    version INT
);
