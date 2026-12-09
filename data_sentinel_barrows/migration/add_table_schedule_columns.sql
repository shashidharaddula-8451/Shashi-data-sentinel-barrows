-- Add frequency/timezone based per-table schedule controls.
ALTER TABLE ${catalog}.${schema}.uc1_table_registry_b
ADD COLUMNS (
  schedule_frequency STRING,
  schedule_days STRING,
  schedule_time STRING,
  schedule_timezone STRING
);

-- Backfill defaults for active rows where values are missing.
UPDATE ${catalog}.${schema}.uc1_table_registry_b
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
