-- Add run type tracking (SCHEDULED / MANUAL) to validation runs
ALTER TABLE ${catalog}.${schema}.uc1_validation_run_b
ADD COLUMNS (
  run_type STRING
);
