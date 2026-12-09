-- Add per-table validation lag to onboarding registry
ALTER TABLE ${catalog}.${schema}.uc1_table_registry_b
ADD COLUMNS (
  validation_lag_days INT
);
