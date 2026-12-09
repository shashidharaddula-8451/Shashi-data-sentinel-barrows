-- Adds the schedule policy columns that common/schema_guard.py requires on
-- uc1_table_registry_b and that no earlier migration created.
-- Run once; ADD COLUMNS fails if a column already exists, so skip any that are present.
ALTER TABLE ${catalog}.${schema}.uc1_table_registry_b
ADD COLUMNS (
  schedule_enabled BOOLEAN,
  schedule_start_hour INT,
  schedule_catchup_days INT,
  schedule_notify_on STRING
);

-- Safe defaults for rows that already exist (matches common/schedule.py FIXED_SCHEDULE).
UPDATE ${catalog}.${schema}.uc1_table_registry_b
SET
  schedule_enabled = COALESCE(schedule_enabled, true),
  schedule_catchup_days = COALESCE(schedule_catchup_days, 0),
  schedule_notify_on = COALESCE(schedule_notify_on, 'FAILURES_ONLY')
WHERE schedule_enabled IS NULL OR schedule_catchup_days IS NULL OR schedule_notify_on IS NULL;
